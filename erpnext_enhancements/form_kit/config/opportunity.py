"""The guided flow for an Opportunity: how its form is walked one step at a time.

The layout itself is frozen (docs/opportunity-field-guide.md, 2026-06-09) and every field the
form shows stays in the flow (owner, 2026-10-13: "keep showing everything"). So this file never
hides anything the form shows. It only says which of the form's sections go together, in what
order, what each step is called and the one sentence that introduces it, which steps apply to
which value streams, and what step 1 needs before the record can exist. It changes by PR, like
the layout.

**Not the default for now (v1.904.0, 2026-12-11).** The business owner wants the standard
ERPNext Opportunity form back as where an Opportunity opens, existing and New, until the guided
interface covers the rest of the system. So ``open_by_default`` is False, as Item's has been since
P8.1: a record opens in the form, a New is the Desk's own New (``frappe.new_doc``), and the
Opportunity Board opens a deal, and its "+" a new one, the same way. The guided page stays, reached on purpose: the
form's *Guided* button, the guided page's start screen, ``/desk/guided-entry/Opportunity/new``.
It is a business decision, not a judgement on the flow: to put the guided page back as where
Opportunity opens, delete the ``open_by_default`` line below; nothing else changes.

Section keys are the Section Break fieldnames. ``_top`` is the run of fields before the first
Section Break (on Opportunity, the whole top of the Details tab), and a Tab Break whose first
field is not a Section Break opens a section keyed by the tab's own fieldname
(``custom_schedule``, ``custom_process_tab``).
"""

#: The per-stream rule ``toggle_value_stream_fields`` applies on the form
#: (public/js/crm_enhancements/opportunity_migrated_scripts.js): each Value Stream row shows
#: its sections. A step that ``applies`` to a stream is offered only while that stream is chosen.
STREAMS_FIELD = "custom_value_stream"
STREAM_ROW_FIELD = "value_stream"


def _stream(name):
	return {"field": STREAMS_FIELD, "row_field": STREAM_ROW_FIELD, "in": [name]}


#: The Customer Requests table for each stream that has one, and the text column a row's
#: request is written in. Products and Delivery have no requests table, so they never count.
REQUEST_TABLES = {
	"Design": ["custom_design_customer_requests", "design_customer_requests"],
	"Build": ["custom_build_customer_requests", "build_customer_requests"],
	"Service": ["custom_service_customer_requests", "service_customer_requests"],
	"Events": ["custom_rent_customer_requests", "rent_customer_requests"],
}

# --------------------------------------------------------------------------- completeness
# Decided from prod fill rates (TASK-2026-02773). Cumulative. Rarely filled fields (scope
# description, requested dates, budget notes, the Events schedule, budgets, the initial
# invoice, contributors, deliverables) are deliberately not counted.

QUALIFICATION = [
	{"field": "party_name", "label": "Account"},
	{"field": "custom_opportunity_name", "label": "Opportunity Name"},
	{"field": STREAMS_FIELD, "row_field": STREAM_ROW_FIELD, "label": "At least one Value Stream"},
	{"field": "opportunity_owner", "label": "Opportunity Owner"},
	{"field": "custom_opportunity_summary", "label": "Opportunity Summary"},
	{"any": ["primary_contact", "contact_person"], "label": "A contact"},
]
NEEDS_ANALYSIS = [
	*QUALIFICATION,
	{"field": "custom_lead_source", "label": "Lead Source"},
	{"field": "expected_closing", "label": "Expected Closing Date"},
	{
		"chosen_rows": {"field": STREAMS_FIELD, "row_field": STREAM_ROW_FIELD, "tables": REQUEST_TABLES},
		"label": "Customer Requests for a chosen value stream",
	},
]
PROPOSAL = [
	*NEEDS_ANALYSIS,
	{"field": "opportunity_amount", "positive": True, "label": "Opportunity Amount"},
	# The job site only: customer_address is the Billing Address (the operations manager, 2026-10-13).
	{"field": "primary_address", "label": "A site address"},
]
# Lost can happen at any stage, so it asks for the basics and the reason, not a proposal's
# amount (owner, 2026-10-13: "Basics + lost reason"). The reason is ERPNext's ``lost_reasons`` table: the app's own ``custom_lost_reason``
# Select was removed in v1.159.0 (patches/remove_opportunity_lost_reason.py), and
# ``script_migrations.opportunity.validate_close_reason`` requires the table.
LOST = [*QUALIFICATION, {"field": "lost_reasons", "row_field": "lost_reason", "label": "A lost reason"}]

#: Website and lead attribution, written by the capture and copied from the Lead: read-only on
#: the Desk form and left out of the flow (the operations manager, 2026-10-13), since typing into them rewrites
#: where the deal came from.
ATTRIBUTION_FIELDS = (
	"custom_utm_source",
	"custom_utm_medium",
	"custom_utm_campaign",
	"custom_utm_id",
	"custom_utm_content",
	"custom_utm_term",
	"custom_gclid",
	"custom_landing_page",
	"custom_first_referrer",
	"custom_attribution_captured_on",
)
_ATTRIBUTION = "Operations manager, 2026-10-13: attribution history from the website capture; read-only on the Desk form."
_COMPANY_CURRENCY = (
	"Operations manager, 2026-10-13: deals are always in the company currency, so it only repeats Opportunity "
	"Amount; the Desk form hides it too."
)

CONFIG = {
	"doctype": "Opportunity",
	# 2026-12-11 (v1.904.0): the form, not the guided page, is where an Opportunity opens, by the
	# business owner's decision, until the guided interface covers the rest of the system. Delete
	# this line to make the guided page the default again (the module docstring has the detail).
	"open_by_default": False,
	# HTML fields whose content the form's JavaScript draws: there is nothing to fill in, and the
	# flow cannot draw them. Each one's reason is what it is on the form.
	"skip_fields": {
		"custom_reminder_action": "The reminder button the form script draws beside the value streams.",
		"contact_list_html": "The Contact Directory widget (unified_tab_controller.js); the flow offers Primary Contact.",
		"location_map_html": "The site map the form script draws for the primary address.",
		"address_list_html": "The Address Directory widget (unified_tab_controller.js); the flow offers Primary Address.",
		"custom_process_progress": "The Hand-Off Process panel (form JS); the Hand-off step links to it.",
		"custom_quotes_html": "The read-only Quotations panel (form JS, estimating/quotes_overview.py): every quotation of the deal, sent or not.",
		"contact_html": "ERPNext's contact cards, drawn by frappe.contacts on the form.",
		"address_html": "ERPNext's address cards, drawn by frappe.contacts on the form.",
		"open_activities_html": "ERPNext's CRM open-activities widget.",
		"all_activities_html": "ERPNext's CRM activity timeline widget.",
		"notes_html": "ERPNext's CRM notes widget.",
		# Fields the Desk form keeps that the flow leaves out (the operations manager's review, 2026-10-13).
		"language": "Operations manager, 2026-10-13: not needed in the flow; it stays on the Desk form.",
		# frappe.new_doc fills it with the one option there is, so a new record still gets its ID.
		"naming_series": "Operations manager, 2026-10-13: one series that never changes; it stays on the Desk form.",
		"conversion_rate": _COMPANY_CURRENCY,
		"base_opportunity_amount": _COMPANY_CURRENCY,
		**{fieldname: _ATTRIBUTION for fieldname in ATTRIBUTION_FIELDS},
	},
	# Fields the form hides that the flow shows, because the form fills them through a widget the
	# flow cannot draw, or because the owner named them for a step. Owner, 2026-10-13: Primary
	# Contact and the general scope description, and not the scope contributors, which stay hidden
	# on the form and in the flow alike.
	"show_hidden": {
		"primary_contact": (
			"Its section (primary_contact_section) is hidden on the form, where the Contact Directory "
			"widget sets it; the flow has no widget, so it offers the Link."
		),
		"custom_general_scope_description": (
			"Owner, 2026-10-13: the Scope step has the general description. On the form it sits in an "
			"unlabeled, hidden section."
		),
	},
	# Copies the form script makes from the chosen contact (primary_contact.js): shown, never
	# written by the flow, so a stale copy can never be typed over the contact's own value.
	"read_only_fields": {
		"primary_contact_job_title": "Copied from the Primary Contact by primary_contact.js.",
		"primary_contact_phone": "Copied from the Primary Contact by primary_contact.js.",
		"primary_contact_email": "Copied from the Primary Contact by primary_contact.js.",
	},
	# Named above, present on production (the Opportunity field_order Property Setter and the
	# primary_contact_* Property Setters list them) but not created by this repository, so the
	# test meta built from the repo does not have them. The schema test excuses only these.
	"site_only_fields": {
		"primary_contact_job_title",
		"primary_contact_phone",
		"primary_contact_email",
	},
	"create": {
		# Step 1: what the record needs to exist. Saving step 1 inserts the draft.
		"fields": [
			"opportunity_from",
			"party_name",
			"custom_opportunity_name",
			STREAMS_FIELD,
			"opportunity_owner",
			# Required on a NEW Opportunity whenever Lead Attribution Settings turns on
			# require_lead_source_on_opportunity (crm_enhancements.attribution.enforce_source),
			# so it is asked for here rather than failing the insert.
			"custom_lead_source",
			# v1.916.0: required on a NEW event deal (crm_enhancements/event_site.require_on_save), so
			# asked here too. Their own depends_on shows them only once Events is among the value
			# streams. Their mandatory_depends_on is checked here on create only (editor.js
			# required_now), naming them before anything is sent; once the deal exists the page's
			# autosave checks no requirement, unlike the Desk form, which asks on every save.
			"custom_water_source",
			"custom_electricity_source",
		],
		# Required fields with no static default that the new record still fills itself.
		"filled_on_create": {
			"company": "frappe.new_doc sets it from the user's or the global default company.",
		},
		# Hidden fields a deal started elsewhere arrives with (the guided page is where every new
		# Opportunity opens, the operations manager, 2026-10-13), taken on create alongside the flow's own fields.
		# A hidden unique column holding the guided page's id for the create that made the deal
		# (form kit P4.7): a create resent after a lost answer finds it rather than making two.
		"client_id_field": "custom_guided_client_id",
		"prefill_fields": {
			"contact_person": (
				"ERPNext's Create > Opportunity on a Customer sets it (customer._set_missing_values), "
				"as does Create Opportunity on a Lead (public/js/lead.js); hidden on the form."
			),
			"custom_description": "Create Opportunity on a Lead copies the Lead's details into it; hidden.",
			"company": "Create Opportunity on a Lead copies the Lead's company; hidden, with a default.",
		},
	},
	# ERPNext's own Declare Lost (erpnext/crm/doctype/opportunity/opportunity.py, which also refuses
	# while an active Quotation exists). Its lost_reasons table is read-only on the form and in the
	# flow, so choosing Lost asks for the reasons in a dialog, as the form's Set as Lost does
	# (erpnext/public/js/utils/sales_common.js), and validate_close_reason is satisfied.
	"lost": {
		"status": "Lost",
		"method": "declare_enquiry_lost",
		"reasons": {"doctype": "Opportunity Lost Reason Detail", "field": "lost_reason"},
		"competitors": {"doctype": "Competitor Detail", "field": "competitor"},
	},
	# No ``won`` entry: a move into Closed Won carries nothing besides the status, so the board's side
	# panel only confirms it (form kit P6.6). A move into Lost carries what ``lost`` above asks for.
	# Form kit P6.7: the board's quick add (the "+" on a column) asks only for these, in this order,
	# and creates through create_record like step 1, with the same client_id. ``fixed`` fills the rest
	# of what step 1 needs (the account is a Customer), ``owner_field`` is the person adding, when the
	# new record's defaults leave it blank, and the column's stage goes in ``stage_field``. ``when``
	# adds a field while the server says a new record needs it: the Lead Source, while Lead
	# Attribution Settings require it (crm_enhancements.attribution.enforce_source would refuse
	# every quick add otherwise). The Desk never reads that Settings Single; get_flow asks.
	"quick": {
		# The last two show only for an event deal (their depends_on), which the server refuses
		# to create without them (v1.916.0, crm_enhancements/event_site.py).
		"fields": [
			"party_name",
			"custom_opportunity_name",
			STREAMS_FIELD,
			"custom_opportunity_summary",
			"custom_water_source",
			"custom_electricity_source",
		],
		"when": {
			"custom_lead_source": "erpnext_enhancements.crm_enhancements.attribution.lead_source_required",
		},
		"fixed": {"opportunity_from": "Customer"},
		"owner_field": "opportunity_owner",
		"stage_field": "status",
	},
	# What the form's scripts check as a value is chosen, which the page checks the same way (P4.5):
	# ERPNext's opportunity.js clears the party when its type changes. No ``distinct`` rule is left.
	"clears": {"opportunity_from": ["party_name"]},
	# Every set_query the Opportunity form's scripts set on a field the flow shows, as data the guided
	# page applies to its own controls (v1.685.0). The operations manager, 2026-10-14: "the inputs should be the same".
	# The page's controls have no frm, so frm.set_query never reached them: Opportunity From offered
	# every DocType and the account's search was Frappe's plain one. tests/test_form_kit_inputs.py
	# reads ERPNext's opportunity.js (at version-16) and every script hooks.py loads on the form, and
	# fails on a set_query that is neither here nor in query_waivers.
	"queries": {
		"opportunity_from": {
			"filters": {"name": ["in", ["Customer", "Lead", "Prospect"]]},
			"source": (
				"erpnext/crm/doctype/opportunity/opportunity.js setup; the field's link_filters Property "
				"Setter says the same and reaches the page too (steps.FIELD_KEYS)."
			),
		},
		"party_name": {
			"by": "opportunity_from",
			"cases": {
				"Lead": {"query": "erpnext.controllers.queries.lead_query"},
				"Customer": {"filters": {"disabled": 0}},
				"Prospect": {"filters": {"company": {"field": "company"}}},
			},
			"source": (
				"erpnext/crm/doctype/opportunity/opportunity.js setup_queries: erpnext.queries.lead, "
				"erpnext.queries.customer (enabled accounts only), and a Prospect of the deal's company."
			),
		},
		"primary_contact": {
			"links": "directory",
			"source": "public/js/global_enhancements/unified_tab_controller.js setup_queries.",
		},
		"primary_address": {
			"links": "directory",
			"source": (
				"public/js/global_enhancements/unified_tab_controller.js setup_queries "
				"(primary_address_link_field)."
			),
		},
		# The Billing Address is the account's: the form searches the account's addresses only, so the
		# page does too (review of #1300: "the inputs should be the same"; the Desk does not widen it).
		"customer_address": {
			"query": "frappe.contacts.doctype.address.address.address_query",
			"filters": {"link_doctype": {"field": "opportunity_from"}, "link_name": {"field": "party_name"}},
			"source": (
				"erpnext/crm/doctype/opportunity/opportunity.js setup_queries: erpnext.queries.address_query, "
				"with frappe.dynamic_link the party (party_name, typed by opportunity_from)."
			),
		},
	},
	"query_waivers": {
		"contact_person": (
			"ERPNext's contact_query on its own Contact Person, which the form hides and the flow does not "
			"show; the page offers Primary Contact, and party_mirrors.py keeps the two equal."
		),
		"items.item_code": "ERPNext's items table, which this site's form hides and the flow does not show.",
		"items.uom": "ERPNext's items table, which this site's form hides and the flow does not show.",
	},
	# ERPNext's set_dynamic_field_label: the account field is labeled with its kind ("Customer", shown
	# as this site's translation, "Accounts"; "Lead"; "Prospect"), not the DocType's "Party".
	"label_from": {
		"party_name": {
			"field": "opportunity_from",
			"source": "erpnext/crm/doctype/opportunity/opportunity.js set_dynamic_field_label.",
		},
	},
	# The guided page's start screen: the caller's open deals, newest change first. Historical
	# deals (crm_enhancements/historical.py) are left out; they are not being worked.
	"mine": {
		"label": "Your open opportunities",
		"owner_field": "opportunity_owner",
		"title_field": "custom_opportunity_name",
		"detail_fields": ["customer_name", "status"],
		"open": {"field": "status", "not_in": ["Closed Won", "Lost", "Closed", "Converted"]},
		"hide_flag": "custom_is_historical",
	},
	"steps": [
		{
			"key": "basics",
			"title": "Basics",
			"intro": (
				"Who the opportunity is for, what to call it, its value streams, owner and lead source; "
				"saving this step creates it."
			),
			"sections": ["_top"],
		},
		{
			"key": "contact",
			"title": "Contact & site",
			"intro": (
				"The person we deal with, the billing address and the job site, picked from the account's "
				"own or added here with New, which links them to the account."
			),
			"sections": ["primary_contact_section", "section_break_map"],
		},
		{
			"key": "scope",
			"title": "Scope",
			"intro": "The whole job in a paragraph; each value stream you chose gets its own page next.",
			"sections": ["custom_section_break_zozu1", "custom_section_break_ieovn"],
		},
		{
			"key": "scope_design",
			"title": "Design scope",
			"intro": (
				"Design requests in the customer's own words, and the deliverables PM and Design break "
				"them into."
			),
			"sections": ["custom_design_scope"],
			"applies": _stream("Design"),
		},
		{
			"key": "scope_build",
			"title": "Build scope",
			"intro": (
				"Build requests in the customer's own words, and the deliverables PM and Design break "
				"them into."
			),
			"sections": ["custom_build_scope"],
			"applies": _stream("Build"),
		},
		{
			"key": "scope_service",
			"title": "Service scope",
			"intro": (
				"Service requests in the customer's own words, and the deliverables PM and Design break "
				"them into."
			),
			"sections": ["custom_service_scope"],
			"applies": _stream("Service"),
		},
		{
			"key": "scope_events",
			"title": "Events scope",
			"intro": (
				"Event requests in the customer's own words, and the deliverables PM and Design break "
				"them into."
			),
			# custom_event_site_section holds Water Source and Electricity Source, which step 1 asks
			# for (they are create fields), so on this step the section is empty and drops out. It
			# sits after the Events Scope on the Scope tab (moved from the Schedule tab 2026-12-17).
			"sections": ["custom_rent_scope", "custom_event_site_section"],
			"applies": _stream("Events"),
		},
		{
			"key": "schedule",
			"title": "Schedule",
			"intro": (
				"When the customer wants the work to start and finish, and anything that limits the "
				"timing."
			),
			"sections": ["custom_schedule", "custom_schedule_notes"],
		},
		{
			"key": "schedule_events",
			"title": "Events schedule",
			"intro": (
				"Delivery, setup, the event itself and take-down, in that order, each with its own " "notes."
			),
			"sections": ["custom_rent"],
			"applies": _stream("Events"),
		},
		{
			"key": "budget",
			"title": "Budget",
			"intro": (
				"What the opportunity is worth, what it should cost, and how the first invoice goes " "out."
			),
			"sections": [
				"custom_customer_budget",
				"section_break_14",
				"custom_budget_notes",
				"custom_initial_invoice_section",
			],
		},
		{
			"key": "close",
			"title": "Close",
			"intro": "Where the deal stands; choosing Lost asks for the reasons.",
			"fields": [
				"status",
				"custom_date_closed_won",
				"custom_stage_changed_on",
				# Read-only, set by the nightly job (crm_enhancements/historical.py): shown
				# beside the other status stamps, like custom_stage_changed_on.
				"custom_is_historical",
			],
			"sections": ["lost_detail_section"],
		},
		{
			"key": "more",
			"title": "More details",
			"intro": "About the account and where the lead came from; most of this fills itself in.",
			"sections": ["organization_details_section", "custom_attribution_section", "more_info"],
		},
		{
			"key": "handoff",
			"title": "Hand-off",
			"intro": (
				"What happened after the win, shown read-only; book and record the hand-off meeting on "
				"the form's Hand-Off Process tab."
			),
			"fields": ["custom_created_project"],
			"sections": ["custom_process_tab"],
			"read_only": True,
			"final": True,
			"link": {"label": "Open the Hand-Off Process tab", "tab": "custom_process_tab"},
		},
	],
	# The head band's stage chip (v1.711.0). The operations manager, 2026-10-21: "show stage of opportunity at the top
	# header". The stage is the ``status`` field, the one the Opportunity board's columns are made
	# from (``sales_pipeline._stage_columns`` reads its options; ``board.js`` carries the same words),
	# and the one ``stages`` below measures completeness by. The tones echo the board's column kinds:
	# Closed Won good, Lost danger, On Hold (the board's parked column) warn; the open stages, and
	# ERPNext's Closed and Converted, stay neutral, so a pillar colour keeps meaning a pillar.
	"header": {
		"status": {
			"field": "status",
			"label": "Stage",
			"tones": {"Closed Won": "good", "Lost": "danger", "On Hold": "warn"},
		}
	},
	"stages": {
		"field": "status",
		"default": "Qualification",
		"lists": {
			"Qualification": QUALIFICATION,
			"Needs Analysis": NEEDS_ANALYSIS,
			"Proposal/Price Quote": PROPOSAL,
			"Negotiation/Review": PROPOSAL,
			"Closed Won": PROPOSAL,
			"Lost": LOST,
			"On Hold": QUALIFICATION,
		},
	},
}
