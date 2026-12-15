# ERPNext Enhancements

A single [Frappe](https://frappeframework.com/) v16 app that bundles **Sapphire Fountains'** customizations and enhancements to ERPNext. It consolidates what used to be several separate apps (CRM, Global, Project, Task, and QuickBooks Time enhancements) into one installable app made up of the Frappe **modules** listed in `modules.txt`, plus a standalone **Time Kiosk** Progressive Web App and a large library of desk (browser) customizations.

- **App name:** `erpnext_enhancements`
- **Publisher:** Sapphire Fountains · `info@sapphirefountains.com`
- **License:** MIT
- **Requires:** Frappe `>=16.0.0,<17.0.0`, Python `>=3.10`
- **Current version:** see [`erpnext_enhancements/__init__.py`](erpnext_enhancements/__init__.py) and [`CHANGELOG.md`](CHANGELOG.md)

> **New to this codebase?** Read this file top-to-bottom, then jump to the [per-module documentation index](#documentation-index). Every source file in the app also carries inline docstrings/comments describing what it does and how it is wired.

---

## Table of contents

1. [What this app does](#what-this-app-does)
2. [Architecture at a glance](#architecture-at-a-glance)
3. [Module map](#module-map)
4. [How customizations are wired (`hooks.py`)](#how-customizations-are-wired-hookspy)
5. [External integrations](#external-integrations)
6. [Key subsystems](#key-subsystems)
7. [Installation](#installation)
8. [Development workflow](#development-workflow)
9. [Conventions](#conventions)
10. [Documentation index](#documentation-index)

---

## What this app does

ERPNext Enhancements layers Sapphire Fountains' business processes onto a stock ERPNext install without forking ERPNext itself. Broadly, it provides:

- **Project management upgrades** — a custom **Project Dashboard** desk page (tabbed, realtime, portfolio Gantt + resource heatmap), a **Master Project** doctype that groups projects into programs, procurement-status rollups, project merging, and Opportunity→Project conversion with attachment carry-over.
- **Field-service maintenance** (Sapphire Maintenance) — template-driven maintenance records that, on submit, create Stock Entries, Timesheets, warranty RMAs, and draft Sales Invoices, plus a customer portal and predictive scheduling.
- **Time tracking** — a standalone, installable **Time Kiosk PWA** (light / dark / system theme) with battery-aware GPS tracking, a deliberate high-accuracy fix at every clock event, per-session tracking health, offline queueing, and automatic consolidation into ERPNext Timesheets carrying the employee's burdened labour cost.
- **CRM enhancements** — Opportunity customizations and automatic Google Drive project-folder provisioning.
- **Integrations** — QuickBooks Online (accounting sync), Twilio/Triton telephony (click-to-call + SMS), Google Analytics 4 / Search Console dashboard, and the "Triton" in-app AI assistant.
- **Live collaborative editing** — Google-Docs-style multi-user editing on the ten most-used doctypes: field changes stream in real time to everyone viewing the same document, saves apply silently on collaborators' screens (no more "Document has been modified" conflicts between collaborators), and per-field highlights show who is editing what.
- **Desk usability fixes** — Kanban drag/scroll/leak fixes, a custom Vue comments app, safe form drafts, an aggregated contacts/addresses directory, sidebar tweaks, and a pile of performance hotfixes for upstream Frappe bugs.

## Architecture at a glance

This is a conventional Frappe app. If you know Frappe, the layout will be familiar; if not, here is the mental model:

```
erpnext_enhancements/                 ← the Python package (one folder per Frappe module + shared code)
├── hooks.py                          ← THE control center: every customization registers here
├── modules.txt                       ← the Frappe modules this app ships
├── patches.txt                       ← ordered list of one-time migration patches
├── <module>/                         ← one folder per module (see "Module map")
│   ├── doctype/<doctype>/            ← DocType: .json (schema) + .py (controller) + .js (form script)
│   ├── page/<page>/                  ← desk Page: .json + .py (backend) + .js (frontend)
│   └── ...
├── api/                              ← @frappe.whitelist() HTTP endpoints (called by JS / external clients)
├── script_migrations/               ← Python ports of legacy DB-stored Client/Server Scripts
├── patches/                          ← one-time migration scripts (run by `bench migrate`)
├── setup/                            ← idempotent setup run after every migrate (custom fields, etc.)
├── scripts/                          ← build/codegen tools (contract template pipeline, form-layout generator) + hand-run probes
├── utils/                            ← shared helpers (global Triton sync, delete patching)
├── custom_html_blocks/               ← source of truth for the "Custom HTML Block" dashboard widgets
├── fixtures/                         ← exported records installed on migrate (custom fields, workflows…)
├── public/                           ← browser assets (JS form scripts, CSS, kiosk front-end)
├── www/                              ← the standalone Time Kiosk PWA (`/kiosk`)
├── templates/                        ← Jinja web templates (incl. `emails/`, the email design system)
└── tests/                            ← test suite

sync_time_kiosk.py                    ← standalone REST tool: Job Intervals → Timesheets
```

**Three layers** carry most of the behavior:

1. **Server (Python).** DocType controllers (`*.py` next to `*.json`), whitelisted endpoints in [`api/`](erpnext_enhancements/api/), document-event handlers, scheduler jobs, and `script_migrations/`. Everything server-side that hooks into ERPNext is registered in [`hooks.py`](erpnext_enhancements/hooks.py).
2. **Client (JavaScript).** Form scripts, list-view scripts, desk-wide patches, the Vue comments app, and the kiosk front-end — all under [`public/`](erpnext_enhancements/public/). Loaded via `hooks.py` (`app_include_js`, `doctype_js`, …) except the kiosk PWA, which is loaded by `www/kiosk.html`.
3. **Data model.** DocTypes (`*.json`) plus Custom Fields, Property Setters, Workflows, and Notifications shipped as [`fixtures/`](erpnext_enhancements/fixtures/) and created by [`setup/`](erpnext_enhancements/setup/) / [`patches/`](erpnext_enhancements/patches/).

## Module map

The app ships the Frappe modules registered in [`modules.txt`](erpnext_enhancements/modules.txt). Each has its own README, and that README is the primary reference for the module.

| Module (folder) | What it covers | README |
|---|---|---|
| **Enhancements Core** (`enhancements_core/`) | Catch-all: app Single settings, Directory Link Exclusion, contact/address directory UI | [README](erpnext_enhancements/enhancements_core/README.md) |
| **Project Enhancements** (`project_enhancements/`) | Project Dashboard page, Master Project, procurement status, project merge, contracts + e-signature | [README](erpnext_enhancements/project_enhancements/README.md) |
| **CRM Enhancements** (`crm_enhancements/`) | Opportunity customizations, fountain-move intake, lead attribution | [README](erpnext_enhancements/crm_enhancements/README.md) |
| **Task Enhancements** (`task_enhancements/`) | Overrides the core Task class; in-form child-task table; **My Work** (WI-081): the assignments page, the "Assigned to you" banner, the sidebar count, auto-close and the backlog triage | [README](erpnext_enhancements/task_enhancements/README.md) |
| **Sapphire Maintenance** (`sapphire_maintenance/`) | Template→Record→Result maintenance subsystem, visit wizard, portal, on-submit automation | [README](erpnext_enhancements/sapphire_maintenance/README.md) |
| **Fleet Maintenance** (`fleet_maintenance/`) | Vehicle maintenance scheduling | [README](erpnext_enhancements/fleet_maintenance/README.md) |
| **Travel Management** (`travel_management/`) | Travel Trip workflow + child tables → draft Expense Claim | [README](erpnext_enhancements/travel_management/README.md) |
| **Asset Management** (`asset_management/`) | Asset Booking (Rental / Travel / Maintenance reservations); Rental Booking (fountain event rentals: per-fountain calendars, accessory pools, packages, out-of-service blocks) | [README](erpnext_enhancements/asset_management/README.md) |
| **Package Dispatch** (`package_dispatch/`) | Package dispatch tracking | [README](erpnext_enhancements/package_dispatch/README.md) |
| **Carrier Tracking** (`carrier_tracking/`) | Inbound package tracking: a FedEx or UPS tracking number on a Purchase Order, and the carrier's status and estimated arrival, asked through the carriers' OAuth REST APIs (`requests` only). Off until credentials are entered | [README](erpnext_enhancements/carrier_tracking/README.md) |
| **Product Fulfillment** (`product_fulfillment/`) | Building, testing and shipping product units (the Stillwater E-Stop first): one Work Order per unit from a product Sales Order, the Build Checklist page, a serial number per unit, the Pre-Shipment Functional Test as ERPNext's Quality Inspection signed by someone other than the builder, and the Delivery Note gate that holds an untested unit | [README](erpnext_enhancements/product_fulfillment/README.md) |
| **Estimating** (`estimating/`) | The Estimate: priced lines grouped by phase (design stages 110 to 140 inside 100), its phases added by the value streams it ticks (Design, Build, Event, Rental, Custom Panel, Product), priced by markup and the D15 overheads with cost and margin behind the Estimator wall, issuing a native draft Quotation; the Schedule of Values (filled from an estimate or typed) and Pay Applications (AIA G702/G703, retainage step-down, change orders, PM marks percent, accounting certifies, retainage release and the final application) and three progress-billing reports | [README](erpnext_enhancements/estimating/README.md) |
| **HR Enhancements** (`hr_enhancements/`) | The `Position` ladder (job families x tier) that sign-off authority is read from, the company tree, and the one desk area an employee opens to find their own record. Labelled **HR** in the UI; not named `HR` because hrms ships a module by that name | [README](erpnext_enhancements/hr_enhancements/README.md) |
| **Quality** (`quality/`) | Project inspections, non-conformance and corrective action. Labelled **Quality Control** in the UI; not named `Quality` because erpnext's Quality Management module already owns a workspace and a Desk tile by that name | [README](erpnext_enhancements/quality/README.md) |
| **Training** (`training/`) | UI-authored mixed-media courses, versioned content, quizzes + in-video checkpoints + watch telemetry, assignment and recertification | [README](erpnext_enhancements/training/README.md) |
| **Knowledge Base** (`knowledge_base/`) | The company knowledge base ([WI-080](work-items/WI-080-company-knowledge-base.md), [ADR 0017](decisions/adr/0017-company-knowledge-lives-in-a-native-module.md)): `Knowledge Article`, the approved text every staff user reads, and `Knowledge Article Version`, the drafts and history only KB Authors and KB Approvers can open, with approval by a second person enforced in code (since v1.897.0 a KB Approver may publish a draft they created or asked an AI to draft). **PRs 1 to 5**: the doctypes, the roles and the locked permissions; the approval and content rules and private Files; the actions (review, approve and publish, retire), with review ToDos and the form buttons; and the ways in: a Knowledge Base tile on the Desk home screen, Help > Company Knowledge Base, the workspace and its sidebar, and the Due for Review and Integrity reports. **PR 5**: every article is a Policy, a Process or an SOP, and the AwesomeBar finds published articles from two letters (PO, SOP-06-0001), as the person typing, through Frappe's `awesomebar_search` hook. No AI tool yet (PR 6) | [README](erpnext_enhancements/knowledge_base/README.md) |
| **Inventory Enhancements** (`inventory_enhancements/`) | Barcode count sessions, storage locations, scanner audit; the **Count Desk** (`/desk/count-desk`, v1.737.0: counts and audits on a laptop, a keyboard sheet of everything the chosen bins hold, the variance review and the post); the **Stock Scan** page (`/stock-scan`: scan a location's QR label, then take parts, receive against the open PO, or put stock away — each save a submitted voucher, with undo) and its printable warehouse QR labels (`/warehouse-labels`); the **Warehouse Map** (`/desk/warehouse-map`, v1.818.0: a floor plan with a box for each bay and room, a bay's shelves and bins as you face it, item search, and an editor) | [README](erpnext_enhancements/inventory_enhancements/README.md) |
| **Workforce** (`workforce/`) | Time Kiosk pages, Job Interval clock-in sessions, the Location Timeline (trail playback + live map), effective-dated pay rates and labour costing, time-correction requests, the forgotten-clock-out sweeper, the supervisor digest, the payroll workbook | [README](erpnext_enhancements/workforce/README.md) |
| **Water Engineering** (`water_engineering/`) | The Fountain Designer: the stdlib-only hydraulics, electrical and structural engine, the schema-2 design model on Water Feature Design, the guided page with its Calculator drawer, print formats and submittal packet, the water AI tools (wizard and nine child DocTypes retired v1.771.0, ADR 0018) | [README](erpnext_enhancements/water_engineering/README.md) |
| **Product Configurator** (`product_configurator/`) | Configure-to-order products → Item + BOM + price + build sheets | [README](erpnext_enhancements/product_configurator/README.md) |
| **Process Documentation** (`process_documentation/`) | Mermaid.js process maps | [README](erpnext_enhancements/process_documentation/README.md) |
| **QuickBooks Online** (`quickbooks_online/`) | QBO accounting sync: OAuth2, REST client, entity mapping, idempotent upsert, CDC, webhooks | [README](erpnext_enhancements/quickbooks_online/README.md) |
| **QuickBooks Time** (`quickbooks_time/`) | Standalone QB Time integration, independent of QBO | [README](erpnext_enhancements/quickbooks_time/README.md) |
| **Stripe Payments** (`stripe_payments/`) | Card + ACH payments, saved methods, dunning, payout reconciliation | [README](erpnext_enhancements/stripe_payments/README.md) |
| **Web Store** (`web_store/`) | Paid WooCommerce orders from the website into ERPNext: a durable Web Order row from a signed webhook, an hourly poll and a retry sweep, then the Customer, a Sales Order at the paid price, its invoice and the Stripe payment entry into Stripe Clearing | [README](erpnext_enhancements/web_store/README.md) |
| **Portals** (`portals/`) | Customer and supplier accounts on the ERPNext website: `/my-account` (the customer's own invoices, orders, visits and rentals, and the portal home), `/supplier` (a supplier's Requests for Quotation, answered as draft Supplier Quotations), ERPNext's stock portal pages and endpoints closed to portal accounts, the staff invite button, the invoice history cut-off | [README](erpnext_enhancements/portals/README.md) |
| **Plaid Banking** (`plaid_banking/`) | Bank balance retrieval and caching | [README](erpnext_enhancements/plaid_banking/README.md) |
| **Accounting Intake** (`accounting_intake/`) | Document intake → AI extraction → two-gate review → draft posting | [README](erpnext_enhancements/accounting_intake/README.md) |
| **KPI Dashboards** (`kpi_dashboards/`) | Nightly department KPI snapshots and dashboard workspaces | [README](erpnext_enhancements/kpi_dashboards/README.md) |
| **AI Governance** (`ai_governance/`) | AI write-confirmation records, Triton settings, model usage, inbound call-routing rules | [README](erpnext_enhancements/ai_governance/README.md) |
| **Integration Hub** (`integration_hub/`) | Integrations Health page, GA4 / Search Console dashboard | [README](erpnext_enhancements/integration_hub/README.md) |
| **Google Drive** (`google_drive/`) | Drive folder provisioning, sync, link manager | [README](erpnext_enhancements/google_drive/README.md) |
| **Morning Briefing** (`morning_briefing/`) | The per-user Daily Briefing cache | [README](erpnext_enhancements/morning_briefing/README.md) |
| **Device Management** (`device_management/`) | Device inventory and dashboard | [README](erpnext_enhancements/device_management/README.md) |
| **MDM Integration** (`mdm_integration/`) | Mobile device management (locate / lock / wipe / patch) | [README](erpnext_enhancements/mdm_integration/README.md) |
| **Offsite Backup** (`offsite_backup/`) | Verified full backups (database + files) to a Google Drive Shared Drive every night, with retention and a staleness watchdog | [README](erpnext_enhancements/offsite_backup/README.md) |
| **Platform Updates** (`platform_updates/`) | The ERPNext half of the automatic Frappe/ERPNext update ([`infra/upstream_auto.py`](infra/upstream_auto.py)): `Platform Update Settings` (the off switch, soak, pins; ships off) and one `Platform Update` record per release pair, with its pre-flight report, results and the Approve / Retry / Skip buttons | [README](erpnext_enhancements/platform_updates/README.md) |
| **Product Feedback** (`product_feedback/`) | Employee bug/feature intake at `/feedback`: the `Enhancement Request` doctype, the approval gate, the Triton work-breakdown call, and the confirm step that creates `Task`s on PRJ-00580 / PRJ-00755. **A model proposes; a human confirms; one module writes.** See [ADR 0010](decisions/adr/0010-employee-feedback-to-tasks.md). | [README](erpnext_enhancements/product_feedback/README.md) |
| **Design Review** (`design_review/`) | Concept reviews in their own app at `/review`: options drawn as sanitized screens in sandboxed frames, ranked per track, with notes pinned to element codes like `L3-S04-E05`. A review is imported from a JSON bundle any AI can write ([format](docs/design-review-bundle.md)). Participants only; a human System Manager promotes a decision into an already-approved Enhancement Request. See [ADR 0016](decisions/adr/0016-every-source-files-an-enhancement-request.md). | [README](erpnext_enhancements/design_review/README.md) |
| **Marketing** (`marketing/`) | Read-only paid-ads reporting and the spend ↔ pipeline join: `Ad Account` / `Ad Campaign` / `Ad Daily Metric` (campaign × day, deterministically named so a restate upserts rather than duplicates), plus the sync log, raw-payload archive and settings Single. **Ships dormant** — `Marketing Settings.enabled = 0`, and as of v1.280.0 it is data model only. See [the plan](docs/marketing-platform-plan.md). | [README](erpnext_enhancements/marketing/README.md) |
| **Claude Chat** (`claude_chat/`) | Claude in Google Chat, answering from ERPNext as the person who asked ([ADR 0020](decisions/adr/0020-claude-in-google-chat.md)): a Chat app over HTTP (no subscriptions), its token checked in an `auth_hooks` entry, a one-tap account link, the answer posted by a background job through Frappe Assistant Core's read-only tools. **PR 1**: direct messages, read-only; off until enabled in Claude Chat Settings | [README](erpnext_enhancements/claude_chat/README.md) |

Shared / cross-cutting code (not a Frappe module):

| Folder | What it covers | README |
|---|---|---|
| `api/` | Whitelisted HTTP endpoints | [README](erpnext_enhancements/api/README.md) |
| `script_migrations/` | Ported Client/Server Scripts (wired via `doc_events`) | [README](erpnext_enhancements/script_migrations/README.md) |
| `patches/` | One-time migration scripts | [README](erpnext_enhancements/patches/README.md) |
| `scripts/` | Build/codegen tools — contract template pipeline (docx→Jinja) and form-layout spec compiler that regenerates Property Setter fixtures | [README](scripts/layout/README.md) · [README](scripts/contract_templates/README.md) |
| `public/` | Browser assets (JS/CSS) | [README](erpnext_enhancements/public/README.md) |
| `www/` | Time Kiosk PWA shell | [README](erpnext_enhancements/www/README.md) |
| `tests/` | Test suite | [README](erpnext_enhancements/tests/README.md) |
| `custom_html_blocks/` | Dashboard-widget sources (41 blocks: Projects Dashboard, Task Dashboard, Morning Briefing, Desk Shortcuts, KPI Cockpit, My Training, My Travel and the department dashboard widgets) — the source of truth, upserted on migrate | [README](erpnext_enhancements/custom_html_blocks/README.md) |
| `workspace_sidebar/` | Dashboard sidebar definitions | [docs/workspace-sidebars.md](docs/workspace-sidebars.md) |
| `fixtures/` | Version-controlled Custom Fields, Property Setters, roles, workflows | [README](erpnext_enhancements/fixtures/README.md) |
| `setup/` | Migrate-time provisioning re-asserted on every `bench migrate` | [README](erpnext_enhancements/setup/README.md) |
| `utils/` | Cross-cutting helpers, including two site-wide monkeypatches/hooks | [README](erpnext_enhancements/utils/README.md) |
| `form_kit/` | The guided-entry engine (form kit P4): a DocType's form walked as steps, step saves with an allowlist and optimistic locking, step-1-creates-the-draft, and per-stage completeness. Config per DocType lives in code (`form_kit/config/`, Opportunity first); four endpoints in `form_kit/api.py` | [README](erpnext_enhancements/form_kit/README.md) |
| `assistant_tools/` · `data/` | MCP tools and skills for AI assistants, plus the AI write gate | [tools](erpnext_enhancements/assistant_tools/README.md) · [skills](erpnext_enhancements/data/README.md) |
| `kremio_actions/` | Kremio Connect's Time Clock provider (v1.912.0): the Kremio phone app clocks in, out and between jobs, with photos and points, into the kiosk's own tables. An adapter over `workforce/time_clock.py`; inert until Kremio Connect is installed. Also the guard that keeps Kremio's MCP server off (v1.914.0) | [README](erpnext_enhancements/kremio_actions/README.md) |

> **History:** v0.2.0 merged the previously separate `crm_enhancements`, `global_enhancements`, `project_enhancements`, `task_enhancements`, and `qb_time_integration` apps into this one app. Their public assets are namespaced under `public/{js,css}/<module>/` to avoid collisions. Uninstall the old standalone apps from existing benches after deploying.

> **Retired in v1.426.0 — the `chat/` module.** It was employee chat mirrored bidirectionally with Google Chat: rooms, threaded messages, an outbox relay, the inbound Workspace Events pipeline, an SPA at `/chat`, and a coworker surface in the floating bubble — 23 DocTypes and ~58k lines of Python. It shipped dormant (`Chat Settings.enabled = 0`) and was never enabled on any site, so nothing a coworker wrote was lost. The reasoning is worth keeping, because it decided the shape of what is left: the mirror was the *only* thing that gave the ERPNext-side chat product an audience — staff use the native Google Chat app on their phones — so retiring the buggy transport retired the product with it rather than leaving a smaller chat product behind. What ERPNext keeps is **chatting with Triton**, which was always a separate surface: the floating Desk widget (`public/js/global_enhancements/triton_widget.js`), its server side (`triton_chat.py`, `triton_attachments.py`), the `Triton Chat Attachment` doctype in AI Governance, and three browser modules re-homed from `public/js/chat/` to `public/js/triton/`. See [ADR 0011](decisions/adr/0011-retire-google-chat-and-coworker-chat.md) — which supersedes [ADR 0009](decisions/adr/0009-erpnext-google-chat-triton.md) and its addenda, now history rather than instruction — and [`docs/google-chat-teardown.md`](docs/google-chat-teardown.md) for the GCP-side teardown that must be done by hand.

## How customizations are wired (`hooks.py`)

[`hooks.py`](erpnext_enhancements/hooks.py) is the single source of truth for how this app attaches to ERPNext. The major registrations:

| Hook | Purpose | Notable entries |
|---|---|---|
| `app_include_js` / `app_include_css` | Desk-wide assets loaded on every page | Kanban patches, the Vue comments app (`vue.global.js` + `comments.js` + `comments_auto.js`), Triton widget, telephony client, perf fixes |
| `doctype_js` / `doctype_list_js` / `doctype_css` / `doctype_calendar_js` | Per-doctype form/list/calendar scripts | Project, Opportunity, Task, Customer, Supplier, Contact, etc. |
| `doc_events` | Document lifecycle handlers | Contact-sync on most party doctypes, `script_migrations.*` ports, dashboard realtime updates, maintenance scheduling, **`"*": {after_save: global_triton_sync}`** (fires on every save site-wide) |
| `scheduler_events` | Background jobs | **daily**: project reminders, predictive maintenance, customer inactivity, elapsed-time refresh, draft cleanup, location-log purge · **hourly**: QuickBooks token refresh, CDC poll, retry failed syncs |
| `override_doctype_class` | Replace a core controller | `Task` → `task_enhancements.doctype.task.task.Task` |
| `override_whitelisted_methods` | Replace a core endpoint | `frappe.utils.print_format.download_pdf` → `po_pdf_filename.download_pdf` (the Project Number in the downloaded PO filename — frappe builds that name from the docname and never consults `title_field`, so this is the only lever on it); `frappe…kanban_board.update_order` → `kanban_order.update_order` (v1.639.1: frappe v16.50.0's board open sends each column's *saved* order and `set_value`s every card listed under the wrong column, so a status changed on the form was re-saved into its old column and back on every open; the replacement only orders, pruning stale entries, and never writes a document); `erpnext…timesheet.get_activity_cost` → `api.activity_cost.get_activity_cost` (v1.542.0: `costing_rate` is a burdened pay rate, zeroed over HTTP for anyone outside ADR 0013's pay audience; `billing_rate` and the server-side `TimesheetDetail.update_cost` caller are untouched); eleven frappe core routes → `fieldlevel_read.*` (v1.542.0: `getdoc`, `get_docinfo`, `savedocs` and the Desk's `cancel` / `discard` send the stored Version diffs verbatim, and `frappe.client`'s writes plus `apply_workflow` send back the unstripped document, so each wrapper calls frappe's function unchanged and drops the fields the caller cannot read at their permlevel); twenty frappe read routes → `fieldlevel_filters.*` (v1.835.0: the report view and its sidebar, `frappe.client.get_list` / `get_count` / `get` / `get_value` / `get_single_value`, link search, next-record, number cards, dashboard charts and calendar events refuse a request that names a field the caller cannot read in its filters, sort, grouping or an aggregate, with a child table's fields at the parent's levels; a caller who reads every field is untouched) |
| `after_request` | Post-process every response | `fieldlevel_read.scrub_rest_write_response` (v1.542.0): `POST`/`PUT /api/resource` and `/api/v2/document` return the saved document without field-level read permissions, and those are routes no override reaches, so the JSON body is scrubbed here. Every other request leaves on a method + path check. `fieldlevel_filters.refuse_rest_list_references` (v1.835.0): `GET` or `HEAD` on `/api/resource/<doctype>`, `/api/v2/document/<doctype>` and `/api/v2/doctype/<doctype>/count` answer 403 instead of their body when they name a field the caller cannot read, by the same rule as the `fieldlevel_filters` overrides (an `after_request`, because `before_request` runs before an API key or token is read) |
| `before_request` | Run before every request | `fieldlevel_read.seal_wrapped_originals` (v1.542.0): an override matches a method *name* but frappe's whitelist matches the function *object*, so modules that import one of the eleven wrapped functions (`frappe.email.inbox.set_value`, Workflow Action's `apply_workflow`, several shipped test modules) exposed the unscrubbed original under their own path. This takes the originals off frappe's whitelist once their canonical names are overridden, so every alias fails the whitelist check while the canonical names reach the wrappers. Never raises. `oauth_registration.guard_registration` (v1.826.9): an OAuth client registration (a POST to any method path or `cmd` ending in `register_client`) proceeds only when every redirect URI is on the allow-list, within hourly limits per client address (10 refused requests, 60 accepted registrations); a refusal is a 400/429 JSON body, and every other request passes untouched. `google_sign_in.redirect_bare_callback` (v1.849.1): a GET or HEAD to `login_via_google` without a `code` gets a 302 to `/login` instead of frappe's TypeError and an Error Log row (bots fetching the bare callback address, a cancelled consent); every real sign-in carries a code and passes untouched, and it fails open. `fieldlevel_filters.seal_filter_originals` (v1.835.0): the same seal for the twenty read routes `fieldlevel_filters` overrides |
| `auth_hooks` | Run on every request inside `validate_auth`, after the API key or OAuth token has set the user and before anything is dispatched | `knowledge_base.mirror_guard.confine_mirror_account` (v1.561.0): the private knowledge mirror's account, a Website User holding "KB Mirror" and signed in by an API key, gets a 403 on everything but `api/knowledge_base_mirror.snapshot`, because frappe v16's whitelist refuses only a Guest. It is not a `before_request` hook because v16 runs those before it reads the API key, when a keyed request is still Guest. Every other user passes untouched · `claude_chat.auth.accept_google_chat_event` (v1.898.0): Google Chat posts its events with `Authorization: Bearer <Google token>`, which v16 answers 401 before dispatch; on that one path, while Claude Chat is enabled, a token Google signed for this project signs the request in as a no-roles gateway account. Every other request passes untouched |
| `on_logout` / `on_login` | Run inside frappe's `LoginManager` on every sign-out / sign-in | `travel_management.itinerary_offline.forget_on_logout` / `forget_on_login` (v1.549.0): delete the `/itinerary` offline marker, the `ee_itinerary_key` cookie that says whose saved itinerary a phone may show with no signal, on every sign-out and on a sign-in as anybody else. Never raise: an exception there fails the login or the logout itself |
| `override_doctype_dashboards` | Customize the "connections" dashboard | `Project`, `Employee` |
| `extend_bootinfo` | Per-session data shipped to the desk client | `boot.boot_session` — the live-collab doctype allowlist (`frappe.boot.collab_doctypes`) from ERPNext Enhancements Settings |
| `after_migrate` | Idempotent setup after each migrate | `setup.custom_fields`, `setup.supplier_groups`, `setup.process_documents` (seeds/updates the Mermaid.js Process Document charts — repo is the source of truth) |
| `fixtures` | Records installed on migrate | **All manual customizations** — every manually created Custom Field (425) and Property Setter (349); see [`fixtures/README.md`](erpnext_enhancements/fixtures/README.md) — plus Travel Trip Workflow + states/actions, maintenance Notifications + Print Format |
| `portal_menu_items` | Customer portal links | `/maintenance-records` |

When you add a feature, you almost always register it here. When you are tracing "what runs when X is saved", start here.

## External integrations

This app talks to several third-party services. Credentials live in dedicated **Single** settings doctypes (encrypted Password fields where secret):

| Service | Used for | Configured in |
|---|---|---|
| **Google Drive** | Auto-create per-project folder trees on Opportunity→Project | `Project Folder Google Drive Settings` (service-account JSON) |
| **Google Drive (Shared Drive)** | Offsite backups — a *separate* service account on a *separate* Shared Drive, deliberately not sharing a credential with the folder provisioning above | `Offsite Backup Settings` (service-account JSON; see [Offsite Backup README](erpnext_enhancements/offsite_backup/README.md)) |
| **Google Analytics 4 + Search Console** | Marketing dashboard | `GA4 Settings` (service-account JSON; see [Enhancements Core README](erpnext_enhancements/enhancements_core/README.md#google-analytics-4--search-console-dashboard)) |
| **Gemini Enterprise Agent Platform (formerly Vertex AI)** | Morning briefing narrative, AI email/SMS reply drafting, training quiz/checkpoint and course-spec drafting | the Drive service account in `Project Folder Google Drive Settings` (OAuth2 bearer token; it needs `roles/aiplatform.user` on the GCP project). No API key — the platform refuses them |
| **Twilio + "Triton" gateway** | Click-to-call softphone, SMS, voicemail, call transcripts | `Triton Settings` |
| **QuickBooks Online** | Two-way accounting sync (OAuth2) | `QuickBooks Online Settings` |
| **Google Calendar** | One-way push of committed planner work (tasks, maintenance visits, projected contract visits, day notes, unavailable blocks) to the shared Projects, Maintenance and Company Holidays & Vacations calendars, with snap-back undoing edits made in Google (v1.604.0, off by default). The old push of every Task was removed in v1.346.0 | `Calendar Sync Settings` (one Google account's OAuth refresh token, through Google Settings' client; see the [Project Enhancements README](erpnext_enhancements/project_enhancements/README.md#calendar-sync-c2-v16040)) |
| **"Triton" AI assistant** | In-app chat widget + global record sync | `Triton Assistant Settings` (widget) + `Triton Settings` (connection) |
| **Google Chat + Claude (Anthropic API)** | Claude answering staff in Google Chat from ERPNext ([README](erpnext_enhancements/claude_chat/README.md)) | `Claude Chat Settings` (Anthropic API key; optional service account key) |

> **Note:** "Triton" appears in two roles — (1) the telephony/AI **gateway** service (service user `triton@sapphirefountains.com`, formerly "Poseidon" — see the rename patches), and (2) the in-app **AI assistant** widget. They share the `Triton Settings` connection but the widget has its own `Triton Assistant Settings`.

## Key subsystems

A few subsystems are large enough to call out; each is documented fully in its module README.

- **Project Dashboard** — a desk Page (`project-dashboard`) with lazily-loaded tab components, realtime updates via `publish_realtime`, an interactive portfolio Gantt, and optimistic inline editing. → [Project Enhancements README](erpnext_enhancements/project_enhancements/README.md)
- **Time Kiosk PWA** — `/kiosk`, an installable offline-capable PWA. The front-end (`public/js/kiosk/`) samples GPS with `watchPosition` + distance filter + heartbeat while clocked in and takes a deliberate high-accuracy anchor fix at every clock event; the service worker (`www/kiosk-sw.js`) queues points in IndexedDB and batch-uploads with Background Sync. A browser cannot track with the screen off on any phone — [`docs/kiosk-native-app-spike.md`](docs/kiosk-native-app-spike.md) is the gated design for the day that matters. → [www README](erpnext_enhancements/www/README.md) and [public README](erpnext_enhancements/public/README.md#kiosk-pwa-front-end)
- **Live collaborative editing** — Google-Docs-style multi-user form editing, configured per-doctype on **ERPNext Enhancements Settings** (master switch + allowlist child table; toggle doctypes with no deploy — seeded at launch with Task, Project, Opportunity, Customer, Contact, Address, Item, Supplier, Purchase Order drafts, ToDo). A client engine (`public/js/collab/live_form_sync.js`) streams debounced field changes through a permission-checked relay (`api/collab.py`) into Frappe's per-document realtime rooms; collaborators' saves merge silently (adopting the new `modified` timestamp, so `TimestampMismatchError` can't occur between collaborators), and theme-aware per-field presence highlights show who is editing which field. → [API README](erpnext_enhancements/api/README.md) and [public README](erpnext_enhancements/public/README.md#live-collaborative-editing-jscollab)
- **Custom Comments App** — a Vue 3 notes UI mounted on ~23 doctypes. → [public README](erpnext_enhancements/public/README.md#the-comments-app)
- **Contact / primary-contact / directory model** — denormalized primary contacts kept in sync both directions, plus an aggregated contacts/addresses directory with per-document exclusions. The directory *shows* related parties' people; Link Existing links only the open record, plus the job's own Customer (or an Opportunity's party) when the user ticks "Also add to …" (v1.575.0). → [script_migrations README](erpnext_enhancements/script_migrations/README.md) and `sync_contact.py`
- **QuickBooks Online sync** — OAuth2 → REST client → entity mapping → idempotent upsert → audit log, with CDC polling, webhooks, and retries. → [QuickBooks Online README](erpnext_enhancements/quickbooks_online/README.md)

## Installation

Install with the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app erpnext_enhancements <repo-url> --branch main
bench install-app erpnext_enhancements
```

Installing the app pulls in the Python dependencies declared in [`pyproject.toml`](pyproject.toml) (Google API + Gemini client libraries). Frappe itself is managed by bench.

After install, configure the integrations you need via their Single settings doctypes (see [External integrations](#external-integrations)). Detailed setup for the GA4 dashboard lives in the [Enhancements Core README](erpnext_enhancements/enhancements_core/README.md#google-analytics-4--search-console-dashboard).

> **HTTPS is required** for the Time Kiosk (geolocation, service workers, and PWA install only work over HTTPS; `localhost` is exempt).

## Development workflow

### Linting & formatting

This repo uses **pre-commit**. Install it once:

```bash
cd apps/erpnext_enhancements
pre-commit install
```

Configured hooks ([`.pre-commit-config.yaml`](.pre-commit-config.yaml)):

- **ruff** — Python lint + format. Note: format uses **tabs** for indentation and double quotes (`line-length = 110`); config in [`pyproject.toml`](pyproject.toml).
- **eslint** — JavaScript lint ([`.eslintrc`](.eslintrc)).
- **prettier** — formatting for JSON/CSS/Markdown/YAML.
- **pyupgrade** — modernizes Python syntax.
- **no-committed-secrets** — [`scripts/check_no_committed_secrets.py --staged`](scripts/check_no_committed_secrets.py) on the files you are committing.

### CI & releases

- **CI** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml) and [`ci-suites.yml`](.github/workflows/ci-suites.yml)) runs the standalone unit tests as two jobs, `unit-tests` and `unit-tests-2`. GitHub will not start a run from a workflow file over 500 KB, so since v1.926.1 the bench-free suites span both files, new steps go in `ci-suites.yml`, and `version-sync` fails any workflow file over 450,000 bytes. (The heavier Frappe integration-test job was removed in v0.2.9 — see the CHANGELOG — because it gated PRs on upstream/environment churn; the Frappe-dependent tests under `tests/` can still be run against a real bench locally.)
- **Committed secrets** is a hard gate in `ci.yml`, in two scopes. A PR runs **"No committed secrets (PR range)"**: the working tree plus every blob the PR adds (`--since origin/main`, intermediate commits included), because main's history was already gated as it landed. Every push to `main`, and a nightly schedule, run **"No committed secrets (full history)"**, the whole object database, with a cache of blobs already scanned clean that is discarded whenever the scanner's rules change. Old blobs that match a rule added later, and that nobody can edit, are listed by content hash in [`scripts/secret_scan_reviewed_blobs.txt`](scripts/secret_scan_reviewed_blobs.txt) once a person has read them; only the full-history run reads that list, and it never excuses a file in the tree. Run the PR check locally before pushing with `git fetch origin` then `python scripts/check_no_committed_secrets.py --since origin/main` (seconds: it reads the working tree and the branch's own commits, not every loose object in your clone); the pre-commit hook above runs it on staged files.
- **GitHub secret scanning and push protection** should be on for this repository, and as of 2026-12-04 they are **on**. They are repository settings, not code: a repository admin manages them under *Settings → Advanced Security → Secret Protection*, then *Push protection*. Both are free on a public repository; once the repository is private (December 10 or later) they need GitHub Secret Protection, a paid add-on, and switch off without it ([`infra/docs/private-repo.md`](infra/docs/private-repo.md)). Push protection refuses a push carrying a known provider's token before it reaches GitHub, which no CI job can do; the script above covers this app's own credential shapes, which GitHub's patterns do not know. Neither replaces the other.
- **Release** ([`.github/workflows/release.yml`](.github/workflows/release.yml)) tags and publishes a GitHub Release whenever a new `__version__` lands on `main`, using the matching `CHANGELOG.md` section as release notes. Because `main` deploys automatically to the Google Cloud bench VM, the Releases page is a 1:1 log of what is deployed.

### Running tests

Most tests under [`tests/`](erpnext_enhancements/tests/) require a real bench (`FrappeTestCase`):

```bash
bench --site <site> run-tests --app erpnext_enhancements
```

Many suites are deliberately **bench-free** — they install their own `frappe` stub in `setUpModule` (or are pure filesystem/algorithm checks) — and those are the ones CI runs. They split between `unittest` and `pytest`, and the split matters: `python -m unittest` silently collects *nothing* from pytest-style function tests and reports success, so a new bench-free pytest suite needs its own `python -m pytest` step, added to [`ci-suites.yml`](.github/workflows/ci-suites.yml). The authoritative list of what runs where is the two workflows, `ci.yml` and `ci-suites.yml`.

```bash
python -m unittest erpnext_enhancements.tests.test_doctype_modules -v      # bench-free, unittest
python -m pytest erpnext_enhancements/tests/test_quickbooks_online.py -q   # bench-free, pytest
python -m unittest test_sync_time_kiosk.py -v                              # bench-free, repo root
```

See [`docs/development.md`](docs/development.md) and the [tests README](erpnext_enhancements/tests/README.md).

## Conventions

- **Version bumping.** Bump the app version on every PR/deploy following semver. Three sources must stay in sync: [`erpnext_enhancements/__init__.py`](erpnext_enhancements/__init__.py) (`__version__`), [`package.json`](package.json) (`version`), and a new dated section in [`CHANGELOG.md`](CHANGELOG.md). The Release workflow verifies `__init__.py` and `package.json` agree.
- **Changelog.** Follows [Keep a Changelog](https://keepachangelog.com/); entries are detailed and explain *why* (the CHANGELOG is the best history of upstream-bug context for the Kanban/perf patches).
- **Migrated scripts.** Legacy database-stored Client/Server Scripts were ported into `script_migrations/` (server) and `public/js/*_migrated_scripts.js` (client) so they are version-controlled. The original DB scripts are being disabled as deploys land.
- **Indentation is mixed.** Frappe convention is **tabs** for Python, and most files follow it, but several files use 4-space indentation. **Match the existing file exactly** when editing (ruff/`tabnanny` will catch inconsistencies).
- **Public asset namespacing.** Per-module browser assets live under `public/{js,css}/<module>/` to avoid collisions after the app merge.
- **Defensive hooks.** Because `doc_events` fire during ERPNext's own test bootstrap (before this app's custom fields exist), custom-field reads use `getattr(obj, "field", None) or ""` and column-filtered queries guard with `frappe.db.has_column(...)`. Preserve these guards.

## Documentation index

**Every module directory carries its own README**, and that is the primary reference — it maps the module's files, DocTypes, and the decisions behind them.

- **Core & CRM:** [Enhancements Core](erpnext_enhancements/enhancements_core/README.md) · [CRM Enhancements](erpnext_enhancements/crm_enhancements/README.md) · [Project Enhancements](erpnext_enhancements/project_enhancements/README.md) · [Task Enhancements](erpnext_enhancements/task_enhancements/README.md)
- **Operations:** [Sapphire Maintenance](erpnext_enhancements/sapphire_maintenance/README.md) · [Fleet Maintenance](erpnext_enhancements/fleet_maintenance/README.md) · [Travel Management](erpnext_enhancements/travel_management/README.md) · [Asset Management](erpnext_enhancements/asset_management/README.md) · [Package Dispatch](erpnext_enhancements/package_dispatch/README.md) · [Carrier Tracking](erpnext_enhancements/carrier_tracking/README.md) · [Product Fulfillment](erpnext_enhancements/product_fulfillment/README.md) · [Estimating](erpnext_enhancements/estimating/README.md) · [Inventory Enhancements](erpnext_enhancements/inventory_enhancements/README.md) · [Workforce](erpnext_enhancements/workforce/README.md) · [HR Enhancements](erpnext_enhancements/hr_enhancements/README.md) · [Training](erpnext_enhancements/training/README.md) · [Knowledge Base](erpnext_enhancements/knowledge_base/README.md) · [Quality](erpnext_enhancements/quality/README.md)
- **Engineering & product:** [Water Engineering](erpnext_enhancements/water_engineering/README.md) · [Product Configurator](erpnext_enhancements/product_configurator/README.md) · [Process Documentation](erpnext_enhancements/process_documentation/README.md)
- **Finance:** [Stripe Payments](erpnext_enhancements/stripe_payments/README.md) · [Web Store](erpnext_enhancements/web_store/README.md) · [Portals](erpnext_enhancements/portals/README.md) · [QuickBooks Online](erpnext_enhancements/quickbooks_online/README.md) · [QuickBooks Time](erpnext_enhancements/quickbooks_time/README.md) · [Plaid Banking](erpnext_enhancements/plaid_banking/README.md) · [Accounting Intake](erpnext_enhancements/accounting_intake/README.md)
- **AI & integrations:** [AI Governance](erpnext_enhancements/ai_governance/README.md) · [Product Feedback](erpnext_enhancements/product_feedback/README.md) · [Design Review](erpnext_enhancements/design_review/README.md) · [Assistant Tools (MCP)](erpnext_enhancements/assistant_tools/README.md) · [Assistant Skills](erpnext_enhancements/data/README.md) · [Morning Briefing](erpnext_enhancements/morning_briefing/README.md) · [Integration Hub](erpnext_enhancements/integration_hub/README.md) · [Google Drive](erpnext_enhancements/google_drive/README.md) · [Google Calendar](erpnext_enhancements/google_calendar/README.md) · [Device Management](erpnext_enhancements/device_management/README.md) · [MDM Integration](erpnext_enhancements/mdm_integration/README.md) · [Offsite Backup](erpnext_enhancements/offsite_backup/README.md) · [Platform Updates](erpnext_enhancements/platform_updates/README.md) · [Claude Chat](erpnext_enhancements/claude_chat/README.md)
- **Dashboards:** [KPI Dashboards](erpnext_enhancements/kpi_dashboards/README.md) · [Custom HTML Blocks](erpnext_enhancements/custom_html_blocks/README.md) · [Workspace Sidebars](docs/workspace-sidebars.md)
- **Cross-cutting:** [Email design system](erpnext_enhancements/templates/emails/README.md) · [API endpoints](erpnext_enhancements/api/README.md) · [Utils](erpnext_enhancements/utils/README.md) · [Fixtures](erpnext_enhancements/fixtures/README.md) · [Patches](erpnext_enhancements/patches/README.md) · [Migrate-time setup](erpnext_enhancements/setup/README.md) · [Script migrations](erpnext_enhancements/script_migrations/README.md) · [Frontend assets](erpnext_enhancements/public/README.md) · [Time Kiosk PWA](erpnext_enhancements/www/README.md) · [Tests](erpnext_enhancements/tests/README.md)
- **Build/codegen tools:** [Contract template pipeline](scripts/contract_templates/README.md) · [Form layout generator](scripts/layout/README.md)
- **Guides & design docs:** [`docs/`](docs/README.md) — including [development.md](docs/development.md) (setup, tests, deploys) and [email-design-system.md](docs/email-design-system.md) (every email the app sends, and how to add one)
- **Planning:** [`PLAN.md`](PLAN.md) · [`work-items/`](work-items/) · [`decisions/OPEN-DECISIONS.md`](decisions/OPEN-DECISIONS.md) (business) · [`decisions/adr/`](decisions/adr/README.md) (engineering)
- **Reference:** [`CHANGELOG.md`](CHANGELOG.md) · [`hooks.py`](erpnext_enhancements/hooks.py) (annotated) · [`CLAUDE.md`](CLAUDE.md) and [`.claude/skills/`](.claude/skills/) (context for AI contributors)

## Contributing

1. Install pre-commit (above) and let it format your changes.
2. Bump the version in all three places and add a `CHANGELOG.md` entry.
3. Keep `hooks.py` and the relevant module README in sync when you add a customization.
4. Don't change executable behavior in a "docs only" change; don't remove the defensive fresh-DB guards.

## License

MIT — see [`license.txt`](license.txt).
