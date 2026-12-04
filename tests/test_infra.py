from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile

os.environ.setdefault("JSII_RUNTIME_PACKAGE_CACHE", str(Path(tempfile.gettempdir()) / "finbot-notifications-jsii"))

from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template
import pytest

from infra.cdk.stack import NotificationsStack


@pytest.fixture
def template(tmp_path, settings):
    asset = tmp_path / "asset"
    asset.mkdir()
    (asset / "handler.py").write_text("def handler(event, context): return {}\n")
    app = App(outdir=str(tmp_path / "assembly"))
    stack = NotificationsStack(app, settings.stack_name, settings=settings, asset_path=asset,
        env=Environment(account=settings.account, region=settings.region))
    return Template.from_stack(stack)


def test_disabled_initial_deployment_and_bounded_worker(template):
    template.has_resource_properties("AWS::Lambda::EventSourceMapping", {"Enabled": False, "BatchSize": 1,
        "FunctionResponseTypes": ["ReportBatchItemFailures"], "ScalingConfig": {"MaximumConcurrency": 2}})
    template.has_resource_properties("AWS::Events::Rule", {"State": "DISABLED", "ScheduleExpression": "rate(1 minute)"})
    template.has_resource_properties("AWS::Lambda::Function", {"Runtime": "python3.13", "Timeout": 60,
        "MemorySize": 256, "ReservedConcurrentExecutions": Match.absent()})
    template.has_resource_properties("AWS::SQS::Queue", {"VisibilityTimeout": 360,
        "MessageRetentionPeriod": 1209600, "SqsManagedSseEnabled": True,
        "RedrivePolicy": Match.object_like({"maxReceiveCount": 5})})


def test_owned_resources_and_confirmed_email_destination(template, settings):
    template.resource_count_is("AWS::SNS::Topic", 1)
    template.resource_count_is("AWS::SQS::Queue", 4)
    template.resource_count_is("AWS::DynamoDB::Table", 1)
    template.resource_count_is("AWS::S3::Bucket", 0)
    template.resource_count_is("AWS::SES::EmailIdentity", 0)
    template.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": settings.recipient,
        "RedrivePolicy": Match.any_value()})
    template.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "sqs", "TopicArn": settings.source_topic_arn,
        "RawMessageDelivery": False, "RedrivePolicy": Match.any_value()})
    template.has_resource("AWS::DynamoDB::Table", {"DeletionPolicy": "Retain", "Properties": Match.object_like({
        "BillingMode": "PAY_PER_REQUEST", "DeletionProtectionEnabled": True, "TimeToLiveSpecification": Match.absent()})})


def test_worker_permissions_are_scoped_to_own_resources(template):
    statements = [s for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]]
    assert statements
    for statement in statements:
        assert statement["Resource"] != "*"
        assert "ses:" not in json.dumps(statement)
        assert "secretsmanager:" not in json.dumps(statement)
        assert "dynamodb:Scan" not in json.dumps(statement)
    allowed_queues = [s for p in template.find_resources("AWS::SQS::QueuePolicy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"] if s["Effect"] == "Allow"]
    assert len(allowed_queues) == 3
    assert all("aws:SourceAccount" in s["Condition"]["StringEquals"] for s in allowed_queues)
    assert all("aws:SourceArn" in s["Condition"]["ArnEquals"] for s in allowed_queues)


def test_operational_alarms_and_retained_history(template):
    template.resource_count_is("AWS::CloudWatch::Alarm", 6)
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 30})
    template.has_resource_properties("AWS::DynamoDB::Table", {
        "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
        "GlobalSecondaryIndexes": [Match.object_like({"IndexName": "DueWork", "Projection": {"ProjectionType": "KEYS_ONLY"}})]})
    grants = [s for p in template.find_resources("AWS::SNS::TopicPolicy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"] if s["Effect"] == "Allow"]
    assert len(grants) == 6
    assert all(s["Principal"] == {"Service": "cloudwatch.amazonaws.com"} for s in grants)
    assert all("aws:SourceAccount" in s["Condition"]["StringEquals"] for s in grants)
    assert all("aws:SourceArn" in s["Condition"]["ArnEquals"] for s in grants)


def test_explicit_activation_enables_both_paths(tmp_path, settings):
    asset = tmp_path / "asset"
    asset.mkdir()
    (asset / "handler.py").write_text("def handler(event, context): return {}\n")
    app = App(outdir=str(tmp_path / "assembly"))
    stack = NotificationsStack(app, settings.stack_name, settings=settings, asset_path=asset, consumption_enabled=True,
        env=Environment(account=settings.account, region=settings.region))
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::Lambda::EventSourceMapping", {"Enabled": True})
    template.has_resource_properties("AWS::Events::Rule", {"State": "ENABLED"})
