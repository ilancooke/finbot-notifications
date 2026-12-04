"""AWS adapters; clients are created only by the explicit runtime factory."""
import json
import os

from .config import Settings
from .service import NotificationService, SubscriptionPending
from .store import DynamoStore


class SNSMail:
    def __init__(self, client, topic_arn, recipient):
        self.client, self.topic_arn, self.recipient = client, topic_arn, recipient

    def check_ready(self):
        subscriptions = self.client.get_paginator("list_subscriptions_by_topic").paginate(TopicArn=self.topic_arn)
        # Only the configured recipient may receive this personal pilot topic.
        confirmed = False
        for page in subscriptions:
            for sub in page["Subscriptions"]:
                if sub["Protocol"] != "email" or sub["Endpoint"] != self.recipient:
                    raise ValueError("Unexpected subscriber on personal alert topic")
                if sub["SubscriptionArn"].startswith("arn:"):
                    confirmed = True
        if not confirmed:
            raise SubscriptionPending("Email subscription awaits confirmation")

    def publish(self, subject, message):
        response = self.client.publish(TopicArn=self.topic_arn, Subject=subject, Message=message)
        message_id = response.get("MessageId")
        if not isinstance(message_id, str) or not message_id.strip():
            raise RuntimeError("SNS acknowledgment missing")
        return message_id


def runtime():
    import boto3
    from botocore.config import Config
    settings = Settings.from_dict(json.loads(os.environ["NOTIFICATIONS_SETTINGS"]))
    session = boto3.Session(region_name=settings.region)
    config = Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "total_max_attempts": 3})
    # A Publish retry after an ambiguous network failure could send duplicate emails.
    sns_config = Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "total_max_attempts": 1})
    store = DynamoStore(session.resource("dynamodb", config=config).Table(os.environ["NOTIFICATIONS_TABLE"]))
    return NotificationService(store, SNSMail(session.client("sns", config=sns_config),
        os.environ["NOTIFICATIONS_EMAIL_TOPIC"], settings.recipient), settings)
