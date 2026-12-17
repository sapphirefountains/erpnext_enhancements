"""What a new Project copies from its Opportunity: every field that has a home on Project.

There is one way a Project is made from an Opportunity: the background creator behind the
Closed Won prompt, the Hand-Off Process tab and the guided page
(``crm_enhancements.api.create_project_from_opportunity_background``). It calls
:func:`copy_opportunity`, so the whole mapping lives here. Until v1.887.0 the mapping was split
between that job and a Desk override of ``erpnext...opportunity.make_project``, a method ERPNext
has never had (not in v15 or v16); the override imported it, so it raised ``ImportError``
whenever it was called, and nothing called it. It was removed.

:data:`INVENTORY` says what becomes of **every** field on Opportunity: ERPNext's own, this app's
Custom Fields and the ones created in code. ``tests/test_opportunity_project_copy.py`` fails the
build when a field is missing from it, when a field it says is copied has no home on Project, or
when it and the copy functions below disagree. Read it before asking "does X come over?".

The comments and the CRM notes are copied by :mod:`.comment_copy`; the files by the job's
attachment step and the Project's ``on_update`` sync (``utils/attachment_copies``).

Two rules, from the operations manager's Opportunity field review (2026-10-13) and the hand-off
mapping before it:

* :data:`DIRECT` writes the Opportunity's value whenever it has one. These are facts about the
  deal (who it is with, what it is worth, when it happens), and the Project is new.
* :data:`FILL` (which includes :data:`SITE_AND_BUDGET`) copies only into a field the Project left
  blank, so a template's defaults survive.

Neither copies a blank or an unticked value. Copied **once, at creation**: the Project's copy is
the PM's to revise, and a later edit on the Opportunity does not reach it. Frappe-free: it only
reads and sets fields, so the bench-free tests run it as it is.
"""

#: Opportunity field -> Project field, written whenever the Opportunity has a value.
DIRECT = {
	"custom_opportunity_summary": "custom_project_description",
	"custom_general_scope_description": "custom_general_scope_description",
	"custom_project_start_date": "custom_project_start_date",
	"custom_project_end_date": "custom_project_end_date",
	"custom_notes_for_scheduling": "custom_notes_for_scheduling",
	"custom_delivery_date_time": "custom_delivery_date_time",
	"custom_setup_date_time": "custom_setup_date_time",
	"custom_event_date_time": "custom_event_date_time",
	"custom_take_down_date_time": "custom_take_down_date_time",
	"custom_delivery_date_time_notes": "custom_delivery_date_time_notes",
	"custom_setup_date_time_notes": "custom_setup_date_time_notes",
	"custom_event_date_time_notes": "custom_event_date_time_notes",
	"custom_take_down_date_time_notes": "custom_take_down_date_time_notes",
	# v1.916.0: where the event crew fills the fountain and plugs in (crm_enhancements/event_site.py).
	# Required on an event deal until it has a Project, so this copy is how the crew gets them.
	"custom_water_source": "custom_water_source",
	"custom_electricity_source": "custom_electricity_source",
	# v1.934.0: what the client requires of how the crew looks or behaves on site (Events Scope).
	"custom_dress_and_attire": "custom_dress_and_attire",
	"opportunity_amount": "custom_project_dollar_amount",
	# custom_estimated_cost -> custom_project_cost was copied until v1.799.1: the source is
	# hidden (UI field audit; 2 of 855 deals ever held one).
	"party_name": "customer",
	# Who the deal was actually with. Same fieldname on both sides (setup/custom_fields.py
	# provisions it for every party doctype). Its phone, email and job title are re-read from
	# the Contact on the Project (sync_contact.apply_primary_contact_details), never copied.
	"primary_contact": "primary_contact",
	# The step-4 invoice terms, agreed on the deal and used by the hand-off note to Billing
	# (crm_enhancements.handoff.billing_terms). Copied rather than fetched so the PM can revise
	# them on the project without rewriting a closed opportunity.
	"custom_first_invoice_percentage": "custom_first_invoice_percentage",
	"custom_billing_email": "custom_billing_email",
	# v1.887.0. Production has one Company, but a new Project takes the session's default, and
	# the job runs as Administrator.
	"company": "company",
}

#: Project field -> the Opportunity field read when :data:`DIRECT` left it blank. ERPNext's own
#: Contact Person is the hidden twin of Primary Contact (crm_enhancements/party_mirrors.py); 16
#: deals on production held only the hidden one (2026-12-08).
FALLBACK = {"primary_contact": "contact_person"}

#: Opportunity field -> Project field, copied only where the Project is blank.
SITE_AND_BUDGET = {
	# The job site (both sides call it primary_address; setup/custom_fields.create_unified_tabs).
	"primary_address": "primary_address",
	# ERPNext's own Opportunity.customer_address, shown on the Opportunity as Billing Address.
	# It is also what ERPNext maps to a Quotation's billing address.
	"customer_address": "custom_billing_address",
	"custom_materials_budget": "custom_materials_budget",
	"custom_time_budget_in_hours": "custom_time_budget_in_hours",
	"custom_time__materials": "custom_time__materials",
	"custom_notes_relating_to_budget": "custom_notes_relating_to_budget",
}

#: :data:`SITE_AND_BUDGET` plus the fields v1.887.0 added, under the same rule.
FILL = {
	**SITE_AND_BUDGET,
	# The ranks the deal was scored on. Hidden on both doctypes by the UI field audit, and held
	# by 204 of 865 deals on production (2026-12-08), so kept with the Project rather than lost.
	"custom_budget_rank": "custom_budget_rank",
	"custom_schedule_rank": "custom_schedule_rank",
	"custom_scope_rank": "custom_scope_rank",
	# The Opportunity's old Description: hidden, but written on 286 of 865 deals (2026-12-08).
	# The Project's own Notes (ERPNext's Text Editor) is the nearest home.
	"custom_description": "notes",
}

#: Opportunity table -> Project table. Both sides use the same child doctype.
CHILD_TABLES = {
	"custom_value_stream": "custom_value_stream",
	"custom_contacts__address_table": "custom_contacts__address_table",
	# custom_scope_contributors was copied until v1.799.1: hidden on both sides by the UI field
	# audit (1 of 855 deals, 1 of 668 projects held a row).
	"custom_design_customer_requests": "custom_design_customer_requests",
	"custom_design_deliverables": "custom_design_deliverables",
	"custom_build_customer_requests": "custom_build_customer_requests",
	"custom_build_deliverables": "custom_build_deliverables",
	"custom_service_customer_requests": "custom_service_customer_requests",
	"custom_service_deliverables": "custom_service_deliverables",
	"custom_rent_customer_requests": "custom_rent_customer_requests",
	"custom_rent_deliverables": "custom_rent_deliverables",
}

#: A child row's own identity and audit stamps stay behind. Frappe keeps a child row's
#: creation/owner when they are already set, so a straight copy made every stakeholder row on a
#: new Project look older than the Project and authored by whoever filled in the Opportunity (20
#: of 26 copied rows on prod, 2026-10-06), which misdirects anyone tracing who put a party on a job.
ROW_IDENTITY = frozenset(
	{
		"name", "parent", "parenttype", "parentfield", "idx", "docstatus", "doctype",
		"creation", "owner", "modified", "modified_by",
	}
)

COPIED = "copied"
DERIVED = "derived"
TIMELINE = "timeline"
LEFT_OUT = "left out"
NO_HOME = "no home"

#: What becomes of every field on Opportunity, as ``{fieldname: (verdict, detail)}``.
#:
#: * ``copied``: ``detail`` is the Project field (or table) it is copied to;
#: * ``derived``: the Project gets it another way, ``detail`` says how;
#: * ``timeline``: it becomes Comments on the Project's timeline (:mod:`.comment_copy`);
#: * ``left out``: deliberately not copied, ``detail`` says why;
#: * ``no home``: Project has no field for it, and gets none. The operations manager decided on
#:   2026-12-08 (asked in the v1.887.0 PR) that these stay on the Opportunity, which the Project
#:   links. Ask before adding a Project Custom Field for any of them.
INVENTORY = {
	# --- ERPNext's own fields (v16.61.0) ---
	"naming_series": (LEFT_OUT, "The Opportunity's own numbering."),
	"opportunity_from": (DERIVED, "Says whether Party is a Customer or a Lead; Party is copied to Customer."),
	"party_name": (COPIED, "customer"),
	"customer_name": (LEFT_OUT, "Hidden copy of the Customer's name; the Project links the Customer itself."),
	"title": (LEFT_OUT, "ERPNext's hidden copy of the party name; the Project is named from Opportunity Name."),
	"opportunity_type": (LEFT_OUT, "Hidden and unused; Value Stream says what kind of job it is."),
	"status": (LEFT_OUT, "The deal's stage."),
	"order_lost_reason": (LEFT_OUT, "About losing the deal."),
	"lost_on": (LEFT_OUT, "About losing the deal (new in ERPNext 16.61)."),
	"expected_closing": (LEFT_OUT, "A sales forecast date."),
	"currency": (LEFT_OUT, "One company, one currency; the amount is copied as Project Dollar Amount."),
	"opportunity_amount": (COPIED, "custom_project_dollar_amount"),
	"sales_stage": (LEFT_OUT, "Sales pipeline (hidden)."),
	"probability": (LEFT_OUT, "Sales forecast."),
	"items": (LEFT_OUT, "No rows on production (2026-12-08), and Project has no item table: its Budget Lines are costs."),
	"customer_address": (COPIED, "custom_billing_address"),
	"address_display": (LEFT_OUT, "The Billing Address as text; the address itself is copied as a link."),
	"territory": (LEFT_OUT, "Belongs to the Customer, which the Project links."),
	"customer_group": (LEFT_OUT, "Belongs to the Customer, which the Project links."),
	"contact_person": (COPIED, "primary_contact (when Primary Contact is blank)"),
	"contact_display": (DERIVED, "The Project shows its Primary Contact's name."),
	"contact_email": (DERIVED, "Re-read from the Primary Contact (primary_contact_email)."),
	"contact_mobile": (DERIVED, "Re-read from the Primary Contact (primary_contact_phone)."),
	"company": (COPIED, "company"),
	"transaction_date": (LEFT_OUT, "When the deal was opened; the Project links back to the Opportunity."),
	"amended_from": (LEFT_OUT, "Amendment link."),
	"lost_reasons": (LEFT_OUT, "About losing the deal."),
	"first_response_time": (LEFT_OUT, "A sales response metric."),
	"language": (LEFT_OUT, "The print language for quotes."),
	"base_opportunity_amount": (LEFT_OUT, "The amount in company currency; the same as Opportunity Amount here."),
	"base_total": (LEFT_OUT, "Total of the Items table, which is empty."),
	"total": (LEFT_OUT, "Total of the Items table, which is empty."),
	"conversion_rate": (LEFT_OUT, "One currency."),
	"competitors": (LEFT_OUT, "Sales intelligence."),
	"no_of_employees": (LEFT_OUT, "About the customer's business (hidden); belongs on the Customer."),
	"annual_revenue": (LEFT_OUT, "About the customer's business (hidden); belongs on the Customer."),
	"industry": (LEFT_OUT, "About the customer's business; belongs on the Customer."),
	"market_segment": (LEFT_OUT, "About the customer's business (hidden); belongs on the Customer."),
	"opportunity_owner": (NO_HOME, "The salesperson. Project Manager is an Employee for a different role, and a Project User row would invite them to the customer portal."),
	"website": (LEFT_OUT, "The customer's website; belongs on the Customer."),
	"whatsapp": (DERIVED, "Hidden contact detail; the Project re-reads its Primary Contact's."),
	"phone": (DERIVED, "Hidden contact detail; the Project re-reads its Primary Contact's."),
	"phone_ext": (DERIVED, "Hidden contact detail; the Project re-reads its Primary Contact's."),
	"job_title": (DERIVED, "Hidden; re-read from the Primary Contact (primary_contact_job_title)."),
	"notes": (TIMELINE, "Each CRM Note becomes a Comment on the Project, by its author, at its time."),
	"city": (LEFT_OUT, "A lead's location (hidden); the job site is the Primary Address."),
	"state": (LEFT_OUT, "A lead's location (hidden); the job site is the Primary Address."),
	"country": (LEFT_OUT, "A lead's location (hidden); the job site is the Primary Address."),
	"utm_source": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"utm_campaign": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"utm_medium": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"utm_content": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	# --- Created in code: setup/custom_fields.py, sync_contact.py, crm_enhancements/opportunity_probability.py ---
	"primary_address": (COPIED, "primary_address"),
	"primary_contact": (COPIED, "primary_contact"),
	"primary_contact_email": (DERIVED, "Re-read from the Primary Contact on the Project."),
	"primary_contact_phone": (DERIVED, "Re-read from the Primary Contact on the Project."),
	"primary_contact_job_title": (DERIVED, "Re-read from the Primary Contact on the Project."),
	"custom_probability_by_hand": (LEFT_OUT, "Sales forecast."),
	# --- This app's Custom Fields (fixtures/custom_field.json) ---
	"custom_budget_rank": (COPIED, "custom_budget_rank"),
	"custom_schedule_rank": (COPIED, "custom_schedule_rank"),
	"custom_scope_rank": (COPIED, "custom_scope_rank"),
	"custom_build_customer_requests": (COPIED, "custom_build_customer_requests"),
	"custom_build_deliverables": (COPIED, "custom_build_deliverables"),
	"custom_design_customer_requests": (COPIED, "custom_design_customer_requests"),
	"custom_design_deliverables": (COPIED, "custom_design_deliverables"),
	"custom_service_customer_requests": (COPIED, "custom_service_customer_requests"),
	"custom_service_deliverables": (COPIED, "custom_service_deliverables"),
	"custom_rent_customer_requests": (COPIED, "custom_rent_customer_requests"),
	"custom_rent_deliverables": (COPIED, "custom_rent_deliverables"),
	"custom_contacts__address_table": (COPIED, "custom_contacts__address_table"),
	"custom_value_stream": (COPIED, "custom_value_stream"),
	"custom_contact_mobile_number": (DERIVED, "Hidden copy of the contact's mobile; re-read from the Primary Contact."),
	"custom_created_project": (LEFT_OUT, "The link back to this Project, written by the creator."),
	"custom_project": (LEFT_OUT, "An older link field, hidden."),
	"custom_date_closed_won": (NO_HOME, "When the deal was won. The Project's creation date is usually close, but not the same fact."),
	"custom_delivery_date_time": (COPIED, "custom_delivery_date_time"),
	"custom_delivery_date_time_notes": (COPIED, "custom_delivery_date_time_notes"),
	"custom_setup_date_time": (COPIED, "custom_setup_date_time"),
	"custom_setup_date_time_notes": (COPIED, "custom_setup_date_time_notes"),
	"custom_event_date_time": (COPIED, "custom_event_date_time"),
	"custom_event_date_time_notes": (COPIED, "custom_event_date_time_notes"),
	"custom_take_down_date_time": (COPIED, "custom_take_down_date_time"),
	"custom_take_down_date_time_notes": (COPIED, "custom_take_down_date_time_notes"),
	"custom_water_source": (COPIED, "custom_water_source"),
	"custom_electricity_source": (COPIED, "custom_electricity_source"),
	"custom_dress_and_attire": (COPIED, "custom_dress_and_attire"),
	"custom_description": (COPIED, "notes"),
	"custom_drive_folder_id": (DERIVED, "The creator's Drive step renames this folder into the Project's, so its files carry over."),
	"custom_drive_folder_missing": (LEFT_OUT, "The Drive step's own flag."),
	"custom_estimated_cost": (LEFT_OUT, "Hidden by the UI field audit (v1.799.1); 2 of 855 deals held one."),
	"custom_general_scope_description": (COPIED, "custom_general_scope_description"),
	"custom_materials_budget": (COPIED, "custom_materials_budget"),
	"custom_time_budget_in_hours": (COPIED, "custom_time_budget_in_hours"),
	"custom_time__materials": (COPIED, "custom_time__materials"),
	"custom_notes_relating_to_budget": (COPIED, "custom_notes_relating_to_budget"),
	"custom_notes_for_scheduling": (COPIED, "custom_notes_for_scheduling"),
	"custom_opportunity_name": (DERIVED, "Becomes the Project Name."),
	"custom_opportunity_summary": (COPIED, "custom_project_description"),
	"custom_handoff_meeting_held": (LEFT_OUT, "Hand-off process state; handoff.py mirrors it onto the Project's process steps."),
	"custom_handoff_meeting_on": (LEFT_OUT, "Hand-off process state; handoff.py mirrors it onto the Project's process steps."),
	"custom_handoff_meeting_by": (LEFT_OUT, "Hand-off process state; handoff.py mirrors it onto the Project's process steps."),
	"custom_handoff_event": (LEFT_OUT, "The hand-off meeting; the Project has its own Launch Meeting."),
	"custom_handoff_skip_reason": (LEFT_OUT, "Hand-off process state; handoff.py mirrors it onto the Project's process steps."),
	"custom_handoff_due_by": (LEFT_OUT, "Hand-off SLA on the deal."),
	"custom_launch_deadline": (LEFT_OUT, "Worked out for the Project from its own row (handoff.launch_deadline_for_project)."),
	"custom_handoff_gate_applies": (LEFT_OUT, "Hand-off gate flag on the deal."),
	"custom_handoff_last_reminded_on": (LEFT_OUT, "Reminder stamp."),
	"custom_product_sale": (LEFT_OUT, "A product sale makes no Project."),
	"custom_project_end_date": (COPIED, "custom_project_end_date"),
	"custom_project_start_date": (COPIED, "custom_project_start_date"),
	"custom_scope_contributors": (LEFT_OUT, "Hidden on both sides by the UI field audit (v1.799.1)."),
	"custom_stage_changed_on": (LEFT_OUT, "Sales pipeline stamp."),
	"custom_is_historical": (LEFT_OUT, "Marks a deal from before ERPNext."),
	"custom_travel_trip": (LEFT_OUT, "The trip a deal was found on; no deal on production has one (2026-12-08)."),
	"custom_zoho_crm_opportunity_id": (LEFT_OUT, "Zoho import id."),
	"custom_lead_source": (NO_HOME, "Where the deal came from. The marketing reports read it from the Opportunity."),
	"custom_utm_source": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_utm_medium": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_utm_campaign": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_utm_id": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_utm_content": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_utm_term": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_gclid": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_landing_page": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_first_referrer": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_attribution_captured_on": (LEFT_OUT, "Website attribution; the marketing reports read it from the Opportunity."),
	"custom_first_invoice_percentage": (COPIED, "custom_first_invoice_percentage"),
	"custom_billing_email": (COPIED, "custom_billing_email"),
	"custom_guided_client_id": (LEFT_OUT, "The guided page's create id."),
	"custom_snoozed_until": (LEFT_OUT, "Sales follow-up snooze."),
	"custom_snooze_reason": (LEFT_OUT, "Sales follow-up snooze."),
}

#: What the Opportunity holds beside its fields, and what becomes of it.
RELATED = {
	"Comments": (TIMELINE, "Each Comment is copied to the Project, keeping who wrote it and when (comment_copy.py)."),
	"Attachments": (COPIED, "Each File is attached to the Project too (the job's attachment step and the Project's on_update sync)."),
	"Emails": (
		LEFT_OUT,
		"Not copied or linked: everyone who can read a Project, the crew included, would then read the sales"
		" emails, quotes and prices among them. They stay on the Opportunity, which the Project links.",
	),
}


def _blank(value):
	return value in (None, "", 0)


def copy_direct(opportunity, project):
	"""Write each :data:`DIRECT` field the Opportunity has, then :data:`FALLBACK`. Returns the
	Project fieldnames set."""
	copied = []
	for source, target in DIRECT.items():
		value = opportunity.get(source)
		if _blank(value):
			continue
		project.set(target, value)
		copied.append(target)
	for target, source in FALLBACK.items():
		value = opportunity.get(source)
		if _blank(project.get(target)) and not _blank(value):
			project.set(target, value)
			copied.append(target)
	return copied


def copy_site_and_budget(opportunity, project, mapping=None):
	"""Set each :data:`SITE_AND_BUDGET` field (or each of ``mapping``) the Opportunity has and the
	Project lacks.

	``opportunity`` is anything with ``.get`` (a Document or the dict of a ``get_value``);
	``project`` is the unsaved Project. Returns the Project fieldnames it set.
	"""
	copied = []
	for source, target in (mapping or SITE_AND_BUDGET).items():
		value = opportunity.get(source)
		if _blank(value):
			continue
		if not _blank(project.get(target)):
			continue
		project.set(target, value)
		copied.append(target)
	return copied


def _row_values(row):
	values = row.as_dict() if hasattr(row, "as_dict") else dict(row or {})
	return {key: value for key, value in values.items() if key not in ROW_IDENTITY}


def copy_child_tables(opportunity, project):
	"""Replace each :data:`CHILD_TABLES` table on the Project with copies of the Opportunity's
	rows, without their identity and audit stamps. Returns the tables that got rows."""
	copied = []
	for source, target in CHILD_TABLES.items():
		project.set(target, [])
		rows = opportunity.get(source) or []
		for row in rows:
			new_row = project.append(target, {})
			new_row.update(_row_values(row))
		if rows:
			copied.append(target)
	return copied


def copy_opportunity(opportunity, project):
	"""Copy everything :data:`INVENTORY` marks ``copied`` onto the unsaved ``project``.

	The Project's name, its link back and its Project Type are the creator's (they need the
	site); the comments, notes and files are copied after the insert. Returns the Project
	fieldnames and tables set.
	"""
	copied = copy_direct(opportunity, project)
	copied += copy_site_and_budget(opportunity, project, FILL)
	copied += copy_child_tables(opportunity, project)
	return copied
