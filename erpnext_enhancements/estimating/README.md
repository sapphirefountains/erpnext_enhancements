# Estimating

Sapphire's estimating tool: an **Estimate** is priced lines grouped by phase, built quickly from a
set of value streams, and it issues a native draft **Quotation**. This is milestone 1 of the full
concept the operations manager chose at the 2026-11-19 Weekly Operations Review (Estimate → schedule of values → pay
applications with percent-complete billing). The plan is the ERPNext task tree **TASK-2026-02056**;
the decisions it follows are TASK-2026-02149 (D15–D18, the Estimator role and the cost wall), the
2026-11-04 concept page and the v2 mockups (keep it simple, no toggle wall, every screen usable on a
phone).

Milestone 2 adds the **Schedule of Values** and the **Pay Application** (G702/G703, retainage stepping
down per D16, change orders), below; B9 adds **retainage release and the final application**. The
Sales Invoice with retainage receivable comes in a later release; the G702/G703 print formats and
the portal spreadsheet are B6, and percent-complete accounting (off until the CPA confirms it) is
below. Three progress-billing reports sit on the Project Enhancements workspace, below.

## How a price is made

One engine, [`estimate_math.py`](estimate_math.py) (no frappe; its docstring has the model and the
reasons), with a line-for-line browser twin in
[`public/js/estimating/estimate_math.js`](../public/js/estimating/estimate_math.js). Both are held to
the same cases in [`tests/data/estimate_math_cases.json`](../tests/data/estimate_math_cases.json).

```
cost          = qty x unit cost  (+ use tax on material and equipment)
                                 (x labor burden multiplier on labor: payroll taxes, insurance, benefits)
cost of work  = cost + markup by cost type                      (no markup on labor)
price         = cost of work + contingency + insurance + fee   (each a share of the cost of work)
commission    = price x commission %                            (internal: out of the margin)
```

The **labor burden and insurance are multipliers** (the operations manager and the CEO, 2026-12-09): 1.50
means an hour costs 1.50 times its labor cost, 1.02 means insurance adds 2% of the cost of work, and blank
or 1 means none. Everything else is a percent. The engine turns a multiplier into the percent it adds
(`estimate_math.factor_pct`), so the arithmetic is the same; a line's or phase's insurance override is a
multiplier too. Each has a band (`estimate_math.FACTOR_BANDS`): the labor burden 1 to 3, insurance 1 to
1.25. `factor_problem` refuses a value outside it, one with a `%`, or anything that is not a plain decimal
(a True, a NaN, "0x1"), saying what to type ("type 1.02 for 2%"): the server on save, the form and the
editor as it is typed, and the Lines and Phase totals grids clear a refused override. The band cannot catch
every misread (insurance of 1.2 meant as 1.2% is inside it and adds 20%), so `factor_readout` shows what a
multiplier adds beside both form fields and the editor's insurance override, as it is typed ("= 20% added").
The two form fields are Float controls, and `ControlFloat.parse` turns "2%" into 2 before any form handler
sees it; `estimate.js` reads the raw text from the input (`watch_factor_inputs`), refuses a `%` and clears
the field. A value set some other way (the API, Data Import) reaches only the server's check, which sees
the number, not a `%`.

The labor burden counts as cost, so the margin shown is after it, and the profit on labor comes from
the fee and the other estimate-level rates (the operations manager, 2026-12-08). Markup, contingency,
insurance, fee and commission resolve **line → phase → parent phase → estimate** (D15; a line's markup
not on labor, a phase only the last four); the labor burden, use tax and labor cost per hour are the
estimate's alone. The estimate's rates are copied
from the **Estimate Rate Card** when it is made, so a later edit to the card never reprices a quote
already sent. A blank override inherits; `0` is a real rate.

## The form (the owner's review, 2026-12-08)

- **The rates are set once, at the top**, in three headed columns (the 2026-12-09 meeting: one style,
  closer together): *Labor and Tax* (labor cost per hour, labor burden multiplier, use tax), *Markup by
  Cost Type* (material, equipment, subcontractor, expense) and *Added to the Price* (contingency,
  insurance multiplier, fee, commission). The Value streams block above it shares the style and the
  tighter spacing (`estimate.js` tags both sections `.sf-est-entry`; the editor's stylesheet styles
  them). Open on a desktop and folded on a phone. Per-line overrides stay possible under a line's MORE,
  and per-phase ones in the Phase totals table, but nothing asks for them. Every label carries its
  unit: `%`, "Multiplier", or "per Hour".
- **One rate card, Standard, hidden from the form** (the 2026-12-09 meeting). Every new estimate is
  set to the default card and copies its rates once; the estimate's own rates stay editable. The card's
  rates are entered by hand in the Desk (Estimate Rate Card > Standard), never by a patch: the repository
  is public, so no company rate is written into it.
- **An opportunity or a project, never both** (the 2026-12-09 meeting). A new job's estimate links its
  opportunity; one on a project is a change order, and the project field says so. Picking one locks the
  other on the form, and the controller refuses both on a new estimate or when a link changes. An older
  estimate with both saves as it is until a link is touched, and its New Revision keeps the two. A
  Schedule of Values from an opportunity estimate bills the project made from that deal
  (`api/estimating._billed_project`), and refuses when there is none yet or more than one.
- **Labor takes a burden, not a markup** (the operations manager, 2026-12-08: "counts as cost"). One
  field, *Labor Burden Multiplier* (`labor_burden_factor`; until v1.895.0 the percent `labor_burden_pct`,
  now hidden): a labor line's cost is hours × labor cost per hour × the multiplier, so the margin shown is
  after the burden. Labor takes no markup, not even a line's own
  override (MORE hides it on a labor line); the profit on labor comes from the fee and the other
  estimate-level rates. The old `markup_labor` stays as a hidden column; patch `estimate_labor_burden`
  moved each stored value to the burden, re-storing an estimate's figures only when its total stays the
  same to the cent (it does at the same percent: only cost and margin move). Both engines and
  `estimate_math_cases.json` changed together.
- **Lines are edited in one place.** The lines' own table is hidden; the editor is the only view of them.
  The phase table under the editor is **Phase totals** (it still holds each phase's customer-facing
  scope and its overrides).
- **The lines are a table at a desktop width.** Totals and the readiness check sit beside the lines only
  when the editor is wider than 1200px; narrower, they go under the lines, so the lines column keeps the
  820px its table needs. Below that the rows become labelled cards, as before, for a phone.
- **Cost is broken down by type in Totals:** Material and Labor always, Equipment, Subcontract and
  Expense only when they carry a cost (`editor.cost_breakdown`).
- **Value streams, not a job kind.** The estimate ticks every stream the job covers: Design, Build,
  Event, Custom Panel, Product. Rental was taken off on 2026-12-09: `stream_rental` is hidden, never
  deleted, and stays in `rules.STREAMS` so an older estimate that has it keeps its phases and job kind
  (none had it on either site). Each tick adds the phases of that stream's template, each
  phase once (Design's 100 before Build's; `rules.stream_phases`, twinned in the editor). A tick
  removes nothing. Unticking takes away only that stream's own phases that no ticked stream lists, hold
  no line (in them or a stage under them), carry no override and still read as the template wrote them,
  so a phase added or edited by hand stays whatever its number (`editor.stream_phase_changes`). A shared
  phase that nobody edited takes the first ticked stream's text, in stream order, never tick order.
  Templates add **phases only**: the "tick what this job needs" checklist and Apply Template are gone.
  `job_kind` stays, hidden, set from the streams on every save (`rules.job_kind_for`) for list filters,
  the band's stripe and the quotation's tax rule: Product only when nothing that improves real property
  is ticked with it. Unticking the last stream clears it.
- **Every phase has + ADD LINE under it**, and a phase with no line yet is drawn open, so it shows.
- **The description suggests names, per phase.** Focused and empty, it lists the phase's top
  suggestions; typing searches them; free text is always allowed. They come from the templates' lines
  and the descriptions already used on estimates in that phase, one per name whatever its case, most
  used first, the ticked streams' first (`rules.line_suggestions`, `api/estimating.stream_setup`,
  `editor.suggestions_for`). Picking one, or typing one out, fills its cost type, code and unit, but
  only on a line with no cost code yet, and the labor rate only on a labor line with no sheet price
  (`editor.labor_rate_fill`). A suggestion whose code the catalog refuses is not offered. The point is one name for one thing across estimators: the owner
  works from descriptions, not cost codes.
- **Suggestions follow what a phase is called, not its number** (the 2026-12-10 meeting). Each
  suggestion carries the phase labels it was seen under, the template's or the estimate's own, and its
  code's catalog title; the editor offers it under a phase whose label matches (`rules.labels_match`, twin
  `editor.labels_match`, held to `tests/data/phase_label_cases.json`). The measure is the share of the
  shorter label's words found in the longer (`rules.label_score`), joining words ignored, "prep" and
  "preparation" one word. Under one number half the words is enough ("Site preparation" takes "Groundwork
  and prep"); across numbers two labels of two or more words must share two, so the default 100 "Design
  and planning", 120 "Schematic design" and 130 "Design development" stay apart, as do "Mechanical room"
  and "Mechanical and electrical". So an estimate that renamed 500 to "Electrical and controls" is offered
  the Build template's "600 Controls and electrical" lines there, and never its "500 Mechanical room" ones
  ("Water treatment equipment" was, at the demo). No two default labels match each other, so a phase that
  keeps its default label is offered what was seen under that label at its number, and its parent's, as
  before; not a line of its number seen under another name (another estimate's renamed phase, or Custom
  Panel's 700 "Delivery and start-up" under Build's "Features and finishes", and its 600 "Panel build"
  under Build's "Controls and electrical": "Control panel enclosure" and "Wiring connections" stay with
  Build, while a line both templates have, "Control panel build and programming", is offered to both). A cost code's title brings a
  line in from another number only when it holds every word of the label (`editor.title_names`; the
  one-word title "Design" otherwise mixed the design stages). A server older than this sends no labels, so
  the editor falls back to the number.
- **A custom line can wait for review** (the 2026-12-10 meeting), behind **Estimating Settings**
  `custom_line_review`, off by default. A custom line is one whose description is in no enabled
  template; with the switch on, saving it marks it **Needs Review** (`rules.review_status`,
  `Estimate.set_review_status`), shown as a "custom: needs review" tag on its row. Finance or a project
  manager (`rules.REVIEW_ROLES`, and they must be able to open the estimate) opens MORE > REVIEW CUSTOM
  LINE and approves it as a **one-off**, or **adds it to a template** under the template phase whose name
  matches the line's phase (`rules.catalog_phase`; never the job's quantity or cost), so it is suggested
  next time (`api/estimating.review_custom_line`, which writes the line's three review fields only). The
  status is the server's on every save, never the browser's; changing an approved line's description sends
  it back for review; a new revision keeps every review. Only a line marked Needs Review is reviewed, whatever
  the switch says now: a line flagged while it was on keeps its chip and its button after it is turned
  off, so it can still be settled (`editor.review_offered`, v1.900.1). `custom_line_notice` (off, and only with the
  review on) adds a bell notice in the Desk to the reviewers who can open estimates: type Alert, which
  frappe never emails. The operations manager decides before either is switched on.
- **A project's estimate is a change order request** (the 2026-12-10 meeting). It is the draft proposal:
  revised with New Revision (each revision frozen as it was quoted) and sent as its Quotation. Change
  Order Request > **Approved: Make Change Order** asks how the customer approved and the cause, then
  makes the project's **Change Order** at the estimate's total (its description the title, its scope
  addendum the priced phases, its cost basis the estimate and revision), records the customer's approval
  on it through `api/change_order.record_customer_approval`, and marks the estimate **Approved** with a
  link to it (`api/estimating.decide_change_order_request`). The project manager approves and locks the
  change order on its own form, as before; once it is locked it joins the project's locked schedule of
  values by itself (v1.909.0), or through Add Approved Change Orders if the schedule was still a draft
  then. **Not Approved** records the reason; New Revision then makes the next try and
  the turned-down revision keeps its status. Both decided statuses freeze the estimate like Superseded,
  an Approved one is never revised, and the Quotes overview reads them as accepted and rejected. Neither
  makes a Schedule of Values (`rules.schedule_refusal`): a Not Approved one has nothing to bill, and an
  Approved one's change order reaches the project's schedule as a change-order row, so a second
  schedule would bill it twice. A request is decided from Draft, Issued or Accepted
  (`rules.UNDECIDED_STATUSES`), under a row lock so two tabs cannot each make a change order. Making
  the change order needs Change Order create and submit (a Projects Manager or Project Manager role); on
  production every Estimator, Finance Team and Executive Team user has one, checked 2026-12-10.
- **An estimate opens on its latest revision.** Opening a superseded revision (or a turned-down change order
  request that was revised) goes to the newest one in
  its chain (`editor.follow_latest`; the route is replaced, so Back leaves the estimate instead of
  bouncing). It never redirects a page reached by Back or Forward (each opening stamps its history
  entry), never after the user has left the page, and once per opening. The **Revision** list on the
  Lines card reaches every earlier, frozen revision through its OPEN button; one picked there stays open
  (remembered per tab), as does the one New Revision just replaced, and it replaced View > Previous
  Revision. The chain is `previous_revision` walked back, then forward (`rules.revision_chain`,
  `api/estimating.revisions`); the newest is named only when the user can read it.
- **Preview the quotation before issuing it.** PREVIEW QUOTATION (the editor's bar, and Actions) builds
  the Quotation exactly as Issue would, in memory, from the estimate's draft Quotation when it has one
  (its number and terms) or a new one numbered "Not issued", and shows its "Quotation - Sapphire" print
  in a sandboxed frame (`api/estimating.preview_quotation`). No Quotation or EST-SCOPE price is saved:
  the build runs inside a savepoint that is rolled back. Printview's Access Log row (a deferred insert)
  and any `after_commit` callback outlive it. A line priced at nothing is a warning there, where Issue
  refuses it. The buttons show only to someone who may read Quotations, and the preview's own button
  issues only for someone who may create them.
- **Issue Quotation stays in view.** It is styled primary, so the two-button toolbar (`form_toolbar.js`)
  keeps it instead of folding it into Actions.
- **A quotation line shows its phase.** Lines issued from an estimate read "700 Start-up and training",
  not "EST-SCOPE: 700 Start-up and training": `scope_item_title.js` wraps ERPNext's Item link
  formatter for that one Item. The item code is still EST-SCOPE, and the print already used the name.

## Phases

Phases are the integers `Task.custom_phase_number` already carries. A design-build job's design
stages are **110 Predesign, 120 Schematic design, 130 Design development, 140 Construction
documents**, nested inside **100 Design and planning**; construction is 200 to 700. A job with no
phases (an event) leaves every line at phase 0, and each line is its own line on the quotation.

## Activity codes (Fountain Cost Codes, v1.901.0)

Phases are Sapphire's own and are **not** part of the cost coding (the operations manager, 2026-12-10).
The Fountain Cost Codes are a separate **activity code** on each line: `activity_code` on Estimate Line
and Estimate Template Line, one of the 18 codes in `quality/cost_codes.ACTIVITY_CODES` (000 General
Conditions / Project Management to 990 Service & Maintenance). The design and its choices are in
[`docs/fountain-cost-codes.md`](../../docs/fountain-cost-codes.md), section 0.

- **Three-digit text, not a number.** `000` is a real code, and a number field would store it as 0,
  which is "no phase" everywhere else in this module. "50" or "0" typed are saved as `050` and `000`
  (`rules.normalize_activity`), and anything not on the list is refused on save, as a cost code is
  (`rules.activity_problem`). **970 Rework is refused** on an estimate and a template: it is job cost only.
- **Blank is allowed and counted** (D4): the readiness card shows "Activity code on every line", a warning
  that never blocks Issue Quotation.
- **The combined code `600-E`** is the activity and the cost type's letter (Labor L, Material M,
  Equipment E, Subcontract S, Expense O, shown as "Other (O)"). It is computed where it is shown, the tag
  line and the report, and never stored (D3).
- **A cost code suggests an activity, never a phase** (C5). Each catalog code has a home activity
  (`cost_codes.HOME_ACTIVITY`): picking a code, or a suggestion, fills a *blank* activity only. A line coded
  outside its code's home gets a soft note on its tag line, never a refusal. Project management and
  supervision are 000 (C4).
- **Where it travels:** a picked suggestion carries the activity used most with the cost type, code and unit
  it suggests, else the template line's when the template has that same type, code and unit, else none and
  the code's home activity fills it (`rules.line_suggestions`, `stream_setup`; v1.903.1). `stream_setup`
  counts each activity but limits the count to 5000 descriptions with their type, code and unit, never to
  rows per activity (`MAX_USED_DESCRIPTIONS`). A new revision copies it with the line; a reviewed
  custom line added to a template keeps it (`_add_to_template`). Nothing on the server fills it from the
  code, so a saved estimate never changes under someone.
- **The Schedule of Values and pay applications stay by phase and cost type** (D2), with their "5.1"
  item numbers; the quotation's rows are still phases.
- **The seeded templates are coded** (`data/estimate_templates.json`, a seventh value on each line):
  every line of the four build templates, and in Event and Rental only travel, delivery and teardown
  (200). On an existing site `patches/estimate_template_activity_codes.py` codes a template line only
  while it is blank and still matches its seed row; it writes nothing else and comments on what it skipped.

**Estimate Budget by Activity** (Script Report, reference doctype Estimate, the four roles that report
on it): one estimate's lines by activity and cost type, the phases they sit in alongside, with lines,
lines missing cost, cost, price and share of price; "Not coded" last. A line by others counts nowhere, as
in the estimate's totals. The rows are `rules.activity_budget_rows`, in whole cents, with the report's
own total row. **Cost is read only behind `has_permlevel_access_to`** on the estimate: a Script Report
runs server-side, where field-level checks do not reach, so without permlevel 1 read the report never
reads `cost_amount` and shows no Cost column. It is the budget side of job cost; the actual side waits
for purchases and timesheets to carry the code.

## Who sees what

Cost, markup, margin, commission and every rate are at **permlevel 1**, readable only by
**Estimator, Finance Team, Executive Team and System Manager** (TASK-2026-02149). In milestone 1 those
four roles are also the only ones that can open an Estimate, a template or a rate card at all. The
Quotation carries one price per phase and never a cost.

**The Estimator role is meant to be paired with a selling role** (Sales User or Sales Manager). On its
own it grants nothing outside this module: issuing a Quotation needs Quotation create, and the form's
Account, Opportunity and Project pickers need read on those doctypes.

## File map

| File | Purpose | Wiring |
|---|---|---|
| `estimate_math.py` | The pricing engine: `price_line`, `price_estimate`, `backfill_unit_cost` (cost from a sheet price, the operations manager 2026-11-06), banker's rounding, D15 rate resolution. Pure | the Estimate controller; twin in `public/js/estimating/estimate_math.js` |
| `rules.py` | Cost codes checked against `quality/cost_codes.py` (FEE and `01 2116` refused: computed), activity codes (normalized, checked, the combined code, the soft note, the budget rollup), default phase labels, missing phase rows, and the Quotation's rows (one per phase, allowances named, "by others" as exclusions). Pure | the controller, `api/estimating.py`, the activity report |
| `report/estimate_budget_by_activity/` | **Estimate Budget by Activity**: one estimate by activity and cost type; cost only with permlevel 1 read | Script Report |
| `doctype/estimate/` | **Estimate** (`EST-.YY.-.####`): header, rates, phases, lines, totals; every save prices it again. Status Draft → Issued → Superseded (a superseded revision is read-only); a change order request also Approved or Not Approved, both frozen, Approved linking its Change Order. `estimate.js` mounts the lines editor and holds the change order request buttons | form; `api/estimating.py` |
| `doctype/estimating_settings/` | **Estimating Settings** (Single): `custom_line_review` and `custom_line_notice`, both off. System Manager writes it; `review_switches()` reads it, both off when it cannot be read | `Estimate.set_review_status`, `stream_setup` |
| `doctype/estimate_line/`, `doctype/estimate_phase/` | Child tables: a priced line (inputs, overrides, every computed amount, its custom-line review) and a phase (label, customer-facing scope, overrides, totals) | Estimate |
| `doctype/estimate_rate_card/` | Markup by cost type, contingency, insurance, fee, commission, use tax, labor cost per hour. One default | copied onto new Estimates |
| `doctype/estimate_template/` (+ `_phase`, `_line`) | A value stream's phases, and the line descriptions suggested in each. One enabled template per `value_stream`; ticking the stream on an Estimate adds its phases (the checklist dialog of concept card 10 is gone, 2026-12-08) | `api/estimating.stream_setup`, the editor's `apply_streams` |
| `data/estimate_templates.json` | The seeded templates: Design, Build, Custom Panel, Event and Rental, one per value stream, and Design-Build (no stream; kept for estimates made from it). No prices | `patches/seed_estimate_templates.py`, `patches/estimate_value_streams.py` |
| `seed.py` | What the seed patches create (EST-SCOPE, its name, its zero price) and `run`, the never-raise wrapper they share | `patches/seed_estimate_*`, `api/estimating.py` |
| `links.py` | `on_trash` for both sides of the Estimate ↔ Quotation link, so either can be deleted first | Quotation `doc_events`; `Estimate.on_trash` |
| `../api/estimating.py` | `issue_quotation` (POST), `preview_quotation` (POST), `revisions` (GET), `new_revision` (POST), `cost_codes` (GET), `stream_setup` (GET: the value streams' templates, the per-phase description suggestions with their phase labels, and the review switch), `review_custom_line` (POST), `decide_change_order_request` (POST) | the form and the editor |
| `../public/js/estimating/scope_item_title.js` | Global (`erpnext_enhancements.bundle.js`): ERPNext's Item link formatter shows a quotation line's `EST-SCOPE` as its phase, `item_name`, not `EST-SCOPE: <phase>` | every Quotation grid and list |
| `../public/js/estimating/editor.js` | The lines editor (the v2 "Estimate2" board): phases that start folded (a short estimate opens whole, a long one only its first phase with a line still needing a cost), one tag line per row (cost type and code; their editors are under MORE), line rows that become cards under 720px, back-fill from price, totals and the "ready to accept" checks, sticky Save / Issue Quotation | `estimate_editor.bundle.js` + `.css`, loaded by `estimate.js` |
| `../public/js/estimating/opportunity_estimate.js` | Create > Estimate and View > Estimates on an Opportunity, for the roles that may | `doctype_js` Opportunity |

## Seeded on migrate

| Patch | What |
|---|---|
| `seed_estimator_role` (pre) | The **Estimator** role. Granted to nobody |
| `seed_estimate_rate_card` | One empty default **Standard** rate card, every rate 0 (the repo is public; Finance types the rates). Skipped when any card exists |
| `seed_estimate_templates` | The templates, insert-only by name |
| `estimate_value_streams` | The Design and Rental templates, a `value_stream` on the seeded ones lacking it, and an older estimate's streams ticked from its job kind (v1.892.0) |
| `estimate_template_activity_codes` (v1.901.0) | Each seeded template line's activity code, only where it is blank and the line still matches its seed row (phase, description, cost type, code); a line edited or added since is left blank and named in a comment on its template. Writes nothing else. Approved by the operations manager, 2026-12-10 |
| `seed_estimate_scope_item` | Item **EST-SCOPE** (`SERVICE, ESTIMATE SCOPE`, non-stock, sales only, unit Unit) that every Quotation line uses, and a **0 Item Price** for it on the default selling price list |
| `estimate_labor_burden` (v1.891.0) | Each stored `markup_labor` moves to `labor_burden_pct`, on rate cards and estimates; an estimate's figures are re-stored only when its total stays the same to the cent, else it is left alone and named in the Error Log |
| `estimate_rate_multipliers` (v1.895.0) | The labor burden and insurance percents become multipliers (`1 + pct/100`) on estimates, with their insurance overrides; a rate card value above 1 and inside the field's band (burden up to 3, insurance up to 1.25) is taken as a multiplier already; overrides convert once, and a skipped estimate's are named in the Error Log. Re-stores an estimate only when every line, phase and the total stay the same to the cent. Rule confirmed by the operations manager, 2026-12-09 |

Plus the fixture Custom Field `Quotation.custom_estimate` (read-only Link back to the Estimate).

**No seed step can abort the migrate** ([`seed.py`](seed.py) `run`): a failure is rolled back and logged
as one "Estimating seed: <step>" Error Log that says what to do by hand.

## Careful about

- **The deal link is `Quotation.custom_source_opportunity`, never `Quotation.opportunity`**, which
  drives and freezes the Opportunity's own status; the product configurator made the same choice.
- **No sales tax on a build quotation**: use tax is a cost inside the line prices (concept card 14).
  Only a Product job takes the company's default tax template.
- **A draft Quotation is refreshed in place; a submitted or cancelled one is never touched**, so
  issuing again after a change makes a new draft.
- **The editor never redraws under your finger.** Edits update numbers in place; a redraw waits a tick
  and restores focus, and the form script's table-view handlers stand by while the editor writes.
- **A selling Pricing Rule never reprices an estimate's quotation** (`ignore_pricing_rule = 1`), and a
  "valid until" already in the past is dropped rather than refused by ERPNext. A new revision is dated
  today and takes over the old revision's draft quotation, so issuing refreshes it instead of leaving
  a second draft behind.
- **Taxes can come back on a later Desk save of the quotation** if a Tax Rule or "Add Taxes from Taxes
  and Charges Template" is ever turned on (both off on prod, 2026-11-19): `taxes_and_charges` is
  refilled from the customer in validate and the flag that stops it is not saved.
- **EST-SCOPE keeps a 0 list price.** Prod auto-inserts a missing Item Price from the first
  transaction's rate, which would make the first phase price ever issued the item's list price. The
  seed puts a 0 price on the default list and Issue Quotation adds one on any other list before the
  insert; a 0 list price never overrides a line's own rate. The rows get their rate only after
  `set_missing_values`: ERPNext's `insert_item_price` runs there and skips only a row with no rate.
- **An Estimate and its Quotation Link each other**, so `delete_doc` would refuse both. The `on_trash`
  hooks in `links.py` clear the pointing field first (`on_trash` runs before the link check), so either
  can go first.
- **Issue and New Revision check the form is clean after saving.** `frm.save()` at v16 resolves even
  when the server refused the save, so "it resolved" proves nothing.
- **Line `amount`, `unit_price` and `sheet_price`, and Phase `amount`, are permlevel 0.** Fine while
  only the four cost roles can open an Estimate. The 2026-09-25 rule (labor hours shown without price)
  needs permlevel work on them before sales or project roles are given read access.
- **The form script checks the bundle's API level** (`REQUIRED_EDITOR_LEVEL` = bundle `VERSION`), so a
  tab open across a deploy says "reload" instead of throwing. Bump both together, and the Estimate Rate
  Card form's copy. The activity list (`editor.ACTIVITY_CODES`, `REFUSED_ACTIVITIES`) travels in the
  bundle, so a change to it bumps the level too; `scripts/test_estimate_math.mjs` pins the list to the
  level and fails until you do.
- **The editor's stylesheet is checked too.** frappe resolves a stylesheet that failed to load as well as
  one that loaded, so during a deploy's asset rebuild the editor would draw unstyled. The stylesheet sets
  `--sf-est-css: 1` on `.sf-est`, and both form scripts (Estimate, Pay Application) probe it after the
  require and show a "reload" note when it is missing. The probe also needs sf_kit's stylesheet
  (an `.sf-btn` must measure 44px), since the editor's buttons, cards and chips are sf_kit's.
- **The three forms open under the app design system's navy head band** (v1.879.0). The band shows the
  record's title, its number and status, and its main links, with a Build stripe (Rent for an Event
  estimate). It is drawn by `sf_form_band.bundle.js` from `refresh`, never writes to the record, and
  is gated on `REQUIRED_BAND_LEVEL` = the bundle's `VERSION`. See "The form head band" in
  `docs/app-design-system.md`; `scripts/test_form_band.mjs` holds it.
- **The editors are on the `--sf-*` tokens** (v1.879.0): sf_kit buttons, cards and chips, square, no
  shadows, both themes. Keep it that way: `scripts/test_form_band.mjs` fails the build on a literal
  color, a shadow, a Desk variable or a non-token radius in either editor stylesheet.

## Schedule of Values and Pay Application (milestone 2)

**Schedule of Values** (`SOV-.YY.-.####`): the contract broken into the lines the customer signed. Its
form opens on the **Lines** tab: the lines, the contract sum and the reconciliation; the retainage
step-down, stored materials, milestones and billing mode are on the **Billing Terms** tab, and where it
came from (estimate, contract, company) is a folded section there (the 2026-12-10 meeting).
Typed by hand, or filled once from an Estimate (Create > Schedule of Values: one row per phase and cost
type, or one per line). **It carries no cost and no markup field at all**: it goes to a general
contractor, and a field that exists is one export away from leaving the building. It locks when its
lines equal the contract sum; once locked only change-order rows can join, and it unlocks only before
anything is certified. Each row has a `line_key` minted once (`quality.stable_keys`). Each row also
stores its phase's label, `phase_label`, copied from the estimate with the schedule and onto each pay
application line (v1.901.0), so the pay application editor and Billed vs Scheduled title a group with the
name the estimate gave the phase. Before, both used the *default* label for the number, so a renamed
phase showed under the wrong name. Rows made earlier read the estimate's labels when drawn
(`schedule_of_values.estimate_phase_labels`, the pay application's `onload`).

**Pay Application** (`PAY-.YY.-.####`, submittable): one period's billing. Start Pay Application on a
locked schedule; the project manager types **this period's percent** per line on site and sends it to
accounting; accounting checks the amount due and **certifies** (submits). Milestone billing bills a
milestone's percent of every line.

The arithmetic is [`pay_app_math.py`](pay_app_math.py) (no frappe; its docstring has the model), with
a browser twin [`public/js/estimating/pay_app_math.js`](../public/js/estimating/pay_app_math.js) held
to [`tests/data/pay_app_math_cases.json`](../tests/data/pay_app_math_cases.json):

```
D from previous      = earlier applications' WORK completed   (not their G: stored is a balance)
E this period        = C x this period's %                     (the percent left closes the line)
G completed + stored = D + E + F            retainage = held before + E x work % now - released
                                                         + F x stored %
G702 line 7          = what earlier applications were CERTIFIED for (a short one carries forward)
```

### Change orders that add, change or remove lines (v1.909.0)

The operations manager asked for change orders to be simple and to take scope off as well as add it.
**Raise a Change Order** (the Actions menu of a locked schedule, and a button in its reconciliation
panel) opens one dialog: a reason, an optional cause, and a card per line with **Keep / Change /
Remove**. Change takes the line's new amount; **Add a new line** takes a description and an amount.
Additions, deductions and the net add up live as they are typed. It makes a draft **Change Order** with
the picked lines in its **Schedule of Values Changes** table (`Change Order Line`) and opens it; the
change order then goes through the approvals it always had (the project manager's, the customer's,
then submit). Over six lines, a search box narrows the cards, so it works on a phone.

- **Approving it changes the schedule.** Change Order `on_submit` (`links.apply_approved_change_order`)
  saves the project's schedule, and the schedule's `validate` (`apply_change_orders`) rebuilds every
  line from the approved change orders of the schedule: a changed line moves by its amount, a removed
  line goes to 0 and is marked **Removed**, an added line becomes a change-order row numbered
  `CO-03` (or `CO-03.1`, `CO-03.2` when one change order adds several). **A row is never deleted.**
  Each line stores the change in `co_adjustment` and the change orders in `changed_by`; the schedule
  keeps a read-only **Change Log** (`Schedule of Values Change`), one row per change. Canceling the
  change order takes its changes back off the same way.
- **The contract sum.** Line 2, the net change by change orders, is now the change-order rows plus the
  changes made to the original lines. The reconciliation's first figure is the lines *as signed*, so the
  lock rule (lines equal the contract sum) still holds.
- **A line never goes below what has been billed on it, retainage included.** This is refused, never
  clipped: a change order is a figure the customer signs, so the system does not quietly sign a
  different one. Going down to *exactly* the billed amount is allowed. Remove on a line with billing
  is refused, and the message names the Change that takes off the part not billed yet. The check runs
  when the change order is saved and again when it is applied, because a pay application can be
  certified in between.
- **Nor past nothing, and a removed line stays at exactly nothing.** These rules and the floor hold for
  every line whose value moves, not only the lines a new change order touches
  (`sov_changes.standing_refusals`). So canceling an older change order while a later one still changes
  the same line is refused when it would leave the line below what was billed, below zero, or "removed"
  at something, and the message names the later change order to cancel first. A cancel that leaves the
  lines sound goes through.
- **What the customer approved is what is applied.** Once the customer's approval is recorded, a later
  edit that changes any line or amount is refused until the approval is revoked and recorded again,
  whoever saves it: the project manager's approval and the submit are compared too.
- **Certify and a change order's approval or cancel lock the schedule in the same order** (its row,
  then its lines, through `frappe.get_doc(..., for_update=True)`), so a certify never bills past a
  change order that committed a moment earlier, and the two cannot deadlock.
- **The schedule must be locked**, and stays locked while any submitted change order has changed it
  (Unlock refuses and names them). A work-by-others line cannot be changed, since it is worth nothing
  on the schedule.
- **A change order with no lines is still a lump sum**, as before. It now joins a locked schedule on
  its own when it is submitted (the same row Add Approved Change Orders makes), so nobody has to press
  that button. Add Approved Change Orders skips the line-based ones.
- **On the pay application** a line carries the value it had on the last day of the period: a change
  order approved later counts from the next application. A removed line is read-only in the editor
  and tagged **Removed by change order**; a changed one is tagged with its change. Certify refuses an
  application that bills more on a line than a later change order left it worth.
- **The G702 change order summary.** Each application stores the change orders it counts
  (`change_orders_on`) and splits them into **additions and deductions, approved in previous months
  and this month**, plus the net (`co_previous_additions` / `_deductions`,
  `co_this_month_additions` / `_deductions`). A change order counts as one or the other by its net,
  so a change order that adds one line and removes another is one figure, the way the customer signed
  it. "This month" is every change order not on the previous application, as before. A certified
  application that counts a change order refuses that change order's cancel. The G703 notes a removed
  or changed line.

The arithmetic is [`sov_changes.py`](sov_changes.py) (no frappe, whole cents): checking and filling the
lines, the floor, applying a set of change orders to the lines, the value of a line on a date, and the
G702 split. `api/change_order.raise_change_order` makes the draft.

### Releasing retainage and the final application (B9)

Retainage is held line by line and only comes back when someone releases it. Each application has a
type:

- **Progress**: the monthly one. Accounting may release retainage on it too, as a general contractor
  often does on finished portions of a job.
- **Retainage Release**: releases retainage and bills no new work (its percents are locked).
- **Final**: every line finished, nothing stored, every customer-approved change order of the project
  on it (one never added to the schedule included), certified for the whole payment due. It releases
  all retainage still held, whatever was typed, and **certifying it closes the schedule of values**: no
  further application or change order can join. Canceling the final application reopens it. Its
  computed release is cleared if the type moves off Final.

On a milestone job only a Progress application has to pick a milestone; a Retainage Release keeps
each line's stored-material balance from the previous application.

A release is a per-line amount, `retainage_release`, at **permlevel 1** (accounting's). **RELEASE
RETAINAGE** in the editor fills it from a percent of what each line holds, on every line or only the
finished ones (`pay_app_math.release_amounts`, banker's-rounded per line, so 100% releases every
cent). Anything from nothing to all that is held is accepted; more is refused at certify, never
clipped. Each line carries what was released before and to date, and the schedule of values shows
the **retainage held** and **released to date** from its latest certified application.

Start Pay Application, Start Retainage Release and Start Final Application are on the locked
schedule. A release's invoice is B8's (below); sales tax is unchanged until the CPA confirms WI-036.

### The Sales Invoice (B8)

Behind **Progress Billing Settings** (a Single in this module): `progress_billing_enabled`, off by
default, and the **Retainage Receivable account**, picked by hand. The switch is refused until the
**CPA's confirmation** (who, when, what) is recorded on the same page, the fields WIP Accounting
Settings uses: turning it on settles that progress invoices carry no sales tax, which is WI-036's
question. While the switch is off, certifying does nothing to the ledger. When it is on, certifying makes **one draft Sales Invoice**
per application, for accounting to review and submit ([`invoicing.py`](invoicing.py), arithmetic in
[`invoice_math.py`](invoice_math.py), no frappe):

```
items              one per SOV line that moved: G now - G before (work + change in stored), qty 1
retainage held     - (change in retainage before releases)   Actual row, Retainage Receivable
retainage released + released on this application            Actual row, Retainage Receivable
grand total        = the amount certified (= line 8 when certified in full)
```

- **A short certification invoices only the amount certified** (the operations manager, 2026-12-01). Each of the
  application's own lines and retainage rows is billed at the same fraction (whole cents, largest
  remainder), so retainage on the uncertified part is not booked either. The rest of each is carried:
  line 7 sums what was certified, so the next line 8 includes the shortfall, and the next invoice bills
  its own components plus the carried ones. Nothing stores the carried amounts; `invoicing.plan_for`
  walks back the chain while a line 7 is short of the previous line 6 and plans forward. Across a job
  the invoices add up to everything certified, which is line 6 once the job is billed out. The
  components are checked against line 8, the carried amounts against line 7, and the invoice against
  the amount certified, in cents, before and after the insert; a difference refuses the invoice.
- **A pure release** is one 0-rate EST-SCOPE line plus the release row (an invoice needs a line).
- **Dated the day the period ends** (`period_to`), so the revenue lands in the month the WIP Schedule
  counts it billed (the latest certified application with `period_to` on or before the date). When
  that day is closed to Sales Invoices, it is dated today and the remarks say why. Closed is judged
  for the strictest user (one person certifies, another submits): no fiscal year or a Period Closing
  Voucher (ERPNext's validators, called), the frozen-till date or a closed Accounting Period (read
  directly: ERPNext's checks exempt a role), or a month whose percent-complete Journal Entry
  (`WIP-YYYY-MM`, #1532) is already made. `set_posting_time` keeps the date; without it ERPNext dates every invoice
  today.
- **Certifying never fails because of the invoice.** No account, an unusable one, a negative total or
  an ERPNext refusal leaves the application certified, says why (screen and timeline), and rolls the
  attempt back to a savepoint. **Create > Sales Invoice** on the certified application retries
  (`invoicing.make_sales_invoice`, the user's own Sales Invoice permission); a second live invoice is
  refused by name.
- **The account must be an Asset ledger with no account type.** ERPNext wants a Customer on every GL
  row against a Receivable account, and a charge row has none.
- **No tax rows, no template, no QuickBooks.** `taxes_and_charges` is cleared again after the insert
  because validate copies the customer's template in. Prices are pinned (`ignore_pricing_rule`,
  `price_list_rate` = rate, the 0 EST-SCOPE list price) and rounding is off.
- **Links both ways**: Pay Application `sales_invoice` (read-only) and Sales Invoice
  `custom_pay_application` (read-only, `no_copy`, so a return or a duplicate never carries it). An
  amendment of the application's invoice gets it back (Sales Invoice `before_insert`) and counts as its
  invoice; a return never does. The WIP Schedule counts billed by this link. Make Sales Invoice reads the application and its invoice with row
  locks (by name only: a locking read on an unindexed column locks the table), so two people pressing
  it at once make one invoice.
- **Cancel**: a draft invoice is deleted with the application (its Link cleared first); a submitted
  one refuses the cancel, by name, until accounting cancels it (a credit note leaves it submitted, so
  it does not release the application). The link-column lookup is guarded by `has_column`, since it
  runs on every cancel, switch on or off. Deleting the draft by hand clears the application's Link
  (Sales Invoice `on_trash`). **Canceling the invoice is never blocked by its application**: frappe
  refuses a cancel while a submitted document links to it, so a Sales Invoice `on_cancel` hook adds
  Pay Application to `ignore_linked_doctypes`, and `public/js/estimating/sales_invoice_pay_application.js`
  adds it to the Cancel All dialog's ignore list. Then cancel, amend and re-submit work, and the
  application can be canceled once its invoice is.

### Careful about

- **Column D is work completed, never column G.** Carrying G forward counts stored materials twice;
  the old workbook does.
- **Retainage steps by the percent complete at the start of the period, and keeps holding** (the operations manager,
  2026-11-19, "Keep holding it"). When 10% steps down to 5% at 50% complete, work billed before the
  step stays held at 10% until final release and only later work is held at 5%. Each line carries what
  the earlier applications held (`retainage_previous`) and adds this period's work at the rate in force;
  a step-down or an override never releases earlier retainage. Only a release does (B9, above).
- **The chain is a stored link** (`previous_application`), never inferred from dates, and lines chain
  by `line_key`, so a reordered schedule never repoints a billed line. **It is derived again on every
  save**, because read_only is not enforced on a save at v16.56: a blanked link would bill the job twice.
- **Status, change-order rows and retainage are the server's.** A schedule's status moves only through
  Lock / Unlock; a change-order row always equals its Change Order and never loses or gains one;
  retainage terms freeze at lock. Overrides and the amount certified are permlevel 1, and are cleared
  on a new application for a user without level-1 access.
- **Only a release releases retainage.** With keep-holding, an override of 0 holds nothing new but
  releases nothing, and held retainage otherwise only comes down with a line's work (capped at the work
  left). A release is its own input, and a Final application releases everything.
- **A closed schedule takes nothing new**, change orders included, and starts no application. The
  status is written by the final application's certify and cancel, never by a save.
- **Milestone billing puts the milestone's percent on base lines only**; change-order rows bill by
  their own typed percent, so approved scope never becomes unbillable.
- **A change order joins from the application whose period reaches its approval date**, and counts
  as "approved this month" when it is new on this application, not by its date.
- **A certified application stores every number** and is never re-synced from the schedule.
- **Certify refuses with every reason at once** (`pay_app_math.refusals`); only the latest application
  can be canceled; amending is refused.
- **The Pay Application editor shares the estimate editor's stylesheet** (`estimate_editor.bundle.css`)
  and adds `pay_app_editor.bundle.css`; its bundle level (`REQUIRED_PAY_EDITOR_LEVEL`) equals the bundle's
  `VERSION`, checked in CI.
- **Its table is dense from 600px of the lines column, cards below** (v1.889.0). The shared stylesheet
  switches rows to cards at 820px, which a laptop's lines column (about 700px beside the Amount Due
  panel) is always under; `pay_app_editor.bundle.css` undoes those rules between 600 and 820px, by an
  extra `.sf-pay` class so the order of the two files does not matter. Change the Estimate editor's
  breakpoint and this one does not follow.

| File | Purpose | Wiring |
|---|---|---|
| `pay_app_math.py` | `sov_rows` (the projection, an exact partition), `price_application` (G703 + G702, releases), `release_amounts`, `resolve_rates`, `refusals`. Pure | both controllers, `api/estimating.py`; twin in `public/js/estimating/pay_app_math.js` |
| `doctype/schedule_of_values/` (+ `_line`, `retainage_step`, `_change`) | The schedule; lock and change-order rules, the lines rebuilt from approved change orders and the Change Log; reuses `Contract Milestone` for milestones | form; `api/estimating.py` |
| `doctype/pay_application/` (+ `_line`) | The chain, the line sync from the schedule, pricing, certify refusals, the latest-only cancel; a certified Final closes the schedule and its cancel reopens it | form; `api/estimating.py` |
| `invoice_math.py`, `invoicing.py` (+ `doctype/progress_billing_settings/`) | B8: the invoice plan in cents; the draft Sales Invoice, the switch and account, the cancel guard, Make Sales Invoice | Pay Application `on_submit` / `before_cancel` / `on_cancel`; Sales Invoice `on_trash`; `public/js/estimating/pay_application_invoice.js` (doctype_js) |
| `sov_changes.py` | Change orders that add, change or remove lines: `prepare_lines` (check and fill, the billed floor), `apply` (the lines from a set of change orders), `as_of` (a line's value on a date), `nets_in_effect` and `g702_split`. Pure, whole cents | the Change Order, Schedule of Values and Pay Application controllers, `api/change_order.py` |
| `links.py` `apply_approved_change_order`, `guard_change_order_cancel`, `drop_canceled_change_order` | An approved change order reaches the project's locked schedule (its lines, or a lump-sum row); a change order on a certified application cannot be canceled; one canceled earlier leaves every schedule and its line changes come back off | Change Order `doc_events` (`on_submit`, `before_cancel`, `on_cancel`) |
| `pay_app_letter.py` | The cover letter's job and contact block: project number, the customer's job number, the site address, phone and email, HTML-escaped. Loads the saved application by name after a read check; never raises | Jinja global `ee_pay_app_letter` (`hooks.py`), the Cover Letter, G702 and G703 print formats |
| `../public/js/estimating/pay_app_editor.js` | The PM's editor: phases fold, percent per line, REST, past-scheduled highlight, Amount Due panel, Send to Accounting / Certify, and accounting's Release Retainage dialog | `pay_app_editor.bundle.js` + `.css`, loaded by `pay_application.js` |

### On paper, and for payment portals (B6)

Three Jinja print formats on Pay Application, installed by
[`setup_pay_application_print_formats.py`](setup_pay_application_print_formats.py) on every migrate
(and on install), above the chrome-generator pass:

| Format | What it is |
|---|---|
| **Pay Application - G702** (the default) | Application and certificate for payment: the nine lines with their derivations, the change-order summary, our certification, a notary block, the amount certified (once certified) and signature lines |
| **Pay Application - G703** | Continuation sheet, landscape: columns A to I plus retainage, change orders in their own section, the totals row |
| **Pay Application - Cover Letter** | The letter on top, titled by the application number. A strip of facts a clerk who has never heard of us can place the bill by (our project number, **their job number**, the project name, the site address; each skipped when empty), payment due, retainage held and released, a closing line on a final application, and a phone and email to ask |

**Our layout and words, not the AIA's forms**: the industry's figures in its order, our own
certification sentence (a test refuses "AIA" and the AIA's wording). Every figure is the stored one.
The continuation sheet is landscape through a `.print-format { orientation: landscape }` rule, which
the chrome generator reads.

**Print** on the form is one dropdown (G702, G703, Cover Letter), each opening the print view with the dialog
up; a draft is saved first. The form's own two-button rule (1.876.0) holds because it is one group, and
`form_toolbar.js` keeps it visible on a certified application.

**The customer's job number** is `Schedule of Values.customer_job_number`, typed once, copied onto each
draft application and frozen when it is certified (an older certified one reads the schedule's). The
cover letter's other facts come from `pay_app_letter.py` (Python, because the address has four homes):
the site address from `Project.custom_project_address`, then the address display, then the schedule's
Project Contract, then the project's newest contract; the phone from `Company.phone_no`, else the
letterhead's number; the email from `Company.email`, else the signer's own. **Fill `Company.email`** (the
Desk's Company record) to make the letter print a billing mailbox rather than the signer's email.

**View > Portal Spreadsheet (Excel)** downloads an `.xlsx` and **(CSV)** a `.csv` of the same rows
(`api/estimating.pay_application_export`, GET, `format=csv`; CSV from the 2026-12-10 meeting): one row
per line in the column order the payment portals use, the change orders, the totals and the G702
lines, built by [`pay_app_export.py`](pay_app_export.py) (no frappe). The amount certified is not in
it. Either writer keeps a typed value that starts like a formula from running: `make_xlsx` writes it as
text, and the CSV writer puts a `'` before it.

### Progress-billing reports (B9 follow-up)

Three Script Reports, on the **Progress Billing** card of the Project Enhancements workspace and the
Finance Hub, with the Schedule of Values and the Pay Application (every Finance Hub role opens all
three):

| Report | Rows | Roles (each may report on the reference doctype) |
|---|---|---|
| **Retainage Held** (ref Schedule of Values) | One per schedule holding retainage (or every one): held, released to date, held as a percent of billed, its latest certified application | the schedule's readers who also read Pay Application: System Manager, Projects Manager, Project Manager, Finance Team, Executive Team, Accounts Manager, Accounts User |
| **Pay Applications Outstanding** (ref Pay Application) | Applications still open (Draft, To Review) with days since their period ended; locked jobs whose last certified period ended more than *Due after* days ago (default 30), or that never had one (aged from the day they were locked). A closed schedule never shows, and a job billed by milestones is never "Due" by the calendar | the Pay Application roles above |
| **Billed vs Scheduled** (ref Schedule of Values) | With a schedule picked, its lines by top phase (change orders last; a line by others counts nowhere) or one per line; without, one per locked or closed schedule (drafts on request) | the Schedule of Values roles, Estimator included |

The arithmetic is [`billing_reports.py`](billing_reports.py) (no frappe), in whole cents. The reports
read through `frappe.get_list`, so a person sees only the jobs they may read, and **read permlevel 0
fields only**: a Script Report runs server-side, where the field-level read checks (1.835.0) do not
reach, so `tests/test_billing_reports.py` holds every field they read to permlevel 0 (the amount
certified, permlevel 1, is left out of Outstanding: it shows the payment due). None has a print
format. **Total rows are the reports' own**, computed from cents: frappe's total row averages a
Percent column (`report_column_total` and `query_report.add_total_row` at v16.60.2), so it is off.

**They read live figures.** There is no as-of or month-end view: each run shows the schedules and
applications as they stand, and the retainage figures from each schedule's latest certified
application. There is no company or date-range filter yet.

## Percent-complete accounting (cost-to-cost)

The operations manager's pick on the 2026-11-04 concept page, card 15: full percent-complete accounting at launch. It has
three parts: a maintained **EAC** per job, the **WIP Schedule** report, and a **month-end draft
journal entry** for over- and under-billing. Behind a switch, **off by default**.

> **CPA gate.** Before the first close, the CPA confirms three things: the method (cost-to-cost
> percent complete, as below), the three accounts, and the first month's figures from the WIP
> Schedule. Record that confirmation in **WIP Accounting Settings** (who, when, what). Turning the
> switch on is refused until it is there. Nothing in the repo turns the switch on, and no patch or
> fixture touches the settings or creates an account.

```
percent complete = cost to date / EAC              (held at 100%; none when EAC is 0 or no cost is recorded)
earned revenue   = percent complete x contract sum to date        (rounded once, from the exact fraction)
over-billing     = billed to date - earned, when positive         -> Billings in Excess of Costs (liability)
under-billing    = earned - billed to date, when positive         -> Costs in Excess of Billings (asset)
projected margin = contract sum to date - EAC
```

**The EAC** lives on its own doctype, **Estimated Cost at Completion** (one per project, named by the
project). Estimator, Finance Team, Executive Team and System Manager keep it; Accounts Manager reads it
for the WIP Schedule (it already sees the Project's cost totals, 2026-11-27). It is not on the
Schedule of Values, which goes to the customer and has no cost field by design
(`TestBillingDocuments`). It is not on the Project either: a Project's payload reaches every desk user,
and none of its permlevels is the cost wall.
- **The default EAC.** The budget's committed plus remaining: per budget line, the larger of budgeted,
  committed and actual.
- **Revising it.** A cost role ticks *Use a Revised EAC* and types a figure. Every change, back to the
  budget included, needs a note. It appends an **EAC Revision** row (old figure, new figure, who, when,
  why), and the rows are rebuilt from the stored document on every save.
- **Effective as of.** A revision counts from its *Revision Effective As Of* date, today when left
  blank. To revise a month that has ended but not closed, pick its last day: a revision made on
  December 3 for November then reaches the November close.
- **"The PM revises it" means a PM who holds a cost role.** The September rule keeps cost from
  Projects Manager and Project Manager.

**The WIP Schedule** (Script Report, reference doctype Estimated Cost at Completion) has one row per
Locked or Closed schedule as of a date.
- **Contract.** From the latest certified pay application whose period ended by then (G702 line 3).
- **Billed is what was invoiced, by posting date.** The net total of the submitted Sales Invoices made
  from the job's pay applications (B8's `Sales Invoice.custom_pay_application`), posted by the date,
  less the credit notes against them (matched through `return_against`: a return carries no link).
  That is when the revenue reaches the ledger, and the entry adjusts the ledger's revenue. B8 dates an
  application's invoice on its `period_to`, so a November application certified on December 5 is
  billed in November. Only when November is closed to Sales Invoices (a closed Accounting Period,
  frozen accounts, a Period Closing Voucher, or November's WIP entry already built) is it dated the day
  it is made, and then it is billed in that later month, where its revenue lands. What the latest certified
  application says (G702 line 4) but no invoice has billed yet is shown in the row's notes and the
  coverage line, never added. Where Sales Invoice has no such link, billed falls back to G702 line 4,
  and the coverage line says so.
- **Cost to date.** The sum of five sources:
  - submitted Purchase Invoice lines on the project for non-stock, non-asset items;
  - stock issued to the project: Stock Entry GL rows on Expense accounts;
  - Journal Entry GL rows on Expense accounts;
  - submitted Timesheet costing **not synced from the kiosk** (a Timesheet Detail with
    `custom_job_interval` is a kiosk interval copied at clock-out, already counted below);
  - closed kiosk Job Intervals' `labor_cost`.
- **Not counted:** purchase orders, which are commitments, and stock or assets bought for the job
  until they are issued (the coverage line names the amount).
- **Who can run it: Accounts Manager and System Manager**, the revenue roles
  (`kpi_dashboards.money.REVENUE_ROLES`, the operations manager 2026-11-19 and 11-27): it shows earned revenue and
  projected margin. Finance Team, Executive Team and Estimator keep the EAC but do not get the report.
  Anyone else who reaches it (a role added by hand) gets no rows: contract, EAC and percent complete
  together would give earned revenue and margin away.
- **The coverage line.** Above the rows, it says what the cost is missing, in dollars and hours:
  - cost naming no budget category;
  - kiosk hours with no labor cost;
  - unpriced purchase-order lines;
  - purchase orders not yet invoiced;
  - stock bought for the job and not yet issued;
  - pay-application billing not yet invoiced;
  - cost sources not in use on the site at all.
- **A job with no cost recorded** gets no percent, no earned revenue and no over/under figure, never a
  confident 0% (build jobs record almost no cost in ERPNext today).
- **Read through `get_list` and SQL.** Jobs come through `frappe.get_list`, so a person sees only the
  schedules they may read. Cost and invoices come through SQL, since the report admits only the
  revenue roles.
- **Fields read.** Every schedule and application field it reads is permlevel 0.

**The month-end entry.** *Build Month-End Entry* on the report (Accounts Manager and System Manager,
POST, plus Journal Entry create) drafts two Journal Entries.
- **This month's entry.** Dated the month's last day, with one pair of lines per job:
  - over-billed: debit Revenue Adjustment, credit Billings in Excess;
  - under-billed: debit Costs in Excess, credit Revenue Adjustment.

  Each line carries the job's project and the settings' cost center.
- **Its reversal.** Dated the first day of the next month (`reversal_of` set). Each month therefore
  starts from nothing and books its own figure.
- **Drafts only.** Both stay drafts for accounting to review and submit.
- **One build per month.** The Reference Numbers `WIP-YYYY-MM` / `WIP-YYYY-MM-R` stop a second build
  for the same month.
- **Refusals.** The build is refused, with every reason at once, while any of these holds:
  - the switch is off;
  - the CPA confirmation is missing;
  - an account or the cost center is unset;
  - an account has the wrong root type, is a group, is disabled or frozen, or belongs to another
    company.
- **Jobs left out.** A job with no EAC or no cost recorded is left out and named in the remark.
- **No stale entry.** Two guards, agreed with B8:
  - The build is refused while a pay-application invoice, or a credit note against one, dated on or
    before the month end is still a draft. A draft is not billed, so an entry built now would leave it
    out, and submitting it afterwards would put its revenue into a month whose adjustment no longer
    counts it.
  - B8 treats a month that has an uncanceled WIP entry (`WIP-YYYY-MM`) as closed, so a pay-application
    invoice made later is dated the day it is made, not into that month.
  - Anything that still lands in a month after its entry (a posting date changed by hand) is flagged on
    the coverage line and in the next entry's remark: "the November entry is stale: cancel it and its
    reversal, then build it again". It is matched by an invoice dated in the month and submitted (last
    modified) after the entry was made.

### Careful about

- **Losses are flagged, never posted.** Under this method a foreseen loss is recognised in full at
  once. The report flags a projected loss; the provision is the CPA's.
- **A past month's EAC.** It uses the revision effective on the month's last day. Budget lines keep no
  history, so a past month's budget figure is today's. A revision dated into a month whose entry is
  already built changes nothing until that entry is canceled and built again.
- **Billed follows the invoice, not the certification.** An application certified but not invoiced by
  the month end is not billed that month. A short certification is billed at the amount certified,
  because B8 invoices only that and carries the rest to a later application; the difference from
  G702 line 4 is shown beside billed. Without B8's link a short certification is not modelled
  (billed is G702 line 4, not the amount certified).
- **No sales tax** (WI-036 is the CPA's).

| File | Purpose | Wiring |
|---|---|---|
| `wip_math.py` | EAC, revisions, the WIP row, coverage, total row, settings refusals, the JE pairs and reversal. Pure | everything below |
| `wip_schedule.py` | Jobs, cost sources, EACs as of a date; `build_month_end_entry` (POST) | the report and its button |
| `doctype/estimated_cost_at_completion/` (+ `eac_revision`) | The EAC per project and its revision history | form |
| `doctype/wip_accounting_settings/` | The switch, the CPA confirmation, company, cost center, three accounts | Single |
| `report/wip_schedule/` | The WIP Schedule and the Build Month-End Entry button | Script Report |

## Quotes overview (v1.890.0)

Every quotation of a deal or a project, read-only, on one screen: which went out, to whom, and which
one the customer answered. The business owner asked for it at the 2026-12-08 review ("fumbled badly,
multiple times" over which of several quotes went out and which was accepted). It sits on the **Budget
tab**, at the top on the **Opportunity** and last of the visible sections on the **Project** (whose approved
section order starts with the procurement tracker; `test_project_budget_tab_layout` pins it), collapsed while empty, and behind **View >
Quotations** on the **Estimate**.

| File | Purpose | Wiring |
|---|---|---|
| `quotes_overview_math.py` | Every rule, pure: the one word a quotation reads as, "sent" from emails and the queue, the customer's answer, grouping by estimate, warnings | `quotes_overview.py`; `tests/test_quotes_overview.py` |
| `quotes_overview.py` | What the viewer may read: `for_opportunity`, `for_project`, `for_estimate` (all GET), and `fetch_responses`, the hook for a future response record | the three form scripts |
| `../public/js/estimating/quotes_overview_view.js` | The drawing (pure; node-tested) | `quotes_overview.bundle.js` |
| `../public/js/quotes_overview.bundle.js` + `.css` | The Desk half: fetch, mount into an HTML field, the dialog; level-checked | `opportunity_quotes.js`, `project_quotes.js`, `estimate_quotes.js` (`doctype_js`) |
| fixtures | Custom Fields `custom_quotes_section` and `custom_quotes_html` on Opportunity and Project, placed by the `field_order` Property Setter (after `custom_budget` on the Opportunity; after `budgets_html`, the Budget tab's last visible section, on the Project; the field that followed each now follows `custom_quotes_html`) | `bench migrate` |

- **A quotation belongs to a deal** through `custom_source_opportunity`, ERPNext's `opportunity`, an
  estimate's `quotation`, or a `custom_estimate` naming one of the deal's estimates. A project adds its
  source opportunity's (`Project.custom_opportunity`, or an Opportunity naming it in `custom_project` or
  `custom_created_project`) and the estimates filed on it. Old revisions'
  quotations are kept, so the list is the whole history.
- **"Sent" is only what is on record**: emails against the quotation (To and Cc; Bcc is never read) and
  the email queue's status. No email says "No email on record", never "not sent": a printed or
  hand-delivered quote leaves nothing to find.
- **The customer's answer is a stack of providers** (`RESPONSE_PROVIDERS`), strongest first: a recorded
  response, a Sales Order, Lost, the estimate's Accepted status, a schedule built from the estimate. The
  first four are something a person did in ERPNext and are shown as such; a schedule is shown as
  "worked out from the record", and counts only once it is **Locked or Closed** (a Draft is somebody
  still working). A Draft quotation is never credited with an answer. **The later
  Accept / Reject design plugs in at `fetch_responses`**: return `{quotation: [{state, kind, on, by, via,
  note}]}` and `explicit_response` (already first in the list) does the rest, newest record wins, with
  the labels "Accepted by the customer", "Accepted by a salesperson, for the customer" and "Rejected".
  No change to the panel or the rules.
- **Permissions**: a quotation shows only when `get_list` returns it and the viewer may read the
  document; the deal or project must be readable; totals only with field-level read of `grand_total`;
  an estimate is a name, revision and status (no money), and all three, the link, and every answer
  inferred from the estimate (its Accepted status, its schedules) only if the viewer may open it; a
  viewer who may not keeps the quotation rows they can read under a bare estimate name.
- **Email states** map every value Frappe v16.61 writes (queue: Not Sent, Sending, Sent, Partially Sent,
  Error; Communication adds Opened, Clicked, Bounced, Soft-Bounced, Rejected, Delayed, Marked As Spam,
  Recipient Unsubscribed, Read). The worse of the queue's word and the Communication's wins; a blank or
  unfamiliar word reads "delivery unconfirmed", never "Emailed". Times go out as `YYYY-MM-DD HH:MM:SS`
  (a space, not an ISO `T`) because Desk's `str_to_user` takes a string without a space for a date.
- **The Estimate's own files are not touched**: the button lives in its own `doctype_js` file, so the
  lines editor and its form script stay as they were.

## Tests (bench-free, in CI)

`tests/test_estimate_math.py`, `tests/test_estimating_rules.py` (also phase labels, the custom-line
review rule, the schedule's tab layout, activity codes against `tests/data/activity_code_cases.json`, the
seeded templates' coding and the activity report's rows and definition), `tests/test_estimate_controller.py`
(frappe stub; also the review on save, the decided freeze, the 2026-12-10 demo save and the activity code
check), `tests/test_estimating_api.py` (Issue Quotation, seeds and the template activity patch, delete
links, the review and change order request endpoints, the CSV export, the activity report's cost gate;
frappe stub), `tests/test_cost_codes.py` (the catalog, the activity list and each code's home) and
`tests/test_pay_app_math.py`, `tests/test_billing_controllers.py` (frappe stub; also change orders
that add, change and remove lines, from the schedule through the pay application),
`tests/test_sov_changes.py` (the change-order arithmetic: add, reduce, remove, the billed floor, a
line's value on a date and the G702 split; its own CI step),
`tests/test_billing_reports.py` (the three reports, their roles and fields),
`tests/test_pay_app_invoice.py` (B8: invoice math across a five-application job; the glue; frappe stub),
`tests/test_pay_app_print.py` (the three formats rendered, the portal spreadsheet),
`tests/test_wip_accounting.py` (percent-complete accounting; frappe stub, its own CI step) and
`scripts/test_estimate_math.mjs` (node: both twins, both bundle levels, escaping),
`tests/test_quotes_overview.py` (the Quotes overview: rules and endpoints; frappe stub, its own CI step) and
`scripts/test_quotes_overview.mjs` (node: its drawing, the bundle, levels, stylesheet).
