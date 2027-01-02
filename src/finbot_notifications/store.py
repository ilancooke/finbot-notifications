"""DynamoDB outbox, fenced dispatch and atomic UTC-day/one-second budgets."""
from datetime import timedelta
import hashlib
import uuid

from boto3.dynamodb.conditions import Attr, ConditionExpressionBuilder, Key

from .config import utc_text
from .events import canonical

LEASE_MS = 90_000


class Busy(Exception):
    pass


class Deferred(Exception):
    def __init__(self, due, reason):
        self.due, self.reason = due, reason
        super().__init__(reason)


def milliseconds(now):
    return int(now.timestamp() * 1000)


def notification_key(event_id, recipient):
    return "N#" + hashlib.sha256((recipient.lower() + "\n" + event_id).encode()).hexdigest()


def condition(expression, *, names=None, values=None):
    built = ConditionExpressionBuilder().build_expression(expression)
    result = {"ConditionExpression": built.condition_expression}
    if built.attribute_name_placeholders or names:
        result["ExpressionAttributeNames"] = {**(names or {}), **built.attribute_name_placeholders}
    if built.attribute_value_placeholders or values:
        result["ExpressionAttributeValues"] = {**(values or {}), **built.attribute_value_placeholders}
    return result


class DynamoStore:
    def __init__(self, table):
        self.table = table
        self.client = table.meta.client

    def get(self, key):
        return self.table.get_item(Key={"pk": key}, ConsistentRead=True).get("Item")

    def find(self, event, recipient):
        """The saved record for this event, if any. A rerun report keeps its event ID, and the first email stands."""
        return self.get(notification_key(event["event_id"], recipient))

    def stage(self, event, recipient, subject, message, decision, now):
        raw = canonical(event)
        item = dict(pk=notification_key(event["event_id"], recipient), event_id=event["event_id"],
                    recipient=recipient, event_json=raw, event_sha256=hashlib.sha256(raw.encode()).hexdigest(),
                    subject=subject, message=message, status="pending" if decision == "send" else "skipped",
                    decision=decision, prepared_at=utc_text(now), updated_at=utc_text(now), failures=0)
        if decision == "send":
            item.update(recoverable="READY", due=milliseconds(now))
        try:
            self.table.put_item(Item=item, ConditionExpression=Attr("pk").not_exists())
            return item
        except self.client.exceptions.ConditionalCheckFailedException:
            return self.find(event, recipient)

    def claim(self, key, now):
        record = self.get(key)
        if record is None:
            raise ValueError("Missing notification record")
        if record["status"] in {"published", "skipped", "failed", "uncertain"}:
            return record, None
        instant = milliseconds(now)
        if record["status"] == "deferred" and record["due"] > instant:
            return record, None
        if record["status"] == "sending" and record["due"] <= instant:
            self.uncertain(key, record["token"], now, "interrupted_publish")
            return self.get(key), None
        if record["due"] > instant:
            raise Busy("Notification is leased or deferred")
        token = uuid.uuid4().hex
        try:
            response = self.table.update_item(Key={"pk": key},
                UpdateExpression="SET #s=:claimed, #t=:token, due=:due, updated_at=:now",
                ExpressionAttributeNames={"#s": "status", "#t": "token"},
                ExpressionAttributeValues={":claimed": "claimed", ":token": token, ":due": instant + LEASE_MS, ":now": utc_text(now)},
                ConditionExpression=Attr("status").is_in(["pending", "deferred", "claimed"]) & Attr("due").lte(instant),
                ReturnValues="ALL_NEW")
            return response["Attributes"], token
        except self.client.exceptions.ConditionalCheckFailedException:
            raise Busy("Notification claimed concurrently") from None

    def reserve_send(self, key, token, now, daily_limit):
        instant = milliseconds(now)
        day = now.strftime("%Y-%m-%d")
        actions = [dict(Update={"TableName": self.table.name, "Key": {"pk": key},
            "UpdateExpression": "SET #s=:sending, publish_started_at=:now, due=:due",
            **condition(Attr("status").eq("claimed") & Attr("token").eq(token) & Attr("due").gt(instant),
                names={"#s": "status"}, values={":sending": "sending", ":now": utc_text(now), ":due": instant + LEASE_MS})}),
            dict(Update={"TableName": self.table.name, "Key": {"pk": "BUDGET#" + day},
                "UpdateExpression": "ADD #n :one",
                **condition(Attr("attempts").not_exists() | Attr("attempts").lt(daily_limit),
                    names={"#n": "attempts"}, values={":one": 1})}),
            dict(Update={"TableName": self.table.name, "Key": {"pk": "RATE"},
                "UpdateExpression": "SET next_slot=:next",
                **condition(Attr("next_slot").not_exists() | Attr("next_slot").lte(instant), values={":next": instant + 1000})})]
        # Merge condition placeholders with update placeholders (builder uses #n0/:v0).
        try:
            self.client.transact_write_items(TransactItems=actions, ClientRequestToken=uuid.uuid4().hex)
        except self.client.exceptions.TransactionCanceledException as exc:
            codes = [r.get("Code") for r in exc.response.get("CancellationReasons", [])]
            if codes and all(c in {None, "None", "ConditionalCheckFailed", "TransactionConflict"} for c in codes):
                if codes[0] == "ConditionalCheckFailed":
                    raise Busy("Dispatch fence changed") from None
                if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                    raise Deferred(milliseconds(tomorrow), "daily_cap") from None
                if len(codes) > 2 and codes[2] == "ConditionalCheckFailed":
                    raise Deferred(instant + 1100, "rate_limit") from None
                raise Busy("Transaction contention") from None
            raise

    def _finish(self, key, token, now, status, fields):
        names = {"#s": "status"}
        values = {":status": status, ":now": utc_text(now)}
        updates = ["#s=:status", "updated_at=:now"]
        for i, (name, value) in enumerate(fields.items()):
            names[f"#f{i}"] = name
            values[f":f{i}"] = value
            updates.append(f"#f{i}=:f{i}")
        self.table.update_item(Key={"pk": key},
            UpdateExpression="SET " + ", ".join(updates) + " REMOVE recoverable, due",
            ExpressionAttributeNames=names, ExpressionAttributeValues=values,
            ConditionExpression=Attr("token").eq(token) & Attr("status").eq("sending"))

    def published(self, key, token, now, message_id):
        self._finish(key, token, now, "published", dict(sns_message_id=message_id, sns_accepted_at=utc_text(now)))

    def uncertain(self, key, token, now, reason):
        self._finish(key, token, now, "uncertain", dict(reason=reason))

    def defer(self, key, token, now, due, reason, *, failure=False, max_attempts=5):
        current = self.get(key)
        failures = int(current["failures"]) + int(failure)
        terminal = failures >= max_attempts
        self.table.update_item(Key={"pk": key},
            UpdateExpression="SET #s=:status, updated_at=:now, reason=:reason, failures=:failures" +
                (" REMOVE recoverable, due" if terminal else ", due=:due"),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":status": "failed" if terminal else "deferred", ":now": utc_text(now),
                ":reason": reason, ":failures": failures, **({} if terminal else {":due": due})},
            ConditionExpression=Attr("status").eq("claimed") & Attr("token").eq(token))
        return "failed" if terminal else "deferred"

    def due(self, now, limit=10):
        # Deliberately bounded sweep; subsequent scheduled runs take remaining pages.
        return self.table.query(IndexName="DueWork", KeyConditionExpression=Key("recoverable").eq("READY") &
            Key("due").lte(milliseconds(now)), Limit=limit).get("Items", [])
