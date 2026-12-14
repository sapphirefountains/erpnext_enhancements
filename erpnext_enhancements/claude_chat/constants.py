# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Names the Claude Chat module shares between its parts. Nothing here reads the database."""

#: The one address Google Chat sends events to. The auth hook acts on this exact path and no other.
EVENT_METHOD = "erpnext_enhancements.claude_chat.events.receive"
EVENT_PATH = "/api/method/" + EVENT_METHOD

#: The confirm button on the account-link page posts here.
LINK_CONFIRM_METHOD = "erpnext_enhancements.claude_chat.link.confirm"

#: The account-link page (``www/claude-chat-link.html``).
LINK_ROUTE = "/claude-chat-link"

#: The account a verified Chat event runs as until the background job switches to the person who
#: asked. A Website User with no roles, created by ``gateway.ensure``.
#: It has no password and no API key, so nothing but the auth hook can sign it in.
#: ``.test`` is reserved by RFC 2606 and never resolves, so no mail can reach it. Never ``.invalid``:
#: frappe 16.63 refuses that domain for every user but Administrator and Guest, and skips the check
#: under ``frappe.in_test``, so only a real site finds out (tests/test_claude_chat.py guards it).
GATEWAY_USER = "claude-chat-gateway@erpnext-enhancements.test"

#: The address v1.898.0 created the gateway at, which frappe 16.63 refuses. Read only by
#: ``gateway.retire_old_address`` (the move patch) and ``gateway.ensure``, which carries its off switch
#: over. Never signed in: the auth hook accepts exactly :data:`GATEWAY_USER`.
RETIRED_GATEWAY_USER = "claude-chat-gateway@erpnext-enhancements.invalid"

#: Who signs Chat's events, by the audience the Chat API configuration names.
#: "Project number": a JWT that chat@system.gserviceaccount.com signs itself, audience the project
#: number. The only choice for a classic Chat app (one not built as a Google Workspace add-on).
#: "HTTP endpoint URL": a Google OIDC ID token, issuer accounts.google.com, audience the URL, and an
#: ``email`` claim that must name this project's add-on service agent (``ADDON_AGENT``). A URL-audience
#: token whose email is Chat's own account is refused, never accepted: that email is the same for every
#: Google Cloud project, and the audience is a URL any project's Chat app can be pointed at, so nothing
#: in such a token says the event came from this site's project. ``google_token.expectation`` holds the
#: rule and ``tests/test_claude_chat.py`` pins it.
AUDIENCE_URL = "HTTP endpoint URL"
AUDIENCE_PROJECT = "Project number"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
CHAT_ISSUER = "chat@system.gserviceaccount.com"
ADDON_AGENT = "service-{project_number}@gcp-sa-gsuiteaddons.iam.gserviceaccount.com"
OAUTH_CERTS_URL = "https://www.googleapis.com/oauth2/v1/certs"
CHAT_CERTS_URL = "https://www.googleapis.com/service_accounts/v1/metadata/x509/" + CHAT_ISSUER
CLOCK_SKEW_SECONDS = 30

#: Posting as the Chat app (app authentication).
CHAT_API = "https://chat.googleapis.com/v1/"
CHAT_BOT_SCOPE = "https://www.googleapis.com/auth/chat.bot"
#: Reading whether a named space is private. Google fills in a space's ``accessSettings`` only for this
#: scope (``spaces.get``: "only populated when using the chat.app.spaces scope"), never for ``chat.bot``.
#: It is app authentication **with administrator approval**: a Google Workspace admin must install the
#: app for the organization before Google answers a call made with it (README, setup step 11). There is
#: no read-only variant that ``spaces.get`` accepts. Used for that one read, never to post.
CHAT_APP_SPACES_SCOPE = "https://www.googleapis.com/auth/chat.app.spaces"
#: ``ChatAPIError.status`` when the ``chat.app.spaces`` read fails before it reaches Google: no service
#: account key is stored (the scope has no keyless way here), or Google issued no token for the scope.
NO_SERVICE_KEY = "no key"
SPACES_TOKEN_REFUSED = "no token"
METADATA_TOKEN_URL = (
	"http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)
#: Chat allows one write a second in a space; the live checklist waits this long between edits.
SECONDS_BETWEEN_EDITS = 1.2
#: Chat refuses a message over 4,096 characters; answers are split below that.
MESSAGE_LIMIT = 3900

#: A request still Queued after this many minutes, with no job waiting for it, was cut off (a deploy
#: flushes the queue and restarts the workers), and the sweep tells the person to ask again.
STUCK_AFTER_MINUTES = 10

#: The background job, on the ``long`` queue. In the repository's process units
#: (``infra/configs/systemd``) that queue has workers of its own, ``background_workers`` of them (1 when
#: unset), apart from the short and default ones; the development Procfile ran one worker for every
#: queue. Either way an answer holds a worker for as long as it runs, and the jobs behind it wait.
#: Hence the limits below: one question in flight per person, an hourly cap per person (Claude Chat
#: Settings), and a wall-clock budget for the whole answer that the job timeout sits above.
JOB_METHOD = "erpnext_enhancements.claude_chat.agent.run"
JOB_QUEUE = "long"
#: RQ kills the job after this. Above ANSWER_SECONDS, with room for slow tools and posting the answer.
JOB_TIMEOUT_SECONDS = 600
#: The tool loop stops starting new Claude calls after this long and answers with what it has.
ANSWER_SECONDS = 360
#: One Claude call may take at most this long, and never longer than what is left of ANSWER_SECONDS.
#: The client retries once, so the worst case is ANSWER_SECONDS + CALL_TIMEOUT_SECONDS (450 s) of
#: Claude calls, under JOB_TIMEOUT_SECONDS. A tool's own run time is not bounded here: the job timeout
#: is the backstop for a slow one.
CALL_TIMEOUT_SECONDS = 90
#: With less than this left, Claude is told to answer now with what it found.
WRAP_UP_SECONDS = 120
#: With less than this left, no further call is started.
MIN_CALL_SECONDS = 20

#: Defaults for Claude Chat Settings fields left blank (or 0). A blank on a Single is the normal state
#: on a site that has never saved the page, so the code, not the JSON default, is what applies.
DEFAULT_TOOL_ROUNDS = 8
DEFAULT_QUESTIONS_PER_HOUR = 20
DEFAULT_RETENTION_DAYS = 90
#: A link button works for this long.
LINK_TOKEN_MINUTES = 30
#: Earlier answers in the same conversation that go back to Claude as context.
HISTORY_TURNS = 6
#: A question longer than this is cut, and Claude is told so.
QUESTION_LIMIT = 8000
#: A tool result longer than this is cut before it goes to Claude.
TOOL_RESULT_LIMIT = 30000

DEFAULT_MODEL = "claude-opus-5-5"
#: US dollars per million tokens, for the cost column only. Opus 5.5 and Sonnet 5.5 list prices on
#: 2026-12-09: input, output, cache read, cache write (5 minutes).
PRICES = {
	"claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
	"claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
}

#: The read-only tools Claude may call, by name. Each is still offered only when Frappe Assistant Core
#: gives the person access to it, runs as that person, and can be switched off in Claude Chat Settings'
#: tool table. tests/test_claude_chat.py holds this list apart from every tool the AI write gate counts
#: as a write. Left out on purpose:
#: * run_database_query: SQL never consults DocPerm.
#: * Read-only tools that spend money or queue work, which a chat question should not do unasked:
#:   generate_report (can queue a Prepared Report), supplier_search and item_naming_suggest (Gemini
#:   calls), crew_day_route and crew_schedule_suggestions (Google Routes calls).
#:   crew_who_is_free stays: it prices drives without calling Google.
READ_TOOLS = (
	# Frappe Assistant Core's own
	"fetch",
	"get_doctype_info",
	"get_document",
	"list_documents",
	"report_list",
	"report_requirements",
	"search",
	"search_documents",
	# this app's assistant_tools
	"check_ai_pending_action",
	"check_design_review_bundle",
	"closed_won_handoff_status",
	"contract_signing_status",
	"control_panel_status",
	"crew_conflicts",
	"crew_who_is_free",
	"document_intake_queue",
	"fetch_knowledge_article",
	"fetch_knowledge_source",
	"item_naming_check",
	"kpi_dashboard_status",
	"list_company_knowledge",
	"maintenance_contract_status",
	"maintenance_day_board",
	"maintenance_site_briefing",
	"maintenance_visit_history",
	"party_naming_check",
	"project_pickup_route",
	"project_procurement_status",
	"project_status_overview",
	"quickbooks_sync_status",
	"rental_availability",
	"rental_board",
	"search_company_knowledge",
	"stripe_payment_status",
	"training_compliance_status",
	"training_course_catalog",
	"training_learner_record",
	"water_calc",
	"water_design_status",
	"workforce_time_status",
)

#: The tools that change something. One is offered only while it is ticked in Claude Chat Settings' tool
#: table, AI write gating is on in ERPNext Enhancements Settings, and the gate is attached to Frappe
#: Assistant Core's tool class in this process (``agent.writes_ready``). Every call then becomes an AI
#: Pending Action card the asker confirms in the Desk, a Comment or a ToDo included: the gate's
#: ``ALWAYS_CARD_CLIENTS`` holds this app's ``CLIENT_ID``, so neither the writes it exempts for the MCP
#: server nor its per-call shortcuts (a Task status move) run at once from Chat. tests/test_claude_chat.py
#: holds every name here to one the gate counts as a write, so none of them can run without the gate's say.
WRITE_TOOLS = (
	"create_document",
	"create_followup_task",
	"update_document",
)

#: How the job marks the cards it creates (``AI Pending Action.client_id``), so the card's outcome can be
#: posted back in Chat (``changes.on_action_update``). The card's ``session_id`` is the request's name.
CLIENT_ID = "claude-chat"
#: The attribute the AI write gate sets on the ``_safe_execute`` it installs. A copy, because nothing in
#: this module may name the gate's package (the FAC-optional invariant); tests/test_claude_chat.py holds
#: the two equal.
GATE_MARKER = "_ee_ai_gate"
FAC_BASE_TOOL_MODULE = "frappe_assistant_core.core.base_tool"
#: A card's statuses that end it, and get a note in Chat.
DONE_STATUSES = ("Executed", "Failed", "Cancelled", "Expired")
NOTE_JOB_METHOD = "erpnext_enhancements.claude_chat.changes.post_note"

#: Where an answer went (``Claude Chat Request.visibility``).
IN_DIRECT_MESSAGE = "Direct message"
IN_THREAD = "Thread"
PRIVATELY = "Private"

#: Tools whose results describe ERPNext itself (fields, reports) or a calculation, never a record, so
#: they put nothing in front of a space that its members could not see. ``room.records_from_call``.
NO_RECORD_TOOLS = frozenset({"get_doctype_info", "report_list", "report_requirements", "water_calc"})
#: A space with more people than this, or an answer that drew on more records, is answered privately:
#: the room rule checks every person against every record, and past these the check costs more than it
#: is worth.
MAX_ROOM_MEMBERS = 100
MAX_ROOM_RECORDS = 60
#: Seconds the room rule may spend deciding who may read an answer; past them the answer goes privately,
#: so a slow check can never keep the answer from being posted before the job's timeout.
ROOM_CHECK_SECONDS = 60

#: Accounts that may never be linked to a Chat identity.
NEVER_LINKED = frozenset({"", "Guest", "Administrator", GATEWAY_USER, RETIRED_GATEWAY_USER})
