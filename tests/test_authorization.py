"""Pinned evidence validates real qualification separately from the new trust policy."""
from copy import deepcopy
import json

import pytest

from scripts.authorization import POLICY, PROOF_CHECKS, QUALIFICATION_CHECKS, read_evidence, validate_proof
from scripts.build_lambda import canonical, sha256
from scripts.release_aws import AWS
from scripts.release_core import Blocked
from test_release_tools import config, COMMIT


@pytest.fixture
def authorization(config):
    objects = {}
    def store(key, value):
        ref = dict(key="authorization/" + key + ".json", version_id="version-1", sha256=sha256(canonical(value)))
        objects[(ref["key"], ref["version_id"])] = canonical(value)
        return ref
    q = dict(access_sha256="f" * 64, source_commit=COMMIT, release="100-1",
        checks={k: True for k in QUALIFICATION_CHECKS})
    # Original actual qualification did not claim the separate installer checks.
    q["checks"].update(github_gates_verified=False, independent_workflow_protection=False)
    qref = store("qualification", dict(qualification=q))
    previous = dict(account=config["account"], stack=config["stack"], application_executor_arn=config["application_executor_arn"],
        access_sha256=q["access_sha256"], source_commit=COMMIT, qualification_release=q["release"],
        checks={**{k: True for k in PROOF_CHECKS}, "independent_workflow_protection": True})
    policy = dict(schema_version=1, deployment_policy=POLICY, account=config["account"], stack=config["stack"],
        application_executor_arn=config["application_executor_arn"], access_sha256=q["access_sha256"],
        qualification_release=q["release"], source_commit=COMMIT, qualification_evidence=qref,
        previous_authorization=store("previous", previous),
        tooling_commit="b" * 40, observed_at="2026-12-28T00:00:00+00:00",
        provider_path=dict(assessment="unchanged", qualification_release=q["release"], access_sha256=q["access_sha256"]),
        environments={n: dict(can_admins_bypass=False,
            deployment_branch_policy=dict(protected_branches=False, custom_branch_policies=True),
            branches=[dict(name="main", type="branch")], custom_app_ids=[],
            reviewers=[dict(type="User", id=8453151)] if n == "production-infrastructure" else [])
            for n in ("production-plan", "production", "production-infrastructure")},
        oidc=dict(use_immutable_subject=True, sub_claim_prefix="repo:ilancooke@8453151/finbot-notifications@1484113697"))
    proof = {k: policy[k] for k in ("account", "stack", "application_executor_arn", "access_sha256", "qualification_release", "source_commit")}
    proof.update(schema_version=2, deployment_policy=POLICY, qualification_evidence=qref,
        policy_evidence=store("policy", policy), checks={k: True for k in PROOF_CHECKS})
    aws = AWS(config)
    aws.settings["automatic_application_enabled"] = True
    aws.get = lambda key, version: objects[(key, version)]
    aws.access_fingerprint = lambda: "f" * 64
    def publish():
        proof["qualification_evidence"] = policy["qualification_evidence"] = store("qualification", dict(qualification=q))
        proof["policy_evidence"] = store("policy", policy)
        aws.settings["permissions_proof"] = store("proof", proof)
    publish()
    return aws, proof, policy, q, objects, publish


def test_new_policy_reuses_actual_evidence_without_reasserting_independent_review(authorization):
    aws, proof, _, q, _, _ = authorization
    assert aws.proof() is True
    assert "independent_workflow_protection" not in proof["checks"]
    assert q["checks"]["independent_workflow_protection"] is False
    aws.settings["automatic_application_enabled"] = False
    aws.get = lambda *a, **kw: pytest.fail("disabled mode must not read authorization")
    assert aws.proof() is False


@pytest.mark.parametrize("field,value", [("schema_version", 1), ("schema_version", True), ("schema_version", None),
    ("deployment_policy", "independent-app"), ("stack", "other"), ("account", "999999999999"),
    ("application_executor_arn", "arn:other"), ("access_sha256", "e" * 64),
    ("qualification_release", "999-1"), ("source_commit", "c" * 40)])
def test_old_unknown_or_wrong_identity_proof_is_rejected(authorization, field, value):
    aws, proof, _, _, _, publish = authorization
    proof[field] = value
    publish()
    with pytest.raises(Blocked): aws.proof()


@pytest.mark.parametrize("check", PROOF_CHECKS + ("independent_workflow_protection",))
def test_false_missing_or_fabricated_independence_checks_cannot_authorize(authorization, check):
    aws, proof, _, _, _, publish = authorization
    proof["checks"][check] = check == "independent_workflow_protection"
    publish()
    with pytest.raises(Blocked, match="unverified_permissions"): aws.proof()
    proof["checks"].pop(check)
    publish()
    if check != "independent_workflow_protection":
        with pytest.raises(Blocked, match="unverified_permissions"): aws.proof()


@pytest.mark.parametrize("field,value", [("version_id", "null"), ("version_id", ""), ("version_id", None),
    ("key", "releases/fake.json"), ("key", "authorization/../fake"), ("sha256", "0" * 64)])
def test_all_references_are_versioned_private_and_hash_checked(authorization, field, value):
    aws, _, _, _, _, _ = authorization
    aws.settings["permissions_proof"][field] = value
    with pytest.raises(Blocked): aws.proof()


@pytest.mark.parametrize("which", ["qualification", "policy", "proof", "previous"])
def test_tampered_evidence_bytes_block(authorization, which):
    aws, proof, policy, _, objects, _ = authorization
    ref = (aws.settings["permissions_proof"] if which == "proof" else
           policy["previous_authorization"] if which == "previous" else proof[which + "_evidence"])
    objects[(ref["key"], ref["version_id"])] += b" "
    with pytest.raises(Blocked, match="wrong_evidence_checksum"): aws.proof()


@pytest.mark.parametrize("check", QUALIFICATION_CHECKS)
def test_actual_denials_provider_success_and_cas_cannot_be_substituted_by_admin_booleans(authorization, check):
    aws, _, _, q, _, publish = authorization
    q["checks"][check] = False
    publish()
    with pytest.raises(Blocked, match="unverified_qualification"): aws.proof()


@pytest.mark.parametrize("fault", ["app", "bypass", "reviewer", "production_reviewer", "branch", "oidc", "provider", "identity", "qref", "revision", "timestamp"])
def test_policy_evidence_must_describe_new_gates_and_same_access(authorization, fault):
    aws, _, policy, _, _, publish = authorization
    if fault == "app": policy["environments"]["production"]["custom_app_ids"] = [6420387]
    if fault == "bypass": policy["environments"]["production"]["can_admins_bypass"] = True
    if fault == "reviewer": policy["environments"]["production-infrastructure"]["reviewers"].append(dict(type="User", id=1))
    if fault == "production_reviewer": policy["environments"]["production"]["reviewers"] = [dict(type="User", id=8453151)]
    if fault == "branch": policy["environments"]["production"]["branches"] = [dict(type="branch", name="*")]
    if fault == "oidc": policy["oidc"]["use_immutable_subject"] = False
    if fault == "provider": policy["provider_path"]["assessment"] = "changed"
    if fault == "identity": policy["stack"] = "other"
    if fault == "qref": policy["qualification_release"] = "200-1"
    if fault == "revision": policy["tooling_commit"] = "main"
    if fault == "timestamp": policy["observed_at"] = "2026-12-28"
    publish()
    with pytest.raises(Blocked): aws.proof()


def test_fresh_access_is_compared_on_each_new_job(authorization):
    aws, _, _, _, _, _ = authorization
    aws.access_fingerprint = lambda: "changed"
    with pytest.raises(Blocked, match="changed_effective_access"): aws.proof()
