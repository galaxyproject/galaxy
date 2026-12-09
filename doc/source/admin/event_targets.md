# Event targets

Users can ask Galaxy to send an event when one of their workflow invocations
completes, fails or is cancelled, so a webhook receiver or a GitHub Actions
workflow can react without polling Galaxy. The event goes to an *event target*,
which the user creates under *User → Preferences → Manage Event Targets* from
templates the administrator provides, the same way users create their own file
sources and storage locations. The target keeps its URL, token or signing
secret in the user's vault.

## Configuring templates

Templates are configured in `event_target_templates.yml` in Galaxy's
configuration directory, or the file named by `event_target_templates_config_file`
in `galaxy.yml`. They can also be listed in `galaxy.yml` itself, with the
`event_target_templates` option. Templates with secrets need a configured vault
(`vault_config_file`).

Templates follow the syntax of the [file source and storage location
templates](data.md): variables and secrets the user fills in, and a
`configuration` that combines them, as described there. A configuration has one
of two types.

### `http`

Galaxy POSTs each event as JSON to `url`, with any `headers` given:

```{literalinclude} ../../../lib/galaxy/event_targets/templates/examples/webhook_bearer_token.yml
:language: yaml
```

With a `signing_secret`, Galaxy signs each event following the
[Standard Webhooks](https://www.standardwebhooks.com/) specification, so the
receiver can check it with any of its libraries: Galaxy sends the
`webhook-id`, `webhook-timestamp` and `webhook-signature` headers. A secret
starting with `whsec_` is base64 decoded, as Standard Webhooks secrets are.

```{literalinclude} ../../../lib/galaxy/event_targets/templates/examples/webhook.yml
:language: yaml
```

The URL is checked like the URLs Galaxy fetches data from: Galaxy refuses URLs
that resolve to private, loopback or link-local addresses, unless they are
listed in `fetch_url_allowlist`. The address is checked before every attempt
to send an event, and redirects are not followed.

The error a failed attempt reports, in `/api/invocations/{invocation_id}/completion`,
names the event and quotes the start of the target's response, but never the
target's URL, headers or secrets. Only the invocation's owner and admins see it.

The receiver gets:

```json
{
  "type": "workflow_invocation.completed",
  "timestamp": 1765280000,
  "data": {
    "invocation_id": "f2db41e1fa331b3e",
    "invocation_state": "completed",
    "job_state_summary": {"ok": 4, "error": 1, "paused": 2},
    "history_id": "1cd8e2f6b131e891",
    "workflow_id": "ebfb8f50c6abde6d",
    "galaxy_url": "https://usegalaxy.example"
  },
  "payload": {"request": "data-managers/example/1.0.yaml"}
}
```

`webhook-id` stays the same for every attempt to send one invocation's event,
so a receiver can drop duplicates.

### `github_dispatch`

Galaxy creates a GitHub
[`repository_dispatch`](https://docs.github.com/en/rest/repos/repos#create-a-repository-dispatch-event)
event in `repository`, with the user's `token`. Only `https://api.github.com` is
contacted.

```{literalinclude} ../../../lib/galaxy/event_targets/templates/examples/github_dispatch.yml
:language: yaml
```

GitHub receives the invocation's `payload` values as the `client_payload`, next
to a `galaxy` key with the event's type and data:

```json
{
  "event_type": "galaxy-workflow-invocation",
  "client_payload": {
    "request": "data-managers/example/1.0.yaml",
    "galaxy": {
      "event": "workflow_invocation.completed",
      "invocation_id": "f2db41e1fa331b3e",
      "invocation_state": "completed",
      "job_state_summary": {"ok": 4, "error": 1, "paused": 2},
      "history_id": "1cd8e2f6b131e891",
      "workflow_id": "ebfb8f50c6abde6d",
      "galaxy_url": "https://usegalaxy.example"
    }
  }
}
```

A GitHub Actions workflow picks the event up with:

```yaml
on:
  repository_dispatch:
    types: [galaxy-workflow-invocation]
jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      # Pass payload values through the environment: interpolated into the script they could inject shell code.
      - env:
          INVOCATION_ID: ${{ github.event.client_payload.galaxy.invocation_id }}
          INVOCATION_STATE: ${{ github.event.client_payload.galaxy.invocation_state }}
        run: echo "Invocation $INVOCATION_ID is $INVOCATION_STATE"
```

## Requesting an event

The `send_event` action of a workflow invocation's `on_complete` list names one
of the user's active event targets by its UUID:

```json
{
  "on_complete": [
    {
      "send_event": {
        "target": "6f2c1a8e-8d4b-4c5e-9a3f-2b7d0e1c4a59",
        "payload": {"request": "data-managers/example/1.0.yaml"}
      }
    }
  ]
}
```

- `target` (required): the UUID of one of the user's active event targets.
- `payload` (optional): string, number or boolean values, at most 4096
  characters as JSON, sent as given. GitHub accepts at most 9 of them.

The action is returned with the invocation, which may be shared, so it never
contains a URL or secret, only the target's UUID.

## When events are sent

An invocation that requests `on_complete` actions completes when one of these
happens, once every job it already created has reached a final state (`ok`,
`error`, `deleted`, `skipped`, `paused` or `stopped`):

- every step has been scheduled (`completed`);
- it fails, for example because a step needs the output of a job that failed
  (`failed`);
- it is cancelled (`cancelled`).

A completed invocation may still have jobs that did not finish `ok`;
`job_state_summary` counts the jobs by state. `invocation_state` is the state of
the invocation when the event is sent, so an invocation cancelled after it
completed, while its event was being retried, is sent as `cancelled`.

Events are sent by the Celery task that runs workflow completion hooks. Within
one attempt, network errors, server errors, request timeouts (408) and rate
limit responses are retried up to three times in total, waiting at most 30
seconds between them. Redirects and other client errors, such as an invalid
token or an unknown repository, are permanent, and so is a target that was
deleted or deactivated: the action is not tried again.

The Celery task retries an action that did not run after 1, 2, 4, 8 and 15
minutes, with the target's configuration as it is then, so a secret fixed in
the meantime is used. When the action has still not run after the last of
these, about half an hour after the invocation completed, the task logs an
error naming it and stops trying.

`/api/invocations/{invocation_id}/completion` lists the actions that ran in
`hooks_executed`, the ones that will not be tried again in `hooks_failed`, and
the last error of each action that has not run in `hook_errors`.
