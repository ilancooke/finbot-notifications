# finbot-notifications

Emails the user when Finbot finishes with an earnings filing: the report itself, or a short notice that the filing was
skipped or failed. It listens for `briefing.finished` 1.0 events. It does not acquire filings, run a model, import
sibling packages or change upstream resources.

It runs in AWS. Merging to `main` deploys it. See [deployment](docs/DEPLOYMENT.md).

```text
briefing.finished (existing SNS topic)
  -> dedicated SQS subscription/queue
  -> Lambda -> reads the saved report from S3 -> DynamoDB dispatch/outbox record
  -> finbot-notifications-prod-email (SNS topic)
  -> configured personal email address (confirmed subscription)
```

Events from all tickers are eligible by default. Empty `tickers` means all; `["NVDA", "SBUX"]` limits future inputs to
those symbols. Recipient and preferences are configuration, not a public subscription service. The mail adapter
refuses to publish if the email topic has any other subscriber.

## The emails

| Event `status` | Subject | Body |
| --- | --- | --- |
| `ready` | `INTC Q1 FY2026: Positive` | The saved report as plain text, with links to both releases |
| `skipped` | `INTC: no report (no previous release)` | One sentence with the reason, and the SEC filing link |
| `failed` | `INTC: report failed (run failed)` | The same |

- **Words are never changed.** [`formatting.py`](src/finbot_notifications/formatting.py) only removes Markdown marks and
  escapes, and writes links out. SNS sends plain text and adds its own footer.
- **Only the worker's report is read.** It must be in the configured bucket, under the event's own filing, at most 64 KB,
  and match the event's SHA-256. Only `https://www.sec.gov/` links made by the worker become links.
- **If the report is missing or changed, nothing is sent.** The input is retried five times over about 30 minutes, then
  reaches the failure queue, whose alarm emails the user.
- **An unfamiliar report layout still sends,** with the subject `INTC: earnings report`.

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

Preview an email without AWS access or sending. All values in `examples/` are made up:

```bash
.venv/bin/python -m finbot_notifications preview examples/ready.json --report examples/briefing.md
.venv/bin/python -m finbot_notifications preview examples/skipped.json
```

## Configuration and activation

The real settings are in the private GitHub secret `NOTIFICATIONS_CONFIG_JSON`. The repository holds only
`infra/cdk/config.example.json`, with a made-up address and account. Builds without the secret use the example, which cannot
deploy anywhere real. Never put real values in committed docs, tests, logs or public artifacts.

`live_after` is a
fixed inclusive UTC cutoff applied to the event's `created_at`, not the filing's
acceptance date. Retries of older events stay skipped. No history is scanned or
replayed. If a skipped filing later gets more files, that is a new event and can send a second email. Updating preferences/cutoff does not reopen recorded skipped events.

- `recipient`: approved personal email address.
- `source_topic_arn`: the worker's `briefing.finished` SNS topic, in the configured account/region.
- `report_bucket`: the worker's S3 bucket of saved reports. Access is read-only, and only to `briefing.md` files.
- `tickers`: uppercase symbols, or `[]` for all covered tickers.
- `daily_limit`: maximum alert Publish attempts per UTC day (default 50).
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

Each notification is keyed by recipient plus event ID. History has no TTL. A report that is run again keeps its event
ID, so the first email stands and the new report is not emailed.

1. Validate schema, UTC chronology, source topic and queue. If the event already has a record, go to step 3.
2. Apply cutoff/watchlist, read and check the report, then persist the event, finished email and decision.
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

## Review

SNS acceptance is not proof of mail-server or inbox delivery. The record saves when the event was received
(`prepared_at`), when sending started and when SNS accepted it, with the SNS MessageId and failure counters. Reports are unchecked AI drafts.

Inspect a saved notification (read-only AWS API):

```bash
.venv/bin/python -m finbot_notifications inspect 'briefing/<accession>/<64-hex-snapshot>' \
  --recipient '<your-email-address>' --table finbot-notifications-prod --region us-east-1
```

The same command reads the older EPS alerts by their `earnings.extracted:1.0:<64-hex-id>` IDs.

States: `pending`, `claimed`, `sending`, `deferred`, `published`, `skipped`,
`failed`, `uncertain`. `published` means SNS acknowledged the request.
CloudWatch alarms cover uncertain/failed/recovery outcomes, input age, function
errors and the three failure queues. They use the same confirmed email topic;
the console/logs/failure queues remain necessary if that email path is unhealthy.

## Deployment

See the [deployment guide](docs/DEPLOYMENT.md) for releases, pausing, settings and alarms. A release never sends a test email.

## Contract

[`briefing_finished_v1.json`](src/finbot_notifications/schemas/briefing_finished_v1.json) is this package's own copy of
the worker's schema, with a different title. The
[worker guide](https://github.com/ilancooke/finbot-investigations/blob/main/docs/BRIEFING_WORKER.md) explains each status
and reason. Runtime does not read the sibling repository. When the contract changes, update this copy, its examples and
the sentence for any new reason here, and deploy this package before the worker.
