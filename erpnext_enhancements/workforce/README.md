# `workforce/` — time tracking and the Time Kiosk

Field-crew time capture: the **Time Kiosk** PWA, the clock-in sessions behind it, the
location timeline, and — since v1.480.0 — what happens to a session after it closes:
tracking health, auto-close, corrections, labour costing, the overtime split and the
supervisor digest. The doctypes moved here out of `enhancements_core` in v1.38.0
(`move_time_tracking_to_workforce`, `move_job_interval_to_workforce`).

The kiosk **PWA shell** lives in [`../www/`](../www/README.md); the backend endpoints are
`api/time_kiosk.py`. This module holds the desk pages, the data model and the mechanisms.

> **HTTPS is required.** Geolocation, service workers, and PWA install only work over HTTPS
> (`localhost` is exempt). A kiosk that "won't clock in" on a plain-HTTP host is working as
> designed.

## Contents

| Path | Purpose |
|---|---|
| `page/time_kiosk/` | The desk-side Time Kiosk page (a redirect to `/kiosk`) |
| `../workspace_sidebar/time_kiosk.json` + `../patches/seed_time_kiosk_desktop_icon.py` | The **Time Kiosk** tile on the Desk home grid (v1.482.0): an External-link `Desktop Icon` straight to `/kiosk`, and the one-item sidebar without which `get_desktop_icons` would silently drop it |
| `page/location_timeline/` | Per-employee location timeline view (trail + live) |
| `page/time_edit_approvals/` | **Time Edit Approvals** (v1.833.0): the hand edits to time waiting for the session user's decision, as stacked cards with Approve / Send Back. See *Editing time* |
| `doctype/job_interval/` | One clock-in **session** (+ `job_interval.js`: health indicator, View on Timeline, Refresh Tracking Health) |
| `doctype/job_interval_photo/` | Child table — one captured job photo |
| `doctype/employee_pay_rate/` | Child table on Employee (permlevel 1) — one effective-dated pay rate |
| `doctype/time_correction_request/` | A technician's ask to change a session; Approve / Decline on the form |
| `doctype/time_kiosk_log/` | Raw kiosk event log — every location fix |
| `doctype/time_kiosk_settings/` | Single — kiosk configuration. Its `on_update` writes a Tracking Setting Change row when Enable Tracking or the notice version changes (v1.912.0) |
| `doctype/tracking_setting_change/` | **Tracking Setting Change** (v1.912.0): when Enable Tracking or the location notice's version changed, with the values before and after. Written only by the settings save; read-only on the Desk. Read by `time_clock.tracking_spans`. See *Kremio's time clock* |
| `doctype/time_clock_consent/` | **Time Clock Consent** (v1.912.0): one row each time a person accepts or declines the location notice in the Kremio app, with the notice version and the device. Written only by `time_clock.record_consent`; read-only on the Desk. See *Kremio's time clock* |
| `permissions.py` | Row scoping for Job Interval and Time Correction Request (hooks.py) |
| `tracking_health.py` | **Frappe-free** trail scoring: coverage, gaps, stops, distance, dwell |
| `overtime.py` | **Frappe-free** weekly regular / overtime split |
| `costing.py` | Pay rate → interval cost → Activity Cost |
| `sites.py` | Where a project's site is; Google geocoding of project addresses. `geocode_text` (v1.578.0) is the app's one server-side geocoder, also used by the Project Planner's routing: it never raises or logs, and reports a failure only as Google's status or an exception class name, because a `requests` error contains the request URL and the key with it |
| `corrections.py` | Reviewing a Time Correction Request: apply, re-sync, email |
| `time_edits.py` | Approval of hand edits (v1.833.0): marks an interval `Waiting` when its own employee changes its times or enters it by hand, tells the approver, `get_waiting_edits` (GET, the approvals page) and `approve_time_edit` / `send_back_time_edit` (POST) for the employee's `reports_to` supervisor, an HR Manager or a System Manager who is neither that employee nor the editor. Sending back a late Kremio clock-out that replaced the auto-close's end puts that end back (v1.913.0). See *Editing time* |
| `sweeper.py` | Hourly auto-close of forgotten clock-outs. Keeps the guessed end in `auto_close_end` too (v1.913.0), which a late clock-out from the Kremio app may replace. See *Sweeper* |
| `kremio_sign_out.py` | **Signed out of Kremio while clocked in** (v1.920.0): flags the person's Open or Paused intervals (`kremio_signed_out`) and emails them and their supervisor when their Kremio sign-in ends and no other live one remains. Never ends an interval. See *Signed out of Kremio while clocked in* |
| `digest.py` | The 06:45 supervisor digest |
| `photo_gate.py` | The job-photo capture gate (WP-2) |
| `kiosk_offline.py` | The Time Kiosk offline marker (v1.753.2): the `ee_kiosk_key` cookie that says whose kept kiosk a shared phone may show and replay offline, its `on_login`/`on_logout` hooks, the `X-Kiosk-Key` echo on kiosk answers, and the check that refuses another person's queued location points. See `../www/README.md` (`kiosk-sw.js`) |
| `time_clock.py` | **Kremio's time clock** (v1.912.0): the rules behind `kremio_actions/time_clock.SapphireTimeClock`, as plain functions with no Kremio import. Every clock event goes through the kiosk's own `api.time_kiosk._log_time`. See *Kremio's time clock* |
| `client_time.py` | A browser timestamp onto the site's clock — naive, site-local, offset converted not stripped (v1.526.1) |
| `photo_routing.py` | Photo fan-out onto Project/Task + Drive hand-off (WP-3) |
| `kiosk_files.py` | The kiosk's uploaded files (v1.753.1): `why_not_movable`, the rule both kiosk privacy flips and the cleanup patch apply (making a File private moves every row sharing its bytes, so it may only happen when every such row is the uploader's own Job Interval / Project / Task row at the same URL; never a website asset frappe reused the URL of), and `link_stuck_photo_rows`, which links the Pending photo rows a cached kiosk page registers by display name and routes them. Safe to re-run: `bench --site <site> execute erpnext_enhancements.workforce.kiosk_files.link_stuck_photo_rows` |
| `payroll_export.py` | Per-employee figures for a semi-monthly payroll period, read from the records (WP-8): Regular/Overtime, PTO, holiday hours, S/H, stipend, who is on the file. Also the internal workbook (Internal Costing + Waiting for Approval). Writes nothing. See *Payroll hours export* |
| `payroll_timesheet.py` | **The payroll company's employer timesheet CSV** (v1.922.0), frappe-free: the byte layout, period and pay-date rules, interval rounding, PTO and holiday hours, and the refusals. `tests/test_payroll_timesheet_csv.py` pins it byte for byte |
| `doctype/payroll_hours_period/` | **Payroll Hours Period** (v1.922.0): one per period. Fills its lines from `payroll_export`, keeps typed corrections across a refresh, lists what to fix, and downloads the CSV (POST `export_csv`, stamped and reasoned) |
| `doctype/payroll_hours_line/` | Its child: one employee's row of the file |
| `doctype/payroll_export_settings/` | **Payroll Export Settings** (Single, v1.922.0): the firm's name and codes (never in this repository), rounding, salaried hours, paid PTO types, paid holiday list |
| `report/job_photo_compliance/` | Which closed jobs have photos, and which do not |
| `report/job_photo_library/` | Marketing-facing browse view over field photography |
| `report/payroll_hours_export/` | Read-only Desk view of the period's figures; opens the Payroll Hours Period and downloads the internal workbook |
| `report/labor_cost_analysis/` | Hours and burdened labour cost from the stamped Job Interval fields, grouped by project / employee / position / activity type, with the project's labour budget beside its actual |

## `Job Interval` is the core record

One Time Kiosk clock-in session for an Employee against a Project/Task: `start_time` →
`end_time` with a status of Open / Paused / Completed, plus accumulated
`total_paused_seconds` and `last_pause_time` for pause/resume, a `sync_status` /
`sync_attempts` block for QuickBooks Time sync, and the location the session started at.

Since v1.480.0 it also carries: the clock-in and clock-out **anchor** fixes and the
resolved **site** (with the geofence radius in force and the off-site verdicts); a
**tracking health** block; the **position** the employee held when it started; an
**auto-close** block; a **corrections** block; and a permlevel-1 **pay & cost** block.

Two things follow from that shape:

- **Elapsed time is derived, not stored.** It is the span minus `total_paused_seconds`.
  Persisting a duration alongside the timestamps creates two sources of truth that disagree
  the first time someone edits one. The same rule keeps worked hours off the pay block:
  `labor_cost` is recomputed by `validate` on every save that has an `end_time`.
- **`sync_attempts` is a retry budget**, not a diagnostic. It exists so a permanently failing
  sync stops rather than retrying forever.

### Who sees which rows

Job Interval grants `read` to the `Employee` role, which every staff account holds, and a
DocPerm is doctype-wide — so `permissions.py` scopes it (hooks.py,
`permission_query_conditions` + `has_permission`): System Manager, HR Manager, Accounts
Manager and Projects Manager see everything; everyone else sees rows where `employee` is
their own session Employee. The pay block is a second gate: permlevel 1, readable by System
Manager, HR Manager (both write) and Accounts Manager (read) only.

## Consolidation

The kiosk records fine-grained sessions; payroll wants consolidated hours. The consolidation
algorithm lives in the repo-root `sync_time_kiosk.py` and has its own bench-free suite —
the first thing CI runs:

```bash
python -m unittest test_sync_time_kiosk.py -v
```

## Related

- **WI-021** — Time Kiosk rollout
- **WI-017** — payroll hours export
- **WI-016** — Activity Cost / labour costing (superseded in part, see *Pay rates and costing*)
- `quickbooks_time/` — the QuickBooks Time integration these sessions sync to

## Location Timeline (v1.480.0)

`page/location_timeline/` is the manager's map — System Manager, HR Manager and Projects
Manager; the page JSON's roles equal `api.time_kiosk.TIMELINE_MANAGER_ROLES`, and
`tests/test_location_timeline_page.py` fails the build if they drift apart, because a page
whose roles are wider than its endpoint's gate shows a permission error to exactly its
intended reader.

**Trail** replays one employee's date range from `get_location_history`: a polyline per Job
Interval, In / Out anchor markers, hollow points for `Low Accuracy` fixes, dashed red segments
across tracking gaps, labelled stop circles ("18 min at <site>"), site geofence circles from
`site.radius_m`, an accuracy-ring toggle, and a playback scrubber (1× / 4× / 16×; at 1× a
minute of the day passes per second) with a moving marker. The side panel shows day totals,
one card per interval (health pill, off-site / auto-closed / corrected badges, stats; click
to zoom) and Export CSV / GPX, which open `export_location_history` with the on-screen
filters. **Live** polls `get_live_positions` every 30 s only while the tab is visible and this
page is on screen (it stops on `visibilitychange` and on the desk's `hide`); each open interval
is a marker with a stale badge, and clicking a row opens today's trail for that person.

The basemap is **Google Maps** (v1.482.0); Leaflet was removed outright, with no fallback
renderer. Light and dark come from `EEGoogleMaps.mapOptions()` -- a cloud **Map ID** from
`Travel Settings` when one is set, a legacy `styles` array when it is not -- still driven by a
`MutationObserver` on `<html data-theme>`, since the desk always stamps one. Note the platform
constraint the code comments: a `mapId` fixes the style at construction, so a theme flip cannot
be a `setOptions` call.

Three primitives did not port one-for-one and the differences are load-bearing:
`L.circleMarker` takes a **pixel** radius while `google.maps.Circle` takes **metres**, so the
individual fixes are scaled symbols rather than circles that would swell with zoom; there is no
`dashArray`, so the red gap segments are a transparent polyline carrying a repeating symbol;
and there is no canvas renderer, so the fixes go through one `google.maps.Data` layer with a
single styler instead of thousands of Marker objects -- which is the reason Leaflet's canvas
renderer was there in the first place.

The stylesheet is the page's own `location_timeline.css`, which Frappe's page loader sends with
the page, on the app's `--sf-*` tokens (v1.652.0; it used to be `public/css/workforce/`, pulled
in by `frappe.require`). Page CSS stays in `<head>` for the session, so every selector starts
with an `lt-` class; `tests/test_s3_page_css.py` holds it to that and to the tokens. Opened pre-filled via `frappe.route_options {employee, from_date, to_date}` from the
Job Interval form's **View on Timeline** button and the Employee form's **Location Timeline**
button.

**The mode is in the route**, so the browser's Back and Forward move between Trail and Live.
Trail is the bare route, which every way in opens, and Live is
`/desk/location-timeline/live`. A tap on a mode is an entry, and so is a tap on a Live row, so
Back from that person's trail returns to the Live list. Frappe v16's router owns `popstate` on
the Desk, so modes switched in place had no entries and Back left the page. The tap sets the
mode as well as routing, and the router's show then finds it set: `setMode` returns early on
the mode it is in, so the show cannot redraw the previous trail over one that is loading.
`onShow` reads the route only once `init()` has settled, so a Back pressed while the map was
still loading is not lost. A reload keeps Live.

**The trail is in the address too** (v1.662.0):
`/desk/location-timeline?employee=…&from_date=YYYY-MM-DD&to_date=YYYY-MM-DD`, and the bare address
is no one's trail. Each trail the manager picks (a person, a date, Load) is an entry, so Back
returns to the one before and a reload or a pasted link opens the same trail. Before v16.50 the
router pushes a `set_route`'s path without its query, so the page writes the address itself
(`writeAddress`: `pushState` for a picked trail, `replaceState` to correct the entry on screen)
and reads it back only through `frappe.route_options`, where the router copies the query on every
route change. A Live row routes with the trail in its options, and the Trail button carries the
trail in the pickers, so Back and Forward onto a trail already drawn reload nothing. A date that is
not a real calendar day is today.

One thing worth knowing about the "not permitted" state: a `PermissionError` arrives as HTTP
403, and frappe's handler calls the error callback with **no argument**, so `frappe.xcall`
rejects with `undefined`. The page reads the status off the jqXHR that `frappe.call` returns
instead, which is the only way that state ever renders.

## Site coordinates (v1.480.0)

`sites.py` answers "where is this project's site?" from three places, in a fixed order:
the project's **Sapphire Maintenance Profile** (a tech pinned it) → the linked **Address**'s
`custom_latitude/longitude` (the Primary Address, else the Customer / Lead Address: the first of
the two the Project names, never the billing office's pin over the job site's own point) → the
Project's own `custom_site_latitude/longitude`
(`Geocoded` by the app, or `Manual`) → nothing. `radius_m` is `ERPNext Enhancements
Settings.geofence_radius_m`; 0 disables the geofence and nothing is ever flagged off-site.
`site_coordinates_bulk` does it for every active project in three queries and feeds
`get_kiosk_options`, so the picker can sort nearest-first and warn before an off-site
clock-in.

On 2026-09-17 almost nothing could answer the question (0 of 16 profiles with coordinates,
0 active projects linking an Address, 11 of 1,024 Addresses geocoded), so the module also
**geocodes** a project's address text through the Google Geocoding REST API with `requests` — no SDK, per ADR 0004 — into the new
Project fields, source `Geocoded`. Three drivers: Project `on_update` enqueues a geocode when
the address changed or coordinates are missing (a `Manual` pin is never overwritten); the
`backfill_project_site_coordinates` patch enqueues a bounded batch once; and
`backfill_missing_site_coordinates` runs daily to re-drive whatever is still missing, because
**a deploy `FLUSHDB`s the queue and destroys enqueued jobs**. `geocode_project` is
idempotent and never raises. Note the key (`Travel Settings.google_maps_api_key`) is
described there as a browser key restricted by HTTP referrer; if the console restricts it,
server-side calls return `REQUEST_DENIED`, which is logged once per project and otherwise
harmless — a project without coordinates simply gets no off-site check.

**Which address (v1.883.0).** `project_address_text` reads `PROJECT_ADDRESS_FIELDS` in order:
the typed `custom_project_address`, then ERPNext's **Primary Address** link (`primary_address`),
then the older Customer / Lead Address link; a linked Address as its `custom_full_address`, else
its lines joined. The save hook's change key, the geocode's own read and the daily backfill's
candidate filter all use the same three fields, and so do the calendar-sync readers that call
`project_address_text` and the planners' route view (`routing._project_addresses`, which imports
the tuple). Until v1.883.0 only the typed field and the older link were read, and a
Project made from an Opportunity holds neither (`crm_enhancements/project_copy.py` copies the
deal's site into `primary_address`): on production on 2026-12-08, 0 of the 52 made since
2026-06-01 had a site point. The first daily backfill after the deploy picks up the active ones
(15 that day) within its 200-a-run bound; inactive ones geocode on their next save.

**An edited Address, and an address Google cannot place (v1.886.0).** The save hook keys a linked
site on the Address's *name*, so putting a wrong street right on the Address record itself never
reached the Project, which kept the point of the old text and went on judging clock-ins at the
real site against it. Address `on_update` (`on_address_update`) now queues
`geocode_project(force=True)` for each active Project that links the Address by either link,
unless a typed address or a `Manual` point decides that Project's site, and only when the text
the geocoder would send changed (at most 50 per save). The daily backfill re-drives it with a
second pass, after the Projects with no point: every `Geocoded` point whose site text no longer
matches `custom_site_geocoded_from`. And a `ZERO_RESULTS` (or a result with no usable point) is
recorded: the text goes into `custom_site_geocoded_from` with a blank source, and the point,
which answered the old text, is cleared. The text is not sent again until it changes, where it
used to cost a Google call and an Error Log on every save. A refused key or a timeout is not
recorded, so it is retried and a key fixed in the console takes effect. A site Google cannot
place needs a `Manual` point.

## Tracking health (v1.480.0)

`tracking_health.py` is pure Python — no `frappe` — so `tests/test_workforce_tracking_health.py`
pins it without a stub. The kiosk records a fix at least every `heartbeat_seconds` while
clocked in, so a silence longer than `tracking_gap_minutes` (Settings, 15) is a **gap**: the
phone stopped reporting and the trail for that stretch is unknown, not stationary. The whole
silent stretch counts, including a leading one (phone woke up an hour in) and a trailing
one. A **pause** (a break) is neither: nothing records a fix on a break, so its minutes are
left out and each working stretch is searched for gaps on its own (`active_spans`, from the
interval's `pause_log`, v1.930.1). **Coverage** is the working time minus its gaps; **health** is `Off` (tracking disabled
site-wide), `None` (no fixes), `Good` (≥ 90 %) or `Gaps`. Also here: `detect_stops` (a run
of fixes within 40 m of its own centroid for ≥ 5 min — the centroid is re-checked against
every member so a run cannot creep across a car park), `path_distance_m`, `dwell_minutes`
(only fix pairs *both* inside the site radius) and `travel_minutes`.

`api.time_kiosk._stamp_tracking_health` scores an interval at close (Stop / Switch /
auto-close / approved correction) from its `Success`, `Offline Sync` and `Low Accuracy` fixes
and stores the result on the row; `log_geolocation_batch` keeps `fix_count` / `last_fix_at`
live on an open interval in one `UPDATE` (no `modified` bump, no save racing the clock
actions). **Refresh Tracking Health** on the form recomputes on demand, for a catch-up batch
that arrived after close. `Low Accuracy` rows (fixes worse than `min_accuracy_m`, kept when
`keep_low_accuracy_fixes` is on) count toward coverage — they prove the phone was reporting —
but are excluded from distance and stop detection, where a 300 m fix would invent movement.

**Which statuses count (v1.907.0).** Two tuples in `api/time_kiosk.py` decide it, and every
reader uses them rather than a list of its own: `TRACKED_STATUSES` (`Success`, `Offline Sync`,
`Low Accuracy`) is what coverage, the trail, the map, the live position and `fix_count` read;
`PRECISE_STATUSES` (`Success`, `Offline Sync`) is what distance, stops and the GPX export read.
`Offline Sync` is a fix the phone took in a dead zone and sent later, with its original
timestamp, so it is as good a position as a `Success` one — it was being stored and then
ignored by every reader, which made a technician who worked in a basement look like a gap in
the day. The sweeper's last-fix lookup (`sweeper._latest_fix`) imports the same tuple, so an
auto-close lands on the last fix carrying any of those three tags. An offline point with a poor accuracy or
impossible coordinates is held to the same checks as a live one at ingest.

**Retries are idempotent (v1.907.0).** `Time Kiosk Log.client_id` is a unique, read-only
`Data` field. The phone mints a UUID per point when it buffers it and resends the same one on
every retry; `log_geolocation_batch` looks the batch's ids up in one query, skips the ones it
holds and returns them in `accepted` (the phone's queue deletes what is accepted, so a
duplicate that was refused would be resent forever). The response keeps its shape and adds
`inserted`, `duplicates` and `relabeled`. A point with no id, a blank one or one that is not a
plausible id (`_storable_client_id`) is stored with **NULL** — never `''`: a unique index
accepts any number of NULLs but only one empty string, so the second id-less point on the
site would otherwise be refused. The index is global, not per employee, which is why the ids
must be UUIDs. Rows from before the field existed stay NULL and are never deduplicated; a
one-off clean-up of those is a data deletion and is done on its own.

**Fix sources.** `fix_source` is `Watch`, `Heartbeat`, `Catch-up`, `Anchor` or `Background`
(a native shell's OS-delivered fix, WI-076). Matching ignores case and padding. A value the
server does not know is still stored as `Watch`, but the response's `relabeled` counts it, so
a new client that talks past the server is visible instead of silently mislabelled.

## Pay rates and costing (v1.480.0)

**WI-016 chose costing-rate-only**: keep pay out of ERPNext, give each employee an Activity
Cost row with a typed-in costing rate, and let Timesheets cost from that. **The operations manager reversed that
on 2026-09-17.** Pay now lives on the Employee as effective-dated `Employee Pay Rate` rows
(`custom_pay_rates`, a fixture Custom Field at **permlevel 1** — HR Manager, Accounts Manager,
System Manager; `patches/seed_employee_pay_visibility` grants the read), and everything
downstream is *derived* by `costing.py`:

- `rate_for(employee, on_date)` — the row with the latest `effective_from` on or before the
  day; a Salaried row is costed at `annual_salary / 2080`; a blank burden takes
  `Time Kiosk Settings.default_burden_pct` (an explicit 0 does not); `burdened_rate =
  pay_rate × (1 + burden / 100)`.
- `stamp_position` / `stamp_cost` — at Start the interval gets the position and the rate;
  `labor_cost = worked hours × burdened rate` is written by the interval's own `validate`
  whenever `end_time` is set, so an approved correction keeps it honest. No rate → the block
  stays blank, so a missing rate reads as missing rather than as zero cost.
- The Timesheet Detail line the interval syncs to gets `costing_rate` / `costing_amount` from
  the burdened rate, because ERPNext's `TimesheetDetail.update_cost` keeps a non-zero
  costing rate and, for a line with no activity type, computes nothing at all. It also gets
  `custom_job_interval` (fixture) so a correction can find the line again. `Project Budget
  Category` "Labor" already sums `costing_amount` of submitted Timesheets.
- `sync_activity_costs` upserts `Activity Cost` per (employee, Activity Type) with
  `costing_rate = burdened rate as of today` — new rows with `billing_rate 0`, an existing
  `billing_rate` never touched — so anything that still costs from Activity Cost (a Timesheet
  typed by hand) agrees with the kiosk. Triggers: Employee `on_update` when the rates changed
  (compared against `get_doc_before_save()`), Activity Type `after_insert`, and a daily
  `sync_all_activity_costs` for future-dated rows. Every write is `ignore_permissions`, every
  failure is logged and swallowed: **a costing table must never block an Employee save.**
  Since v1.542.0 `Activity Cost.costing_rate` sits at **permlevel 1** (a Property Setter
  fixture, deliberately not a Custom DocPerm, which would replace the doctype's standard
  permissions wholesale), `billing_rate` stays at permlevel 0 so T&M billing is still configured
  natively, and ERPNext's whitelisted `get_activity_cost` is overridden over HTTP by
  `api/activity_cost.get_activity_cost`, which zeroes `costing_rate` for anyone outside the
  pay audience while `TimesheetDetail.update_cost` keeps calling ERPNext's own function
  server-side. The raw pay-rate child fields (`Employee Pay Rate`) are at permlevel 1 as well.
  Two places frappe itself skips the permlevel are covered by `fieldlevel_read.py`: a form's
  version history, which matters here because Employee and Job Interval both track changes (a
  pay-rate row or a stamped `labor_cost` lands in a Version whole), and the document a write
  call sends back. Its `before_request` seal also takes frappe's own copies of the wrapped
  functions off the whitelist, so no module that imports one can serve it unscrubbed.

`validate_employee_pay_rates` (Employee `validate`) checks each row has the amount its type
needs, no two rows share an effective date, sorts them and fills `hourly_equivalent`. It reads
the table through `getattr(doc, "custom_pay_rates", None)` because the hook fires during
ERPNext's own test bootstrap before the custom field exists.

### Labor Cost Analysis report

`report/labor_cost_analysis/` is the reading surface for the stamps above: hours (net of
pauses, credited whole to the day the interval starts — the same rule as the payroll
workbook, so the two agree on any period), burdened labour cost, straight-time pay and an
average burdened rate, grouped by **Project**, **Employee**, **Position**, **Activity Type**
or **Project and Employee**. Three things it does on purpose. **It reads the stamped
`labor_cost`, never a live rate** — re-pricing history from today's rate would move every past
number on the day of a pay review. **Unrated intervals are counted, not hidden**: an interval
closed before the employee had a pay-rate row carries no cost, and the `Unrated` column says
how many rows are understating the job. **Budget appears only when grouped by Project**, from
the budget line whose category declares Timesheets as its actual source — the budget model's
own definition of labour, rather than the label "Labor" that somebody can rename. Roles are
the three that read Job Interval at **permlevel 1** — ADR 0013's pay audience, System Manager,
HR Manager and Accounts Manager — and nobody else. Projects Manager reads Job Interval but not
its pay block, and the report's raw SQL applies no permlevel, so its role list is the only
gate on the rates it prints; Projects Manager was dropped in v1.542.0 and keeps the project
Labor actuals through the Project Budget. A Report JSON imports only when its `modified` is
newer than the site row, so the narrowing ships with a bumped stamp **and**
`patches/reload_labor_cost_analysis_report`. `tests/test_workforce_report_labor_cost.py` pins
the set (a subset of both the permlevel-0 and the permlevel-1 readers), the grouping list
against the JS Select, and that every money column is Currency.

## Overtime (v1.480.0)

`overtime.py` is frappe-free (`tests/test_workforce_overtime.py`). Utah has no daily rule:
hours past `overtime_weekly_hours` (40) in a fixed workweek starting on
`overtime_week_start` (Sunday) are overtime, the interval that crosses the line is split at
it, and hours worked earlier in the same workweek — even before the pay period began — push
the threshold. An interval is credited whole to the day it *starts*, as
`payroll_export.worked_hours` always has.

`payroll_export.py` puts the split in the payroll file's `Reg` and `OT` hours. Overtime is
hours, never pay: the premium stays the firm's arithmetic. Salaried rows have a flat period
figure and no overtime. The internal workbook has a sheet, **Internal Costing** (Emp Num, Employee, Position, Tier, Pay Type, Hourly Rate,
Regular, OT, Straight-time Gross = (reg + ot) × rate with no premium math, Burden %, Burdened
Labor Cost), whose first row says it is not part of the submission. It is built with
`openpyxl` because v16's `frappe.utils.xlsxutils.make_xlsx` writes one sheet through
`xlsxwriter`. The desk report `Payroll Hours Export` shows Regular and Overtime hours; the
internal workbook's download is gated on `_may_export` (System Manager / HR Manager / Accounts Manager),
which is also the set that can read pay.

## Editing time (v1.487.0)

There are two routes to a wrong day, and which one you get depends on whether the day is
still the employee's own.

**Direct, from the kiosk, until the day is submitted.** `api.time_kiosk.add_manual_interval`
adds time that was never clocked and `update_interval_times` moves an existing interval's
start and/or end. Both write immediately, because the accountant's submit is the lock the
business chose: a day is editable until it is accepted, and locked afterwards unless it is
reopened as a draft. Your own intervals need no role; writing time for **another** employee
needs `approval.APPROVER_ROLES` (`_assert_may_edit_time_for`), which is deliberately not
`TIMELINE_MANAGER_ROLES` — reusing that set would mean letting a supervisor fix a timesheet
also hands them everyone's GPS trail.

**Hand edits wait for approval before they count (v1.833.0).** When
an employee moves the start or end of their own interval (to the minute; a change of activity
alone moves no hours), adds one by hand, or starts one backdated, `time_edits.record_edit`
marks it `edit_approval = Waiting` with `edited_by`, `edited_on` and, for a change, the times
before it (`edit_previous_start` / `edit_previous_end`, kept once per waiting spell). The same
happens when somebody who may edit another person's time but may not approve that person's
edits does it, a Projects Manager included.

**Who approves (the operations manager, 2026-11-19)** is `time_edits.may_approve`: the user of the employee
named in the employee's `reports_to`, or anyone holding HR Manager or System Manager. Nothing
else. It is deliberately its own rule and not the Time Correction Request gate
(`permissions.can_review`, whose `TCR_MANAGER_ROLES` include Projects Manager and which is
unchanged): Projects Manager is not an approver of hand edits. An employee with no
`reports_to`, or whose supervisor has no enabled user, is decided by HR Manager or System
Manager. An approver's edit to someone else's interval needs no approval, and settles a
waiting one as approved; an approver's edit to their own time still waits. Whoever decides is
never the employee or the person who made the edit (`may_decide`).

Who approves is read from two fields: `Employee.reports_to` names the supervisor, and
`Employee.user_id` links each employee to a login. Anyone with write access to Employee can
change either one, and in ERPNext that includes the HR User role, so the approval is only as
sound as those two fields. Changes to them are worth watching; Employee tracks changes, so each
one is in the record's version history.

A waiting interval is left out of every total in `payroll_export` and listed on the internal
workbook's **Waiting for Approval** sheet and in the Payroll Hours Period's review, and `sync_interval_to_timesheet` writes no Timesheet line for it
(`sync_status = Held - Not Approved`), so it is not submitted with the day and does not reach
a project's Labor actuals.

**The approver is told** when an interval starts waiting (from blank, Approved or Sent Back),
once per waiting spell: `record_edit` sets `flags.edit_wait_started`, and
`JobInterval.on_update` calls `notify_wait_started` after the save, which covers all three
kiosk endpoints (their `save` / `insert` run `on_update`) and the Desk form. Nothing is sent
from `validate`, so a refused save tells nobody. The notice goes to the `reports_to` user when
that is an enabled login, otherwise to every enabled HR Manager, and when that leaves nobody
(v1.833.0), to every enabled System Manager; never to the employee or the editor: a bell entry of type *Alert* (which Frappe never emails) linking to the approvals page,
and one email through `email_style` with who, which day, the project, what changed, the reason
given and who edited it. It never raises; a failure goes to the Error Log and the edit stands.

**Deciding.** The **Time Edit Approvals** page (`/desk/time-edit-approvals`, roles Employee,
HR Manager and System Manager so any supervisor can open it) lists, as stacked cards that work
on a phone, the entries the session user may decide: their direct reports' for a supervisor,
everyone's for an HR Manager or System Manager. Its one read, `get_waiting_edits` (GET), picks
the rows on the server by the same `may_decide` rule and returns only what the page shows, so a
supervisor needs no read permission on Job Interval and the page sends no list of employees.
The **Job Interval form** keeps *Edit Approval* → **Approve Edit** / **Send Back** for a reader
`onload` says may decide. Both call `approve_time_edit`, which records who and when and
re-syncs the line, and `send_back_time_edit`, which records who and when (with an optional
note), restores nothing, keeps the interval out and emails the employee, whose My Day row then
reads *Sent back*. Editing it again puts it back to Waiting and tells the approver again.

**One edit is undone when it is sent back (v1.913.0):** a clock-out from the Kremio app that
replaced the auto-close's guessed end (*Kremio's time clock*). The interval counted with that end
before the app's clock-out arrived, so `send_back_time_edit` puts it back
(`time_edits.is_auto_close_replacement`, `_keep_auto_close_end`): the end returns to
`auto_close_end`, the app's end anchor is cleared, tracking health is scored again, and the
interval is **Approved**, so it counts as it did. The review note starts "The app's clock-out was
not approved", and the employee is emailed that the guessed end stays. It applies only while the
edit is exactly that one: Waiting, the end still the app's clock-out, the end before it the
guessed end and the start unchanged. Anything edited while it waited makes it an ordinary edit,
sent back as any other. Approving it is an ordinary approval.
Intervals that existed before the field read blank, which counts, as before: nothing in history
is marked.

The **Job Interval form follows the same rule.** Projects Manager, HR Manager and System
Manager can write an interval on the Desk form and through the REST resource (so a Projects
Manager's change to another person's interval there waits too), so
`JobInterval.validate` calls `time_edits.guard_direct_save` on every save that did not come
from this app's own code (those save with `ignore_permissions`). A change there to the
employee, start, end or paused time (what `payroll_export` pays from) is a hand edit and waits
on the same terms; an interval entered there for oneself waits; and the *Edit Approval* fields
keep their stored values whatever the save sent. When such a save changes whether the interval
is held, `on_update` re-syncs its Timesheet line.

`add_manual_interval` has two shapes and the difference is load-bearing. **With** an
`end_time` it is a finished block, and can land on any unlocked day. **Without** one it is an
open session that began earlier *today* — and an interval with no end is still running, so
`overlap.py` (correctly) treats it as extending forever. That is why backdating an open start
onto a day that already holds later work is refused: both facts cannot be true. The answer is
not to weaken the overlap rule but to enter what actually happened, a block with both ends.
`start_backdated` is a thin delegate for the open shape, kept because the name is dialled
elsewhere.

Neither endpoint re-implements the overlap check or the submitted-day lock.
`JobInterval.validate` runs both on **every** save, so the kiosk, the sweeper, a correction
and the desk all get the same answer — a second copy here would be a second answer that can
drift. A manual entry is never anchored (no coordinates: nobody was standing there with a
phone), is stamped `manual_start` with its reason, resolves the photo gate through the
non-prompting `photo_gate.resolve`, and is **not** scored for tracking health — there is no
trail to score, and stamping one would file it beside the intervals whose tracking genuinely
failed. `update_interval_times` keeps `original_start_time` / `original_end_time` through the
same `corrections._record_originals` the reviewer path uses, writes the operator's words to
`time_edit_reason`, and raises `manual_start` only when the *start* moved.

## Corrections (v1.480.0)

**Reviewed, and the route once a day is locked or the change is somebody else's call.** A
technician files a `Time Correction Request` from the
kiosk's My Day view (`Adjust Times`, `Change Project`, `Missed Clock-Out`, or `Missed Entry`
for a session that never existed; the controller enforces which proposals each needs,
that the interval is theirs, and that a new request names the filer's own Employee unless
the filer may review that employee's requests), the supervisor is emailed, and a reviewer decides on the desk
form. Reviewers are HR Manager, Projects Manager, System Manager **or the employee's
`reports_to` user**, who need hold none of those roles (`permissions.can_review`; the
`has_permission` hook grants them read on the row). Since v1.833.0 a reviewer never decides a
request for their own hours or one they filed, whatever their roles
(`permissions.may_decide_request`): the review endpoints refuse it, the controller refuses a
status change to Approved or Declined saved on the form or through the REST resource, and the
form draws Approve / Decline only when `onload` says the user may decide. A manager may still
file a request for themself; somebody else decides it.

`corrections.approve_request` refuses when the interval's Timesheet line is on a
**submitted** Timesheet (cancel or amend it first — the message says so), records the
`original_*` values on the first correction only, applies the proposal (a Missed Entry
creates a Completed interval; a Missed Clock-Out closes the open one, stamping the photo
gate through `photo_gate.resolve`, which never prompts), saves (validate recomputes the cost),
recomputes tracking health, re-syncs the Timesheet line (`api.time_kiosk.resync_interval_timesheet`
removes the old Draft line — deleting the Timesheet when that was its only line — and adds it
again on the right day) and emails the technician. `decline_request` emails too. Statuses:
Requested → Approved / Declined, or **Canceled** (one *l*, house style) by the employee while
Requested.

## Sweeper (v1.480.0)

`sweeper.auto_close_stale_intervals` runs hourly. An interval still Open or Paused
`auto_close_after_hours` (14) after it started is closed with the most defensible end time:
the **pause time** if Paused, else the **latest location fix** if it is after the start, else
**start + the limit** — `decide_end_time` is a pure function (`tests/test_workforce_sweeper.py`)
that also refuses a fix from before the start or from a phone whose clock is in the future.
The row is flagged `auto_closed` with the rule that decided; the photo gate is stamped without
prompting (there is nobody to ask); health and cost are computed; the Timesheet line is
synced; the employee and their supervisor are emailed. Stamp-first, at-most-once, per-interval
try/except with a commit each, so one bad row cannot stop the sweep and a closed row is never
revisited. The technician's remedy is a Missed Clock-Out correction with the real time.

The guessed end is also kept in `auto_close_end` (v1.913.0). While `end_time` still equals it,
nobody has changed the end, and a late clock-out from the Kremio app may replace it, held for
approval (*Kremio's time clock*). The field has no default and no backfill: an interval
auto-closed before v1.913.0 has none, so it never qualifies.

## Signed out of Kremio while clocked in (v1.920.0)

When a person's Kremio sign-in on the site ends, Kremio Connect (0.13.0, feature `sign_in_ended`)
tells the provider at once. That covers a sign-out in the app, or an admin revoking or deleting the
sign-in in the desk. `kremio_sign_out.flag_open_intervals` then flags each of the person's Open or
Paused intervals.

**It never ends one.** It writes `kremio_signed_out`, `kremio_signed_out_at` and
`kremio_sign_out_note` with `db.set_value` and nothing else. The end is still the clock-out's, the
sweeper's or a manager's to set, and until someone sets it the sweeper closes the interval as above.

- **The row's `modified` is left alone,** so a clock-out that loaded the interval a moment before
  still saves.
- **A stale copy can't clear the flag.** `JobInterval.before_validate` puts a stored flag back,
  because nothing ever clears it. `before_validate` because v16 runs it even under
  `flags.ignore_validate`, which skips `before_save`.
- **Once per interval**, re-read under a row lock.
- **Another live Kremio sign-in: no flag, no email.** When Kremio Connect reports
  `signed_in_elsewhere` (another phone that used the app within the hour, never the same phone's
  own earlier tokens), the person can still clock out from it. The ending goes to the
  `kremio_sign_out` log file only, never `log_error`, whose rows are emailed as alerts. A lost or
  forgotten second phone leaves the interval to the auto-close.
- **The person and their `reports_to` are emailed**, through `sweeper.notify_recipients`, the same
  recipients as the auto-close.
- **Where the flag shows:** the digest, My Day (a "Signed out of Kremio" badge) and the form's
  banner. The digest lists a flag under the day the sign-in ended, not the day the interval
  started, so one set after that morning's digest went out reaches the next one, and each flag
  reaches one digest.
- **Until `bench migrate` adds the columns, nothing happens:** every reader checks `has_column`
  first.

## Supervisor digest (v1.480.0)

`digest.send_supervisor_digests`, cron `45 6 * * *`, gated by
`Time Kiosk Settings.send_supervisor_digest`. Every `reports_to` user gets their team; every
enabled HR Manager gets the company. Yesterday's hours per person (Completed, net of pauses),
auto-closed intervals, intervals whose Kremio sign-in ended yesterday while they were open
(v1.920.0, by the sign-out's day, whatever day they started), intervals with health
`Gaps`/`None`, off-site clock-ins, and the team's `Requested` correction requests, with links to
the Location Timeline and the request list. A recipient with none of these gets nothing — an
empty digest trains people to delete the digest.

## The job-photo capture gate (WP-2, v1.241.0)

Crews are expected to photograph every job; the time clock is where that is enforced,
because it is the one thing a technician always touches.

`Job Interval` carries a `photos` child table (`Job Interval Photo`), a server-set
`photo_status`, a `photo_skip_reason` and a `photos_pending_upload` roll-up. The gate lives
in `photo_gate.py` and runs inside `api.time_kiosk.log_time` for the two actions that END an
interval — **Switch** and **Stop**. Pause and Resume are deliberately not gated: pausing for
lunch is not the end of a job, and demanding a photo for it would train everybody to skip.

Configuration is the "Job Photo Capture" section of **Time Kiosk Settings**:
`require_job_photos` (off by default), `min_photos_per_interval`, `allow_photo_skip` and
`require_skip_reason`.

### The two decisions worth knowing

**A Pending upload counts as captured.** A photo row is written the instant the shutter
fires on the device, carrying only a device-minted `client_uid`; the bytes follow whenever
there is signal. So an interval closes cleanly with every photo still queued on the phone.
This is deliberate. A technician physically unable to leave a site because an upload is
failing would destroy trust in the system faster than any amount of missing data justifies.
Pending photos are recorded, reported on (`Job Photo Compliance`) and retried by the device.

That promise rests on the capture-time registration succeeding, and until v1.526.1 it never
did for a camera capture: the device sends `captured_on` as `toISOString()` (UTC, `…Z`), the
server kept it tz-aware, and MariaDB refused the offset — so the row was rolled back, the
upload (which only runs after a successful registration) never started, and the phone's own
count said "captured" while the server's said 0. With the gate on, that is a clock-out the
server refuses and the phone never offers a skip for. `client_time.py` now converts every
client stamp to the site's zone before it is stored. The device queue only replays the
**registration**, never the bytes, so a capture that failed this way comes back as a Pending
row with no image.

**Skipping is allowed by default.** Setting `allow_photo_skip = 0` turns the gate into a
hard block with no escape hatch — a genuine case (customer refused permission, camera
broken, nothing visible to photograph) then has no way through except phoning the office.
**That is a people decision, not an engineering one, and it is still open.** The default
ships permissive.

### Enforcement is server-side, and that phrase is load-bearing

The kiosk prompts in the browser too (`public/js/kiosk/`), but that prompt is a courtesy. A
field device is offline half the day and serving a cached bundle of unknown age;
client-side validation there is a suggestion. `log_time` re-reads Time Kiosk Settings on
every call and is what actually decides. The two closers with nobody to prompt — the sweeper
and an approved Missed Clock-Out — use `photo_gate.resolve`, which returns the verdict
`check` would have stamped without ever throwing.

### Turning it off

`require_job_photos` in Time Kiosk Settings. Off takes effect on the next call — no deploy,
no restart. Photos already captured are untouched.

## Photo routing (WP-3)

`photo_routing.route_job_photo` is enqueued (never inline — Drive is a third-party API and a
clock-out must not wait on it) when a photo's bytes land. It copies the File onto the
Project and Task, tags it (`job-photo`, `cust:<customer>`, `vs:<value stream>`,
`shot:<date>`) and — this is the part that reads oddly — **does not talk to Google Drive**.

`google_drive/drive_sync.py` already owns Drive upload end to end: `on_file_attached` fires
on every `File` `after_insert`, finds the folder id on the attached document, and enqueues
the upload. It is already idempotent (it bails the moment `custom_drive_file_id` is set) and
already handles quota and auth failures by logging a replayable payload and leaving the
local copy alone. Re-implementing that here would mean a second upload path with its own
idempotency bug. So this module's job is narrower: **make sure the File is attached to a
document that has a Drive folder.** Normally the Project. When the Project has no folder, or
its `custom_drive_folder_missing` flag is set, it falls back to the Customer.

## Payroll hours export (WP-8)

Each semi-monthly period's hours go to the payroll company as its **employer timesheet CSV**.
The person running payroll makes a **Payroll Hours Period** for the period (1st to 15th, or
16th to month end), checks it, types what ERPNext does not hold, and downloads the file.
Nothing sends it anywhere.

**The firm's identifiers are not in this repository.** The firm's name, firm code, employer
name and client code live in **Payroll Export Settings**, because the repository is public.
They ship blank, and the file is refused while any is blank. Until v1.922.0 they were
hard-coded in `payroll_export.py`, which wrote an XLSX in the firm's older layout; the firm now
takes a CSV with different columns.

### The file (`payroll_timesheet.py`)

Pinned byte for byte by `tests/test_payroll_timesheet_csv.py`, on synthetic data:

- CRLF after every line including the last, no byte-order mark.
- Rows 1 to 7: the firm and employer with their codes (codes quoted), the period as
  `M/D/YYYY to M/D/YYYY`, the pay schedule, a blank row, the pay date, a blank row.
- Rows 8 to 10: the column header in three rows (code, label, unit).
- One row per employee from row 11, sorted by last name: payroll number, `Last  First M.`
  (two spaces), `S` or `H`, then eleven values in the firm's order: Reg, OT, PTO, Hol (hours),
  Bonus, Comm, Reimb (amounts), AddlH (hours), HlthS, Svcs, PerDi (amounts). Hours have two
  decimals, amounts four, and a zero is written as nothing.
- A `Totals` row of `=Sum(D11:Dn)` formulas.
- The file name is `EmployerTimeSheet M-D-YYYY to M-D-YYYY.csv`.

The firm's import maps by position, so nothing may be reordered or renamed. A comma, quote or
line break in any text, or a name starting with `=`, `+`, `-` or `@`, is refused rather than
escaped: the firm's own file never quotes a name, and a spreadsheet runs a leading `=`.

### Where each figure comes from (`payroll_export.py`)

| Column | Source |
|---|---|
| Emp Num | Employee `employee_number` (the firm's number, not the ERPNext id) |
| Name | Employee last and first name, then **Middle Initial (payroll file)**, else Middle Name's first letter |
| S/H | Employee **Payroll Classification** |
| Reg, OT | Completed Job Intervals, net of pauses, each rounded as the settings say, split by the weekly overtime rule (*Overtime*). Salaried: the flat **Salaried Hours per Period** (86.67), no OT |
| PTO | Approved Time Off Requests of the paid types, weekdays that are not paid holidays, at **PTO Hours per Day** |
| Hol | The **Paid Holiday List**, weekdays inside the person's employment, for full-time hourly staff (or all hourly) |
| HlthS | Employee **Healthcare Stipend** |
| Bonus, Comm, AddlH, Svcs, PerDi | Typed on the period: ERPNext holds none of them |
| Reimb | Empty: reimbursements are paid through QuickBooks |

**Who is on the file:** everyone employed at any point in the period, plus anyone with hours
in it, less those with **Leave Off the Payroll File** ticked on their Employee record. Someone
with no payroll number still gets a line, and the file is refused until they have one: somebody
silently missing from a payroll file is the worst failure this module has.

**Overtime is hours, not pay.** `hrms` is not installed; there is no Salary Structure, and
nothing here multiplies an hour by a premium. The firm's CSV has no Qualified OT column.

### The period (`doctype/payroll_hours_period`)

- **Made:** lines are filled from the records. The pay date defaults to the period end plus
  **Pay Date: Days After Period End** (3), moved back off a weekend or paid holiday; it is
  editable.
- **Corrected:** typing over an hours or stipend figure ticks **Keep Typed Hours** on that line;
  the server ticks it on any save that changes one, so the API and a data import get the same.
  **Refresh from Records** then leaves the line's figures alone. It never touches the typed
  amounts, keeps hand-added lines, adds anyone new, and drops untyped lines for people no
  longer on the file.
- **Reviewed:** the form lists what blocks the file and what to check. Blocks: a blank setting,
  a missing payroll number, an entry still Open or Paused, an edit waiting for approval, someone
  employed with no line, a duplicate line. Checks: auto-closed entries, Kremio sign-out flags,
  edits sent back, people left off on purpose, a salaried join or leave mid-period, holiday
  hours withheld for want of an Employment Type, no clocked hours at all, a file that would now
  differ from the one downloaded. **Allow Export With Problems** in the settings lets a block
  through and the period's comment says so.
- **Downloaded:** `export_csv` is a POST, gated on `_may_export`. It stamps Exported, who,
  when, the count and a fingerprint of the file. Every later download asks why, and the reason
  is kept as a comment. From then on only a System Manager can delete the period. No role can
  share or email a period or the settings.

The **Payroll Hours Export** report shows the same figures read-only, with a button to the
period and the internal workbook (Internal Costing, Waiting for Approval).

> **The time clock is not in use yet.** As of 2026-12-15 production has 15 Job Intervals, all
> from 2026-09-18 to 2026-10-27. Until the clock is used for a whole period, hourly hours are
> typed on the period, and the review says so.

## Kremio's time clock (v1.912.0)

Kremio, Infinary's phone app for Frappe sites, has a Time Clock whose server half is Kremio
Connect. Kremio Connect owns the actions, the input checks, the exactly-once event log, the
event-time rules, the "points only while on the clock" filter and the rate limits. A site app
supplies a *provider* with the business rules and the storage. This app is the first one:
`kremio_actions/time_clock.SapphireTimeClock`, a thin adapter over `time_clock.py` (contract:
Kremio Connect's `docs/TIMECLOCK.md`, protocol "1"). **Kremio Connect is not installed on
Sapphire.** Until it is, none of this runs; see [`kremio_actions/README.md`](../kremio_actions/README.md).

Everything lands in the tables the kiosk already uses:

- **Clock events** (in, pause, resume, switch, out) go through the kiosk's own
  `api.time_kiosk._log_time` with the event's own time (`at`), so the one-open-interval rule, the
  site and off-site verdict, the photo gate, tracking health, the Timesheet sync, overlap and the
  submitted-day lock all hold exactly as at `/kiosk`. `opened_via` / `closed_via` read `Kremio`.
  Off-site is flagged and never refused, as at the kiosk. The event's own location (`anchor`) is
  stored as the kiosk stores it, whether or not the person accepted the notice or tracking is on
  (decision M). Only the trail between events needs both.
- **Late offline events** (decision D): one made offline more than 12 hours before it reached the
  site is refused (`event_too_old`), except a clock-out, which is held (below); one before the person's latest event from any client is
  refused (`event_out_of_order`), except an online one that is a live tap (below), and one that arrived more than 10 minutes late is recorded but
  **held**: `_log_time`'s `hold_reason` calls `time_edits.record_edit` first, so the interval is
  `Waiting`, stays out of payroll and off the Timesheet until an approver decides, as a hand edit
  does. Kremio Connect applies the same rules first; `check_event_time` applies them again here.
  The reason the approver reads names the event, its time and how late it arrived. A break start or
  end also says the start and end don't change, since `record_edit` keeps only those. A second
  held event on an interval still `Waiting` adds its reason below the first. The person's latest
  event is a locking read after the Employee row is locked, so under REPEATABLE READ it sees a
  kiosk event committed after Kremio Connect's first read.
- **A clock-out more than 12 hours late is held, never refused** (v1.912.0, the operations
  manager's decision). `sweeper.py` closes an interval `auto_close_after_hours` after its start
  (14 on Sapphire), so such a clock-out finds it open only when it came within about two hours of
  the clock-in, plus up to an hour until the sweeper's next run. Otherwise it replaces the
  auto-close's end, as below.
- **A held clock-out after the auto-close replaces the guessed end** (v1.913.0, the operations
  manager's decision). `time_clock._late_clock_out` runs for a clock-out before anything else
  reads the person's events. It acts only when all of these hold, and otherwise the answer is the
  one it always was (`not_in`, or `event_out_of_order` when a later event exists):
  - the clock-out is held: more than 10 minutes late while offline, older than 12 hours, or
    flagged `review_required` by Kremio Connect. An on-time clock-out never moves an end a
    manager may already have read;
  - it belongs to exactly one of the person's intervals: the event's `interval_id` when it carries
    one (a plain string only, since a list would read as a filter operator), else the one whose
    span holds its time. A second candidate makes it ambiguous, and nothing changes;
  - that interval was ended by the auto-close and nobody has changed its end since: Completed,
    `auto_closed`, `end_time` equal to `auto_close_end`, not `corrected`, and no edit waiting or
    sent back. An interval auto-closed before v1.913.0 has no `auto_close_end` and never
    qualifies;
  - the phone's time is strictly between the start and the guessed end;
  - its hours are not on a submitted Timesheet (v1.914.1). A manager's edit there is refused until
    the Timesheet is canceled or amended, and so is this clock-out, with `event_out_of_order`.

  The interval is read again with a lock and judged on that read. The submitted-day check is that
  judgment's last read, after the repeated-delivery check, so a repeated delivery still gets its
  answer once the day is submitted. Until v1.914.1 the day lock ran only in the replacement, as
  `timesheet_lock.assert_not_locked`, whose `frappe.ValidationError` Kremio Connect answers as a
  generic `validation_error` rather than a clock refusal with a reason; the replacement keeps it
  for a Timesheet submitted between the two reads. Otherwise `time_edits.record_edit` runs first,
  then the end becomes the phone's time (`late_clock_out` keeps it), the end anchor and the
  kiosk's off-site verdict are written, and health is scored for the shorter span. The save holds
  the interval as a hand edit is held, the approver is told, and the resync takes the Timesheet
  line off. The note gives the phone's time, how late it arrived and the guessed end, and says
  approving sets the end to the phone's time. Approving keeps it; sending it back puts the
  guessed end back (*Editing time*). The answer is `held_for_review: true` with no off-site
  verdict, and a repeated delivery changes nothing and gets the same answer. A different late
  clock-out for the same interval is left alone.

  `check_event_time` is skipped on this path, on purpose: the guessed end, and any event after
  it, is later than the phone's clock-out by definition. **It needs the provider feature
  `auto_close_end`, which the adapter declares, and a Kremio Connect that knows it** (0.12.0,
  kremio-connect#44 at `924e14e`). Kremio Connect checks order before it calls the provider
  (`TIMECLOCK.md` §9), against the later of its own latest event and `last_event_ms`, which
  includes the guessed end. With the feature, for a clock-out it checks only its own log and
  leaves `last_event_ms` to the provider, so every clock-out that is not this case still gets
  `event_out_of_order` from `check_event_time` here. An older Kremio Connect ignores the feature
  and refuses such a clock-out itself, as before. `last_event_ms` is unchanged.
- **A live tap is moved, not refused** (v1.914.2). An online event that lands before the person's
  latest event, when that event is not after the site's clock, is recorded at the latest event's
  time (`check_event_time`, `_live_tap`). Kremio Connect keeps an online event's phone time only
  within two minutes of the site's clock, so this is a tap racing another client's event, such as a
  kiosk tap a moment before on a phone whose clock runs slow, and "add the time as missed time"
  would be the wrong answer. The move is never more than two minutes (`ONLINE_TOLERANCE_MS`,
  checked here too) and never past now. An offline event is never moved, and a latest event after
  the site's clock is still refused. Kremio Connect makes the same move (kremio-connect#44), but for
  a clock-out with the `auto_close_end` feature it checks only its own log, so for that case this
  is the only place the move happens (the kremio-connect#44 review's R2-L2). It applies to every
  kind, so the two agree when a kiosk event lands between Kremio Connect's read and the locking
  read here. A clock-out moved onto a clock-in's time leaves a zero-length interval, which
  `JobInterval.validate` accepts (it refuses only an end before the start).
- **Location points** go to Time Kiosk Log, each `uid` once (the unique index on `client_id`, v1.907.0),
  `fix_source` mapped from Kremio's source (`background` → Background, `catch_up` → Catch-up, ...).
  A point outside the interval's open time is refused `outside_interval` **here**, even though
  Kremio Connect filters on `open_spans` itself: a clock-out made anywhere else (the kiosk, a
  manager's on-behalf close, the hourly sweeper) ends the open time at once, and the phone may not
  have heard yet. Accuracy is inclusive: a point at or below `min_accuracy_m` is kept, and one above
  it is refused `low_accuracy`, or stored as `Low Accuracy` while `keep_low_accuracy_fixes` is on.
- **Open time** comes from the new `pause_log` field on Job Interval: `_log_time` records each
  pause's start and end there for every client, kiosk included. An interval from before v1.912.0
  has no log and counts as one span from start to end.
- **Photos** register through `record_job_photo` and upload as private Files attached to the
  interval, only on the caller's own interval and only for a registered photo. The app's
  `photo_count` is **uploaded photos only** (`uploaded_photo_count`), and a clock-out from the app
  runs `photo_gate.check` on the uploaded photos alone, so the app and the server count the same
  thing. The kiosk's own gate still counts Pending: it registers at the shutter and uploads after.
  That gate runs again inside `_log_time`, so the app's verdict goes in as `photo_status`. A
  clock-out with too few uploaded photos and a skip reason is stamped Skipped with the reason, not
  Captured because a photo is still on the phone.
- **Where the person stands** (`targets`' `near`, decision M) ranks the nearest sites in
  `_nearest` and is used nowhere else; a test holds every reader of the name to those two. A
  failure logs only the exception's type, in an Error Log row written directly, because
  `frappe.log_error` would add whatever the request's `form_dict` holds (Kremio Connect strips a
  clock call's inputs from it first; this does not rely on that).
- **Consent** (decision E): the notice text and its version are Time Kiosk Settings' *Location
  Notice (Kremio)* section; each answer is a Time Clock Consent row. An answer to an older version
  is refused `notice_changed`. Change the version whenever the text changes, and everyone is asked
  again.
- **Tracking and consent at each point's own time** (`tracking_spans`, v1.912.0): the windows in
  which Enable Tracking was on, and those in which the caller held an acceptance of the notice
  version then in force, as `[[start_ms, end_ms or None], ...]` with exclusive ends. Kremio Connect
  keeps a point inside both, so a trail recorded while tracking was on survives a later switch-off.
  The history is **Tracking Setting Change**, which the settings save writes with the values
  before and after, so the first row says what held until then and nothing is written on migrate.
  With no row, the current settings hold throughout. A change made with `set_single_value` writes
  no row and is placed where it refuses more: switched off from the last row, on only from now, a
  new notice version from the last row.
- **Policy** (decision F) is read from Time Kiosk Settings: distance filter, heartbeat, accuracy
  thresholds, batch size, and `high_accuracy` as Kremio's `high` or `balanced`.

Every function acts on the signed-in user's own Employee only: there is no `employee` parameter
anywhere, and `_assert_session` refuses a `user` that is not `frappe.session.user`.

**Kremio's Apps section** lists the Time Kiosk through `hooks.kremio_web_apps`, which only Kremio
Connect reads. It is not in `add_to_apps_screen`, because Frappe reads that hook for the sign-in
landing (a second entry outside `/desk` sends everyone with no default app to `/apps`) and for
the Flow launcher, which skips `has_permission`. `kiosk_in_kremio_apps` stays as a second guard:
true only while Kremio asks, and only for a user with an Employee.

## Bench-free suites

| Suite | Stubs `frappe`? |
|---|---|
| `tests/test_workforce_tracking_health.py` | no |
| `tests/test_workforce_overtime.py` | no |
| `tests/test_workforce_costing.py` | yes — own CI step |
| `tests/test_workforce_sweeper.py` | yes — own CI step |
| `tests/test_workforce_client_time.py` | yes — own CI step |
| `tests/test_time_edit_approval.py` | yes — own CI step |
| `tests/test_time_correction_requests.py` | no (filesystem + `ast`) |
| `tests/test_kremio_time_clock.py` | yes, and a fake `kremio_connect` — own CI step |
| `tests/test_kremio_sign_out.py` | yes — own CI step |
