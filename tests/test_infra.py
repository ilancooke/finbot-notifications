from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile

os.environ.setdefault("JSII_RUNTIME_PACKAGE_CACHE", str(Path(tempfile.gettempdir()) / "finbot-notifications-jsii"))

from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template
import pytest

from infra.cdk.access import OLD_SOURCE, SUBJECT, AccessStack
from infra.cdk.stack import NotificationsStack
from scripts.deploy_route import route


def synth(tmp_path, settings, content=b"zip", **options):
    asset = tmp_path / "lambda.zip"
    asset.write_bytes(content)
    return Template.from_stack(NotificationsStack(App(), settings.stack_name, settings=settings, asset=asset,
        env=Environment(account=settings.account, region=settings.region), **options))


@pytest.fixture
def template(tmp_path, settings):
    return synth(tmp_path, settings)


@pytest.fixture
def access(settings):
    return Template.from_stack(AccessStack(App(), "access", settings=settings,
        env=Environment(account=settings.account, region=settings.region)))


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
    assert any(s["Action"] == "s3:GetObject" for s in statements)
    for statement in statements:
        assert statement["Resource"] != "*"
        if "s3:" in json.dumps(statement):
            assert statement["Action"] == "s3:GetObject"
            assert statement["Resource"] == "arn:aws:s3:::briefings-example/reports/*/run/briefing.md"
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
    template = synth(tmp_path, settings, consumption_enabled=True)
    template.has_resource_properties("AWS::Lambda::EventSourceMapping", {"Enabled": True})
    template.has_resource_properties("AWS::Events::Rule", {"State": "ENABLED"})


def test_deployed_resources_keep_their_names_so_nothing_is_replaced(template):
    """Logical IDs in production. Changing one would recreate the table, a queue or the confirmed email subscription."""
    resources = template.to_json()["Resources"]
    for name, kind in json.loads((Path(__file__).parent / "kept_logical_ids.json").read_text()).items():
        assert resources[name]["Type"] == kind
    (version,) = [r for r in resources.values() if r["Type"] == "AWS::Lambda::Version"]
    assert version["DeletionPolicy"] == version["UpdateReplacePolicy"] == "Retain"


def test_both_triggers_use_the_released_version(template):
    (alias,) = template.find_resources("AWS::Lambda::Alias")
    (mapping,) = template.find_resources("AWS::Lambda::EventSourceMapping").values()
    (rule,) = template.find_resources("AWS::Events::Rule").values()
    assert mapping["Properties"]["FunctionName"] == rule["Properties"]["Targets"][0]["Arn"] == {"Ref": alias}


def test_only_new_code_deploys_by_itself(tmp_path, settings):
    def build(content, **changes):
        return synth(tmp_path, replace(settings, **changes), content).to_json()
    old = build(b"one")
    assert route(None, old)[0] == "infrastructure"
    assert route(old, build(b"one")) == ("none", [])
    assert route(old, build(b"two")) == ("code", ["worker code"])
    assert route(old, build(b"two", daily_limit=10)) == ("infrastructure", ["Worker11F36D0F"])
    found, changed = route(old, build(b"one", source_topic_arn="arn:aws:sns:us-east-1:123456789012:other"))
    assert found == "infrastructure" and "EarningsSubscription" in changed
    more = json.loads(json.dumps(old))
    (version,) = [r for r in more["Resources"].values() if r["Type"] == "AWS::Lambda::Version"]
    version["Properties"]["Description"] = "changed"
    assert route(old, more) == ("infrastructure", ["Version"])


def statements(template, kind):
    return [s for p in template.find_resources(kind).values() for s in p["Properties"]["PolicyDocument"]["Statement"]]


def listed(value):
    return value if isinstance(value, list) else [value]


def test_worker_permissions_fit_inside_their_limit(template, access):
    limit = {a for s in statements(access, "AWS::IAM::ManagedPolicy") for a in listed(s["Action"])}
    used = {a for s in statements(template, "AWS::IAM::Policy") for a in listed(s["Action"])}
    assert used <= limit
    assert all("*" != s["Resource"] for s in statements(access, "AWS::IAM::ManagedPolicy"))
    (role,) = template.find_resources("AWS::IAM::Role").values()
    (boundary,) = access.find_resources("AWS::IAM::ManagedPolicy").values()
    assert role["Properties"]["PermissionsBoundary"].endswith(":policy/" + boundary["Properties"]["ManagedPolicyName"])


def test_only_this_repositorys_environments_can_deploy(access):
    roles = {r["Properties"]["RoleName"]: r["Properties"] for r in access.find_resources("AWS::IAM::Role").values()}
    assert set(roles) == {"finbot-notifications-deploy", "finbot-notifications-builder"}
    (trust,) = roles["finbot-notifications-deploy"]["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Condition"]["StringEquals"] == {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": [SUBJECT + ":environment:production", SUBJECT + ":environment:production-infrastructure"]}


def test_deploy_roles_stay_inside_this_stack(access, settings):
    shared = {"lambda:GetEventSourceMapping", "lambda:ListEventSourceMappings", "logs:DescribeLogGroups", "cloudwatch:DescribeAlarms"}
    connect = {"sns:GetSubscriptionAttributes", "sns:SetSubscriptionAttributes", "sns:ListSubscriptionsByTopic", "sns:Unsubscribe"}
    for s in statements(access, "AWS::IAM::Policy"):
        if s["Effect"] == "Deny":
            assert {"dynamodb:GetItem", "dynamodb:DeleteTable", "sns:Publish"} <= set(s["Action"])
            continue
        actions, resources = set(listed(s["Action"])), listed(s["Resource"])
        if resources == ["*"]:
            assert actions <= shared or "function:" + settings.stack_name in json.dumps(s["Condition"])
        elif settings.source_topic_arn in resources:
            # Another package's topic: connect this queue and nothing else.
            assert actions <= connect or (actions == {"sns:Subscribe"} and s["Condition"]["StringEquals"]["sns:Endpoint"].endswith(":finbot-notifications-prod-earnings"))
            assert all(r.startswith(settings.source_topic_arn) or OLD_SOURCE in r for r in resources)
        else:
            assert all("finbot-notifications" in json.dumps(r) or "Archive" in json.dumps(r) or "Builder" in json.dumps(r) for r in resources), s
        if actions & {"iam:CreateRole", "iam:PutRolePolicy"}:
            assert "iam:PermissionsBoundary" in json.dumps(s["Condition"])
        assert "iam:*" not in actions and "iam:DeleteRolePermissionsBoundary" not in actions


def test_earlier_release_records_cannot_be_overwritten(access):
    (bucket,) = access.find_resources("AWS::S3::Bucket")
    assert bucket == "ArchiveDA4CB258"  # the name in production
    (deny,) = [s for s in statements(access, "AWS::S3::BucketPolicy") if s.get("Sid") == "RequireCreateOnlyWrites"]
    assert deny["Effect"] == "Deny" and len(deny["Resource"]) == 3
    (write,) = [s for s in statements(access, "AWS::IAM::Policy") if "s3:PutObject" in listed(s["Action"])]
    assert json.dumps(write["Resource"]).count("/assets/*") == 1
