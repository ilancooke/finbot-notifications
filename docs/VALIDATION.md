# Personal pilot validation — 2026-12-04

Status: local implementation and deployment artifacts ready. No AWS resources
created/modified, no email subscription created, no live email sent. No GitHub
repository, commit or deployment workflow was published.

## Completed checks

- Repo-local Python 3.11 environment, pinned runtime/dev dependencies.
- `python -m compileall -q src tests infra scripts`: passed.
- `python -m pytest`: **54 passed**. All default tests block network access.
- `python -m pip check`: passed.
- `python -m build --no-isolation`: wheel and sdist built. Wheel source/schema
  verified against working files; sdist includes config, infrastructure, fixture,
  documentation and test helpers. Private production config is excluded.
- Public-config/privacy checks: production config is Git-ignored and removed
  from the index. Committed docs/examples contain no personal recipient/account.
  Tests build both distribution formats with a private canary present and verify
  that neither includes private config files or their values. Public CI uses
  synthetic example settings; local production artifacts remain private.
- Offline email preview generated at `build/email-preview.txt`.
- Linux x86-64/Python 3.13 Lambda asset built using pinned wheels, including the
  target-specific `rpds.cpython-313-x86_64-linux-gnu.so` binary.
- `build/asset-manifest.json`: every file/hash and runtime lock digest verified;
  all bundled application files match current source.
- CDK `2.1145.0`, library `2.273.0`: strict offline synthesis with no lookups
  passed. Worker mapping and scheduled recovery are both disabled.
- AWS MCP `CloudFormation.ValidateTemplate`: passed; reported `CAPABILITY_IAM`.
  This validates the template, not live delivery or deploy-time service behavior.
- Read-only `cdk diff --no-change-set --no-lookups`: passed against the intended
  account/region. The new stack contains additions only; no existing resources
  are changed/replaced. The diff creates no change set. Saved output:
  `build/disabled-stack.diff.txt`.
- Whitespace/diff check passed. New package is an independent local Git repo on
  `main`, with no commit or remote.

## Read-only AWS preflight

Inspected the account recorded in private production config, region `us-east-1`:

- Existing `finbot-earnings-prod-validated` SNS topic found.
- No existing non-deleted `finbot-notifications-prod` stack found.
- No notifications topic/table found with the planned names.
- Existing CDK bootstrap version is `32`; no bootstrap operation was performed.

AWS MCP calls were ListStacks, ListTopics, ListTables, GetParameter and
ValidateTemplate. The local CDK diff also performed read-only AWS inspection.
No change set, stack operation, subscription, Publish or extraction call ran.

## Remaining verification

- Docker engine is not running locally; image build/container preview were not
  executed. Dockerfile is included, but container behavior is unverified.
- Unit/integration checks ran on Python 3.11. The Python 3.13/Linux asset was
  packaged and inspected, not executed on an AWS Lambda host.
- Re-run the diff if the reviewed configuration, source or infrastructure changes.
- Disabled deployment, email confirmation, activation and a genuine extraction's
  inbox receipt require their explicit deployment/validation steps in DEPLOYMENT.

## Known pilot behavior

An ambiguous SNS Publish outcome is flagged `uncertain` and requires human review;
exactly-once email delivery cannot be guaranteed. Historical event IDs are never
deleted to permit a resend. Deferred/capped work is retained in the durable outbox.
The current earnings event lacks discovery time; the email explicitly identifies
that missing stage. Inbox arrival is measured manually. Daily operational summary
and subscriber self-service are outside this release.
