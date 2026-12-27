# Historical initial pilot deployment review

This is the retained original installation/activation checklist. The pilot is
already deployed. Do not repeat subscription creation, choose a new cutoff, or
reset consumption from these historical instructions. Use [DEPLOYMENT.md](DEPLOYMENT.md)
for current delivery work. References to prepared discovery support and an
uncreated stack below describe their original review state, not current production.

The source is locally implemented. **No stack, resource, subscription or live
email has been created by this implementation.** AWS MCP remains read-only.
Workspace instructions require explicit authorization for AWS resource changes.

## Proposed cloud changes

### Discovery timestamp addition (prepared)

Release this consumer's optional `source.discovered_at` validation and formatting
first, then the earnings passthrough, then the filings producer. New emails place
Finbot discovery between SEC acceptance and documents ready; older events display
it as unavailable. Preserve private settings, consumption, cutoffs and dispatch
history. Existing stored messages are not rewritten and published notifications
are not resent. No replay, fresh extraction, subscription, permission or new
resource is needed. Build the Lambda asset and offline assembly using the existing
workflow; cloud deployment remains a separately authorized operation.

For the 2026-12-05 image compatibility update, release the notification consumer
that accepts preparation v1 and v2 before `finbot-earnings` v2, then release the
filings validator. Preserve the current private production settings, including
consumption state, ticker preferences and `live_after`; do not copy initial
disabled/example settings over an activated pilot. This update requires no new
resource or email subscription. Preserve dispatch history and deduplication.

### Initial pilot infrastructure

Use the account/recipient in ignored `infra/cdk/config.prod.json`, region
`us-east-1`, new stack
`finbot-notifications-prod`, termination protection enabled:

- One on-demand DynamoDB dispatch/outbox table, retained, deletion-protected,
  PITR-enabled, with a KEYS_ONLY due-work GSI and no TTL.
- Four retained SSE-SQS queues: input, failed processing, failed source delivery,
  failed email delivery. All have 14-day retention; input has 360-second visibility.
- One SNS email topic and a subscription for the configured personal recipient.
- One SQS subscription on the existing earnings output SNS topic. Only that new
  subscription is owned here. No producer configuration or existing output queue
  changes, and no reads/writes of upstream processing tables.
- One Python 3.13/x86-64 Lambda (256 MB, 60 seconds), execution role and scoped
  policy. It can consume its queue, update its own table, query its due GSI,
  inspect/publish to its own email topic and write its own logs.
- One SQS event mapping (max concurrency two) and one minutely recovery rule.
  **Both are initially disabled.** No reserved Lambda concurrency is requested.
- One retained 30-day log group, one review metric filter and six alarms sending
  to the same personal email topic. SNS->SQS grants restrict source account/topic.
- CDK asset publication to the account's existing bootstrap asset bucket and a
  CloudFormation stack operation under the approved deployment identity.

No SES identities, domain, NAT gateway, new extraction/model calls, API, website,
public signup flow, secrets or new producer permission grants are proposed.

## Review artifacts

Keep the production config, generated assembly and diff private. They contain
the real recipient/account. Public CI explicitly synthesizes the synthetic
`config.example.json`; it does not deploy. Never upload production artifacts to
public GitHub workflow artifacts or releases.

1. Run the README checks in this repo's `.venv` and build the Lambda asset.
2. Review `build/asset-manifest.json`, including dependency lock digest and every
   asset file hash. The Linux dependency binaries must target Python 3.13/x86-64.
3. Run the offline synth; inspect `cdk.out/finbot-notifications-prod.template.json`.
4. Obtain a read-only CDK diff (`cdk diff --no-change-set`) with the intended
   deployment identity and verify that no existing resources are changed/replaced.
   The default diff may create a change set; use the explicit read-only flag.
   Do not bootstrap implicitly.
5. Request explicit approval of this resource list and the disabled deployment.

Deploying the email subscription causes AWS to send its confirmation email.
The user must click that link. Configuration is not proof of confirmation.

## Activation and live validation

After the authorized disabled deployment:

1. Confirm email subscription ARN/status and exact recipient through read-only
   AWS inspection. The personal worker fails closed on extra subscribers.
2. Verify all outputs, SNS->SQS policies, encryption, queues and disabled workers.
3. Choose the current UTC activation cutoff; update `live_after` and set
   `consumption_enabled` to true in the production config.
4. Repeat tests, asset build, synth and read-only diff. Activation enables the
   event mapping and rule. Proceed under existing explicit authorization if it
   covers these reviewed activation changes; otherwise request that authorization.
   Material changes outside the approved plan require a new review.
5. Use the next genuine extraction to verify one persisted `published` record,
   SNS acknowledgment and manually observed inbox email. An initial synthetic
   cloud smoke would require explicit approval and must be labeled as a test.
6. Verify a duplicate-delivery test only if separately authorized. A normal
   repeated input must reuse the dispatch record; never delete history to test.

Messages received while disabled are queued. Events older than activation cutoff
are skipped when consumption starts. The original earnings inspection queue is
untouched. Source SQS messages expire after 14 days; staged outbox work does not.

## Pause and recovery

For an approved pause, set `consumption_enabled=false` and review/deploy that
change. Disable **both** mapping and recovery rule; an input-only pause leaves
outbox sends active. Keep subscriptions, queues and history intact. No replay,
purge, deletion, retry or uncertain-outcome resend is automatic.

On `uncertain`, inspect the retained dispatch, SNS MessageId if present and inbox.
An SNS timeout does not establish whether publication occurred. Record the human
finding before planning any resend. A follow-up recovery feature should preserve
the original record and use a separately attributable attempt. On `failed`, fix
the underlying configuration/permission error and plan a reviewed recovery.

On daily cap, work remains `deferred` until next UTC day; expected delay is
recorded as `reason=daily_cap`. On pending email confirmation, it is
`reason=subscription_unconfirmed`. These deferrals do not consume retry budget.
The minutely sweep takes ten due records at a time and safely fences concurrent
workers. Delivery readiness is checked before reserving paid send capacity.

Review CloudWatch's six alarms, DLQs and DynamoDB records during the pilot. An
email subscription bounce/suspension can make notifications and email alarms
unavailable together; inbox absence is not evidence of no upstream events.
