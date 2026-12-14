# `kremio_actions/`: Kremio Connect's Time Clock on Sapphire's tables

Kremio is Infinary's phone app for Frappe sites, and Kremio Connect is its server half. Kremio's
Time Clock lets a technician clock in, pause, resume, switch jobs and clock out from the phone,
with job photos, and records their location in the background while they are on the clock.
Kremio Connect owns the actions, the input checks, the exactly-once event log, the event-time
rules, the "points only while on the clock" filter and the rate limits. A site app supplies a
**provider**, which holds the business rules and the storage. This package is Sapphire's provider
(v1.912.0). The contract is Kremio Connect's `docs/TIMECLOCK.md`, protocol "1".

**Kremio Connect is not installed on Sapphire.** Until it is, nothing in this package runs:

- `time_clock.py` guards its own `import kremio_connect`. Without it the module still imports and
  the class is a plain `object` subclass that nothing loads.
- Nothing else in the app imports this package. Only Kremio Connect's provider loader reads the
  `kremio_time_clock` hook in `hooks.py`.
- `kremio_connect` is not in `required_apps`, and must not be. A site without it installs,
  migrates and runs exactly as before.

Installing Kremio Connect on Sapphire needs the operations manager's explicit OK after a TEST dry
run. Kremio's MCP stays off on Sapphire.

## Contents

| Path | Purpose |
|---|---|
| `time_clock.py` | `SapphireTimeClock(TimeClockProvider)`: the adapter. Turns Kremio's models into plain values, calls the function of the same name in [`workforce/time_clock.py`](../workforce/time_clock.py), and turns its `Refusal` into Kremio's `refuse(reason, ...)` (a `conflict` with `details.reason`) and its `BadInput` into `invalid_input`. No rule lives here |

The rules are in `workforce/time_clock.py`, which has no Kremio import, so its bench-free tests run
without Kremio Connect. See *Kremio's time clock* in [`workforce/README.md`](../workforce/README.md).

## The provider

`title = "Sapphire Time Clock"`, `protocol = "1"`, `features = {"pause", "switch", "summary",
"photos", "auto_close_end"}`: the pilot's first tier, and from v1.913.0 `auto_close_end`, which
needs no method. With it, Kremio Connect checks a clock-out's order only against its own log for
the person and leaves the rest to `clock`, so a late clock-out can replace the auto-close's guessed
end. Only a Kremio Connect that knows the feature does that (0.12.0, kremio-connect#44 at
`924e14e`); an older one ignores it and still refuses such a clock-out, as before. Not offered yet: `day`, `history`, `edits`, `corrections`,
`trail`, `visits`, `photos_tab`. The kiosk has every one of them, and each is a thin method over
an existing `api.time_kiosk` endpoint when it is wanted.

| Method | Calls | Notes |
|---|---|---|
| `status` | `time_kiosk.get_current_status`, `photo_gate.bootstrap_payload`, Time Kiosk Settings | The open interval, tracking on or off, the consent notice and whether the person accepted its current version, the photo rule. `ProviderStatus`'s fields and no others: its models refuse unknown keys. Out after a clock-out from anywhere is `state` `out`, `interval` null |
| `targets` | `time_kiosk.get_kiosk_options` | Recent, the five nearest sites to `near`, and every active Project matching `q`. Only Projects are clocked onto. `near` is never stored or logged (decision M): a failed Nearest answers without it and logs only the exception's type |
| `tasks` | `time_kiosk.get_tasks_for_project` | Project read is checked |
| `clock` | `time_kiosk._log_time` | Every kiosk rule holds the same way: one open interval, site and off-site verdict (flagged, never refused), the photo gate on uploaded photos (`photos_required` with `min`, `have`, `allow_skip`, `require_reason`), tracking health, the Timesheet sync, overlap, the submitted-day lock. Decision D again: `event_too_old` after 12 hours offline (except a clock-out, which is held instead), `event_out_of_order` before the person's latest event from any client, and an event more than 10 minutes late is recorded but held for time-edit approval (`held_for_review`). A held clock-out that arrives after the hourly auto-close replaces the auto-close's guessed end, held for approval, when it belongs to exactly one interval the auto-close ended and nobody changed since, on a day not yet on a submitted Timesheet (v1.913.0, the day v1.913.1; *Kremio's time clock* in `workforce/README.md`). Any other gets `not_in` or `event_out_of_order`, as before, now answered here: with the `auto_close_end` feature Kremio Connect checks a clock-out only against its own log. An older Kremio Connect still refuses this case itself |
| `open_spans` | Job Interval `pause_log` | Start to the first pause, each resume to the next pause, the last resume to the end. A clock-out from anywhere (kiosk, manager, auto-close) ends it at once |
| `points` | Time Kiosk Log, the batch ingest's id helpers | Refuses `outside_interval` itself for any point not inside `open_spans` or not on the caller's interval, though Kremio Connect filters first. `duplicate` for a `uid` already stored or repeated in the batch (the app treats it as accepted), accuracy inclusive: a point at or below `min_accuracy_m` is kept, one above it is refused `low_accuracy` (or stored as `Low Accuracy` while `keep_low_accuracy_fixes` is on), `invalid` for a non-finite or out-of-range number. Every point gets one answer |
| `consent` | Time Clock Consent | An answer to an older notice version is refused `notice_changed` |
| `policy` | Time Kiosk Settings | `distance_filter_m`, `heartbeat_seconds`, `min_accuracy_m`, `anchor_accuracy_m`, `max_batch_size`, `high_accuracy` (`high` or `balanced`), `auto_close_after_hours` |
| `offline_events` | | Decision D: allowed, 12 hours, review after 10 minutes |
| `last_event_ms` | Job Interval | The latest start, end, pause or resume of the person's intervals, from any client |
| `tracking_spans` | Tracking Setting Change, Time Clock Consent | Optional in the contract. `{"tracking": [[start_ms, end_ms or None], ...], "consent": [...]}`: the windows overlapping `[from_ms, to_ms]` in which Enable Tracking was on, and those in which the caller held an acceptance of the notice version then in force. Ends exclusive, None while it still holds. Kremio Connect judges each point by its own time with it, not the whole batch by the time it arrives. `invalid_input` (`to_ms`) when the range ends before it starts |
| `summary` | `time_kiosk.get_shift_summary` | The clock-out sheet |
| `photo` | `time_kiosk.record_job_photo` | Registers the photo. Every `photo_count` the app gets (here, `photo_upload`, `status`, `summary`) is uploaded photos only, the same number its clock-out is held to |
| `photo_upload` | `File`, `time_kiosk.record_job_photo` | Only the caller's own interval and a photo registered on it; JPEG, PNG, HEIC/HEIF or WebP by content as well as name, at most 25 MB; stored private, attached to the interval; idempotent |

**Every time the app sends is epoch milliseconds (UTC)**, and so are `open_spans`,
`last_event_ms` and `tracking_spans`. `workforce/time_clock.epoch_ms` refuses a boolean, a non-number, a non-finite float
and anything before 2000, before any value is converted. Inside the site the times become naive
site-local datetimes, as everywhere else in Frappe. The instants `status` returns (`started_at`,
`paused_at`, the consent's `accepted_at`) are ISO 8601 with the site's offset, as the contract asks.

**Every method acts on the signed-in user's own Employee.** No input names an employee, and
`_assert_session` refuses a `user` that is not `frappe.session.user`.

**The provider never commits.** Kremio Connect runs each call in a savepoint and records the
event in the same transaction.

## The Time Kiosk in Kremio's Apps

`hooks.kremio_web_apps` lists `/kiosk` for Kremio's Apps section. Only Kremio Connect reads that
hook. The entry is not in `add_to_apps_screen` because Frappe reads that hook itself (all at
v16.63.2):
- `frappe.apps.get_default_path` would send everyone with no default app to `/apps`.
- The Flow launcher (`flow/launcher.get_app_roots`) reads its routes without `has_permission`, so
  `/kiosk` would get Flow's script and the kiosk's service worker would cache it.

Its `has_permission`, `workforce.time_clock.kiosk_in_kremio_apps`, stays as a second guard. It is
True only during a request to Kremio Connect's API and only for a user with an Employee.

## Tests

`tests/test_kremio_time_clock.py` is bench-free, with its own `frappe` stub and a fake
`kremio_connect`, and runs in its own CI step.
