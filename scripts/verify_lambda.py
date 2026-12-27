"""Run with Python -I -S: only the packaged asset supplies third-party/application imports."""
import argparse
from datetime import datetime, timezone
import importlib
from pathlib import Path
import platform
import socket
import sys


def verify(asset, fixture, *, native=False):
    if native and (sys.version_info[:2] != (3, 13) or platform.system() != "Linux"
                   or platform.machine() not in ("x86_64", "AMD64")):
        raise ValueError("Native verification requires Linux x86-64 / Python 3.13")
    asset = Path(asset).resolve()
    sys.path[:] = [str(asset)] + [p for p in sys.path if p and "site-packages" not in p and Path(p).resolve() != Path.cwd()]
    def forbidden(*args, **kwargs):
        raise AssertionError("Asset verification must be offline")
    socket.socket.connect = forbidden
    socket.create_connection = forbidden
    for name in ("boto3", "jsonschema", "rpds", "finbot_notifications.handler", "finbot_notifications.events",
                 "finbot_notifications.formatting"):
        module = importlib.import_module(name)
        if not Path(module.__file__).resolve().is_relative_to(asset):
            raise ValueError("Import escaped the packaged asset")
    from finbot_notifications.events import parse_event, SCHEMA
    from finbot_notifications.formatting import format_email
    assert SCHEMA["properties"]["schema_version"]
    event = parse_event(Path(fixture).read_text())
    subject, body = format_email(event, datetime(2026, 12, 1, tzinfo=timezone.utc))
    if event["issuer"]["ticker"] not in subject or event["event_id"] not in body:
        raise ValueError("Packaged synthetic preview failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    verify(args.asset, args.fixture, native=args.native)
    print("Packaged imports, schema and offline preview verified")
