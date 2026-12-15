# Working in this repository

`erpnext_enhancements` is Sapphire Fountains' custom Frappe app: ~211k lines of Python
across 40+ modules customising ERPNext for a fountain design, build, service and rental
business. It runs on Frappe/ERPNext v16 and deploys from `main` to Google Cloud.

[`README.md`](README.md) has the module map, the wiring model, and an index of the
per-directory READMEs — every module documents itself next to its code. Read those rather
than the tree. [`PLAN.md`](PLAN.md) is the migration master plan; open work is tracked as
`WI-xxx` files in [`work-items/`](work-items/).

## Mandatory: version + changelog on every change

**Every change bumps the version and adds a changelog entry.** Three things must agree:

1. `erpnext_enhancements/__init__.py` → `__version__`
2. `package.json` → `"version"`
3. A new dated section in [`CHANGELOG.md`](CHANGELOG.md), Keep a Changelog format

Semver: PATCH for fixes/docs/refactors, MINOR for new features or endpoints, MAJOR for
breaking changes. CI has a hard `version-sync` gate comparing (1) and (2) on every push, and
`release.yml` refuses to tag when they disagree — so a half-finished bump fails the PR.

Write the changelog entry properly. This changelog is the best available history of *why*
a workaround exists — when you work around an upstream Frappe bug or a platform limit, that
explanation belongs here. The `/release-prep` skill walks the whole ritual.

## Gotchas

Verified, and all of them expensive to rediscover:

- **Indentation is mixed and you must match the file you're editing.** Frappe convention is
  **tabs**, and `ruff format` is configured for tabs, double quotes, `line-length = 110`.
  But several files — most of `api/`, for instance — use 4 spaces. `api/README.md` lists
  which files in that package are tabs. Never "normalise" a file you're only touching.
- **`ruff check` is advisory in CI** (`continue-on-error`) because of a known pre-existing
  backlog. A red lint job is probably not your bug. Do not run a repo-wide `ruff --fix` or
  `ruff format` as a drive-by — it will bury your actual change in thousands of lines.
- **There is no Frappe integration-test job in CI.** It was removed because it never
  reached our assertions: Frappe v16's test-record auto-generation walks the whole ERPNext
  doctype dependency graph and kept aborting on environment gaps. Most suites under
  `tests/` need a real bench (`bench --site <site> run-tests --app erpnext_enhancements`);
  CI runs only the bench-free ones.
- **Bench-free suites split between `unittest` and `pytest`, and the split is load-bearing.**
  `python -m unittest` silently cannot collect pytest-style function tests — the QuickBooks
  suite ran nowhere and broke unnoticed for weeks because of this. A new bench-free
  *pytest* suite must get a `python -m pytest` step, not be appended to a unittest module
  list. Each bench-free suite installs its own `frappe` stub in `setUpModule`, so several get
  their own CI step to keep them from cross-talking.
  **New suite steps go at the end of `unit-tests-2` in `.github/workflows/ci-suites.yml`, not
  in `ci.yml`.** GitHub will not start a run from a workflow file over 500 KB, and it does not
  say so with a red check. At 511,926 bytes `ci.yml` was one step from the limit, and the PRs
  that crossed it got a run that "likely failed because of a workflow file issue", with no
  jobs and no CI at all (v1.926.1). So the suites span two files: the first 322 steps in
  `ci.yml`'s `unit-tests`, the rest in `ci-suites.yml`. A suite's own "CI runs this suite"
  check must read the file its step is in; `tests/test_suites_are_in_ci.py` reads both.
  `version-sync` fails any workflow file over 450,000 bytes. When `ci-suites.yml` gets there,
  split it the same way and add the new file to that test's `CI_FILES`.
- **Defensive hooks are load-bearing.** `doc_events` fire during ERPNext's own test
  bootstrap, before this app's custom fields exist. That is why custom-field reads use
  `getattr(obj, "field", None) or ""` and column-filtered queries guard with
  `frappe.db.has_column(...)`. Preserve those guards; removing one turns a fresh-DB install
  into a crash.
- **The repo is the source of truth for customizations, and deletion is two steps.**
  ~521 Custom Fields and ~409 Property Setters live in `fixtures/*.json` and are applied by
  `bench migrate`. Removing a record from the JSON only stops managing it — it does **not**
  delete it from the database. You also need a one-shot patch calling
  `frappe.delete_doc(...)`. See [`fixtures/README.md`](erpnext_enhancements/fixtures/README.md).
- **Every custom DocType must sit in its declared module.** `tests/test_doctype_modules.py`
  asserts it against the filesystem and fails the build otherwise.
- **A `default` on a *new* field of a Single doctype never reaches the row that already
  exists.** A Single stores one row per field in `tabSingles`; `bench migrate` adds no row for
  a newly declared field, and `load_from_db` applies no defaults — they fire in `new_doc()`,
  i.e. on a fresh install and never again. So the field reads `None`/`0` on every existing
  site while the JSON says otherwise. Harmless until a controller *rejects* that value: adding
  37 fields to Chat Settings made its settings page **unsaveable**, because `validate` refused
  the fifteen zeros (v1.277.3). Note the shape of it — saving a Single deletes and re-inserts
  every field row, so a page anyone actually uses self-heals on the next save, and the ones
  that bite are the settings for **dormant** features, where the first save is the one you
  need and the one that fails. Ship a backfill patch with the fields; there are 23 Singles in
  this app. Chat Settings and its backfill patch were both deleted with the chat module in
  v1.426.0 (ADR 0011), so that example is history rather than a file you can open — copy the
  shape from
  [`patches/backfill_marketing_settings_defaults.py`](erpnext_enhancements/patches/backfill_marketing_settings_defaults.py),
  which fills a field **only** where `tabSingles` has no row for it, never over a stored falsy
  value: an unticked box and a deliberate `0` are not the same fact.
  **The inverse bites too: code that writes ONE field of a never-saved Single wrecks the rest.**
  A Single with no rows loads from `new_doc()` and shows every JSON default; the first
  `set_single_value` — a cache, a "last run" stamp — makes `load_from_db` read `tabSingles`
  instead, every field without a row loads blank, and `_fix_numeric_types` turns a blank
  **Check** into 0. The Project Planner's cache of the shop's coordinates silently switched drive
  padding and Google Routes off this way (v1.578.1). Before code writes a field of a Single, write
  every missing default first (`project_planner_settings.materialize_defaults`).
- **On a *normal* doctype the same `default` reaches every existing row — the exact opposite
  — and a backfill patch written for the Single behaviour will silently match nothing.**
  Adding a column with a default is one `ALTER`, and MariaDB writes the default into every row
  as part of it. So `Chat Relay Job.auth_identity` (`default: "USER"`) was `USER` on the entire
  existing queue before any patch could look at it, and the patch keyed on
  `coalesce(auth_identity, '') = ''` matched zero rows, committed, and recorded itself in
  `tabPatch Log` — which is indistinguishable from a successful run (v1.280.3). **"New field,
  existing rows" has two opposite answers depending on the storage model, and neither is the
  one you assume.** Check which you are on before choosing the predicate, and prefer a
  backfill keyed on the *rule the writer applies* over one keyed on emptiness: emptiness is a
  fact about the schema migration, not about the data.
- **And the table those rows live in is not a doctype table, so reading it through
  `db.get_value` cannot work.** `tabSingles` has exactly three columns — `doctype`, `field`,
  `value`. No `name`, no `creation`. But `frappe.db.get_value` and its siblings default to
  `order_by="creation"`, so `get_value("Singles", {...}, "value")` compiles to a query ending
  `ORDER BY creation` and raises `OperationalError (1054, "Unknown column 'creation' in 'ORDER
  BY'")` on every site, every time — a read that *cannot succeed*, not one that might fail. Use
  `get_single_value`/`set_single_value`, or pass `order_by=None`. What makes it worth a rule is
  that reaching into `tabSingles` directly is the **careful** move: it is the only way to tell
  "never saved" (no row) from "deliberately 0", which is precisely the distinction the two
  bullets above make matter. v1.395.0 shipped one in a patch — and **a patch that raises aborts
  `bench migrate`, which on this repo is the deploy.** Prod ended up schema-synced with 29 new
  doctypes, 3 of 8 patches applied, no fixtures, no Property Setters, no `after_migrate` hooks
  and a day-old asset bundle, while `__version__` reported the new release, so every cheap
  check said it had installed. `tests/test_singles_table_access.py` fails the build on it now.
- **A trailing-space check written in SQL is always false, so the query reports clean on data
  that is genuinely broken.** MariaDB's default collation is PAD SPACE: non-binary string
  comparison ignores trailing spaces, so `WHERE item_name <> TRIM(item_name)` returns **0** on
  a table with three offenders. Two siblings of the same trap — `LIKE '%,'` misses a trailing
  comma when the row also ends in a space (`PLATE, WALL, ... STAINLESS STEEL, ` does), and
  `col <> UPPER(col)` never fires under a `_ci` collation, so a case audit reports full
  compliance. All three were live on `tabItem` and all three were found only because the SOP's
  own hand-counted figures disagreed with the query (v1.335.0). Use `BINARY`, compare
  `LENGTH()`, or do the check in Python where a trailing space is still a character —
  `inventory_enhancements/item_naming_rules.py` takes the last route and says why. **Note the
  failure direction: it passes.** An acceptance criterion or KPI written the obvious way
  reports clean forever and nobody goes looking.
- **A Desk Page that shares its address with a DocType is never reached.** Frappe's router makes a
  route out of every DocType the user can read by slugging its name (`warehouse-map` for
  `Warehouse Map`), and asks "is the first part of the address a DocType?" before "is it a page?"
  (`router.js` `setup` and `segment_kind`, read at v16.56.0; a Workspace is asked before both). So
  a Page `warehouse-map` beside a DocType `Warehouse Map` opens the DocType's list view for
  everyone who can read it, and the page for everyone who cannot: one address, two destinations,
  no error in either. The Warehouse Map's DocType is `Warehouse Floor Map` for this reason
  (v1.818.0). `tests/test_warehouse_map.py` holds every Page in the app against every DocType in
  the app, and `tests/test_workspaces.py` does the same for Workspaces; neither can see a clash
  with a DocType that ERPNext or Frappe ships, so check the name of a new Page against those by
  hand.
- **A `www/` controller whose filename contains a hyphen is never imported by Frappe**, so
  its `get_context()` silently never runs. `stripe-return.py` was broken this way from the
  day it was written. `scripts/check_www_controllers.py` guards it in CI.
- **Global assets ship as esbuild bundles (`name.bundle.js/css`), not raw `/assets` paths.**
  Raw paths are served immutable for a year with no content hash, so edits never reach a
  device that already cached them — the "fix works on desktop, phones still broken" bug.
  The two vendored UMD libraries are deliberate exceptions: bundling them would capture
  their exports instead of letting them set `window.Vue` / `window.Gantt`.
- **`stripe_payments` deliberately has no Stripe SDK dependency.** The host is a managed
  server where packages can't be pip-installed, so it talks to the Stripe REST API with
  `requests` and hand-rolls webhook signature verification, mirroring the QuickBooks
  client. Don't "fix" this by adding the SDK.
- **The sibling `frappe` and `erpnext` checkouts are on `develop`, and production is not.**
  If you have `../frappe` and `../erpnext` alongside this repo, their working trees read
  `17.0.0-dev` while the site this app deploys to runs **16.x**. Reading them to settle a
  question about framework behaviour is the right instinct and the wrong tree: line numbers
  differ substantially in `permissions.py`, `db_query.py` and `api/v2.py`, and behaviour
  differs too — v17 adds `QUERY` to `SAFE_HTTP_METHODS`, and deprecates the legacy `?cmd=`
  route that v16 still dispatches *before* it looks at `request.path`. Two design documents in
  one day cited v17 line numbers as v16 fact before this was noticed; a claim about the
  framework is only worth as much as the tree it was read from.
  **And neither the version-16 branch nor any one tag is production: prod's version moves.** The
  `app-upstream-prod` run (`bench update --pull`, which follows version-16 head) upgrades prod
  whenever it runs. On 2026-10-23 alone, prod went from frappe and erpnext **16.50.0** to frappe
  **16.53.0** and erpnext **16.52.1** at about 17:57.
  - **Read the tag that matches prod's current `app_version`.** Check it first with
    ``SELECT app_name, app_version FROM `tabInstalled Application` `` (read-only, through the ERPNext
    MCP). Then read `git show v16.52.1:<path>`, or
    `gh api "repos/frappe/erpnext/contents/<path>?ref=v16.52.1" --jq .content | base64 -d`.
  - **Prefer calling the framework's validators over copying their rules.** A copy is right on the
    day it is written and wrong after the next upgrade.
  - **The proof is ERPNext's Task date checks.** At v16.50.0, `validate_parent_project_dates`
    refuses any of the four expected and actual dates outside the project's window, on every save.
    From v16.52.1 it judges only the expected dates, only when a named field changed
    (`report_date_conflict`), and only warns on a reschedule.
  - **This cost three rounds.** #1361 (v1.742.0) was first written against the branch head, then
    redone against 16.50.0, and its hand-copied 16.50.0 rules over-warned the same evening.
    v1.743.0 replaced them with a call to the installed controller's `validate_dates` on an
    unsaved copy (`api/project_planner.erpnext_date_problems`).
- **Frappe's email wrapper is already full-width, and a narrow email is always your own
  doing.** `frappe/templates/emails/standard.html` sets its container to
  `width="{% if header or with_container %} 600 {% else %} 100% {% endif %}"`, and nothing in
  this app passes either argument — so the framework gives us 100% width, no card, no
  padding. Every centred box this app ever sent came from a `max-width` div written into the
  message body. All email chrome now lives in `templates/emails/_shell.html`; add a container
  anywhere else and `tests/test_email_design.py` fails the build. Related, and both verified
  on prod rather than assumed: Premailer keeps `@media` blocks *and* inlines descendant rules
  onto the attribute-less tags `md_to_html()` emits (the only way to style the morning
  briefing), and MSO conditional comments survive its lxml round-trip. See
  [`docs/email-design-system.md`](docs/email-design-system.md).
- **A `Notification` body *can* `{% extends %}` a file template — don't.** frappe's jenv keeps
  its loader through `overlay()`, so inheritance resolves from a DB-stored string. But in a
  child template anything outside a `{% block %}` is **silently discarded**, and a mistyped
  extends path raises inside `Notification.send()`'s own `except`, which logs an Error Log and
  drops the email. Both failures are invisible in a field people edit through the Desk, so
  Notification bodies call the `ee_*` Jinja globals instead. For the same reason they use
  `doc.get("field")`, never `doc.field`: a Document raises `AttributeError` on a missing
  field, and that is another silently dropped email.
- **A report's `.html` print format is compiled whole — comments included — so a double brace
  written in prose becomes running code.** `frappe.template.compile` begins with
  `str.replace(/{{/g, "{%=")` across the entire file before it parses anything, and then
  compiles into `with(obj){ … }`, where a name absent from the render context falls through to
  global scope and **throws** rather than coming back `undefined`. `crew_qualification_roster`
  described the frappe wrapper as emitting the letterhead *around a double-braced `content`* in
  its header comment. `render_grid` assigns `opts.content` **from** that very render, and
  `content` is not a browser global either (checked: not a property of `window`), so Print and
  Download PDF both threw `ReferenceError` and produced **nothing** from v1.397.0 to v1.424.0 —
  on the one artefact in this app whose entire purpose is to be printed and handed to an
  insurer. `typeof x` is the only safe probe for a maybe-absent name. Compile also flattens
  every carriage return, tab and newline to a space, so a `//` comment inside a template
  block swallows the rest of the file, and it escapes only the *last* apostrophe in each
  text run.
  **And `data` is not the result.** `render_grid` passes `data` *and* `original_data`; `data`
  is `get_data_for_print()`, the rows as currently sorted **and inline-filtered on screen**, so
  re-sorting reorders the sheet and a column filter silently drops rows from it. Read
  `original_data`, behind a `typeof` guard. Note what both failures have in common with the
  trailing-space bullet above: the prose reads as documentation and the sheet reads as
  complete, so nothing looks wrong. Rendering the template is the only check that finds them —
  port `microtemplate.js` into node and run the file through it.
  `tests/test_hr_qualification_roster.py` now fails the build on a double brace anywhere in
  that file, and checks every identifier the compiled template would read against what
  `render_grid` actually passes.
- **A DocType controller that fails to import is `force`-deleted, silently, by `bench migrate`
  — and the commonest way to fail is a one-letter class name.** Frappe resolves a controller
  with `classname = doctype.replace(" ", "").replace("-", "")`. It strips characters and does
  **not** title-case, so `Project Scope of Work` resolves to **`ProjectScopeofWork`** — lower
  case `o`, because "of" was lower case in the DocType name. A class called
  `ProjectScopeOfWork` is invisible to it, `get_controller` raises `ImportError`, and
  `remove_orphan_doctypes()` — which runs on *every* migrate — passes anything that raises to
  `frappe.delete_doc(..., force=True)`. So the DocType is created by model sync and
  force-deleted in the same migrate. That happened twice here, v1.452.1 and v1.452.2, and each
  time the deploy exited 0, the version string read correctly, and nothing reached the Error
  Log; the only trace was a `Deleted Document` row. **The table survives**, because MariaDB DDL
  auto-commits and outlives the rollback of the row that caused it — production was left with a
  26-column `tabProject Scope of Work`, no DocType, and a Custom Field on Project that was a
  Link to something that no longer existed. It also resists the obvious check: importing the
  controller by hand looks fine, because you ask for the class name *you* chose rather than the
  one Frappe derives. `tests/test_doctype_controller_names.py` fails the build on it now, and
  111 child tables plus 144 other doctypes were clean — this is a one-letter trap, not a
  widespread one. `override_doctype_class` entries are skipped by the sweep entirely.
- **A `doctype_js` file and the bundle it `frappe.require`s can reach a Desk tab from two different
  deploys.** The script travels in the form's meta; the bundle is resolved through the tab's
  `frappe.boot.assets_json`, which is as old as the tab. A tab open across a deploy gets the new script
  (meta cache cleared by another tab) over the old hashed bundle, or over a `window.sf_*` installed
  earlier, and the first call to an export the old bundle lacks throws — v1.816.0 put "pt.merge_views is
  not a function" in front of every Project opened in such a tab. So when a form script starts calling
  something new from a bundle, bump the bundle's `VERSION` and the level the script checks before it
  mounts (`REQUIRED_LOGIC_LEVEL` in `project_enhancements.js`); a too-old bundle draws a "Reload this page"
  note, never a throw or a `msgprint`. `scripts/test_procurement_tracker.mjs` holds the two numbers equal.
- **Merging to `main` does more than deploy this app's code.** The prod deploy `FLUSHDB`s
  **both** redis instances — `:13000` and `:11000` — and restarts the bench. The `:11000`
  flush destroys every queued background job, silently, whether or not it had anything to
  do with the change being merged; it is the confirmed cause of a batch of Drive folders
  that were never created. If a change enqueues work that matters, it must be re-drivable
  after a deploy rather than assumed to have run.
  **From v1.877.0 a merge reaches prod only once someone approves it**, in force from the
  shared `terraform apply` that follows that merge. Until the apply, prod still deploys on
  every merge, unpinned. After it, a merge deploys the TEST VM at once, and the
  `app-deploy-prod` build waits in Cloud Build until an approver approves it, after TEST has
  been checked. So "merged" no longer means "live on prod": check prod's
  `tabInstalled Application` before saying a change is live. A prod build refuses when `main`
  has moved past its own commit, so approve the newest waiting build, the one whose
  `SHORT_SHA` matches `main`'s tip. It can still install a commit merged during its wait of up
  to 900s for the bench's lock, and then fails loudly after the restart. The flush and restart above happen at
  approval, not at merge. `infra/cloudbuild-*.yaml`, the deploy script they run
  (`infra/deploy/cloudbuild_deploy.sh`) and `infra/upstream_auto.py` run from `main` without an
  approval, so review a PR that touches them as a prod change.
  Runbook: [`infra/WORKFLOW.md`](infra/WORKFLOW.md), "Approving a prod deploy".
- **Frappe 16 refuses a SQL function written as a string field in `get_all`/`get_list`.**
  `fields=["count(name) as n"]` raises `SQL functions are not allowed as strings in SELECT` from
  `frappe/database/query.py`, and nothing bench-free can see it: the test stub's `get_all`
  accepts anything, ruff sees a plain string, and the endpoint fails only when a browser asks
  for it. v1.474.0 shipped two on a green build and the Record Matching page could not load; a
  third, in `api/feedback.py`, sat inside a `try/except` and had been returning an empty tally
  in silence. Aggregates go through `frappe.db.sql` with bound params, `frappe.db.count`, or
  v16's dict form (`{"COUNT": "name", "as": "n"}`). `tests/test_quickbooks_matching.py`
  walks every call site now.
- **Nothing may read this repository anonymously: it goes private on December 10 or later.**
  A private repository answers "Repository not found" to a read without a credential, so an
  anonymous `git ls-remote`, clone, `curl` of `raw.githubusercontent.com` or unauthenticated
  API call that works today fails on the day of the flip, in whatever deploy, job or runbook
  step holds it. The VMs fetch with a read-only deploy key each, set in the app checkout's own
  `.git/config`; the prod pin reads `main` with a read token from the Cloud Build GitHub
  connection, passed through environment and standard input, never as an argument (v1.880.0).
  Add a reader of this repository through one of those, never as a bare URL.
  Runbook: [`infra/docs/private-repo.md`](infra/docs/private-repo.md).

## Conventions

Match the file you're editing — indentation, quoting, and comment density all vary by
module, and the surrounding code is the spec. Keep `hooks.py` and the relevant module
README in sync when you add a customization; `hooks.py` is annotated and that annotation is
part of the documentation. A docs-only change must not alter executable behaviour.

Deeper procedures live in [`.claude/skills/`](.claude/skills/) and load when relevant:
`add-doctype`, `add-endpoint`, `run-tests`, `fixtures-and-patches`, `release-prep`,
`work-item`.
