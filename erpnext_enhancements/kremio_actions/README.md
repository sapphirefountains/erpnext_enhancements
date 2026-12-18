# `kremio_actions/`: Kremio Connect's Time Clock on Sapphire's tables

Kremio is Infinary's phone app for Frappe sites, and Kremio Connect is its server half. Kremio's
Time Clock lets a technician clock in, pause, resume, switch jobs and clock out from the phone,
with job photos, and records their location in the background while they are on the clock.
Kremio Connect owns the actions, the input checks, the exactly-once event log, the event-time
rules, the "points only while on the clock" filter and the rate limits. A site app supplies a
**provider**, which holds the business rules and the storage. This package is Sapphire's provider
(v1.912.0). The contract is Kremio Connect's `docs/TIMECLOCK.md`, protocol "1".

**Kremio Connect is not installed on Sapphire.** Until it is, nothing in this package runs, except
the MCP guard (`mcp_guard.py`, below), whose request half runs on every request and returns after a
string test:

- `time_clock.py` guards its own `import kremio_connect`. Without it the module still imports and
  the class is a plain `object` subclass that nothing loads.
- Nothing else in the app imports `time_clock.py`. Only Kremio Connect's provider loader reads the
  `kremio_time_clock` hook in `hooks.py`. `mcp_guard.py` imports nothing from Kremio Connect.
- `kremio_connect` is not in `required_apps`, and must not be. A site without it installs,
  migrates and runs exactly as before.

Installing Kremio Connect on Sapphire needs the operations manager's explicit OK after a TEST dry
run. Kremio's MCP stays off on Sapphire, and `mcp_guard.py` enforces that (v1.914.0).

## Contents

| Path | Purpose |
|---|---|
| `assistant.py` | `SapphireTriton(AssistantProvider)`: Triton in the Kremio app's chat (v1.936.0). An adapter over [`triton_chat.py`](../triton_chat.py), the Desk widget's bridge. See *Triton in Kremio's chat* below |
| `mcp_guard.py` | Keeps Kremio Connect's MCP server off: the Kremio Settings refusal (`doc_events` before_validate and validate) and a 404 for any request into `kremio_connect.mcp` (`before_request`). See *Kremio's MCP stays off* below |
| `time_clock.py` | `SapphireTimeClock(TimeClockProvider)`: the adapter. Turns Kremio's models into plain values, calls the function of the same name in [`workforce/time_clock.py`](../workforce/time_clock.py), and turns its `Refusal` into Kremio's `refuse(reason, ...)` (a `conflict` with `details.reason`) and its `BadInput` into `invalid_input`. No rule lives here |

The rules are in `workforce/time_clock.py`, which has no Kremio import, so its bench-free tests run
without Kremio Connect. See *Kremio's time clock* in [`workforce/README.md`](../workforce/README.md).

## The provider

`title = "Sapphire Time Clock"`, `protocol = "1"`, `features = {"pause", "switch", "summary",
"photos", "auto_close_end"}`: the pilot's first tier, and from v1.913.0 `auto_close_end`, which
needs no method. With it, Kremio Connect checks a clock-out's order only against its own log for
the person and leaves the rest to `clock`, so a late clock-out can replace the auto-close's guessed
end. Only a Kremio Connect that knows the feature does that (0.12.0, kremio-connect#44 at
`924e14e`); an older one ignores it and still refuses such a clock-out, as before. From v1.920.0
also `sign_in_ended`, but only to a Kremio Connect whose `FEATURE_METHODS` knows it (0.13.0): an
older one would log "unknown feature" once a day. Not offered yet: `day`, `history`, `edits`, `corrections`,
`trail`, `visits`, `photos_tab`. The kiosk has every one of them, and each is a thin method over
an existing `api.time_kiosk` endpoint when it is wanted.

| Method | Calls | Notes |
|---|---|---|
| `status` | `time_kiosk.get_current_status`, `photo_gate.bootstrap_payload`, Time Kiosk Settings | The open interval, tracking on or off, the consent notice and whether the person accepted its current version, the photo rule. `ProviderStatus`'s fields and no others: its models refuse unknown keys. Out after a clock-out from anywhere is `state` `out`, `interval` null |
| `targets` | `time_kiosk.get_kiosk_options` | Recent, the five nearest sites to `near`, and every active Project matching `q`. Only Projects are clocked onto. `near` is never stored or logged (decision M): a failed Nearest answers without it and logs only the exception's type |
| `tasks` | `time_kiosk.get_tasks_for_project` | Project read is checked |
| `clock` | `time_kiosk._log_time` | Every kiosk rule holds the same way: one open interval, site and off-site verdict (flagged, never refused), the photo gate on uploaded photos (`photos_required` with `min`, `have`, `allow_skip`, `require_reason`), tracking health, the Timesheet sync, overlap, the submitted-day lock. Decision D again: `event_too_old` after 12 hours offline (except a clock-out, which is held instead), `event_out_of_order` before the person's latest event from any client (an online event within two minutes is recorded at that event's time instead, v1.914.2), and an event more than 10 minutes late is recorded but held for time-edit approval (`held_for_review`). A held clock-out that arrives after the hourly auto-close replaces the auto-close's guessed end, held for approval, when it belongs to exactly one interval the auto-close ended and nobody changed since, on a day not yet on a submitted Timesheet (v1.913.0, the day v1.914.1; *Kremio's time clock* in `workforce/README.md`). Any other gets `not_in` or `event_out_of_order`, as before, now answered here: with the `auto_close_end` feature Kremio Connect checks a clock-out only against its own log. An older Kremio Connect still refuses this case itself |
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
| `sign_in_ended` | `workforce/kremio_sign_out.flag_open_intervals` | Optional (v1.920.0). The person's Kremio sign-in ended: their Open or Paused intervals are flagged for review and they and their supervisor are emailed, unless another live Kremio sign-in remains (`signed_in_elsewhere`: nothing then). Never ends an interval. Kremio Connect calls it as whoever ended the sign-in (Guest for the app's sign-out), so `user` is the token's and this is the one method without `_assert_session` |

**Every time the app sends is epoch milliseconds (UTC)**, and so are `open_spans`,
`last_event_ms` and `tracking_spans`. `workforce/time_clock.epoch_ms` refuses a boolean, a non-number, a non-finite float
and anything before 2000, before any value is converted. Inside the site the times become naive
site-local datetimes, as everywhere else in Frappe. The instants `status` returns (`started_at`,
`paused_at`, the consent's `accepted_at`) are ISO 8601 with the site's offset, as the contract asks.

**Every method acts on the signed-in user's own Employee,** except `sign_in_ended`, which runs
after the sign-in is gone. No input names an employee, and `_assert_session` refuses a `user` that
is not `frappe.session.user`.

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

## Triton in Kremio's chat

Kremio Connect 0.16.0 adds an assistant contract (its `docs/ASSISTANT.md`, protocol "1"): the
app's chat screen talks to whichever assistant the site names in the `kremio_assistant` hook.
Kremio Connect owns the actions (mobile only, never over MCP, never a delegate or agent), the input
checks, its own rate limits (10 messages a minute), the background job that waits for an answer
and what is logged (nothing the person wrote). `assistant.py` is Sapphire's provider: Triton, under
the name "Triton". It adds no rule of its own; every call goes through `triton_chat.py`, so the
phone gets the widget's behaviour:

| Method | Calls | Notes |
|---|---|---|
| `status` | `triton_chat.get_settings`, `user_has_widget_access` | Usable when Triton Assistant Settings is enabled, Triton Settings has its gateway URL and secret, and the person may use the Desk widget (a System User, on the allow list while it is on). Reasons: `disabled`, `not_configured`, `no_access` |
| `new_thread` | `triton_chat.start_session` | A new Triton conversation, titled with the start of the first message |
| `threads` | `GET /api/v1/assistant/sessions` | The person's Triton conversations, newest first: the widget's history list |
| `history` | `GET .../sessions/{id}/messages?limit=100` | Hidden continuations and Triton's decision notes left out, as the widget leaves them out; the page-context preamble cut from the person's own messages; each proposed action with its current state |
| `answer` | `triton_chat.stream_events` | The widget's turn (`_stream_payload`, shared with `stream_query`): Auto, the conversation's persona, no web search. A document the person asked about goes as the widget's page-context reference. Read in Kremio's job: the text as it arrives, Triton's tool status as the note, proposed actions as approvals |
| `decide` | `confirm_action` / `cancel_action`'s routes | The widget's Approve and Decline. Already decided or expired: `approval_closed`. Triton refuses, from any session ERPNext vouched for, an action outside ERPNext (mail, files, the books): the app says to approve it in Triton |
| `resume` | `triton_chat.stream_events` | After an approval, the widget's hidden "please proceed", so Triton carries the action out and reports |

- **One hourly budget with the widget.** Each answer and each "please proceed" counts in
  `stream_query`'s own bucket (300 an hour per person) through `utils/user_rate_limit.count_user_rate`,
  which counts inside a job as well.
- **Errors.** A conversation that isn't the person's is `not_found`; Triton unreachable,
  misconfigured or failing is `unreachable`, with nothing about Triton's address or error on the
  phone. A refusal written the Frappe way (no access, the budget spent) reaches the app with its
  message.
- **What the phone doesn't show yet:** sources and citations, thinking, charts, attachments, the
  model and persona pickers and web search.
- **Approvals here are Triton's.** A write Triton makes to ERPNext after an approval still goes
  through ERPNext's own approval cards wherever those apply.

## Kremio's MCP stays off

The operations manager's standing rule: Frappe Assistant Core (FAC) is this site's MCP server, and
every change an assistant makes through it waits for approval as an AI Pending Action. Kremio
Connect's own MCP server (`/api/method/kremio_connect.mcp.handle`) would let an assistant act
without that approval, so it stays off. `mcp_guard.py` holds it off in two layers, both inert
on a site without Kremio Connect and live from the moment it is installed (on TEST since
2026-12-15, at 0.14.0; not yet on production):

1. **Kremio Settings refusal** (`doc_events["Kremio Settings"]`, on `before_validate` and
   `validate`). A save that sets Enable MCP Endpoint (`enable_mcp`), Allow Commit Tools over MCP
   (`mcp_allow_commit`), Allow System Manager Tools over MCP (`mcp_allow_admin_tools`) or Allow
   Method Tools over MCP (`mcp_allow_method_tools`) to 1 is refused, with the reason and the key
   that lifts it.
   - **During an install, a migrate or a patch the switches are stored 0 instead.** `enable_mcp`
     defaults to 1, and the settings are saved with their defaults on install and on a migrate
     that adds a field. A refusal there would abort `bench install-app`, and the deploy on a
     later migrate.
   - **Why `before_validate` too (v1.920.3).** The first save on install is frappe's.
     `install_app` runs `init_singles` (through `post_install`) before the app's `after_install`,
     and saves every never-saved Single from its JSON defaults under `ignore_validate`, which skips
     `validate` but not `before_validate`. With `validate` alone, the TEST install stored
     `enable_mcp` 1, and Kremio's own "off beside FAC" rule never ran because every field was
     already stored.
   - Inert without Kremio: frappe takes doc_events from `doc_events.get(doc.doctype)`, and no
     document of that DocType exists here.
2. **Request guard** (`before_request`). A 404 for any request that would run a whitelisted
   function under `kremio_connect.mcp`: `/api/method/<m>`, `/api/v1/method/<m>`,
   `/api/v2/method/<m>` and `/api/v2/method/<doctype>/<m>`, and `cmd` or `query` in the query
   string or body. Frappe v16 dispatches `cmd` before it looks at the path, and search_link
   calls a `query` by name. Names are matched after percent-decoding, NFKC and case-folding.
   `kremio_connect.mcpx` passes. This layer matters because `frappe.db.set_single_value` skips
   validate, and Kremio reads a switch with no stored row as on.
   - **Deliberately not refused:** `frappe.integrations.oauth2.register_client`, which Kremio
     overrides to its `mcp.oauth_compat.register_client`. That is OAuth client registration, not
     the MCP server, and `oauth_registration.guard_registration` still judges it.

**Kill switch.** Site config `allow_kremio_mcp`, when truthy, lifts both layers:
`bench --site <site> set-config -p allow_kremio_mcp 1`. The strings `"0"`, `"false"`, `"no"`,
`"off"` and `""` count as off, so a value stored without `-p` cannot lift it by accident. Turning
Kremio's MCP on still needs the operations manager's decision; the key only stops this app from
refusing.

## Tests

`tests/test_kremio_time_clock.py` is bench-free, with its own `frappe` stub and a fake
`kremio_connect`, and runs in its own CI step. `tests/test_kremio_assistant.py` is bench-free (pytest), with
its own `frappe` stub, a fake `kremio_connect` and a fake Triton, in its own CI step. `tests/test_kremio_mcp_guard.py` is bench-free too,
with its own `frappe` stub and no `kremio_connect` at all, in its own CI step.
