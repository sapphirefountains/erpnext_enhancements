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
#: asked. A Website User with no roles, created by ``patches/create_claude_chat_gateway_user.py``.
#: It has no password and no API key, so nothing but the auth hook can sign it in.
GATEWAY_USER = "claude-chat-gateway@erpnext-enhancements.invalid"

#: Who signs Chat's events, by the audience the Chat API configuration names.
#: "HTTP endpoint URL": a Google OIDC ID token, issuer accounts.google.com, audience the URL, and an
#: ``email`` claim naming Chat (a classic Chat app) or the project's add-on service agent.
#: "Project number": a JWT that chat@system.gserviceaccount.com signs itself, audience the number.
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
METADATA_TOKEN_URL = (
	"http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)
#: Chat allows one write a second in a space; the live checklist waits this long between edits.
SECONDS_BETWEEN_EDITS = 1.2
#: Chat refuses a message over 4,096 characters; answers are split below that.
MESSAGE_LIMIT = 3900

#: A request still Queued or Running after this many minutes was cut off (a deploy flushes the
#: queue and restarts the workers), and the sweep tells the person to ask again.
STUCK_AFTER_MINUTES = 10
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

#: The tools Claude may call in this first version: read-only ones, by name. Each is still offered
#: only when Frappe Assistant Core gives the person access to it, and runs as that person. No tool
#: that writes is here, so nothing reaches the AI write gate yet; tests/test_claude_chat.py holds this
#: list apart from every tool the gate counts as a write. run_database_query is left out on purpose:
#: SQL never consults DocPerm.
READ_TOOLS = (
	# Frappe Assistant Core's own
	"fetch",
	"generate_report",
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
	"crew_day_route",
	"crew_schedule_suggestions",
	"crew_who_is_free",
	"document_intake_queue",
	"fetch_knowledge_article",
	"fetch_knowledge_source",
	"item_naming_check",
	"item_naming_suggest",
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
	"supplier_search",
	"training_compliance_status",
	"training_course_catalog",
	"training_learner_record",
	"water_calc",
	"water_design_status",
	"workforce_time_status",
)

#: Accounts that may never be linked to a Chat identity.
NEVER_LINKED = frozenset({"", "Guest", "Administrator", GATEWAY_USER})
