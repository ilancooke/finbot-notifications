"""Guard the inert phase-0 setup specification; this does not test live IAM."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "infra/delivery/phase0-setup.json"


def specification():
    return json.loads(SETUP.read_text())


def test_setup_cannot_activate_delivery_or_replace_rollout_authorization():
    value = specification()
    assert value["package"] == ROOT.name
    assert value["status"] == "proposal_only"
    activation = value["activation"]
    assert activation["applied"] is False
    assert activation["delivery_enabled_by_this_file"] is False
    assert activation["requires_separate_rollout_authorization"] is True
    assert activation["requires_verified_baseline_archive_seed"] is True
    assert activation["requires_effective_iam_boundary_tests"] is True
    assert value["rollback"]["live_rollback_exercise_authorized"] is False
    assert value["rollback"]["storage_rollback_automatic"] is False


def test_production_subjects_and_gates_cannot_broaden_beyond_main():
    value = specification()
    environments = {e["name"]: e for e in value["github"]["environments"]}
    assert set(environments) == {"production-plan", "production", "production-infrastructure"}
    assert value["github"]["branch_policy_api_body"] == {"name": "main", "type": "branch"}
    for environment in environments.values():
        body = environment["api_body"]
        assert body["deployment_branch_policy"] == {"protected_branches": False, "custom_branch_policies": True}
        assert body["can_admins_bypass"] is False
    assert environments["production-infrastructure"]["api_body"]["reviewers"]
    assert environments["production"]["api_body"]["reviewers"] == []
    prefix = value["github"]["oidc_subject_prefix"]
    assert re.fullmatch(r"repo:[^/*:]+@\d+/[^/*:]+@\d+", prefix)
    expected = {"plan": "production-plan", "application": "production", "infrastructure": "production-infrastructure"}
    assert {r["subject"] for r in value["roles"].values()} == {prefix + ":environment:" + e for e in expected.values()}
    for role, environment in expected.items():
        assert value["roles"][role]["subject"] == prefix + ":environment:" + environment
    assert value["github"]["cancel_active_handoffs"] is False


def test_automatic_role_cannot_inherit_infrastructure_or_bootstrap_authority():
    value = specification()
    application = value["roles"]["application"]
    for key in ("may_assume_generic_bootstrap_roles", "may_change_iam", "may_change_operational_configuration", "may_apply_infrastructure", "may_execute_preexisting_privileged_changesets"):
        assert application[key] is False
    infrastructure = value["roles"]["infrastructure"]
    assert infrastructure["requires_github_approval"] is True
    for key in ("may_modify_delivery_access_stack", "may_modify_shared_bootstrap", "may_expand_own_privileges"):
        assert infrastructure[key] is False
    if value["service_kind"] == "lambda":
        assert application["execution_mode"] == "constrained_cloudformation"
        assert application["explicit_constrained_execution_role_required"] is True
        assert application["omitted_or_privileged_execution_role_must_be_denied"] is True
        assert {item["change"] for item in value["automatic_allowlist"]} == {"Properties.Code_only", "publish_and_retain_versions", "FunctionVersion_only"}
    else:
        assert application["execution_mode"] == "existing_singleton_handoff"
        assert {item["change"] for item in value["automatic_allowlist"]} == {"container_image_digest_only", "singleton_handoff_only"}
    assert {"iam_or_resource_policies", "environment_or_operational_configuration", "consumption_or_recovery_state", "mixed_application_and_infrastructure"} <= set(value["approval_required"])
    assert {"wrong_artifact_or_checksum", "changed_deployed_baseline", "unexplained_drift", "incompatible_rollback"} <= set(value["blocked_until_replanned"])


def test_setup_contains_no_real_account_or_recipient_values():
    text = SETUP.read_text()
    assert not re.search(r"(?<!\d)\d{12}(?!\d)", text)
    assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    value = specification()
    assert value["roles"]["plan"]["may_read_provider_secret"] is False
    assert value["roles"]["plan"]["production_operations"] == "read_only"
    assert value["private_output"]["raw_production_templates_public"] is False
    assert value["private_output"]["raw_config_or_diffs_public"] is False


def test_owner_reviewed_main_policy_routes_by_target_not_tooling_paths():
    value = specification()
    assert value["deployment_policy"] == "owner-reviewed-main-v1"
    assert value["authorization_schema_version"] == 2
    assert "release_tooling_or_authorization_rules" not in value["approval_required"]
    assert "unknown_or_unsupported_target_change" in value["blocked_until_replanned"]
