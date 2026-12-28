"""Offline release contracts. No AWS clients, private output or application execution."""
import base64
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

from scripts.build_lambda import canonical, sha256


class Blocked(ValueError):
    """A stable, non-sensitive reason suitable for the public release summary."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def valid_release(value):
    require(bool(re.fullmatch(r"(?:[0-9]+-[0-9]+|seed-[0-9a-f]{16,64})", value)), "invalid_release")
    return value


def zip_entries(content):
    require(len(content) <= 50 * 1024 * 1024, "asset_too_large")
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        infos = archive.infolist()
        require(len(infos) < 20000 and len({p.filename for p in infos}) == len(infos), "invalid_zip")
        require(sum(p.file_size for p in infos) <= 250 * 1024 * 1024, "asset_too_large")
        result = []
        for info in infos:
            path = PurePosixPath(info.filename)
            require(not path.is_absolute() and ".." not in path.parts and "\\" not in info.filename
                    and not stat.S_ISLNK(info.external_attr >> 16), "invalid_zip")
            if info.is_dir():
                continue
            require(not info.filename.endswith((".pyc", ".local.json", "config.prod.json"))
                    and "__pycache__" not in path.parts, "invalid_zip")
            data = archive.read(info)
            result.append(dict(path=info.filename, sha256=sha256(data), size_bytes=len(data)))
        return sorted(result, key=lambda e: e["path"])


def verify_artifact(content, manifest, *, commit=None, run_id=None, run_attempt=None, native=True):
    require(manifest.get("schema_version") == 1, "invalid_manifest")
    require(manifest.get("artifact_origin") in {"ci-build", "verified-deployed-seed"}, "invalid_artifact_origin")
    require(bool(re.fullmatch(r"[0-9a-f]{40}", manifest.get("commit", ""))), "invalid_commit")
    require(commit is None or manifest["commit"] == commit, "wrong_commit")
    require(run_id is None or manifest.get("run_id") == str(run_id), "wrong_run")
    require(run_attempt is None or manifest.get("run_attempt") == str(run_attempt), "wrong_attempt")
    require(manifest.get("source_dirty") is False, "dirty_source")
    require((manifest.get("runtime"), manifest.get("architecture")) == ("python3.13", "x86_64"), "wrong_target")
    require(manifest.get("compatibility") == "notification-dispatch-v1", "incompatible_artifact")
    require(not native or manifest.get("native_verified") is True, "unverified_native_asset")
    require(sha256(content) == manifest.get("zip_sha256"), "wrong_checksum")
    entries = zip_entries(content)
    require(entries == manifest.get("files") and sha256(canonical(entries)) == manifest.get("tree_sha256"), "wrong_asset_tree")
    require(any(e["path"] == "finbot_notifications/schemas/earnings_extracted_v1.json" for e in entries), "missing_schema")
    return manifest


def resources(template, kind):
    return {k: v for k, v in template["Resources"].items() if v["Type"] == kind}


def single(template, kind):
    values = resources(template, kind)
    require(len(values) == 1, "unexpected_resource_shape")
    return next(iter(values.items()))


def without_metadata(value):
    result = deepcopy(value)
    if not isinstance(result, dict):
        return result
    # Only CDK deployment annotations are ignored, at actual template/resource
    # boundaries. Never discard application properties or environment variables
    # merely because their key happens to be named Metadata.
    annotations = {"aws:cdk:path", "aws:asset:path", "aws:asset:is-bundled", "aws:asset:property"}
    nodes = [result] + list(result.get("Resources", {}).values())
    for node in nodes:
        if isinstance(node.get("Metadata"), dict):
            metadata = {k: v for k, v in node["Metadata"].items() if k not in annotations}
            if metadata:
                node["Metadata"] = metadata
            else:
                node.pop("Metadata")
    return result


def code_b64(manifest):
    return base64.b64encode(bytes.fromhex(manifest["zip_sha256"])).decode()


def check_alias_template(template, manifest):
    worker_id, worker = single(template, "AWS::Lambda::Function")
    version_id, version = single(template, "AWS::Lambda::Version")
    alias_id, alias = single(template, "AWS::Lambda::Alias")
    require(worker["Properties"]["Runtime"] == manifest["runtime"]
            and worker["Properties"]["Architectures"] == [manifest["architecture"]], "wrong_target")
    require(version["Properties"].get("CodeSha256") == code_b64(manifest), "version_checksum_missing")
    require(version["Properties"]["FunctionName"] == {"Ref": worker_id}
            and version.get("DeletionPolicy") == version.get("UpdateReplacePolicy") == "Retain", "unretained_version")
    require(set(version["Properties"]) <= {"FunctionName", "CodeSha256", "Description"}, "unsupported_version_configuration")
    require(alias["Properties"] == {"Name": "production", "FunctionName": {"Ref": worker_id},
            "FunctionVersion": {"Fn::GetAtt": [version_id, "Version"]}}, "invalid_alias")
    # Alias Ref is an ARN; CDK may also express it as a GetAtt.
    mapping = single(template, "AWS::Lambda::EventSourceMapping")[1]["Properties"]
    rule = single(template, "AWS::Events::Rule")[1]["Properties"]
    require(alias_id in json.dumps(mapping["FunctionName"]) and alias_id in json.dumps(rule["Targets"][0]["Arn"]), "unqualified_trigger")
    require(len(rule["Targets"]) == 1 and mapping["Enabled"] == (rule["State"] == "ENABLED"), "split_consumption_state")
    return worker_id, version_id, alias_id


def compatibility(template):
    value = without_metadata(deepcopy(template))
    for key in list(value["Resources"]):
        resource = value["Resources"][key]
        if resource["Type"] == "AWS::Lambda::Version":
            del value["Resources"][key]
        elif resource["Type"] == "AWS::Lambda::Function":
            resource["Properties"]["Code"] = "APPLICATION_CODE"
        elif resource["Type"] == "AWS::Lambda::Alias":
            resource["Properties"]["FunctionVersion"] = "APPLICATION_VERSION"
    # Version identifiers appear only in the alias; all operational outputs matter.
    return sha256(canonical(value))


def validate_infrastructure(before, after):
    """Bounded in-place provider capabilities, not a general infrastructure deployer."""
    # Existing bootstrap metadata may be removed during first installation only.
    for key in set(before) | set(after):
        if key == "Resources":
            continue
        old, new = deepcopy(before.get(key)), deepcopy(after.get(key))
        if key in {"Parameters", "Rules"}:
            old, new = old or {}, new or {}
            legacy = "BootstrapVersion" if key == "Parameters" else "CheckBootstrapVersion"
            old.pop(legacy, None)
            require(legacy not in new, "unsupported_template_parameters")
        if key == "Outputs":
            old, new = old or {}, new or {}
            old.pop("ConsumptionEnabled", None)
            new.pop("ConsumptionEnabled", None)
            # Initial alias migration adds only the alias output.
            if "ProductionAliasArn" not in old:
                new.pop("ProductionAliasArn", None)
        require(old == new, "unsupported_template_change")
    allowed = {
        "AWS::Lambda::Function": {"Code", "Environment", "Runtime", "Architectures", "Handler", "MemorySize", "Timeout", "LoggingConfig"},
        "AWS::Lambda::Version": {"CodeSha256", "Description"},
        "AWS::Lambda::Alias": {"FunctionVersion"},
        "AWS::Lambda::EventSourceMapping": {"FunctionName", "Enabled", "BatchSize", "FunctionResponseTypes", "ScalingConfig"},
        "AWS::Events::Rule": {"State", "ScheduleExpression", "Targets"},
        "AWS::IAM::Policy": {"PolicyDocument"},
        "AWS::IAM::Role": {"Description", "Tags"},
        "AWS::SQS::Queue": {"MessageRetentionPeriod", "VisibilityTimeout", "ReceiveMessageWaitTimeSeconds"},
        "AWS::SQS::QueuePolicy": {"PolicyDocument"},
        "AWS::SNS::Topic": {"DisplayName"},
        "AWS::SNS::TopicPolicy": {"PolicyDocument"},
        "AWS::DynamoDB::Table": {"PointInTimeRecoverySpecification"},
        "AWS::Logs::LogGroup": {"RetentionInDays"},
        "AWS::Logs::MetricFilter": {"FilterPattern", "MetricTransformations"},
        "AWS::CloudWatch::Alarm": {"Threshold", "EvaluationPeriods", "DatapointsToAlarm", "ActionsEnabled", "AlarmDescription", "TreatMissingData"},
    }
    old_versions = resources(before, "AWS::Lambda::Version")
    new_versions = resources(after, "AWS::Lambda::Version")
    # Normalize only an immutable version's logical ID, including its references.
    normalized = after
    if len(old_versions) == len(new_versions) == 1:
        old_id, new_id = next(iter(old_versions)), next(iter(new_versions))
        normalized = replace_version_references(deepcopy(after), new_id, old_id)
        version = normalized["Resources"].pop(new_id)
        normalized["Resources"][old_id] = version
    for key in set(before["Resources"]) | set(normalized["Resources"]):
        old, new = before["Resources"].get(key), normalized["Resources"].get(key)
        if old == new:
            continue
        kind = (new or old)["Type"]
        if old is None and kind in {"AWS::Lambda::Alias", "AWS::Lambda::Version"}:
            require(not resources(before, kind) and len(resources(after, kind)) == 1, "resource_migration_required")
            if kind == "AWS::Lambda::Version":
                require(new.get("DeletionPolicy") == new.get("UpdateReplacePolicy") == "Retain", "unretained_version")
            continue
        require(old is not None and new is not None and old["Type"] == new["Type"], "resource_migration_required")
        require({k: v for k, v in old.items() if k != "Properties"} ==
                {k: v for k, v in new.items() if k != "Properties"}, "unsupported_resource_attributes")
        a, b = old.get("Properties", {}), new.get("Properties", {})
        changed = {p for p in set(a) | set(b) if a.get(p) != b.get(p)}
        require(changed <= allowed.get(kind, set()), "unsupported_infrastructure_change")
        if kind == "AWS::Logs::LogGroup":
            require(b.get("RetentionInDays", 0) >= a.get("RetentionInDays", 0), "retention_reduction_blocked")
        if kind == "AWS::DynamoDB::Table" and changed:
            require(b.get("PointInTimeRecoverySpecification", {}).get("PointInTimeRecoveryEnabled") is True, "backup_disable_blocked")
        if kind == "AWS::Lambda::Function" and "Environment" in changed:
            x, y = a.get("Environment", {}).get("Variables", {}), b.get("Environment", {}).get("Variables", {})
            require(x.keys() == y.keys() and all(x[k] == y[k] for k in x if k != "NOTIFICATIONS_SETTINGS"), "unknown_environment_migration")
        if kind == "AWS::Events::Rule" and "Targets" in changed:
            x, y = deepcopy(a["Targets"]), deepcopy(b["Targets"])
            # Only rebinding the existing recovery target to the production alias.
            for rows in (x, y):
                require(len(rows) == 1, "unsupported_recovery_target")
                rows[0].pop("Arn", None)
            require(x == y, "unsupported_recovery_target")


def classify(before, after, *, access_verified=False):
    before, after = without_metadata(before), without_metadata(after)
    if before == after:
        return "noop", "unchanged"
    # Removing/replacing retained state requires a separate migration, not a routine approval.
    protected = {"AWS::DynamoDB::Table", "AWS::SQS::Queue", "AWS::SNS::Topic", "AWS::SNS::Subscription"}
    for key, old in before["Resources"].items():
        new = after["Resources"].get(key)
        if old["Type"] in protected:
            require(new is not None and new["Type"] == old["Type"], "protected_resource_removal")
            if old["Type"] == "AWS::SNS::Subscription":
                require(new == old, "subscription_migration_required")
            for prop in ("TableName", "QueueName", "TopicName", "KeySchema", "AttributeDefinitions", "GlobalSecondaryIndexes",
                         "DeletionProtectionEnabled", "TimeToLiveSpecification"):
                require(old.get("Properties", {}).get(prop) == new.get("Properties", {}).get(prop), "storage_migration_required")
            if old["Type"] == "AWS::SQS::Queue":
                require(new["Properties"].get("MessageRetentionPeriod", 345600) >= old["Properties"].get("MessageRetentionPeriod", 345600),
                        "storage_migration_required")
    validate_infrastructure(before, after)
    auto = (len(resources(before, "AWS::Lambda::Alias")) == 1
            and len(resources(before, "AWS::Lambda::Version")) == 1
            and compatibility(before) == compatibility(after))
    if auto:
        old_version = deepcopy(single(before, "AWS::Lambda::Version")[1])
        new_version = deepcopy(single(after, "AWS::Lambda::Version")[1])
        old_version["Properties"].pop("CodeSha256", None)
        new_version["Properties"].pop("CodeSha256", None)
        auto = old_version == new_version
    if auto and access_verified:
        return "application", "code_and_version_only"
    return "infrastructure", "reviewed_configuration" if not auto else "application_access_unverified"


def rollback_template(current, manifest, code):
    target = deepcopy(current)
    worker_id, worker = single(target, "AWS::Lambda::Function")
    old_id, version = single(target, "AWS::Lambda::Version")
    alias_id, alias = single(target, "AWS::Lambda::Alias")
    require(alias["Properties"]["Name"] == "production", "invalid_alias")
    if worker["Properties"]["Code"] == code and version["Properties"].get("CodeSha256") == code_b64(manifest):
        check_alias_template(target, manifest)
        return target
    new_id = "RollbackVersion" + manifest["zip_sha256"][:32]
    del target["Resources"][old_id]
    target["Resources"][new_id] = deepcopy(version)
    target["Resources"][new_id]["Properties"]["CodeSha256"] = code_b64(manifest)
    target["Resources"][new_id]["Properties"]["FunctionName"] = {"Ref": worker_id}
    worker["Properties"]["Code"] = code
    target = replace_version_references(target, old_id, new_id)
    check_alias_template(target, manifest)
    return target


def replace_version_references(value, old_id, new_id):
    if isinstance(value, dict):
        if value == {"Ref": old_id}:
            return {"Ref": new_id}
        if set(value) == {"Fn::GetAtt"} and value["Fn::GetAtt"][0] == old_id:
            return {"Fn::GetAtt": [new_id, value["Fn::GetAtt"][1]]}
        result = {k: replace_version_references(v, old_id, new_id) for k, v in value.items()}
        if "DependsOn" in result:
            depends = result["DependsOn"]
            result["DependsOn"] = [new_id if x == old_id else x for x in depends] if isinstance(depends, list) else (new_id if depends == old_id else depends)
        return result
    if isinstance(value, list):
        return [replace_version_references(v, old_id, new_id) for v in value]
    return value


def reuse_identical_version(current, target):
    """After rollback, a CDK logical-ID change alone cannot publish unchanged code."""
    if current is None or len(resources(current, "AWS::Lambda::Version")) != 1 or len(resources(current, "AWS::Lambda::Alias")) != 1:
        return target
    old_id, old_version = single(current, "AWS::Lambda::Version")
    new_id, new_version = single(target, "AWS::Lambda::Version")
    if (without_metadata(single(current, "AWS::Lambda::Function")[1]) != without_metadata(single(target, "AWS::Lambda::Function")[1])
            or without_metadata(old_version) != without_metadata(new_version)):
        return target
    result = deepcopy(target)
    del result["Resources"][new_id]
    result["Resources"][old_id] = deepcopy(old_version)
    return replace_version_references(result, new_id, old_id)


def public_summary(release, commit, route, reason, result="planned"):
    valid_release(release)
    require(bool(re.fullmatch(r"[0-9a-f]{40}", commit)), "invalid_commit")
    require(route in {"noop", "application", "infrastructure"}, "invalid_route")
    require(reason in {"unchanged", "code_and_version_only", "reviewed_configuration", "application_access_unverified"}, "invalid_reason")
    require(result in {"planned", "verified", "failed"}, "invalid_result")
    return f"Release `{release}` · commit `{commit}` · {route} · {reason} · {result}\n"


def change_summary(before, after):
    """Resource types/property names are enumerated, never values or arbitrary IDs."""
    known = {"AWS::Lambda::Function", "AWS::Lambda::Version", "AWS::Lambda::Alias", "AWS::Lambda::Permission",
             "AWS::Lambda::EventSourceMapping", "AWS::Events::Rule", "AWS::DynamoDB::Table", "AWS::SQS::Queue",
             "AWS::SQS::QueuePolicy", "AWS::SNS::Topic", "AWS::SNS::TopicPolicy", "AWS::SNS::Subscription",
             "AWS::IAM::Role", "AWS::IAM::Policy", "AWS::Logs::LogGroup", "AWS::Logs::MetricFilter", "AWS::CloudWatch::Alarm"}
    properties = {"Code", "Environment", "Runtime", "Architectures", "Handler", "Role", "Timeout", "MemorySize",
                  "FunctionVersion", "FunctionName", "Enabled", "State", "Targets", "PermissionsBoundary"}
    changes = set()
    for key in set(before["Resources"]) | set(after["Resources"]):
        old, new = before["Resources"].get(key), after["Resources"].get(key)
        if without_metadata(old) == without_metadata(new):
            continue
        kind = (new or old)["Type"]
        kind = kind if kind in known else "Unrecognized resource"
        if old is None or new is None:
            changes.add(kind + (": add" if old is None else ": remove from template"))
        else:
            changed = {p for p in set(old.get("Properties", {})) | set(new.get("Properties", {}))
                       if old.get("Properties", {}).get(p) != new.get("Properties", {}).get(p)}
            labels = sorted(p if p in properties else "other reviewed property" for p in changed)
            changes.add(kind + ": " + (", ".join(sorted(set(labels))) or "resource attributes"))
    return "".join("- " + line + "\n" for line in sorted(changes))
