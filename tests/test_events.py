from copy import deepcopy
from dataclasses import asdict, replace
import json

import pytest

from finbot_notifications.config import Settings
from finbot_notifications.events import canonical, parse_event
from finbot_notifications.formatting import format_email


@pytest.mark.parametrize('version', [1, 2, 3, 4])
def test_contract_preserves_decimal_strings_and_source_links(event, clock, version):
    event['processing']['preparation_version'] = f'filing-html-text-images-v{version}'
    event['processing']['prompt_version'] = 'eps-v6' if version < 3 else 'eps-v7'
    event['processing']['extraction_config_version'] = (f'eps-openai-luna-v6-v{version}' if version < 3 else f'eps-openai-luna-v7-v{version - 2}')
    parsed = parse_event(canonical(event))
    subject, body = format_email(parsed, clock.now())
    assert subject == "NVDA | FY2027 Q3 | Earnings extracted"
    assert "Reported diluted EPS: 2.70 USD (FY2027 Q3)" in body
    assert "Adjusted diluted EPS: 2.68 USD (FY2027 Q3)" in body
    assert "/1045810/000104581026000088/0001045810-26-000088-index.html" in body
    assert "Finbot discovery: unavailable in this event." in body
    assert "SNS acceptance is recorded separately" in body
    assert "beat" not in body.lower()


def test_discovery_is_preserved_and_displayed_in_chronological_order(event, clock):
    event['source']['discovered_at'] = event['source']['filed_at']
    parsed = parse_event(canonical(event))
    assert parsed == event
    _, body = format_email(parsed, clock.now())
    labels = ['SEC acceptance:', 'Finbot discovery (first observed on EDGAR):', 'Documents ready:',
              'Extraction started:', 'Extraction completed:', 'Earnings event created:', 'Notification prepared:']
    positions = [body.index(label) for label in labels]
    assert positions == sorted(positions)
    assert f"{labels[1]} {event['source']['discovered_at']}" in body
    assert 'unavailable' not in body


def test_annual_eps_and_missing_adjusted_are_explicit(event, clock):
    event["extraction"]["adjusted_diluted_eps"] = []
    event["extraction"]["reported_diluted_eps"][0].update(period_type="annual", fiscal_quarter=None)
    subject, body = format_email(parse_event(canonical(event)), clock.now())
    assert "FY2027 annual" in subject
    assert "Adjusted diluted EPS: not extracted" in body


@pytest.mark.parametrize("change", [
    lambda e: e.update(event_type="other"),
    lambda e: e.update(schema_version="2.0"),
    lambda e: e['processing'].update(preparation_version='filing-html-text-images-v999'),
    lambda e: e['processing'].update(prompt_version='eps-v999'),
    lambda e: e["issuer"].update(ticker="NVDA\nInjected"),
    lambda e: e["issuer"].update(company_name="NVIDIA\rInjected"),
    lambda e: e["source"].update(filed_at="2026-11-17T21:20:51"),
    lambda e: e["source"].update(discovered_at=None),
    lambda e: e["source"].update(discovered_at="2026-11-17T21:20:51"),
    lambda e: e["source"].update(discovered_at="2026-02-30T21:20:51.000000Z"),
    lambda e: e["source"].update(discovered_at="2026-11-16T00:00:00.000000Z"),
    lambda e: e["source"].update(discovered_at=e["extraction_completed_at"]),
    lambda e: e.update(extraction_completed_at="2026-11-17T21:00:00Z"),
    lambda e: e["extraction"]["reported_diluted_eps"][0].update(value=2.70),
    lambda e: e["extraction"]["reported_diluted_eps"][0].update(fiscal_year=True),
    lambda e: e["extraction"].update(reported_diluted_eps=[], adjusted_diluted_eps=[]),
])
def test_invalid_contract_is_rejected(event, change):
    change(event)
    with pytest.raises(ValueError):
        parse_event(canonical(event))


def test_ambiguous_json_is_rejected(event):
    with pytest.raises(ValueError, match="Duplicate"):
        parse_event('{"a":1,"a":2}')
    with pytest.raises(ValueError):
        parse_event('{"a":NaN}')
    with pytest.raises(ValueError):
        parse_event(" " * (128 * 1024 + 1))


@pytest.mark.parametrize("values", [{"daily_limit": 0}, {"daily_limit": True}, {"recipient": "x\nbad@test.com"},
    {"tickers": ("nvda",)}, {"live_after": "2026-12-04"},
    {"source_topic_arn": "arn:aws:sns:us-west-2:123456789012:earnings"}])
def test_invalid_config_fails_early(settings, values):
    with pytest.raises(ValueError):
        replace(settings, **values)


def test_watchlist_string_is_not_interpreted_as_single_letter_tickers(settings):
    with pytest.raises(ValueError):
        Settings.from_dict({**asdict(settings), "tickers": "NVDA"})
