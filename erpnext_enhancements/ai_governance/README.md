# `ai_governance/` — human-in-the-loop for AI writes, and the Triton contract

The DocTypes behind the AI write-confirmation gate, plus the Triton assistant's settings,
allowlist, and the inbound call-routing rules the Triton voice gateway reads. The gate's *logic* lives in [`../assistant_tools/`](../assistant_tools/README.md);
this module holds the records it creates and the configuration it reads.

## What the gate does

When **ERPNext Enhancements Settings → AI Governance → Require Confirmation for AI Writes**
is on, `assistant_tools/_gate.py` wraps
`BaseTool._safe_execute`, the single choke point both Frappe Assistant Core execution paths
converge on. A mutating tool then does not execute: an **AI Pending Action** is recorded, a
desk notification goes out, and the model receives an anti-fabrication envelope telling it
the action has **not** run and how a human confirms it.

The field defaults to **off**. On production the v1.525.0 patch `enable_ai_write_gate` turns it
**on**, after seeding the permanent exemptions the operations manager chose on 2026-09-23 from the 30-day audit log.

## A write that cannot run gets no card (v1.533.0)

A card spends a person's attention, so the gate refuses a `create_document` or `update_document`
before queueing it when one of its Select values isn't an option, which Frappe would refuse on
save, or when its DocType doesn't exist. On 2026-09-24 an assistant queued 21 cards that each set
a Task's status to "Cancelled". This site's option is "Canceled". All 21 were confirmed in one
batch, and all 21 failed on execution.

`_gate._precheck_refusal` checks each Select value in the call's `data` against the DocType meta,
child-table rows included. It uses Frappe v16's own comparison from `_validate_selects`: the value
is stripped and the options aren't, and `naming_series` and empty values are skipped. The error
message uses Frappe's wording, shows a credential-like field's value as `***REDACTED***`, and
lists at most five problems. When a value is refused:

- the model gets the error back at once, with error type `AIGateValidationError`;
- the refusal is recorded in AI Action Log as a failed, not-queued row;
- no AI Pending Action is created.

What it deliberately doesn't do:

- **It runs no validation code.** Calling `doc.validate()` or FAC's `validate_only` would run
  controller hooks that send email and enqueue jobs for a write nobody has confirmed.
- **It doesn't check Link targets.** A card that moves Items into a new Item Group can depend on
  an earlier card that creates the group, and the group doesn't exist until that card is
  confirmed. Select options change only through a schema write (a Property Setter or Custom
  Field). A model that queues "add this option" must wait for that confirmation before it can use
  the new option.
- **It never blocks a write by failing.** If the check itself raises, the card is queued exactly
  as before and the failure goes to the Error Log.

Where it can't be sure, it queues the card:

- A Select with `fetch_from` and no `fetch_if_empty` is skipped, because Frappe overwrites it from
  the linked record before it validates.
- An `update_document` row marked `_delete` with a `name` is skipped, because FAC removes it
  without validating it. Every other row is checked.

**An `update_document` that cancels is refused outright (v1.545.0).** A `docstatus` of 2 in its
`data` can never run. FAC 3.0.0's `update_document` refuses every change to a submitted document,
`docstatus` included, and FAC has no cancel tool of its own. On 2026-09-25 that card was approved
for Material Request MAT-MR-2026-00014 and then failed with "Cannot modify submitted document".
`_gate._cancel_refusal` now returns the refusal before any metadata is read, logged like the
others, and the refusal names **`cancel_document`**. That is this app's tool for cancelling
(`assistant_tools/cancel_document.py`). It is HIGH risk and never exempt, like `submit_document`,
and it calls `doc.cancel()`, so Frappe's cancel permission, linked-document check and the
doctype's own cancel hooks all apply. The Select check itself still skips a cancel, because
Frappe skips `_validate()` on one.

**Known gap:** the check sees the proposed value, not what a controller might change it to.
Frappe runs the controller's `validate` before `_validate()`, so a controller that rewrote an
off-options value into a valid one would get past Frappe but be refused here. The refusal lists
the valid options, so the model can send one of them.

### An app tool's own precheck, and what a refused call's log keeps (v1.560.0)

WI-080 PR 6b added the first app tool that writes into a doctype its arguments do not name:
`draft_knowledge_article`, which writes a knowledge-base Draft and can submit it for review (ADR
0017's 2026-09-28 amendment). Three gate changes came with it, each keyed on a named set in
`_gate.py`, and nothing else in the gate changed:

- **`APP_PRECHECKED_TOOLS`.** `_precheck_refusal` asks such a tool's own `precheck(arguments)`
  before a card is queued. Problems come back as short clauses that never quote the proposal, and
  refuse the call "Not queued: ..." with `AIGateValidationError` and no card. For the drafting tool
  that covers the shape (a `null` or wrongly typed argument included: the gate wraps FAC's
  `_safe_execute`, so FAC's own type check runs only once the card is confirmed), a requester
  without a KB role (or Administrator), a secret in the text (in the Markdown and as it would be
  shown), text nobody sees (invisible Unicode, link titles), a picture it may not embed, and an
  article that is retired, unknown or already has an open version. A precheck that raises queues
  the card as before (the tool checks again when it runs), logged by type only, never through
  `frappe.log_error`, whose v16 `metadata` holds the MCP request; the drafting tool's own precheck
  still refuses whatever its shape rules or its secret scan found before the lookup failed.
- **`TOOL_TARGET_DOCTYPES`.** A card's `target_doctype` came only from `arguments["doctype"]`, so a
  drafting card had none, and the batch dialog would have ticked it like any Medium write.
  `_call_target` now names `Knowledge Article Version` for it (no name until it runs), and the
  dialog starts it unticked with "changes the company knowledge base".
- **`WITHHELD_WHEN_UNQUEUED`.** The gate redacts arguments only by key name, so a refused drafting
  call's AI Action Log row would have held its whole text, including the secret it was refused for.
  Every row with no `pending_action` from a listed tool keeps `"<withheld: N characters>"` for its
  text arguments and the summary "Draft knowledge article (text withheld)". **`KEPT_WHEN_UNQUEUED`**
  is the allowlist beside it: only those arguments (an id, an option, a flag) are kept, and only
  while they are true/false, null or short text, so an argument the tool does not take (a misnamed
  `body` or `title`, which the tool refuses as "not an argument") is withheld too, nested values
  included, and scrubbed from the row's error. A failed insert of such a row is logged by type
  only. A queued card keeps the
  whole proposal: it is the AI's own text, and how the person who asked reads what they confirm
  (decided 2026-09-28). It stays in AI Pending Action, AI Action Log and FAC's Assistant Audit Log
  until retention purges them.

**Only the person who asked confirms a drafting card**, and that rule is the tool's, not the gate's:
`_check_identity` still lets a System Manager decide (and cancel) anyone's card, but
`knowledge_base/ai_draft.py` refuses to run for anyone but the requester, and the card ends Failed
("Only <name>, who asked for this draft, can confirm it. Nothing was written."). A confirmed card runs
as the confirmer, so a System Manager confirming someone else's drafting card would have become the
draft's owner and submitter and used up a second approver. And the knowledge base's approval rules
refuse every approval made while a card runs (`ai_gate_pending` or `ai_gate_bypass`), so no card
approves, publishes, sends back, retires or confirms anything.

## Exemptions: permanent, or a window that closes itself

A row in **Confirmation-Exempt Doctypes** lets an assistant's `create_document` and
`update_document` on that doctype execute without a card. It is still logged in AI Action Log as
Auto Approved. Delete, submit, cancel, workflow and code execution are never exempt. That includes
a submit dressed as a create or update: `create_document` with `submit`, or `update_document`
with `docstatus` in its data, is never exempt (`_changes_docstatus`). It goes to a card, except
a `docstatus` of 2, which is refused before it becomes one (see above).

- **Permanent** means **Exempt Until** is empty. The patch seeds Comment, ToDo, Sapphire
  Maintenance Template and Section (checklists and their instructions), Serial No and Training
  Lesson: low-risk records that assistants actually write. Sapphire Maintenance Profile is not
  on the list, because it holds a site's access codes, the Time Kiosk geofence coordinates and
  the default technician. Money, stock, contracts, permissions, Items and Item Prices stay
  gated. Item stays gated because creating one with a `standard_rate` also writes an Item Price.
- **A window** means **Exempt Until** holds a time. This is how a bulk job is carried, for example
  "Item until 18:00" for an inventory session. Without a window, 328 Items would mean 328 cards.
  The window closes by itself: `_exempt_doctypes()` compares it with the current time on every
  call, in site-local time on both sides. A window that can't be read counts as closed. Delete
  the row afterwards to keep the table tidy.
- **Only a person can open one.** An assistant would have to update the settings or the exemption
  table, and both are in `NEVER_EXEMPT`, so that update is itself a card. AI Pending Action and AI
  Action Log are in `NEVER_EXEMPT` too. Otherwise an assistant could rewrite a card's arguments
  after someone had read it, or edit its own audit trail. Task is there because exempting it would
  ungate Task creation along with its updates (ADR 0016 §6). Knowledge Article and Knowledge Article
  Version are there since v1.538.0 (WI-080, ADR 0017): company knowledge is published only by a
  person approving someone else's draft. The Version doctype is also on the gate's denylist, so a
  generic tool cannot reach it at all.

## Confirmation is desk-only, on purpose

There is deliberately **no MCP-exposed confirm tool**. A model-callable confirm would reduce
the human-in-the-loop guarantee to a convention that prompt injection walks straight through.
Confirm and Cancel happen only through the whitelisted endpoints in
`assistant_tools/gating_api.py`, which the `AI Pending Action` form's buttons call by dotted
path. The model can only *read* the outcome afterwards, via `check_ai_pending_action`.

Do not add a confirm tool. Do not relax the direct-status-edit block on `AI Pending Action` —
blocking desk status edits is what keeps the lifecycle honest.

## Deciding in batches (v1.528.0)

The AI Pending Action list has a **Review My Pending (N)** button, shown only when N is above
zero, and two actions-menu items for ticked rows, **Confirm & Execute Selected** and **Cancel
Selected** (`ai_pending_action_list.js`). The button recounts on full list refreshes and on the
list's realtime updates, and its page-menu twin (the only entry point on a phone) keeps the same
count. They call three endpoints in `gating_api`:

- `my_pending_actions` lists your own Pending, unexpired actions, oldest first, at most 100. It
  says whether each has hidden values without reading or decrypting them. A row starts unticked
  (`batch_default` false, with a `review_reason`) for High risk, hidden values, a submit or cancel
  (`_gate._changes_docstatus`, or since v1.545.0 a `submit_document` / `cancel_document` card,
  `_gate.DOCSTATUS_TOOLS`), a remote device action (any of `_gate.DEVICE_ACTION_TOOLS`, whatever its
  risk), a write to one of `_gate.NEVER_EXEMPT`, or unreadable arguments.
  For a never-exempt target the reason names its kind (`gating_api._never_exempt_reason`): a Task,
  the gate's own records, or since v1.538.0 the company knowledge base (since v1.560.0 including a
  `draft_knowledge_article` card, whose target the gate takes from the tool's name).
  It reads the redacted `arguments` for that and never returns them.
- `confirm_actions` / `cancel_actions` take up to 50 names. The actions run oldest first, through
  the same `_confirm_one` / `_cancel_one` the form's buttons use. An action that is not yours, not
  Pending or expired is skipped with the reason. A failure is rolled back and recorded and the
  batch carries on. Messages are muted per action, so the outcome is one results table.

**A batch is not atomic.** `_confirm_one` commits Confirmed before it runs the tool, so a worker
killed mid-tool leaves that action Confirmed with its write rolled back, and nothing re-drives or
fails it. So a request starts no new action after `BATCH_TIME_BUDGET_SECONDS` (45) and returns the
rest as Skipped, and the list sends one action per request, oldest first, stopping at the first
request that fails or runs out of time. The dialog ticks at most 50 and refuses more.

**All six `gating_api` endpoints are POST-only and refuse a request with an `Authorization`
header** (`_require_desk_session`). A GET skips Frappe's CSRF check, so a link to `confirm_action`
in an assistant reply used to run the action on one click. And an OAuth client holding the
user's token, such as an MCP client, must never decide its own proposals.

**A batch only covers your own actions, even for a System Manager.** On a single card
`_check_identity` lets a System Manager decide anybody's action. That is the exception, for a card
that has to be decided while its requester is away, and it is decided after reading it. A
confirmed action runs as the person who confirms it, so bulk-confirming someone else's queue would
run every proposal in it with System Manager rights, and any of those proposals could have been
planted by a prompt injection in that person's session. Another person's action is skipped
without its tool or summary being read out, and a System Manager can still decide it from its form.

**One kind of card has no System Manager override** (v1.915.0): a change Claude in Google Chat
proposed in a shared space. Its link is in a thread everyone in the space reads, so only the person
who asked may confirm it, cancel it or reveal its hidden values, on its form too
(`gating_api._requester_only`). Any doubt about where it was asked counts as a space. A card from a
direct message keeps the usual rule.

Every batch asks a second time and says how many actions will run and how many of them are
high-risk. The batch path adds no MCP tool and nothing to FAC's configuration. It is the same
desk-only door with a wider frame, and the door now checks that it is the desk.

## Confirming runs what was proposed, not what the card shows

`AI Pending Action.arguments` is the copy people read, and credential-like keys in it show as
`***REDACTED***`. The key test is FAC's name heuristic, and it catches ordinary data too: its
substring `auth` matches `author`, and its token rule matches `author_training_course`'s
`draft_token`. So the values it replaces are **sealed** in `sealed_arguments`, a hidden Password
field (encrypted in `__Auth`, asterisks in the column). `confirm_action` restores them into the
parsed card and executes that. Until v1.524.1 it executed the card itself, which wrote the
placeholder into real records.

- **The seal lives only while the action is Pending.** The controller clears it on every save
  that leaves it any other status, including the Confirmed transition before execution. Frappe
  runs `validate()` before `_save_passwords()`, so that one save deletes the `__Auth` row.
  Deleting the document removes it too.
- **It must stay a Password field.** The doctype has `track_changes`, so every save writes the
  old and new values into `tabVersion`. A Password column only ever holds asterisks. Any other
  fieldtype would copy the secret into Version on the save that clears it.
- **It fails closed.** If the seal is missing, undecryptable, or disagrees with the card, or if
  a placeholder is still sitting under a credential-like key after restoring, the action goes to
  **Failed** without running. Executing is not an option in that state: it would write the
  placeholder.
- **The confirmed call's result and error are masked** before they reach this doctype, AI Action
  Log, or the thrown message, because a validation message can quote the value it rejected. Only
  sealed **strings** of six or more characters are masked. Shorter ones and non-string values are
  not, because masking replaces every occurrence. FAC's own **Assistant Audit Log** row for the
  call is masked too. `_gate._wrap_log_execution` gives FAC recursively redacted arguments while
  `frappe.flags.ai_gate_sealed` is set, because FAC's own sanitizer only looks at top-level keys.
  FAC's file log and Sentry are out of reach and receive FAC's raw error text on a failure.
- **The person confirming can read what they approve.** The Confirm dialog lists the hidden
  fields by path. **Show Hidden Values** calls `gating_api.reveal_sealed`, which is limited to the
  requester or a System Manager, while Pending and unexpired. It leaves a comment each time. Most
  of what the heuristic hides is ordinary data, and an injected value there would otherwise go
  through unseen.
- **`args_hash` is an HMAC** keyed by the site encryption key. It is computed over the raw
  arguments, and the rest of the hashed text sits in `arguments`, so a plain hash of a short
  password could be brute-forced by anyone who can read the row.
- **Locals in the confirm path are named `secret_*`.** Frappe's 5xx Error Log snapshot prints
  frame locals, and it blanks only names on its blocklist.

## The card in plain words (v1.896.0)

The AI Pending Action form opens on a card that says what the action does, in labels rather
than fieldnames: "Change Task TASK-1: Status Working → Completed", "Create a Task “Fix pump” in
Project PRJ-1", or a table with a row per record for a batch. The tool, risk, raw arguments
and hashes are under **Details**, collapsed. Under the headline:

- **Update**: each field with its value now and the value it will have, formatted the way the
  Desk shows them (dates, money, Yes/No, a Link with its title), and child-table rows added,
  removed or changed. If the record changed after the card was proposed, a warning names who
  changed it and when.
- **Too long**: a value longer than its varchar column holds (`df.length`, else 140) is flagged
  before anyone confirms. Saving it would be refused after approval, which is how 48 cards
  failed in the two months to 2026-12-09 (a 150-character Task subject among them).
- **Create**: the fields it sets. **Delete or cancel**: what goes, with its title.
- **The headline is the Confirm prompt**, so it must never misstate what runs:
  - Whether a field changes is decided on the raw values, never on what is shown. The shown
    values are clipped at 200 characters, collapsed, stripped of markup and rounded. A sentence
    added past character 200, text wrapped in a link, or a number below the shown precision is
    still a change, and the card says what the display hides ("The text changes after character
    250.").
  - `document_action` reads its action exactly as FAC does (stripped, lower-cased, blank means
    submit), so "Cancel" says Cancel. An action FAC does not know reads "Run document action …"
    with a warning, never a verb of ours.
  - An update with both `edits` and `data` names every field that changes.
- **Executed**: an **Open** button to the record it made or changed, or a list of links for a
  batch. A create opens only what its result names, never the call's own `name` argument. The
  list's row button skips creates, because confirming keeps that argument as `target_name`.
  A batch run with `continue` lists which records failed and why. **Failed**: the
  error in plain words, with the exception type and timing stripped. **Canceled** and
  **Expired** say that nothing ran.

The card comes from `assistant_tools/pending_action_view.py`, one builder
(`describe_pending_action`) that returns the parts as data, as plain text and as HTML, so other
surfaces can say the same thing. Its `text` is the same for the same card and record state (no
relative times), and `model_text` lists the free text the model wrote that is not a value being
written (a cancel's reason; the stored summary, when a tool has no record view);
`include_model_text=False` keeps that out, for a surface that must show only what will change.
The form reads it through `get_card_view`, a GET endpoint outside `gating_api` (whose endpoints
are all POST and refuse tokens on purpose; reading a card decides nothing). The bell
notification for a new card shows the same headline; clicking it opens the card.

**The list opens on your own cards** (`listview_settings.filters`, v16's default until you save
filters of your own), and so does the workspace's *Pending Confirmations* shortcut. Most people
can read only their own cards anyway (role All, `if_owner`); a System Manager or AI Auditor reads
everyone's, and gets a **Show everyone's** / **Show only mine** button. The permission rows are
unchanged.

**The assistant can hand over the link.** The gate's envelope carries `approval_url`, the card's
`/desk/ai-pending-action/<name>` address built by `get_url_to_form` on the request's host, and
asks the model to give it exactly as returned; `check_ai_pending_action` repeats it while the
card is Pending, and the FAC skill `data/skills/ai_write_confirmation.md` says never to write a
link yourself. Opening the link runs nothing: Confirm is still the form's desk-session POST.
Both also carry `expires_in`, the time left in words ("about 3 hours", `_gate.time_left`), and ask
the model to tell the user how long they have. It gives words rather than a clock time because
`expires_at` is site-local with no zone. This was the operations manager's pick on 2026-12-09:
keep the expiry at a few hours and say how long is left.

It is read-only presentation, and it is built not to leak:

- `get_card_view` checks the card's own read permission before it loads anything.
- A record's **current** values are shown only while the card is Pending, only when the viewer
  may read that record (`frappe.has_permission`), and only the fields their permlevels allow
  (`copy_with_fieldlevel_read_permissions`). A denylisted DocType never shows current values. A
  Link's title follows the same rule for the linked record, denylist included.
- A record the viewer cannot read reads exactly like one that does not exist, so a card is no way
  to find out whether a record exists. The order is the DocType's read permission, then
  `db.exists`, then the record's own permission, for records and Link titles alike. v16.61's
  `has_permission` loads a name it is given, and a missing one leaves a "not found" message for
  `_server_messages`. A child table above the viewer's level is "not shown", never "empty". A
  replaced table never compares a column above that level, and says so.
- Pairing a replaced table's rows is indexed and capped (`MAX_ROW_COMPARE_WORK`), because the card
  is built in a web request each time it opens and nothing caps how many rows it carries. Past the
  cap it gives the row counts only. Kept rows in another order read "rows reordered".
- A value the gate redacted, a Password field and a credential-like key show as "(hidden)". The
  builder reads `arguments`, the redacted copy, and never `sealed_arguments`; a test fails the
  build if the module mentions the sealed field or a way to read it.
- Everything the model wrote is escaped before it reaches the page, the notification's title
  included: v16's notification dropdown renders that title as HTML. The form puts the server's
  HTML straight into the field's wrapper, never through the HTML control's `set_value`, which
  runs its content through `frappe.render`, a template engine.

Nothing about what Confirm runs changed: the arguments, their hash, the seal, the expiry and
`_require_desk_session` are untouched.

## DocTypes

| DocType | Role |
|---|---|
| `AI Pending Action` | A proposed AI mutation awaiting human confirmation. Created by the gate; transitions only via `gating_api`. Direct status edits in the desk are blocked. `sealed_arguments` holds the redacted values while Pending (see above). The list view decides your own actions in batches, and an executed row has an Open button; the form opens on the plain-words card (see above) |
| `AI Action Log` | Append-only record of AI actions |
| `AI Model Usage` | Model usage accounting |
| `AI Confirmation Exempt Doctype` | Doctypes exempted from the confirmation requirement: permanent rows, or time-boxed windows via `exempt_until` (see above) |
| `Triton Settings` | Single — connection settings for the Triton assistant |
| `Triton Assistant Settings` | Assistant behaviour configuration. Since v1.802.0 also **Widget** (`widget_mode`: Classic, Framed for pilot users, Framed for everyone; default Classic), the pilot table (`framed_pilot_users`) and an optional **Framed Site Address**: who gets the framed widget, a frame around Triton's own chat page, in place of the classic one. Read by `api/triton_frame.py`, never from the browser. Saving it clears every person's cached boot payload (`on_update`), so the change reaches them on their next Desk load; see [`docs/triton-framed-widget.md`](../../docs/triton-framed-widget.md) |
| `Triton Allowed User` | Per-user access to the assistant |
| `Triton Chat Attachment` | Anchor row for one file attached to a Triton chat turn. Owner-scoped (`permissions.py`, wired under both `permission_query_conditions` and `has_permission`). It exists so the uploaded `File` has something to be attached *to*: an orphan private File is readable only through `File.has_permission`'s `doc.owner == user` shortcut — an accident rather than a policy — and nothing in core ever garbage-collects one. Attached here, the file inherits this row's hook and is deleted with it. Behaviour lives in [`triton_attachments.py`](../triton_attachments.py) |
| `Training Insight` | Captured insights for assistant tuning |
| `Call Routing Settings` | Single — the fallback inbound calls land on when no rule matches: default forward number, ring duration, Holiday List, voicemail wording. Its kill switch is `paused`, not `enabled`, for the never-saved-Single reason in `CLAUDE.md` |
| `Call Routing Rule` | One "when a call looks like this, ring these people" clause. Ordered by `priority`, **first match wins**. Conditions: menu selection, known/unknown/matching caller, days and times |
| `Call Routing Target` | Child table — one Employee, softphone user, typed phone number, account manager, or voicemail box on a rule |

## Inbound call routing

Configured here, executed by Triton. A System Manager writes rules in the desk; the gateway
matches each incoming call against them and builds the `<Dial>`.

| File | Role |
|---|---|
| [`call_routing_match.py`](call_routing_match.py) | The decision, as a pure function. **Standard library only** |
| [`call_routing_dial.py`](call_routing_dial.py) | `to_dialable`: `call_routing_match.to_e164` that refuses a stored extension. From form kit P2-B a phone with an extension is stored `+18015550100,12`, and `to_e164` keeps every digit after a `+`, so it would dial `+1801555010012`. Every ERPNext-side dial goes through this; Triton's copy of `to_e164` needs the same guard. Stdlib only |
| [`call_routing.py`](call_routing.py) | The Frappe binding: read the records, compile them into dial legs, explain the result |
| [`../api/telephony.py`](../api/README.md) | `get_telephony_routing` carries the compiled payload; `preview_call_routing` backs the "Test Routing" button |
| [`../tests/data/call_routing_vectors.json`](../tests/data/call_routing_vectors.json) | Shared test vectors, committed identically in Triton |
| `doctype/*/…py` | `on_update` / `on_trash` ping the gateway so an edit lands now, not within 60s |

**Why the decision is made over there.** Triton owns the Twilio webhook, and it already
fetches `get_telephony_routing` on a 60-second cache with a prefetch that fires while the
caller is still listening to the phone menu — built that way so the dial decision never
waits on us. Making ERPNext decide per call would put a blocking HTTP request inside a live
call, which is the failure Triton's own `CLAUDE.md` records as having frozen its event loop.
So we compile and it matches.

**Why the compile step is not laziness.** Resolving Employees to E.164 numbers here means
the gateway needs no lookup of its own, *and* it means an unreachable target is reported
while somebody is editing the rule instead of being discovered as a phone that did not ring.
That matters more than it sounds: on 2026-09-11, **2 of 20** Employee records had a
`cell_number` at all, and those stored it as bare digits. `compile_rules` surfaces every
dropped target in the payload, the form, and the preview.

**Ringing several phones at once is one rule.** Twilio rings every leg of a `<Dial>`
simultaneously and bridges whoever answers first, so "ring the account executive's cell, the office line and
every desk softphone together" is a single rule matching any caller at any time, with one
target per phone and `also_ring_softphones` ticked. The `Phone Number` target exists for the
numbers that have no Employee record behind them (a shared line, a contractor, a spouse's
cell on a weekend). It compiles to exactly the same `number` leg an Employee does, so Triton
needed no change and the shared vectors did not move. Its `validate` throws — rather than
warns, as an Employee with no cell does — on a number that cannot be dialed and on the
business line itself, which would loop the call straight back into the phone menu. The cap
is Twilio's: 10 legs per call, softphones included; the generic softphone fan-out is what
gets trimmed first.

**Edits reach the gateway twice over.** Saving `Call Routing Settings` or a
`Call Routing Rule` (or deleting one) enqueues a ping to Triton's `/refresh-settings`, which
drops its cached payload so the change takes effect immediately rather than within the
60-second TTL. It reuses `Triton Settings`' own `trigger_refresh_webhook` — one
implementation of "ping the gateway" — but reads the secret inside the worker rather than
passing it as a `frappe.enqueue` kwarg, because those are serialised into redis. The ping is
best-effort: it is suppressed during migrate/install/patch/import/test, and if it is lost
(worker down, or a deploy's `FLUSHDB` eating the queued job) the cache expiry is the backstop.
A settings page must never refuse to save because a gateway is unreachable.

**The cost, and the defence.** The matcher exists in two repos that deploy independently, so
both load the same vectors file. Change behaviour on one side without the other and the
other side's CI goes red — which is the only cheap alarm for a bug whose symptom is a phone
that does not ring, for one caller in ten, noticed weeks later.

Three behaviours worth knowing before editing rules:

- **A matching rule is authoritative.** If it were additive no rule could ever *narrow*
  anything. The safety valve is per-rule — `also_ring_softphones` defaults on, so a rule
  written without thinking about it still rings the desk.
- **No match means today's behaviour**, not silence: every softphone plus the default
  forward number. Same for `paused`, an empty rule set, a payload from a newer ERPNext, and
  anything that raises. A configuration mistake must never send every caller to voicemail.
- **A time window that ends earlier than it starts wraps past midnight**, and the day filter
  still applies to the day the call arrives. "Weekdays 17:00-08:00" covers Monday-Friday
  evenings *and* Monday-Friday early mornings; it does not stretch Friday evening into
  Saturday.

## FAC tool categories (`fac_tool_categories.py`)

Frappe Assistant Core keeps one `FAC Tool Configuration` row per tool, and since FAC 2.5.0 the
row's **category** is merged *over* the tool's own MCP annotations in `tools/list`. FAC seeds
every external tool as `read_write` (→ `readOnlyHint: false`), so all of this app's read tools
were advertised to every MCP client as writes. `fac_tool_categories.py` writes the category
that reproduces each tool's declared annotations — `read_only`, `write`, or `privileged` for
the `HIGH_RISK` tools — with `category_override` set, so FAC's own re-detection leaves it alone.

It runs twice over, because this app is installed *before* FAC and so our `after_migrate`
runs before FAC's creates the row for a new tool: a `before_insert` doc_event on
`FAC Tool Configuration` stamps a row as FAC creates it, and `sync_fac_tool_categories`
(`after_migrate`) repairs the rows that exist. The category shown on FAC's admin page for these
tools is therefore **managed by the app** — change `assistant_tools/_gate.py`, not the page; a
change made on the page is undone at the next migrate. Neither entry point imports
`assistant_tools` (tools are resolved from the hook by dotted path, as FAC does), both are
inert without FAC, and neither can raise.

## FAC 3.0.0's `list_documents` count (`fac_list_documents_count.py`, v1.727.1)

FAC 3.0.0's `list_documents` counts its rows with `fields=["count(name) as count"]`, which
Frappe 16 refuses, so every call wrote an Error Log row ("list_documents: count query failed for
<DocType>") and returned `total_count: null`. Fixed upstream in **FAC v3.1.0**. Upgrading FAC is
the real fix, and this module stops working on its own when that happens.

FAC 3.0.0 cannot override a core tool: a hook tool with the same name is listed but never run,
because `ToolRegistry.get_tool` prefers plugin tools. So `monkeypatches.ensure_applied` swaps the
`frappe` global inside that one FAC module for a stand-in. The stand-in passes everything through
except that count call, which it answers the way the Desk list view counts: the same permission-checked
`get_list`, selecting `name`, wrapped in `COUNT(*)`. Like the Desk, it gives the count one second on
MariaDB; past that, `total_count` is `null`, as it was before the fix. A virtual DocType's count goes
to its controller unchanged. Every call now runs that real count, which costs nothing at Sapphire's
size. It does nothing unless the module's source hashes to the pinned 3.0.0 file and its `frappe` is
still the real module. It never raises. When it stands down, it writes the reason, and only the
reason, to the app log once per process: at WARNING for "source-mismatch" (an upgraded bench), at
ERROR otherwise.

**Delete this module, and its `_patch_fac_list_documents_count` entry in `monkeypatches.py`, once
`frappe_assistant_core` is upgraded past 3.0.0.** A Task on PRJ-00580 tracks the removal.

## Frappe Flow and the Studio User role stay off (`flow_guard.py`, v1.836.0)

frappe 16.60 ships **Flow**, an AI assistant inside the framework, and **Studio**, a page builder.
Flow is not an entry point this gate can see:

- Its tools act as the person chatting with it. frappe's own permission checks apply to what it
  reads; this app's field-level read checks (`fieldlevel_filters.py`, `fieldlevel_read.py`) are not
  applied to it.
- Its writes are approved, if at all, by that same person in Flow's chat panel. A session can be set
  to approve everything, and a scheduled Flow Trigger always does. No AI Pending Action is created
  and nothing reaches the AI Action Log. When a Flow tool calls a whitelisted method by name it does
  go through `override_whitelisted_methods` and the whitelist check.

A Studio User can publish pages with scripts on this site's address, guest pages included, so grant
the role only with the care given to administrator roles.

**ERPNext Enhancements Settings > AI Governance > Allow Frappe Flow and Studio User** is off by
default. While it is off:

| What | Hook | In an ordinary request | During a deploy or setup |
|---|---|---|---|
| A new Flow Provider or Flow Model, or one saved enabled | `validate` | Refused | Saved **disabled**, logged |
| A Flow User or Studio User role a User or Role Profile save adds | `validate` | Taken off; a person in the Desk is told | Taken off, logged |

"During a deploy or setup" means `bench migrate`, an install, a patch, the setup wizard, or a site
whose setup is not complete: a raise there would abort the deploy or the wizard.

- **Why models and providers are enough.** A Flow chat or trigger needs an agent with an enabled
  model, and frappe builds its built-in Assistant agent only once an enabled model exists.
- **Why roles are dropped, not refused.** frappe's setup wizard gives the first user every role,
  erpnext gives Administrator every role before tests, and an LDAP sign-in syncs mapped roles on
  login. Refusing those saves would fail the wizard, the test bench or a sign-in over an optional
  role. A role a record already held is kept, and the setting is read only when a role is added.
- **Read with a bound SQL query on `tabSingles`,** not `get_single_value`, which throws into the
  message log when a patch runs before the DocType sync adds the field.

What it does not cover:

- **Studio's own AI** uses an OpenRouter key from Studio Settings, not a Flow Model, so blocking
  models does not stop it. It edits Studio pages only, and only System Managers and Studio Users
  can reach it.
- **Permissions on Flow or Studio doctypes.** The guard matches role names. A System Manager could
  still give another role a Custom DocPerm on a `Flow *` or `Studio *` doctype;
  `tests/test_flow_guard.py` refuses one in `custom_docperm.json`, but not one added in the Desk.
- frappe's Flow setup re-enables an *existing* model with `frappe.db.set_value`, which runs no
  hooks. No model can be saved enabled while the switch is off, so this needs one added while it
  was on.
- Turning the switch off does not disable a model, provider or role added while it was on.

Before turning the switch on, re-read Flow at the version prod runs and decide whether this app's
field-level checks need to cover it. The guard pins doctype and role names that frappe could rename;
`tests/test_flow_guard.py` pins the wiring but cannot see frappe.

## Relationship to Triton

Triton confirmation-gates writes in its own chat UI (`PendingAction` + `IntegrationAuditLog`);
this module gates Frappe Assistant Core tool execution at the MCP layer. **There is no
overlap and both stay** — they cover different entry points into the same data. See Triton's
`docs/convergence.md`.

FAC 3.0.0's in-Desk **FAC Chat** (off on prod; a paid FAC Cloud service) is a third entry
point but not a third path: its cloud runtime calls this site's `handle_mcp` endpoint as the
user, so its tool calls pass through the same gate. Pending actions it causes carry the chat
conversation id as `session_id` and `fac-chat` as `client_id`.

frappe 16.60's **Flow** is a fourth entry point, and it does **not** pass through the gate. It
stays off unless a System Manager opts in; see the Flow section above.

## Tests

```bash
python -m unittest \
  erpnext_enhancements.tests.test_ai_gate_unit \
  erpnext_enhancements.tests.test_ai_gating_integration -v
```

`test_ai_gate_unit` is bench-free and runs in CI — it is the guard on a security boundary, so
keep it green and keep it in the CI list. The FAC category sync is covered by
`TestFacToolCategorySync` in `test_assistant_tools_schema` (same CI step), which also asserts
that FAC's category hints, merged over each tool's annotations, change nothing.

```bash
python -m unittest erpnext_enhancements.tests.test_flow_guard -v
```

`test_flow_guard` is bench-free and has its own CI step, because it installs its own `frappe` stub.

```bash
python -m unittest \
  erpnext_enhancements.tests.test_call_routing \
  erpnext_enhancements.tests.test_call_routing_gateway_notify -v
```

`test_call_routing` is bench-free **and stub-free**, because `call_routing_match` imports
nothing but the standard library. If it ever needs a `frappe` stub, something frappe-shaped
has leaked into the matcher and belongs in `call_routing.py` instead.
`test_call_routing_gateway_notify` does stub `frappe` — which is why the two have separate
CI steps, and why the first one can stay clean.
