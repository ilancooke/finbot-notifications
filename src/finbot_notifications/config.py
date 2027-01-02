"""Explicit pilot settings shared by local preview, infrastructure and runtime."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re


def timestamp(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("Expected a UTC timestamp ending in Z")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    return parsed.astimezone(timezone.utc)


def utc_text(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Settings:
    account: str
    region: str
    recipient: str
    source_topic_arn: str
    report_bucket: str
    live_after: str
    tickers: tuple[str, ...] = ()
    daily_limit: int = 50
    max_attempts: int = 5
    stack_name: str = "finbot-notifications-prod"

    def __post_init__(self):
        if not re.fullmatch(r"\d{12}", self.account) or not re.fullmatch(r"[a-z]{2}-[a-z]+-\d", self.region):
            raise ValueError("Explicit AWS account/region required")
        if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", self.recipient):
            raise ValueError("Invalid recipient")
        if not re.fullmatch(rf"arn:aws:sns:{self.region}:{self.account}:[A-Za-z0-9_-]+", self.source_topic_arn):
            raise ValueError("Source SNS topic must match account and region")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.report_bucket):
            raise ValueError("Invalid report bucket")
        timestamp(self.live_after)
        if type(self.daily_limit) is not int or not 1 <= self.daily_limit <= 1000:
            raise ValueError("Daily limit must be between 1 and 1000")
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 5:
            raise ValueError("Attempt limit must be between 1 and 5")
        if not isinstance(self.tickers, tuple) or any(not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,29}", t) for t in self.tickers):
            raise ValueError("Tickers must be canonical uppercase symbols; empty means all")
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", self.stack_name):
            raise ValueError("Invalid stack name")

    @classmethod
    def from_dict(cls, value):
        if "tickers" in value and not isinstance(value["tickers"], (list, tuple)):
            raise ValueError("tickers must be an array, not a string")
        return cls(**{**value, "tickers": tuple(value.get("tickers", ()))})
