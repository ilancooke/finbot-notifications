# finbot-notifications

**CI/CD simplification: local preparation complete; live cutover pending.** The
installed pipeline still uses Deploy Guard and its original authorization. This
checkout prepares owner-reviewed-main delivery; publish it only during the
[controlled policy cutover](docs/CICD_POLICY_TRANSITION.md) with delivery disabled.

Production delivery is installed. Push to main for routine application changes;
use GitHub Actions for infrastructure approvals, retries and compatible rollback.
See [production delivery](docs/DEPLOYMENT.md), including
[retry and recovery](docs/DEPLOYMENT.md#release-retry-and-evidence-repair).

Personal email alerts for accepted `earnings.extracted` 1.0 events. This is an
independent consumer with its own deployment and history. It does not acquire
filings, run extraction, import sibling packages or modify upstream resources.

**Status: the personal pilot and preparation-v4 compatibility are deployed.**
Fresh installations start with consumption and scheduled recovery disabled.
The production alias migration and restricted application-role qualification
are complete. Fresh delivery installations default off. See
[production delivery](docs/DEPLOYMENT.md) for push, approval, pause and rollback.

## Personal pilot

```text
finbot-earnings-prod-validated (existing SNS topic)
  -> dedicated SQS subscription/queue
  -> Lambda -> DynamoDB dispatch/outbox record
  -> finbot-notifications-prod-email (new SNS topic)
  -> configured personal email address (confirmed subscription)
```

All accepted events from covered tickers are eligible by default. Empty `tickers`
means all; `["NVDA", "SBUX"]` limits future inputs to those symbols.
Filtering does not expand upstream coverage.
Recipient and preferences are configuration, not a public subscription service.
The personal mail adapter refuses to publish if the alert topic has any other
subscriber. Public/group subscription management is a later release.

SNS supplies its own email envelope/footer. This service supplies a readable
plain-text message and subject; no sender domain, SES identity or model call is
needed. Values remain decimal strings. No estimates, surprise scores or share
denomination conversions are inferred. Each email links to the SEC filing index.

## Local setup and checks

Use Python >=3.11 (Lambda targets Python 3.13) and Node.js >=22 for CDK. Use this
repository's environment, not a sibling's:

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.lock
.venv/bin/python -m pip install --no-deps -e .
npm ci --ignore-scripts --no-audit --no-fund
.venv/bin/python -m compileall -q src tests infra scripts
.venv/bin/python -m pytest
.venv/bin/python -m build
```

Tests block network access. DynamoDB integration tests use Moto, SNS wire tests
use botocore Stubber, and CDK assertions synthesize locally without lookups.
No live AWS integration tests run by default.

The development lock includes `setuptools`, required by the offline distribution
privacy test's `build --no-isolation` invocation. An editable installation can use
a temporary build backend without installing it into the test environment; do
not rely on a pre-existing local copy. Build tooling is not in the Lambda runtime
lock.

Render the synthetic fixture without AWS access, sending or cutoff filtering:

```bash
.venv/bin/python -m finbot_notifications preview examples/earnings.extracted.json
```

The example borrows a realistic filing/value layout but has synthetic event,
snapshot and processing IDs. It is not a production replay or delivery test.

## Configuration and activation

`infra/cdk/config.prod.json` is private local deployment configuration. It is
excluded from Git and source distributions. The repository
contains only `infra/cdk/config.example.json` with synthetic recipient/account
values. To configure a fresh checkout:

```bash
cp infra/cdk/config.example.json infra/cdk/config.prod.json
```

Edit that ignored file with your recipient, AWS account, source topic ARN and
activation cutoff. CDK defaults to this private file and fails if it is missing;
it never silently deploys the example. `FINBOT_NOTIFICATIONS_CONFIG` explicitly
selects another file. Public CI uses the example for offline synthesis and
publishes only example-based artifacts. No real deployment values belong in
committed docs, tests, GitHub logs or public artifacts.

`live_after` is a
fixed inclusive UTC cutoff applied to the event's `created_at`, not the filing's
acceptance date. Retries of older events stay skipped. No history is scanned or
replayed. A newly generated upstream reprocessing event is a new event and can
qualify. Updating preferences/cutoff does not reopen recorded skipped events.

- `recipient`: approved personal email address.
- `source_topic_arn`: existing earnings SNS topic, in the configured account/region.
- `tickers`: uppercase symbols, or `[]` for all covered tickers.
- `daily_limit`: maximum alert Publish attempts per UTC day (default 100).
- `max_attempts`: definite pre-publication failure limit (default 5).
- `consumption_enabled`: enables both SQS consumption and scheduled recovery.

The Lambda environment is set by CDK: `NOTIFICATIONS_SETTINGS` (JSON),
`NOTIFICATIONS_TABLE`, `NOTIFICATIONS_EMAIL_TOPIC`, and
`NOTIFICATIONS_INPUT_QUEUE_ARN`. The application does not read `.env` files.
There are no provider credentials. AWS uses the task's normal execution role.

The live workflow is explicitly event-based; it creates no datasets under the
shared data root and requires no catalog rebuild. Operational records live in
DynamoDB, not parquet. Any future durable dataset exports should use
`FINBOT_DATA_ROOT` and the workspace's parquet/metadata conventions.

## Dispatch, retries and cost bounds

Each notification is keyed by recipient plus event ID. A canonical payload hash
detects reuse of an event ID with changed contents. History has no TTL.

1. Validate schema, UTC chronology, source topic and queue; apply cutoff/watchlist.
2. Persist the original event, formatted message and decision before dispatch.
3. Acquire a conditional lease; check that the configured email is confirmed.
4. Atomically reserve daily capacity, a one-second sending slot, and a fenced
   `sending` checkpoint in one DynamoDB transaction.
5. Publish once, save SNS MessageId/acceptance time, then acknowledge the input.

Duplicate completed inputs do not publish again. SNS and SQS are at-least-once
services: this does not guarantee exactly-once email delivery. A timeout during
Publish, an interrupted `sending` record, or a lost post-Publish checkpoint goes
to **`uncertain`**, removes automatic recovery, and emits a review alarm. There
is no automatic resend of ambiguous outcomes. SNS's SDK Publish retries are
disabled to avoid hidden duplicate requests. SNS itself may retry email delivery.

Before-publication failures are retried at most five times. Malformed/untrusted
inputs return SQS partial failures and reach the input DLQ after five receives.
Failed/uncertain records remain inspectable. Do not delete records to force a
resend; first check the inbox and publication evidence, then plan an explicitly
reviewed recovery. The pilot deliberately provides no blind resend command.

Unconfirmed subscriptions and a reached daily cap **do not exhaust retries**.
They remain in the durable DynamoDB outbox, and their SQS input is acknowledged
only after that record exists. Recovery checks a bounded page every minute;
capped work becomes due at the next UTC midnight. This avoids SQS receive-count
exhaustion while waiting overnight. There is no expiration of deferred outbox
records. Large accumulated backlogs can take several sweeps to drain.

The global budget counts application Publish attempts, including uncertain ones.
It does not count/limit CloudWatch alarm emails or SNS-managed delivery retries.
The pilot uses on-demand DynamoDB, a 256 MB/60-second Lambda, maximum SQS
concurrency two, no reserved concurrency, one recovery invocation per minute,
and no VPC/NAT gateway, new extraction calls, SES or per-user dedicated resources.

## Timing and review

Emails include SEC acceptance, documents-ready, extraction start/end, event
creation, notification preparation and submission-attempt timestamps in UTC.
The dispatch record adds `sns_accepted_at`, SNS MessageId and failure counters.
Discovery timing: when the producer supplies optional
`source.discovered_at`, emails show **Finbot discovery (first observed on EDGAR)**
between SEC acceptance and documents ready. This is Finbot's first observation,
not SEC publication time. Validation requires acceptance <= discovery <= readiness.
Older events remain valid and display discovery as unavailable. Saved notifications
keep their original bodies; this applies to future notifications without replay,
reprocessing or resending. Release notifications first, then earnings, then filings.

SNS acceptance is not proof of mail-server or inbox delivery. Record inbox
arrival manually during the pilot. These are email transport tests, not an
evaluation of a future SES/native-push delivery path.

For accuracy, review reported/adjusted values, fiscal year/quarter, currency and
share denomination against the linked original documents. Keep notes with the
event ID. Separate accepted events from an 8-K, 10-Q or subsequent reprocessing
are intentionally separate alerts; the pilot does not collapse fiscal periods.
Rejected/review/empty extraction outcomes do not emit this upstream event and
are therefore outside the success-email stream. The daily cross-stage summary
is deferred; use upstream monitoring to check completeness during the pilot.

Inspect a saved notification (read-only AWS API):

```bash
.venv/bin/python -m finbot_notifications inspect 'earnings.extracted:1.0:<64-hex-id>' \
  --recipient '<your-email-address>' --table finbot-notifications-prod --region us-east-1
```

States: `pending`, `claimed`, `sending`, `deferred`, `published`, `skipped`,
`failed`, `uncertain`. `published` means SNS acknowledged the request.
CloudWatch alarms cover uncertain/failed/recovery outcomes, input age, function
errors and the three failure queues. They use the same confirmed email topic;
the console/logs/failure queues remain necessary if that email path is unhealthy.

## Infrastructure build and deployment review

The [delivery implementation and setup guide](docs/CICD_DELIVERY.md) describes
the exact-artifact pipeline, private production plans, scoped roles and rollout
prerequisites. The pipeline is installed and enabled: routine application pushes
use Actions; supported infrastructure changes need owner approval. Changes to
deployment tooling are accepted through owner review before merging after the
prepared policy cutover. The currently installed pipeline still uses the old App
gate until that cutover. Local
commands below are engineering checks, not a routine production deployment sequence.

Build the Linux x86-64/Python 3.13 dependency asset and offline assembly:

```bash
.venv/bin/python scripts/build_lambda.py
JSII_RUNTIME_PACKAGE_CACHE=/tmp/finbot-notifications-jsii \
  CDK_DISABLE_CLI_TELEMETRY=1 npm run synth
```

The build downloads pinned wheels and writes only ignored `build/` and `cdk.out/`
artifacts. It makes no AWS API calls. CDK constructs no producer stack references
or lookups; the existing source ARN is explicit. Review the asset manifest,
template and `docs/DEPLOYMENT.md` before any cloud mutation.

Local production synth/diff output contains the recipient and AWS account. Keep
`cdk.out/`, `build/` and production review artifacts private; do not upload them
to public GitHub artifacts/releases. Source archives and wheels exclude the
private production config even when it exists locally.

The pilot is already installed. Preserve its current subscription, cutoff,
preferences and consumption state during delivery migration. The
[historical first-installation checklist](docs/INITIAL_PILOT_HISTORY.md) is retained
for provenance; do not repeat its subscription/activation steps for a code release.
Local tests, packaging and preview send no email.

## Deployment

Production deployment targets AWS. Local development and checks use the Python
commands in this README; no local Docker or homelab deployment is supported.

## Contract provenance

`schemas/earnings_extracted_v1.json` is a consumer-owned snapshot of
`finbot-earnings` commit `01de83c`'s `earnings_extracted_v1.schema.json`, with the
title updated to identify this snapshot. Runtime does not read the sibling repo.
Future contract changes must be deliberately reviewed and covered by tests here.

The consumer snapshot now also accepts optional `source.discovered_at`, matching
the producer's compatible 1.0 contract addition. The field is copied without inference;
historical events without it remain valid.

Supported provenance includes prompt `eps-v6` and
`eps-v7`, and preparation `filing-html-text-images-v1`, `-v2`, `-v3`, and `-v4`
(full `filing-html-text-images-` prefix for each). V2 identifies byte-verified
rasters. V3 introduced automatic issuer attribution/source validation. V4 retains
upstream supporting evidence for audits but removes financial evidence checks as
publication gates. The v7 prompt, event fields, filtering, formatting and delivery
behavior are unchanged. Historical provenance remains valid and unknown versions
remain invalid. Notifications validates the source topic/event contract; it does
not reinterpret EPS or verify upstream financial evidence.

For provenance changes, deploy consumer compatibility before the upstream
earnings release. Explicit upstream issuer ambiguity/conflicts
and schema/consistency failures still produce no accepted event. Reprocessing a
previously blocked filing can produce a new event/email; existing notification
history and deduplication remain intact. Local checks perform no deployment or
live sends.
