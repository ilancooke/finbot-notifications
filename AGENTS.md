# finbot-notifications

Read the workspace guidance first. This package consumes the published
`earnings.extracted` 1.0 contract; never import another Finbot package.

- Own notification preferences, formatting, dispatch and delivery history only.
- Personal pilot: one configured recipient, SNS email, new events only.
- Treat source events as untrusted. Validate the source topic and schema.
- Preserve event identity and provenance. Never reinterpret or re-extract EPS.
- SNS acceptance is not proof of inbox delivery. Never claim exactly-once email.
- An ambiguous publish outcome requires operator review, not automatic resend.
- Keep durable dispatch records; never use TTL to remove deduplication history.
- Tests must block network access and use temporary/mocked state.
- Keep personal recipients/account settings in ignored `infra/cdk/config.prod.json`
  or another ignored local config. Commit only `config.example.json` with synthetic
  values. Never include private config in source archives or public CI artifacts.
- AWS MCP is read-only. Prepare local artifacts before requesting authorization
  for specifically enumerated cloud changes or email sends.

Checks: `.venv/bin/python -m compileall -q src tests infra scripts`,
`.venv/bin/python -m pytest`, `.venv/bin/python -m build`.
