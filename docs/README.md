# Documentation index

Documentation for this app lives in two places, and knowing which is which saves time:

- **Next to the code.** Every module directory carries a `README.md` that maps its files,
  its DocTypes, and the decisions behind them. That is the primary reference — start there.
- **Here in `docs/`.** Cross-cutting design documents, subsystem deep-dives, and the
  migration runbooks.

The root [`README.md`](../README.md) has the module map and the full index of module
READMEs. [`CLAUDE.md`](../CLAUDE.md) carries the gotchas worth knowing before you touch
anything.

## In this directory

| Document | What's inside |
|---|---|
| [development.md](development.md) | Local setup, the three ways tests run, linting, deploys, and where a change goes |
| [KPI_DASHBOARD_DESIGN.md](KPI_DASHBOARD_DESIGN.md) | The full KPI catalogue: every metric, its definition, source doctypes, and target |
| [PRODUCT_CONFIGURATOR.md](PRODUCT_CONFIGURATOR.md) | The configure-to-order product model and its pricing rules |
| [FLEET_VEHICLE_MAINTENANCE.md](FLEET_VEHICLE_MAINTENANCE.md) | Fleet vehicle maintenance scheduling |
| [DOCUMENT_MERGE.md](DOCUMENT_MERGE.md) | Duplicate document merging and its fail-closed philosophy |
| [app-design-system.md](app-design-system.md) | The design system for the Desk's own screens: the `--sf-*` tokens in light and dark, pillars and value streams, type, shape, phone rules, and the form kit's components |
| [email-design-system.md](email-design-system.md) | The one email layout, its components and palette, how to add an email, and an inventory of every email the app sends |
| [email-editor.md](email-editor.md) | The email editor (v1.933.0): the `/desk/email-editor` page where the person who maintains the templates changes a personal template's or a campaign's words and pictures without HTML. What it refuses and why, why uploaded pictures are public and re-encoded, who can save, how placeholders survive the browser, and frappe's save-time sanitizer trap |
| [email-templates-plan.md](email-templates-plan.md) | Options for branded mass campaigns and a personal email template library (2026-12-15): what frappe, erpnext, the newsletter app and this app already do, how prod sends mail, deliverability and CAN-SPAM, the Gmail add-on route, starter templates and their merge fields, and the questions for the operations manager. Options only, nothing built |
| [smart-search-options.md](smart-search-options.md) | Options for a smarter Desk search (2026-12-17): how Ctrl+K, Global Search and link-field search behave on frappe 16.63.2, where they fail, cheap non-AI fixes, a permission-safe two-tier AI design (router to list-view filters, database-computed quick answers) with latency and cost, ranked features, a small phase 1, and the questions for the operations manager. Research only, nothing built |
| [print-design-system.md](print-design-system.md) | The chrome every printed document shares — the pillar stripe, wordmark, display face — how a format composes it, and why the font is a data URI |
| [supplier-returns.md](supplier-returns.md) | Sending something we bought back to the supplier: the steps, which ERPNext document each case uses and what it posts, how we know the money came back, what only a bench can prove, and the rehearsal for the production mirror |
| [data-normalization.md](data-normalization.md) | How phones, emails, websites, addresses and dates are stored and shown (E.164 with a comma extension, `(801) 555-0100 x123`, `10/14/2026 2:00 PM`), the conservative phone rule, the field registry and its exclusions, the dry-run report, and why fields are typed Phone/Email/URL only after the cleanup |
| [UX_QUICK_ENTRY_AND_FORM_LAYOUTS.md](UX_QUICK_ENTRY_AND_FORM_LAYOUTS.md) | Quick Entry and form-layout conventions |
| [planner-ux-redesign.md](planner-ux-redesign.md) | The approved redesign of the Project and Maintenance Planners as construction PM tools (2026-10-21): the usage audit, the operations manager's decisions, the five tabs, phone Today and Overview, where every current feature goes, and the 12-PR build plan. Design only |
| [attribution-runbook.md](attribution-runbook.md) | Lead attribution: the settings, the website ingress payload contract, and the one tickbox that turns enforcement off |
| [lead-triage-runbook.md](lead-triage-runbook.md) | Why every enquiry starts as a Lead, the Lead → Opportunity qualification path (and what happens to attribution), triage ownership, and the speed-to-lead SLA |
| [website-capture/](website-capture/) | The WordPress half of attribution: the capture script, the Fluent Forms field mapping, per-platform `utm_id` tagging |
| [website-capture/](website-capture/) | The WordPress half: the first-touch UTM mu-plugin, the Fluent Forms hidden fields and webhook mapping, and why a JS-injected field never reaches ERPNext |
| [website-commerce/plan.md](website-commerce/plan.md) | Plan for selling on the website: an SEO audit of the live site, what Google's Merchant Center, product markup, Universal Cart and UCP checkout need and whether we fit, WooCommerce versus an ERPNext-hosted checkout, how a web order becomes a Sales Order and Payment Entry that survives a deploy, the ERPNext customer portal as the shopper's only account (guest checkout, email-link sign-in, order and tracking pages, why ERPNext's stock portal pages stay off), the decisions the operations manager made on 2026-11-30, and the Google Shopping, free listings and ads steps for the E-Stop (signup credit rules, policy pages, the product feed from the ERPNext Item, conversion tracking) |
| [website-seo/](website-seo/) | Phase 1 of AI-assisted SEO: a read-only mu-plugin of Sapphire SEO abilities (content audit, page detail, site summary) built on Slim SEO, its WP Engine install guide, connecting Claude Code as `seo-agent`, and why that user must be a Contributor (as an Editor, Slim SEO's own abilities let it rewrite live SEO settings) |
| [error-log-runbook.md](error-log-runbook.md) | Every Error Log signature that no code change can fix — dead MDM credentials, missing Google grants, the SMTP relay IP, log retention — with the commands in Bash and PowerShell |
| [triton-framed-widget.md](triton-framed-widget.md) | The framed Triton widget (v1.802.0), the Desk's half: who gets which widget, how to run a pilot, how the frame is signed in, what the Desk does with each bridge message, and when the classic widget takes over |
| [triton-drive-picker-setup.md](triton-drive-picker-setup.md) | The Google Cloud and Workspace admin half of Triton chat attachments: which project, the two APIs, the referrer-restricted browser key (including the `docs.google.com` one everyone misses), the `drive.file` consent screen, where each value lands in ERPNext, why the Drive service account is not in this feature, and the security-review checklist |
| [google-chat-teardown.md](google-chat-teardown.md) | The half of the Google Chat removal the code cannot do: the console work to retire the Chat app, the Workspace Events subscriptions, Pub/Sub, the delegation grant and the IAM binding — none of it under Terraform — plus which project and which scopes must be left alone so Drive and Calendar keep working. Companion to [ADR 0011](../decisions/adr/0011-retire-google-chat-and-coworker-chat.md) |
| [field-photos-and-payroll-runbook.md](field-photos-and-payroll-runbook.md) | The job-photo capture gate, where photos are routed, and the payroll company's timesheet file |
| [kiosk-native-app-spike.md](kiosk-native-app-spike.md) | Why a browser cannot track location with the screen off, what a Capacitor shell with a background-location plugin would add and cost, and the decision gate before [WI-076](../work-items/WI-076-kiosk-native-app.md) is built. Design only |
| [bank-reconciliation-runbook.md](bank-reconciliation-runbook.md) | WI-043: the weekly statement CSV import and Bank Reconciliation Tool cycle for the eight company bank accounts, matching Stripe payouts to the `po_`-stamped Journal Entry, the month-end Bank Reconciliation Statement on the close, and bad-import recovery |
| [marketing-spend-runbook.md](marketing-spend-runbook.md) | Loading marketing spend, the value-stream dashboard, and the four KPIs that were measuring a dead column |
| [marketing-connectors-runbook.md](marketing-connectors-runbook.md) | The read-only Google Ads / Meta / LinkedIn spend connectors: registering each app, connecting with a read-only user, turning it on, and what each failure means |
| [marketing-platform-plan.md](marketing-platform-plan.md) | The `marketing/` module build plan: why WP-1 and WP-4 are starved of input, the platform approvals that are the real critical path, and the four phases |
| [marketing-platform-approvals.md](marketing-platform-approvals.md) | Phase 0: the six external approval packets, the pre-flight checklist, the quota sheet, and the LinkedIn filing order that a rejection makes expensive |
| [industry-type-proposal.md](industry-type-proposal.md) | Proposed keep/merge/retire list for the 89 Industry Type values, from live usage counts. A proposal — nothing executed |
| [opportunity-field-guide.md](opportunity-field-guide.md) | Field-by-field guide to the Opportunity form |
| [item-naming-schema.md](item-naming-schema.md) | The Item naming SOP, converted from the controlled DOCX — the seven name segments, the four code families, the approved category vocabulary, and the live checks that disagreed with it |
| [pick-routing-map-po-details.md](pick-routing-map-po-details.md) | Spike: three ways to show PO item detail on the Pick Routing Map, and why the inline one wins |
| [workspace-sidebars.md](workspace-sidebars.md) | The `Workspace Sidebar` records, and why Frappe's importable app-level directories may contain nothing but JSON |
| [pdf-generation.md](pdf-generation.md) | Why PDF generation fails on both backends, and the runbook to fix the host |
| [procurement-tracker-map.md](procurement-tracker-map.md) | The Project form's Procurement Tracker: what renders it, the chain SQL underneath, and where its status/quantity arithmetic lives |
| [stripe_surcharging_compliance.md](stripe_surcharging_compliance.md) | The surcharging compliance checklist gating OD-7 |
| [migration/](migration/) | Chart-of-accounts design, mapping workbooks, and the per-work-item apply runbooks |

## Planning and decisions

| Path | What's inside |
|---|---|
| [`../PLAN.md`](../PLAN.md) | The ERPNext migration master plan — dependency graph, critical path, work-item index, risk register |
| [`../work-items/`](../work-items/) | One file per `WI-xxx` work item: why, native-first check, scope, acceptance criteria, rollback |
| [`../decisions/OPEN-DECISIONS.md`](../decisions/OPEN-DECISIONS.md) | The `OD-n` register of open **business** decisions |
| [`../decisions/adr/`](../decisions/adr/) | Architecture decision records — why the codebase is built the way it is |

## Keeping documentation accurate

Every change bumps the version and adds a `CHANGELOG.md` entry. Beyond that:

- A new file needs a row in its module README's file map.
- A new customization needs a line in `hooks.py` **and** an entry in the owning module's
  README.
- A new patch needs a row in [`patches/README.md`](../erpnext_enhancements/patches/README.md)
  and a line in `patches.txt`.
- A decision that a future reader would find surprising needs an ADR.
