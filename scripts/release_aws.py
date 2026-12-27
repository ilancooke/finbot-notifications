"""Private AWS release I/O. Called only by trusted-main delivery jobs or an authorized installer."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

from scripts.release_history import History

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from scripts.build_lambda import canonical, sha256
from scripts.release_core import (Blocked, require, resources, single, compatibility, verify_artifact,
                                  check_alias_template, code_b64, valid_release)

PROOF_CHECKS = ("independent_workflow_protection", "pointer_scope_verified", "application_success", "deny_missing_executor", "deny_privileged_executor", "deny_iam",
                "deny_runtime_configuration", "deny_execute_changeset", "deny_bootstrap", "deny_other_stack",
                "exact_provider_path_verified", "baseline_seed_verified", "github_gates_verified")
STABLE = {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"}
CONFIG_KEYS = ("Runtime", "Role", "Handler", "Description", "Timeout", "MemorySize", "Environment", "VpcConfig",
               "DeadLetterConfig", "KMSKeyArn", "TracingConfig", "Layers", "FileSystemConfigs", "PackageType",
               "Architectures", "EphemeralStorage", "SnapStart", "RuntimeVersionConfig", "LoggingConfig")


def runtime_config(configuration):
    # RuntimeVersionArn can move under AWS runtime patching without a deployment.
    return {k: v for k, v in configuration.items() if k in CONFIG_KEYS and k != "RuntimeVersionConfig"}


def bindings(value):
    required = {"account", "region", "stack", "archive_bucket", "application_executor_arn", "infrastructure_executor_arn",
                "worker_role_arn", "seed_release", "automatic_application_enabled", "permissions_proof"}
    require(set(value) == required, "invalid_bindings")
    require(re.fullmatch(r"\d{12}", value["account"]) is not None and
            re.fullmatch(r"[a-z]{2}-[a-z]+-\d", value["region"]) is not None, "invalid_target")
    require(value["stack"] == "finbot-notifications-prod", "wrong_stack")
    require(re.fullmatch(r"finbot-notifications-releases-[a-z0-9-]+", value["archive_bucket"]) is not None, "wrong_archive")
    for kind in ("application", "infrastructure"):
        require(value[kind + "_executor_arn"] == f"arn:aws:iam::{value['account']}:role/finbot-notifications-{kind}-executor", "wrong_executor")
    require(value["worker_role_arn"].startswith(f"arn:aws:iam::{value['account']}:role/{value['stack']}-WorkerRole"), "wrong_worker_role")
    valid_release(value["seed_release"])
    require(type(value["automatic_application_enabled"]) is bool, "invalid_bindings")
    return value


def verify_parameters(parameters, template):
    """Recognize only the legacy CDK bootstrap metadata SSM parameter.

    Private-asset synthesis removes it. Runtime configuration may never depend on
    implicitly refreshed parameters; the entire legacy resolved value is pinned
    in the baseline while migrating away from the shared bootstrap.
    """
    for parameter in parameters:
        if "ResolvedValue" not in parameter:
            continue
        definition = template.get("Parameters", {}).get(parameter["ParameterKey"], {})
        require(parameter["ParameterKey"] == "BootstrapVersion" and
                parameter["ParameterValue"] == "/cdk-bootstrap/hnb659fds/version" and
                definition.get("Type") == "AWS::SSM::Parameter::Value<String>" and
                definition.get("Default") == "/cdk-bootstrap/hnb659fds/version" and
                re.fullmatch(r"[0-9]+", parameter["ResolvedValue"]) is not None and
                int(parameter["ResolvedValue"]) >= 6, "mutable_parameter_reference")


class AWS(History):
    require = staticmethod(require)
    validate_id = staticmethod(valid_release)

    def __init__(self, settings):
        self.settings = bindings(settings)
        self.account_verified = False
        options = dict(region_name=settings["region"], config=Config(retries={"mode": "standard", "max_attempts": 3}))
        self.cf = boto3.client("cloudformation", **options)
        self.lambda_ = boto3.client("lambda", **options)
        self.events = boto3.client("events", **options)
        self.s3 = boto3.client("s3", **options)
        self.sts = boto3.client("sts", **options)
        self.iam = boto3.client("iam", **options)

    def verify_account(self, kind=None):
        identity = self.sts.get_caller_identity()
        require(identity["Account"] == self.settings["account"], "wrong_account")
        if kind is not None:
            role = self.settings["stack"].removesuffix("-prod") + "-delivery-" + kind
            require(kind in {"plan", "application", "infrastructure"} and identity["Arn"].startswith(
                f"arn:aws:sts::{identity['Account']}:assumed-role/{role}/"), "wrong_delivery_identity")
        self.account_verified = True

    def get(self, key, *, version=None):
        request = dict(Bucket=self.settings["archive_bucket"], Key=key)
        if version is not None:
            request["VersionId"] = version
        response = self.s3.get_object(**request)
        require(response.get("ServerSideEncryption") == "AES256", "unencrypted_archive")
        content = response["Body"].read(60 * 1024 * 1024 + 1)
        require(len(content) <= 60 * 1024 * 1024, "archive_too_large")
        return content

    def put(self, key, content):
        # Never overwrite release evidence; the bucket also requires conditional writes.
        response = self.s3.put_object(Bucket=self.settings["archive_bucket"], Key=key, Body=content,
            IfNoneMatch="*", ServerSideEncryption="AES256", ChecksumSHA256=base64.b64encode(bytes.fromhex(sha256(content))).decode())
        require(response.get("VersionId") not in (None, "null", ""), "unversioned_archive")
        return response["VersionId"]

    def proof(self):
        if not self.settings["automatic_application_enabled"]:
            return False
        reference = self.settings["permissions_proof"]
        require(set(reference) == {"key", "version_id", "sha256"}
                and reference["key"].startswith("authorization/") and reference["version_id"], "missing_permissions_proof")
        raw = self.get(reference["key"], version=reference["version_id"])
        require(sha256(raw) == reference["sha256"], "wrong_permissions_proof")
        value = json.loads(raw)
        require(value["stack"] == self.settings["stack"] and value["account"] == self.settings["account"]
                and value["application_executor_arn"] == self.settings["application_executor_arn"], "wrong_permissions_proof")
        require(all(value.get("checks", {}).get(key) is True for key in PROOF_CHECKS), "unverified_permissions")
        require(value.get("access_sha256") == self.access_fingerprint(), "changed_effective_access")
        return True

    def access_fingerprint(self):
        # One client per job. Apply checks again with fresh clients.
        if not hasattr(self, "_access"):
            self._access = self._read_access()
        return self._access

    def _read_access(self):
        result = {}
        worker = self.settings["worker_role_arn"].rsplit("/", 1)[-1]
        for name in (worker, "finbot-notifications-delivery-plan", "finbot-notifications-delivery-application",
                     "finbot-notifications-delivery-infrastructure", "finbot-notifications-application-executor",
                     "finbot-notifications-infrastructure-executor"):
            role = self.iam.get_role(RoleName=name)["Role"]
            attached = self.iam.list_attached_role_policies(RoleName=name)
            require(not attached.get("IsTruncated") and not attached["AttachedPolicies"], "unexpected_managed_policy")
            names = self.iam.list_role_policies(RoleName=name)
            require(not names.get("IsTruncated"), "unexpected_policy_pagination")
            inline = {policy: self.iam.get_role_policy(RoleName=name, PolicyName=policy)["PolicyDocument"]
                      for policy in sorted(names["PolicyNames"])}
            result[name] = dict(trust=role["AssumeRolePolicyDocument"], boundary=role.get("PermissionsBoundary"), inline=inline)
            if name == worker:
                require(role.get("PermissionsBoundary", {}).get("PermissionsBoundaryArn") ==
                    f"arn:aws:iam::{self.settings['account']}:policy/finbot-notifications-runtime-boundary", "missing_runtime_boundary")
        arn = f"arn:aws:iam::{self.settings['account']}:policy/finbot-notifications-runtime-boundary"
        policy = self.iam.get_policy(PolicyArn=arn)["Policy"]
        result["runtime_boundary"] = self.iam.get_policy_version(PolicyArn=arn, VersionId=policy["DefaultVersionId"])["PolicyVersion"]["Document"]
        return sha256(canonical(result))

    def drift(self, *, sleep=time.sleep):
        token = self.cf.detect_stack_drift(StackName=self.settings["stack"])["StackDriftDetectionId"]
        for _ in range(90):
            value = self.cf.describe_stack_drift_detection_status(StackDriftDetectionId=token)
            if value["DetectionStatus"] == "DETECTION_COMPLETE":
                require(value["StackDriftStatus"] == "IN_SYNC", "unexplained_drift")
                return
            require(value["DetectionStatus"] != "DETECTION_FAILED", "drift_check_failed")
            sleep(2)
        raise Blocked("drift_check_timeout")

    def snapshot(self):
        name = self.settings["stack"]
        stack = self.cf.describe_stacks(StackName=name)["Stacks"][0]
        require(stack["StackStatus"] in STABLE, "unstable_stack")
        template = self.cf.get_template(StackName=name, TemplateStage="Original")["TemplateBody"]
        if isinstance(template, str):
            template = json.loads(template)
        verify_parameters(stack.get("Parameters", []), template)
        physical = {}
        for page in self.cf.get_paginator("list_stack_resources").paginate(StackName=name):
            physical.update({r["LogicalResourceId"]: r["PhysicalResourceId"] for r in page["StackResourceSummaries"]
                             if r.get("PhysicalResourceId")})
        worker_id, _ = single(template, "AWS::Lambda::Function")
        worker_name = physical[worker_id]
        require(worker_name == name, "wrong_function")
        latest = self.lambda_.get_function_configuration(FunctionName=worker_name)
        require(latest["State"] == "Active" and latest.get("LastUpdateStatus") == "Successful", "unhealthy_function")
        alias = None
        published = None
        try:
            alias = self.lambda_.get_alias(FunctionName=worker_name, Name="production")
            require(not alias.get("RoutingConfig", {}).get("AdditionalVersionWeights"), "weighted_alias")
            published = self.lambda_.get_function_configuration(FunctionName=worker_name, Qualifier=alias["FunctionVersion"])
            require(published["State"] == "Active", "unhealthy_version")
        except ClientError as error:
            if error.response["Error"]["Code"] != "ResourceNotFoundException" or resources(template, "AWS::Lambda::Alias"):
                raise
        mapping_id, _ = single(template, "AWS::Lambda::EventSourceMapping")
        mapping = self.lambda_.get_event_source_mapping(UUID=physical[mapping_id])
        rule_id, _ = single(template, "AWS::Events::Rule")
        rule = self.events.describe_rule(Name=physical[rule_id])
        response = self.events.list_targets_by_rule(Rule=physical[rule_id])
        require(not response.get("NextToken") and len(response["Targets"]) == 1, "unexpected_recovery_targets")
        stable_mapping = {k: mapping.get(k) for k in ("UUID", "FunctionArn", "EventSourceArn", "State", "BatchSize",
            "MaximumBatchingWindowInSeconds", "FunctionResponseTypes", "ScalingConfig", "FilterCriteria", "DestinationConfig")}
        require(mapping["State"] in {"Enabled", "Disabled"}, "unstable_consumption")
        require((mapping["State"] == "Enabled") == (rule["State"] == "ENABLED"), "split_consumption_state")
        stable_alias = None if alias is None else {k: alias.get(k) for k in ("AliasArn", "Name", "FunctionVersion", "RevisionId", "RoutingConfig")}
        state = dict(stack_id=stack["StackId"], role=stack.get("RoleARN"), status=stack["StackStatus"],
            updated=str(stack.get("LastUpdatedTime", stack["CreationTime"])), parameters=stack.get("Parameters", []),
            template=template, physical=physical, latest=dict(sha=latest["CodeSha256"], revision=latest["RevisionId"],
                config=runtime_config(latest)), alias=stable_alias,
            published=None if published is None else dict(sha=published["CodeSha256"], config=runtime_config(published)),
            mapping=stable_mapping, rule=dict(name=rule["Name"], state=rule["State"], schedule=rule["ScheduleExpression"],
                targets=response["Targets"]))
        return state

    def baseline_receipt(self, state):
        receipt = super().baseline_receipt(state)
        if receipt["release"] == self.settings["seed_release"]:
            self.retained(receipt["release"])
        return receipt

    def retained(self, release):
        valid_release(release)
        receipt = json.loads(self.get(f"releases/{release}/receipt.json"))
        require(receipt.get("result") == "verified" and receipt.get("release") == release, "unverified_rollback")
        content = self.get(f"releases/{release}/lambda.zip")
        verify_artifact(content, receipt["manifest"])
        return content, receipt

    def update(self, template, route, release):
        require(route in {"application", "infrastructure"}, "invalid_route")
        require(len(canonical(template)) <= 51200, "template_requires_new_transfer_design")
        executor = self.settings[route + "_executor_arn"]
        self.cf.update_stack(StackName=self.settings["stack"], TemplateBody=canonical(template).decode(), RoleARN=executor,
            Parameters=[{"ParameterKey": p["ParameterKey"], "UsePreviousValue": True}
                        for p in self.cf.describe_stacks(StackName=self.settings["stack"])["Stacks"][0].get("Parameters", [])
                        if p["ParameterKey"] in template.get("Parameters", {})],
            Capabilities=["CAPABILITY_NAMED_IAM"], ClientRequestToken="notifications-" + valid_release(release))
        self.cf.get_waiter("stack_update_complete").wait(StackName=self.settings["stack"],
            WaiterConfig={"Delay": 5, "MaxAttempts": 300})


def resolve(value, state, settings):
    if isinstance(value, list):
        return [resolve(v, state, settings) for v in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"Ref"}:
        key = value["Ref"]
        pseudo = {"AWS::AccountId": settings["account"], "AWS::Region": settings["region"], "AWS::Partition": "aws",
                  "AWS::URLSuffix": "amazonaws.com"}
        if key in pseudo:
            return pseudo[key]
        if key in state["physical"]:
            return state["physical"][key]
        params = {p["ParameterKey"]: p["ParameterValue"] for p in state["parameters"]}
        require(key in params, "unsupported_template_reference")
        return params[key]
    if set(value) == {"Fn::GetAtt"}:
        key, attribute = value["Fn::GetAtt"]
        name = state["physical"][key]
        kind = state["template"]["Resources"][key]["Type"]
        if attribute == "Arn":
            service = {"AWS::Lambda::Function": "lambda", "AWS::IAM::Role": "iam", "AWS::SQS::Queue": "sqs"}.get(kind)
            require(service is not None, "unsupported_template_reference")
            if service == "iam":
                return f"arn:aws:iam::{settings['account']}:role/{name}"
            if service == "sqs":
                name = name.rsplit("/", 1)[-1]
            return f"arn:aws:{service}:{settings['region']}:{settings['account']}:" + ("function:" if service == "lambda" else "") + name
        require(attribute == "Version" and kind == "AWS::Lambda::Version", "unsupported_template_reference")
        return name.rsplit(":", 1)[-1]
    if set(value) == {"Fn::Join"}:
        separator, parts = value["Fn::Join"]
        return separator.join(str(resolve(v, state, settings)) for v in parts)
    require(not any(k.startswith("Fn::") for k in value), "unsupported_template_reference")
    return {k: resolve(v, state, settings) for k, v in value.items()}


def verify_health(state, target, manifest, settings):
    require(without_asset_metadata(state["template"]) == without_asset_metadata(target), "deployed_template_mismatch")
    worker_id, version_id, alias_id = check_alias_template(target, manifest)
    require(state["latest"]["sha"] == code_b64(manifest) and state["published"] is not None
            and state["published"]["sha"] == code_b64(manifest), "deployed_code_mismatch")
    require(state["published"]["config"] == state["latest"]["config"], "version_configuration_mismatch")
    require(state["alias"] is not None and state["alias"]["FunctionVersion"] == resolve({"Fn::GetAtt": [version_id, "Version"]}, state, settings), "alias_mismatch")
    expected_arn = f"arn:aws:lambda:{settings['region']}:{settings['account']}:function:{settings['stack']}:production"
    require(state["alias"]["AliasArn"] == expected_arn and state["mapping"]["FunctionArn"] == expected_arn
            and state["rule"]["targets"][0]["Arn"] == expected_arn, "unqualified_trigger")
    properties = target["Resources"][worker_id]["Properties"]
    for key in ("Runtime", "Role", "Handler", "Timeout", "MemorySize", "Environment", "Architectures", "LoggingConfig"):
        expected = resolve(properties[key], state, settings)
        actual = deepcopy(state["latest"]["config"].get(key))
        if key == "LoggingConfig":
            # GetFunctionConfiguration includes the default system log level even
            # when CloudFormation omits it. Normalize only this documented default.
            expected.setdefault("SystemLogLevel", "INFO")
            actual.setdefault("SystemLogLevel", "INFO")
        require(actual == expected, "deployed_configuration_mismatch")
    mapping = single(target, "AWS::Lambda::EventSourceMapping")[1]["Properties"]
    rule = single(target, "AWS::Events::Rule")[1]["Properties"]
    require((state["mapping"]["State"] == "Enabled") == mapping["Enabled"]
            and state["rule"]["state"] == rule["State"] and state["rule"]["schedule"] == rule["ScheduleExpression"], "consumption_mismatch")
    for key in ("BatchSize", "FunctionResponseTypes", "ScalingConfig"):
        require(state["mapping"][key] == resolve(mapping[key], state, settings), "mapping_configuration_mismatch")
    require(state["rule"]["targets"] == resolve(rule["Targets"], state, settings), "recovery_configuration_mismatch")
    require(state["latest"]["config"]["Role"] == settings["worker_role_arn"], "worker_role_changed")


def without_asset_metadata(value):
    from scripts.release_core import without_metadata
    return without_metadata(value)
