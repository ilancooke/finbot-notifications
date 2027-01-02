"""Hide the private settings in this job's public GitHub log."""
from infra.cdk.app import load_settings

settings, _ = load_settings()
for value in (settings.account, settings.recipient, settings.source_topic_arn, settings.report_bucket):
    print("::add-mask::" + value)
