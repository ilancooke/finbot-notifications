import json
import os
from pathlib import Path

from finbot_notifications.config import Settings


def load_settings(path=None):
    root = Path(__file__).resolve().parents[2]
    config = Path(path if path is not None else os.environ.get("FINBOT_NOTIFICATIONS_CONFIG", root / "infra/cdk/config.prod.json"))
    if not config.is_file():
        raise ValueError("Private production config is missing. Copy infra/cdk/config.example.json to "
                         "infra/cdk/config.prod.json and configure it, or explicitly set FINBOT_NOTIFICATIONS_CONFIG.")
    value = json.loads(config.read_text())
    enabled = value.pop("consumption_enabled")
    if type(enabled) is not bool:
        raise ValueError("consumption_enabled must be a boolean")
    return Settings.from_dict(value), enabled


def main():
    from aws_cdk import App, Environment
    from .stack import NotificationsStack

    root = Path(__file__).resolve().parents[2]
    settings, enabled = load_settings()
    asset = root / "build/lambda"
    if not (asset / "finbot_notifications/handler.py").is_file():
        raise ValueError("Run scripts/build_lambda.py before synthesis")
    app = App()
    NotificationsStack(app, settings.stack_name, settings=settings, asset_path=asset,
        consumption_enabled=enabled, env=Environment(account=settings.account, region=settings.region))
    app.synth()


if __name__ == "__main__":
    main()
