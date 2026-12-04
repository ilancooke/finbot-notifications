import json
from pathlib import Path

import pytest

from infra.cdk.app import load_settings


def test_explicit_example_synth_uses_only_synthetic_settings():
    path = Path(__file__).parents[1] / "infra/cdk/config.example.json"
    settings, enabled = load_settings(path)
    assert settings.recipient == "pilot@example.test"
    assert settings.account == "123456789012"
    assert enabled is False


def test_missing_private_config_fails_without_falling_back(tmp_path, monkeypatch):
    monkeypatch.setenv("FINBOT_NOTIFICATIONS_CONFIG", str(tmp_path / "config.prod.json"))
    with pytest.raises(ValueError, match="Private production config is missing"):
        load_settings()


def test_explicit_private_path_is_respected(tmp_path, monkeypatch):
    value = json.loads((Path(__file__).parents[1] / "infra/cdk/config.example.json").read_text())
    value["recipient"] = "operator@example.test"
    path = tmp_path / "config.local.json"
    path.write_text(json.dumps(value))
    monkeypatch.setenv("FINBOT_NOTIFICATIONS_CONFIG", str(path))
    settings, _ = load_settings()
    assert settings.recipient == "operator@example.test"
