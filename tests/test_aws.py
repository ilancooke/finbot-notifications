import json

import boto3
from botocore.stub import Stubber
from moto import mock_aws
import pytest

from finbot_notifications.aws import S3Reports, SNSMail
from finbot_notifications.service import SubscriptionPending

TOPIC = "arn:aws:sns:us-east-1:123456789012:email"


def sub(recipient="pilot@example.test", confirmed=True):
    return dict(Protocol="email", Endpoint=recipient, Owner="123456789012", TopicArn=TOPIC,
        SubscriptionArn=TOPIC + ":subscription" if confirmed else "PendingConfirmation")


def test_confirmed_recipient_and_publish_wire_contract():
    client = boto3.client("sns", region_name="us-east-1")
    with Stubber(client) as stub:
        stub.add_response("list_subscriptions_by_topic", {"Subscriptions": [sub()]}, {"TopicArn": TOPIC})
        stub.add_response("publish", {"MessageId": "sns-ack"}, {"TopicArn": TOPIC, "Subject": "Subject", "Message": "Body"})
        adapter = SNSMail(client, TOPIC, "pilot@example.test")
        adapter.check_ready()
        assert adapter.publish("Subject", "Body") == "sns-ack"
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("subscriptions,error", [([], SubscriptionPending), ([sub(confirmed=False)], SubscriptionPending),
    ([sub("stranger@example.test")], ValueError), ([sub(), sub("stranger@example.test")], ValueError)])
def test_unconfirmed_or_unexpected_subscriber_fails_closed(subscriptions, error):
    client = boto3.client("sns", region_name="us-east-1")
    with Stubber(client) as stub:
        stub.add_response("list_subscriptions_by_topic", {"Subscriptions": subscriptions}, {"TopicArn": TOPIC})
        with pytest.raises(error):
            SNSMail(client, TOPIC, "pilot@example.test").check_ready()


def test_subscription_check_follows_pages():
    client = boto3.client("sns", region_name="us-east-1")
    with Stubber(client) as stub:
        stub.add_response("list_subscriptions_by_topic", {"Subscriptions": [], "NextToken": "next"}, {"TopicArn": TOPIC})
        stub.add_response("list_subscriptions_by_topic", {"Subscriptions": [sub()]}, {"TopicArn": TOPIC, "NextToken": "next"})
        SNSMail(client, TOPIC, "pilot@example.test").check_ready()
        stub.assert_no_pending_responses()


def test_missing_publish_ack_is_an_error():
    client = boto3.client("sns", region_name="us-east-1")
    with Stubber(client) as stub:
        stub.add_response("publish", {}, {"TopicArn": TOPIC, "Subject": "S", "Message": "B"})
        with pytest.raises(RuntimeError):
            SNSMail(client, TOPIC, "pilot@example.test").publish("S", "B")


@pytest.fixture
def bucket():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="briefings-example")
        yield client


def put(client, event, data):
    client.put_object(Bucket="briefings-example", Key=event["report"]["uri"].split("/", 3)[3], Body=data)


def test_report_is_read_and_checked(bucket, event, report):
    put(bucket, event, report.encode())
    reader = S3Reports(bucket, "briefings-example")
    assert reader.read(event) == report
    put(bucket, event, report.encode() + b"changed")
    with pytest.raises(ValueError, match="does not match"):
        reader.read(event)
    put(bucket, event, b"x" * (S3Reports.MAX_BYTES + 1))
    with pytest.raises(ValueError, match="size"):
        reader.read(event)


def test_missing_report_is_an_error(bucket, event):
    with pytest.raises(bucket.exceptions.NoSuchKey):
        S3Reports(bucket, "briefings-example").read(event)


@pytest.mark.parametrize("old,new", [("briefings-example", "other-bucket"), ("000001/1/", "000002/1/"),
    ("/1/run/", "/1/input/../run/"), ("/1/run/briefing.md", "/1/run/x/briefing.md")])
def test_only_this_filings_report_can_be_read(event, old, new):
    event["report"]["uri"] = event["report"]["uri"].replace(old, new)
    with pytest.raises(ValueError, match="location"):
        S3Reports(None, "briefings-example").read(event)
