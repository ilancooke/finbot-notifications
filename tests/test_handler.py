import json
from types import SimpleNamespace

from finbot_notifications import handler as module
from finbot_notifications.events import canonical
from finbot_notifications.service import NotificationService

QUEUE = "arn:aws:sqs:us-east-1:123456789012:input"


class Worker:
    settings = SimpleNamespace(source_topic_arn="arn:aws:sns:us-east-1:123456789012:briefings")

    def __init__(self):
        self.received = []

    def receive(self, message):
        self.received.append(message)
        return "published"

    def drain(self):
        return {"published": 1}


def record(ident="good", **wrapper):
    body = dict(Type="Notification", TopicArn=Worker.settings.source_topic_arn, Message="payload", **wrapper)
    return dict(eventSource="aws:sqs", eventSourceARN=QUEUE, messageId=ident, body=json.dumps(body))


def test_partial_failures_and_sanitized_logs(monkeypatch, caplog):
    worker = Worker()
    monkeypatch.setattr(module, "_service", worker)
    monkeypatch.setenv("NOTIFICATIONS_INPUT_QUEUE_ARN", QUEUE)
    bad = record("bad")
    bad["body"] = "malformed-sensitive-payload"
    assert module.handler({"Records": [record(), bad]}, None) == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
    assert worker.received == ["payload"]
    assert "malformed-sensitive-payload" not in caplog.text


def test_untrusted_queue_or_topic_is_rejected(monkeypatch):
    worker = Worker()
    monkeypatch.setattr(module, "_service", worker)
    monkeypatch.setenv("NOTIFICATIONS_INPUT_QUEUE_ARN", QUEUE)
    bad_queue = record("queue")
    bad_queue["eventSourceARN"] += "-other"
    bad_topic = record("topic")
    body = json.loads(bad_topic["body"])
    body["TopicArn"] += "-other"
    bad_topic["body"] = json.dumps(body)
    assert module.handler({"Records": [bad_queue, bad_topic]}, None) == {"batchItemFailures": [
        {"itemIdentifier": "queue"}, {"itemIdentifier": "topic"}]}
    assert worker.received == []


def test_scheduled_recovery(monkeypatch):
    monkeypatch.setattr(module, "_service", Worker())
    assert module.handler({"action": "drain"}, None) == {"published": 1}


def test_full_sqs_to_dispatch_path_and_duplicate_acknowledgment(monkeypatch, store, mail, reports, settings, clock, event):
    worker = NotificationService(store, mail, reports, settings, now=clock.now, sleep=clock.advance)
    monkeypatch.setattr(module, "_service", worker)
    monkeypatch.setenv("NOTIFICATIONS_INPUT_QUEUE_ARN", QUEUE)
    entry = record()
    body = json.loads(entry["body"])
    body.update(TopicArn=settings.source_topic_arn, Message=canonical(event))
    entry["body"] = json.dumps(body)
    for _ in range(2):
        assert module.handler({"Records": [entry]}, None) == {"batchItemFailures": []}
    assert len(mail.sent) == 1
