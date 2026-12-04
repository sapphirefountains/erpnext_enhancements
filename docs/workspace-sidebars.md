# `workspace_sidebar/` — dashboard sidebar definitions

JSON `Workspace Sidebar` records, one per KPI dashboard workspace. They control the sidebar
grouping and ordering that appears alongside each dashboard.

| File | Workspace |
|---|---|
| `executive_dashboard.json` | Executive |
| `finance_dashboard.json` | Finance |
| `sales_dashboard.json` | Sales |
| `marketing_dashboard.json` | Marketing |
| `operations_dashboard.json` | Operations |
| `production_dashboard.json` | Production |
| `service_dashboard.json` | Service (v1.530.0) — maintenance, listed under Production |
| `design_dashboard.json` | Design |
| `product_dashboard.json` | Product |
| `hr_dashboard.json` | HR |
| `kpi_dashboards.json` | The KPI Dashboards module workspace |
| `travel.json` | Travel (v1.554.0). Items: Home, My itinerary, Plan a Trip, Trips (`/itinerary?view=trips`, v1.556.0), Travel rules & per diem, and Places & job sites, then an *Office* group with Trip list, the three reports and Travel Settings. Trip list is what keeps this sidebar on Travel Trip pages (v16 resolves a doctype page's sidebar by the sidebars linking that doctype). It replaced a sidebar production had generated, whose two URL items had no URL. `patches/reload_travel_hub` force-imports it |
| `knowledge_base.json` | Knowledge Base (v1.557.0, WI-080 PR 4). Home and Published articles for every staff user, then a *Writing and review* group (Drafts, In review, Due for review, All versions, Integrity check) that v16 draws only for the KB roles. It links both KB doctypes, so their lists and forms keep it, and it is what lets the Knowledge Base desk tile render |
| `time_kiosk.json` | Not a workspace at all: the one-item sidebar (a URL link to `/kiosk`) that lets the **Time Kiosk** desk tile render — see the section below, and `patches/seed_time_kiosk_desktop_icon` for the tile itself (v1.482.0) |
| `hr.json` | HR (module HR Enhancements). Not one of the eleven KPI sidebars: four workspace links (HR, Training, Workforce, HR Dashboard), then four groups — *The company* (Positions, People, Departments, Job titles), *Time & joining* (Time off, Restricted duty, Onboarding, Policy sign-offs, Case records), *Safety* (incidents, the OSHA 300 and 300A reports, confined spaces and entry permits, lockout procedures, working alone, site hazards, PPE assessments) and *Compliance* (credentials, company renewals, the Skills Matrix and Coverage reports, and the training assignments, tier reviews, sign-offs, completions and certificates) |
| `quality_control.json` | Quality Control (module Quality). The Quality Control workspace and the *Run an inspection* page (`inspection-wizard`), then *When something fails* (Non-conformances, Actions and punch list, Feedback), *Setting the bar* (Goals, Reviews, Meetings) and *Setup* (Procedures, Quality Settings) |
| `stock_scan.json` | Stock Scan (module Inventory Enhancements). Not a workspace: a two-item sidebar of URL links, *Stock Scan* (`/stock-scan`) and *Warehouse QR Labels* (`/warehouse-labels`) |

All eleven KPI sidebars carry one identical item list, which `tests/test_kpi_departments.py`
asserts. Since v1.530.0 that list has a **Production group**: a `Section Break` with `indent: 1`
holding *Overview* (the Production Dashboard) and *Service* as `child: 1` links. That is the
only way to nest in a v16 sidebar — `sidebar.js` `find_nested_items` attaches `child` items to
the preceding Section Break and never to a Link — so "Service under Production" is a group, not
a link with children. Service has no desk tile of its own for the same reason.

These are app-owned records synced by `bench migrate`, and they pair with the workspaces
under [`../erpnext_enhancements/kpi_dashboards/`](../erpnext_enhancements/kpi_dashboards/README.md).

Overrides on **core, erpnext-owned** workspaces and sidebars do not belong there — those are
re-asserted on `after_migrate` by
[`../erpnext_enhancements/setup/workspace_tweaks.py`](../erpnext_enhancements/setup/README.md),
because Frappe syncs standard records from every app and a plain file would be overwritten by
whichever app imported last. From frappe 16.50 the desk draws module sidebars from `Sidebar`
documents instead of `Workspace Sidebar`, and `workspace_tweaks.py` handles both (v1.576.1).
Adding a link to a core sidebar works the same way, by writing ERPNext's own rows rather than a
`Custom Sidebar` layer: a layer that names no base row is appended at the very end of the sidebar,
and one that names any base row reorders the module. `add_core_sidebar_items` inserts the Project
Planner and Crew Utilization into the Projects sidebar at the right `idx` (v1.583.1).

A module opens on the first row of its sidebar that leads anywhere (`sidebar.module_landing_route`
in frappe's desk), so choosing a module's landing page means choosing its first row. That is how
CRM opens on the Opportunity Kanban (v1.735.0): `add_core_sidebar_items` puts a URL row to
`/desk/opportunity/view/kanban/Opportunity` above the CRM dashboard, and `arrange_core_sidebar_items`
renames the dashboard row from "Home" to "Dashboard". The same function renumbers Buying so Purchase
Order and Material Request sit right under Home. A URL row is the one row frappe never
permission-checks (`desk.utils.is_item_allowed` answers True for it), so `boot.py` takes the Kanban
row out of the boot payload of anyone who cannot read Opportunity
(`workspace_tweaks.drop_unreadable_sidebar_links`).

## Sidebars are also what make a desk tile visible

The tiles on the Desk home grid are `Desktop Icon` records, not workspaces — but a tile of
type `Link` only renders if a `Workspace Sidebar` of the same name exists **and has items**.
`get_desktop_icons()` resolves each one through
`bootinfo.workspace_sidebar_item[label.lower()]` and silently drops any tile whose sidebar is
missing or empty.

That is worth knowing in both directions:

- A `Desktop Icon` created without a sidebar simply never appears, with no error. The stale
  `Learning` tile removed in v1.326.0 had been invisible this way for exactly that reason.
- A workspace added to this app *after* install gets neither record — core only builds them
  during install/upgrade — so it is absent from the desk entirely. Training and Shipping both
  were. [`setup/desktop_icons.py`](../erpnext_enhancements/setup/README.md) now creates the
  pair on `after_migrate`, reusing Frappe's own `add_workspace_to_desktop`, which appends to
  an existing sidebar rather than replacing it.

Tile *artwork* is a separate matter and is **not** `Workspace.icon` — see the setup README.

Note also that `desktop_icon` is an app-level sync folder exactly like `workspace_sidebar`
(`frappe/model/sync.py` scans `["desktop_icon", "workspace_sidebar", "sidebar_item_group"]`),
so the JSON-parse trap described below applies there too if this app ever ships one. It
currently does not, deliberately.

## Why this document is here and not in the directory it describes

It used to live at `erpnext_enhancements/workspace_sidebar/README.md`, and on 2026-07-31 it
took production's `bench migrate` down:

```
bad json: .../erpnext_enhancements/workspace_sidebar/README.md
orjson.JSONDecodeError: unexpected character: line 1 column 1 (char 0)
```

`workspace_sidebar` is not an ordinary source folder. Frappe's `frappe/model/sync.py` keeps a
list of `IMPORTABLE_DOCTYPES`, and for each entry it scans the matching **app-level** directory
and calls `orjson.loads()` on **every file it finds** — there is no `*.json` filter and no
skip-list. Frappe 16.29.0 added `("desk", "workspace_sidebar")` to that list, so a directory
that had been inert for months became an import target, and the first non-JSON file in it
aborted the whole schema sync.

The README had been sitting there since 2026-07-29 without incident. Nothing in this repo
changed to cause it; the Frappe upgrade did.

**So: these directories may contain nothing but `.json`.** As of the fix, the app-level
directories Frappe imports from are `permission_type`, `doctype`, `page`, `report`,
`dashboard_chart_source`, `print_format`, `web_page`, `website_theme`, `web_form`,
`web_template`, `notification`, `print_style`, `workspace`, `workspace_sidebar`,
`onboarding_step`, `module_onboarding`, `form_tour`, `client_script`, `server_script`,
`custom_field` and `property_setter`. `scripts/check_import_dirs.py` enforces it in CI, and
the list is read from the installed Frappe rather than hard-coded, so it keeps up when Frappe
adds another.

## The sidebar as an icon rail (v1.793.0)

Beside a pinned dock, frappe 16.53 turns a collapsed sidebar into a **hidden** one:
`Sidebar.hides_when_collapsed()` answers `dock.is_pinned`, and `apply_expanded_state` then adds
`.sidebar-hidden` (width 0, inert). The 48px rail frappe draws otherwise, with the glyphs kept and
the words folded, never appeared here because every user has the dock pinned.
`public/js/global_enhancements/sidebar_rail.js` wraps that one method to answer false on a desktop,
so a collapse is the rail; everything that draws the rail is frappe's own. On top of it the file adds
the dock tiles' tooltip to each rail row, a pin, the rows the person opens most first (their own 90
days of Route History through `api/sidebar_rail.py`; groups never move; the module's landing page is
unaffected because `module_landing_route` reads the boot order, not the drawn one), count badges on
the Task, Pending Confirmations and My Work icons, a Recent row, and a phone bottom bar. The pin
calls frappe's `open()`/`close()`, which `tests/test_frappe_16_50_desk_compat.py` forbids every other
file from doing; that test names the allowance and its reason. Phones keep frappe's drawer. Per-person
memory of the fold is `sidebar_memory.js`'s (v1.717.0); the rail is the default once per person per
browser. The mocks the operations manager picked from: `claude.ai/artifact/QUt39tdosD4nAyJuogtfbW`.
