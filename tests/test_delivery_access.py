"""Inspect synthesized access boundaries; effective live enforcement is a rollout prerequisite."""
from copy import deepcopy
import json
from pathlib import Path

from aws_cdk import App, Environment
from aws_cdk.assertions import Template
import pytest

from infra.cdk.delivery_access import DeliveryAccessStack
from scripts.prepare_delivery_setup import prepare

ROOT = Path(__file__).parents[1]


@pytest.fixture
def access(tmp_path):
    setup = json.loads((ROOT / "infra/delivery/setup.example.json").read_text())
    app = App(outdir=str(tmp_path / "access"))
    stack = DeliveryAccessStack(app, "finbot-notifications-delivery-access", setup=setup,
        env=Environment(account=setup["account"], region=setup["region"]))
    return Template.from_stack(stack).to_json()


def statements(access, role_name):
    role_id = next(k for k, v in access["Resources"].items()
        if v["Type"] == "AWS::IAM::Role" and v["Properties"]["RoleName"] == role_name)
    return [s for p in access["Resources"].values() if p["Type"] == "AWS::IAM::Policy"
        and p["Properties"]["Roles"] == [{"Ref": role_id}] for s in p["Properties"]["PolicyDocument"]["Statement"]]


def actions(statement):
    return {statement["Action"]} if isinstance(statement["Action"], str) else set(statement["Action"])


def test_oidc_three_separate_exact_environment_subjects(access):
    trusts = [v["Properties"]["AssumeRolePolicyDocument"] for v in access["Resources"].values()
              if v["Type"] == "AWS::IAM::Role" and "delivery-" in v["Properties"]["RoleName"]]
    assert len(trusts) == 3
    subjects = set()
    for document in trusts:
        statement, = document["Statement"]
        assert statement["Action"] == "sts:AssumeRoleWithWebIdentity"
        conditions = statement["Condition"]["StringEquals"]
        assert conditions["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
        subjects.add(conditions["token.actions.githubusercontent.com:sub"])
    assert subjects == {"repo:ilancooke@8453151/finbot-notifications@1484113697:environment:" + name
                        for name in ("production-plan", "production", "production-infrastructure")}


def test_update_stack_requires_explicit_matching_executor_and_no_change_sets(access):
    for kind in ("application", "infrastructure"):
        values = statements(access, "finbot-notifications-delivery-" + kind)
        permits = [s for s in values if s["Effect"] == "Allow" and "cloudformation:UpdateStack" in actions(s)]
        assert len(permits) == 1
        condition = permits[0]["Condition"]
        assert condition["Null"]["cloudformation:RoleArn"] == "false"
        assert "cloudformation:RoleArn" in condition["ArnEquals"]
        assert "stack/finbot-notifications-prod/*" in json.dumps(permits[0]["Resource"])
        assert any(s["Effect"] == "Deny" and "cloudformation:UpdateStack" in actions(s)
            and s.get("Condition", {}).get("Null", {}).get("cloudformation:RoleArn") == "true" for s in values)
        assert any(s["Effect"] == "Deny" and "cloudformation:UpdateStack" in actions(s)
            and "ArnNotEquals" in s.get("Condition", {}) for s in values)
        denied = set().union(*(actions(s) for s in values if s["Effect"] == "Deny"))
        assert {"sts:AssumeRole", "cloudformation:ExecuteChangeSet", "cloudformation:CreateChangeSet", "cloudformation:SetStackPolicy"} <= denied
        assert not any("AdministratorAccess" in json.dumps(v) or "cdk-hnb659fds" in json.dumps(v) for v in values)


def test_plan_is_read_only_except_candidate_archive_and_cannot_change_own_access(access):
    values = statements(access, "finbot-notifications-delivery-plan")
    allowed = set().union(*(actions(s) for s in values if s["Effect"] == "Allow"))
    assert "cloudformation:UpdateStack" not in allowed and "iam:PassRole" not in allowed
    writes = [s for s in values if s["Effect"] == "Allow" and "s3:PutObject" in actions(s)]
    assert len(writes) == 1 and "candidates/*" in json.dumps(writes[0]["Resource"])
    assert "s3:DeleteObject" not in allowed
    assert not {"sns:Publish", "sns:Subscribe", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query",
                "sqs:ReceiveMessage", "sqs:SendMessage", "secretsmanager:GetSecretValue"} & allowed
    assert {"sns:GetSubscriptionAttributes", "dynamodb:DescribeTable", "sqs:GetQueueAttributes"} <= allowed


def test_application_executor_cannot_change_configuration_iam_or_business_data(access):
    values = statements(access, "finbot-notifications-application-executor")
    allowed = set().union(*(actions(s) for s in values if s["Effect"] == "Allow"))
    denied = set().union(*(actions(s) for s in values if s["Effect"] == "Deny"))
    assert {"lambda:UpdateFunctionCode", "lambda:PublishVersion", "lambda:UpdateAlias"} <= allowed
    assert {"lambda:UpdateFunctionConfiguration", "iam:Put*", "iam:PassRole", "lambda:DeleteFunction"} <= denied
    assert "iam:PassRole" not in allowed
    assert not {"sns:Publish", "sns:Subscribe", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query",
                "sqs:ReceiveMessage", "sqs:SendMessage", "events:PutRule", "cloudformation:UpdateStack", "iam:PutRolePolicy"} & allowed
    assert {"iam:GetRole", "dynamodb:DescribeTable", "cloudformation:BatchDescribeTypeConfigurations"} <= allowed


def test_infrastructure_cannot_expand_runtime_boundary_or_touch_deployment_roles(access):
    values = statements(access, "finbot-notifications-infrastructure-executor")
    allowed = set().union(*(actions(s) for s in values if s["Effect"] == "Allow"))
    assert not {"iam:CreateRole", "iam:CreatePolicyVersion", "iam:AttachRolePolicy", "iam:DeleteRolePermissionsBoundary", "iam:UpdateAssumeRolePolicy"} & allowed
    assert not {"sns:Subscribe", "sns:Publish", "dynamodb:PutItem", "dynamodb:DeleteTable", "sqs:DeleteQueue", "sqs:PurgeQueue"} & allowed
    for s in values:
        if s["Effect"] == "Allow" and any(a.startswith("iam:") for a in actions(s)):
            assert "finbot-notifications-prod-WorkerRoleEXAMPLE" in json.dumps(s["Resource"])
    boundary = next(v for v in access["Resources"].values() if v["Type"] == "AWS::IAM::ManagedPolicy")
    assert boundary["Properties"]["ManagedPolicyName"] == "finbot-notifications-runtime-boundary"
    assert "secretsmanager" not in json.dumps(boundary)
    maximum = set().union(*(actions(s) for s in boundary["Properties"]["PolicyDocument"]["Statement"]))
    assert {"sqs:ReceiveMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueUrl", "sqs:DeleteMessage", "sqs:GetQueueAttributes"} <= maximum


def test_archive_is_retained_private_encrypted_versioned_and_create_only(access):
    bucket = next(v for v in access["Resources"].values() if v["Type"] == "AWS::S3::Bucket")
    assert bucket["DeletionPolicy"] == bucket["UpdateReplacePolicy"] == "Retain"
    assert bucket["Properties"]["VersioningConfiguration"]["Status"] == "Enabled"
    assert all(bucket["Properties"]["PublicAccessBlockConfiguration"].values())
    assert bucket["Properties"]["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"
    assert "LifecycleConfiguration" not in bucket["Properties"]
    policy = next(v for v in access["Resources"].values() if v["Type"] == "AWS::S3::BucketPolicy")
    values = policy["Properties"]["PolicyDocument"]["Statement"]
    assert any(s.get("Condition", {}).get("Null", {}).get("s3:if-none-match") == "true" and s["Effect"] == "Deny" for s in values)
    assert any("aws:SecureTransport" in json.dumps(s.get("Condition", {})) for s in values)


def test_no_delivery_identity_can_write_its_own_authorization(access):
    for kind in ("plan", "application", "infrastructure"):
        values = statements(access, "finbot-notifications-delivery-" + kind)
        writes = [s for s in values if s["Effect"] == "Allow" and "s3:PutObject" in actions(s)]
        assert writes and all("authorization" not in json.dumps(s["Resource"]) for s in writes)
        assert all(any(prefix in json.dumps(s["Resource"]) for prefix in ("candidates/", "releases/", "current.json")) for s in writes)


def test_one_setup_entrypoint_prepares_private_payloads_without_activation(tmp_path):
    setup = json.loads((ROOT / "infra/delivery/setup.example.json").read_text())
    destination = prepare(setup, tmp_path / "review")
    assert destination.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in destination.rglob("*") if p.is_file())
    bindings = json.loads((destination / "bindings.local.json").read_text())
    assert bindings["automatic_application_enabled"] is False and bindings["permissions_proof"] is None
    assert json.loads((destination / "review.local.json").read_text())["applied"] is False
    proof = json.loads((destination / "permission-proof.example.json").read_text())
    assert proof["schema_version"] == 2 and proof["deployment_policy"] == "owner-reviewed-main-v1"
    assert all(v is False for v in proof["checks"].values())
    assert "independent_workflow_protection" not in proof["checks"]
    assert set(proof["qualification_evidence"]) == set(proof["policy_evidence"]) == {"key", "version_id", "sha256"}
    assert not any("AccessKey" in p.name for p in destination.rglob("*"))
