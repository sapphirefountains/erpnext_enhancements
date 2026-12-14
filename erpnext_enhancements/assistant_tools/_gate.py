"""AI write-confirmation gate for Frappe Assistant Core (FAC).

Wraps ``BaseTool._safe_execute`` — the single choke point both FAC execution
paths converge on (the legacy JSON-RPC handler via ``ToolRegistry.execute_tool``
and the StreamableHTTP endpoint via ``mcp/tool_adapter``) — so that, when
``ai_write_gating_enabled`` is on, AI-proposed mutations are *not* executed:
an **AI Pending Action** is recorded instead and the model receives an
anti-fabrication envelope telling it the action has NOT run and how the human
confirms it in the desk (``gating_api.confirm_action``). Read tools pass
through untouched; gating off means byte-identical behaviour.

Why patch here and not ``execute_tool``: ``api/fac_endpoint`` calls
``_import_tools()`` (which imports this package) on every MCP request *before*
dispatch, so a class-level wrap applied from ``assistant_tools/__init__`` is
in place before any tool executes in a fresh worker — and ``tool_adapter``
bypasses ``execute_tool`` entirely.

Re-verified against FAC 3.0.0 (written against 2.4.3): ``_safe_execute`` is unchanged, and
the new FAC Chat does not add a third execution path. Its cloud runtime is registered as a
per-user OAuth client of this site's own ``handle_mcp`` endpoint (``chat/api/auth.py``), so a
tool call from the Desk widget or ``/copilot`` arrives exactly like one from Claude or Triton
and passes through this wrapper. FAC Chat's own per-tool Ask/Allow/Block approvals sit in
FAC's cloud, in front of this gate, not instead of it.

Deliberately desk-only confirmation: there is NO MCP-exposed confirm tool — a
model-callable confirm would collapse the human-in-the-loop guarantee to a
prompt-injection-resistant-as-tissue-paper convention. The model retrieves the
real result afterwards via the read-only ``check_ai_pending_action`` tool.

Underscore-prefixed module: FAC's loader only imports the dotted paths listed
in the ``assistant_tools`` hook, and the schema tests' stub environment must
be able to import this package — ``apply_gate()`` no-ops when the (stub)
BaseTool has no ``_safe_execute``.
"""

import functools
import hashlib
import hmac
import html
import json
import re

import frappe

GATE_MARKER = "_ee_ai_gate"
RESULT_MAX_BYTES = 50_000

# FAC built-ins that mutate. Belt-and-braces explicit set — category lookup
# (FAC Tool Configuration / detector) is the primary classifier, but these
# must gate even if configuration rows are missing.
EXPLICIT_MUTATING = {
    "create_document",
    "update_document",
    "delete_document",
    "submit_document",
    "run_workflow",
    "run_python_code",
    "create_dashboard",
    "create_dashboard_chart",
    # FAC 3.0.0's `faco` plugin (disabled on prod until someone ticks it in FAC's plugin
    # settings). FAC's own detector already calls both `write`, so the category branch would
    # gate them too -- listed here because this set exists precisely so a write never depends
    # on a configuration row being present and right.
    #
    # send_email queues mail from the site's own Email Account to ANY address the model
    # supplies, and declares `requires_permission = None`, so every Assistant User holds it.
    # That is the shape of an exfiltration channel: one injected instruction in a document the
    # model reads, and the data it just read leaves the building under our domain's name.
    "send_email",
    # generate_document renders markdown to a PDF and saves it as a private File -- a create,
    # which FAC itself reclassified from read_only to write in 3.0.0.
    "generate_document",
}

# Privileged-but-read-only: FAC enforces read-only SQL for run_database_query
# (utils/read_only_db.py), so confirmation would be pure friction.
EXPLICIT_READONLY = {
    "run_database_query",
    # this app's read-only tools (the write tools live in APP_MUTATING below)
    "maintenance_day_board",
    # event rentals (v1.567.0): the board and the availability check. Neither books anything.
    "rental_board",
    "rental_availability",
    "maintenance_contract_status",
    "maintenance_visit_history",
    "maintenance_site_briefing",
    "project_status_overview",
    "project_procurement_status",
    "workforce_time_status",
    "check_ai_pending_action",
    "stripe_payment_status",
    "quickbooks_sync_status",
    "document_intake_queue",
    "closed_won_handoff_status",
    # water_engineering: stateless calculator + design/panel readers (no DB writes)
    "water_calc",
    "water_design_status",
    "control_panel_status",
    # training: both read-only. Omitting them here was not merely a missing
    # annotation -- is_mutating() would fall past every branch to the fail-closed
    # default, so with ai_write_gating_enabled on, two reads returned a
    # confirmation card instead of an answer. test_every_registered_tool_is_
    # classified now makes that unrepeatable.
    "training_compliance_status",
    "training_learner_record",
    # A1 (v1.259.0): four more reads. Each wraps an existing function and adds no
    # business logic of its own; the redactions they apply are in their modules.
    # kpi_dashboard_status deliberately does NOT expose refresh_kpi_dashboard,
    # which rebuilds a snapshot and commits — that one is a write and belongs
    # nowhere near this set.
    "contract_signing_status",
    "kpi_dashboard_status",
    "project_pickup_route",
    "training_course_catalog",
    # v1.335.0 -- the Item naming advisor. Read-only by construction: it composes
    # frappe.get_list reads and a pure rules module, and it saves nothing, so the Item
    # doc_event (v1.532.0, the new-Item naming guard) never fires for it. Listed here
    # rather than left to FAC's category detector for the
    # reason the training tools record above -- unclassified, is_mutating() falls to
    # the fail-closed default and the tool answers with a confirmation card.
    "item_naming_check",
    # v1.694.0 (ER-2026-1320546) -- the AI suggest step of the guided Item flow, from a
    # description. Read-only in the sense the gate cares about, like draft_course_spec below:
    # it creates no Item and no File, and its one side effect is the shared Gemini client's
    # AI Model Usage row. It never allocates a PDT-/SRV- number (the block list does) and
    # never invents a vendor part number; api.item_suggest holds it to both.
    "item_naming_suggest",
    # v1.726.0 -- the Supplier Finder: who sells an item, ranked by purchase evidence. Read-only:
    # SQL reads plus a pure rules module. With `expand` it makes one Gemini call (the AI Model
    # Usage row is its only write) that sees the search text and the Supplier Group names only.
    "supplier_search",
    # v1.339.0 -- the party-naming advisor for Project/Opportunity/Address. Read-only by
    # construction: frappe.get_list reads plus a pure rules module, and no validate hook
    # on any of the three for it to trip.
    "party_naming_check",
    # AI-authored trainings: draft a whole Course Spec from a brief. Read-only in the
    # sense the gate cares about -- it creates no Training records (its companion
    # author_training_course, below in APP_MUTATING, is the write). It does make one
    # Vertex call (logged to AI Model Usage) and caches the proposal; a confirmation
    # card in front of "draft me a proposal" would be friction with nothing to undo.
    "draft_course_spec",
    # v1.559.0 (WI-080 PR 6a) -- the company knowledge base's three read tools. Each reads the
    # published Knowledge Article as the caller through knowledge_base/ai_tools.py and writes
    # nothing. Listed here for the v1.239.1 reason above: unclassified, a read falls to the
    # fail-closed default and answers with a card. tests/test_knowledge_base_tools.py fails the
    # build if any of the three leaves this set. The drafting tool (PR 6b, v1.560.0) is a write and
    # is in APP_MUTATING, never here.
    "search_company_knowledge",
    "fetch_knowledge_article",
    "list_company_knowledge",
    # 2026-11-25 -- read one reference-library source (a saved link or upload) as the caller, labeled
    # unreviewed (knowledge_base/source_tools.py). Writes nothing. Its write half, save_knowledge_source,
    # is in APP_MUTATING.
    "fetch_knowledge_source",
    # v1.571.0 (WI-079 slice 5) -- dry-run a design review bundle: every check an import makes, nothing
    # written. Its write half, submit_design_review, is in APP_MUTATING.
    "check_design_review_bundle",
    # v1.578.0 (Project Planner routes) -- the two read tools over the route engine. Both only read:
    # crew_schedule_suggestions ranks candidate days by drive time and books nothing; crew_day_route
    # returns one person's ordered route for one day. Neither writes a Planner Drive Time row
    # directly -- the routing module caches Google's answers, which is a read-through cache, not a
    # business write, the same as the rental availability reads above.
    "crew_schedule_suggestions",
    "crew_day_route",
    # Project Planner Phase 5 -- who has free hours, day by day, from the same engine (driving
    # priced without Google). Reads only; it books nothing.
    "crew_who_is_free",
    # Project Planner Phase 6D -- the Conflict center's list (double bookings, over hours, day off,
    # personal blocks, equipment, qualifications). Reads only; it keeps, moves and books nothing,
    # and never returns a block's note.
    "crew_conflicts",
}

# This app's own *write* tools (assistant_tools/<name>.py). They must gate even
# though FAC's category detector has never seen them — listed here so the gate
# never depends on the fail-closed fallback to confirm them.
APP_MUTATING = {
    "create_followup_task",
    # v1.757.0 -- one Marketing Event (a marker on the marketing trend). Low, like the follow-up task.
    "log_marketing_event",
    "workforce_clock_in",
    "workforce_clock_out",
    # mdm_integration remote device actions — all gated (lock/wipe/locate the
    # mobile fleet via Miradore; reboot/run-script/deploy patches via Action1).
    "remote_lock_device",
    "remote_wipe_device",
    "locate_device",
    "reboot_device",
    "run_device_script",
    "deploy_device_patch",
    # water_engineering: create/update a Water Feature Design (plain doc write)
    "save_water_design",
    # AI-authored trainings: build a Training Course + unpublished draft from a
    # Course Spec. A create that yields a Draft (never published) whose quiz
    # questions are all flagged unreviewed, so publication is still gated on a human.
    "author_training_course",
    # ... and the step after it. Publishing is a one-way door: _materialize_lessons
    # freezes the lesson titles into toc_json and a submitted version cannot be
    # edited, a Required course with auto_assign fans assignments out to everyone
    # with notifications, and change_type="Material Change (require retake)"
    # invalidates every existing completion. Not HIGH_RISK -- nothing is destroyed
    # and nothing arbitrary executes -- so it lands on the fail-safe Medium band by
    # being in neither risk set, which is the honest classification.
    "publish_training_course",
    # Open an editable draft of an EXISTING course. The gentlest write in this
    # group -- no learner sees anything change, the live version stays live, and an
    # unwanted draft is simply deleted -- but it is still a write on a live training
    # record, and the failure worth a confirmation card is the boring one: opening a
    # draft on the wrong course and editing it for an hour. Not HIGH_RISK, so it
    # lands on the Medium band alongside publish, which is if anything generous.
    "create_training_draft_version",
    # v1.545.0 -- cancel a submitted document. FAC ships submit_document and no cancel, and its
    # update_document refuses every change to a submitted document, so `{"docstatus": 2}` through
    # it failed at execution after a human had approved the card (MAT-MR-2026-00014,
    # 2026-09-25). HIGH_RISK below, like submit_document: a cancel is permanent.
    "cancel_document",
    # v1.560.0 (WI-080 PR 6b, ADR 0017's 2026-09-28 amendment) -- write a knowledge-base Draft, a new
    # article or a revision, and with submit_for_review also submit it for review, all in one card
    # that only the person who asked may confirm (knowledge_base/ai_draft.py refuses anyone else).
    # Medium, by being in neither risk set, which is create_training_draft_version's band for the
    # same reasons: not Low, because one of its two modes puts a version in front of the KB
    # Approvers and emails them; not High, because nothing is destroyed and the author's side can
    # withdraw and discard in the Desk. It never approves or publishes: approval_problems refuses
    # every approval made while a gate card runs, and the requester as the approver.
    "draft_knowledge_article",
    # v1.571.0 (WI-079 slice 5) -- import a design review bundle: a new Design Review in Draft, or a
    # new revision of one. Medium, by being in neither risk set: it puts screens in front of the team
    # and replaces a review's content, but nothing is destroyed (votes, verdicts and notes are kept,
    # and element codes are append-only), and it opens nothing -- a person adds the participants and
    # sets the review Open. Prechecked, so an invalid bundle or a service-account caller gets no card.
    "submit_design_review",
    # 2026-11-25 -- save a link to the knowledge base's reference library (knowledge_base/source_tools.py):
    # one Knowledge Source, created as the person who confirms, which ERPNext then reads in the
    # background through its guarded fetch. Low (below): one create, deleted as easily by a KB
    # Approver, and nothing existing changes.
    "save_knowledge_source",
}

HIGH_RISK = {
    "delete_document",
    "submit_document",
    # docstatus 2 is terminal, and on accounting and stock documents the cancel reverses their
    # ledger entries. The remedy is Amend, a new document, not another tool call.
    "cancel_document",
    "run_workflow",
    "run_python_code",
    # irreversible / arbitrary-remote-code device actions: a wipe is irreversible,
    # a remote lock can lock a user out of their device, and run_device_script is
    # arbitrary remote code (as dangerous as run_python_code).
    "remote_wipe_device",
    "remote_lock_device",
    "run_device_script",
    # An email cannot be recalled once the queue flushes, and see EXPLICIT_MUTATING for why
    # this one in particular is an exfiltration channel rather than a notification.
    "send_email",
}
LOW_RISK = {
    "create_document",
    "create_dashboard",
    "create_dashboard_chart",
    "create_followup_task",
    "log_marketing_event",
    "save_water_design",
    "author_training_course",
    "save_knowledge_source",
    # a private File the requester owns; nothing existing changes and deleting it undoes it
    "generate_document",
}

# Only plain-document create/update may use the settings exempt-doctype
# allowlist; privileged/irreversible tools never skip confirmation.
EXEMPTABLE_TOOLS = {"create_document", "update_document"}

#: Tools whose whole job is a docstatus change. The batch dialog starts their cards unticked
#: with the same reason as a create that submits (``gating_api._review_reasons``). Both are
#: HIGH_RISK as well; the reason says what the card does, the risk says how much it matters.
DOCSTATUS_TOOLS = frozenset({"submit_document", "cancel_document"})

#: The remote device-action tools (``mdm_integration.actions.execute_device_action``). Every one
#: starts unticked in the batch dialog whatever its risk band, so a batch approval never includes a
#: device action unless someone ticks it (``gating_api._review_reasons``). ``tests/test_ai_gate_batch.py``
#: holds this equal to the set of tools that call the executor.
DEVICE_ACTION_TOOLS = frozenset(
    {
        "remote_lock_device",
        "remote_wipe_device",
        "locate_device",
        "reboot_device",
        "run_device_script",
        "deploy_device_patch",
    }
)

# tool name -> callable(arguments) -> bool  (True = this CALL needs confirmation)
#
# Why the split exists: self-service is authority the person already has; 
# on-behalf is authority over someone else's record.
# Note: ai_write_gating_enabled ships default 0; the v1.525.0 patch enable_ai_write_gate turns
# it on in production. Either way the gate is the human-in-the-loop layer, never the authorization.
# The role check that actually stops an unauthorised on-behalf clock-out lives inside
# close_interval_for_employee, and must not be assumed to live here.
# A decider must be pure and total — it runs inside the gate, and anything it raises must fail closed.
#
# A decider is never registered for a HIGH_RISK tool. Step 3b does not consult HIGH_RISK, so a
# decider returning False would run it unconfirmed; test_ai_gate_per_call pins the two sets
# disjoint. In particular run_python_code stays gated: as deployed (FAC 3.0.0) it hands the caller
# the whole `frappe` module on a read-write connection, so it is arbitrary code, not a read — and
# one unconfirmed call could create or close any Task and undo ADR 0016 §6 (verified 2026-09-23).

#: Task statuses an AI may set without a confirmation (ADR 0016 §6). An allowlist rather than a
#: Completed/Canceled denylist, so a status this site adds later, "Invoiced" or anything else
#: never skips a human. Closing a Task is the thing to confirm. A value that is not an option
#: at all, such as ERPNext core's "Cancelled" spelling (this site has "Canceled"), gets no card
#: either: since v1.533.0 it is refused with Frappe's own error before one is queued
#: (`_precheck_refusal`).
_TASK_STATUSES_THAT_RUN = frozenset({"Open", "Working", "Pending Review", "Overdue"})

#: Keys in update_document's `data` that change which record is written or how it is saved
#: rather than a field of it. FAC 3.0.0 setattr()s every key it is given, so
#: {"name": <another Task>, "modified": <that Task's modified>} with no status would make the
#: save land on the OTHER Task and write this one's fields — its status included — over it
#: (frappe v16 check_if_latest compares against the modified the caller supplied). Each of these
#: waits for a human, as does `is_template`, from which ERPNext derives status "Template".
_TASK_KEYS_THAT_WAIT = frozenset(
    {
        "name",
        "doctype",
        "docstatus",
        "modified",
        "modified_by",
        "creation",
        "owner",
        "idx",
        "parent",
        "parenttype",
        "parentfield",
        "lft",
        "rgt",
        "old_parent",
        "amended_from",
        "is_template",
    }
)


def _update_document_needs_human(args):
    """update_document executes for a Task unless it closes it; anything else is ADR 0006's default.

    Reads the raw arguments FAC 3.0.0 passes, {doctype, name, data}, before FAC has validated
    them, so every shape it does not recognise answers "needs a human". True for other doctypes
    hands the call on to step 4, which is where an exempt doctype such as Comment still executes.
    """
    if not isinstance(args, dict) or args.get("doctype") != "Task":
        return True
    data = args.get("data")
    if not isinstance(data, dict):
        return True
    for key in data:
        if not isinstance(key, str) or key in _TASK_KEYS_THAT_WAIT or key.startswith("_"):
            return True
    if "status" not in data:
        return False
    status = data.get("status")
    return not (isinstance(status, str) and status in _TASK_STATUSES_THAT_RUN)


PER_CALL_GATED = {
    "workforce_clock_out": lambda args: bool((args or {}).get("employee")),
    "workforce_clock_in": lambda args: False,
    "update_document": _update_document_needs_human,
}

#: The gate's own records (v1.525.0). Exempting the settings or its exemption table would let an
#: assistant open its own exemption window. Exempting AI Pending Action would let it rewrite a
#: card's arguments after a human had read it but before they confirmed. Exempting AI Action Log
#: would let it edit its own audit trail.
GATE_OWN_DOCTYPES = frozenset(
    {
        "ERPNext Enhancements Settings",
        "AI Confirmation Exempt Doctype",
        "AI Pending Action",
        "AI Action Log",
    }
)

#: The Knowledge Base's two doctypes (v1.538.0, WI-080, ADR 0017). Company knowledge is published
#: only by a KB Approver approving a draft, in a browser and never through a card (since 2026-12-09
#: that may be a draft they created or asked an AI to draft), so no settings row may let an
#: assistant's write to either skip its card. The Version doctype is on the denylist below as well,
#: so a
#: generic-tool write to it is refused before it could become a card.
KNOWLEDGE_BASE_DOCTYPES = frozenset({"Knowledge Article", "Knowledge Article Version"})

#: The knowledge base's child tables (v1.569.0: an article's Revision History). Written only through
#: their article, which no role may write, so v16's parent check refuses a generic write to one
#: anyway (``permissions.has_child_permission``); they are listed so no settings row can exempt one
#: either. Part of the knowledge base's kind below, with its phrase.
KNOWLEDGE_BASE_CHILD_DOCTYPES = frozenset({"Knowledge Article Revision"})

#: The knowledge base's reference library (2026-11-25): saved links and uploads the AI answers from.
#: A source's link is fetched by the server and its text is read by every staff user and assistant,
#: so no settings row may let an assistant's write to one skip its card. Part of the knowledge base's
#: kind below, with its phrase.
KNOWLEDGE_BASE_LIBRARY_DOCTYPES = frozenset({"Knowledge Source"})

#: Doctypes the settings allowlist may never exempt, whatever a row says. There are three kinds,
#: each never exempt for its own reason:
#:
#: - Task. The exemption step applies to create_document and update_document alike, so exempting
#:   Task would ungate Task creation along with its updates — the one write ADR 0016 §6 exists
#:   to confirm.
#: - The gate's own records, ``GATE_OWN_DOCTYPES``.
#: - The knowledge base, ``KNOWLEDGE_BASE_DOCTYPES``, its child tables,
#:   ``KNOWLEDGE_BASE_CHILD_DOCTYPES``, and its reference library, ``KNOWLEDGE_BASE_LIBRARY_DOCTYPES``.
#:
#: A card that targets any of them never starts ticked in the batch dialog, and the reason it
#: shows names the kind (`gating_api._never_exempt_reason`). A new entry joins one of the three
#: kinds or gets its own phrase in that function; `test_ai_gate_batch` fails on one with neither.
NEVER_EXEMPT = (
    frozenset({"Task"})
    | GATE_OWN_DOCTYPES
    | KNOWLEDGE_BASE_DOCTYPES
    | KNOWLEDGE_BASE_CHILD_DOCTYPES
    | KNOWLEDGE_BASE_LIBRARY_DOCTYPES
)

#: App tools whose card writes a doctype its arguments do not name (v1.560.0, WI-080 PR 6b). A card's
#: target was only ever `arguments["doctype"]`, which is what a generic create/update carries, so a
#: drafting card had none, and the batch dialog could not see that it changes the knowledge base
#: (WI-080, "Found while designing Slice 3", 9). `_call_target` answers for these from the tool's name,
#: with no name until the confirmed run returns one (`gating_api._confirm_one` fills `target_name` from
#: the result's `name`). A `doctype` smuggled into their arguments is ignored here, and still refused by
#: the denylist in step 0 when it names a denylisted doctype. Each value is one of NEVER_EXEMPT's kinds,
#: so `gating_api._review_reasons` gives the card its reason and starts it unticked.
TOOL_TARGET_DOCTYPES = {
    "draft_knowledge_article": "Knowledge Article Version",
    # 2026-11-25: a saved link becomes a Knowledge Source, which the server then fetches.
    "save_knowledge_source": "Knowledge Source",
}

#: App tools the gate asks, before it queues a card, whether the call could ever run (v1.560.0). Each
#: has a `precheck(arguments)` method returning its problems as short clauses; any problem refuses the
#: call with no card (`_precheck_refusal`). A precheck that raises queues the card as before, logged by
#: type only (`_log_failure_type`), because execution runs the same check again.
APP_PRECHECKED_TOOLS = frozenset({"draft_knowledge_article", "submit_design_review", "save_knowledge_source"})

#: What a log row with no card keeps of a listed tool's arguments (v1.560.0, WI-080 finding 8). The gate
#: redacts only by key name, so a refused drafting call's AI Action Log row would otherwise hold the
#: proposal's whole text, a secret the precheck refused included. `insert_action_log` replaces each
#: listed value in every row that has no `pending_action` (the step-0 denylist refusal and the step-5
#: precheck refusal) with `"<withheld: N characters>"`, and its summary with WITHHELD_SUMMARY. A QUEUED
#: card keeps the full proposal, on the card and in its log rows: it is how the person who asked reads
#: what they confirm, and it is the AI's own proposal (decided 2026-09-28).
WITHHELD_WHEN_UNQUEUED = {
    "draft_knowledge_article": ("article_title", "summary", "keywords", "body_markdown", "change_note"),
    # 2026-11-25: a refused save may be refused for a secret in its title or note, or a password in
    # its link, so none of the three stays in the row.
    "save_knowledge_source": ("url", "source_title", "why_saved"),
}
WITHHELD_SUMMARY = "Draft knowledge article (text withheld)"

#: And the ONLY arguments such a row keeps (PR 6b review): the listed tool's arguments that name no text
#: (an id, an option, a flag), each only while it is true/false, null or short text (KEPT_LIMIT
#: characters, a Data field's length). Every other value is withheld too, an argument the tool does not
#: take included: withholding the listed names alone kept a misnamed `body` or `title`, which the
#: tool's precheck refuses as "not an argument", whole in the row, and nothing secret-scans a name the
#: tool does not know. WITHHELD_WHEN_UNQUEUED and this split the tool's arguments between them.
KEPT_WHEN_UNQUEUED = {
    "draft_knowledge_article": ("kb_number", "department", "kind", "process_owner", "submit_for_review"),
    "save_knowledge_source": ("department",),
}
KEPT_LIMIT = 140


def _call_target(tool_name, arguments):
    """``(target_doctype, target_name)`` for a card or a log row: TOOL_TARGET_DOCTYPES for the tools
    listed there (with no name yet), otherwise the call's own ``doctype`` and ``name``."""
    args = arguments if isinstance(arguments, dict) else {}
    doctype = TOOL_TARGET_DOCTYPES.get(tool_name)
    if doctype:
        return doctype, None
    return args.get("doctype"), args.get("name")


def _withheld(value):
    """``"<withheld: N characters>"`` for one argument's value (a list is counted as its JSON)."""
    if isinstance(value, str):
        size = len(value)
    else:
        size = len(json.dumps(value, default=str, ensure_ascii=False))
    return f"<withheld: {size} characters>"


def _kept_when_unqueued(tool_name, key, value):
    """Whether a row with no card keeps ``key``'s ``value`` as it is: a KEPT_WHEN_UNQUEUED argument of
    ``tool_name`` holding true/false, null or at most KEPT_LIMIT characters of text."""
    if key in WITHHELD_WHEN_UNQUEUED.get(tool_name, ()) or key not in KEPT_WHEN_UNQUEUED.get(tool_name, ()):
        return False
    return value is None or isinstance(value, bool) or (isinstance(value, str) and len(value) <= KEPT_LIMIT)


def withhold_arguments(tool_name, arguments):
    """``arguments`` with every value of a WITHHELD_WHEN_UNQUEUED tool replaced by its length, except
    the KEPT_WHEN_UNQUEUED ones. Other tools, and anything not a dict, come back as they are."""
    if tool_name not in WITHHELD_WHEN_UNQUEUED or not isinstance(arguments, dict):
        return arguments
    return {
        key: (value if _kept_when_unqueued(tool_name, key, value) else _withheld(value))
        for key, value in arguments.items()
    }


def _text_pieces(value):
    """Every string in ``value``, at any depth (a list's items, a dict's keys and values)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list | tuple):
        return [piece for item in value for piece in _text_pieces(item)]
    if isinstance(value, dict):
        return [piece for key, item in value.items() for piece in (*_text_pieces(key), *_text_pieces(item))]
    return []


def _withhold_text(text, tool_name, arguments):
    """``text`` with any piece (six characters or more) of a withheld argument replaced, so an error
    message that quoted the proposal cannot carry it into a row that withholds it. Every value
    withhold_arguments withholds counts, at any depth, an argument the tool does not take included."""
    if not text or tool_name not in WITHHELD_WHEN_UNQUEUED or not isinstance(arguments, dict):
        return text
    pieces = set()
    for key, value in arguments.items():
        if _kept_when_unqueued(tool_name, key, value):
            continue
        for item in _text_pieces(value):
            pieces.update(part.strip() for part in item.split("\n") if len(part.strip()) >= 6)
    for piece in sorted(pieces, key=len, reverse=True):
        text = text.replace(piece, "<withheld>")
    return text


def _log_failure_type(title, detail):
    """One Error Log, ``title`` and ``detail`` (which names an exception's type, never its message),
    built by hand and queued with ``deferred_insert``, never through ``frappe.log_error``: during an MCP
    call v16's ``log_error`` stores the request's form_dict in the row's ``metadata``, and that is the
    JSON-RPC body with the tool's arguments (WI-080, "Found while building PR 6a"), which for the
    drafting tool is a draft's whole text. Never raises."""
    try:
        frappe.get_doc({"doctype": "Error Log", "method": title, "error": detail}).deferred_insert()
    except Exception:
        pass

# ------------------------------------------------- private-context denylist
#
# Some doctypes are unreachable through the generic FAC tools, and the refusal lives HERE
# rather than in the permission stack because two of those tools sit underneath the
# permission stack entirely.
#
# `run_database_query` states its own security model as "Restricted to SELECT statements
# only. Requires System Manager role for security." -- a role check and a read-only-SQL
# check, and nothing else. Raw SQL never consults DocPerm, `permission_query_conditions` or
# `has_permission`, so a doctype's own hooks close `get_document` and `list_documents` and do
# nothing at all to this one. `run_python_code` is the same shape and runs unconfirmed while
# `ai_write_gating_enabled` is off, which is how it ships.
#
# WHAT IS ON THE LIST AND WHY, because the list got shorter for a reason that is easy to
# misread. It held the 23 Chat DocTypes from v1.271.0 until ADR 0011 retired the chat module.
# It was very nearly removed entirely in that release, on the argument that a denylist naming
# doctypes that no longer exist protects nothing -- and that argument was WRONG, in a way
# worth recording:
#
#   `_normalise_for_denylist` reduces text to one contiguous needle, so the needle for
#   `Chat Attachment` was `chatattachment` -- a SUBSTRING of `tabtritonchatattachment`. The
#   chat list had therefore been gating `Triton Chat Attachment` all along, incidentally, and
#   that doctype SURVIVES. It holds every employee's private Triton uploads; its own
#   `ai_governance/permissions.py` says in bold that those hooks do not protect raw SQL; and
#   its `has_permission` deliberately returns False for a row a System Manager does not own,
#   "because a role that could read them would be a role that could read what everybody asked
#   the assistant about". Deleting the list wholesale would have silently un-gated it.
#
# So the entry below is the same protection, now DELIBERATE rather than a side effect of a
# substring match on an unrelated feature's name. Add to it whenever a doctype's content is
# private to one person and its hooks are the only thing between a System Manager and
# everybody else's rows.
#
# `Knowledge Article Version` (v1.538.0, WI-080, ADR 0017) is the second entry, for a different
# reason with the same shape: it holds knowledge-base DRAFTS, text no KB Approver has approved yet,
# and the rule of the Knowledge Base is that only approved text reaches an assistant. Its DocPerm
# already keeps every reader role and System Manager out, and raw SQL ignores DocPerm. Two
# properties of the entry are load-bearing:
#
#   * its needle is `knowledgearticleversion`, so `tabKnowledge Article` (the PUBLISHED doctype,
#     needle `knowledgearticle`) is NOT refused. Published articles are what every staff user
#     reads anyway, and refusing them would break the generic tools for no gain;
#   * it refuses KB Authors and KB Approvers too, who can open drafts in the Desk. A draft in a
#     model's context is the thing being prevented, whoever asked for it.
#
# The needle also matches a query that merely aliases `tabKnowledge Article` as `version`. That
# over-refusal is accepted, for the reason `_normalise_for_denylist` gives.
#
# Every entry needs a reason in DENYLIST_REASONS, because the refusal is read by a model and the
# person behind it, and "private assistant context" is the wrong explanation for a draft.
DENYLIST_DOCTYPES = frozenset({"Triton Chat Attachment", "Knowledge Article Version"})

#: Why each denylisted doctype is refused, completing "Refused: <doctype> ...". Keyed on exactly
#: the members of DENYLIST_DOCTYPES; `test_ai_gate_denylist` fails the build if the two drift.
DENYLIST_REASONS = {
    "Triton Chat Attachment": (
        "holds one person's private assistant context and is not readable through the generic "
        "Frappe tools, by any role, with AI gating on or off. Raw SQL consults no permission "
        "hook, so this refusal is the only thing standing between a System Manager and "
        "everybody else's rows. Ask the person, or read it as yourself in the Triton widget."
    ),
    "Knowledge Article Version": (
        "holds knowledge-base drafts and the history behind them: text that a KB Approver has "
        "not approved, or that has since been replaced. It is not readable through the generic "
        "Frappe tools, by any role, with AI gating on or off. Company knowledge is only what "
        "has been approved and published: read the Knowledge Article instead. A draft's author "
        "and reviewer can open it themselves, in the Desk."
    ),
}

#: Said of a denylisted doctype with no entry in DENYLIST_REASONS. The call is refused either
#: way; a missing reason must never be what lets one through.
_DENYLIST_DEFAULT_REASON = (
    "is not readable through the generic Frappe tools, by any role, with AI gating on or off."
)

# Arguments whose *text* is searched for a denylisted table name, per tool. A SQL string and a
# Python program are both free text: there is no `doctype` argument to compare, so the table
# name has to be matched inside the payload.
DENYLIST_TEXT_ARGUMENTS = {
    "run_database_query": ("query", "sql"),
    "run_python_code": ("code",),
}

# Two FAC 3.0.0 tools name a doctype somewhere other than a top-level `doctype` argument, and
# both reach a row without the caller's DocPerm being the whole story (found for WI-080, v1.538.0):
#
#   * `fetch` takes one `id`, "<doctype>/<name>", and splits it on the FIRST slash
#     (plugins/core/tools/chatgpt_fetch.py) -- so the doctype is everything before it;
#   * `run_python_code` takes an optional `data_query` object whose `doctype` it pre-loads with
#     `frappe.get_all` (utils/code_execution_subprocess.py), which applies NO permissions at all.
#
# Neither is free text, so each is read in its own shape rather than by the contact match.
DENYLIST_ID_ARGUMENTS = {"fetch": ("id",)}
DENYLIST_NESTED_DOCTYPE_ARGUMENTS = {"run_python_code": ("data_query",)}

# A tool that reads a stored File's BYTES names the File, not a doctype, so the denylist has to
# look the File up (found for WI-080 PR 3, v1.555.0). FAC 3.0.0's `extract_file_content` resolves
# `file_url` (or, failing that, `file_name`) to a File row with `frappe.get_all(..., limit=1)` and
# then asks only `frappe.has_permission(file.attached_to_doctype, "read", file.attached_to_name)`
# (plugins/data_science/tools/extract_file_content.py, `_get_file_document` and
# `_check_file_access`) -- which a KB Author passes for a draft's pasted screenshot, so the model
# acting for them would read the picture's text (OCR) or a draft's attached PDF. A File attached to
# a denylisted doctype is refused here instead. Every File row with the named url or name is
# checked, not only the one FAC would pick: a deduplicated upload shares its url, and refusing on
# contact is the only direction a denylist may err in. A published article's Files are attached to
# `Knowledge Article`, which is not denylisted, so they stay readable.
DENYLIST_FILE_ARGUMENTS = {"extract_file_content": ("file_url", "file_name")}

_SQL_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
_SQL_COMMENT_LINE = re.compile(r"(--|#)[^\n]*")
_NON_WORD = re.compile(r"[^a-z0-9_]+")


# ------------------------------------------------------------- pure helpers
# (unit-tested bench-free in tests/test_ai_gate_unit.py)


def _normalise_for_denylist(text):
    """Case-fold, strip comments, and drop everything that is not a word character, so a
    table name is one contiguous needle.

    ``select name from `tabTriton Chat Attachment` ``,
    ``SELECT/*x*/ NAME FROM   tabTRITON chat attachment`` and a `` `` `` -quoted,
    newline-split, comment-riddled spelling of the same thing all reduce to a string
    containing ``tritonchatattachment``. Backticks, quoting, whitespace, casing, SQL comments
    and ``information_schema`` filters all stop mattering, because none of them survive the
    reduction.

    **Underscores DO survive**, deliberately — the character class keeps ``_`` — so
    ``tab_Triton__Chat__Attachment`` does *not* match. That is correct rather than a hole:
    it is not the name of any table, so a query spelling it that way fails in MariaDB rather
    than returning rows. (The pre-v1.426.0 version of this docstring claimed the opposite,
    using that exact string as a worked example. It was wrong, and it was wrong in the
    reassuring direction, which is the kind of comment worth deleting rather than fixing
    quietly.)

    The rule this serves is coarse and absolute on purpose: **do not attempt to allow "safe"
    queries.** String-matching SQL loses to every one of the tricks above if it tries to
    parse; it wins only if it refuses on contact. Over-refusal costs an analyst one rephrase.
    Under-refusal costs the invariant, silently, with a correct answer delivered to the wrong
    reader.

    **This is only one of the two views the contact match searches** (see
    :func:`_denylist_haystacks`). Stripping comments is itself parsing, and it deletes text
    MariaDB *executes*:
      * a ``#`` or ``--`` inside a string literal: in ``select '#', body from ...`` everything
        after the ``#`` is deleted, table name included;
      * a ``--`` with no whitespace after it: ``1--1`` is arithmetic, not a comment;
      * the whole of a ``/*! ... */`` or ``/*M! ... */`` comment, which MariaDB runs.
    Searched on its own, this view let each of those read a denylisted table through
    ``run_database_query`` (a read tool, so no card). That hole dates from the denylist itself
    (v1.271.0) and applied to ``Triton Chat Attachment`` too; the review of WI-080 PR 1 found
    it, and v1.538.0 added the raw view. Stripping still earns its place: it is what joins
    ``tabKnowledge/**/Article/**/Version`` back into one needle.
    """
    if not isinstance(text, str):
        return ""
    lowered = text.lower()
    lowered = _SQL_COMMENT_BLOCK.sub(" ", lowered)
    lowered = _SQL_COMMENT_LINE.sub(" ", lowered)
    return _NON_WORD.sub("", lowered)


def _denylist_haystacks(text):
    """Both views of ``text`` the contact match searches: comments stripped, and not.

    A needle found in **either** is a refusal. The stripped view catches a name split by
    comments; the raw view catches a name that the stripping deleted although MariaDB runs it
    (see :func:`_normalise_for_denylist`). Searching a second view can only ever refuse more,
    never less, which is the only direction a denylist may err in. The price is one more
    accepted over-refusal: a comment that says ``version`` right after ``tabKnowledge Article``.
    """
    if not isinstance(text, str):
        return ()
    views = (_normalise_for_denylist(text), _NON_WORD.sub("", text.lower()))
    return tuple(view for view in views if view)


def _denylist_needles():
    """``[("tritonchatattachment", "Triton Chat Attachment")]`` -- the normalised needle for
    every denylisted DocType, sorted so a refusal names the most specific table it matched
    rather than a prefix of it."""
    pairs = ((_normalise_for_denylist(dt), dt) for dt in DENYLIST_DOCTYPES)
    return sorted((needle, dt) for needle, dt in pairs if needle)


def _denylisted_name(value):
    """The denylisted DocType ``value`` names, or ``None``.

    Compared with case and runs of whitespace folded, and answered with the canonical name.
    MariaDB resolves a DocType name case-insensitively, so ``knowledge article version`` may
    well reach the same meta; whether it does is not worth finding out on a denylist, which
    refuses on contact.
    """
    if not isinstance(value, str):
        return None
    folded = " ".join(value.split()).casefold()
    for doctype in DENYLIST_DOCTYPES:
        if doctype.casefold() == folded:
            return doctype
    return None


def denylist_hit(tool_name, arguments):
    """The denylisted DocType this call would reach, or ``None``.

    Three shapes, because the tools come in three shapes. ``get_document`` / ``list_documents``
    / ``search_documents`` and friends take a literal ``doctype`` argument, so that half is a
    string comparison rather than a parse. ``fetch`` names its doctype inside an ``id``
    ("<doctype>/<name>") and ``run_python_code`` inside ``data_query.doctype``, so those are
    read in their own shape (``DENYLIST_ID_ARGUMENTS`` / ``DENYLIST_NESTED_DOCTYPE_ARGUMENTS``).
    ``run_database_query`` and ``run_python_code`` also take free text, so that half is the
    contact match described on :func:`_normalise_for_denylist`, run over both views of the text
    that :func:`_denylist_haystacks` returns.

    The ``doctype`` check is applied to **every** tool rather than to a named list: a tool
    added to FAC tomorrow that takes a ``doctype`` is covered the day it appears, which is the
    opposite of how an allowlist of tool names would age.
    """
    args = arguments or {}
    if not isinstance(args, dict):
        return None

    hit = _denylisted_name(args.get("doctype"))
    if hit:
        return hit

    for key in DENYLIST_ID_ARGUMENTS.get(tool_name, ()):
        value = args.get(key)
        if isinstance(value, str) and "/" in value:
            hit = _denylisted_name(value.split("/", 1)[0])
            if hit:
                return hit

    for key in DENYLIST_NESTED_DOCTYPE_ARGUMENTS.get(tool_name, ()):
        nested = args.get(key)
        if isinstance(nested, dict):
            hit = _denylisted_name(nested.get("doctype"))
            if hit:
                return hit

    needles = _denylist_needles()
    for key in DENYLIST_TEXT_ARGUMENTS.get(tool_name, ()):
        haystacks = _denylist_haystacks(args.get(key))
        if not haystacks:
            continue
        for needle, doctype in reversed(needles):
            if any(needle in haystack for haystack in haystacks):
                return doctype
    return None


def denylisted_file_hit(tool_name, arguments, attachments):
    """The denylisted DocType a File named in this call is attached to, or ``None``.

    For the tools in ``DENYLIST_FILE_ARGUMENTS``. ``attachments(fieldname, value)`` returns the
    ``attached_to_doctype`` of every File whose ``fieldname`` equals ``value`` -- the lookup FAC
    itself makes -- so this function stays pure and the lookup is :func:`_file_attachments`.
    A blank or non-string argument names no File and is skipped; FAC refuses those itself.
    """
    keys = DENYLIST_FILE_ARGUMENTS.get(tool_name, ())
    if not keys or not isinstance(arguments, dict):
        return None
    for key in keys:
        value = arguments.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        for doctype in attachments(key, value) or ():
            hit = _denylisted_name(doctype)
            if hit:
                return hit
    return None


def _file_attachments(fieldname, value):
    """What every File whose ``fieldname`` equals ``value`` is attached to. No permission check:
    this decides a refusal, and it must see the rows the caller cannot."""
    return frappe.get_all("File", filters={fieldname: value}, pluck="attached_to_doctype")


#: Said when the File lookup itself fails. A denylist that cannot check refuses.
_FILE_UNCHECKED_MESSAGE = (
    "Refused: the file this call names could not be checked against the list of doctypes whose "
    "files are not readable through the generic Frappe tools, so it was not read. Try again, or "
    "open the file yourself in the Desk."
)


def _denylist_refusal_message(doctype):
    """The refusal a model (and the person behind it) reads: the doctype and why, per doctype."""
    reason = DENYLIST_REASONS.get(doctype) or _DENYLIST_DEFAULT_REASON
    return f"Refused: {doctype} {reason}"


def classify_risk(tool_name, category=None):
    """High = irreversible / arbitrary-code; Medium = update or unknown
    mutating (fail-safe default, same as Triton); Low = plain creates."""
    if tool_name in HIGH_RISK or category == "privileged":
        return "High"
    if tool_name in LOW_RISK:
        return "Low"
    return "Medium"


def annotations_for(tool_name):
    """MCP ToolAnnotations (+ ``x-ee-*`` risk band) for a tool, derived from the
    classification sets above so this gate stays the single source of truth.

    FAC reads ``getattr(tool, "annotations", None)`` into its ``tools/list``
    response, so an MCP client such as Triton can read a tool's mutation/risk from
    here instead of guessing from the verb — which is how Triton was
    mis-classifying the oddly-named device tools (``remote_wipe_device`` /
    ``run_device_script`` / …) as read-only and skipping its confirmation step.
    Mutating tools advertise ``readOnlyHint: False`` + ``destructiveHint`` + an
    ``x-ee-risk`` band; explicit read tools advertise ``readOnlyHint: True``;
    unknown tools get ``{}`` (the client decides).

    **Not verbatim since FAC 2.5.0.** FAC merges hints derived from the tool's
    *FAC category* over these (``{**tool_annotations, **category_hints}``), and it
    seeds every external tool as ``read_write`` → ``readOnlyHint: False``. So every
    read tool here was advertised as a write until
    ``ai_governance/fac_tool_categories.py`` began aligning the categories with
    these annotations. The ``x-ee-*`` keys were never overridden, which is why
    Triton (it reads ``x-ee-mutation`` first) did not notice.

    Pure / bench-free (no frappe calls), so it is safe to call from a tool's
    ``__init__`` and from the schema tests' stub environment."""
    if tool_name in EXPLICIT_MUTATING or tool_name in APP_MUTATING:
        return {
            "readOnlyHint": False,
            "destructiveHint": tool_name in HIGH_RISK,
            "idempotentHint": False,
            "x-ee-mutation": True,
            "x-ee-risk": classify_risk(tool_name).lower(),
        }
    if tool_name in EXPLICIT_READONLY:
        return {"readOnlyHint": True, "x-ee-mutation": False}
    return {}


def summarize_tool_call(tool_name, arguments):
    """One human line for the desk card (ported from Triton's templates)."""
    args = arguments or {}
    doctype = args.get("doctype") or ""
    name = args.get("name") or ""
    if tool_name == "create_document":
        if args.get("validate_only"):
            return f"Validate {doctype} only (creates nothing)".strip()
        if args.get("submit"):
            return f"Create and SUBMIT {doctype}".strip()
        return f"Create {doctype}".strip()
    if tool_name == "workforce_clock_out" and args.get("employee"):
        # On-behalf clock-out is a card (ADR 0014). The tool stamps the time it RUNS, so the
        # person confirming must know the interval ends at confirmation, not at the request.
        return f"Clock out {args.get('employee')} (the interval ends when this is confirmed)"
    if tool_name == "update_document":
        return f"Update {doctype} {name}".strip()
    if tool_name == "delete_document":
        return f"Delete {doctype} {name}".strip()
    if tool_name == "submit_document":
        return f"Submit {doctype} {name}".strip()
    if tool_name == "cancel_document":
        # Permanent, so the card says so, and the reason is what the approver is judging.
        reason = (args.get("reason") or "").strip()
        snippet = (reason[:80] + "…") if len(reason) > 80 else reason
        line = f"CANCEL {doctype} {name} (permanent)".replace("  ", " ")
        return f"{line}: “{snippet}”" if snippet else line
    if tool_name == "run_workflow":
        action = args.get("action") or args.get("workflow_action") or "transition"
        return f"Workflow '{action}' on {doctype} {name}".strip()
    if tool_name == "run_python_code":
        return "Run arbitrary Python code on the server"
    if tool_name == "create_dashboard":
        return "Create a dashboard"
    if tool_name == "create_dashboard_chart":
        return "Create a dashboard chart"
    if tool_name == "send_email":
        # The recipients ARE the decision, so the card names them rather than counting them:
        # "Send an email to 1 recipient" reads the same whether that is a colleague or a
        # stranger's address an injected instruction supplied.
        recipients = args.get("recipients") or []
        if isinstance(recipients, str):
            recipients = [recipients]
        shown = ", ".join(str(r) for r in list(recipients)[:3])
        if len(recipients) > 3:
            shown += f" (+{len(recipients) - 3} more)"
        subject = (args.get("subject") or "").strip()
        snippet = (subject[:60] + "…") if len(subject) > 60 else subject
        return f"Send an email to {shown or 'no recipients'}: “{snippet}”".strip()
    if tool_name == "generate_document":
        label = (args.get("title") or args.get("filename") or "").strip()
        return f"Generate a PDF document {label}".strip()
    if tool_name == "save_knowledge_source":
        # 2026-11-25. The card's decision is which link the server will fetch, so it shows the link.
        link = " ".join(str(args.get("url") or "").split())
        shown = (link[:90] + "…") if len(link) > 90 else link
        return f"Save link to the reference library: {shown or '(no link)'}"
    if tool_name == "log_marketing_event":
        text = (args.get("title") or "").strip()
        snippet = (text[:60] + "…") if len(text) > 60 else text
        return f"Log marketing event “{snippet}” on {args.get('event_date') or '?'}".strip()
    if tool_name == "create_followup_task":
        text = (args.get("description") or "").strip()
        snippet = (text[:60] + "…") if len(text) > 60 else text
        on = ""
        if args.get("reference_doctype") and args.get("reference_name"):
            on = f" on {args['reference_doctype']} {args['reference_name']}"
        return (f"Create follow-up task “{snippet}”{on}").strip()
    if tool_name == "remote_lock_device":
        return f"Remote LOCK device {args.get('device') or ''}".strip()
    if tool_name == "remote_wipe_device":
        return f"Remote WIPE ({args.get('mode') or 'selective'}) device {args.get('device') or ''}".strip()
    if tool_name == "locate_device":
        return f"Locate device {args.get('device') or ''}".strip()
    if tool_name == "reboot_device":
        return f"Reboot device {args.get('device') or ''}".strip()
    if tool_name == "run_device_script":
        return f"Run a script on device {args.get('device') or ''}".strip()
    if tool_name == "deploy_device_patch":
        return f"Deploy patch {args.get('patch') or ''} to device {args.get('device') or ''}".strip()
    if tool_name == "save_water_design":
        return f"Save Water Feature Design {args.get('design') or '(new)'}".strip()
    if tool_name == "author_training_course":
        # The spec/token is opaque here; the card says what will happen, not its title.
        return "Author a training course from an AI draft (creates an unpublished Draft)"
    if tool_name == "draft_knowledge_article":
        # v1.560.0 (WI-080 PR 6b). Whether it also SUBMITS is the decision on the card, so the line
        # says so in capitals, and "as you" because the person who confirms it is recorded as its
        # submitter (and so can never approve it). Only a real `true` submits (ai_draft reads it so).
        title = " ".join(str(args.get("article_title") or "").split())
        tail = " and SUBMIT it for review as you" if args.get("submit_for_review") is True else ", a Draft only"
        number = str(args.get("kb_number") or "").strip()
        if number:
            return f"Draft a revision of {number}: “{title}”{tail}"
        department = args.get("department") or "no department"
        kind = args.get("kind") or "no kind"
        return f"Draft a new knowledge article “{title}” ({department}, {kind}){tail}"
    if tool_name == "submit_design_review":
        # v1.571.0. What the card decides is which review the screens land in, so it says so. Parsing
        # the bundle here is total: anything that is not a readable object shows as untitled.
        review = str(args.get("review") or "").strip()
        where = f"as a new revision of {review}" if review else "as a new review"
        if args.get("file_name"):
            return f"Import design review bundle File {str(args.get('file_name'))[:80]} {where}"
        title, screens = "", 0
        try:
            data = args.get("bundle_json")
            data = data if isinstance(data, dict) else json.loads(data)
            title = " ".join(str(data.get("title") or "").split())[:80]
            screens = len(data.get("screens") or [])
        except Exception:
            pass
        return f"Import design review “{title or 'untitled'}” ({screens} screens) {where}"
    return tool_name.replace("_", " ").capitalize()


def approval_url(action_name):
    """The card's Desk address, for the model to hand the person who must confirm it, or None.

    ``get_url_to_form`` builds ``/desk/<slug>/<name>`` on the request's own host (v16.61; never
    hard-code ``/app/``), so this is called while the MCP request is live, never from a job,
    where the host would fall back to site config. Opening the link runs nothing: the form's
    Confirm button is a desk-session POST the model cannot make (``gating_api._require_desk_session``).
    """
    try:
        url = frappe.utils.get_url_to_form("AI Pending Action", action_name)
    except Exception:
        return None
    return url if isinstance(url, str) and url.startswith(("http://", "https://", "/")) else None


def time_left(expires_at):
    """How long a Pending card has before it expires, in words ("about 3 hours"), or None.

    The operations manager's pick on 2026-12-09 (D1): the assistant tells the person how long they
    have to confirm. Words, not a clock time: ``expires_at`` is site-local with no zone, and a model
    would pass "15:42" on as if it were the reader's own time. None when the time cannot be read or
    has passed; the expiry sweep then marks the card Expired, and confirm refuses it either way.
    """
    if not expires_at:
        return None
    try:
        seconds = (
            frappe.utils.get_datetime(expires_at) - frappe.utils.now_datetime()
        ).total_seconds()
    except Exception:
        return None
    if seconds <= 0:
        return None
    minutes = int(seconds / 60 + 0.5)
    if minutes < 1:
        return "less than a minute"
    if minutes < 55:
        return f"about {minutes} minute{'' if minutes == 1 else 's'}"
    if minutes < 90:
        return "about an hour"
    return f"about {int(minutes / 60 + 0.5)} hours"


def build_envelope(action_name, summary, risk, expires_at):
    """The anti-fabrication payload the model receives instead of a result.

    The explicit "NOT executed / no output exists / do not fabricate" language
    is load-bearing: without it models invent results and chain dependent
    actions (proven in Triton's tool loop).

    ``approval_url`` (v1.896.0) is the card's own address, so the person can open it from the
    chat; the message asks the model to give it exactly as returned and never to write one.
    Without a URL (no request host) the message names the card as it always did.

    ``expires_in`` (v1.896.0) is ``time_left(expires_at)``, and the message asks the model to tell
    the user how long they have. Left out when the time cannot be read."""
    url = approval_url(action_name)
    left = time_left(expires_at)
    deadline = (
        f" It expires in {left} if no one confirms it, and then it cannot run; tell the user "
        "how long they have."
        if left
        else ""
    )
    where = (
        f"Give the user this link, exactly as written here, to review and confirm it: {url} "
        f"(it opens 'AI Pending Action' {action_name} in ERPNext; a desk notification was "
        "also sent). Never write or change a link to it yourself. They click 'Confirm & "
        "Execute' there."
        if url
        else f"Ask the user to open 'AI Pending Action' {action_name} in ERPNext (a desk "
        "notification was sent) and click 'Confirm & Execute'."
    )
    envelope = {
        "status": "awaiting_user_confirmation",
        "executed": False,
        "output": None,
        "action_id": action_name,
        "summary": summary,
        "risk": (risk or "").lower(),
        "expires_at": str(expires_at or ""),
        "message": (
            "This action requires human confirmation and has NOT been executed. "
            "No output exists. Do NOT fabricate or describe its result, and do "
            f"NOT take any step that depends on it. {where}{deadline} After they confirm, call "
            "the check_ai_pending_action tool with this action_id to retrieve "
            "the real result."
        ),
    }
    if url:
        envelope["approval_url"] = url
    if left:
        envelope["expires_in"] = left
    return envelope


def args_fingerprint(user, tool_name, arguments, key=None):
    """Dedup key for a proposal: same user, tool and arguments -> same card.

    Computed over the RAW arguments, so two proposals that differ only in a sealed credential
    value never collapse into one card (confirming it would run the first one's value). With
    ``key`` (the site's encryption key, which ``_propose`` passes) it is an HMAC: ``args_hash``
    is readable by anyone who can read the row -- AI Auditor included -- and the rest of the
    hashed text sits in plain sight in ``arguments``, so a bare hash over a short password is
    an offline guessing target. Without ``key`` it is the original plain SHA-1.
    """
    canonical = json.dumps(arguments or {}, sort_keys=True, default=str)
    message = f"{user}|{tool_name}|{canonical}".encode()
    if key:
        return hmac.new(str(key).encode(), message, hashlib.sha256).hexdigest()
    return hashlib.sha1(message).hexdigest()


# ------------------------------------------------ redaction and sealed values
#
# A proposal stores its arguments twice. ``arguments`` is the copy people read: the Desk card,
# check_ai_pending_action, the AI Action Log. Credential-like keys in it are replaced by
# REDACTED. ``sealed_arguments`` is a Password field holding just the values that were
# replaced, encrypted in __Auth, and it exists only while the action is Pending.
#
# Before v1.524.1 there was only the first copy, and confirm_action executed it, so a confirmed
# action wrote the literal "***REDACTED***" wherever a key looked like a credential. The
# predicate is a name heuristic, and most of what it catches is not a secret: FAC's own list
# includes the substring "auth", so `author` matches, and so does the `draft_token` argument of
# author_training_course. That tool could never succeed through a confirmation when it was
# given a draft_token, which is its preferred input.
#
# Only the replaced values are sealed, not the whole payload, for two reasons. The secret
# material is then exactly what was hidden, and nothing else. It is also small, whereas a whole
# create_document payload can exceed what a Password field's TEXT column holds once Fernet and
# base64 have inflated it.

REDACTED = "***REDACTED***"

#: A sealed payload is Fernet-encrypted and base64'd into __Auth.password, a TEXT column
#: (65,535 bytes), and "*" * len(payload) goes into the doc column. Both grow roughly 4/3
#: plus a constant. This leaves generous headroom under that.
SEALED_MAX_BYTES = 32_000

#: A sealed string shorter than this is not masked out of a stored result or error. Masking
#: replaces every occurrence, so a false positive like `author: "Jo"` would shred ordinary
#: text if it were masked.
MASK_MIN_LENGTH = 6


class SealError(Exception):
    """The sealed values cannot be put back exactly where they came from."""


def _sensitive_key_predicate():
    """FAC's heuristic when importable, else the historical fallback."""
    try:
        from frappe_assistant_core.core.base_tool import _is_sensitive_key

        return _is_sensitive_key
    except Exception:

        def _is_sensitive_key(key):
            return isinstance(key, str) and any(
                fragment in key.lower()
                for fragment in ("password", "secret", "api_key", "token", "credential")
            )

        return _is_sensitive_key


def redact_arguments(arguments):
    """Return ``(sanitized, sealed)``.

    ``sanitized`` is ``arguments`` with every credential-like key's value replaced by
    REDACTED. ``sealed`` lists ``[path, value]`` for each replacement, where ``path`` holds
    the dict keys (str) and list indices (int) from the root down to that key.
    """
    is_sensitive = _sensitive_key_predicate()
    sealed = []

    def scrub(value, path):
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if is_sensitive(k):
                    out[k] = REDACTED
                    sealed.append([[*path, k], v])
                else:
                    out[k] = scrub(v, [*path, k])
            return out
        if isinstance(value, (list, tuple)):
            return [scrub(v, [*path, i]) for i, v in enumerate(value)]
        return value

    return scrub(arguments or {}, []), sealed


def sanitize_arguments(arguments):
    """Redact credential-like keys (FAC's heuristic when importable)."""
    return redact_arguments(arguments)[0]


def seal_payload(sealed):
    """The Password-field value for ``sealed``, or None when nothing was redacted.

    Raises SealError when the payload is too large to store (see SEALED_MAX_BYTES).
    """
    if not sealed:
        return None
    payload = json.dumps(sealed, default=str)
    if len(payload.encode("utf-8")) > SEALED_MAX_BYTES:
        raise SealError("the credential-like values are too large to hold for confirmation")
    return payload


def unseal_arguments(arguments, sealed):
    """Put each sealed value back into ``arguments`` (parsed from the stored copy), in place.

    Refuses rather than guessing. Every path must walk dicts by str key and lists by int
    index, and must end at a dict key whose value is still exactly REDACTED. Anything else
    means the stored copy and the seal disagree, and executing either one would write
    something nobody confirmed. Any unexpected error is raised as SealError too. That keeps
    it on confirm_action's refusal path and off a 500, whose error snapshot would print this
    frame's locals.
    """
    try:
        return _unseal(arguments, sealed)
    except SealError:
        raise
    except Exception:
        raise SealError("the hidden values do not fit the stored arguments") from None


def _unseal(arguments, sealed):
    for entry in sealed or []:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise SealError("malformed sealed entry")
        path, value = entry
        if not isinstance(path, (list, tuple)) or not path:
            raise SealError("malformed sealed path")
        container = arguments
        for step in path[:-1]:
            if isinstance(container, dict) and isinstance(step, str) and step in container:
                container = container[step]
            elif (
                isinstance(container, list)
                and isinstance(step, int)
                and not isinstance(step, bool)
                and 0 <= step < len(container)
            ):
                container = container[step]
            else:
                raise SealError("sealed path does not match the stored arguments")
        last = path[-1]
        if not isinstance(container, dict) or not isinstance(last, str) or container.get(last) != REDACTED:
            raise SealError("sealed path does not end at a redacted value")
        container[last] = value
    return arguments


def has_unrestored_redaction(arguments):
    """True if any credential-like key still holds REDACTED, i.e. the sanitizer's placeholder
    rather than a value anyone proposed. A literal "***REDACTED***" under an ordinary key is
    left alone: the sanitizer could not have put it there."""
    is_sensitive = _sensitive_key_predicate()

    def walk(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if is_sensitive(k) and v == REDACTED:
                    return True
                if walk(v):
                    return True
        elif isinstance(value, (list, tuple)):
            for v in value:
                if walk(v):
                    return True
        return False

    return walk(arguments)


def mask_secrets(value, sealed):
    """``value`` with each sealed string (MASK_MIN_LENGTH or longer) replaced by REDACTED.

    Used on what the confirmed execution returns or raises. Before the seal existed, a
    confirmed action ran with the placeholder, so its result and error could only ever echo
    the placeholder. Now it runs with the real value, and a Frappe validation message or a
    tool result that quotes it would carry it into AI Pending Action and AI Action Log, which
    are rows the redaction exists to keep it out of.
    """
    secrets = []

    def collect(v):
        if isinstance(v, str):
            if len(v) >= MASK_MIN_LENGTH:
                secrets.append(v)
        elif isinstance(v, dict):
            for item in v.values():
                collect(item)
        elif isinstance(v, (list, tuple)):
            for item in v:
                collect(item)

    for entry in sealed or []:
        if isinstance(entry, (list, tuple)) and len(entry) == 2:
            collect(entry[1])
    if not secrets:
        return value
    # Longest first, so a secret that contains another is masked whole.
    secrets.sort(key=len, reverse=True)

    def mask(v):
        if isinstance(v, str):
            for secret in secrets:
                if secret in v:
                    v = v.replace(secret, REDACTED)
            return v
        if isinstance(v, dict):
            return {k: mask(item) for k, item in v.items()}
        if isinstance(v, (list, tuple)):
            return [mask(item) for item in v]
        return v

    return mask(value)


def truncate_json(value):
    try:
        text = json.dumps(value, default=str, indent=1)
    except Exception:
        text = str(value)
    if len(text) > RESULT_MAX_BYTES:
        text = text[:RESULT_MAX_BYTES] + "\n... [truncated]"
    return text


# ------------------------------------------------------------ classification


def _gating_enabled():
    from erpnext_enhancements.feature_flags import ai_write_gating_enabled

    return ai_write_gating_enabled()


def _tool_category(tool):
    name = getattr(tool, "name", "")
    try:
        from frappe_assistant_core.core.tool_registry import get_tool_registry

        config = get_tool_registry()._get_tool_configurations().get(name) or {}
        if config.get("tool_category"):
            return config["tool_category"]
    except Exception:
        pass
    try:
        from frappe_assistant_core.utils.tool_category_detector import detect_tool_category

        return detect_tool_category(tool)
    except Exception:
        return None


def is_mutating(tool):
    name = getattr(tool, "name", "")
    if name in EXPLICIT_MUTATING or name in APP_MUTATING:
        return True
    if name in EXPLICIT_READONLY:
        return False
    category = _tool_category(tool)
    if category in ("write", "privileged"):
        return True
    if category == "read_only":
        return False
    # Unknown category on an unknown tool: fail closed — a wrongly gated read
    # is friction, a wrongly executed write is damage.
    return True


def _changes_docstatus(arguments):
    """True for a create that submits, or an update that sets docstatus.

    Neither is ever exempt. A key named `docstatus` anywhere in `data` counts, whatever its
    value: deciding which values are harmless is exactly the kind of guess an exemption must
    not make.

    This used to say the update half was "cancel". It is not a way to cancel anything: FAC
    3.0.0's update_document refuses every change to a submitted document, `docstatus`
    included, and a `docstatus` 2 update is now refused before it becomes a card
    (`_cancel_refusal`). Cancelling is `cancel_document`. The check stays because refusing an
    exemption costs nothing and FAC's rule is not ours to rely on.
    """
    args = arguments if isinstance(arguments, dict) else {}
    if args.get("submit"):
        return True
    data = args.get("data")
    return isinstance(data, dict) and "docstatus" in data


def _exempt_doctypes():
    """Doctypes whose create/update skips confirmation right now.

    A row with no ``exempt_until`` is permanent. A row with one is a window for a bulk job,
    which a human opens on the settings page and which closes by itself: it stops counting the
    moment ``exempt_until`` is not in the future. That comparison runs on every call, so a
    cached settings doc can't hold a window open. Both sides are site-local time. A window that
    can't be read counts as closed, for that row only. Failing to read the settings at all
    returns nothing exempt. Both fail closed.
    """
    try:
        settings = frappe.get_cached_doc("ERPNext Enhancements Settings")
        rows = settings.get("ai_exempt_doctypes") or []
    except Exception:
        return set()
    now = None
    exempt = set()
    for row in rows:
        until = getattr(row, "exempt_until", None)
        if until:
            try:
                if now is None:
                    now = frappe.utils.now_datetime()
                if frappe.utils.get_datetime(until) <= now:
                    continue
            except Exception:
                continue
        doctype = getattr(row, "document_type", None)
        if doctype:
            exempt.add(doctype)
    return exempt - NEVER_EXEMPT


# ------------------------------------------------------------------ logging


def insert_action_log(
    *,
    user,
    tool_name,
    arguments,
    success,
    risk=None,
    summary=None,
    result=None,
    error=None,
    error_type=None,
    pending_action=None,
    auto_approved=0,
    execution_time=None,
):
    """Append one AI Action Log row (ignore_permissions; never raises to the
    caller — a logging failure must not break the execution it records).

    A row with no ``pending_action`` from a WITHHELD_WHEN_UNQUEUED tool keeps the lengths of its
    arguments, not their text, except the KEPT_WHEN_UNQUEUED ones, and the fixed WITHHELD_SUMMARY
    (v1.560.0), and its failure to insert is logged by type only (`_log_failure_type`)."""
    withheld = not pending_action and tool_name in WITHHELD_WHEN_UNQUEUED
    try:
        args = sanitize_arguments(arguments)
        if withheld:
            # Scrubbed of the arguments as sent, not as redacted: a value redacted by its key's name is
            # still text that must not come back through the error.
            error = _withhold_text(str(error), tool_name, arguments) if error else error
            args = withhold_arguments(tool_name, args)
            summary = WITHHELD_SUMMARY
        target_doctype, target_name = _call_target(tool_name, arguments)
        log = frappe.get_doc(
            {
                "doctype": "AI Action Log",
                "user": user,
                "tool_name": tool_name,
                "integration": "frappe_assistant_core",
                "pending_action": pending_action,
                "auto_approved": 1 if auto_approved else 0,
                "risk": risk or classify_risk(tool_name),
                "summary": summary or summarize_tool_call(tool_name, args),
                "arguments": json.dumps(args, default=str, indent=1),
                "result": truncate_json(result) if result is not None else None,
                "success": 1 if success else 0,
                "error": str(error)[:2000] if error else None,
                "error_type": error_type,
                "target_doctype": target_doctype,
                "target_name": target_name,
                "timestamp": frappe.utils.now_datetime(),
                "execution_time": execution_time,
            }
        )
        log.insert(ignore_permissions=True)
        if pending_action:
            frappe.db.set_value(
                "AI Pending Action", pending_action, "action_log", log.name,
                update_modified=False,
            )
        return log.name
    except Exception as exc:
        if withheld:
            # Not frappe.log_error: its metadata would hold the MCP request, the text withheld above.
            _log_failure_type(f"AI Action Log insert failed for {tool_name}", type(exc).__name__)
            return None
        try:
            frappe.log_error(
                f"AI Action Log insert failed for {tool_name}\n{frappe.get_traceback()}",
                "AI Governance",
            )
        except Exception:
            pass
        return None


# ----------------------------------------------------------------- proposal

# FAC 3.0.0 reads an `X-AR-Session-Id` header into `frappe.local.ar_session_id` when the call
# comes from FAC Chat's cloud runtime ("AR"), which reaches this site through the very same
# `handle_mcp` endpoint as every other client -- so its tool calls land in this gate too. That
# header names the CONVERSATION. FAC's own `assistant_session_id` is no substitute: absent an
# `Mcp-Session-Id` header it is a fresh UUID per request, so on a stateless endpoint it
# identifies nothing a human could look up afterwards.
FAC_CHAT_CLIENT_ID = "fac-chat"

#: Clients for which every write is a card (v1.915.0). Claude in Google Chat
#: (``claude_chat``, which sets ``frappe.local.assistant_client_id`` to this value for the
#: length of its job) promises the person who asked that each change comes back as a card
#: they confirm in ERPNext. So for it neither exemption applies: not a per-call decider's
#: "runs at once" (step 3b, a Task moved to Working) and not the settings allowlist (step 4,
#: a Comment). This can only turn an immediate write into a card, never the reverse.
#: ``claude_chat`` cannot import this package (tests/test_optional_packages_are_imported_lazily),
#: so its own test reads this set from the source instead.
ALWAYS_CARD_CLIENTS = frozenset({"claude-chat"})


def _always_card():
    """Whether this call's client wants every write as a card. Never raises: a client id that
    cannot be read is not one of them, and the call is gated as it was before v1.915.0."""
    try:
        return _client_id() in ALWAYS_CARD_CLIENTS
    except Exception:
        return False


def _session_id():
    local = getattr(frappe, "local", None)
    return getattr(local, "ar_session_id", None) or getattr(local, "assistant_session_id", None)


def _client_id():
    local = getattr(frappe, "local", None)
    client = getattr(local, "assistant_client_id", None)
    if not client and getattr(local, "ar_session_id", None):
        return FAC_CHAT_CLIENT_ID
    return client


def _fingerprint_key():
    """The site's encryption key, for args_fingerprint's HMAC. None means the plain hash is
    used. get_encryption_key() creates the key on first use, so on a real site that only
    happens when site_config.json cannot be written."""
    try:
        from frappe.utils.password import get_encryption_key

        return get_encryption_key()
    except Exception:
        return None


def _propose(tool, arguments):
    user = frappe.session.user
    name = getattr(tool, "name", "")
    sanitized, sealed = redact_arguments(arguments)
    try:
        sealed_payload = seal_payload(sealed)
    except SealError as e:
        # Queueing it without the values would guarantee a card that cannot run as proposed.
        return _error_response(f"This action was not queued for confirmation: {e}.")
    fingerprint = args_fingerprint(user, name, arguments, key=_fingerprint_key())

    # Models retry: an identical pending proposal gets its envelope back
    # instead of a duplicate card.
    existing = frappe.db.get_value(
        "AI Pending Action",
        {
            "args_hash": fingerprint,
            "status": "Pending",
            "expires_at": (">", frappe.utils.now_datetime()),
        },
        ["name", "summary", "risk", "expires_at"],
        as_dict=True,
    )
    if existing:
        return _success_response(
            build_envelope(existing.name, existing.summary, existing.risk, existing.expires_at)
        )

    category = _tool_category(tool)
    risk = classify_risk(name, category)
    summary = summarize_tool_call(name, arguments)
    ttl_hours = frappe.utils.cint(
        frappe.db.get_single_value("ERPNext Enhancements Settings", "ai_pending_action_ttl_hours")
    ) or 1
    expires_at = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=ttl_hours)
    # The call's own doctype and name, or, for a tool in TOOL_TARGET_DOCTYPES, the doctype it writes.
    target_doctype, target_name = _call_target(name, arguments)

    action = frappe.get_doc(
        {
            "doctype": "AI Pending Action",
            "tool_name": name,
            "integration": "frappe_assistant_core",
            "summary": summary,
            "risk": risk,
            "status": "Pending",
            "requested_by": user,
            "client_id": _client_id(),
            "session_id": _session_id(),
            "arguments": json.dumps(sanitized, default=str, indent=1),
            # Password field: Frappe encrypts it into __Auth on insert and keeps only
            # asterisks in the column. The controller deletes it once the action is decided.
            "sealed_arguments": sealed_payload,
            "args_hash": fingerprint,
            "target_doctype": target_doctype,
            "target_name": target_name,
            "expires_at": expires_at,
        }
    )
    action.insert(ignore_permissions=True)
    # The proposal must survive whatever happens later in this MCP request.
    frappe.db.commit()

    _notify_requester(action)
    return _success_response(build_envelope(action.name, summary, risk, expires_at))


def _notify_requester(action):
    """The requester's Desk notification for a new card, in the card view's plain words.

    The headline comes from ``pending_action_view.notification_headline``, built from the card's
    arguments without loading any target record. It is not free of reads: a Link value's title
    is looked up as the requester (``frappe.has_permission``, then ``db.get_value``, at most
    ``MAX_TITLE_LOOKUPS``), exactly as the card form does. Frappe 16.61's bell dropdown puts a notification's ``title``
    into the page as HTML, and copies ``subject`` into an empty ``title`` (``before_insert``),
    and a card's summary is text a model wrote, so the ``title`` is set, escaped, and only
    ``subject`` stays plain. Any failure falls back to the stored summary; nothing here may stop
    a proposal.
    """
    headline = action.summary
    try:
        from erpnext_enhancements.assistant_tools.pending_action_view import notification_headline

        headline = notification_headline(action) or headline
    except Exception:
        pass
    subject = f"AI action awaiting your confirmation: {headline}"
    try:
        frappe.get_doc(
            {
                "doctype": "Notification Log",
                "subject": subject,
                "title": html.escape(subject, quote=True),
                "document_type": "AI Pending Action",
                "document_name": action.name,
                "for_user": action.requested_by,
                "type": "Alert",
            }
        ).insert(ignore_permissions=True)
        frappe.publish_realtime(
            "ai_pending_action", {"name": action.name, "summary": action.summary},
            user=action.requested_by,
        )
    except Exception:
        pass


def _success_response(envelope):
    # _safe_execute's response shape; result is a JSON string so the JSON-RPC
    # handler's str() coercion emits clean JSON rather than a Python repr.
    return {
        "success": True,
        "result": json.dumps(envelope, indent=2),
        "execution_time": 0.0,
    }


def _error_response(message, error_type="AIGateError"):
    return {
        "success": False,
        "error": message,
        "error_type": error_type,
        "execution_time": 0.0,
    }


# ------------------------------------------------------- queue-time validation
#
# A card spends a human's attention, so it must not be spent on a write that cannot run. On
# 2026-09-24 an assistant queued 21 `update_document` cards, each setting a Task's status to
# "Cancelled". This site's option is "Canceled". The operations manager confirmed all 21 in one batch and every
# one failed on execution with Frappe's own `Status cannot be "Cancelled"` error, so the
# confirmations were wasted and the cards had to be queued again (v1.533.0).
#
# The check reads DocType metadata and the proposed values, and nothing else. Running the
# real validation would run controller hooks, and those send email, enqueue jobs and write
# rows for a write nobody has confirmed. That rules out `doc.validate()` and FAC's own
# `create_document(validate_only=True)`, which calls `run_method("validate")`. FAC's
# validate_only would not even catch this case: Frappe checks Select values in
# `_validate_selects`, which runs inside `_validate()` during insert/save, not in the
# controller's `validate`.
#
# It checks Select values only, and deliberately not Link targets. A Link check would refuse
# a legitimate sequence of cards, "create Item Group X" then "move these Items into X",
# because X exists only once the first card is confirmed. Select options change only through
# a schema write (a Property Setter or Custom Field), which ordinary cards don't make. A model
# that queues "add this option" has to wait for that confirmation before it can use the new
# option, and the refusal it gets in the meantime tells it so.
#
# Where it can't be sure, it errs toward the card:
# - a Select with `fetch_from` (and no `fetch_if_empty`) is skipped, because Frappe overwrites
#   it from the linked record before it validates;
# - if the check itself raises, the write is queued exactly as before and the failure goes to
#   the Error Log.
# The check may refuse a write, but it must never be the reason a legitimate one is lost. Two
# calls are refused whatever their values, because neither could ever run:
# - a DocType that does not exist. The card's own Link to DocType fails, so it gets a plain
#   refusal instead of an internal error;
# - an `update_document` that cancels (`docstatus` 2), since v1.545.0 (`_cancel_refusal`).
#   FAC 3.0.0's update_document refuses every change to a submitted document, `docstatus`
#   included, so this card could only fail, and did: MAT-MR-2026-00014 on 2026-09-25, approved
#   and then "Cannot modify submitted document". The refusal names `cancel_document`. The Select
#   check itself still skips a cancel, because Frappe skips `_validate()` on one.

#: Tools whose arguments are {doctype, data, ...} with `data` written onto the document.
PRECHECKED_TOOLS = frozenset({"create_document", "update_document"})

#: Since v1.809.0 a new Item starts with Maintain Stock ticked. A person at the form sees the
#: box; an assistant's create_document does not, so a labor line or a fee created without the
#: field would quietly become a stock item, and that can't be undone from the form once the
#: item is used. So a create of an Item must say `is_stock_item` on purpose, either way. This
#: is refused before a card is made, with what to send, like a bad Select value.
ITEM_STOCK_CHOICE = (
    "Item: say whether it keeps stock. Add \"is_stock_item\": 1 for a part or material that sits "
    "on a shelf, or \"is_stock_item\": 0 for labor, a fee, freight, rent or any other service "
    "(and for a fixed asset). New items default to keeping stock, so leaving it out would make "
    "a service a stock item."
)

#: Whole options strings that `Meta.get_select_fields()` skips (frappe v16 meta.py).
_PLACEHOLDER_SELECT_OPTIONS = frozenset({"[Select]", "Loading..."})

#: frappe.model.table_fields
_TABLE_FIELDTYPES = frozenset({"Table", "Table MultiSelect"})

#: A refusal lists at most this many problems. Each repeats the field's whole options list,
#: so a call with many bad child rows would otherwise send back rows x options of text.
MAX_REPORTED_PROBLEMS = 5


class _UnknownDoctype(Exception):
    def __init__(self, doctype):
        super().__init__(doctype)
        self.doctype = doctype


def _select_problems(meta, values, where, is_sensitive):
    """Frappe v16 ``BaseDocument._validate_selects``, applied to the proposed values only.

    Uses Frappe's own comparison. It skips ``naming_series`` and falsy values, compares the
    stripped value with the options split on newlines, and does not strip the options. Its
    "only empty options" guard is ``if not filter(None, options)``, which never fires on
    Python 3 (a filter object is always truthy), so a field whose options are only blank lines
    refuses any non-empty value. This does the same.

    Known gaps, accepted because closing them means running hooks. Frappe runs the
    controller's `validate` before `_validate()`, so a controller that rewrites an off-options
    value into a valid one gets past Frappe but not past this check. Only a value that is not
    an option at all is refused, and the refusal lists the valid options, so the model can send
    one of them. `fetch_from` Selects are skipped (see above), which errs toward a card.

    A value under a credential-like field name is shown as REDACTED, as in the card's own
    arguments, because this message is returned to the model and stored in AI Action Log.
    """
    problems = []
    for df in getattr(meta, "fields", None) or []:
        if getattr(df, "fieldtype", None) != "Select":
            continue
        fieldname = getattr(df, "fieldname", None)
        options_text = getattr(df, "options", None)
        if (
            not fieldname
            or fieldname == "naming_series"
            or fieldname not in values
            or not options_text
            or options_text in _PLACEHOLDER_SELECT_OPTIONS
            or (getattr(df, "fetch_from", None) and not getattr(df, "fetch_if_empty", 0))
        ):
            continue
        raw = values.get(fieldname)
        if not raw:
            continue
        value = str(raw).strip()
        options = options_text.split("\n")
        if value not in options:
            label = getattr(df, "label", None) or fieldname
            shown = REDACTED if is_sensitive(fieldname) else value
            allowed = '", "'.join(options)
            problems.append(f'{where}{label} cannot be "{shown}". It should be one of "{allowed}".')
    return problems


def _meta(get_meta, doctype):
    try:
        return get_meta(doctype)
    except Exception as e:
        does_not_exist = getattr(frappe, "DoesNotExistError", None)
        if isinstance(does_not_exist, type) and isinstance(e, does_not_exist):
            raise _UnknownDoctype(doctype) from None
        raise


def _precheck_problems(arguments, get_meta, tool_name="update_document"):
    """Every Select value in a create/update's ``data`` that Frappe would refuse on save.

    Covers the document's own fields and each child-table row, since FAC appends or patches
    those rows before saving. A row is skipped only where FAC really removes it without
    validating it: an ``update_document`` row with ``_delete`` and a ``name``. Shapes it does
    not recognise yield no problems, so they are queued as before. Raises ``_UnknownDoctype``
    for a DocType that does not exist.
    """
    args = arguments if isinstance(arguments, dict) else {}
    doctype = args.get("doctype")
    data = args.get("data")
    if not isinstance(doctype, str) or not doctype or not isinstance(data, dict):
        return []
    if tool_name == "update_document" and str(data.get("docstatus")).strip() == "2":
        return []  # a cancel: Frappe skips _validate(), so it skips the Select check too
    is_sensitive = _sensitive_key_predicate()
    meta = _meta(get_meta, doctype)
    problems = _select_problems(meta, data, f"{doctype} ", is_sensitive)
    if tool_name == "create_document" and doctype == "Item" and "is_stock_item" not in data:
        problems.append(ITEM_STOCK_CHOICE)
    for df in getattr(meta, "fields", None) or []:
        if getattr(df, "fieldtype", None) not in _TABLE_FIELDTYPES:
            continue
        fieldname = getattr(df, "fieldname", None)
        rows = data.get(fieldname)
        child_doctype = getattr(df, "options", None)
        if not isinstance(rows, list) or not child_doctype:
            continue
        child_meta = None
        label = getattr(df, "label", None) or fieldname
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            if tool_name == "update_document" and row.get("_delete") and row.get("name"):
                continue
            if child_meta is None:
                child_meta = _meta(get_meta, child_doctype)
            problems.extend(
                _select_problems(child_meta, row, f"{label} row {index}: ", is_sensitive)
            )
    return problems


def _is_cancel(value):
    """True for a `docstatus` value that means cancelled: 2, "2", 2.0 or " 2 "."""
    try:
        return float(str(value).strip()) == 2
    except (TypeError, ValueError):
        return False


def _cancel_refusal(tool_name, arguments):
    """The refusal for an ``update_document`` that tries to cancel, or None.

    Only ``update_document``: a create has nothing to cancel, and ``cancel_document`` is the
    supported path this message points to.
    """
    if tool_name != "update_document":
        return None
    args = arguments if isinstance(arguments, dict) else {}
    data = args.get("data")
    if not isinstance(data, dict) or not _is_cancel(data.get("docstatus")):
        return None
    doctype = args.get("doctype") or "the document"
    name = args.get("name") or ""
    return (
        f"update_document cannot cancel {doctype} {name}".rstrip()
        + ": Frappe Assistant Core refuses every change to a submitted document, docstatus "
        "included, so this card could only fail after someone approved it. Nothing was queued "
        "for confirmation: call cancel_document with the same doctype and name instead."
    )


def _app_precheck_refusal(tool, name, arguments):
    """The refusal for an APP_PRECHECKED_TOOLS call whose tool says it cannot run, or None.

    The tool's own ``precheck(arguments)`` returns its problems as short clauses (for the drafting
    tool, ``knowledge_base/ai_draft.precheck`` for the session user). None of them quotes the
    proposal's text. If the precheck raises, the card is queued as before and the failure is logged by
    type only, because the tool runs the same check again when the card is confirmed.
    """
    precheck = getattr(tool, "precheck", None)
    if not callable(precheck):
        return None
    failed = None
    try:
        problems = precheck(arguments)
    except Exception as exc:
        failed = type(exc).__name__
        problems = None
    if failed:
        _log_failure_type(
            f"AI gate pre-check failed for {name}",
            f"precheck raised {failed}; the card was queued anyway, and the tool checks again when it runs",
        )
        return None
    problems = [str(problem).strip().rstrip(".") for problem in (problems or ()) if str(problem).strip()]
    if not problems:
        return None
    return (
        "Not queued: "
        + "; ".join(problems)
        + f". Nothing was queued for confirmation: correct it and call {name} again."
    )


def _precheck_refusal(tool, arguments):
    """The refusal to return instead of a card, or None to queue the write as before."""
    name = getattr(tool, "name", "")
    # Before PRECHECKED_TOOLS' early return: an app tool's own precheck (v1.560.0).
    if name in APP_PRECHECKED_TOOLS:
        return _app_precheck_refusal(tool, name, arguments)
    if name not in PRECHECKED_TOOLS:
        return None
    # Pure and total, so it needs no guard: the Select check below is the part that can raise.
    cancel = _cancel_refusal(name, arguments)
    if cancel:
        return cancel
    try:
        problems = _precheck_problems(arguments, frappe.get_meta, name)
    except _UnknownDoctype as e:
        return (
            f'DocType "{e.doctype}" does not exist. Nothing was queued for confirmation: check '
            f"the name with get_doctype_info and call {name} again."
        )
    except Exception:
        try:
            frappe.log_error(
                f"AI gate pre-check failed for {name}; the write was queued for confirmation "
                f"anyway\n{frappe.get_traceback()}",
                "AI Governance",
            )
        except Exception:
            pass
        return None
    if not problems:
        return None
    shown = problems[:MAX_REPORTED_PROBLEMS]
    if len(problems) > MAX_REPORTED_PROBLEMS:
        shown.append(f"...and {len(problems) - MAX_REPORTED_PROBLEMS} more like these.")
    return (
        " ".join(shown)
        + f" Nothing was queued for confirmation: correct the value and call {name} again."
    )


# --------------------------------------------------------------- the wrapper


def _gated_execute(tool, original, arguments):
    # 0) Denylisted doctypes are refused outright, and this branch is first for a reason.
    #    Everything below it can be switched off -- the confirm-flow bypass by a flag, the
    #    rest by `ai_write_gating_enabled`. A refusal reachable only while a settings checkbox
    #    is ticked is not an invariant, and this one is: no role, no flag and no confirmation
    #    makes one person's private assistant context, or an unapproved knowledge-base draft,
    #    readable through a generic tool.
    denied = denylist_hit(getattr(tool, "name", ""), arguments)
    #    A file-reading tool names a File, not a doctype: look up what it is attached to
    #    (DENYLIST_FILE_ARGUMENTS). A lookup that fails refuses; a denylist that cannot check
    #    must not read.
    unchecked = False
    if not denied:
        try:
            denied = denylisted_file_hit(getattr(tool, "name", ""), arguments, _file_attachments)
        except Exception:
            unchecked = True
    if denied or unchecked:
        message = _denylist_refusal_message(denied) if denied else _FILE_UNCHECKED_MESSAGE
        # Evidence, not silence. An attempt to reach a denylisted doctype through a generic
        # tool is exactly the event an operator wants to find later, and AI Action Log is
        # already append-only and already purged on a schedule.
        insert_action_log(
            user=getattr(getattr(frappe, "session", None), "user", None),
            tool_name=getattr(tool, "name", ""),
            arguments=arguments,
            success=False,
            risk="High",
            summary=(
                f"Refused a generic-tool call on a denylisted doctype ({denied})."
                if denied
                else "Refused a file read whose attachment could not be checked against the denylist."
            ),
            error=message,
            error_type="AIGateError",
        )
        return _error_response(message)

    # 1) Confirm-flow re-execution: run for real (gating_api logs the outcome).
    if getattr(frappe.flags, "ai_gate_bypass", False):
        return original(tool, arguments)

    # 2) Gating off → byte-identical behaviour.
    try:
        enabled = _gating_enabled()
    except Exception:
        # Settings unreadable: fail closed for mutations, open for reads.
        if is_mutating(tool):
            return _error_response(
                "AI write gating could not evaluate its settings; the mutation was blocked."
            )
        return original(tool, arguments)
    if not enabled:
        return original(tool, arguments)

    # 3) Reads pass through untouched.
    if not is_mutating(tool):
        return original(tool, arguments)

    # 3b) Per-call gating (ADR 0014). Only the DECIDER runs inside the guard.
    #
    # Getting this nesting wrong is a double-execution bug rather than a missed
    # confirmation: if `original(...)` or the logging below sat inside the same
    # try/except, a failure AFTER the write had already happened would be
    # swallowed and fall through to the Pending Action path — offering a human a
    # card for an action that had already run, which executes it a second time on
    # confirm. So the guard covers the decision and nothing else, and the
    # execution path below can only be reached by a decider that returned cleanly.
    name = getattr(tool, "name", "")
    decider = PER_CALL_GATED.get(name)
    #    A client in ALWAYS_CARD_CLIENTS skips this step and step 4: each of its writes is a card.
    always_card = _always_card()
    if decider is not None and not always_card:
        try:
            needs_confirmation = bool(decider(arguments))
        except Exception:
            # Fail closed: an undecidable call is one a human should see.
            needs_confirmation = True
        if not needs_confirmation:
            response = original(tool, arguments)
            # Evidence, not silence: this is the only record that a write ran
            # without a human seeing it. insert_action_log never raises to its
            # caller by contract, which is what keeps this off the path above.
            as_dict = response if isinstance(response, dict) else {}
            insert_action_log(
                user=frappe.session.user,
                tool_name=name,
                arguments=arguments,
                success=bool(as_dict.get("success")) if as_dict else True,
                result=as_dict.get("result", response if not as_dict else None),
                error=as_dict.get("error"),
                error_type=as_dict.get("error_type"),
                auto_approved=1,
                execution_time=as_dict.get("execution_time"),
            )
            return response

    try:
        # 4) Allowlisted plain create/update: execute, but log with provenance. Not a submit or
        #    cancel dressed as one: FAC's create_document submits when `submit` is true, and its
        #    update_document sets `docstatus` from `data`. An exemption, and above all a bulk
        #    window on a submittable doctype, must not carry either past a human.
        name = getattr(tool, "name", "")
        if (
            not always_card
            and name in EXEMPTABLE_TOOLS
            and (arguments or {}).get("doctype") in _exempt_doctypes()
            and not _changes_docstatus(arguments)
        ):
            response = original(tool, arguments)
            insert_action_log(
                user=frappe.session.user,
                tool_name=name,
                arguments=arguments,
                success=bool(response.get("success")),
                result=response.get("result"),
                error=response.get("error"),
                error_type=response.get("error_type"),
                auto_approved=1,
                execution_time=response.get("execution_time"),
            )
            return response

        # 5) A write that cannot run (an off-options Select value, or a DocType that does not
        #    exist) gets its error now instead of a card (v1.533.0, see "queue-time
        #    validation" above). Recorded in AI Action Log, like the denylist refusal, because a
        #    model proposing values that do not exist is worth seeing. _precheck_refusal never
        #    raises: a failing check queues the card.
        #    Since v1.560.0 also an app tool's own precheck (APP_PRECHECKED_TOOLS), worded "Not
        #    queued" rather than "invalid value"; for the drafting tool insert_action_log then keeps the
        #    lengths of the text, not the text, and the fixed WITHHELD_SUMMARY.
        refusal = _precheck_refusal(tool, arguments)
        if refusal:
            label = "Not queued" if name in APP_PRECHECKED_TOOLS else "Not queued, invalid value"
            insert_action_log(
                user=frappe.session.user,
                tool_name=name,
                arguments=arguments,
                success=False,
                summary=f"{label}: {summarize_tool_call(name, arguments)}",
                error=refusal,
                error_type="AIGateValidationError",
            )
            return _error_response(refusal, error_type="AIGateValidationError")

        # 6/7) Propose + envelope.
        return _propose(tool, arguments)
    except Exception as exc:
        # Fail closed: any gate failure on a mutating tool blocks execution.
        if getattr(tool, "name", "") in WITHHELD_WHEN_UNQUEUED:
            # Type only, never frappe.log_error: its metadata would hold the MCP request, and so the
            # text WITHHELD_WHEN_UNQUEUED keeps out of every other log (v1.560.0).
            _log_failure_type(f"AI gate failure for {getattr(tool, 'name', '?')}", type(exc).__name__)
            return _error_response(
                "The AI write gate hit an internal error; the mutation was blocked. "
                "An administrator can find details in the Error Log."
            )
        try:
            frappe.log_error(
                f"AI gate failure for {getattr(tool, 'name', '?')}\n{frappe.get_traceback()}",
                "AI Governance",
            )
        except Exception:
            pass
        return _error_response(
            "The AI write gate hit an internal error; the mutation was blocked. "
            "An administrator can find details in the Error Log."
        )


def apply_gate():
    """Wrap ``BaseTool._safe_execute`` once per process. Idempotent and
    self-guarding (model: ``monkeypatches.apply``): inert when FAC is absent
    or stubbed (no ``_safe_execute`` attribute — the bench-free test stubs),
    loud in the Error Log when a real FAC build renamed the seam."""
    try:
        from frappe_assistant_core.core.base_tool import BaseTool
    except Exception:
        return  # FAC not installed — hook strings are inert, so is the gate.

    original = getattr(BaseTool, "_safe_execute", None)
    if original is None:
        # Either the schema-test stub (fine) or a FAC upgrade renamed the
        # seam (NOT fine — writes would silently un-gate). Log loudly when a
        # real frappe is around to log to.
        try:
            frappe.log_error(
                title="AI Governance",
                message="BaseTool._safe_execute is missing — the AI write gate could not "
                "attach. If frappe_assistant_core was upgraded, re-point the gate "
                "(erpnext_enhancements/assistant_tools/_gate.py).",
            )
        except Exception:
            pass
        return

    if getattr(original, GATE_MARKER, False):
        return  # already applied in this process

    @functools.wraps(original)
    def gated_safe_execute(self, arguments):
        return _gated_execute(self, original, arguments)

    setattr(gated_safe_execute, GATE_MARKER, True)
    BaseTool._safe_execute = gated_safe_execute
    _wrap_log_execution(BaseTool)


def _wrap_log_execution(BaseTool):
    """Keep sealed values out of FAC's own Assistant Audit Log row for a confirmed call.

    A confirmed call runs FAC's real ``_safe_execute`` with the restored values, and
    ``log_execution`` writes the Assistant Audit Log row. That row is committed together with
    the confirmed write. FAC's argument sanitizer only looks at top-level keys, so the nested
    ``data.<field>`` of every create/update would be stored in plaintext. Its output sanitizer
    redacts by key name, never by value, so an echoed value would be stored too.

    While ``gating_api.confirm_action`` holds ``frappe.flags.ai_gate_sealed``, this wrapper gives
    FAC the recursively redacted arguments and masks the sealed strings from everything else it
    logs: result, error, traceback. Class-level and keyed on a request-local flag, so a
    concurrent call in another thread is untouched. On a failed call FAC's row, and the Error
    Log it writes, go with the rollback in confirm_action.
    """
    original_log = getattr(BaseTool, "log_execution", None)
    if original_log is None or getattr(original_log, GATE_MARKER, False):
        return

    @functools.wraps(original_log)
    def masked_log_execution(self, arguments, result, *args, **kwargs):
        # Named to match Frappe's traceback blocklist ("secret"), like confirm_action's locals.
        sealed_secrets = getattr(getattr(frappe, "flags", None), "ai_gate_sealed", None)
        if sealed_secrets:
            arguments = mask_secrets(sanitize_arguments(arguments), sealed_secrets)
            result = mask_secrets(result, sealed_secrets)
            args = tuple(mask_secrets(list(args), sealed_secrets))
            kwargs = mask_secrets(kwargs, sealed_secrets)
        return original_log(self, arguments, result, *args, **kwargs)

    setattr(masked_log_execution, GATE_MARKER, True)
    BaseTool.log_execution = masked_log_execution
