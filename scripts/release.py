"""Trusted-main plan/apply/rollback coordinator. Public output is a fixed allowlist.

Never run an apply or seed operation without the separately authorized rollout.
All AWS changes go through an explicit owned CloudFormation executor; no CDK deploy,
bootstrap role, change set, hotswap, Lambda invocation or notification send is used.
"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from urllib.request import Request, urlopen

from scripts.build_lambda import canonical, sha256, zip_asset
from scripts.release_core import (Blocked, require, valid_release, verify_artifact, code_b64, check_alias_template, single,
    classify, compatibility, rollback_template, reuse_identical_version, public_summary, change_summary, without_metadata, zip_entries)
from scripts.release_aws import AWS, bindings, verify_health

from scripts.service_release import SERVICE, RUNTIME_LOCK, VERIFIER, APPLICATION_TESTS

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "ilancooke/finbot-" + SERVICE
PREFIX = SERVICE.upper()
SOURCE = "finbot_" + SERVICE
PRIVATE_CONTEXT = {}


def github(path):
    request = Request("https://api.github.com/repos/" + REPOSITORY + "/" + path,
        headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def verify_github(commit):
    require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY and os.environ.get("GITHUB_REF") == "refs/heads/main",
            "untrusted_workflow")
    require(os.environ.get("GITHUB_EVENT_NAME") in {"push", "workflow_dispatch"}, "untrusted_workflow")
    require(github("git/ref/heads/main")["object"]["sha"] == commit, "superseded_main")
    specification = json.loads((ROOT / "infra/delivery/phase0-setup.json").read_text())
    for environment in specification["github"]["environments"]:
        name = environment["name"]
        actual = github("environments/" + name)
        require(actual.get("can_admins_bypass") is False and actual.get("deployment_branch_policy") ==
                {"protected_branches": False, "custom_branch_policies": True}, "unsafe_environment")
        policies = github("environments/" + name + "/deployment-branch-policies?per_page=100")
        require(policies["total_count"] == 1 and [{"name": p["name"], "type": p["type"]} for p in policies["branch_policies"]]
                == [{"name": "main", "type": "branch"}], "unsafe_environment_branch")
        reviewers = [r for r in actual["protection_rules"] if r["type"] == "required_reviewers"]
        if name == "production-infrastructure":
            require(len(reviewers) == 1 and [(r["type"], r["reviewer"]["id"])
                    for r in reviewers[0]["reviewers"]] == [("User", 8453151)], "missing_infrastructure_reviewer")


def tooling_changed(previous, current):
    require(bool(re.fullmatch(r"[0-9a-f]{40}", previous)), "unknown_tooling_baseline")
    subprocess.run(["git", "merge-base", "--is-ancestor", previous, current], cwd=ROOT, check=True, capture_output=True)
    paths = subprocess.check_output(["git", "diff", "--name-only", previous, current], cwd=ROOT, text=True).splitlines()
    def application_or_docs(path):
        return (path.startswith("src/" + SOURCE + "/") or path in APPLICATION_TESTS or
                path == RUNTIME_LOCK or path == "README.md" or
                (path.startswith("docs/") and path.endswith(".md")))
    return any(not application_or_docs(path) for path in paths)


def write_private(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        stream.write(content)
    path.chmod(0o600)


def code_location(aws, content):
    from botocore.exceptions import ClientError
    key = "candidates/assets/" + sha256(content) + ".zip"
    try:
        # Conditional create avoids needing ListBucket on the candidate prefix:
        # S3 otherwise returns 403 for a missing object when listing is denied.
        version = aws.put(key, content)
    except ClientError as error:
        if error.response["Error"]["Code"] != "PreconditionFailed":
            raise
        response = aws.s3.get_object(Bucket=aws.settings["archive_bucket"], Key=key)
        require(response.get("ServerSideEncryption") == "AES256" and response["Body"].read(50 * 1024 * 1024 + 1) == content,
                "existing_asset_mismatch")
        version = response["VersionId"]
    require(version not in (None, "null", ""), "unversioned_archive")
    return dict(S3Bucket=aws.settings["archive_bucket"], S3Key=key, S3ObjectVersion=version)


def synthesize(directory, artifact, config, location, *, baseline=None):
    configuration = directory / "config.local.json"
    location_path = directory / "code.local.json"
    write_private(configuration, config.encode())
    write_private(location_path, canonical(location))
    environment = {**os.environ, f"FINBOT_{PREFIX}_CONFIG": str(configuration),
        f"FINBOT_{PREFIX}_ARTIFACT_DIR": str(artifact.resolve()), f"FINBOT_{PREFIX}_CODE_LOCATION": str(location_path),
        "CDK_DISABLE_CLI_TELEMETRY": "1", "JSII_RUNTIME_PACKAGE_CACHE": str(directory / "jsii")}
    # Never inherit AWS credentials into the synthesizer. Lookups and telemetry are disabled.
    environment = {k: v for k, v in environment.items() if not k.startswith("AWS_")}
    environment.update(AWS_EC2_METADATA_DISABLED="true", AWS_CONFIG_FILE=os.devnull,
                       AWS_SHARED_CREDENTIALS_FILE=os.devnull, CDK_DISABLE_VERSION_CHECK="1")
    try:
        subprocess.run([str(ROOT / "node_modules/.bin/cdk"), "synth", "--strict", "--no-lookups", "--quiet",
            "--output", str(directory / "cdk.out")], cwd=ROOT, env=environment, check=True, capture_output=True, timeout=180)
    except subprocess.CalledProcessError as error:
        # entrypoint captures the complete annotated traceback privately.
        error.add_note((error.stdout + error.stderr).decode("utf-8", errors="replace"))
        raise
    template_path = directory / f"cdk.out/finbot-{SERVICE}-prod.template.json"
    template = reuse_identical_version(baseline, json.loads(template_path.read_text()))
    write_private(template_path, canonical(template))
    archive = directory / "assembly.zip"
    zip_asset(directory / "cdk.out", archive)
    return template, archive.read_bytes()


def prepare(aws, *, release, commit, artifact, rollback=None, directory):
    valid_release(release)
    verify_github(commit)
    aws.verify_account("plan")
    access_digest = aws.access_fingerprint()
    aws.drift()
    baseline = aws.snapshot()
    receipt = aws.baseline_receipt(baseline)
    access = aws.proof()
    if rollback:
        content, retained = aws.retained(rollback)
        manifest = retained["manifest"]
        require(retained["compatibility_sha256"] == compatibility(baseline["template"]), "incompatible_rollback")
        location = code_location(aws, content)
        target = rollback_template(baseline["template"], manifest, location)
        assembly_directory = directory / "rollback-assembly"
        write_private(assembly_directory / "template.json", canonical(target))
        write_private(assembly_directory / "rollback.json", canonical(dict(current_tooling_commit=commit, rollback_release=rollback)))
        zip_asset(assembly_directory, directory / "assembly.zip")
        assembly = (directory / "assembly.zip").read_bytes()
    else:
        content = (artifact / "lambda.zip").read_bytes()
        manifest = json.loads((artifact / "asset-manifest.json").read_text())
        require(manifest.get("artifact_origin") == "ci-build", "not_a_ci_build")
        verify_artifact(content, manifest, commit=commit, run_id=os.environ.get("CI_RUN_ID", os.environ["GITHUB_RUN_ID"]),
                        run_attempt=os.environ.get("CI_RUN_ATTEMPT", os.environ["GITHUB_RUN_ATTEMPT"]))
        require(manifest["runtime_lock_sha256"] == sha256((ROOT / RUNTIME_LOCK).read_bytes()), "wrong_runtime_lock")
        require(manifest.get("verifier_sha256") == sha256((ROOT / VERIFIER).read_bytes()), "wrong_native_verifier")
        location = code_location(aws, content)
        config = os.environ.pop(f"{PREFIX}_CONFIG_JSON")
        configuration = json.loads(config)
        require(configuration["account"] == aws.settings["account"] and configuration["region"] == aws.settings["region"]
                and configuration["stack_name"] == aws.settings["stack"], "wrong_configuration_target")
        target, assembly = synthesize(directory, artifact, config, location, baseline=baseline["template"])
    check_alias_template(target, manifest)
    require(single(target, "AWS::Lambda::Function")[1]["Properties"]["Code"] == location, "wrong_template_asset")
    require(len(canonical(target)) <= 51200, "template_requires_new_transfer_design")
    changed = tooling_changed(receipt["tooling_commit"], commit)
    route, reason = classify(baseline["template"], target, tooling_changed=changed, access_verified=access)
    # A no-op must also have identical actual code; it cannot mask unexpected runtime drift.
    if route == "noop":
        require(baseline["latest"]["sha"] == code_b64(manifest), "deployed_code_mismatch")
    verify_github(commit)
    prefix = "candidates/" + release + "/"
    assembly_version = aws.put(prefix + "assembly.zip", assembly)
    bundle = dict(schema_version=1, release=release, tooling_commit=commit, rollback_release=rollback,
        manifest=manifest, baseline=baseline, target=target, route=route, reason=reason,
        parent=aws.pointer_etag, access_sha256=access_digest,
        bindings_sha256=sha256(canonical(aws.settings)), assembly_sha256=sha256(assembly), assembly_version=assembly_version,
        code=location, compatibility_sha256=compatibility(target))
    aws.private_diff(prefix, baseline["template"], target)
    candidate_version = aws.put(prefix + "bundle.json", canonical(bundle))
    return bundle, candidate_version


def apply(aws, *, release, commit, candidate_version, expected_route, recovery=False):
    valid_release(release)
    verify_github(commit)
    aws.verify_account("infrastructure" if recovery else expected_route)
    access_digest = aws.access_fingerprint()
    raw = aws.get("candidates/" + release + "/bundle.json", version=candidate_version)
    bundle = json.loads(raw)
    require(bundle["schema_version"] == 1 and bundle["release"] == release and (recovery or bundle["tooling_commit"] == commit),
            "wrong_plan")
    require(bundle["access_sha256"] == access_digest, "changed_effective_access")
    require(bundle["bindings_sha256"] == sha256(canonical(aws.settings)), "changed_bindings")
    require(bundle["route"] == expected_route and expected_route in {"application", "infrastructure"}, "wrong_apply_identity")
    require(os.environ.get("DELIVERY_ENVIRONMENT") == ("production" if expected_route == "application" and not recovery else "production-infrastructure"), "wrong_apply_environment")
    assembly = aws.get("candidates/" + release + "/assembly.zip", version=bundle["assembly_version"])
    require(sha256(assembly) == bundle["assembly_sha256"], "wrong_assembly_checksum")
    code = aws.get(bundle["code"]["S3Key"], version=bundle["code"]["S3ObjectVersion"])
    verify_artifact(code, bundle["manifest"])
    check_alias_template(bundle["target"], bundle["manifest"])
    require(single(bundle["target"], "AWS::Lambda::Function")[1]["Properties"]["Code"] == bundle["code"], "wrong_template_asset")
    aws.drift()
    observed = aws.snapshot()
    before = bundle["baseline"]
    mode, receipt = aws.resume(bundle, candidate_version, observed, recovery=recovery)
    if mode == "current":
        return bundle
    route, reason = classify(before["template"], bundle["target"],
        tooling_changed=tooling_changed(receipt["tooling_commit"], bundle["tooling_commit"]), access_verified=aws.proof())
    require((route, reason) == (expected_route, bundle["reason"]), "changed_plan_classification")
    verify_github(commit)
    if mode == "deploy":
        aws.start(bundle, candidate_version)
        if without_metadata(before["template"]) != without_metadata(bundle["target"]):
            PRIVATE_CONTEXT["mutation_started"] = True
            aws.update(bundle["target"], route, release)
    else:
        require(observed["stack_id"] == before["stack_id"], "changed_stack_identity")
        require(observed["role"] == aws.settings[route + "_executor_arn"] or
                (observed["role"] == before["role"] and observed["template"] == before["template"]),
                "unexpected_stack_executor")
    # CloudFormation completion can precede propagation to read APIs. Retry only
    # metadata verification; never re-submit the update or invoke the function.
    for attempt in range(12):
        try:
            after = aws.snapshot()
            verify_health(after, bundle["target"], bundle["manifest"], aws.settings)
            break
        except Blocked:
            if attempt == 11:
                raise
            time.sleep(5)
    if mode == "repair":
        require(after == observed, "changed_recovery_target")
    require(before.get("secret_metadata") == after.get("secret_metadata"), "secret_metadata_changed")
    if route == "application" or bundle["rollback_release"]:
        require(before["latest"]["config"] == after["latest"]["config"] and before["mapping"] == after["mapping"]
                and before.get("rule") == after.get("rule"), "operational_state_changed")
    archive = "releases/" + release + "/"
    aws.immutable(archive + "lambda.zip", code)
    aws.immutable(archive + "assembly.zip", assembly)
    aws.immutable(archive + "bundle.json", raw)
    receipt = dict(schema_version=1, release=release, result="verified", tooling_commit=bundle["tooling_commit"],
        manifest=bundle["manifest"], compatibility_sha256=compatibility(after["template"]),
        after_signature=sha256(canonical(after)), rollback_release=bundle["rollback_release"])
    # Commit immutable evidence before advancing the current-release pointer.
    aws.finish(receipt, after)
    return bundle


def seed(aws, *, release, commit, artifact):
    """Installer-only archival operation, never reachable through a delivery workflow.

    Input is the revalidated existing ZIP with hosted native verification, not a
    rebuilt substitute. This operation changes archive objects only.
    """
    require(release.startswith("seed-") and release == aws.settings["seed_release"], "invalid_seed_release")
    valid_release(release)
    aws.verify_account()
    content = (artifact / "lambda.zip").read_bytes()
    manifest = json.loads((artifact / "asset-manifest.json").read_text())
    verify_artifact(content, manifest, commit=commit)
    require(manifest.get("artifact_origin") == "verified-deployed-seed", "not_a_deployed_seed")
    state = aws.snapshot()
    require(state["latest"]["sha"] == code_b64(manifest), "seed_not_live_code")
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() == commit, "wrong_seed_source")
    application = {e["path"]: e["sha256"] for e in manifest["files"] if e["path"].startswith(SOURCE + "/")}
    local = {p.relative_to(ROOT / "src").as_posix(): sha256(p.read_bytes()) for p in (ROOT / "src" / SOURCE).rglob("*")
             if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith(".pyc")}
    require(application == local, "seed_source_mismatch")
    aws.immutable(f"releases/{release}/lambda.zip", content)
    receipt = dict(schema_version=1, release=release, result="verified", tooling_commit=commit, manifest=manifest,
        compatibility_sha256=compatibility(state["template"]), after_signature=sha256(canonical(state)), rollback_release=None)
    aws.finish(receipt, state, seed=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["plan", "apply", "seed", "recover"])
    parser.add_argument("--artifact", type=Path, default=ROOT / "build")
    parser.add_argument("--rollback", default="")
    args = parser.parse_args(argv)
    release = valid_release(os.environ["RELEASE_ID"])
    commit = os.environ["GITHUB_SHA"]
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() == commit, "wrong_checkout")
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True), "dirty_release_tools")
    aws = AWS(json.loads(os.environ.pop(f"{PREFIX}_DELIVERY_BINDINGS")))
    PRIVATE_CONTEXT.update(aws=aws, release=release, operation=args.operation, mutation_started=False)
    with tempfile.TemporaryDirectory(prefix=f"{SERVICE}-release-") as temporary:
        directory = Path(temporary)
        if args.operation == "plan" and os.environ.get("RECOVER_RELEASE"):
            verify_github(commit)
            aws.verify_account("plan")
            aws.drift()
            release = valid_release(os.environ["RECOVER_RELEASE"])
            state = aws.snapshot()
            version, approved, changes = aws.preview_repair(release, state)
            verify_health(state, approved["target"], approved["manifest"], aws.settings)
            with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                output.write(f"plan_id={release}\nroute=infrastructure\nenvironment=production-infrastructure\ncandidate_version={version}\n")
            return (f"Repair archive for `{release}`. Live target verified. Differences from the previous receipt include "
                    f"{changes}. Approval repairs evidence only. No runtime update will be submitted.\n")
        if args.operation == "plan":
            bundle, version = prepare(aws, release=release, commit=commit, artifact=args.artifact, rollback=args.rollback or None, directory=directory)
            with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                output.write(f"plan_id={release}\nroute={bundle['route']}\ncandidate_version={version}\n")
                output.write("environment=" + ("production" if bundle["route"] == "application" else "production-infrastructure") + "\n")
        elif args.operation == "recover":
            verify_github(commit)
            aws.verify_account("infrastructure")
            version, approved = aws.recovery_candidate(release)
            require(version == os.environ["CANDIDATE_VERSION"], "changed_recovery_plan")
            bundle = apply(aws, release=release, commit=commit, candidate_version=version,
                           expected_route=approved["route"], recovery=True)
        elif args.operation == "apply":
            bundle = apply(aws, release=release, commit=commit, candidate_version=os.environ["CANDIDATE_VERSION"], expected_route=os.environ["EXPECTED_ROUTE"])
        else:
            seed(aws, release=release, commit=commit, artifact=args.artifact)
            return "Verified baseline archived; no runtime changes performed.\n"
        if args.operation == "recover":
            return f"Verified release `{release}` and repaired the archive without a runtime update.\n"
        review = ""
        if bundle["route"] == "infrastructure":
            mapping = single(bundle["target"], "AWS::Lambda::EventSourceMapping")[1]["Properties"]
            review = ("Processing will be enabled. " if mapping["Enabled"] else "Processing will be paused. ")
            review += ("Review additions, removals and possible replacements in the private candidate diff. "
                       "CloudFormation handles failed updates. Use retained code only with compatible settings.\n")
        return review + public_summary(release, bundle["tooling_commit"], bundle["route"], bundle["reason"], "verified" if args.operation in ("apply", "recover") else "planned") + "\n" + change_summary(bundle["baseline"]["template"], bundle["target"])


def entrypoint(argv=None):
    # Neither subprocess errors nor SDK exception strings may reach public job logs.
    os.umask(0o077)
    PRIVATE_CONTEXT.clear()
    diagnostics = io.StringIO()
    try:
        with redirect_stdout(diagnostics), redirect_stderr(diagnostics):
            summary = main(argv)
        status = 0
    except Exception as error:
        traceback.print_exc(file=diagnostics)
        summary = "Release blocked or failed; inspect the private release diagnostics. No replay or resend was attempted.\n"
        if isinstance(error, Blocked) and str(error) in {
                "unrecognized_baseline", "changed_release_parent", "changed_recovery_plan", "superseded_main",
                "changed_effective_access", "unexplained_drift", "changed_completed_release", "unstable_stack",
                "missing_infrastructure_reviewer", "wrong_delivery_identity"}:
            summary += f"Stopped at `{error}`. Check the current release and private evidence before retrying.\n"
        if PRIVATE_CONTEXT.get("mutation_started"):
            summary += "CloudFormation update was attempted; verify its completion and service health before retrying.\n"
        else:
            summary += "No runtime update was submitted by this attempt.\n"
        status = 1
    # The local diagnostic path is private and never uploaded as a GitHub artifact.
    directory = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / f"{SERVICE}-private"
    write_private(directory / "diagnostics.local.txt", diagnostics.getvalue().encode())
    aws = PRIVATE_CONTEXT.get("aws")
    if diagnostics.getvalue() and aws is not None and aws.account_verified:
        try:
            prefix = "candidates" if PRIVATE_CONTEXT["operation"] == "plan" else "releases"
            aws.put(f"{prefix}/{PRIVATE_CONTEXT['release']}/diagnostics-{uuid.uuid4().hex}.txt", diagnostics.getvalue().encode())
        except Exception:
            # The original failure and local diagnostics remain; never print an SDK exception.
            pass
    print(summary, end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            output.write(summary)
    return status


if __name__ == "__main__":
    raise SystemExit(entrypoint())
