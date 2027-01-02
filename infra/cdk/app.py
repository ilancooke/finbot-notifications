"""cdk synth entry point. FINBOT_STACK=access selects the access stack; the default is the service."""
import json
import os
from pathlib import Path

from finbot_notifications.config import Settings

ROOT = Path(__file__).resolve().parents[2]


def load_settings(env=os.environ):
    """Private values come from a GitHub secret. Without it, use the example, which cannot deploy anywhere real."""
    value = json.loads(env.get("NOTIFICATIONS_CONFIG_JSON") or (ROOT / "infra/cdk/config.example.json").read_text("utf-8"))
    enabled = value.pop("consumption_enabled")
    if type(enabled) is not bool:
        raise ValueError("consumption_enabled must be a boolean")
    return Settings.from_dict(value), enabled


def main(env=os.environ):
    from aws_cdk import App, Environment
    from .access import AccessStack
    from .stack import NotificationsStack

    settings, enabled = load_settings(env)
    app, place = App(), Environment(account=settings.account, region=settings.region)
    if env.get("FINBOT_STACK") == "access":
        AccessStack(app, "finbot-notifications-delivery-access", settings=settings, env=place)
    else:
        asset = ROOT / "build/lambda.zip"
        if not asset.is_file():
            raise SystemExit("Run scripts/build_lambda.py first")
        NotificationsStack(app, settings.stack_name, settings=settings, asset=asset, consumption_enabled=enabled, env=place)
    app.synth()


if __name__ == "__main__":
    main()
