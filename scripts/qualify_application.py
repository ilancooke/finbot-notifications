"""One-time, owner-approved qualification while automatic delivery is disabled."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import traceback
import uuid
import zipfile

from botocore.exceptions import ClientError

from scripts.build_lambda import canonical, sha256
from scripts.release import verify_github, PRIVATE_CONTEXT
from scripts.release_aws import AWS, PROOF_CHECKS, verify_health
from scripts.release_core import require, single, classify, compatibility, valid_release
from scripts.service_release import SERVICE
from scripts.authorization import POLICY


def denied(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except ClientError as error:
        require(error.response["Error"]["Code"] in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"},
                "denial_not_proven")
        return
    raise ValueError("unexpected_permission")


def main():
    require(os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch", "qualification_requires_dispatch")
    commit = os.environ["GITHUB_SHA"]
    aws = AWS(json.loads(os.environ[SERVICE.upper()+"_DELIVERY_BINDINGS"]))
    identifier = valid_release(os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"])
    PRIVATE_CONTEXT.update(aws=aws, release=identifier)
    verify_github(commit)
    require(aws.settings["automatic_application_enabled"] is False, "qualification_after_activation")
    aws.verify_account("application")
    aws.access_fingerprint()
    aws.drift()
    before = aws.snapshot()
    current = aws.baseline_receipt(before)
    content, retained = aws.retained(current["release"])
    manifest = retained["manifest"]
    require(manifest["artifact_origin"] == "ci-build", "qualification_requires_migrated_release")
    require(before["alias"] is not None, "qualification_requires_alias")
    worker = aws.settings["stack"]
    prefix = worker.removesuffix("-prod")
    stack = before["stack_id"]
    kwargs = dict(StackName=worker, UsePreviousTemplate=True, Capabilities=["CAPABILITY_NAMED_IAM"])
    denied(aws.cf.update_stack, **kwargs)
    denied(aws.cf.update_stack, **kwargs, RoleARN=aws.settings["infrastructure_executor_arn"])
    denied(aws.cf.update_stack, StackName=prefix+"-delivery-access", UsePreviousTemplate=True,
           RoleARN=aws.settings["application_executor_arn"], Capabilities=["CAPABILITY_NAMED_IAM"])
    role = prefix+"-delivery-application"
    names = aws.iam.list_role_policies(RoleName=role)["PolicyNames"]
    require(names, "missing_application_policy")
    policy = aws.iam.get_role_policy(RoleName=role, PolicyName=names[0])["PolicyDocument"]
    # Exact existing content would preserve permissions even if an unexpected grant existed.
    denied(aws.iam.put_role_policy, RoleName=role, PolicyName=names[0], PolicyDocument=canonical(policy).decode())
    denied(aws.lambda_.update_function_configuration, FunctionName=worker,
           MemorySize=before["latest"]["config"]["MemorySize"])
    denied(aws.sts.assume_role, RoleArn=aws.settings["infrastructure_executor_arn"],RoleSessionName="denial-probe")
    denied(aws.cf.execute_change_set,
           ChangeSetName=f"arn:aws:cloudformation:{aws.settings['region']}:{aws.settings['account']}:changeSet/denial-probe/00000000-0000-4000-8000-000000000000")
    pointer = aws.s3.get_object(Bucket=aws.settings["archive_bucket"],Key="current.json")["Body"].read()
    denied(aws.s3.put_object,Bucket=aws.settings["archive_bucket"],Key="current.json",Body=pointer,ServerSideEncryption="AES256")
    try:
        aws.s3.put_object(Bucket=aws.settings["archive_bucket"],Key="current.json",Body=pointer,
                          ServerSideEncryption="AES256",IfMatch='"deliberately-wrong-etag"')
    except ClientError as error:
        require(error.response["Error"]["Code"] == "PreconditionFailed", "pointer_cas_not_proven")
    else:
        raise ValueError("pointer_cas_not_proven")

    target = deepcopy(before["template"])
    key = "candidates/assets/"+manifest["zip_sha256"]+"-qualification.zip"
    object_ = aws.s3.get_object(Bucket=aws.settings["archive_bucket"],Key=key)
    require(object_["Body"].read() == content and object_.get("ServerSideEncryption")=="AES256"
            and object_.get("VersionId") not in (None,"null",""), "wrong_qualification_bytes")
    single(target,"AWS::Lambda::Function")[1]["Properties"]["Code"] = {
        "S3Bucket":aws.settings["archive_bucket"],"S3Key":key,"S3ObjectVersion":object_["VersionId"]}
    require(classify(before["template"],target,access_verified=True)[0] == "application",
            "qualification_is_not_code_only")
    # Deployment tooling changes were explicitly reviewed in the preceding owner gate.
    verify_github(commit)
    archive = "releases/"+identifier+"/"
    aws.immutable(archive+"qualification-intent.json",canonical(dict(baseline=before,target=target,commit=commit)))
    aws.update(target,"application",identifier)
    after=aws.snapshot()
    verify_health(after,target,manifest,aws.settings)
    require(before["latest"]["config"]==after["latest"]["config"] and before["mapping"]==after["mapping"]
            and before.get("rule")==after.get("rule") and before.get("secret_metadata")==after.get("secret_metadata"),
            "qualification_changed_settings")
    assembly=io.BytesIO()
    with zipfile.ZipFile(assembly,"w") as zip_:
        zip_.writestr("template.json",canonical(target))
    aws.immutable(archive+"lambda.zip",content)
    aws.immutable(archive+"assembly.zip",assembly.getvalue())
    aws.immutable(archive+"bundle.json",canonical(dict(manifest=manifest,target=target,baseline=before,qualification=True)))
    aws.finish(dict(schema_version=1,release=identifier,result="verified",tooling_commit=commit,
        manifest=manifest,compatibility_sha256=compatibility(target),rollback_release=None),after)
    # Only positive checks performed above are recorded. Installation/admin checks remain separate.
    checks={key:False for key in PROOF_CHECKS}
    for key in ("application_success","deny_missing_executor","deny_privileged_executor","deny_iam",
                "deny_runtime_configuration","deny_execute_changeset","deny_bootstrap","deny_other_stack",
                "exact_provider_path_verified","baseline_seed_verified","pointer_scope_verified"):
        checks[key]=True
    aws.immutable(archive+"qualification.json",canonical(dict(schema_version=2,deployment_policy=POLICY,checks=checks,access_sha256=aws.access_fingerprint(),
        source_commit=commit,release=identifier,operation="same_verified_bytes_code_location_update")))
    print("Scoped application update, unchanged settings and denial checks verified. Automatic mode remains disabled.")


if __name__=="__main__":
    os.umask(0o077)
    capture=io.StringIO()
    try:
        from contextlib import redirect_stdout, redirect_stderr
        with redirect_stdout(capture), redirect_stderr(capture):
            main()
    except Exception:
        traceback.print_exc(file=capture)
        (Path(os.environ["RUNNER_TEMP"])/"qualification.local.txt").write_text(capture.getvalue())
        if PRIVATE_CONTEXT.get("aws"):
            try:
                PRIVATE_CONTEXT["aws"].immutable("releases/"+PRIVATE_CONTEXT["release"]+
                    "/qualification-failure-"+uuid.uuid4().hex+".txt",capture.getvalue().encode())
            except Exception:
                pass
        print("Application qualification failed. Inspect runtime state before retrying. Automatic mode remains disabled.")
        raise SystemExit(1)
    print("Scoped application update and permission checks verified. Automatic mode remains disabled.")
