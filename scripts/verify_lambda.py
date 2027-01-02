"""Run with Python -I -S: only the packaged asset supplies third-party/application imports."""
import argparse
import importlib
from pathlib import Path
import platform
import socket
import sys


def verify(asset, examples, *, native=False):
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
    for status in ("ready", "skipped", "failed"):
        event = parse_event((Path(examples) / f"{status}.json").read_text("utf-8"))
        report = (Path(examples) / "briefing.md").read_text("utf-8") if status == "ready" else None
        subject, body = format_email(event, report)
        if event["filing"]["ticker"] not in subject or "https://www.sec.gov/" not in body:
            raise ValueError("Packaged synthetic preview failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", type=Path)
    parser.add_argument("examples", type=Path)
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    verify(args.asset, args.examples, native=args.native)
    print("Packaged imports, schema and offline preview verified")
