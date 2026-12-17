# Smart search for the Desk: options and a small first phase

Status: **research for the operations manager to decide on** (2026-12-17). Nothing here is built.
No record, setting or test document was written on prod or TEST while this was researched. Section 8
has the questions whose answers change the build.

The request, in short: a search that finds documents from vague queries (a "decision model"), gives
a quick one-line answer to a question (a "fast model"), and gets better in other ways too.

Facts below were read on 2026-12-17 from:

- prod, read-only through the ERPNext MCP: frappe 16.63.2, erpnext 16.62.0, this app 1.933.0,
  MariaDB 10.11.19;
- the frappe source at tag `v16.63.2` and the erpnext source at tag `v16.62.0`, not the `develop`
  checkouts;
- this app's own code at 1.933.0.

**The short answer**

- The Ctrl+K box already finds records well when you type words that are in the record's name. It
  fails when the words are somewhere it does not look, when one word matches nothing, when a word is
  misspelled, or when the data is simply not on the record. Section 1.4 shows each with prod numbers.
- Most of that is fixable **without AI**, inside the search this app already has, in about 3–4 days
  (section 2). That is the recommended phase 1, together with a count of searches that find nothing,
  so the AI decision is made on evidence rather than guesswork.
- The AI layer is cheap to run (about a cent per smart query, $15–75 a month at our size) and can be
  made permission-safe by construction (section 4). Its real costs are build effort and latency.
  Recommended as phase 2, decided on phase 1's miss data. Its best first use is turning a sentence
  into **filters on an ordinary list view** ("open POs over $5k from a supplier"), not a new results
  screen.
- For questions ("how much did we bill an account this year?"), the database should compute the
  number and the model should only phrase it, or not be used at all. A model never invents a figure.

---

## 1. What exists today

### 1.1 The three search paths in frappe 16.63.2

**Ctrl+K (the awesomebar).** `frappe/public/js/frappe/ui/toolbar/awesome_bar.js` and
`search_utils.js`.

- Out of the box it fetches **no records** from the server. Every option comes from lists already
  in the browser: DocType names, reports, pages, workspaces, dashboards and recent pages. Each is
  ranked by a client-side fuzzy subsequence scorer (`fuzzy_match.js`).
- The one server call is the optional `awesomebar_search` hook (`frappe/desk/search.py:604-668`).
  It keeps only label, value, index, route, description, type and route_options from each row, and
  at most 20 rows per hook. Neither frappe nor erpnext registers one; this app does (section 1.2).
- "Search for X" (and Ctrl+G) opens the Global Search dialog.

**Global Search** (`frappe/utils/global_search.py:509-573`).

- One table, `__global_search`: **MyISAM** with a FULLTEXT index on a `content` column, which holds
  every in-global-search field value of a record as "label : value" pairs.
- It is queried with `MATCH(content) AGAINST ('+word*' IN BOOLEAN MODE)`, with no LIKE fallback.
  Prod's `ft_min_word_len` is 4, so two- and three-letter words (PO, SO, GL, QBO, SOP, KPI) are
  never indexed and never found. About 94% of the table's ~773k rows were File rows when last
  measured (2026-09-24).
- Permissions: doctype-level read first, then `frappe.has_permission(doc=...)` on each hit **after**
  the SQL `LIMIT`, so a page can come back short. The `content` snippet is not cut to the reader's
  permission levels. (Prod has no permlevel-restricted field in global search today; checked.)
- Updates go through a Redis queue drained every 15 minutes, so a new record can take that long to
  appear.

**Link-field search** (`frappe.desk.search.search_link` → `search_widget`, `search.py:39-357`).

- Matches `LIKE '%text%'` on `name`, the title field and the DocType's `search_fields`, through
  `frappe.get_list`. That applies role permissions, User Permissions, permission query hooks and
  shares.
- Ranks by how early the text appears in `name` only, then by link count (`idx`) and the sort field.
- ERPNext's own pickers (`erpnext/controllers/queries.py`) take over on many forms: `item_query`
  (raw SQL with `get_match_cond`, matching name, item name, group, the search fields and barcodes)
  and `party_query` (Customer and Supplier through the query engine, which includes `alias`).
- ERPNext's optional SQLite item index (`enable_item_search_index`) is off on prod.

**Two things in the framework that look reusable and are not:**

- frappe 16.63.2's SQLite FTS5 search (`frappe/search/sqlite_search.py`) applies **no row
  permissions** by default. A subclass has to supply its own filters.
- Frappe Flow's vector knowledge store (`frappe/flow/knowledge/`) treats the knowledge base as the
  permission boundary and does not re-check each hit against the person asking. Flow is also kept
  off on prod by this app's `allow_frappe_flow` guard.

### 1.2 What this app already changed or added

| Piece | What it does | Permissions |
|---|---|---|
| **Desk search** (`api/desk_search.py`, `global_enhancements/desk_search.js`, v1.795.0) | Records first in Ctrl+K, grouped: People (Contact, Lead), Accounts, Projects, Opportunities, Quotes/orders/invoices, Fountains and maintenance (Serial No, Sapphire Maintenance Contract and Record), Suppliers, Items. Every typed word must appear in some searched column (any order). Phone digits, email and document numbers ("707", "PRJ-707", a renamed job's old number) are understood. A score ladder ranks exact and word-start matches first, open work slightly up, ties by last modified. Recents per browser. 120 ms debounce; 1–6 ms per SQL query on prod (measured 2026-11-04). | Doctype read check, then raw SQL candidates, then `frappe.get_list(name in …)` as the person, which applies roles, User Permissions and query hooks. |
| Knowledge base rows in Ctrl+K (`hooks.py` `awesomebar_search`) | BM25 over published Knowledge Articles, with a tokenizer that keeps short acronyms. | `get_list` of the articles the person may read, then ranking. |
| Link search wrappers (`fieldlevel_filters.py`, v1.835.0/1.835.1) | Refuse a `search_link` / `search_widget` request that names a field the person cannot read at its permission level. Signature-pinned after frappe 16.60 added arguments. | Field-level. |
| **Supplier finder** (`api/supplier_search.py`, `inventory_enhancements/supplier_search_rules.py`, v1.726.0) | "Who sells this?" ranked by purchase evidence. Filler words dropped, plurals folded, part numbers squashed ("SQ 3-65" finds SQ365), a synonyms list, partial matches when nothing matches strictly. Optional "Let AI broaden": Gemini 3.8 Flash at LOW thinking, sees only the typed text and Supplier Group names, answers JSON that is treated as untrusted and bounded, cached 24 h, 60 calls per person per hour, keyword results on any failure. | Each evidence source is used only if the person can read that doctype. |
| Other lookups | Stock scan item, location and project search; QR and barcode `resolve_scan`; planner search; the KB's MCP tool. | Each checks its own doctype read. |

`api/search.py` (the pre-v1.795.0 Ctrl+K search over `__global_search`) is kept but no longer called.

Two gaps to carry into any new work:

- Desk search reads candidates with raw SQL, so frappe's field-level filtering never sees it. Every
  column it matches or shows today is at permission level 0 on prod (checked against prod's Custom
  Fields and Property Setters). Any field added to it must be too, or be stripped per person.
- The awesomebar list is about 300 px tall, roughly seven one-line rows, so ranking matters more than
  recall.

### 1.3 Prod facts that shape the design (read-only, 2026-12-17)

| What | Count | Why it matters |
|---|---|---|
| Enabled System Users | 19 (15 active in the last 14 days) | Volume is small: cost is not the constraint, latency and correctness are. |
| Searchable core records | Project 673, Account (Customer) 1,858, Contact 3,351, Lead 226, Opportunity 868, Item 1,695, Supplier 1,125, Quotation 712, Sales Invoice 1,693, Purchase Order 347, Address 1,086 | About 14k records. Everything fits in memory; no search engine or vector database is needed for size. |
| Larger tables | Journal Entry 14,507, Payment Entry 1,510, Task 9,145, Comment 54,914, File 45,115 | Searching notes and files is a different, bigger project. |
| Who can read invoices and payments | Sales Invoice, Journal Entry, Payment Entry: 8 of 19 users each | A question about billing can be answered for 8 people only, and must say nothing to the rest. |
| Who can read Project money totals (permlevel 3) | 7 of 19 | Eight Project totals sit at permlevel 3. An AI answer must never use them for anyone else. |
| User Permissions | Company on 23 users and Employee on 21 (all doctypes), Project on 2 | Row-level restrictions exist and must be applied by the framework, not re-implemented. |
| Item model numbers | 391 Items have `custom_model_no`; 914 have a description different from the name | Neither field is searched by Ctrl+K or by Item link fields (Item's `search_fields` are item name, group, customer code and item code). |
| Aliases | Account `alias` filled on 2 of 1,858; Supplier `alias` on 0 of 1,125; Project former name on 427 of 673 | The alias field exists and is already searched by ERPNext's party pickers, but nobody fills it and Ctrl+K does not read it. |
| Names with a two- or three-letter capitalized word (acronyms, LLC and the like) | Accounts 200 (11%), Suppliers 125 (11%), Projects 79 (12%) | Invisible to Global Search; fine for Desk search, which uses LIKE. The reverse case (typing the acronym for a spelled-out name) needs aliases. |
| Project location and dates | Site address text on 79 of 673; coordinates on 88; Account on 445; expected start on 397; actual start on 0 | "That job in Park City last spring" is limited by the data before it is limited by search. |
| AI use, last 60 days | Morning briefing 225 calls (13 people); work breakdown 16; item naming 1. Supplier finder "Let AI broaden": **0 calls since it shipped** (usage tracking is on). | An opt-in AI tick box went unused. AI that people must remember to switch on will not be used. |
| Assistant (Triton widget) | Enabled, classic mode; 16 of 19 users hold Assistant User; tool calls in the last 30 days came from 3–4 people | Staff do not reach for the assistant to find things. They do use Ctrl+K. |

### 1.4 Where it fails real users

| Someone types | What happens today | Why |
|---|---|---|
| An acronym or short name for an Account whose name is spelled out | Nothing, unless the letters happen to appear in the name | Ctrl+K does not read `alias`, and almost no alias is filled in. |
| A misspelling ("fountian", one wrong digit in a phone number) | Nothing | Every word must be a literal substring. |
| "3656 LH" for an item coded 3656LH | Nothing | Spacing and punctuation are not squashed in Ctrl+K (the supplier finder does squash). |
| A model number kept only in `custom_model_no`, or a word only in the description | Nothing, in Ctrl+K and in Item link fields | Those fields are not searched. |
| "fountain job in Park City last spring" | Nothing | Every word must match; "job", "in", "last" and "spring" match no record. Dates are not understood. Only 79 Projects carry a site address. |
| A supplier's name, wanting their open POs | The Supplier shows; its Purchase Orders do not | Purchase Order is not in Ctrl+K's groups. |
| "how much did we bill an account this year?" | Nothing useful | A question needs a sum, not a lookup. |
| PO, SOP or QBO in Ctrl+G | Nothing | Global Search's four-letter minimum. |

There is no record of what people actually search for or how often they come up empty. Recents live
in each browser, and nothing logs a miss. Phase 1 adds that measurement (section 2, item 7).

---

## 2. Non-AI improvements first

Effort is focused build time including tests and review: XS under half a day, S about a day, M two
to three days, L a week or more. All of these extend the existing desk search; none needs a new
package (the host cannot install Python packages).

| # | Improvement | Effort | Payoff | Notes |
|---|---|---|---|---|
| 1 | **Look where people's words are**: Account and Supplier `alias`, Item `custom_model_no` and description, Project site address | XS | High | 391 model numbers and 914 descriptions become findable. All four are permission level 0. |
| 2 | **Purchase Orders in Ctrl+K**, by number, supplier and project | S | High | Matches the 2026-12-17 ops priority on supplier lookup. One more query per keystroke. |
| 3 | **Forgiving words**: drop filler words ("the", "job", "that"), fold plurals, squash part numbers | S | High | Reuse `supplier_search_rules.query_terms` and `squash`, which are already tested. |
| 4 | **Partial fallback**: when every-word matching finds nothing, show the records that match the most words, marked as partial | S | High | Turns most "nothing found" into a short list. The supplier finder already does this. |
| 5 | **Mine first**: a small boost for records the person owns or is assigned | XS | Medium | `owner` and `_assign` are columns on every table. |
| 6 | **Item link fields find model numbers**: add `custom_model_no` to Item's `search_fields` (a Property Setter fixture) | XS | Medium | Applies to both frappe's picker and ERPNext's `item_query`, which reads the same search fields. |
| 7 | **Miss log**: count searches that found nothing, per day; optionally keep the text for 90 days, readable by System Managers only | S | High (it decides phase 2) | One small doctype and a prune job. Whether to keep the text is question 2 in section 8. |
| 8 | **Did you mean**: when nothing matches, compare the words with a cached list of titles (about 14k strings, Python's `difflib`) and offer the closest | M | Medium | Phase 1b, once the miss log shows how common typos are. |
| 9 | Aliases filled in: short names and acronyms on the Accounts and Suppliers people actually abbreviate | XS code, ongoing curation | Medium | Who fills them is question 3. |
| 10 | Pinned results and recents that follow a person across devices | M | Low–medium | Backlog. Recents per browser exist. |
| 11 | Rebuild Global Search (InnoDB, files excluded) | L | Low | Not recommended: Ctrl+K no longer depends on it, and it touches a framework table. |

Not offered again: type-prefix filters ("p candi"), a "/" key to open search, and Employees in
search. These were declined on 2026-11-04 when Desk search was designed.

---

## 3. The AI layer

### 3.1 Shape: two tiers, one gate

```
typed text ──► deterministic search (as today, every keystroke, < 300 ms)
      │
      └─ on Enter, or an "Ask" row, when the text reads like a sentence or a question
            │
            ▼
   ROUTER ("decision model")       sees: the text, today's date, the doctypes and
   text ─► JSON plan                field names this person can read. No record data.
            │
            ▼
   PLAN VALIDATOR (code)           drops any doctype, field, operator or value
            │                       outside an allow-list cut to this person's permissions
            ▼
   EXECUTE as the person           frappe.get_list: roles, User Permissions,
            │                       query hooks, shares, field levels
            ├─► list results: open the real List view with those filters
            │
            └─► question? ─► numbers computed by the database
                               ▼
                   ANSWER ("fast model")   sees: only those rows' permitted fields
                   one plain sentence      no tools; numbers checked against the computed ones
```

The keystroke path never waits for a model. The AI runs only when asked (Enter, or a row that says
what it will do), and it never replaces the ordinary results: those are on screen first.

### 3.2 The router ("decision model")

- **Input:** the typed text (capped at 160 characters, fenced as data), today's date, and a compact
  schema of the doctypes this person can read: for each, a short allow-list of filterable fields cut
  to their permission levels (`get_permitted_fields(dt, "read")`). Roughly 1,500–2,000 tokens.
- **Output:** JSON against a response schema. One to three searches, each with a doctype, filters
  (field, operator, value), free-text words, a sort and a limit. Or `intent: "question"` with an
  aggregate (count or sum of one field, optionally grouped by one field).
- **What it does well:** dates in words ("last spring", "this year", "over 60 days"), amounts
  ("over $5k"), statuses ("open", "unpaid"), and which doctype a phrase means ("job" is a Project,
  "PO" a Purchase Order, "bill" a Sales Invoice).
- **Best first use: filters on a list view.** "open POs over $5k from a supplier" becomes the
  Purchase Order list with `status`, `grand_total` and `supplier` filters set. The person sees the
  filters as the Desk's own chips, can correct them, and the results are the framework's own list,
  permissions included. No new results screen to build, test or trust.
- **A cheaper option for the routing half: a decision model.** Google released Gemini Decision 2 on
  2026-12-15. It answers choice, yes/no and score questions in one pass and returns calibrated
  probabilities instead of text. Google quotes $0.10 per million input tokens, nothing for output,
  and about 120–170 ms end to end. It could decide "which list is this sentence about?" and "lookup
  or question?", with a probability to set a threshold on, at a fraction of the router's latency.
  It cannot produce filter values, because it generates no text. The shape would be: the decision
  model picks the intent, rules and aliases fill the values, and the generative router runs only
  when the values are not literal in the text. It is a Preview on Google Cloud, and its
  availability and price in this app's GCP project are not yet confirmed, so verify both before
  building. The phase 1 miss log is the labeled traffic its thresholds would be calibrated on.

### 3.3 The quick answer ("fast model")

- Only for question-shaped text, and only after the plan runs.
- **The database computes every number**, through `frappe.get_list` with frappe 16's dict-form
  aggregates (`{"SUM": "grand_total", "as": "total"}`), as the person. The model never adds rows up.
- The model gets the question, the computed figures and at most 20 rows of an allow-listed set of
  fields (name, title, party, date, status, amount), and writes one plain sentence citing the
  records. Every number in its sentence must appear in the computed figures, or a template sentence
  is shown instead ("Sales Invoices for <account> this year: 12, total $48,300"). The linked records
  are listed under it either way.
- A template sentence with no model at all is a sound first version. The model earns its place only
  if the template reads badly for the questions people actually ask.

### 3.4 Latency budget

| Step | Target | Hard stop | Notes |
|---|---|---|---|
| Keystroke results (today) | p95 < 300 ms | none | Unchanged; 1–6 ms per SQL query on prod. |
| Router | p50 ≤ 1.5 s | 4 s | Thinking LOW. Triton measured Gemini 3.7 Flash's time to first token at HIGH thinking at 10 s average and 49.5 s at p95, so a high thinking level is ruled out. |
| Execute plan | ≤ 300 ms | 2 s | Ordinary `get_list` calls on tables of a few thousand rows. |
| Answer sentence | ≤ 1.5 s | 3 s | Minimal thinking, or a template with no model. |

None of these has been measured from this app. `AI Model Usage` has no duration column, so the first
build step is a spike that times the router on 30–50 real queries (taken from the miss log) and
records the duration with each call.

### 3.5 Cost per query at our volume

Prices are Vertex AI per million tokens on the global endpoint. Gemini 3.8 Flash is $0.75 in / $3.75
out through 2026-12-31 and **$1.50 / $7.50 from 2027-01-01**; the estimate uses the 2027 price.
Thinking tokens are billed as output.

| Call | Tokens (in / out incl. thinking) | Cost per call |
|---|---|---|
| Router, 3.8 Flash, LOW | ~1,800 / ~520 | ~$0.007 |
| Answer, 3.8 Flash (upper bound; Flash-Lite is cheaper) | ~1,500 / ~80 | ~$0.003 |
| A smart query that does both | | **about $0.01** |

| Use (15 active desk users, 21 working days) | Smart queries a month | Cost a month |
|---|---|---|
| Light: 5 a person a day | ~1,600 | ~$15 |
| Heavy: 25 a person a day | ~7,900 | ~$75 |
| Ceiling with a cap of 60 a person a day | ~18,900 | ~$180 |

For comparison, the morning briefing made 225 calls in the last 60 days. Spend is small enough that
the per-person cap is a guard against a runaway loop, not a budget control.

### 3.6 Caching

- **Plans, not results.** Cache the router's validated plan in `frappe.cache` for 24 hours, keyed
  on the normalized text, today's date, and the set of doctypes and fields offered to the model. A
  plan holds no record data, so two people with the same access can share it safely. Execution
  always runs fresh, as the person asking.
- **Never cache answers across people.** A sentence about invoices is only true for someone who can
  read them. A five-minute per-person cache is the most an answer gets.
- The deploy flushes both Redis instances, so the cache is disposable by design, which is fine.

### 3.7 When the AI is down, slow or wrong

- The ordinary results are already on screen, so a failure costs nothing but the extra.
- Timeouts as in 3.4, then a one-line note ("Smart search didn't answer; showing matches"). This is
  the supplier finder's `MSG_AI_*` pattern.
- A circuit breaker: after five failures in ten minutes, stop calling for ten minutes.
- A per-person hourly and daily cap through `frappe.cache.incrby`, as the supplier finder and item
  suggester already do.
- A plan the validator empties out is treated as "no plan", never as "search everything".
- Errors write one Error Log row with the exception class only, never the query text.

### 3.8 Which models, and why

| Tier | Recommendation | Why |
|---|---|---|
| Router ("decision model") | **Gemini 3.8 Flash**, thinking LOW, JSON response schema | Already this app's pinned model (`api/gemini.MODEL_ID`) and already doing the same kind of job in the supplier finder (text in, bounded JSON out). On a 12-month lifecycle (to 2027-09-02 or later), so the pin does not churn. It refuses MINIMAL thinking, so LOW is its floor. Pass `model_id` explicitly: the shared client's default may move to a newer model. |
| Intent only (optional) | **Gemini Decision 2** through the Decisions API | Choice and yes/no answers with probabilities in about 150 ms (section 3.2). Preview; confirm availability and price in this app's GCP project first. |
| Answer ("fast model") | **Gemini 3.5 Flash-Lite**, thinking MINIMAL, or no model (template) | It only phrases numbers the database computed, which needs no reasoning. MINIMAL keeps it fast. 12-month lifecycle (to 2027-07-21 or later). Triton's model catalog lists it as the low-cost tier; confirm its price before building. If the shared client stops accepting MINIMAL, use LOW or the template. |
| Not recommended | Gemini 4 Neon or Argon | Deep models: several times the price and the latency, for a task that is mostly extraction. |
| | Gemini 4 Hydrogen | Same price as 3.8 Flash from 2027, but a short-term lifecycle with no retirement date, so the pin would have to move again. Worth a retest if 3.8 Flash's routing accuracy disappoints. |
| | Claude through Vertex | A second transport in this app (Triton has one; this app does not). Not worth adding for this. |
| | The local Gemma decider model | Runs on a workstation, not reachable from prod. |

Reuse, rather than adding a provider:

- `api/gemini.generate_content_with_vertex_ai`: Vertex in the existing GCP project, the existing
  service account (OAuth, not API keys), JSON mode, thinking levels, and an `AI Model Usage` row per
  call. It has no retry and a 120 s default timeout, so search must pass its own short timeout.
- The supplier finder's pattern for untrusted model output (`parse_expansion`), its cache and rate
  counters, and its failure messages.
- `get_permitted_fields` and `meta.get_permlevel_access` for the schema the router sees.

Not used: Global Search (acronym-blind, wrong permission shape), frappe's SQLite search and Flow's
vector store (no per-person row permissions), and embeddings in general. MariaDB 10.11 has no vector
type, and at 14k records the problems in section 1.4 are not similarity problems.

---

## 4. Permissions and data exposure

### 4.1 The rule

No result, count, sum or sentence may tell someone about a record they could not open, or a field
they could not read on it. That covers DocPerm and Custom DocPerm, User Permissions, permission query
hooks, shares, `if_owner` rules, and permission levels, including the Project money totals at
level 3.

### 4.2 How the design guarantees it

1. **The router sees no record data.** It gets the typed text and a schema. The schema lists only
   doctypes where `frappe.has_permission(dt, "read")` is true for this person, and only fields in
   `get_permitted_fields(dt, "read")`. A person without level 3 on Project is never even offered a
   Project money field to filter on.
2. **The plan is data, not code.** It is JSON validated by code against an allow-list: doctype in
   the person's readable set, fields in a per-doctype allow-list intersected with their permitted
   fields, operators from a fixed set (`=`, `!=`, `<`, `>`, `between`, `like`, `in`), typed values,
   limits capped. Anything else is dropped. The model never writes SQL, and nothing it returns is
   evaluated.
3. **Execution is the framework's own permission path.** Every read is `frappe.get_list` as the
   session user. Never `get_all`, raw SQL or `ignore_permissions`. At frappe 16.63.2 that path
   applies role permissions, User Permissions, query hooks and shares, and silently drops any
   requested field the person cannot read (`database/query.py` `apply_field_permissions`). A filter
   on an unreadable field raises `PermissionError`, which the validator in step 2 prevents from
   arising.
4. **Aggregates go through the same path.** Sums and counts are `get_list` aggregates as the person,
   so a total is the total of the rows that person can see. Someone without invoice access gets "you
   don't have access to Sales Invoices", never a number.
5. **The answer model sees only rows that already passed steps 3 and 4,** and only allow-listed
   fields of them. It has no tools. Its output is escaped plain text.
6. **List results are the Desk's own list view.** The router's filters become a list route, so the
   list's own permission checks run again.

What this does not cover: a doctype-level `has_permission` hook that has no matching query hook is
not applied by `get_list`. Of the doctypes search covers, Contact and Address have such a hook and it
allows every staff read; Sapphire Maintenance Record has both kinds. Any doctype added later must be
checked for this, and post-filtered with `frappe.has_permission(doc=...)` if needed.

### 4.3 What leaves the building

All model calls go to Google's Vertex AI in the GCP project the app already uses for the morning
briefing and the supplier finder, under the same terms.

| Sent | When | Never sent |
|---|---|---|
| The typed text (it may name an account or supplier) | Router calls only | Email addresses, phone numbers, street addresses, notes, Comments, attachments |
| Doctype and field names the person can read | Router calls only | Anything from a record the person cannot read |
| Up to 20 rows of allow-listed fields (name, title, party, date, status, amount) and the computed figures | Answer calls only, and not at all if the template is used | Permission level 1+ fields the person cannot read |

Each call writes an `AI Model Usage` row (model, feature, user, tokens), with no query text. Keeping
query text anywhere is question 2.

### 4.4 Prompt injection

- The router cannot be steered by record content because it never sees any. A person can type
  anything, but the worst plan they can get is a search they could already run from a list view.
- The answer model does see record text (titles and party names), so a record could carry words
  meant to mislead it. It cannot act on them (no tools), and its numbers are checked against the
  computed figures. The records are listed under the sentence either way.

### 4.5 Tests that would hold it

- Bench-free: the plan validator refuses unknown doctypes, fields outside the allow-list, fields
  above a given permission level, and unknown operators. An empty plan stays empty.
- Bench-free: every column desk search matches or shows is permission level 0 in the doctype JSON
  and in this app's Property Setter fixtures. This closes the raw-SQL gap from section 1.2.
- On a bench: the same plan run as two users, one without Sales Invoice read, returns nothing for
  the second; a Project total plan returns nothing to a user without level 3.

---

## 5. Features worth adding, ranked

| Rank | Feature | Effort | Payoff | Notes |
|---|---|---|---|---|
| 1 | **Natural-language filters** that open a list view ("open POs over $5k from a supplier", "unpaid invoices over 60 days", "jobs in Park City that started last spring") | M | High | The router. Transparent, because the person sees and can edit the filters. |
| 2 | **Quick answers** to counting and summing questions | M | Medium | Only for doctypes the person can read; 8 of 19 can read invoices. |
| 3 | **Scan or type a part number into search on phones** | S–M | Medium | Reuse `inventory_scanner.resolve_scan`, which already classifies QR, barcode and item codes. |
| 4 | **An "Ask the assistant" row** in Ctrl+K that opens the Triton widget with the text | XS | Medium | The widget already has a prefill-not-send opener, `window.SapphireTriton.ask(prompt, context)`, used by the Training Course form. The person reviews the text and presses Send. The widget talks to Triton with a per-user token; before offering the row, confirm that Triton's ERPNext tool calls run with the asking person's permissions, so a question about invoices gets nothing for someone who cannot read them. |
| 5 | "Ask about this record" | none | — | The widget's page context (on) already does this. |
| 6 | Search inside attachments | L | Medium | 45k File rows; text extraction, and permissions inherited from the record each file is on. Backlog. |
| 7 | Meaning-based search over descriptions, notes and Comments (embeddings) | L | Low–medium | Needs a vector store and a per-person permission check on every hit. Backlog. |
| 8 | Voice search on phones and Kremio | S | Low | Phone dictation already types into any search box. Backlog. |

---

## 6. Recommendation

**Phase 1 (one PR, about 3–4 days, no AI):** items 1–7 of section 2.

- Ctrl+K reads aliases, model numbers, descriptions and Project site addresses.
- Purchase Orders get their own group.
- Filler words, plurals and spacing in part numbers stop causing empty results.
- A partial-match fallback replaces "nothing found" with the closest records.
- The person's own records rank slightly higher.
- Item link fields find model numbers.
- Searches that find nothing are counted (and, if approved, kept for 90 days).
- The permission-level guard test from 4.5 ships with it.

**Optional in phase 1 (under half a day):** an "Ask the assistant" row (section 5, rank 4) for text
that reads like a question. It opens the existing Triton widget with the text filled in and sends
nothing by itself. This gives people a way to ask questions now with no new AI code. Ship it only
after confirming that Triton's ERPNext tool calls run with the asking person's permissions.

**Phase 1b (about 2 days, after two weeks of miss data):** "Did you mean" suggestions, if typos show
up in the log.

**Phase 2 (about a week, decided on four weeks of miss data):** the router, as list-view filters,
behind Enter or an "Ask" row, for a few pilot users first. Build it if the log shows people still
coming up empty on sentence-like searches, or typing questions, every week. If phase 1 brings misses
close to zero, the router is a nice-to-have and stays parked, in line with the 2026-12-17 decision
to slow ERP changes.

**Phase 3 (about 3 days):** quick answers, template sentence first, model only if needed.

### Backlog

Pinned and cross-device recents, search inside attachments, embeddings, voice, and a Global Search
rebuild.

---

## 7. What phase 1 changes, for review

- `api/desk_search.py`: new columns in `SPECS` (all permission level 0), a Purchase Order spec and
  its number prefix, term normalization reused from `supplier_search_rules`, the partial fallback,
  the "mine" boost.
- `public/js/global_enhancements/desk_search.js`: the Purchase Orders group heading and a "partial
  match" marker.
- A Property Setter fixture adding `custom_model_no` to Item's `search_fields`.
- A small miss-count doctype, its prune job and its README entry.
- Tests: the existing bench-free suite extended, plus the permission-level guard.

No change to Global Search, link-field ranking or any framework function.

---

## 8. Questions for the operations manager

1. **How much AI now:** (a) phase 1 as proposed, non-AI with a miss count, AI decided on data
   later; (b) the same plus the "Ask the assistant" row; or (c) also start a small AI router pilot
   now?
2. **Miss log:** keep the text of searches that found nothing for 90 days, readable by System
   Managers only, or keep daily counts only? The text is what shows what people were looking for,
   and it may contain account or supplier names.
3. **Aliases:** who fills in short names and acronyms on Accounts and Suppliers: each record's owner
   as they go, or a starter list from the operations manager?
4. **When AI comes:** is it acceptable to send typed search text to Vertex AI (the project the
   morning briefing already uses) and, for answers, up to 20 rows of names, dates, statuses and
   amounts the person can already see?
5. **Money questions:** should quick answers cover invoices and payments (for the 8 people who can
   read them), or stay away from money at first?
