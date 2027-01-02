from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from finbot_notifications.events import canonical
from finbot_notifications.formatting import format_email
from finbot_notifications.service import NotificationService, SubscriptionPending
from finbot_notifications.store import Busy, milliseconds, notification_key


def service(store, mail, reports, settings, clock):
    return NotificationService(store, mail, reports, settings, now=clock.now, sleep=clock.advance)


def key(event, settings):
    return notification_key(event["event_id"], settings.recipient)


def another(event):
    """A second filing's event."""
    other = deepcopy(event)
    accession = other["filing"]["filing_id"] = "0000000002-27-000009"
    other["event_id"] = f"briefing/{accession}/{other['filing']['snapshot_id']}"
    other["filing_url"] = f"https://www.sec.gov/Archives/edgar/data/1/{accession.replace('-', '')}/{accession}-index.html"
    return other


def test_one_email_per_event_even_when_the_report_is_rerun(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, settings, clock)
    assert worker.receive(canonical(event)) == "published"
    record = store.get(key(event, settings))
    assert record["sns_message_id"] == "sns-test-message" and record["status"] == "published"
    assert "due" not in record and "recoverable" not in record
    assert mail.sent == [(record["subject"], record["message"])] == [format_email(event, reports.text)]
    # A repeat needs neither a second email nor the report file.
    reports.error = AssertionError("must not read again")
    assert worker.receive(canonical(event)) == "published"
    assert len(mail.sent) == 1
    assert store.get("BUDGET#2027-01-28")["attempts"] == 1
    # A rerun report keeps its event ID. The first email stands and nothing fails.
    event.update(created_at="2027-01-28T22:04:59.000000Z")
    event["filing"]["company_name"] = "Changed"
    assert worker.receive(canonical(event)) == "published"
    assert len(mail.sent) == 1 and store.get(key(event, settings)) == record


@pytest.mark.parametrize("status", ["skipped", "failed"])
def test_notices_are_sent_once_without_reading_a_report(store, mail, reports, settings, clock, status):
    text = (Path(__file__).parents[1] / f"examples/{status}.json").read_text("utf-8")
    worker = service(store, mail, reports, settings, clock)
    assert [worker.receive(text) for _ in range(2)] == ["published"] * 2
    (subject, body), = mail.sent
    assert subject.startswith("XYZ: ") and "no report was written" in body
    assert reports.reads == 0


def test_two_workers_at_once_send_one_email(store, mail, reports, settings, clock, event):
    first, second = (service(store, mail, reports, settings, clock) for _ in range(2))
    send = mail.publish
    def publish(subject, message):
        with pytest.raises(Busy):  # the other worker arrives while this one is sending
            second.receive(canonical(event))
        return send(subject, message)
    mail.publish = publish
    assert first.receive(canonical(event)) == "published"
    assert len(mail.sent) == 1


def test_unreadable_report_sends_and_saves_nothing_then_recovers(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, settings, clock)
    reports.error = ValueError("Report does not match its event")
    with pytest.raises(ValueError, match="does not match"):
        worker.receive(canonical(event))
    assert mail.sent == [] and store.get(key(event, settings)) is None
    reports.error = None
    assert worker.receive(canonical(event)) == "published"


@pytest.mark.parametrize("config,reason", [({"tickers": ("SBUX",)}, "ticker_filtered"),
    ({"live_after": "2027-02-01T00:00:00Z"}, "before_live_cutoff")])
def test_watchlist_and_cutoff_are_durable_skips(store, mail, reports, settings, clock, event, config, reason):
    worker = service(store, mail, reports, replace(settings, **config), clock)
    assert worker.receive(canonical(event)) == "skipped"
    assert store.get(key(event, settings))["decision"] == reason
    assert mail.sent == [] and reports.reads == 0
    assert not store.due(clock.now())


def test_future_events_rejected(store, mail, reports, settings, clock, event):
    event["created_at"] = "2027-02-01T00:00:00.000000Z"
    with pytest.raises(ValueError, match="Future"):
        service(store, mail, reports, settings, clock).receive(canonical(event))


def test_unconfirmed_email_waits_without_consuming_budget(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, settings, clock)
    mail.ready_error = SubscriptionPending()
    assert worker.receive(canonical(event)) == "deferred"
    assert store.get(key(event, settings))["reason"] == "subscription_unconfirmed"
    assert store.get("BUDGET#2027-01-28") is None
    mail.ready_error = None
    clock.advance(61)
    assert worker.drain() == {"published": 1}
    assert len(mail.sent) == 1


def test_cap_is_atomic_and_excess_recovers_next_day(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, replace(settings, daily_limit=1), clock)
    assert worker.receive(canonical(event)) == "published"
    other = another(event)
    assert worker.receive(canonical(other)) == "deferred"
    deferred = store.get(key(other, settings))
    assert deferred["reason"] == "daily_cap"
    assert deferred["failures"] == 0
    assert worker.receive(canonical(other)) == "deferred"
    assert store.get("BUDGET#2027-01-28")["attempts"] == 1
    assert len(mail.sent) == 1
    clock.advance(24 * 3600)
    assert worker.drain() == {"published": 1}
    assert len(mail.sent) == 2


def test_rate_limit_waits_and_does_not_charge_rejected_reservation(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, settings, clock)
    worker.receive(canonical(event))
    other = another(event)
    before = clock.now()
    assert worker.receive(canonical(other)) == "published"
    assert (clock.now() - before).total_seconds() >= 1
    assert store.get("BUDGET#2027-01-28")["attempts"] == 2


def test_lost_publish_reply_requires_review_without_resending(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, settings, clock)
    mail.publish_error = TimeoutError()
    assert worker.receive(canonical(event)) == "uncertain"
    assert store.get(key(event, settings))["status"] == "uncertain"
    mail.publish_error = None
    assert worker.receive(canonical(event)) == "uncertain"
    assert worker.drain() == {}
    assert mail.sent == []


def test_crash_after_publish_before_checkpoint_does_not_republish(store, mail, reports, settings, clock, event, monkeypatch):
    worker = service(store, mail, reports, settings, clock)
    def fail(*args):
        raise TimeoutError()
    monkeypatch.setattr(store, "published", fail)
    assert worker.receive(canonical(event)) == "uncertain"
    assert len(mail.sent) == 1
    assert worker.receive(canonical(event)) == "uncertain"
    assert len(mail.sent) == 1


def test_interrupted_claim_recovered_but_interrupted_send_is_uncertain(store, mail, reports, settings, clock, event):
    subject, body = format_email(event, reports.text)
    record = store.stage(event, settings.recipient, subject, body, "send", clock.now())
    _, token = store.claim(record["pk"], clock.now())
    with pytest.raises(Busy):
        store.claim(record["pk"], clock.now())
    clock.advance(91)
    _, replacement = store.claim(record["pk"], clock.now())
    with pytest.raises(Busy):
        store.reserve_send(record["pk"], token, clock.now(), 100)
    store.reserve_send(record["pk"], replacement, clock.now(), 100)
    clock.advance(91)
    assert service(store, mail, reports, settings, clock).drain() == {"uncertain": 1}
    assert mail.sent == []


def test_pre_publish_failures_are_bounded(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, settings, clock)
    mail.ready_error = RuntimeError("sensitive-provider-text")
    for _ in range(5):
        worker.receive(canonical(event))
        clock.advance(61)
    record = store.get(key(event, settings))
    assert record["status"] == "failed" and record["failures"] == 5
    assert store.due(clock.now()) == []
    assert "sensitive-provider-text" not in str(record)
    assert store.get("BUDGET#2027-01-28") is None


def test_sweep_reclaims_before_publish_crash(store, mail, reports, settings, clock, event):
    subject, body = format_email(event, reports.text)
    record = store.stage(event, settings.recipient, subject, body, "send", clock.now())
    store.claim(record["pk"], clock.now())
    clock.advance(91)
    assert service(store, mail, reports, settings, clock).drain() == {"published": 1}


def test_pending_old_recipient_is_not_sent_to_new_recipient(store, mail, reports, settings, clock, event):
    subject, body = format_email(event, reports.text)
    store.stage(event, "previous@example.test", subject, body, "send", clock.now())
    service(store, mail, reports, settings, clock).drain()
    assert mail.sent == []


def test_cutoff_is_inclusive_and_does_not_use_filing_date(store, mail, reports, settings, clock, event):
    worker = service(store, mail, reports, replace(settings, live_after=event["created_at"]), clock)
    assert worker.receive(canonical(event)) == "published"


def test_persisted_sending_state_survives_total_checkpoint_outage(store, mail, reports, settings, clock, event, monkeypatch):
    worker = service(store, mail, reports, settings, clock)
    with monkeypatch.context() as patch:
        def offline(*args):
            raise TimeoutError()
        patch.setattr(store, "published", offline)
        patch.setattr(store, "uncertain", offline)
        with pytest.raises(TimeoutError):
            worker.receive(canonical(event))
    assert store.get(key(event, settings))["status"] == "sending"
    clock.advance(91)
    assert worker.drain() == {"uncertain": 1}
    assert len(mail.sent) == 1
