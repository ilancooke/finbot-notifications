"""SQS partial acknowledgments and bounded scheduled recovery of the durable outbox."""
import json
import logging
import os

from .aws import runtime

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)
_service = None


def handler(event, context):
    global _service
    if _service is None:
        _service = runtime()
    if event == {"action": "drain"}:
        return _service.drain()
    failures = []
    for record in event["Records"]:
        try:
            if record["eventSource"] != "aws:sqs" or record["eventSourceARN"] != os.environ["NOTIFICATIONS_INPUT_QUEUE_ARN"]:
                raise ValueError("Unexpected input queue")
            wrapper = json.loads(record["body"])
            if wrapper.get("Type") != "Notification" or wrapper.get("TopicArn") != _service.settings.source_topic_arn:
                raise ValueError("Unexpected source topic")
            outcome = _service.receive(wrapper["Message"])
            LOG.info("Notification event handled", extra={"outcome": outcome, "sqs_message_id": record["messageId"]})
        except Exception:
            # Do not log payloads, email addresses or provider exception strings.
            LOG.warning("Notification input deferred", extra={"outcome": "input_retry", "sqs_message_id": record["messageId"]})
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
