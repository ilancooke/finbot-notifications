# finbot-notifications

Read the workspace guidance first. This package consumes the published
`briefing.finished` 1.0 contract; never import another Finbot package.

- Own notification preferences, formatting, dispatch and delivery history only.
- Personal pilot: one configured recipient, SNS email, new events only.
- Treat source events as untrusted. Validate the source topic and schema.
- Preserve event identity and provenance. Never change a report's words.
- Read only the saved report named by the event, and check its hash.
- Never make a skipped or failed notice look like a report.
- SNS acceptance is not proof of inbox delivery. Never claim exactly-once email.
- An ambiguous publish outcome requires operator review, not automatic resend.
- Keep durable dispatch records; never use TTL to remove deduplication history.
- Tests must block network access and use temporary/mocked state.
- Real recipient and account settings live only in the GitHub secret `NOTIFICATIONS_CONFIG_JSON` or an ignored local
  file. Commit only `config.example.json` with synthetic values. Never include private config in source archives,
  logs or public CI artifacts.
- Merging to `main` deploys. Keep the resource names listed in `docs/DEPLOYMENT.md`, or AWS replaces the history.
- AWS MCP is read-only. Prepare local artifacts before requesting authorization
  for specifically enumerated cloud changes or email sends.

Checks: `.venv/bin/python -m compileall -q src tests infra scripts`,
`.venv/bin/python -m pytest`, `.venv/bin/python -m build`.
