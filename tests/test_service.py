from copy import deepcopy
from dataclasses import replace
import pytest

from finbot_notifications.events import canonical
from finbot_notifications.formatting import format_email
from finbot_notifications.service import NotificationService, SubscriptionPending
from finbot_notifications.store import Busy, milliseconds, notification_key


def service(store, mail, settings, clock):
    return NotificationService(store, mail, settings, now=clock.now, sleep=clock.advance)


def key(event, settings):
    return notification_key(event["event_id"], settings.recipient)


@pytest.mark.parametrize('version', [1, 2, 3, 4])
@pytest.mark.parametrize('with_discovery', [False, True])
def test_success_duplicate_and_content_conflict(store, mail, settings, clock, event, version, with_discovery):
    if with_discovery:
        event['source']['discovered_at'] = event['source']['filed_at']
    event['processing']['preparation_version'] = f'filing-html-text-images-v{version}'
    event['processing']['prompt_version'] = 'eps-v6' if version < 3 else 'eps-v7'
    event['processing']['extraction_config_version'] = (f'eps-openai-luna-v6-v{version}' if version < 3 else f'eps-openai-luna-v7-v{version - 2}')
    worker = service(store, mail, settings, clock)
    assert worker.receive(canonical(event)) == "published"
    record = store.get(key(event, settings))
    assert record["sns_message_id"] == "sns-test-message"
    assert record["status"] == "published"
    assert ("Finbot discovery (first observed on EDGAR):" in record['message']) == with_discovery
    assert "due" not in record and "recoverable" not in record
    assert worker.receive(canonical(event)) == "published"
    assert len(mail.sent) == 1
    assert store.get("BUDGET#2026-11-17")["attempts"] == 1
    event["issuer"]["company_name"] = "Changed"
    with pytest.raises(ValueError, match="identity reused"):
        worker.receive(canonical(event))
    assert len(mail.sent) == 1


@pytest.mark.parametrize("config,reason", [({"tickers": ("SBUX",)}, "ticker_filtered"),
    ({"live_after": "2026-12-04T00:00:00Z"}, "before_live_cutoff")])
def test_watchlist_and_cutoff_are_durable_skips(store, mail, settings, clock, event, config, reason):
    worker = service(store, mail, replace(settings, **config), clock)
    assert worker.receive(canonical(event)) == "skipped"
    assert store.get(key(event, settings))["decision"] == reason
    assert mail.sent == []
    assert not store.due(clock.now())


def test_future_events_rejected(store, mail, settings, clock, event):
    event["created_at"] = "2026-12-04T00:00:00.000000Z"
    with pytest.raises(ValueError, match="Future"):
        service(store, mail, settings, clock).receive(canonical(event))


def test_unconfirmed_email_waits_without_consuming_budget(store, mail, settings, clock, event):
    worker = service(store, mail, settings, clock)
    mail.ready_error = SubscriptionPending()
    assert worker.receive(canonical(event)) == "deferred"
    assert store.get(key(event, settings))["reason"] == "subscription_unconfirmed"
    assert store.get("BUDGET#2026-11-17") is None
    mail.ready_error = None
    clock.advance(61)
    assert worker.drain() == {"published": 1}
    assert len(mail.sent) == 1


def test_cap_is_atomic_and_excess_recovers_next_day(store, mail, settings, clock, event):
    worker = service(store, mail, replace(settings, daily_limit=1), clock)
    assert worker.receive(canonical(event)) == "published"
    other = deepcopy(event)
    other["event_id"] = "earnings.extracted:1.0:" + "d" * 64
    assert worker.receive(canonical(other)) == "deferred"
    deferred = store.get(key(other, settings))
    assert deferred["reason"] == "daily_cap"
    assert deferred["failures"] == 0
    assert worker.receive(canonical(other)) == "deferred"
    assert store.get("BUDGET#2026-11-17")["attempts"] == 1
    assert len(mail.sent) == 1
    clock.advance(24 * 3600)
    assert worker.drain() == {"published": 1}
    assert len(mail.sent) == 2


def test_rate_limit_waits_and_does_not_charge_rejected_reservation(store, mail, settings, clock, event):
    worker = service(store, mail, settings, clock)
    worker.receive(canonical(event))
    other = deepcopy(event)
    other["event_id"] = "earnings.extracted:1.0:" + "d" * 64
    before = clock.now()
    assert worker.receive(canonical(other)) == "published"
    assert (clock.now() - before).total_seconds() >= 1
    assert store.get("BUDGET#2026-11-17")["attempts"] == 2


def test_lost_publish_reply_requires_review_without_resending(store, mail, settings, clock, event):
    worker = service(store, mail, settings, clock)
    mail.publish_error = TimeoutError()
    assert worker.receive(canonical(event)) == "uncertain"
    assert store.get(key(event, settings))["status"] == "uncertain"
    mail.publish_error = None
    assert worker.receive(canonical(event)) == "uncertain"
    assert worker.drain() == {}
    assert mail.sent == []


def test_crash_after_publish_before_checkpoint_does_not_republish(store, mail, settings, clock, event, monkeypatch):
    worker = service(store, mail, settings, clock)
    def fail(*args):
        raise TimeoutError()
    monkeypatch.setattr(store, "published", fail)
    assert worker.receive(canonical(event)) == "uncertain"
    assert len(mail.sent) == 1
    assert worker.receive(canonical(event)) == "uncertain"
    assert len(mail.sent) == 1


def test_interrupted_claim_recovered_but_interrupted_send_is_uncertain(store, mail, settings, clock, event):
    subject, body = format_email(event, clock.now())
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
    assert service(store, mail, settings, clock).drain() == {"uncertain": 1}
    assert mail.sent == []


def test_pre_publish_failures_are_bounded(store, mail, settings, clock, event):
    worker = service(store, mail, settings, clock)
    mail.ready_error = RuntimeError("sensitive-provider-text")
    for _ in range(5):
        worker.receive(canonical(event))
        clock.advance(61)
    record = store.get(key(event, settings))
    assert record["status"] == "failed" and record["failures"] == 5
    assert store.due(clock.now()) == []
    assert "sensitive-provider-text" not in str(record)
    assert store.get("BUDGET#2026-11-17") is None


def test_sweep_reclaims_before_publish_crash(store, mail, settings, clock, event):
    subject, body = format_email(event, clock.now())
    record = store.stage(event, settings.recipient, subject, body, "send", clock.now())
    store.claim(record["pk"], clock.now())
    clock.advance(91)
    assert service(store, mail, settings, clock).drain() == {"published": 1}


def test_pending_old_recipient_is_not_sent_to_new_recipient(store, mail, settings, clock, event):
    subject, body = format_email(event, clock.now())
    store.stage(event, "previous@example.test", subject, body, "send", clock.now())
    service(store, mail, settings, clock).drain()
    assert mail.sent == []


def test_cutoff_is_inclusive_and_does_not_use_filing_date(store, mail, settings, clock, event):
    worker = service(store, mail, replace(settings, live_after=event["created_at"]), clock)
    assert worker.receive(canonical(event)) == "published"


def test_persisted_sending_state_survives_total_checkpoint_outage(store, mail, settings, clock, event, monkeypatch):
    worker = service(store, mail, settings, clock)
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
