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
    return json.loads((Path(__file__).parents[1] / "examples/earnings.extracted.json").read_text())


@pytest.fixture
def settings():
    return Settings(account="123456789012", region="us-east-1", recipient="pilot@example.test",
        source_topic_arn="arn:aws:sns:us-east-1:123456789012:earnings", live_after="2026-11-17T00:00:00Z")


class Clock:
    def __init__(self):
        self.value = datetime(2026, 11, 17, 22, tzinfo=timezone.utc)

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


@pytest.fixture
def mail():
    return Mail()
