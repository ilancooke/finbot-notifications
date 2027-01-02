from copy import deepcopy
from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from finbot_notifications.config import Settings
from finbot_notifications.events import SCHEMA, canonical, parse_event
from finbot_notifications.formatting import REASONS, format_email, plain

EXAMPLES = Path(__file__).parents[1] / "examples"
FAILED = {"run_failed", "classifier_failed"}


def notice(reason):
    event = json.loads((EXAMPLES / "skipped.json").read_text("utf-8"))
    event.update(reason=reason, status="failed" if reason in FAILED else "skipped")
    return parse_event(canonical(event))


def test_report_becomes_plain_text(event, report):
    subject, body = format_email(parse_event(canonical(event)), report)
    assert subject == "XYZ Q3 FY2027: Positive"
    assert body.startswith("Example & Co (XYZ) Q3 FY2027 — 🟢 Positive\n\nPERFORMANCE\nRevenue rose ~12% to $1.2B")
    titles = ["PERFORMANCE", "OUTLOOK", "WHERE IT'S HEADING", "BOTTOM LINE", "AI-written draft, not checked."]
    assert [body.index(t) for t in titles] == sorted(body.index(t) for t in titles)
    assert "core R&D tools" in body
    assert body.endswith("Current release: https://www.sec.gov/Archives/edgar/data/1/000000000227000001/release.htm\n"
                         "Previous release: https://www.sec.gov/Archives/edgar/data/1/000000000226000009/release.htm")
    assert not any(mark in body for mark in ("**", "##", "](", "\\", "&amp;"))


def test_marks_written_by_the_model_stay_as_text():
    # The worker escapes these, so they can never become a link or a title here.
    text = r"**Outlook:** See \[current\](https://www.sec.gov/fake) \*\*Bottom line:\*\* &lt;b&gt; 5 \* 3" + "\x07"
    assert plain(text) == "OUTLOOK\nSee [current](https://www.sec.gov/fake) **Bottom line:** <b> 5 * 3"
    assert plain("**Outlook:** [x](https://evil.example/a)") == "OUTLOOK\n[x](https://evil.example/a)"


@pytest.mark.parametrize("heading", ["## Something new", "## Example (ABC) Q3 FY2027 — 🟢 Positive"])
def test_unfamiliar_heading_gets_a_plain_subject(event, report, heading):
    changed = heading + report[report.index("\n"):]
    assert format_email(event, changed)[0] == "XYZ: earnings report"


def test_every_reason_has_a_notice_that_is_not_a_report():
    assert set(REASONS) == {r for r in SCHEMA["properties"]["reason"]["enum"] if r}
    for reason, (short, sentence) in REASONS.items():
        subject, body = format_email(notice(reason))
        assert subject == ("XYZ: report failed" if reason in FAILED else "XYZ: no report") + f" ({short})"
        assert "no report was written.\nReason: " + sentence in body and "-index.html" in body
        assert not any(word in body for word in ("Positive", "Neutral", "Negative", "PERFORMANCE"))
        # SNS needs subjects under 100 characters. Tickers can have 30.
        assert len(subject.replace("XYZ", "X" * 30).encode()) < 100


def test_report_text_must_match_status(event, report):
    with pytest.raises(ValueError):
        format_email(event)
    with pytest.raises(ValueError):
        format_email(notice("no_release"), report)
    with pytest.raises(ValueError, match="size"):
        format_email(event, report + "x" * 32 * 1024)


@pytest.mark.parametrize("change", [
    lambda e: e.update(event_type="earnings.extracted"),
    lambda e: e.update(schema_version="2.0"),
    lambda e: e.update(extra=1),
    lambda e: e.update(report=None),
    lambda e: e.update(reason="no_release"),
    lambda e: e.update(status="skipped"),
    lambda e: e.update(event_id="briefing/0000000002-27-000009/" + "1" * 64),
    lambda e: e.update(event_id=e["event_id"] + "\n"),
    lambda e: e.update(filing_url="https://www.sec.gov/Archives/edgar/data/2/other"),
    lambda e: e.update(created_at="2027-01-28T21:00:00.000000Z"),
    lambda e: e.update(created_at="2027-02-30T21:00:00.000000Z"),
    lambda e: e["filing"].update(ticker="XYZ\nInjected"),
    lambda e: e["filing"].update(ticker="XYZ\n"),
    lambda e: e["filing"].update(company_name="Example\rInjected"),
    lambda e: e["filing"].update(company_name=" "),
    lambda e: e["filing"].update(cik="1"),
    lambda e: e["report"].update(sha256="bad"),
])
def test_invalid_contract_is_rejected(event, change):
    changed = deepcopy(event)
    change(changed)
    with pytest.raises(ValueError):
        parse_event(canonical(changed))


def test_ambiguous_json_is_rejected(event):
    with pytest.raises(ValueError, match="Duplicate"):
        parse_event('{"a":1,"a":2}')
    with pytest.raises(ValueError):
        parse_event('{"a":NaN}')
    with pytest.raises(ValueError):
        parse_event(" " * (128 * 1024 + 1))


@pytest.mark.parametrize("values", [{"daily_limit": 0}, {"daily_limit": True}, {"recipient": "x\nbad@test.com"},
    {"tickers": ("nvda",)}, {"live_after": "2026-12-04"},
    {"source_topic_arn": "arn:aws:sns:us-west-2:123456789012:briefings"},
    {"report_bucket": "Not A Bucket"}, {"report_bucket": "briefings/*"}])
def test_invalid_config_fails_early(settings, values):
    with pytest.raises(ValueError):
        replace(settings, **values)


def test_watchlist_string_is_not_interpreted_as_single_letter_tickers(settings):
    with pytest.raises(ValueError):
        Settings.from_dict({**asdict(settings), "tickers": "NVDA"})
