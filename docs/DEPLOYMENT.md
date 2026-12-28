# Production delivery

**Owner-reviewed-main delivery is installed and enabled.** Notifications uses
schema-2 authorization and no Deploy Guard rule or tooling-pin approval. The
[cutover record](CICD_POLICY_TRANSITION.md) preserves the one-time procedure;
routine releases use the process below.

The notifications pipeline is installed and enabled. Its first alias migration
and restricted application-role qualification completed during the authorized
Phase 4 rollout. Existing pilot settings and enabled consumption were preserved.
Fresh installations still default off and require separate rollout authorization.

The normal experience is:

| Change | What you do | What Actions does |
| --- | --- | --- |
| Application code | Push to main, watch CI | Test, build/test one ZIP, plan, deploy, verify, retain it |
| Supported infrastructure/settings changes | Merge, review the private plan, approve the environment deployment | Apply exactly that plan, verify, retain evidence |
| Delivery tooling only | Review and merge | Compare the actual target; no extra approval merely for a tooling filename |
| Unknown/unsupported target change | Arrange a separately reviewed migration | Block before apply; ordinary approval cannot authorize arbitrary resources |
| Documentation only | Push | Validate and report no deployment when the actual target is unchanged |
| Compatible application rollback | Run **Roll back application** on main; enter a successful release ID | Use current tools and the retained ZIP; preserve current settings |

For a documentation-only merge, CI still runs checks and builds the ZIP. The
planner compares the proposed application and infrastructure with the verified
production baseline. Documentation is outside the runtime ZIP; when the actual
target and deployed code are unchanged, the planner selects `noop` and the apply
job is skipped. This is an actual-target comparison, not a blanket exemption for
Markdown filenames. A mixed documentation/code change follows the normal route.

Automatic application releases additionally require a verified restricted
CloudFormation execution path. The installed pipeline has private, immutable
qualification evidence bound to its effective access fingerprint. An access
change invalidates that proof and blocks release until fresh evidence is installed.
With automatic mode disabled, code changes reach the infrastructure approval gate.
Approval never bypasses a stale baseline, checksum
failure, drift, or incompatibility.

The owner's review before merging main is the trust boundary,
including deployment tooling. There is no second App/pin approval. This trusts
merged code; it is not independent protection against malicious merged tooling.
Main-only environments, no administrator bypass, exact infrastructure owner review,
restricted executors, immutable permissions evidence and drift/health checks remain.
Routine releases need no CLI commands. Removing a gate alone is not the migration:
the new tools and schema-2 authorization must be installed coherently first.

To pause new deployment jobs, an administrator sets the repository variable
`NOTIFICATIONS_DELIVERY_ENABLED=false`. This does not stop event consumption or
cancel an active release. Wait for an active release to finish and inspect its
receipt before handing off. The consumption pause below is a separate reviewed
runtime configuration change.

## Routine release and approval

Open this repository's Actions run. CI has no production credentials or settings.
It builds Linux x86-64/Python 3.13 wheels, creates `lambda.zip` and an exact
commit/run/attempt manifest, then imports and previews the **extracted ZIP** under
isolated native Python with networking blocked. A synthetic CDK synth and access
setup synth are also required. Public artifacts contain application code and its
manifest only; they never contain a production assembly or configuration.

When `NOTIFICATIONS_DELIVERY_ENABLED` is exactly `true`, a successful main push
calls the repository's delivery coordinator. Its `production-plan` job uses the
protected production configuration to synthesize the target with the already
tested ZIP. Production assemblies, templates, baselines, full fingerprints and
failure diagnostics go to the package's private S3 archive. No application rebuild
occurs during planning or after approval.

The public summary contains only commit/release ID, routing reason, verification
result and enumerated resource/property change categories. Inspect the corresponding
private `candidates/<run-id>-<attempt>/bundle.json` and `assembly.zip` in the AWS
console for values when reviewing a settings or infrastructure change. Do not paste
these files or their contents into GitHub logs, issues, PRs, or public artifacts.
The reviewed job uses `production-infrastructure`; the routine path uses
`production`. Both are main-only, with administrator bypass disabled; the
infrastructure environment requires the configured owner reviewer.

The coordinator holds one concurrency group through planning, approval, deployment
and verification. Rollback uses the same coordinator and lock. New pushes cannot
bypass a pending infrastructure approval, and active operations are not cancelled
by newer runs. GitHub may supersede pending runs; the apply job independently
checks that its commit is still current main and its entire deployed baseline is
unchanged. Superseded or changed plans stop rather than silently replanning under
an old approval. Retry failed jobs for an unchanged plan. Prepare a fresh plan
when the commit or baseline has changed.

## Alias migration and verification

The first release adds a retained published version and a `production` alias,
changes the existing SQS mapping's function target to that alias and moves the
existing recovery rule's target/permission to the alias. This is a reviewed
infrastructure migration. The function, worker role, mapping, DynamoDB table,
queues and both SNS subscriptions retain their logical IDs. It creates no new
subscription or confirmation email. Preserve the exact private production config,
including recipient, preferences, limits, fixed cutoff and consumption state.

Later application releases may change only function Code, a retained version and
the existing alias's version target. Recipient, cutoff, settings, runtime, role,
permissions, triggers and consumption changes require review. Subscription changes,
storage identity/schema changes, retention reductions and protected resource
removal stop for a separate migration; an ordinary approval is insufficient.
The prepared infrastructure role supports bounded updates to this service, not
arbitrary new resources. An unsupported change needs a separately reviewed access
update; never fall back to the shared bootstrap administrator.

Verification reads the final CloudFormation template and actual Lambda latest and
published-version checksums/configuration, alias/version identity, mapping state
and settings, and recovery rule state/target/settings. Both triggers must reference
the alias and agree with the intended enabled/disabled state. It invokes no Lambda,
reads no dispatch records and sends no test email. Healthy resources do not prove
inbox delivery, financial accuracy, or exactly-once notification delivery.

## Pause and rollback

For a reviewed pause, change protected `consumption_enabled` to `false` and push a
reviewed infrastructure change (a documentation commit can initiate replanning).
The pipeline disables **both** the SQS mapping and recovery rule and preserves
queues, subscriptions, cutoff and dispatch history. Resume is another reviewed
configuration release; do not refresh the cutoff as part of a routine deployment.

Choose a successful retained release ID from a previous verified summary and run
**Roll back application** on main. The planner reads that release's checksummed
ZIP and successful receipt directly from S3, so expiration of the original CI
artifact does not matter. It checks an exact conservative infrastructure/configuration
compatibility fingerprint, uses the current template and current workflow tools,
and replaces only code/version/alias identity. Current operational settings and
stored dispatch history remain in place. Changed infrastructure/configuration or
an unverified seed blocks rollback for a reviewed recovery plan. The unaliased
pre-migration seed is retained for evidence/emergency recovery; it is not automatically
compatible with the migrated alias stack. The first successful alias release
becomes the automatic rollback baseline.

No old full stack is replayed and no storage rollback, queue redrive, event replay,
record deletion or uncertain-outcome resend is performed. An ambiguous SNS outcome
still needs human review of the saved dispatch and inbox evidence. See the README
for the existing bounded recovery semantics. The original initial-pilot deployment
checklist remains in [INITIAL_PILOT_HISTORY.md](INITIAL_PILOT_HISTORY.md) as history.

## Failed or interrupted release

CloudFormation performs its normal stack rollback on update failure; tooling does
not issue a second speculative deployment, call `ContinueUpdateRollback`, or
revert data resources. A failed verification produces no successful archive receipt.
Detailed exceptions remain in private `diagnostics-*.txt` objects under the
candidate/release prefix, with a mode-0600 runner-local fallback if S3 is unavailable.
Public output says whether a runtime update was attempted, without printing raw
SDK or subprocess errors. A cancelled runner can leave CloudFormation progressing;
subsequent releases block on an unstable or unrecognized baseline. Inspect and
reconcile it under a separately authorized recovery before retrying. Do not delete
history or turn off checks to get a green run.

## One-time installation

[Delivery setup](CICD_DELIVERY.md) describes the protected settings, role boundaries,
archive seed, proof and review bundle. Phase 4 installation, first alias migration
and actual restricted-role qualification are complete. Automatic application
release was verified without manual approval. Do not rerun installation, seeding or
qualification for normal changes; use the release path above. Fresh installations
or changes to delivery access require a separately reviewed administrator operation.

## Release retry and evidence repair

Use **Re-run failed jobs** for a temporary failure. The original build and
prepared plan keep their own IDs. For a fresh plan, open
**Actions → Production delivery coordinator → Run workflow** (`delivery.yml`) on main.
Supply only `ci_run` from the current main push. If the latest actual validation failed or its artifact
expired, rerun all CI jobs on current main. A changed plan needs fresh review.

When AWS completes a rollback and the prior configuration, permissions and
health still match the receipt, push the correction normally. If AWS completed
the intended deployment but the archive write failed, retry the failed job.
For reviewed repair, use the same workflow with only `recover_release` set to
the original **plan release ID**. Inspect the preview and private
`candidates/<id>/changes.diff`, then approve the infrastructure job. It can
complete evidence for an exact, previously started deployment without updating
the runtime. Wrong settings, changed permissions, unknown releases or uncertain
health require investigation. Never use repair to adopt unexplained changes.

Rollback remains a separate action for restoring compatible retained code.
See [release controls](CICD_DELIVERY.md#phase-35-release-controls).
