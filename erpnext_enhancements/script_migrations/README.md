# `script_migrations/` — Ported Client/Server Scripts

This package holds **Python ports of legacy Frappe Client Scripts / Server Scripts** that used to live in the database. Porting them into app code makes them version-controlled, reviewable, and deployable with the rest of the app. As each port lands, the original DB-stored script is disabled.

Almost everything here is wired through `doc_events` / `scheduler_events` in [`hooks.py`](../hooks.py). The companion *client-side* ports live in `public/js/*_migrated_scripts.js`.

## Function → hook map

| Function | `hooks.py` wiring | What it does |
|---|---|---|
| `task.calculate_project_elapsed_time` | `Task` `before_save` | When a task is Completed/Cancelled and it is the last open task on its project, marks the Project **Completed** and stamps `custom_total_time_elapsed`. |
| `task.sync_project_dates_from_tasks` | `Task` `on_update` **and** `on_trash` | Recomputes Project `expected_start_date` / `expected_end_date` as the min/max of its tasks' dates; writes via `db_set` only when changed. |
| `project.remove_open_status` | `Project` `before_save` | Coerces Project status `Open` → `Active` (sets `doc.status` directly, not `db_set`) and msgprints. |
| `project.update_elapsed_time_daily` | `scheduler_events.daily` | Bulk-refreshes `custom_total_time_elapsed` for all non-closed Projects; commits. |
| `opportunity.stamp_won_date` | `Opportunity` `before_save` | On `Closed Won`, stamps `custom_date_closed_won` if unset. |
| `opportunity.update_lead_status` | `Opportunity` `before_save` | When a new Opportunity comes from a Lead, marks the Lead **Converted**. |
| `customer.set_last_activity` | `Customer` `before_save` | Stamps `custom_last_activity_date = today` on every save that changes something. Since v1.905.0 a save whose only changes are data maintenance (`MAINTENANCE_FIELDS`: the three Business Size fields, industry, territory, website, the account phone and email, `customer_type`, the primary address) does not stamp. |
| `customer.customer_inactivity_reminder` | `scheduler_events.daily` | Creates Open follow-up ToDos for **Prospect** customers (`custom_prospect` checked) past their reminder window, allocated to the account's `custom_reminder_assignee` (the account executive) or the document owner when unset — per-customer `custom_reminder_days`, falling back to the global `inactivity_threshold` from the **Sales Activity Settings** Single; `-1` opts a customer out; skips non-prospects and customers with an existing Open ToDo; commits. |
| `address.set_full_address` | `Address` `before_save` | Builds comma-joined `custom_full_address` from line1/line2/city/state/pincode. |
| `address.validate_coordinates` | `Address` `before_save` | Gates the user-editable `custom_latitude`/`custom_longitude`. Throws on half a pair (every map reads a zero axis as *no point*, so it would save cleanly and locate nothing) and on out-of-range values (almost always a transposed pair). Trims to 6 dp and stamps a blank provenance as `Manual`, so a point written by an import or the API is not discarded by the next address edit. |

> The fifth `Opportunity` `before_save` entry, `crm_enhancements.api.sync_opportunity_tags`, lives in the [CRM Enhancements](../crm_enhancements/README.md) module, not here.

## Gotchas

- **`opportunity.update_lead_status` — `lead` vs `party_name`** (CHANGELOG 0.2.8): the Opportunity doctype has no `lead` field — the Lead is referenced via `party_name` when `opportunity_from == "Lead"`. Guarding on `doc.lead` raised `AttributeError` on *every* Opportunity save; the guard now checks `opportunity_from == "Lead" and party_name`.
- **`project.remove_open_status`** intentionally sets `doc.status` directly rather than `db_set`, because in `before_save` an ORM save would overwrite a `db_set`.
- **`task.sync_task_to_google_calendar` no longer exists** (removed v1.346.0, a product decision): it pushed *every* Task site-wide into one hard-coded shared calendar with no per-person filtering — whoever the calendar was shared with saw everyone's tasks. It had also never delivered an event since the Server Script migration (it named a Frappe function that does not exist; the call was fixed in v1.344.4 and the feature retired before the disabled "ERPNext Tasks" Google Calendar account was ever re-enabled). `tests/test_hooks_integrity.py` asserts the hook's absence so a stale merge cannot bring the broadcast back; a personalised per-assignee replacement, if ever wanted, is a deliberate build (per-user OAuth or a calendar DWD scope, plus update/cancel lifecycle) — see CHANGELOG 1.346.0.
- **`debug.run_debug_query` no longer exists** (removed v1.561.1). It was the port of a developer Server Script ("Debug Customer Link Query"), whitelisted with no permission check and called by nothing in the app. It could never have returned rows on Frappe v16: it queried a `DocLink` doctype that neither Frappe, ERPNext nor this app defines. A login-only endpoint with no gate is still a door, so it went rather than being gated.
- **Fresh-DB safety:** related contact-sync code (`sync_contact.py`) uses `getattr(...)`/`has_column(...)` guards because these `doc_events` fire during ERPNext's test bootstrap before the app's custom fields exist. Keep that pattern when extending these scripts.
