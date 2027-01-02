"""Event decisions and delivery orchestration; delivery adapters are replaceable."""
from datetime import datetime, timezone
import json
import logging
import time

from .config import timestamp
from .events import parse_event
from .formatting import format_email
from .store import Busy, Deferred, milliseconds

LOG = logging.getLogger(__name__)


class SubscriptionPending(Exception):
    pass


class NotificationService:
    def __init__(self, store, publisher, reports, settings, *, now=None, sleep=time.sleep):
        self.store, self.publisher, self.reports, self.settings = store, publisher, reports, settings
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep

    def receive(self, raw):
        event = parse_event(raw)
        now = self.now()
        if timestamp(event["created_at"]) > now:
            raise ValueError("Future event timestamp")
        record = self.store.find(event, self.settings.recipient)
        if record is None:
            record = self._prepare(event, now)
        return self.dispatch(record["pk"])

    def _prepare(self, event, now):
        """Save the finished email, or the reason not to send one, before anything is sent."""
        decision, subject, body = "send", None, None
        if timestamp(event["created_at"]) < timestamp(self.settings.live_after):
            decision = "before_live_cutoff"
        elif self.settings.tickers and event["filing"]["ticker"] not in self.settings.tickers:
            decision = "ticker_filtered"
        else:
            subject, body = format_email(event, self.reports.read(event) if event["status"] == "ready" else None)
        return self.store.stage(event, self.settings.recipient, subject, body, decision, now)

    def dispatch(self, key):
        record, token = self.store.claim(key, self.now())
        if token is None:
            if record["status"] in {"uncertain", "failed"}:
                LOG.error("Notification requires review", extra={"notification_key": key, "outcome": record["status"]})
            return record["status"]
        sending = False
        try:
            if record["recipient"] != self.settings.recipient:
                raise ValueError("Recipient configuration changed; review queued work")
            self.publisher.check_ready()
            for attempt in range(3):
                try:
                    self.store.reserve_send(key, token, self.now(), self.settings.daily_limit)
                    sending = True
                    break
                except Deferred as exc:
                    if exc.reason == "rate_limit" and attempt < 2:
                        self.sleep(max(0, (exc.due - milliseconds(self.now())) / 1000))
                        continue
                    self.store.defer(key, token, self.now(), exc.due, exc.reason)
                    return "deferred"
            message_id = self.publisher.publish(record["subject"], record["message"])
            self.store.published(key, token, self.now(), message_id)
            LOG.info("Notification accepted by SNS", extra={"notification_key": key, "outcome": "published", "sns_message_id": message_id})
            return "published"
        except SubscriptionPending:
            self.store.defer(key, token, self.now(), milliseconds(self.now()) + 60_000, "subscription_unconfirmed")
            return "deferred"
        except Busy:
            raise
        except Exception:
            if sending:
                # Includes accepted Publish followed by a lost database acknowledgment.
                self.store.uncertain(key, token, self.now(), "publish_or_checkpoint_uncertain")
                LOG.error("Notification requires review", extra={"notification_key": key, "outcome": "uncertain"})
                return "uncertain"
            outcome = self.store.defer(key, token, self.now(), milliseconds(self.now()) + 60_000,
                             "pre_publish_failure", failure=True, max_attempts=self.settings.max_attempts)
            LOG.log(logging.ERROR if outcome == "failed" else logging.WARNING, "Notification dispatch postponed",
                    extra={"notification_key": key, "outcome": outcome})
            return outcome

    def drain(self):
        counts = {}
        for item in self.store.due(self.now()):
            try:
                outcome = self.dispatch(item["pk"])
            except Busy:
                outcome = "busy"
            except Exception:
                LOG.error("Outbox recovery failed", extra={"notification_key": item["pk"], "outcome": "recovery_failed"})
                outcome = "recovery_failed"
            counts[outcome] = counts.get(outcome, 0) + 1
        return counts
