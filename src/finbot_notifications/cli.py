"""Local preview is offline. Inspection uses AWS read-only APIs."""
import argparse
from datetime import datetime, timezone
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
    inspect = sub.add_parser("inspect", help="Read a notification record from DynamoDB")
    inspect.add_argument("event_id")
    inspect.add_argument("--recipient", required=True)
    inspect.add_argument("--table", default="finbot-notifications-prod")
    inspect.add_argument("--region", default="us-east-1")
    args = parser.parse_args()
    if args.command == "preview":
        subject, body = format_email(parse_event(args.event.read_text()), datetime.now(timezone.utc))
        print("Subject: " + subject + "\n\n" + body)
    else:
        import boto3
        table = boto3.resource("dynamodb", region_name=args.region).Table(args.table)
        record = table.get_item(Key={"pk": notification_key(args.event_id, args.recipient)}, ConsistentRead=True).get("Item")
        print(json.dumps(record, default=str, indent=2))


if __name__ == "__main__":
    main()
