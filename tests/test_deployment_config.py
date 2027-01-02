import json
import subprocess
import sys
from pathlib import Path

import pytest

from infra.cdk.app import load_settings
from scripts.build_lambda import zip_asset

ROOT = Path(__file__).parents[1]
EXAMPLE = json.loads((ROOT / "infra/cdk/config.example.json").read_text())


def test_without_private_settings_only_the_example_is_used():
    settings, enabled = load_settings({})
    assert (settings.recipient, settings.account, enabled) == ("pilot@example.test", "123456789012", False)


def test_private_settings_replace_the_example_and_are_checked():
    settings, enabled = load_settings({"NOTIFICATIONS_CONFIG_JSON": json.dumps(
        {**EXAMPLE, "recipient": "operator@example.test", "consumption_enabled": True})})
    assert (settings.recipient, enabled) == ("operator@example.test", True)
    for wrong in ({"consumption_enabled": "yes"}, {"recipient": "nobody"}, {"unknown": 1}):
        with pytest.raises((TypeError, ValueError)):
            load_settings({"NOTIFICATIONS_CONFIG_JSON": json.dumps({**EXAMPLE, **wrong})})


def test_private_values_are_hidden_in_the_public_log():
    private = {**EXAMPLE, "recipient": "operator@example.test", "report_bucket": "private-bucket"}
    output = subprocess.run([sys.executable, "-m", "scripts.mask_config"], cwd=ROOT, check=True, capture_output=True, text=True,
                            env={"NOTIFICATIONS_CONFIG_JSON": json.dumps(private)}).stdout
    for value in ("operator@example.test", "private-bucket", EXAMPLE["account"], EXAMPLE["source_topic_arn"]):
        assert "::add-mask::" + value in output.splitlines()


def test_the_same_files_give_the_same_package(tmp_path):
    asset = tmp_path / "asset"
    (asset / "package").mkdir(parents=True)
    (asset / "package/file.py").write_text("pass\n")
    first, second = tmp_path / "a.zip", tmp_path / "b.zip"
    zip_asset(asset, first)
    (asset / "package/file.py").touch()
    zip_asset(asset, second)
    assert first.read_bytes() == second.read_bytes()
