from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket

os.environ.setdefault("JSII_RUNTIME_PACKAGE_CACHE", "disabled")

import boto3
from moto import mock_aws
import pytest

from finbot_notifications.config import Settings
from finbot_notifications.store import DynamoStore


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name, value in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "us-east-1", "AWS_EC2_METADATA_DISABLED": "true"}.items():
        monkeypatch.setenv(name, value)
    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must not contact the network")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def event():
    return json.loads((Path(__file__).parents[1] / "examples/ready.json").read_text("utf-8"))


@pytest.fixture
def report():
    return (Path(__file__).parents[1] / "examples/briefing.md").read_text("utf-8")


@pytest.fixture
def settings():
    return Settings(account="123456789012", region="us-east-1", recipient="pilot@example.test",
        source_topic_arn="arn:aws:sns:us-east-1:123456789012:briefings", report_bucket="briefings-example", live_after="2027-01-28T00:00:00Z")


class Clock:
    def __init__(self):
        self.value = datetime(2027, 1, 28, 22, 5, tzinfo=timezone.utc)

    def now(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table = resource.create_table(TableName="notifications", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "recoverable", "AttributeType": "S"}, {"AttributeName": "due", "AttributeType": "N"}],
            GlobalSecondaryIndexes=[{"IndexName": "DueWork", "KeySchema": [
                {"AttributeName": "recoverable", "KeyType": "HASH"}, {"AttributeName": "due", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "KEYS_ONLY"}}])
        yield DynamoStore(table)


class Mail:
    def __init__(self):
        self.sent = []
        self.ready_error = None
        self.publish_error = None

    def check_ready(self):
        if self.ready_error:
            raise self.ready_error

    def publish(self, subject, message):
        if self.publish_error:
            raise self.publish_error
        self.sent.append((subject, message))
        return "sns-test-message"


class Reports:
    def __init__(self, text):
        self.text, self.reads, self.error = text, 0, None

    def read(self, event):
        self.reads += 1
        if self.error:
            raise self.error
        return self.text


@pytest.fixture
def reports(report):
    return Reports(report)


@pytest.fixture
def mail():
    return Mail()
