# Fountain Cost Codes: making the app's codes match the starter list

**Status:** approved on 2026-12-10 and built in v1.901.0. The operations manager changed C1 to option B:
"The phases are unique to Sapphire Fountains, and not part of the cost coding". Phases stay exactly as
they are. The Fountain Cost Codes become a separate **activity code** on each estimate line. He then
approved section 0 as written ("Approve as recommended"): D1 to D4 all option A, and the template patch
in 0.4. **Section 0 is the plan, and 0.6 says what the build changed.** Sections 1 to 11 are the first
proposal (C1-A) and its build, which was never merged. They are kept because the catalog work in them
carries over. Where they disagree with section 0, section 0 wins.

**Source:** the "Fountain Cost Codes" tab of `MasterFormat 2018 Divisions.xlsx` in the shared Drive
folder "Master Format Information", put there on 2026-12-09. It is a starter list for a fountain
subcontractor: 19 activity codes in work order, five cost-type suffixes, and ten rules of thumb.
The rule that matters most is rule 5: **the estimate, the Schedule of Values and job cost use the same
codes.**

**Builds on:** WI-077, the cost-code catalog renumbered onto real MasterFormat sections
(`quality/cost_codes.py`, read its docstring first), and the Estimating module
(`estimating/README.md`).

## 0. Revised plan (C1-B)

### 0.1 What changes

- **Phases do not change.** These all stay as they are on `main`:
  - the eight default labels and their numbers;
  - the nesting (every number that isn't a whole hundred sits under its hundred);
  - the six templates' phases;
  - the planner, its DOC-0041 template and its exclusion of 800;
  - ClaudeBrain decision 2026-10-12.

  Section 4's breakages (4.1 to 4.3 and 4.5 to 4.7) came from putting the sheet's numbers into the phase,
  so none of them arises.
- **New: an activity code on each line.** Each Estimate Line and Estimate Template Line carries one of the
  sheet's 18 activity codes, 000 to 990, in a field of its own. With the line's existing cost type it makes
  the combined code, shown beside the MasterFormat section, for example `600-E · 22 5216 Fountain Pumps`.
  The phase still says where the line sits on the customer's quotation. The activity code says what kind
  of work it is for job cost.
- **000 stays 000** (C2 is dropped). It sits in its own field, so "phase 0 means no phase" doesn't touch it.
  The sheet needs no edit. A blank activity means "not coded yet", never 000.
- **Change orders are still not an activity (C9).** A change order's lines carry their real activities.
  The Estimate's `change_order` link tags them, and the Schedule of Values and pay application already
  group them that way.
- **Choices that still hold:**
  - C4: PM and supervision are coded 000. The templates keep a PM line in each phase, coded 000 instead
    of being merged into one line.
  - C5: each catalog section keeps a home activity. Picking a code fills a blank activity, never the
    phase, and a code under another activity gets a soft note.
  - C6: the 12 verified sections, checked against the PDF.
  - C7: the home-activity table in 5.1.
  - C8: the cost-type letters, with "Expense" shown as "Other (O)".
  - C10: 970 Rework is refused on an estimate line and a template line, now on the activity code.
  - C13: the Time Kiosk is a later PR.
- **Dropped:**
  - C11: no planner change, and no new decision note.
  - C14: Schedule of Values item numbers stay "5.1" by phase.
  - From C12: the template phase rewrite and the EST-26-0001 re-phase.

### 0.2 New fields

| Where | Field | Type | Rule |
|---|---|---|---|
| Estimate Line | `activity_code` | Data, 3 characters | One of `cost_codes.ACTIVITY_CODES`, checked on save as `cost_code` is; "50" or "0" saved as "050" and "000"; 970 refused; blank allowed |
| Estimate Template Line | `activity_code` | the same | the same |

The cost-type letter is derived from `cost_type`, not stored, so the two can never disagree (C8). The
combined code `600-E` is computed wherever it is shown (D3).

Where the field travels:
- from a template onto an estimate: template lines are suggestions, not copied lines, so a picked
  suggestion fills a blank activity with the rest (`rules.line_suggestions`, `editor.fillFromSuggestion`).
  It is not added to `LINE_INPUTS`, which lists what prices a line;
- into a new revision (`copy_doc`), which also covers a change order request, since that is an estimate
  on a project;
- from a reviewed custom line into its template (`_add_to_template`);
- to the editor's picker of earlier lines (`stream_setup`).

Unchanged:
- the quotation, whose rows are still phases;
- the Schedule of Values and pay application, still grouped by phase × cost type (D2).

The editor shows the combined code on each line and counts lines with no activity, as it counts lines
with no code today. It gets no new header field.

A rollup of the estimate by activity × cost type, with phase alongside: a query report, *Estimate Budget
by Activity*, with cost and price per activity and cost type, filterable by estimate. That is the
budget side of job cost. The actual side comes later, when purchases and timesheets carry the code (C13
and a later step). Today no purchase document carries a phase or a code, and prod has no labor or cost
actuals for build jobs.

### 0.3 What the branch keeps and what it reverts

| Commit | Fate |
|---|---|
| `584cceaa` design doc | Kept, revised by this section |
| `06ea5289` the build | Split, see below |
| `2f1338ea` C6 PDF check | Kept as is |
| `f6d4dc68` review fixes | Reverted whole: the planner default, the Task help text, and the guard in a patch that goes away |

**Kept from `06ea5289`, pointed at `activity_code` instead of the phase:**
- `ACTIVITY_CODES`, with 000 back in place of 050;
- `COST_TYPE_LETTERS`;
- `HOME_ACTIVITY` (81 entries);
- `code_activity_note`;
- the picker's `activity`;
- the 970 refusal;
- `activity_cost_code` (now activity code × cost type, giving `600-E`);
- their JS twins in `editor.js`, and their tests.

**Kept from `06ea5289` as is:**
- the 12 new MasterFormat sections;
- the stored `phase_label` on Schedule of Values and Pay Application lines, with `estimate_phase_labels`,
  `group_labels` and the pay application's onload. This fixes a bug on `main`: both billing screens title
  a group with the *default* label even when the estimate renamed the phase (4.4). The docstrings get
  reworded away from the new labels.

**Reverted from `06ea5289`:**
- the new `DEFAULT_PHASE_LABELS` and `DESIGN_STAGES`;
- `NESTED_PHASES`, `NESTED_UNDER` and `phase_code`;
- `REFUSED_PHASES`, `phase_problem` and `phase_title`;
- `close_word` and the stricter `labels_match`, which today's labels never needed (4.5);
- item numbers from the code (C14);
- the template phase rewrite, the frozen `estimate_templates_before_activity_codes.json`, and
  `patches/estimate_templates_activity_codes.py` as written;
- every planner piece: the seed and its patch, `EXCLUDED_PHASES`, the `phase_name` padding, and the
  docstrings.

**How:** a fresh branch from `main`, with the kept hunks ported by hand, because whole commits no longer
apply cleanly. It is opened as a new draft PR, and #1597 is closed with a pointer to it; its branch is
kept. No force-push: history is never rewritten, PR branches included (the operations manager's standing
rule, which replaced the force-push first proposed here). The version is renumbered against `main` at push
time: `main` was 1.900.1, so this is 1.901.0, MINOR for the new fields.

### 0.4 Existing data

- **The six templates: a new patch, `estimate_template_activity_codes`.** It needs the operations manager's
  OK before merge.
  - It fills `activity_code` on a template line only when all three hold:
    - the template still exists;
    - the line still matches its seed row on phase, description, cost type and code;
    - its activity is blank.
  - A line edited in the Desk, or added since, is left blank, and the patch comments the template with what
    it skipped.
  - It writes nothing else: no phase, description, quantity or cost.
  - The seed file gains `activity_code` on each line, so a fresh install gets them directly.
  - The 75 lines of the four build templates (Design-Build, Build, Design, Custom Panel) are coded from
    the line's work, with the code's home activity as the first guess. For example, each phase's PM line
    is 000, "Plan check and submittals" 150, rough piping 500, pumps 600, the panel lines 700, finishes
    labor 800, and commissioning and training 900.
  - In Event and Rental, only travel, delivery and setup, and teardown and pickup are coded, all 200. The
    rental itself, the attendant, water and power stay blank, because the sheet is written for a build.
  - The full table goes in the PR, with no prices.
- **Estimates: untouched.** Prod's EST-26-0001 needs no re-phase. Its lines can get activity codes later,
  as a separate step by card.
- **Planner and tasks: nothing to move.** DOC-0041 stays the current template.
- **TEST demo records:** untouched.

### 0.5 New decisions, each with a recommendation

**D1. How the activity code is stored.**
- **A. A short text field holding the three digits ("000", "600"), checked on save against the list in
  `quality/cost_codes.py`, the same way the MasterFormat line code is checked.** (Recommended)
  - Keeps 000's leading zero. A number field can't: 000 would read as 0, the "nothing" value again.
  - No new doctype and no records to seed on each site.
  - The list and its home-activity table live in one reviewed file that the bench-free tests can read.
  - Changing the list is a PR, as with the MasterFormat catalog.
- B. A Link to a small "Fountain Activity Code" doctype holding 18 records. It can be edited in the Desk and
  gets Frappe's own picker. But the records must be seeded on every site by fixture, a Desk edit can
  drift from the home-activity table in code, and the bench-free tests can't see the records.

**D2. Do Schedule of Values and pay application lines carry the activity code?**
- **A. Not in this PR.** (Recommended) A schedule row groups lines by phase × cost type, so one row can hold
  several activities, and the G703 a general contractor sees stays by phase, as today. That departs from
  the sheet's rule 5 for the schedule only. The estimate and job cost share the codes.
- B. Add an "activity × cost type" grouping rule beside today's two, with item numbers like 600.1, for a
  general contractor who asks for a G703 by activity.

**D3. Store the combined code, or compute it?**
- **A. Compute it where it is shown: the editor and the new report.** (Recommended) Nothing can go stale.
- B. Also store it read-only on each line, set on save, so the Desk's report builder can group by it.

**D4. Must every line have an activity code?**
- **A. No. A blank is allowed and counted, as a blank MasterFormat code is today.** (Recommended) Template
  lines arrive coded, and a picked MasterFormat code fills the activity. A custom line never blocks a
  quotation.
- B. Required before a quotation is issued. Every line is then coded at bid time, at the cost of
  stopping a quote over a one-off line.

**Decided 2026-12-10:** A for all four, and the template patch approved as described in 0.4.

### 0.6 As built (v1.901.0)

- **The field** is as in 0.2. The editor has an activity picker beside the cost code (970 left out, an odd
  stored value kept visible), the combined code on the tag line, and an "Activity code on every line" row
  on the readiness card that warns and never blocks.
- **The picker's cost type** reads "Labor (L)", and Expense "Other (O)"; the stored values are unchanged.
- **Suggestions** carry the activity used most for a description on estimates, else the template's. A
  used line with no activity never outvotes the template, and 970 is never offered.
- **The seeded templates' coding** is the table in the PR. Every coded line sits in its code's home
  activity but one: Build's "Plan check and submittals" is LAB-PM (home 000) coded 150 Submittals &
  Permits, so it shows the soft note, which is right.
- **The patch** matches a line on phase, description (trimmed), cost type and code (normalized), fills only
  a blank activity from a seed row whose code is on the list and allowed, writes with
  `update_modified=False`, and comments a template once per distinct skip list. A template it cannot read
  is logged and the rest go on; it never raises.
- **Estimate Budget by Activity** is a Script Report (not a query report): its cost column needs the
  permlevel check, which a query report cannot make. The rollup is `rules.activity_budget_rows`.
- **Kept from the first build:** the 12 verified sections, and the stored `phase_label` on Schedule of
  Values and Pay Application lines (4.4's bug fix).

## 1. The short version

- The sheet's activity codes are the app's **phases**, not its line codes. Today the same numbers mean
  different work (200 is "Groundwork and prep" in the app and "Mobilization & Travel" on the sheet;
  see section 2).
- **Proposal:** the 19 activity codes become the standard phases. Each estimate line keeps its verified
  MasterFormat section as a detail code, and every section gets one home activity. The five cost types
  show as the sheet's letters, so a line reads `600-E · 22 5216 Fountain Pumps`.
- **Parts of the app break on the new numbers** and have to change whatever is chosen (section 4). The
  biggest:
  - phase 0 already means "no phase", so it can't also be 000 General Conditions;
  - every number that isn't a whole hundred nests under its hundred, so 150 would fold into 100 and 960
    into 900;
  - Schedule of Values item numbers would collide;
  - two billing screens name a phase by today's default label, so an old schedule's 200 would start
    reading "Mobilization & Travel".
- **There is an accepted decision this would supersede:** project task trees use `Phase 100`–`Phase 700`
  groups with today's meanings (ClaudeBrain decision 2026-10-12). Prod has 58 such groups on 11
  projects. Section 4.7 and choice C11.
- **Very little data has to move.** Prod has one estimate (EST-26-0001, Draft), no Schedule of Values
  and no pay application. TEST has three estimates, one schedule and two certified pay applications,
  all demo or test records.

## 2. The source list

| Code | Title | Field use | Typical cost types | The sheet's MasterFormat reference |
|---|---|---|---|---|
| 000 | General Conditions / Project Management | Yes | L, E, O | 01 50 00 Temporary Facilities and Controls |
| 100 | Design & Engineering | Office only | L, S | 13 12 00 Fountains |
| 150 | Submittals & Permits | Office only | L, O | 01 33 00 Submittal Procedures; 01 41 00 Regulatory Requirements |
| 200 | Mobilization & Travel | Yes | L, E, O | 01 71 13 Mobilization |
| 300 | Site Prep, Layout & Excavation | Yes | L, E, S | 31 23 00 Excavation and Fill; 01 71 23 Field Engineering |
| 400 | Basin / Shell Construction | Yes | L, M, E, S | 03 30 00 Cast-in-Place Concrete; 03 37 13 Shotcrete |
| 450 | Waterproofing | Yes | L, M, S | 07 10 00 Dampproofing and Waterproofing |
| 500 | Plumbing Rough-in | Yes | L, M | 13 12 00 Fountains; 22 11 00 Facility Water Distribution |
| 600 | Equipment Set | Yes | L, M, E | 13 12 00 Fountains |
| 650 | Lighting | Yes | L, M | 13 12 00 Fountains; 26 50 00 Lighting |
| 700 | Electrical & Controls | Yes | L, M, S | 26 05 00 Common Work Results for Electrical; 25 00 00 Integrated Automation |
| 800 | Finishes, Tile & Stone | Yes | L, M, S | 09 30 00 Tiling; 04 40 00 Stone Assemblies |
| 850 | Fire Features | Yes | L, M, S | 10 30 00 Fireplaces and Stoves; 23 11 23 Facility Natural-Gas Piping |
| 900 | Startup, Testing & Commissioning | Yes | L, M | 01 91 00 Commissioning; 01 79 00 Demonstration and Training |
| 950 | Punch List & Closeout | Yes | L, M | 01 77 00 Closeout Procedures; 01 78 00 Closeout Submittals |
| 960 | Warranty & Callbacks | Yes | L, M, O | 01 78 36 Warranties |
| 970 | Rework | Yes | L, M, E | Internal tracking only |
| 990 | Service & Maintenance | Yes | L, M, O | Internal tracking only |
| CO-### | Change Orders | Yes | L, M, E, S, O | 01 26 00 Contract Modification Procedures |

Each code also has "includes" and "excludes / see also" text on the sheet. Cost types: **L** labor (with
burden), **M** material, **E** equipment (owned, rented, fuel), **S** subcontract, **O** other (permits,
fees, freight, travel).

Where the app and the sheet disagree today:

| Number | App phase today | Sheet |
|---|---|---|
| 100 | Design and planning (with PM, plan check and submittals) | Design & Engineering (PM is 000, submittals are 150) |
| 200 | Groundwork and prep | Mobilization & Travel |
| 300 | Rough-in | Site Prep, Layout & Excavation |
| 400 | Structural vessel (with waterproofing) | Basin / Shell (waterproofing is 450) |
| 500 | Mechanical room | Plumbing Rough-in |
| 600 | Controls and electrical | Equipment Set |
| 700 | Features and finishes (with start-up and training) | Electrical & Controls |
| 800 | Maintenance | Finishes, Tile & Stone |

## 3. The model

Three dimensions, two of which the app already has:

| Dimension | Sheet | App today | After |
|---|---|---|---|
| **Activity**: what stage of the job | 19 codes | the phase, 100–800 | the phase, using the sheet's codes |
| **Cost type**: what was consumed | L, M, E, S, O | Labor, Material, Equipment, Subcontract, Expense | unchanged values, shown as the letters (C8) |
| **Detail code**: what exactly | one MasterFormat reference per activity | the WI-077 catalog on each line | the catalog, each section with a home activity |

So an estimate line is still one row with a phase, a cost type and an optional code. Its full code reads
`500-M · 22 5213.13 Rough Fountain Piping`. Rule 4 of the sheet asks for exactly this split: a short list
for the field (activity and cost type) and more detail in the office.

**Why the catalog stays the detail code.** The sheet gives one or two references per activity. Several are
less precise than sections the catalog already verified against MasterFormat 2011, 2016 and 2020:

- 500 cites `22 11 00 Facility Water Distribution`, which is domestic water. Fountain piping is
  `22 52 13 Fountain Piping`.
- 900 cites `01 91 00 Commissioning`. Fountains have their own `13 08 12 Commissioning of Fountains`.
- 100, 500, 600 and 650 all cite the division-level `13 12 00 Fountains`.

The catalog's docstring explains why a vague or wrong section on a G702/G703 misinforms a general
contractor. The sheet's references stay in the app as the activity's reference for mapping to a GC's
spec, but the lines keep their precise sections.

## 4. What breaks on the new numbers

These are not choices. Each one has to change for the new codes to work, and the PR will cover all of them.

### 4.1 Phase 0 already means "no phase"

`estimate_math.phase_number` treats 0 as "no phase": an event's lines, each its own quotation row. Frappe
also saves a blank Int as 0. So if General Conditions were 000, **an estimator who forgot the phase would
silently file the line under General Conditions**, and an event estimate would turn into one General
Conditions phase. General Conditions needs a number that is not 0. Choice C2.

### 4.2 Every non-hundred nests under its hundred

`estimate_math.phase_chain` (and its twin in `estimate_math.js`) nests any number that is not a whole
hundred under its hundred, so the design stages 110–140 sit inside 100. With the new codes that would put
150 Submittals inside 100, 450 inside 400, 650 inside 600, 850 inside 800, and 950, 960, 970 and 990
inside 900. Rates resolve through the parent phase, the quotation writes "Part of 900 Startup…", and the
pay application editor and Billed vs Scheduled group by the hundred.

**Fix:** nesting becomes explicit. Only 110–140 nest, under 100. Every other number is its own phase.
Verified that no estimate on either site uses a nested number other than 110–140 (prod uses 100–800, TEST
100–700), so the change moves no existing record.

### 4.3 Schedule of Values item numbers collide

`pay_app_math.sov_rows` numbers items by the hundred: phase 300's rows are 3.1, 3.2. With 100 and 150 both
in "1", 950, 960 and 990 all in "9", the numbers repeat. Choice C14.

### 4.4 Old schedules would take the new labels

The pay application editor (`group_title` in `pay_app_editor.js`) and the Billed vs Scheduled report
(`billing_reports.group_label`) title a group with today's **default** label for its number, not the label
the estimate used. After the change, TEST's SOV-26-0001 group 200 ("Site preparation" on its estimate)
would read "200 Mobilization & Travel".

**Fix:** a Schedule of Values line carries its phase label, copied from the estimate when the schedule is
made, and the pay application line copies it in turn. A schedule made before that has no stored label,
so the editor and the report read the labels from the schedule's estimate when they draw it, read-only.
No backfill writes anything: TEST's SOV-26-0001 keeps its "Site preparation" without being touched. The
default label is only the fallback for a number nobody labeled.

### 4.5 One new label matches too much

`rules.labels_match` treats a short word as the same as a longer word it begins ("prep" and
"preparation"). "Waterproofing" is one word, so it matches **any** label with "water" in it. Tested
with the real code: TEST's "Water wall and lighting" matches 650 Lighting, rightly, and 450
Waterproofing, wrongly. Suggestions and "add to the template" could follow the wrong phase. **Fix
(`rules.close_word`):** under another number, one shared word is enough only when the two words are
close: the same word, a prefix of at least four letters that is more than half the longer word ("prep"
and "prepare"), or at least six letters in common at the start. "Water" and "waterproofing" are not
close; the shared cases in `tests/data/phase_label_cases.json` pin both twins to it. The other new labels
were checked pairwise and none matches another. Old labels follow sensibly: "Rough-in" matches 500 Plumbing
Rough-in, "Controls and electrical" matches 700, "Maintenance" matches 990 and "Site preparation" matches
300.

### 4.6 The planner never offers 800

`planner_templates.EXCLUDED_PHASES = (800,)`, because maintenance contracts own phase 800. On the sheet 800
is Finishes, Tile & Stone, a build phase the planner must offer. The exclusion moves to 990 (and 960 and
970, which are never planned ahead). Choice C11.

### 4.7 Project task trees use today's numbers, by an accepted decision

ClaudeBrain decision 2026-10-12 ("Project task trees use Phase 100–700 top-level groups") gives each
number today's meaning: 200 groundwork, 300 rough-in, 400 vessel and waterproofing, 500 mechanical, 600
controls, 700 finishes and start-up. The planner's phase template "Fountain build phases (DOC-0041)" and
its seed (`project_enhancements/data/planner_templates.json`) follow it, and `Estimate Line.phase_number`
is documented as "the integer Task carries" (the seam a later step will use to put an estimate's hours on
a project's tasks).

On prod: **58 phase groups on 11 projects** (10 active, 1 completed), found by subject `Phase NNN`.
`Task.custom_phase_number` is 0 on every live task; only the template's 7 phase groups carry it. No live
task has a `custom_cost_code`. On TEST: 40 phase groups on 9 projects.

If estimates move to the new numbers and projects don't, 500 means plumbing on the estimate and mechanical
room on the job. That decision has to be superseded or the two kept apart. Choice C11.

## 5. Every catalog code, and its home activity

"Fit": ✓ the sheet's text names it; ~ a judgment call, with the reason; — computed, never a line.
"Old template phase" is where the seeded templates put it today.

### 5.1 MasterFormat sections (57)

| Code | Title | Type | Old template phase | Home activity | Fit | Note |
|---|---|---|---|---|---|---|
| 01 2116 | Contingency Allowances | Expense | — | — | — | Computed from the rates |
| 01 4339 | Mockups | Material | — | 150 | ~ | A billable mockup for owner approval is a sample (150). Could be 100 |
| 01 5300 | Temporary Construction | Material | — | 000 | ✓ | Temporary facilities |
| 01 5416 | Temporary Hoists | Equipment | — | 000 | ~ | Or the activity it serves: the sheet's 200 says rental while working is charged to the activity |
| 01 5423 | Temporary Scaffolding and Platforms | Equipment | — | 000 | ~ | Same as hoists |
| 01 5800 | Project Identification | Material | — | 000 | ✓ | Job signs |
| 01 7133 | Protection of Adjacent Construction | Material | — | 000 | ✓ | Temporary controls |
| 01 7400 | Cleaning and Waste Management | Subcontract | — | 000 | ~ | 000 has daily cleanup, 950 final cleanup. Home 000; final clean goes to 950 |
| 01 7600 | Protecting Installed Construction | Material | — | 000 | ✓ | |
| 01 7900 | Demonstration and Training | Labor | 700 | 900 | ✓ | Owner training |
| 02 4113 | Selective Site Demolition | Subcontract | 200 | 300 | ~ | Site prep; the sheet doesn't name demolition |
| 03 3000 | Cast-in-Place Concrete | Subcontract | 400 | 400 | ✓ | |
| 03 4000 | Precast Concrete | Material | — | 400 | ✓ | Precast basins and vaults |
| 03 6000 | Grouting | Material | — | 400 | ~ | Already on the catalog's recheck list. Tile grout would be 800 under 09 3000 |
| 04 4000 | Stone Assemblies | Material | 700 | 800 | ✓ | |
| 05 5000 | Metal Fabrications | Subcontract | — | 800 | ~ | 800 has decorative metal. Grates or skids would be 500 or 600 |
| 06 1000 | Rough Carpentry | Material | — | 400 | ~ | Forms and blocking. No clean home |
| 07 1000 | Dampproofing and Waterproofing | Subcontract | 400 | 450 | ✓ | |
| 09 3000 | Tiling | Subcontract | 700 | 800 | ✓ | |
| 09 7000 | Wall Finishes | Subcontract | — | 800 | ✓ | Plaster |
| 09 9000 | Painting and Coating | Subcontract | 700 | 800 | ✓ | Sealers. A basin lining is 450 under 07 1000 |
| 13 0112.13 | Seasonal Start-up | Labor | — | 990 | ✓ | Seasonal open |
| 13 0112.16 | Seasonal Shut-down | Labor | — | 990 | ✓ | Seasonal close |
| 13 0812 | Commissioning of Fountains | Labor | 700 | 900 | ✓ | |
| 13 1200 | Fountains | Material | — | 600 | ~ | A packaged or prefabricated fountain. Could be 800 if decorative |
| 13 1213 | Exterior Fountains | Material | — | 600 | ~ | Same |
| 13 1213.13 | Splash Pad Play Features | Material | — | 600 | ✓ | Spray features ("nozzles and jets") |
| 13 1223 | Interior Fountains | Material | — | 600 | ~ | Same as 13 1200 |
| 22 0150 | Operation and Maintenance of Pool and Fountain Plumbing Systems | Labor | — | 990 | ✓ | |
| 22 1119 | Domestic Water Piping Specialties | Subcontract | — | 500 | ✓ | Auto-fill and make-up water |
| 22 4516 | Eyewash Equipment | Equipment | — | 600 | ~ | Equipment room |
| 22 5200 | Fountain Plumbing Systems | Equipment | — | 600 | ✓ | The water heater |
| 22 5213.13 | Rough Fountain Piping | Material | 300 | 500 | ✓ | |
| 22 5213.16 | Equipment Room Piping | Material | 500 | 600 | ~ | **Needs a call.** The sheet's 500 is "supply, return and suction piping, fittings, valves" anywhere; its 600 is "equipment skids and vault build-out". 600 keeps the equipment room in one activity, as the same crew does it |
| 22 5213.19 | Water Hammer Arrestors | Material | — | 500 | ✓ | |
| 22 5213.23 | Check Valves | Material | — | 500 | ~ | Valves are 500 on the sheet, though most sit at the pumps. Follows 22 5213.16 if that moves |
| 22 5213.26 | Manifold Materials | Material | 700 | 500 | ~ | **Needs a call.** Piping (500), or with the nozzles it feeds (600) |
| 22 5213.29 | Fountain Nozzles | Material | 700 | 600 | ✓ | "Nozzles and jets" |
| 22 5216 | Fountain Pumps | Equipment | 500 | 600 | ✓ | |
| 22 5219 | Fountain Water Treatment Equipment | Equipment | 500 | 600 | ✓ | Filters, UV, chemical feed |
| 22 5223.13 | Chemical Controller | Equipment | 500 | 600 | ✓ | The sheet's 600 includes chemical feed |
| 22 5223.16 | Solenoid Valves | Material | — | 600 | ~ | **Needs a call.** A device in the water circuit, set with the nozzles (600), or show control (700) |
| 23 6400 | Packaged Water Chillers | Equipment | — | 600 | ✓ | |
| 26 0150.81 | Luminaire Removal and Replacement | Subcontract | — | 650 | ~ | 990 when it is service work, not a build |
| 26 0500 | Common Work Results for Electrical | Material | — | 700 | ✓ | The sheet's own 700 reference |
| 26 0519 | Low-Voltage Electrical Power Conductors and Cables | Material | 600 | 700 | ✓ | |
| 26 0583 | Wiring Connections | Labor | 600 | 700 | ✓ | |
| 26 0900 | Instrumentation and Control for Electrical Systems | Material | 600 | 700 | ✓ | Panels and VFDs |
| 26 0900.16 | Control Panel Build and Programming | Labor | 600 | 700 | ✓ | Start-up programming is 900 |
| 26 2000 | Low-Voltage Electrical Distribution | Material | — | 700 | ✓ | |
| 26 2716 | Electrical Cabinets and Enclosures | Equipment | 600 | 700 | ✓ | |
| 26 5000 | Lighting | Material | — | 650 | ✓ | |
| 26 5500 | Special Purpose Lighting | Material | — | 650 | ✓ | |
| 26 5529 | Underwater Lighting | Material | 600 | 650 | ✓ | |
| 27 0000 | Communications | Material | — | 700 | ~ | Controls networking |
| 27 4000 | Audio-Video Communications | Material | — | 700 | ~ | Show audio. No clean home |
| 31 2300 | Excavation and Fill | Subcontract | 200 | 300 | ✓ | |

Totals: 37 fit, 19 are judgment calls (3 of them need a call) and 1 is computed.

### 5.2 Resource codes (12)

| Code | Title | Type | Home activity | Fit | Note |
|---|---|---|---|---|---|
| LAB-PM | Project Management | Labor | 000 | ✓ | Today a PM line sits in every phase. Choice C4 |
| LAB-PE | Project Engineer | Labor | 000 | ~ | Or 100 when the work is engineering |
| LAB-SUPT | Superintendent | Labor | 000 | ✓ | Supervision |
| LAB-COORD | Project Coordinator | Labor | 000 | ✓ | |
| LAB-EXEC | Project Executive | Labor | 000 | ✓ | |
| LAB-DIRECT | Direct Labor | Labor | any field activity | ✓ | The activity is the phase; the code says it is our crew |
| LAB-DESIGN | Design | Labor | 100 | ✓ | |
| LAB-DESIGN-ASSIST | Design Labor and Assistance | Labor | 100 | ~ | Submittal packaging goes to 150 |
| OH-PROTO | Prototyping (internal) | Material | 100 | ~ | |
| OH-EXPENSE | Expenses (software, hardware) | Expense | 000 | ~ | Permit and review fees go to 150 |
| OH-TRAVEL | Travel | Expense | 200 | ✓ | |
| FEE | Fee | Expense | — | — | Computed |

LAB-DIRECT is the reason a home activity can't be a hard rule: labor is in every field activity. A code's
home activity is a default (picking a code suggests its phase) and a soft warning, never a refusal.
Choice C5.

### 5.3 Gaps: activities with no catalog code

| Activity | What has no code | Proposed section (from the sheet) |
|---|---|---|
| 150 | Submittal work; permit and plan-review fees | 01 33 00 Submittal Procedures; 01 41 00 Regulatory Requirements |
| 200 | Mobilization and demobilization | 01 71 13 Mobilization |
| 300 | Layout and survey | 01 71 23 Field Engineering |
| 400 | Shotcrete shells | 03 37 13 Shotcrete |
| 850 | Everything (burners, gas piping, fire media) | 10 30 00 Fireplaces and Stoves; 23 11 23 Facility Natural-Gas Piping |
| 950 | Punch, as-builts, closeout submittals | 01 77 00 Closeout Procedures; 01 78 00 Closeout Submittals |
| 960 | Warranty work and reserves | 01 78 36 Warranties |
| 970, 990 | Rework; service visits | None: the sheet says internal tracking only. The activity is enough |

The first estimate entered on prod needed two more: signage (`10 14 00 Signage`) and pipe hangers
(`22 05 29 Hangers and Supports for Plumbing Piping and Equipment`).

**Verified, and added in v1.901.0.** All twelve were checked against CSI's MasterFormat 2011 Numbers and
Titles (the public copy New York City publishes), each with its neighbors, and six against the project
specification sections in the shared Drive as well. Then they were checked again against the folder's own
PDF, with the owner's OK to download it. That PDF is **the April 2012 edition**, not 2018, whatever the
workbook beside it is called. It is a 175-page scan with no text layer, which is why the Drive connector
returned nothing, so each page was rendered and read. All twelve numbers and titles match it. They are in
`cost_codes.SECTIONS_ADDED_2011_2012_ONLY`, so a later check against the 2016 or 2020 edition knows which
rows it has not seen. One existing title reads differently in both 2011 and 2012: `26 20 00` is
"Low-Voltage Electrical Transmission" there and "Low-Voltage Electrical Distribution" in the catalog. The
catalog's title predates this work and is left as it is.

## 6. Where today's phases go

| Today | After | Why |
|---|---|---|
| 100 Design and planning | 100 Design & Engineering | PM moves to 000 (C4), plan check and submittals to 150 |
| 110–140 design stages | 110–140, still inside 100 | Unchanged. They match the Design Project template's PD, SD, DD and CD stages |
| 200 Groundwork and prep | 300 Site Prep, Layout & Excavation | |
| 300 Rough-in | 500 Plumbing Rough-in | |
| 400 Structural vessel | 400 Basin / Shell and 450 Waterproofing | Split |
| 500 Mechanical room | 600 Equipment Set | |
| 600 Controls and electrical | 700 Electrical & Controls, with lighting in 650 | |
| 700 Features and finishes | 600 (nozzles), 800 (finishes), 900 (commissioning, training) | Split three ways |
| 800 Maintenance | 990 Service & Maintenance | |
| Custom Panel 600 Panel build | 700 Electrical & Controls | |
| Custom Panel 700 Delivery and start-up | 200 (crating, shipping, travel) and 900 (start-up, training) | Split |
| Event and Rental (no phases) | No phases | Unchanged. The sheet is a construction list. An event's lines stay their own quotation rows |
| Change orders | Not a phase. See C9 | A Change Order is already named `PRJ-00000-CO-001` |

## 7. The templates after the change

The six Estimate Templates are seeded insert-only from `estimating/data/estimate_templates.json` and can be
edited in the Desk. Checked today: **on both sites all six still match the seed exactly** (labels and line
counts: Design-Build 11 phases and 38 lines, Build 7 and 19, Design 5 and 8, Custom Panel 3 and 10, Event 0
and 7, Rental 0 and 6).

| Template | Phases after | Line moves |
|---|---|---|
| Build | 050, 150, 200, 300, 400, 450, 500, 600, 650, 700, 800, 900, 950 | "Plan check and submittals" to 150; one "Project management" line in 050 instead of one per phase; excavation and preparation labor to 300; waterproofing to 450; rough piping and labor to 500; pumps, treatment, equipment room piping and labor, nozzles to 600; panel lines to 700; finishes labor to 800; commissioning and training to 900. New: a "Travel" line in 200 and a "Punch list and closeout" line in 950 |
| Design | 050, 100, 110–140 | PM to 050 |
| Design-Build | Design's and Build's together | As those two. It has no value stream and is kept for older estimates |
| Custom Panel | 050, 100, 200, 700, 900 | Panel lines to 700; crating, shipping and travel to 200; start-up and training to 900 |
| Event, Rental | none | None |

050 is the General Conditions number (C2). 650 Lighting appears in Build with no lines until a job needs
them; a phase with no priced lines makes no quotation row. 850, 960 and 990 are in no template: an
estimator adds them when a job needs them. 970 is refused (C10).

As built in the first build (C1-A, never merged; section 0.4 replaces all of it):

- Every phase is labeled with the list's title and, except in Custom Panel, takes the list's "includes"
  text as its scope. Custom Panel keeps short scopes of its own ("Crating, shipping and travel."), because
  the list's are written for a fountain on site.
- "Plan check and submittals" takes `01 33 00` and the new "Punch list and closeout" line `01 77 00`, the
  sections added for those activities. Every line now sits in its code's home activity, so none shows the
  soft note of C5.
- Design-Build keeps the optional lines only it had (core drilling, cast-in-place concrete, chemical
  controller, underwater lighting, manifold materials, tiling), each moved to its code's activity.
- The seed before the change is kept, frozen, in `estimating/data/estimate_templates_before_activity_codes.json`.
  `patches/estimate_templates_activity_codes.py` rewrites a site's template only while it matches that copy
  exactly (description, every phase and line, a quantity of 1, no unit cost or basis). An edited template
  is left alone and gets a comment saying so. On 2026-12-10 all six on both sites had `modified` equal to
  `creation`, so Design-Build, Build, Custom Panel and Design would move. Event and Rental don't change.

## 8. Existing records

Counted read-only on 2026-12-10.

| | Prod | TEST |
|---|---|---|
| Estimates | 1: EST-26-0001, Draft, 8 phases (100–800, all relabeled for the job), 75 lines | 3: EST-26-0001 (demo, Issued, 7 phases, 13 lines, no codes); EST-26-0002 and EST-26-0003 (today's test records, 2 phases and 4 lines each) |
| Schedules of Values | 0 | 1: SOV-26-0001 (demo, Locked, 12 lines on 100–700) |
| Pay Applications | 0 | 2: PAY-26-0001 and PAY-26-0002 (demo, Certified and submitted, 12 lines each) |
| Change Orders from an estimate | 0 | 1: PRJ-00776-CO-001 (test, Draft) |
| Estimate Templates | 6, unedited | 6, unedited |
| Project phase groups (`Phase NNN`) | 58 on 11 projects | 40 on 9 projects |

**Nothing is forced to move.** A phase number is any integer and each record stores its own labels, so an
old estimate, schedule or pay application keeps working on its old numbers once 4.4 stores the labels. A
submitted pay application can't be changed anyway.

- **Prod EST-26-0001.** Its eight phases match a bid already submitted, so it is re-phased as a **New
  Revision** in a later session, through a card: revision 1 stays as the bid that went out. Its 800 holds
  lodging, per diem, mileage and travel time, which is 200 Mobilization & Travel on the sheet. No phase on
  it has a rate override, so moving a line between phases doesn't change its price. A line-by-line
  proposal exists but is kept outside this public repository, because it describes a customer's bid.
- **TEST demo records** (EST-26-0001, SAL-QTN-2026-02076, SOV-26-0001, PAY-26-0001, PAY-26-0002) are left
  alone. The label backfill in 4.4 would write SOV-26-0001's phase labels; that needs the operations
  manager's OK first, or SOV-26-0001 is skipped and keeps the old default labels on screen.
- **TEST EST-26-0002, EST-26-0003 and PRJ-00776-CO-001** are test records already marked safe to delete.
  Left alone.
- **Templates:** a patch rewrites the six seeded templates, and only those that still match the old seed
  exactly; any template edited in the Desk is skipped and listed in the patch's log. It writes prod data,
  so it needs the operations manager's OK before merge. C12.
- **Suggestions** learned from old estimates follow by label (4.5), so the "Rough-in" lines offered today
  under 300 are offered under 500 Plumbing Rough-in.

## 9. The Field Use column, timesheets and activity types

The sheet marks 17 codes for crew timecards and two (100, 150) as office only. In the app that column
touches the **Time Kiosk**, not the estimate:

- The kiosk (`/kiosk`, `api/time_kiosk.py`) offers every **Activity Type** on the site as a chip, sorted by
  name. The pick becomes the Job Interval's time category and the Timesheet Detail's `activity_type`, next
  to the project and task.
- Prod has ERPNext's six default Activity Types (Execution, Research, Planning, Communication, Proposal
  Writing, Travel). The kiosk has 15 entries in total, the last on 2026-10-27, so crews' time is not kept
  there today.
- Inserting an Activity Type runs `workforce/costing.py`, which adds an Activity Cost row per employee from
  their pay rate. Sixteen new types means sixteen rows per employee.

Named `000 General Conditions`, `500 Plumbing Rough-in` and so on, the field codes would sort in work order
on the kiosk, and timesheets would carry the same code as the estimate (rule 5). That is a separate change
with its own side effects, so it is choice C13, not part of this PR.

## 10. The choices

**Decided 2026-12-10: the recommended option for every choice.**

Every choice has a recommendation. **C1, C2, C4, C11, C12 and C13 need a real decision.** The rest can take
the recommendation unless something looks wrong.

### Need a decision

**C1. Do the activity codes become the estimate's phases?**
- **A. Yes. The 19 codes replace today's default phases, with the sheet's titles as written.** (Recommended)
  One numbering across estimate, quotation, Schedule of Values, pay application and planner, with no schema
  change. A quotation lists one row per activity with lines, so a typical build has 10 to 13 rows instead
  of 7 or 8. An estimator can still relabel a phase for a job.
- B. A separate activity field on each line, with phases left as customer-facing groups. Two numbering
  systems on one estimate, which is the confusion this sets out to remove.
- C. Map phases to activities in reports only. Rule 5 is not met.

**C2. What number does General Conditions get, given that 0 means "no phase"?**
- **A. 050, and the sheet's 000 becomes 050 too.** (Recommended) The sheet already steps by 50s. Stored,
  printed and timecard codes stay identical, and a blank phase can never mean General Conditions.
- B. Store 0 and add a separate "no phase" flag for events. A blank phase then silently means General
  Conditions, and every event estimate changes shape.
- C. Print "000" but store 50. Different numbers on the screen and in the data, and on Task.

**C4. Where does project management go?**
- **A. All PM and supervision in 050, one line per estimate.** (Recommended) The sheet's 000 is defined as
  "project management, supervision", and rule 7 wants general conditions on their own code, not buried in
  production codes.
- B. Keep a PM line in every phase, as the templates do today. Production unit costs then carry PM.

**C11. Project task trees (supersedes decision 2026-10-12)**
- **A. New projects use the new codes. The 10 active projects keep their trees until they close.**
  (Recommended) A new planner phase template from the field activities (050 to 950); the DOC-0041 template
  is marked superseded; the planner excludes 960, 970 and 990 instead of 800. Mid-job schedules are not
  disturbed. A new decision note supersedes 2026-10-12.
- B. Re-tree the active projects too. It can't be automated: old 400 and 700 each split across several
  new codes, so each tree is redone by hand.
- C. Leave projects on the old numbers. Estimate and project then use the same numbers for different work.

**C12. Moving existing records**
- **A.** (Recommended) A patch for the six templates (prod data, needs an OK before merge); no patch for
  estimates; prod EST-26-0001 re-phased as a New Revision by card in a later session; the label backfill on
  TEST's SOV-26-0001 only with an OK, otherwise skipped.
- B. Edit the templates by hand in the Desk on each site instead of a patch.
- C. Re-phase EST-26-0001 in place, with no revision kept of the submitted bid.

**C13. Field Use and the Time Kiosk**
- **A. A separate follow-up PR after the codes settle:** 16 field Activity Types named by code (not CO-###, which is per change order), office-only
  ones kept off the kiosk, ERPNext's six defaults disabled. (Recommended)
- B. Include it in this PR.
- C. Not at all. Timecards stay where they are kept today.

### Take the recommendation unless something looks wrong

**C5. Detail codes.** **A. Keep the catalog's sections; each gets a home activity; picking a code suggests
its phase; a code under another activity shows a soft warning, never a refusal.** (Recommended) B. Use the
sheet's per-activity references as the line codes (less precise, see section 3). C. No line codes,
activity and cost type only.

**C6. New sections.** **A. Add the ten from 5.3 plus signage and hangers, each verified against the PDF
first, which means downloading it.** (Recommended) B. Not now: those lines stay blank-coded.

**C7. The judgment calls in 5.1.** Approve the table as it stands, or name the rows to change. The three
that most need a look: equipment room piping (600 or 500), manifolds (500 or 600) and solenoid valves (600
or 700).

**C8. Cost types.** **A. Stored values stay; the editor, schedule and reports show the letters and the
combined code (`500-L`); "Expense" is labeled "Other (O)".** (Recommended) B. Rename Expense to Other in
the data, which rewrites every line, template line and schedule line.

**C9. Change orders.** **A. Not a phase.** A change order request's lines keep their activities, and the
Change Order's own number (`…-CO-001`, shown as `CO-001`) tags them on the schedule and pay application,
as the COR step and "Add Approved Change Orders" already do. Job cost reads activity × cost type × CO.
(Recommended) B. A CO phase on every change order request, which loses the activity breakdown.

**C10. 960, 970 and 990 on an estimate.** **A. 970 Rework is refused on an estimate (it is job cost only);
960 and 990 are allowed but in no template.** (Recommended) B. All three allowed.

**C14. Schedule of Values item numbers.** **A. From the activity code: 500.1, 500.2.** (Recommended) The
G703 then reads against the code list. B. By position in the schedule: 1.1, 2.1. Either way an existing
schedule keeps the numbers it has.

## 11. What the first build did (C1-A: superseded by section 0, never merged)

Built as listed below, with these differences, found while building:

- **Nesting** is 101 to 149 under 100, not only 110 to 140, so a design stage numbered 115 still nests.
- **No label backfill** (4.4): old schedules read their labels from their estimate when drawn.
- **The planner's new template** is "Fountain activity phases (050-950)", one phase per activity the list
  plans ahead (050 to 950, including 100, 150 and 850), named `Phase 050` and so on (`phase_name` now pads
  to three digits). Its tasks and checklists are DOC-0041's, each moved to its code's home activity, plus a
  task for each activity DOC-0041 had none for. It is seeded *Needs review*, from its own file
  (`project_enhancements/data/planner_activity_phases.json`) so the DOC-0041 script never overwrites it,
  by `patches/seed_planner_activity_phases.py`.
- **DOC-0041 is marked superseded in its Notes only.** It stays offered, for the projects still on Phase
  100 to 700.
- **An Estimate Template refuses phase 970** too, as an estimate does.
- **Not in this PR:** the AI plan draft (`api/planner_ai_draft.PHASES`) still describes the house phases
  as 100 to 700, so a new project drafted by it gets the old numbers. That is a follow-up.

The plan as written before the build:

- `estimating/rules.py` and `public/js/estimating/editor.js`: the new `DEFAULT_PHASE_LABELS` (both twins),
  each activity's field use, typical cost types and reference; 970 refused on a line.
- `estimating/estimate_math.py` and `public/js/estimating/estimate_math.js`: explicit nesting (4.2), shared
  cases in `tests/data/`.
- `estimating/pay_app_math.py`: item numbers by code (C14). `billing_reports.py` and `pay_app_editor.js`:
  group by phase, titled by the stored label (4.2, 4.4).
- Schedule of Values Line and Pay Application Line: a `phase_label` field, filled on creation.
- `quality/cost_codes.py`: a home activity on every section and resource code, and the verified new
  sections (C6). The WI-077 rules hold: verbatim CSI titles, no invented six-digit siblings.
- `rules.same_word`: the prefix fix (4.5), with the case in `tests/data/phase_label_cases.json`.
- `estimating/data/estimate_templates.json` and a patch for the seeded templates (C12).
- `project_enhancements/planner_templates.py` and its seed: the exclusion list and the new phase template
  (C11).
- Tests in the bench-free tier, wired as `ci.yml` already runs `test_estimating_rules`,
  `test_estimate_math` and `test_cost_codes`. The estimating README, the CHANGELOG and a version bump.

Not in step 2: re-phasing prod EST-26-0001 (a card, later), the Time Kiosk activity types (C13), and the
ClaudeBrain decision note (written when C11 is decided).
