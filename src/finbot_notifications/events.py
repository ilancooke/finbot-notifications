"""Check briefing.finished events. The schema is this package's own copy of the worker's contract."""
from importlib.resources import files
import json
import re

from jsonschema import Draft202012Validator

from .config import timestamp

SCHEMA = json.loads(files("finbot_notifications").joinpath("schemas/briefing_finished_v1.json").read_text("utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)
MAX_BYTES = 128 * 1024


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return dict(pairs)


def _not_finite(_):
    raise ValueError("Non-finite JSON")


def parse_event(text):
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Event exceeds notification input bound")
    event = json.loads(text, object_pairs_hook=_unique, parse_constant=_not_finite)
    if not VALIDATOR.is_valid(event):
        raise ValueError("Invalid briefing.finished 1.0 event")
    filing = event["filing"]
    accession, name = filing["filing_id"], filing["company_name"]
    # fullmatch, because "$" in a schema pattern also allows a trailing line break.
    for value, pattern in ((filing["ticker"], r"[A-Z0-9][A-Z0-9.\-]{0,29}"), (filing["cik"], r"[0-9]{10}"),
                           (accession, r"[0-9]{10}-[0-9]{2}-[0-9]{6}")):
        if not re.fullmatch(pattern, value):
            raise ValueError("Invalid filing identity")
    if not name.strip() or len(name) > 300 or not name.isprintable():
        raise ValueError("Invalid company name")
    if event["event_id"] != f"briefing/{accession}/{filing['snapshot_id']}":
        raise ValueError("Event ID does not match its filing")
    if event["filing_url"] != (f"https://www.sec.gov/Archives/edgar/data/{int(filing['cik'])}/"
                               f"{accession.replace('-', '')}/{accession}-index.html"):
        raise ValueError("Filing link does not match its filing")
    if timestamp(filing["filed_at"]) > timestamp(event["created_at"]):
        raise ValueError("Invalid event timestamp ordering")
    return event


def canonical(event):
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
