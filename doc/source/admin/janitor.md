# History Janitor

History Janitor finds user histories that have not been updated for a configurable period, warns their owners through Galaxy's notification system, and deletes and later purges the histories that stay untouched after a grace period. It is off by default.

It runs as two Celery beat tasks:

- `janitor_sweep` runs on a cron schedule (default: weekly). It finds newly stale histories, sends **one message per user** listing all of their affected histories, prunes old records and emails a summary report to admins.
- `janitor_process` runs every hour (not configurable). It records when messages were dispatched, sends reminders, and deletes and purges histories when they fall due.

Messages are sent as a `history_janitor` personal notification with the `urgent` variant, so users cannot opt out of them. They appear in-app and by email.

## Prerequisites

All of the following are required, even in `dry_run` mode:

- `enable_celery_tasks: true`, with Celery workers running
- `enable_notification_system: true`
- `smtp_server` set
- a running Celery beat

If the janitor is enabled but a prerequisite is missing or a value is invalid, Galaxy logs an error naming the problem, switches the janitor off and starts normally.

## Quick start

```yaml
galaxy:
  enable_celery_tasks: true
  enable_notification_system: true
  smtp_server: smtp.example.org
  janitor:
    enable: true
    mode: dry_run
    report_emails:
      - galaxy-admins@example.org
```

Restart Galaxy, then check the startup log or `GET /api/janitor/status`. It shows the effective config, or the reason the janitor is off. Run a sweep by hand to get a report straight away:

```
$ curl -X POST -H "x-api-key: $ADMIN_KEY" \
    "https://galaxy.example.org/api/janitor/run?task=sweep"
```

## Configuration

Settings live in a single `janitor` map in `galaxy.yml`. Keys you leave out take the defaults below. Changing any setting, including the mode, needs a Galaxy restart.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enable` | bool | `false` | Master switch. |
| `mode` | `dry_run`, `warn_only` or `enforce` | `dry_run` | See [Modes](#modes). |
| `schedule` | cron string | `0 2 * * 1` | When the sweep runs, as a 5-field cron expression in **UTC** (default: Mondays 02:00). |
| `stale_days` | int (min 1) | `365` | Days since a history was last updated after which it is stale. Any change counts: a job, an upload, a rename, a tag. |
| `grace_days` | int (min 1) | `14` | Minimum days between the warning being dispatched and deletion. |
| `reminder_days` | int (min 0) | `7` | Send one reminder this many days before deletion. `0` disables reminders. Must be less than `grace_days`. |
| `purge_days` | int (min 0) | `7` | Days after deletion before purging. `0` never purges, leaving it to existing cleanup scripts. |
| `exempt_group` | str | unset | Name of a group whose members are exempt. |
| `exempt_published` | bool | `true` | Skip published histories. |
| `exempt_shared` | bool | `true` | Skip histories shared with users or made importable by link. |
| `exempt_admins` | bool | `false` | Skip histories owned by admins (`admin_users`). |
| `min_size` | int (min 0) | `0` | Ignore histories smaller than this many bytes. |
| `max_warnings_per_run` | int (min 0) | `0` | Most histories notified or warned per sweep, oldest first. `0` is unlimited. Spreads the first-run backlog over several sweeps. |
| `max_deletions_per_day` | int (min 0) | `0` | Most histories deleted in any 24 hours. `0` is unlimited. The rest wait for later hourly runs. |
| `skip_on_bounced_email` | bool | `false` | Re-send a warning whose email failed instead of deleting. See [Bounced emails](#bounced-emails). |
| `bounced_email_retries` | int (min 1) | `3` | With `skip_on_bounced_email`, how many times a warning is re-sent. Ignored otherwise. |
| `closed_records_keep_days` | int (min 1) or null | `365` | Days to keep closed janitor and run records. `null` keeps them forever. Open records are never pruned. |
| `notice_message` | str (Markdown) | unset | Text appended to every janitor message, for example to announce a retention policy. |
| `send_reports` | bool | `true` | Email a summary to admins after each sweep. |
| `report_emails` | list of str | unset | Addresses that receive the report. Falls back to `error_email_to`. |
| `help_url` | str | unset | Help link included in messages, for example a data retention policy page. |

To set the janitor through the environment, supply the whole map as YAML or JSON:

```
$ export GALAXY_CONFIG_OVERRIDE_JANITOR='{"enable": true, "mode": "dry_run"}'
```

## Modes

Recommended rollout: `dry_run`, review the report, `warn_only` for at least one sweep (ideally with `notice_message` announcing the policy), then `enforce`.

### `dry_run`

This is the default once the janitor is enabled. Both tasks run every step but change nothing and send nothing to users. The admin report lists the histories that would be warned, grouped by user with their sizes, so you can check the selection and exemptions before anyone is contacted.

- The report is the only output. Make sure it reaches you (see [Reports](#reports)), or read it from `GET /api/janitor/runs`.
- Nothing is recorded per history, so every dry run reports the same histories again.
- Trigger a sweep by hand to get a report straight away instead of waiting for the schedule.

### `warn_only`

The sweep sends each affected user a one-off "please tidy up" notice listing their stale histories and the storage they use. The notice gives no deletion date, sends no reminder and shows no banner, and nothing is deleted.

- A history is noticed once per staleness cycle. It is only noticed again if it is updated and later goes stale again. Notices drop off the user's notification list after 30 days.
- Use `notice_message` to announce the policy, for example the date automatic deletion will begin, and `help_url` to link to your data retention page. Both are appended to every janitor message, in every mode.
- `max_warnings_per_run` applies to notices too.
- Preview the message with `POST /api/janitor/test_notification?kind=notice`.

### `enforce`

Users get a deletion warning with a date, then a reminder, then the history is deleted and later purged unless they touch it first. Running a job, editing the history or clicking **Keep this history** cancels its deletion. Each user's current history is never deleted.

- **Deletion needs working notifications.** A history is never deleted until its warning (and, with reminders on, its reminder) has been dispatched. If the dispatcher stops, deletions stop too.
- **Load.** `max_deletions_per_day` caps deletions in any 24 hours. Purging only queues dataset purges, so the disk work runs on the Celery workers.
- **Restoring.** Users get a "deleted" message giving the purge date, and can restore the history from their deleted histories until then. The janitor purges even when `allow_user_dataset_purge` is `false`, because it is a system action rather than a user's.

### Switching modes

Deletion only follows a warning issued during the current, unbroken run of scheduled `enforce` sweeps. On the first scheduled `enforce` sweep:

- Notices sent in `warn_only` lapse. Those histories get a proper deletion warning with the full grace period. A notice never counts as a warning.
- Warnings left over from an earlier `enforce` period (for example before a pause in `warn_only` or `dry_run`) also lapse and are re-issued, so nobody is deleted on a warning whose date passed while the janitor was paused.
- Nothing is deleted for at least `grace_days` after the switch. The first sweep may warn a large backlog of users at once. Set `max_warnings_per_run` to spread it out, and expect a matching wave of deletions (bounded by `max_deletions_per_day`) a grace period later.

Manual runs through the admin API don't start or break an `enforce` period, so a test `dry_run` doesn't cancel pending deletions. A manual `enforce` sweep made before the first scheduled `enforce` sweep sends no warnings, because the `enforce` period only starts at a scheduled sweep. The report says so.

**Pausing.** Switching from `enforce` to `warn_only` or `dry_run` cancels every pending deletion: open warnings lapse at the next sweep and the banners disappear. If you later return to `enforce`, affected histories are warned again with a full grace period.

## Timeline and timing

For each history in `enforce` mode, counted from when each message was actually **dispatched**:

| Step | When |
|---|---|
| Warning | At the sweep. |
| Reminder | `grace_days - reminder_days` days after the warning was dispatched. |
| Deletion | `grace_days` after the warning was dispatched, and at least `reminder_days` after the reminder was dispatched. |
| Purge | `purge_days` after deletion. |

- **Dates only move later.** Galaxy keeps no delivery receipt for notifications, so the janitor records the dispatch time itself, up to an hour after the real dispatch. If Celery beat or the notification dispatcher is interrupted, the affected dates move later, so users always get the full grace and reminder periods.
- **Deletion date shown to users.** The date in the history banner and API appears as soon as the warning's dispatch is recorded, as warning dispatch plus `grace_days`. With reminders on, the history still isn't deleted until the reminder's dispatch has also been recorded, and the date may move later at that point. Messages give dates as "on or after".
- **Time of day.** The schedule is UTC. Messages are dispatched within minutes of the sweep, and the next hourly process run records that, so reminders, deletions and purges all happen within about two hours after the sweep's time of day. Choose a `schedule` that is off-peak for your users. A manual sweep at another time gives the histories it warns due times at that time of day. Likewise, if Galaxy is down when a sweep is due, Celery beat runs the missed sweep once when Galaxy starts again, so the histories it warns get due times around the restart time.
- **Sweep frequency.** Run the sweep more often to catch stale histories sooner, at the cost of users getting messages more often.
- **Example.** With weekly sweeps, `grace_days: 7` and `reminder_days: 3`, a history is warned on Monday, reminded on Thursday and deleted the following Monday.

## Exemptions

The janitor never touches:

- anonymous histories, archived histories, histories of deleted or purged users
- any user's current history
- published histories (`exempt_published`) and shared histories (`exempt_shared`)
- histories owned by members of `exempt_group`
- histories owned by admins, if `exempt_admins` is set
- histories smaller than `min_size` bytes

A history that becomes exempt after it was warned is treated as touched and its deletion is cancelled. Users cannot opt out of janitor messages, so use `exempt_group` for users who need to keep their histories.

Users can cancel a pending deletion by changing the history or by clicking **Keep this history** in the banner, which calls `PUT /api/histories/{id}/keep` (owner only).

## Reports

After each sweep (never after the hourly process task), the janitor emails a report covering everything since the previous report, including the process runs in between. It lists, among other things:

- histories warned, noticed, deleted and purged, and space reclaimed
- email failures, users whose emails are failing, and histories that went ahead without email after their retries ran out
- notifications left undispatched for more than 24 hours
- any cap reached (`max_warnings_per_run`, `max_deletions_per_day`), and how many histories due for deletion the cap is still holding back
- records pruned

Reports go to `report_emails`, falling back to `error_email_to`. If neither is set, the report is not sent and a warning is logged. Set `send_reports: false` to silence it. Either way, every run's summary is available from `GET /api/janitor/runs`.

## Bounced emails

Every message is sent in-app and by email. Galaxy can only detect an email failure when its own SMTP server refuses the message or raises an error, or the user has no email address. The notification system records this as an `email_status` per recipient.

- **By default (`skip_on_bounced_email: false`)**, failures are counted and listed in the report, but do not affect deletion. The in-app notification counts as the warning.
- **With `skip_on_bounced_email: true`**, a failed warning or reminder email puts the history back in line for a fresh warning at the next sweep, with its deletion date cleared. After `bounced_email_retries` re-sends, the janitor proceeds anyway, relying on the in-app notification, so a user who has lost access to their mailbox doesn't keep their histories forever. With weekly sweeps and the default of 3, this holds a history about three weeks longer.

Things to know:

- Bounce handling only affects deletion in `enforce` mode, and only for warnings and reminders. Failures of notices and "deleted" messages are counted and reported, nothing more.
- Retries happen at sweeps, not hourly, so the delay per retry is the sweep interval. Re-sent warnings count towards `max_warnings_per_run`.
- If the user fixes their email address, the next re-sent warning succeeds and the normal timeline resumes.
- **A message that did not bounce was not necessarily delivered.** Galaxy only sees whether its SMTP server accepted the message. A relay that later rejects it, a full mailbox, a spam filter or an address the user no longer reads all look like success, and those histories are deleted on schedule. Bounces that arrive after acceptance are not detected.

## Admin API

All janitor endpoints require an admin.

| Endpoint | Purpose |
|---|---|
| `GET /api/janitor/status` | Effective config or the reason the janitor is off, `enforce_since`, next sweep time, the last sweep and process runs, and counts of open records. |
| `GET /api/janitor/runs?kind=sweep\|process&offset=&limit=` | Run history, newest first, with each run's stats. |
| `POST /api/janitor/run?task=sweep\|process&mode=dry_run\|warn_only\|enforce` | Queue a task now. `mode` defaults to the configured mode and may be that mode or a weaker one, never a stronger one. Takes the same lock as scheduled runs. |
| `POST /api/janitor/test_notification?kind=notice\|warning\|reminder\|deleted` | Send yourself a sample message of that kind with dummy data. |
| `PUT /api/histories/{id}/keep` | Used by the **Keep this history** button. Records an update to the history, cancelling any pending deletion. |

## Customising email templates

The email bodies are the templates `history_janitor-email.html` and `history_janitor-email.txt` in `lib/galaxy/config/templates/mail/notifications/`. To change them, copy them to `mail/notifications/` under your `templates_dir` (default `config/templates`) and edit the copies. Use `POST /api/janitor/test_notification` to preview the result.

## Troubleshooting

**The janitor is off after startup.** Check the Galaxy log for `History Janitor disabled`, or call `GET /api/janitor/status`: `disabled_reason` names the missing prerequisite or invalid setting (for example `reminder_days` not less than `grace_days`, or a bad `schedule`). A value in `GALAXY_CONFIG_OVERRIDE_JANITOR` that is not valid YAML or JSON also switches it off.

**Nothing is being deleted.**

- Check the mode: only `enforce` deletes, and only after `grace_days` since the first scheduled `enforce` sweep.
- Check that Celery beat is running. Both tasks are beat tasks.
- Check that notifications are being dispatched. A history is not deleted until its warning and reminder have been dispatched. The report flags notifications left undispatched for more than 24 hours, which usually means the dispatcher is not running.
- Check whether `max_deletions_per_day` was reached. The report says so, and the rest wait for later hourly runs.
- Check `GET /api/janitor/runs` for runs with an `error`.
- Histories the user touched, or that became exempt, are not deleted.

**Nobody got a report.** Set `report_emails` or `error_email_to`, and check that `send_reports` is not `false`.
