"""Consumer-owned validation of the producer's published earnings contract."""
from importlib.resources import files
import json
import re

from jsonschema import Draft202012Validator

from .config import timestamp

SCHEMA = json.loads(files("finbot_notifications").joinpath("schemas/earnings_extracted_v1.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA)


def parse_event(text):
    if not isinstance(text, str) or len(text.encode("utf-8")) > 128 * 1024:
        raise ValueError("Event exceeds notification input bound")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    event = json.loads(text, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON")))
    if not VALIDATOR.is_valid(event):
        raise ValueError("Invalid earnings.extracted 1.0 event")
    issuer = event["issuer"]
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,29}", issuer["ticker"]):
        raise ValueError("Invalid ticker")
    if len(issuer["company_name"]) > 300 or any(ord(c) < 32 or ord(c) == 127 for c in issuer["company_name"]):
        raise ValueError("Invalid company name")
    for row in event["extraction"]["reported_diluted_eps"] + event["extraction"]["adjusted_diluted_eps"]:
        if len(row["value"]) > 40 or (row["fiscal_quarter"] is not None and type(row["fiscal_quarter"]) is not int) or type(row["fiscal_year"]) is not int:
            raise ValueError("Invalid EPS observation")
    start = timestamp(event["extraction_started_at"])
    end = timestamp(event["extraction_completed_at"])
    created = timestamp(event["created_at"])
    filed = timestamp(event["source"]["filed_at"])
    ready = timestamp(event["source"]["ready_at"])
    if "discovered_at" in event["source"]:
        discovered = timestamp(event["source"]["discovered_at"])
        if not filed <= discovered <= ready:
            raise ValueError("Invalid discovery timestamp ordering")
    if not filed <= ready <= start <= end <= created:
        raise ValueError("Invalid event timestamp ordering")
    return event


def canonical(event):
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
