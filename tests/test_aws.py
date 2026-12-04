import json

import boto3
from botocore.stub import Stubber
import pytest

from finbot_notifications.aws import SNSMail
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
