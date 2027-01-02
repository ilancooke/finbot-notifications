"""Local preview is offline. Inspection uses AWS read-only APIs."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from .events import parse_event
from .formatting import format_email
from .store import notification_key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    preview = sub.add_parser("preview", help="Render an event without sending it")
    preview.add_argument("event", type=Path)
    preview.add_argument("--report", type=Path, help="The saved briefing.md, for a ready event")
    inspect = sub.add_parser("inspect", help="Read a notification record from DynamoDB")
    inspect.add_argument("event_id")
    inspect.add_argument("--recipient", required=True)
    inspect.add_argument("--table", default="finbot-notifications-prod")
    inspect.add_argument("--region", default="us-east-1")
    args = parser.parse_args()
    if args.command == "preview":
        event, report = parse_event(args.event.read_text("utf-8")), None
        if args.report:
            data = args.report.read_bytes()
            if event["report"] and sha256(data).hexdigest() != event["report"]["sha256"]:
                parser.error("The report does not match the event's hash")
            report = data.decode("utf-8")
        elif event["report"]:
            parser.error("A ready event needs --report")
        subject, body = format_email(event, report)
        print("Subject: " + subject + "\n\n" + body)
    else:
        import boto3
        table = boto3.resource("dynamodb", region_name=args.region).Table(args.table)
        record = table.get_item(Key={"pk": notification_key(args.event_id, args.recipient)}, ConsistentRead=True).get("Item")
        print(json.dumps(record, default=str, indent=2))


if __name__ == "__main__":
    main()
