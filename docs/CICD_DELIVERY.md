# Delivery implementation and installation boundary

**Deploy Guard retirement — 2026-12-28:** all three service cutovers are complete.
The GitHub App, two dedicated AWS stacks, webhook table and pinned host ZIP version
are removed; App-only source was retired from workspace tooling. The dedicated
secret has 30-day recovery until 2027-01-27 17:13:51.395 UTC; restoring it cannot
restore the App. Audit logs retain 30-day event retention, owner `ilancooke`, group
review 2027-01-27; group deletion requires separate authorization. Service resources,
shared release storage/tooling, historical authorization/qualification objects and
release receipts remain. Current proof validation still needs those old evidence
objects. Routine delivery and recovery use the installed owner-reviewed-main policy.

**Simplification status: installed and enabled.** Notifications uses schema-2
`owner-reviewed-main-v1` authorization and no custom deployment-protection rule.
The [policy transition record](CICD_POLICY_TRANSITION.md) preserves the controlled
cutover procedure. No deployment IAM grant or runtime setting changed. All three
services now use owner-reviewed-main delivery.

Phase 4 installation, alias migration and actual restricted-role qualification
are complete. Automatic application delivery is enabled: push main and watch CI.
Supported infrastructure/settings changes retain owner approval. The installed
Phase 4 App/pin step has been replaced by owner review before merging main. Main-only
environments retain disabled administrator bypass and exact infrastructure review.

Phase 0 observed the original unversioned pilot; Phase 1 prepared the replacement.
The setup procedures below describe one-time installation or a fresh installation,
not steps to repeat for routine releases. Example bindings safely default off.

## What is implemented

- `ci.yml`: credential-free checks, deterministic exact-commit/run/attempt ZIP,
  isolated native Linux/Python 3.13 execution of its imports/schema/synthetic
  preview, synthetic application/access synths, pinned action/workflow validation.
- `delivery.yml`: one reusable main-only coordinator and production lock, private
  planning, one classified path, approval where needed, unchanged-baseline and
  current-main checks, explicit CloudFormation executor, exact identity/health
  verification, immutable successful archive receipt.
- `rollback.yml`: current main tooling, same coordinator and lock, retained compatible
  application ZIP; no dependency on GitHub CI artifact retention.
- `stack.py`: retained versions, production alias and both triggers on that alias;
  preserved table/queue/subscription/function/role/mapping logical IDs.
- `delivery_access.py`: separately administered private retained/versioned SSE-S3
  archive, three exact-environment OIDC roles, two scoped CloudFormation executors
  and a separately administered maximum runtime permissions boundary.

See [DEPLOYMENT.md](DEPLOYMENT.md) for the operator experience. Runtime/event
contracts, recipient, cutoff, limits and dispatch/recovery behavior are unchanged.

## CloudFormation permission boundary

Application and infrastructure jobs use the exact owned stack with direct
`UpdateStack`, consuming the privately synthesized template. They explicitly select
separate execution roles. IAM denies omitted/mismatched role requests and permits
`PassRole` only for the intended executor. There is no change-set execution, CDK
bootstrap-role assumption or hotswap path. Neither identity can operate the access
stack or modify its own roles/boundary. The ordinary executor allows only owned
code/version/alias operations and required reads; it explicitly denies configuration,
IAM and function deletion. Removed/replaced versions have both retention policies.

The infrastructure executor has bounded own-service control, including only the
existing worker role's inline policies and passing that exact runtime role. The
runtime maximum boundary limits access to the service's own table/index, input
queue, email topic and logs. An authorized administrator must attach this boundary
to the existing worker role **before** enabling infrastructure credentials; the
pipeline verifies its presence. The service template then preserves that boundary.
The infrastructure executor cannot remove/replace it or change managed policies or
role trust. Its capability contract intentionally excludes subscription creation,
message sending, business data writes, destructive storage operations and arbitrary
new infrastructure. Larger changes need a separately reviewed setup migration.

AWS documents that updating a Lambda function through CloudFormation can call both
configuration and code APIs. Phase 4 proved actual code-only success through the
restricted executor and exercised the required permission denials. The ordinary
executor still denies `UpdateFunctionConfiguration`; its authority was not broadened.
Installed bindings enable automatic mode with immutable qualification evidence.
Fresh setup bindings default false until this proof is established. If a later
provider/access change invalidates that path, block automatic releases and requalify;
do not add configuration authority to the routine executor or substitute offline
assertions for effective permission evidence.
See [Lambda CloudFormation behavior](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-lambda-function.html),
[stack service-role reuse](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html)
and [CloudFormation authorization keys](https://docs.aws.amazon.com/service-authorization/latest/reference/list_cloudformation.html).

All planning/apply identities and both associated executors receive configuration
metadata reads needed for CloudFormation drift checks: owned role/queue/table/topic,
the two exact existing subscription ARNs, function/alias/mapping, rule, logs and
alarms. These include no message reads, log-event reads or business-record reads.
CloudFormation type-configuration lookup and CloudWatch Logs group/resource-policy
describes require wildcard resource scope because those metadata APIs do not
support resource-level authorization. They grant no mutation or Secrets Manager/SSM parameter access. Review
account-wide extension-configuration visibility as part of the access installation. A restricted executor becoming associated with the stack must not prevent
the next drift check; verify that path during installation. See
[AWS drift prerequisites](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-cfn-stack-drift.html).

Workflow API actions were generated with IAM Policy Autopilot 0.5.0. The checked
`sdk-actions.json` is an analysis catalogue, **not a deployable policy**. The access
stack selects a reviewed subset and narrows resources/conditions; it deliberately
omits extraneous suggested actions such as KMS, S3 ACLs, generic stack listing and
stack-policy updates. Provider permissions were checked against read-only
CloudFormation `DescribeType` handler schemas. Autopilot reproducibility command
(for access maintainers only, protected account/region variables, output private):

```bash
DISABLE_IAM_POLICY_AUTOPILOT_TELEMETRY=true uvx iam-policy-autopilot@0.5.0 generate-policies \
  "$PWD/scripts/release_aws.py" "$PWD/scripts/release.py" "$PWD/scripts/release_history.py" \
  --account "$AWS_ACCOUNT_ID" --region "$AWS_REGION" \
  --service-hints cloudformation lambda events s3 sts iam --pretty \
  > "$PRIVATE_REVIEW/sdk-baseline.local.json"
```

This generation command does not apply policies. Review the generated baseline and
scope matrix when delivery API calls change. No bootstrap or administrator grant
belongs in the reviewed subset.

## Prepare the installation review once

Create an ignored `*.local.json` copy of `infra/delivery/setup.example.json` with
the revalidated account, region, existing worker role ARN and event mapping UUID,
chosen globally unique package archive name, the two exact existing source/email
subscription ARNs (read-only drift inspection), and exact existing bootstrap ZIP ARN.
The latter is read-only access for CloudFormation rollback during migration; it is
not permission to publish to or administer the bootstrap bucket. Keep the current
private runtime configuration separately. Never substitute initial disabled/example
settings for the activated pilot.

Prepare the review bundle through one entry point, without AWS/GitHub mutations:

```bash
JSII_RUNTIME_PACKAGE_CACHE=disabled CDK_DISABLE_CLI_TELEMETRY=1 \
  .venv/bin/python -m scripts.prepare_delivery_setup \
  --config /private/path/notifications-delivery.local.json \
  --output /private/path/notifications-delivery-review
```

The output directory must be new. It and all children are owner-only. It contains
an offline access-stack assembly, environment API payloads, initial disabled
bindings and a review requirements manifest. Keep production values/templates and
failure output private. CI runs the same preparation with `--example` only. Do not
apply generated assets as part of a routine application release. A fresh or changed
access installation requires separately reviewed administrator execution.

The authorized installation must review/apply this access stack separately, attach
the runtime maximum boundary, install main-only environments with infrastructure
reviewer/admin-bypass-disabled, seed the archive, publish workflows with delivery
disabled, migrate the alias through approval, prove permissions, and then enable
the agreed delivery mode. No delivery role can install its own access resources.
If attaching the runtime boundary produces CloudFormation drift, reconcile that
exact reviewed change through the installer before seeding; never suppress drift
in the delivery planner. This is a one-time administrator operation; repeated
application pushes use Actions.

## Protected deployment settings

| Scope | Setting | Purpose |
| --- | --- | --- |
| Repository variable | `NOTIFICATIONS_DELIVERY_ENABLED` | Missing/false disables all delivery and rollback jobs |
| Each production environment variable | `AWS_REGION` | Explicit installation region |
| `production-plan` secret | `NOTIFICATIONS_PLAN_ROLE_ARN` | Planning OIDC identity |
| `production-plan` secret | `NOTIFICATIONS_CONFIG_JSON` | Exact current private runtime configuration, including consumption |
| All three environments secret | `NOTIFICATIONS_DELIVERY_BINDINGS` | Same protected bindings JSON from the reviewed setup |
| `production` secret | `NOTIFICATIONS_APPLY_ROLE_ARN` | Restricted application OIDC role |
| `production-infrastructure` secret | `NOTIFICATIONS_APPLY_ROLE_ARN` | Distinct reviewed infrastructure OIDC role |

Bindings include target/account/archive, exact executor/runtime role ARNs, verified
seed release ID, automatic-mode flag and optional immutable permissions-proof
reference. They contain no recipient or provider credentials. Production config
exists only in protected planning and temporary private files; apply reads the
version-pinned private plan without receiving settings separately. Pull requests
get neither production environment nor OIDC permission. Custom immutable repository
subjects are the phase-0 verified values; installation must recheck the actual
GitHub OIDC customization before enabling access.

## Installed notifications rollout

Phase 4 originally installed the access/archive stack, protected GitHub environments
and independent deployment-protection App. The alias migration and restricted
application-role qualification succeeded, preserving pilot settings. Automatic
application bindings now reference immutable private permission evidence; the
repository delivery flag controls whether new delivery jobs start. Installation
examples below remain safe defaults, not the current live activation record.
Actual qualification
[52175754012](https://github.com/ilancooke/finbot-notifications/actions/runs/52175754012)
and normal main-push acceptance
[52176235717](https://github.com/ilancooke/finbot-notifications/actions/runs/52176235717)
passed. The acceptance used the application route without manual approval and
preserved pilot settings and enabled consumption. Private receipts retain detailed
proof; the repository flag `NOTIFICATIONS_DELIVERY_ENABLED` is enabled.

The simplification cutover removed only notifications' three App rules and installed
new immutable policy evidence bound to the unchanged actual permission fingerprint
and original qualification. Main-only restrictions, disabled administrator bypass
and exactly the infrastructure owner reviewer remain. Normal main-push acceptance
[52219690503](https://github.com/ilancooke/finbot-notifications/actions/runs/52219690503)
passed on the automatic application route without an App or manual approval. The
new alias version and exact tested ZIP were verified with original settings and
both enabled triggers preserved. Other packages and the App host were unchanged
at this Step 2 checkpoint; all three cutovers and Step 8 retirement subsequently
completed.

The one-time **Qualify restricted application delivery** workflow requires an
owner gate and refuses to run with automatic mode enabled. It uses the same
verified ZIP bytes under another immutable location, probes permission denials,
and verifies unchanged operational settings. It records qualification evidence
but cannot grant itself automatic authority or write the authorization prefix.
Its GitHub preflight uses the job token, and failures are captured privately from
the start of preflight. Routine releases do not use this workflow.

## Seed, proof and durable evidence

Before enabling any pipeline, archive the actual current Lambda ZIP and manifest,
with source parity, runtime, native Linux verification and live checksum rechecked.
Do not rebuild a replacement and call it the deployed baseline. An authorized
installer can use `python -m scripts.release seed --artifact <verified-directory>`
with protected bindings, `GITHUB_SHA` set to the verified matching source commit,
and `RELEASE_ID=seed-<16-or-more-hex-digits>`; it verifies the actual Lambda checksum,
packaged application files against that checkout, and writes only archive objects.
It is not reachable from a delivery workflow and its administrator archive permission
is not granted to the planner. Replace the bindings' placeholder `seed_release` with
the exact new seed ID before archiving. Native evidence for the original ZIP is prepared
on the authorized Linux verification host with `scripts.validate_release` and
`--existing-deployment`, not by rebuilding or invoking the function. Its manifest
marks `artifact_origin=verified-deployed-seed`; original ZIP bytes and verified
source parity are distinct from the verification run identity. Ordinary CI
manifests instead mark `artifact_origin=ci-build`.

For automatic mode, an authorized installer writes an immutable private
`authorization/...` proof object; delivery roles cannot write that prefix. Bindings
must name its exact key, object version and SHA256. This checkout requires
`schema_version=2`, `deployment_policy=owner-reviewed-main-v1`, exact `stack`,
`account`, `application_executor_arn`, `access_sha256`, original `qualification_release`
and `source_commit`, `checks`, and separately pinned `qualification_evidence` and
`policy_evidence` references. `scripts/authorization.py` validates the actual
qualification and the new gate/provider-path record. Every check in `PROOF_CHECKS`
must be true with retained installation
evidence: genuine restricted application success, omitted/privileged executor denied,
IAM/configuration/change-set/bootstrap/other-stack denied, exact provider path
verified, seed verified and GitHub gates verified. `access_sha256` is produced by
`AWS.access_fingerprint()` against the installed role trust/inline policies and
runtime maximum policy; changes invalidate proof. Local structural assertions are
not evidence of effective AWS enforcement. Session/resource/organization policies
and provider behavior still need live installation validation. Re-prove authorization
after any access/environment change.

Assets are content-addressed and version-pinned. Candidate bundles pin the complete
baseline, exact synthesized target, source/run/attempt, ZIP checksum/tree, code object
version, assembly checksum/version, classification and bindings fingerprint. They
are transferred privately; no production plan is uploaded to GitHub. Evidence writes require
`If-None-Match: *`, explicit AES256 encryption, TLS and private bucket access. There
is no expiration rule, evidence overwrite/delete permission for delivery roles, or automatic
cleanup of active/rollback artifacts. Successful bundles/code/assemblies and a final
receipt are retained under `releases/<id>/`. A partial archive without a successful
receipt cannot be selected for rollback. Monitor storage growth before adding any
separately reviewed lifecycle policy.

Strict template and actual-runtime checks reject unknown drift and changed baselines.
CloudFormation drift coverage depends on resource support; unsupported properties
are not magically verified by `IN_SYNC`. Explicit Lambda/alias/mapping/recovery reads
cover the application safety checks; effective access is a separate proof. Exact
compatibility hashes intentionally block some safe-but-unproven rollback candidates.
The `notification-dispatch-v1` compatibility identifier is an explicit application
contract: application changes must preserve existing stored records and retry
semantics. A future incompatible record format/behavior must revise that identifier
and the migration/recovery design; identical infrastructure alone cannot prove
semantic binary compatibility.
Templates above CloudFormation's inline 51,200-byte limit stop for a reviewed private
transfer extension rather than changing the deployed template or leaking it.

## Verification

Use this repository's `.venv`, full pytest, compile, distribution build, strict
credential-free synthetic app/access synth and pinned `actionlint`. Tests use fake
AWS clients/Stubber and temporary state, exercise stale/tampered/review/rollback and
privacy failure cases, and compare pre-alias protected logical IDs. No real send,
paid provider call, production deploy or rollback exercise is part of these checks.
Native Linux/Python 3.13 execution is required by hosted CI; workstation checks do
not claim to execute Linux wheels.

## Phase 3.5 release controls

The seed creates a versioned `current.json` pointing to its verified receipt.
Planning reads the pointer and checks the receipt checksum and live signature
without listing historical releases. Only deployment roles can advance this
key with the previously observed ETag and `If-Match`. The planner cannot.
Immutable objects keep conditional creation, encryption and retention.
An intent binds the candidate version and prior pointer before mutation.
The verified receipt closes the evidence bundle before the pointer advances.
A retry accepts existing evidence only when its bytes match.

A completed rollback may change timestamps and revision tokens. The recovery
comparison still checks stack identity, executor, application, configuration,
permissions and trigger or service state. Active updates, failed rollbacks and
incompatible releases block. Keep runtime health checks and access fingerprint
verification in each job. The automatic permission proof also requires
`pointer_scope_verified`. Schema-2 checks must not contain
`independent_workflow_protection`; old immutable proofs remain historical evidence.
The example proof contains no affirmative checks.

The original Phase 4 App installation/pin tests are historical prerequisites, not
the activation procedure for this checkout. Installed schema-2 delivery requires
the configured owner reviewer only for supported infrastructure changes, main only,
no admin bypass. The classifier compares resources/settings rather than tooling
filenames; unknown resources/properties and unsupported migrations block before
apply. Keep delivery disabled until schema-2 proof, unchanged actual permissions,
new gate settings and exact hosted checks agree. Recheck permissions periodically
and after changes. Direct scoped CloudFormation updates preserve executor bounds.
Review the private candidate diff before approving actual infrastructure changes.

The initial snapshot permits the standard resolved CDK BootstrapVersion only
with the known parameter definition, path and supported numeric value. Delivery
synthesis removes that rule and parameter. Unexpected resolved references block.
