"""Prepare one private, reviewable installation bundle. Makes no AWS/GitHub changes."""
import argparse
import json
import os
from pathlib import Path
import re
import uuid

from aws_cdk import App, Environment
from infra.cdk.delivery_access import DeliveryAccessStack
from scripts.build_lambda import canonical, sha256
from scripts.release_core import require

ROOT = Path(__file__).resolve().parents[1]


def prepare(setup, output):
    from scripts.release_aws import PROOF_CHECKS, bindings
    from scripts.authorization import POLICY
    names = {"account", "region", "stack", "archive_bucket", "worker_role_arn", "mapping_uuid", "legacy_asset_arn",
             "source_subscription_arn", "email_subscription_arn"}
    require(set(setup) == names, "invalid_setup")
    uuid.UUID(setup["mapping_uuid"])
    require(setup["legacy_asset_arn"].startswith("arn:aws:s3:::") and "*" not in setup["legacy_asset_arn"], "invalid_legacy_asset")
    for key in ("source_subscription_arn", "email_subscription_arn"):
        require(re.fullmatch(rf"arn:aws:sns:{setup['region']}:{setup['account']}:[A-Za-z0-9_-]+:[0-9a-f-]{{36}}", setup[key]) is not None,
                "invalid_owned_subscription")
    roles = {kind: f"arn:aws:iam::{setup['account']}:role/finbot-notifications-{kind}-executor"
             for kind in ("application", "infrastructure")}
    value = bindings({**{k: setup[k] for k in ("account", "region", "stack", "archive_bucket", "worker_role_arn")},
        **{kind + "_executor_arn": arn for kind, arn in roles.items()}, "seed_release": "seed-" + "0" * 16,
        "automatic_application_enabled": False, "permissions_proof": None})
    output = Path(output)
    require(not output.resolve().is_relative_to(ROOT) or output.resolve().is_relative_to(ROOT / "build"), "setup_output_must_be_private")
    require(not output.exists(), "setup_output_already_exists")
    output.mkdir(parents=True, mode=0o700)
    os.chmod(output, 0o700)
    app = App(outdir=str(output / "cdk.out"), context={"@aws-cdk/core:checkSecretUsage": True})
    stack = DeliveryAccessStack(app, "finbot-notifications-delivery-access", setup=setup,
        env=Environment(account=setup["account"], region=setup["region"]))
    assembly = app.synth(validate_on_synthesis=True)
    environment = json.loads((ROOT / "infra/delivery/phase0-setup.json").read_text())["github"]
    (output / "github-environments.json").write_bytes(canonical(environment) + b"\n")
    (output / "permission-proof.example.json").write_bytes(canonical(dict(
        schema_version=2, deployment_policy=POLICY, account=value["account"], stack=value["stack"],
        application_executor_arn=value["application_executor_arn"], source_commit="REVIEW_ACTUAL_QUALIFICATION_COMMIT",
        qualification_release="REVIEW_ACTUAL_QUALIFICATION_RELEASE",
        qualification_evidence={"key": "authorization/qualification.json", "version_id": "REVIEW_VERSION", "sha256": "REVIEW_SHA256"},
        policy_evidence={"key": "authorization/policy.json", "version_id": "REVIEW_VERSION", "sha256": "REVIEW_SHA256"},
        access_sha256="REVIEW_INSTALLED_ACCESS_FINGERPRINT", checks={key: False for key in PROOF_CHECKS})))
    (output / "bindings.local.json").write_bytes(canonical(value) + b"\n")
    (output / "review.local.json").write_bytes(canonical(dict(applied=False, delivery_enabled=False,
        access_template_sha256=sha256(canonical(assembly.get_stack_by_name(stack.stack_name).template)),
        requirements=["separate_rollout_authorization", "revalidated_private_configuration", "authorized_baseline_archive_seed",
            "administrator_attaches_runtime_boundary_before_infrastructure_identity_use", "github_main_only_environments",
            "no_pending_legacy_jobs", "reviewed_initial_alias_migration", "effective_allow_and_deny_tests",
            "provider_request_path_proof_before_automatic_application_enablement"])) + b"\n")
    for file in output.rglob("*"):
        file.chmod(0o700 if file.is_dir() else 0o600)
    return output


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--example", action="store_true")
    choice.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    setup = json.loads((ROOT / "infra/delivery/setup.example.json" if args.example else args.config).read_text())
    prepare(setup, args.output)
    print("Private installation review bundle prepared; nothing applied.")


if __name__ == "__main__":
    main()
