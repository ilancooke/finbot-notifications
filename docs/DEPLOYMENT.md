# Deploying the email worker

The email worker runs in the `finbot-notifications-prod` stack in `us-east-1`. Merging to `main` deploys it. It works the
same way as the [report worker](https://github.com/ilancooke/finbot-investigations/blob/main/docs/DEPLOYMENT.md).

## What a merge does

1. **Check.** Runs the tests, builds the Lambda package on Linux and tests that package. Pull requests stop here.
2. **Compare.** Builds the AWS template with the real settings and compares it with what is deployed.
3. **Deploy.** The comparison decides how:

| What changed | What happens |
| --- | --- |
| Nothing the worker uses, such as docs | No deployment |
| Only the worker's code or its packages | Deploys by itself |
| Anything else, such as a setting, permission or queue | Waits for approval in GitHub, on the run's page |

A deployment sends no email. To undo a change, revert the commit and merge. To retry a failed deployment, rerun the workflow.

The approval step guards against mistakes. It does not stop someone who can already merge to `main`.

To stop deployments, set the repository variable `NOTIFICATIONS_DEPLOY_ENABLED` to anything but `true`.

## Pausing emails

Disable the queue trigger on the `production` alias of the `finbot-notifications-prod` function, in the Lambda console.
Events wait in the queue for up to 14 days. The input age alarm will email after five minutes.

To pause for longer, set `consumption_enabled` to `false` in the GitHub settings below and run the workflow. This also stops
the recovery of unfinished emails.

## Names that must not change

These hold the sending history or the confirmed email address. AWS would replace them if their names in
[`stack.py`](../infra/cdk/stack.py) changed, and a test checks that they have not:

- The table `finbot-notifications-prod`. It is the record of what was already sent.
- The input queue, which is still called `finbot-notifications-prod-earnings`, and the three failure queues.
- The topic `finbot-notifications-prod-email` and its subscription. A new subscription must be confirmed by email, and so does
  any change to `recipient`, even in spelling.

Both the queue trigger and the recovery rule call the alias `production`. Each release publishes a new version and moves the
alias to it.

## Files

| File | Use |
| --- | --- |
| [`infra/cdk/stack.py`](../infra/cdk/stack.py) | The worker's resources |
| [`infra/cdk/access.py`](../infra/cdk/access.py) | What GitHub may do in AWS, and the most the worker may do. Updated by hand, never by the pipeline |
| [`scripts/build_lambda.py`](../scripts/build_lambda.py) | Builds `build/lambda.zip`. The same inputs give the same file |
| [`scripts/verify_lambda.py`](../scripts/verify_lambda.py) | Tests that package without the development tools |
| [`scripts/deploy_route.py`](../scripts/deploy_route.py) | The comparison above |
| [`requirements-runtime.lock`](../requirements-runtime.lock) | Every package in the Lambda |
| [`requirements-dev.lock`](../requirements-dev.lock) | Exact versions for development and GitHub checks |

Build and check offline. This uses the made-up settings in
[`config.example.json`](../infra/cdk/config.example.json):

```sh
.venv/bin/python scripts/build_lambda.py
npm run synth -- --quiet
FINBOT_STACK=access npm run synth -- --quiet --output build/access
```

Templates built with real settings contain the email address and account number. Never publish them.

## GitHub and AWS settings

Changing any of these needs the user's approval.

| Where | Name | Value |
| --- | --- | --- |
| Repository variable | `NOTIFICATIONS_DEPLOY_ENABLED` | `true` lets merges deploy |
| Secret in `production` and `production-infrastructure` | `DEPLOY_ROLE_ARN`, `BUILDER_ROLE_ARN` | The outputs of the access stack |
| The same two environments | `NOTIFICATIONS_CONFIG_JSON` | The real settings, in the form of `config.example.json` |

Both environments accept only `main`. `production-infrastructure` also requires the user's approval.

After changing `NOTIFICATIONS_CONFIG_JSON` in both environments, run the workflow on `main` and approve it.

The access stack is `finbot-notifications-delivery-access`. Update it before merging a change that needs a new permission.
Build it with the real settings in `NOTIFICATIONS_CONFIG_JSON`, using the third command above.

## Alarms

All alarms go to the same email address. If that address stops working, check the CloudWatch console.

| Alarm | Meaning |
| --- | --- |
| `FailedWork` | An event failed five times and is in `finbot-notifications-prod-failed-work`. Usually the report could not be read |
| `SourceDeliveryFailed` | An event never reached the input queue |
| `EmailDeliveryFailed` | SNS could not deliver an email |
| `InputAge` | An event has waited over five minutes |
| `WorkerErrors` | The function crashed or ran out of time |
| `ReviewRequired` | An email may or may not have been sent, or sending failed. Check the inbox. It is never resent automatically |

## Earlier pipeline

Until January 2027 this package used a heavier release pipeline. Its code and guide are in Git at commit `24ca835`. Its release
records stay in the `finbot-notifications-releases-<account>` bucket and cannot be overwritten.
