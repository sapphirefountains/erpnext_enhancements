# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The Closed-Won hand-off gate, and the buttons that get you through it.

Step 2 of the PRO-0204 tracker ("Hold Hand-Off Meeting") used to live on the
**Project**, which meant it only existed *after* the project had been created —
the gate sat downstream of the thing it was supposed to gate. The 2026-08-06
compliance audit found the predictable result: automated steps completed 100% of
the time, manual ones 5%, all 17 pending hand-off meetings were past SLA, and 8
of 28 new projects had been created outside the process entirely.

So the hand-off moves onto the **Opportunity**, in front of project creation:

* :func:`handoff_block_reason` — the gate predicate. Enforced from
  ``Project.before_insert`` (:func:`erpnext_enhancements.process_steps.enforce_handoff_gate`),
  from the desk mapper, and from the background creator. Three layers because
  the audit found side paths; ``before_insert`` is the authoritative one,
  because it is the only hook that survives both ``ignore_permissions`` and
  ``ignore_validate`` (the app's own creation path sets the latter).
* :func:`schedule_handoff_meeting` — the button that *does the step*: resolves
  attendees, creates a calendar Event, and emails the invite. The design intent
  from the meeting is that the compliant path is the easiest path, so the button
  holds the meeting rather than merely recording that you held it.
* :func:`mark_handoff_complete` — one click, server-stamped who/when. Closes
  step 2.
* :func:`skip_handoff` — the escape hatch, System Manager only and requiring a
  written reason. Silence must be impossible; a *visible* skip is fine.

**What the gate opens on (changed in v1.263.0).** It used to be
:func:`mark_handoff_complete` — the project waited until somebody recorded that
the meeting had *happened*. In practice the meeting is routinely booked for a
day or two out while the project needs to start now, so the gate was inviting
exactly the lie the audit was about: tick "held" for a meeting still in the
diary. The gate now opens as soon as a meeting is **booked**
(``custom_handoff_event``), and recording it afterwards is a separate,
non-blocking act. Booking is the part that cannot be faked into existence
without inviting three functions and putting it on a calendar, so it is the
better thing to gate on.

Attendees are configured, never hard-coded: **ERPNext Enhancements Settings →
Hand-Off Attendee Roles** maps each function (Sales / Production / Billing) to an
explicit address or a Role whose holders are invited.

**Step 4's note to Billing (v1.327.0).** The other communication this module
routes is the "Create Accounting Project & Send Invoice" note, composed from the
Project's step-4 button. It used to take the configured Billing list and say
nothing about money, which left Billing to go and find out how much of the deal
to invoice — so the deal now carries the answer. **Down Payment Percentage** (the field
is still ``custom_first_invoice_percentage``; labelled "First Invoice Percentage" until v1.783.0) and
**Billing Email** are Custom Fields on *both* Opportunity and Project;
:func:`billing_terms` resolves them field by field, Project over Opportunity, and
:func:`billing_notice_context` hands the composer the recipients, the percentage
and the money it works out to. A blank Billing Email means the configured Billing
route, which is still ``billing@sapphirefountains.com`` — the field is an
override, not a redirect that had to be filled in for the old behaviour to keep
working.

**The meetings are Google Calendar events (v1.733.0).** Both meetings are now
created by Google on an organizer's calendar, with every attendee as a guest, a
Meet link and Google's own invites; :mod:`.handoff_calendar` holds that half and
says why it bypasses Frappe's Event sync. What stays here is the ERPNext side:
**one Event per meeting**, moved rather than duplicated on re-schedule (Summit
Vista had two, EV00454 and EV00455), cancelled with its invite on Skip, and the
email invite as the last resort when no Google Calendar can organize it. The email
is never sent as well as Google's: two invites for one meeting is the bug this
replaced.
"""

import re

import frappe
from frappe import _
from frappe.utils import (
	add_to_date,
	cint,
	flt,
	get_datetime,
	get_url_to_form,
	getdate,
	now_datetime,
	validate_email_address,
)

from erpnext_enhancements import email_style
from erpnext_enhancements.crm_enhancements import handoff_calendar, product_sale
from erpnext_enhancements.crm_enhancements.historical import is_historical
from erpnext_enhancements.feature_flags import handoff_gate_enabled, process_automation_enabled
from erpnext_enhancements.utils.working_days import add_working_days

WON_STATUS = "Closed Won"

#: The one message the whole gate speaks with. The meeting asked for an error
#: that says what to do, not what went wrong. Reworded in v1.263.0 with the gate
#: itself: what it now asks for is a *booked* meeting, and an error that asks for
#: something other than what unblocks it is worse than no error.
GATE_MESSAGE = "Schedule the Hand-Off Meeting on the Opportunity first."

#: Business days from Closed Won to the hand-off meeting (meeting decision).
HANDOFF_SLA_BUSINESS_DAYS = 2

#: Business days from Closed Won to the project launch meeting — the headline
#: goal. Tracked separately from step 7's own SLA, because a step can be on time
#: against the step before it and still blow this.
LAUNCH_GOAL_BUSINESS_DAYS = 7

#: Default meeting length. Short on purpose: the meeting is a handover, and a
#: 15-minute default is far likelier to actually get booked than an hour.
DEFAULT_DURATION_MINUTES = 15

#: How far in the past a meeting may start and still be booked. A little slack, so
#: a meeting booked as it begins still goes through; anything older is a typo.
#: EV00456 was booked at 09:21 for 01:30 the same morning, because the picker is a
#: 24-hour clock and "1:30" meant 1:30 PM.
PAST_GRACE_MINUTES = 30

#: First and last hour (site time) a default slot may be proposed in.
WORKDAY_START_HOUR = 9
WORKDAY_END_HOUR = 16

FUNCTIONS = ("Sales", "Production", "Billing")

#: Used when the settings table has never been filled in. These mirror the
#: patch-seeded defaults so a site that cleared the table still gets somewhere
#: useful rather than an empty invite.
FALLBACK_ATTENDEES = {
	"Sales": "sales@sapphirefountains.com",
	"Production": "production@sapphirefountains.com",
	"Billing": "billing@sapphirefountains.com",
}


# ---------------------------------------------------------------------------
# Schema guards
# ---------------------------------------------------------------------------


def _has_gate_fields():
	"""True once the hand-off Custom Fields exist.

	``doc_events`` fire during ERPNext's own test bootstrap, before this app's
	custom fields are created — the gate must be inert there rather than turning
	a fresh-DB install into a crash.
	"""
	try:
		return bool(frappe.db.has_column("Opportunity", "custom_handoff_gate_applies"))
	except Exception:
		return False


def _settings():
	return frappe.get_cached_doc("ERPNext Enhancements Settings")


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def handoff_block_reason(opportunity):
	"""Why ``opportunity`` may not produce a Project yet — or ``None`` if it may.

	Returns a message rather than throwing so every caller can decide how to
	refuse: the ``before_insert`` hook throws, the desk mapper throws earlier for
	a nicer message, and the background creator logs and reports instead of
	dying in a worker.

	Blocks only when *all* of these hold, so the gate can never strand work it
	was not meant to cover:

	* both switches are on (the suite master switch and the gate's own);
	* the schema has landed;
	* the Opportunity is Closed Won;
	* ``custom_handoff_gate_applies`` is set — i.e. it transitioned into Closed
	  Won *after* this feature shipped. The pre-existing backlog (227 deals at
	  the time of writing) is deliberately exempt; see
	  ``patches/ensure_handoff_gate_fields``;
	* and no hand-off meeting has been booked, recorded or skipped. Booked is
	  enough (v1.263.0) — see the module docstring for why the gate moved off
	  "recorded".
	"""
	if not opportunity:
		return None

	# Schema guard FIRST, then the switches. This function is the first thing on
	# Project before_insert, so anything it raises blocks every project creation
	# on the site — and it is a process control, not a security control. Letting
	# one project through while the schema or the Settings Single is momentarily
	# unreadable is much cheaper than stopping all of them, so it fails open.
	try:
		if not _has_gate_fields():
			return None
		if not process_automation_enabled() or not handoff_gate_enabled():
			return None
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Hand-off gate: switch read failed")
		return None

	row = frappe.db.get_value(
		"Opportunity",
		opportunity,
		[
			"name",
			"status",
			"custom_handoff_gate_applies",
			"custom_handoff_meeting_held",
			"custom_handoff_event",
		],
		as_dict=True,
	)
	if not row:
		return None
	if row.status != WON_STATUS:
		return None
	if not cint(row.custom_handoff_gate_applies):
		return None
	if cint(row.custom_handoff_meeting_held):
		return None
	if row.custom_handoff_event:
		# A meeting is on the calendar. Keying on the stored link rather than on
		# the Event still existing is deliberate: deleting the Event is not a way
		# to un-book a hand-off, and a gate that re-closes behind a project that
		# already exists would strand the deal with no button that helps.
		return None
	return _(GATE_MESSAGE)


def throw_if_handoff_missing(opportunity):
	"""Refuse project creation when the hand-off is unrecorded. No-op otherwise."""
	reason = handoff_block_reason(opportunity)
	if reason:
		frappe.throw(reason, title=_("Hand-Off Required"))


# ---------------------------------------------------------------------------
# Attendee resolution
# ---------------------------------------------------------------------------


def _role_holder_emails(role):
	"""Enabled System Users holding ``role``, as addresses.

	A Role that does not exist is skipped rather than raising — "Account
	Executive" is a Select value on Process Step Template, not a real Role on
	this site, and configuration is allowed to name one that has not been created
	yet.
	"""
	if not role or not frappe.db.exists("Role", role):
		return []
	holders = frappe.get_all(
		"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent"
	)
	if not holders:
		return []
	users = frappe.get_all(
		"User",
		filters={"name": ("in", holders), "enabled": 1, "user_type": "System User"},
		pluck="name",
	)
	return [user for user in users if user not in ("Administrator", "Guest")]


def _configured_rows():
	"""``{function: [row, ...]}`` from the settings table."""
	rows = {function: [] for function in FUNCTIONS}
	try:
		configured = _settings().get("handoff_attendees") or []
	except Exception:
		configured = []
	for row in configured:
		if row.get("function") in rows:
			rows[row.get("function")].append(row)
	return rows


def _dedupe(addresses):
	"""Order-preserving de-dupe of valid addresses (case-insensitive)."""
	seen = set()
	out = []
	for address in addresses:
		address = (address or "").strip()
		if not address:
			continue
		key = address.lower()
		if key in seen:
			continue
		try:
			validate_email_address(address, throw=True)
		except Exception:
			continue
		seen.add(key)
		out.append(address)
	return out


@frappe.whitelist()
def resolve_attendees(opportunity=None):
	"""Suggested hand-off attendees by function — Sales, Production, Billing.

	Resolution order per configured row: an explicit ``email`` wins, otherwise
	every holder of ``role``. Sales additionally picks up the deal's own owner,
	which is the whole point of inviting "Sales" rather than a distribution list.
	Everything returned is a suggestion: the dialog prefills it and the user can
	edit all three before sending.
	"""
	if opportunity and not frappe.has_permission("Opportunity", "read", doc=opportunity):
		frappe.throw(_("Not permitted to read this Opportunity."), frappe.PermissionError)

	configured = _configured_rows()
	resolved = {}
	for function in FUNCTIONS:
		addresses = []
		if function == "Sales" and opportunity:
			# The AE who owns the deal, ahead of any list — they are the one
			# person who cannot usefully be represented by a group address.
			owner = frappe.db.get_value("Opportunity", opportunity, "opportunity_owner")
			if owner:
				addresses.append(owner)
		for row in configured[function]:
			if row.get("email"):
				addresses.append(row.get("email"))
			else:
				addresses.extend(_role_holder_emails(row.get("role")))
		if not configured[function]:
			addresses.append(FALLBACK_ATTENDEES[function])
		resolved[function] = _dedupe(addresses)
	return resolved


@frappe.whitelist()
def attendee_options():
	"""Addresses the meeting dialog offers in its attendee pickers.

	Enabled desk users, plus every address the hand-off configuration names
	(explicit rows, the holders of the configured Roles, and the fallbacks). These
	are *suggestions only* — the dialog's attendee fields stay free text, so an
	address nobody has ever entered before is still perfectly valid to type. The
	list exists because typing ``firstname.lastname@sapphirefountains.com`` from
	memory is how an invite quietly goes to nobody.
	"""
	if not frappe.has_permission("Opportunity", "read"):
		frappe.throw(_("Not permitted."), frappe.PermissionError)

	addresses = frappe.get_all(
		"User",
		filters={"enabled": 1, "user_type": "System User"},
		pluck="name",
	)
	addresses = [user for user in addresses if user not in ("Administrator", "Guest")]

	for function, rows in _configured_rows().items():
		for row in rows:
			if row.get("email"):
				addresses.append(row.get("email"))
			else:
				addresses.extend(_role_holder_emails(row.get("role")))
		if not rows:
			addresses.append(FALLBACK_ATTENDEES[function])

	return sorted(_dedupe(addresses), key=str.lower)


@frappe.whitelist()
def project_meeting_attendees(project):
	"""Attendees for the step-7 launch meeting (the dialog's prefill)."""
	if not frappe.has_permission("Project", "read", doc=project):
		frappe.throw(_("Not permitted to read this Project."), frappe.PermissionError)
	return resolve_project_attendees(project)


@frappe.whitelist(methods=["POST"])
def schedule_project_meeting(project, starts_on=None, attendees=None, duration_minutes=None):
	"""Book (or move) the project launch meeting and invite the team.

	The same act as :func:`schedule_handoff_meeting`, one step later and hung off
	a Project instead of an Opportunity — so it shares the dialog, the Event
	shape and the invite. Kept as its own endpoint rather than overloading the
	first with a doctype argument: the permission check differs (Project write,
	not Opportunity write), and collapsing them would make that easy to get wrong.

	The booked Event is linked from ``Project.custom_launch_event`` (v1.733.0),
	and booking again moves it (:func:`_launch_event`).
	"""
	doc = frappe.get_doc("Project", project)
	if not doc.has_permission("write"):
		frappe.throw(_("Not permitted to modify this Project."), frappe.PermissionError)

	addresses = _parse_attendees(attendees)
	if not addresses:
		addresses = _parse_attendees(resolve_project_attendees(project))
	if not addresses:
		frappe.throw(_("No attendees could be resolved for this project."))

	start = _meeting_start(starts_on)
	minutes = cint(duration_minutes) or DEFAULT_DURATION_MINUTES
	end = add_to_date(start, minutes=minutes)

	label = doc.get("project_name") or doc.name
	link = get_url_to_form("Project", doc.name)
	subject = _("Project Launch Meeting — {0}").format(label)

	def record(event, rescheduled):
		if _has_launch_event_field():
			doc.db_set(LAUNCH_EVENT_FIELD, event.name, update_modified=False)
		doc.add_comment(
			"Comment",
			(
				_("Project launch meeting moved to {0} with {1}.")
				if rescheduled
				else _("Project launch meeting scheduled for {0} with {1}.")
			).format(frappe.utils.format_datetime(start), ", ".join(addresses)),
		)

	booked = _book_meeting(
		existing=_launch_event(doc.name, doc.get(LAUNCH_EVENT_FIELD)),
		subject=subject,
		starts_on=start,
		ends_on=end,
		attendees=addresses,
		label=label,
		link=link,
		purpose=_("Project launch for {0}.").format(label),
		reference_doctype="Project",
		reference_docname=doc.name,
		record=record,
	)
	return _booking_response(booked, start, addresses, attendees)


@frappe.whitelist()
def project_handoff_context(project):
	"""What the Project's progress bar needs beyond its own child rows.

	The 7-business-day launch deadline (which lives on the Opportunity, not the
	Project) and which flow the invoice step's button should run. One call rather
	than a boot flag for the latter: an operator flipping the setting should see
	the button change on their next page load, not their next login.
	"""
	if not frappe.has_permission("Project", "read", doc=project):
		frappe.throw(_("Not permitted to read this Project."), frappe.PermissionError)

	row = frappe.db.get_value("Project", project, ["name", "custom_opportunity"], as_dict=True)
	deadline = launch_deadline_for_project(row) if row else None
	try:
		flow = _settings().get("handoff_invoice_flow")
	except Exception:
		flow = None
	return {
		"launch_deadline": str(deadline) if deadline else None,
		"invoice_flow": flow or "Manual Billing Email",
		# The booked launch meeting, for step 7's card: when, and its Meet link.
		# No Google call; the guest list is fetched when someone asks for it.
		"launch_meeting": handoff_calendar.meeting_summary(
			_launch_event(
				project,
				frappe.db.get_value("Project", project, LAUNCH_EVENT_FIELD) if _has_launch_event_field() else None,
			)
		),
	}


def resolve_project_attendees(project):
	"""Attendees for the step-7 project launch meeting: the project team.

	The PM (``custom_project_owner``) plus everyone with an open assignment on the
	project, then the configured Production/Billing lists so the launch meeting
	reaches the same functions the hand-off did.
	"""
	doc = frappe.db.get_value(
		"Project", project, ["name", "custom_project_owner", "custom_opportunity"], as_dict=True
	)
	if not doc:
		return {function: [] for function in FUNCTIONS}

	team = []
	if doc.custom_project_owner:
		user_id = frappe.db.get_value("Employee", doc.custom_project_owner, "user_id")
		if user_id:
			team.append(user_id)
	team.extend(
		frappe.get_all(
			"ToDo",
			filters={"reference_type": "Project", "reference_name": project, "status": "Open"},
			pluck="allocated_to",
		)
	)

	resolved = resolve_attendees(doc.custom_opportunity if doc.custom_opportunity else None)
	resolved["Sales"] = _dedupe(team + resolved.get("Sales", []))
	return resolved


# ---------------------------------------------------------------------------
# Billing routing and invoice terms (step 4)
# ---------------------------------------------------------------------------

#: The invoice terms, carried on **both** Opportunity and Project under the same
#: fieldnames. The Opportunity is where Sales agrees them; the Project's copy is
#: seeded from it at creation and, once edited, wins — the PM is the one holding
#: the deal by the time step 4 comes round.
BILLING_EMAIL_FIELD = "custom_billing_email"
FIRST_INVOICE_PERCENTAGE_FIELD = "custom_first_invoice_percentage"

#: The Currency field the first-invoice percentage is a percentage *of*, per
#: doctype. Both are the sell price, not the cost.
AMOUNT_FIELD = {"Project": "custom_project_dollar_amount", "Opportunity": "opportunity_amount"}


def _billing_terms_row(doctype, name):
	"""``(billing_email, first_invoice_percentage, amount)`` off one record.

	All three blank when the record or the columns are missing. Guarded on the
	columns rather than on the values because ``doc_events`` and the desk mapper
	both run during ERPNext's own test bootstrap, before this app's Custom Fields
	exist — a missing column has to read as "not configured", not raise.
	"""
	if not name:
		return None, None, None
	fields = [BILLING_EMAIL_FIELD, FIRST_INVOICE_PERCENTAGE_FIELD]
	try:
		if not all(frappe.db.has_column(doctype, field) for field in fields):
			return None, None, None
		amount_field = AMOUNT_FIELD.get(doctype)
		if amount_field and frappe.db.has_column(doctype, amount_field):
			fields = [*fields, amount_field]
		else:
			amount_field = None
		row = frappe.db.get_value(doctype, name, fields, as_dict=True)
	except Exception:
		return None, None, None
	if not row:
		return None, None, None
	return (
		row.get(BILLING_EMAIL_FIELD),
		row.get(FIRST_INVOICE_PERCENTAGE_FIELD),
		row.get(amount_field) if amount_field else None,
	)


def billing_terms(project=None, opportunity=None):
	"""The step-4 invoice terms for a project: address, percentage, and base.

	Resolved field by field, Project first and Opportunity as the fallback —
	*not* whole-record, because a Project created through the desk mapper carries
	neither field (ERPNext's own mapping table does not know about them) while its
	Opportunity carries both, and a Project whose PM has set only the percentage
	must still inherit the address.

	``opportunity`` is looked up from ``Project.custom_opportunity`` when not
	given; pass it to save the read, or on its own to resolve terms for a deal
	that has no project yet.
	"""
	email = percentage = amount = None
	if project:
		email, percentage, amount = _billing_terms_row("Project", project)
		if opportunity is None:
			try:
				opportunity = frappe.db.get_value("Project", project, "custom_opportunity")
			except Exception:
				opportunity = None
	# Falsy, not ``is None``: frappe declares Percent and Currency columns NOT NULL
	# DEFAULT 0, so an unfilled percentage reads 0.0 off a real site and None only
	# off a dict. Keying the fallback on None would make it fire in tests and
	# never in production — the Opportunity's terms would be silently unreachable
	# on every project that has an amount and an address.
	if opportunity and not (email and percentage and amount):
		opp_email, opp_percentage, opp_amount = _billing_terms_row("Opportunity", opportunity)
		email = email or opp_email
		percentage = percentage or opp_percentage
		amount = amount or opp_amount
	return {
		"billing_email": (email or "").strip() or None,
		"first_invoice_percentage": flt(percentage) or None,
		"amount": flt(amount) or None,
	}


def billing_recipients(project=None, opportunity=None, billing_email=None):
	"""Where the step-4 "create the accounting project & invoice" note is sent.

	An explicit **Billing Email** on the Project (or, failing that, the
	Opportunity) is an override and replaces the list — that is the whole point
	of the field, and the composer shows the addresses for editing before
	anything is sent. With the field blank it falls through to the configured
	**Billing** attendee rows, and then to ``billing@sapphirefountains.com``, so
	the default route is unchanged from before the field existed.

	Accepts several addresses in the one field, comma- or semicolon-separated.

	The fallback deliberately reads the settings directly rather than going
	through :func:`resolve_attendees`, which permission-checks the Opportunity:
	the PM clicking this button on a Project need not be able to read the deal,
	and the Billing list does not depend on it anyway.
	"""
	if billing_email is None:
		billing_email = billing_terms(project=project, opportunity=opportunity)["billing_email"]
	if billing_email:
		explicit = _dedupe(_split_addresses(billing_email))
		if explicit:
			return explicit
		# A typo'd address is worse than no override: it would silently send the
		# hand-off note nowhere. Fall through to the configured route instead.
	return _configured_billing()


def _split_addresses(value):
	"""One free-text address field -> a list. Commas, semicolons, newlines."""
	return [part for part in re.split(r"[,;\n]", str(value or "")) if part.strip()]


def _configured_billing():
	"""The Billing attendee rows, or the fallback address when none are set."""
	rows = _configured_rows()["Billing"]
	addresses = []
	for row in rows:
		if row.get("email"):
			addresses.append(row.get("email"))
		else:
			addresses.extend(_role_holder_emails(row.get("role")))
	if not rows:
		addresses.append(FALLBACK_ATTENDEES["Billing"])
	return _dedupe(addresses)


@frappe.whitelist()
def billing_notice_context(project):
	"""Everything the step-4 composer prefills itself with, in one call.

	The button opens a dialog on a click, so the round trips are visible: this
	returns the recipients *and* the invoice terms rather than making the client
	resolve attendees and then read two fields off two doctypes.

	``first_invoice_amount`` is the money the percentage works out to, computed
	here so the note carries a figure Billing can invoice against rather than a
	percentage they have to apply themselves. It is ``None`` when either half is
	missing — a percentage of an unknown amount is worse than silence.
	"""
	if not frappe.has_permission("Project", "read", doc=project):
		frappe.throw(_("Not permitted to read this Project."), frappe.PermissionError)

	terms = billing_terms(project=project)
	opportunity = None
	try:
		opportunity = frappe.db.get_value("Project", project, "custom_opportunity")
	except Exception:
		opportunity = None

	percentage = terms["first_invoice_percentage"]
	amount = terms["amount"]
	return {
		"recipients": billing_recipients(opportunity=opportunity, billing_email=terms["billing_email"]),
		"first_invoice_percentage": percentage,
		"project_amount": amount,
		"first_invoice_amount": (
			flt(flt(amount) * flt(percentage) / 100.0, 2) if percentage and amount else None
		),
	}


# ---------------------------------------------------------------------------
# Slot suggestion
# ---------------------------------------------------------------------------


def next_business_slot(reference=None):
	"""The default proposed meeting time: next business day, 09:00 site time.

	Uses the same working-day helper as the SLA maths (so the configured Holiday
	List is honoured), then pins the hour into the working day. Deliberately a
	*suggestion* — the dialog lets the user move it.
	"""
	base = get_datetime(reference) if reference else now_datetime()
	slot = add_working_days(base, 1, holiday_list=_handoff_holiday_list())
	return slot.replace(hour=WORKDAY_START_HOUR, minute=0, second=0, microsecond=0)


def _handoff_holiday_list():
	return frappe.db.get_single_value("ERPNext Enhancements Settings", "handoff_holiday_list")


def _meeting_start(starts_on):
	"""The meeting's start, or the default slot. Refuses a time that has already passed.

	Both are site-local wall-clock times (America/Denver on prod), and so is what
	the dialog sends: every user on the site has the site's time zone, so v16's
	Datetime control converts nothing. EV00456's 01:30 was therefore not a time-zone
	shift. It was booked at 09:21 for 01:30 that same morning, and the dialog's own
	default would have been 09:30, so the time was typed or picked on the 24-hour
	clock as "1:30" for 1:30 PM. Nothing stopped a meeting from being booked in the
	past, and an invite for a meeting that is already over still went out, so
	that is what is refused now.
	"""
	if not starts_on:
		return next_business_slot()
	start = get_datetime(starts_on)
	if start < add_to_date(now_datetime(), minutes=-PAST_GRACE_MINUTES):
		frappe.throw(
			_(
				"{0} has already passed. Times use the 24-hour clock, so 1:30 PM is 13:30. Pick a time from now on."
			).format(frappe.utils.format_datetime(start)),
			title=_("That time has passed"),
		)
	return start


# ---------------------------------------------------------------------------
# The meeting
# ---------------------------------------------------------------------------


def _participant_reference(address):
	"""``(reference_doctype, reference_docname)`` for an Event Participants row.

	``Event Participants`` marks *both* reference fields ``reqd`` — ``email`` is
	only an optional extra — so a group address like ``production@`` simply
	cannot be expressed as a participant row. Those attendees still receive the
	invite (the email is what actually matters); they just do not appear in the
	Event's participants grid. Returns ``None`` when nothing links.
	"""
	employee = frappe.db.get_value("Employee", {"user_id": address, "status": "Active"}, "name")
	if employee:
		return "Employee", employee
	contact = frappe.db.get_value("Contact", {"email_id": address}, "name")
	if contact:
		return "Contact", contact
	return None


def _meeting_description(label, link, attendees, purpose=None):
	"""The Event's description. The attendee line is also how a later re-schedule
	or Skip finds who the *email* invite went to (:func:`_description_addresses`):
	Event Participants cannot hold a group address, so it is the only record."""
	purpose = purpose or _("Closed-Won hand-off for {0}.").format(label)
	lines = [
		f"<p>{frappe.utils.escape_html(purpose)}</p>",
		f"<p><a href='{link}'>{frappe.utils.escape_html(link)}</a></p>",
		f"<p><b>{frappe.utils.escape_html(_('Attendees'))}:</b> "
		f"{frappe.utils.escape_html(', '.join(attendees))}</p>",
	]
	return "".join(lines)


def _create_event(subject, starts_on, ends_on, description, attendees, reference_doctype, reference_docname):
	"""Insert the calendar Event and link it back to its source document.

	Inserted with ``ignore_permissions`` on purpose: ``Event`` on this site grants
	create only to System Manager and Finance Team, so the Sales user clicking the
	button cannot insert one under their own permissions. The caller has already
	checked *write on the source document*, which is the permission that actually
	means "you may run this process step".
	"""
	event = frappe.new_doc("Event")
	event.subject = subject
	event.event_category = "Meeting"
	event.event_type = "Private"
	event.status = "Open"
	event.starts_on = starts_on
	event.ends_on = ends_on
	event.description = description
	event.reference_doctype = reference_doctype
	event.reference_docname = reference_docname

	_add_participants(event, attendees)
	event.flags.ee_handoff_calendar = True
	event.insert(ignore_permissions=True)
	return event


def _add_participants(event, attendees):
	"""The participants grid: every attendee an Employee or Contact stands behind.

	A grid row, not the guest list. Google's guest list holds every address,
	group addresses included; this grid is only what ERPNext can link.
	"""
	for address in attendees:
		reference = _participant_reference(address)
		if not reference:
			continue
		event.append(
			"event_participants",
			{"reference_doctype": reference[0], "reference_docname": reference[1], "email": address},
		)


def _description_addresses(event):
	"""The addresses in the Event's description: who an email invite went to.

	:func:`_meeting_description` writes them; the link line beside them has no
	``@`` in it. Read rather than stored because nothing else can hold them.
	"""
	text = str(getattr(event, "description", None) or "")
	return _dedupe(re.findall(r"[^\s,;<>\"']+@[^\s,;<>\"']+", text))


def _invite_uid(event):
	"""The ``.ics`` UID, the same one every invite for this Event has used."""
	return f"{frappe.scrub(event.name)}@{frappe.local.site}"


def _organizer_address(event):
	"""Who an email invite says it is from: whoever first booked the meeting.

	The Event's owner, not whoever clicks now. Every invite for one meeting shares
	a UID, and a re-schedule or Skip that named a different ORGANIZER under it is
	an update from a stranger, which Outlook may ignore.
	"""
	user = getattr(event, "owner", None) or frappe.session.user
	try:
		return frappe.db.get_value("User", user, "email") or user
	except Exception:
		return user


def _send_invite(event, attendees, subject, label, link, purpose=None, method="REQUEST"):
	"""Email the invite, as a ``METHOD:REQUEST`` calendar invite (v1.733.0).

	The **last resort**: sent only when no Google Calendar could organize the
	meeting (:func:`handoff_calendar.deliver`). Until v1.733.0 this was the only
	invite and it was ``METHOD:PUBLISH``, a file to add to your own calendar, so
	everyone got a private copy with no guests and no RSVP. A REQUEST names the
	clicker as ORGANIZER and every address as an ATTENDEE, so a mail client shows
	one shared meeting to accept or decline. The UID is stable and SEQUENCE grows,
	so a re-scheduled invite replaces the earlier one. Answers go back to the
	organizer by email; nothing here records them, which is the Google path's job.

	``method="CANCEL"`` withdraws it (Skip, or moving to Google).

	The calendar part is sent as ``text/calendar; method=...``: Outlook decides
	whether an attachment is an invite from that header, not from the file.

	Failures are logged and swallowed: the Event exists and the step is recorded,
	and losing the email must not roll that back.
	"""
	if not attendees:
		return False
	from erpnext_enhancements.travel_management.ics import build_ics

	purpose = purpose or _("Closed-Won hand-off for {0}.").format(label)
	cancelling = method == "CANCEL"
	try:
		ics = build_ics(
			[
				{
					"uid": _invite_uid(event),
					"summary": event.subject,
					"start": event.starts_on,
					"end": event.ends_on,
					"description": purpose,
					"url": link,
					# Seconds since the epoch: only ever grows, and needs nothing stored.
					"sequence": int(get_datetime(now_datetime()).timestamp()),
					"organizer": _organizer_address(event),
					"attendees": list(attendees),
					"status": "CANCELLED" if cancelling else None,
				}
			],
			method=method,
		)
		intro = (
			_("This meeting has been cancelled: {0}").format(purpose)
			if cancelling
			else _("You are invited: {0}").format(purpose)
		)
		frappe.sendmail(
			recipients=list(attendees),
			subject=_("Cancelled: {0}").format(subject) if cancelling else subject,
			message=email_style.wrap(
				email_style.p(intro)
				+ email_style.kv([(_("When"), frappe.utils.format_datetime(event.starts_on))])
				+ email_style.button(link, _("Open in ERPNext")),
				title=subject,
				eyebrow=_("Meeting"),
			),
			attachments=[
				{
					"fname": f"{frappe.scrub(event.name)}.ics",
					"fcontent": ics,
					"content_type": f"text/calendar; method={method}",
				}
			],
			reference_doctype=event.reference_doctype,
			reference_name=event.reference_docname,
		)
		return True
	except Exception:
		frappe.log_error(title="Hand-off meeting invite failed", message=frappe.get_traceback())
		return False


def _open_event(name):
	"""``name`` if it is an Event a re-schedule should move, else ``None``.

	A Cancelled, Closed or Completed Event, or one somebody deleted, gets a fresh
	booking instead: bringing a cancelled meeting back to life is not what
	"schedule" means.
	"""
	if not name:
		return None
	status = frappe.db.get_value("Event", name, "status")
	if not status or status in ("Cancelled", "Closed", "Completed"):
		return None
	return name


#: Project's link to its launch-meeting Event (v1.733.0), the twin of
#: ``Opportunity.custom_handoff_event``. A Custom Field in fixtures/custom_field.json.
LAUNCH_EVENT_FIELD = "custom_launch_event"


def _has_launch_event_field():
	"""Whether the Custom Field has landed. ``doc_events`` and the bench-free stubs
	run before migrate adds it, and a ``db_set`` on a missing column raises."""
	try:
		return bool(frappe.db.has_column("Project", LAUNCH_EVENT_FIELD))
	except Exception:
		return False


def _launch_event(project, linked=None):
	"""The Project's open launch-meeting Event, or ``None``.

	``linked`` is ``Project.custom_launch_event``, which every booking since
	v1.733.0 sets, and wins while it is open. A Project booked before the field
	existed has no link, so the fallback is the newest open Event referencing the
	Project whose subject is the launch meeting's own. That fallback is fragile (a
	renamed Event is missed), which is why the link exists.
	"""
	if not project:
		return None
	if linked:
		return _open_event(linked)
	prefix = _("Project Launch Meeting — {0}").format("")
	names = frappe.get_all(
		"Event",
		filters={
			"reference_doctype": "Project",
			"reference_docname": project,
			"status": ("not in", ("Cancelled", "Closed", "Completed")),
			"subject": ("like", f"{prefix}%"),
		},
		pluck="name",
		order_by="creation desc",
		limit=1,
	)
	return names[0] if names else None


def _move_event(name, subject, starts_on, ends_on, description, attendees):
	"""Re-schedule: the same Event gets the new time, subject and participants."""
	event = frappe.get_doc("Event", name)
	event.subject = subject
	event.starts_on = starts_on
	event.ends_on = ends_on
	event.description = description
	event.set("event_participants", [])
	_add_participants(event, attendees)
	event.flags.ee_handoff_calendar = True
	event.save(ignore_permissions=True)
	return event


def _calendar_text(purpose, link):
	"""The Google event's description: what it is, and where in ERPNext."""
	return f"{purpose}\n\n{_('Open in ERPNext')}: {link}"


def _book_meeting(
	*,
	existing,
	subject,
	starts_on,
	ends_on,
	attendees,
	label,
	link,
	purpose,
	reference_doctype,
	reference_docname,
	record=None,
):
	"""Create or move the meeting's Event, then invite: Google first, email only if not.

	Returns ``{"event", "rescheduled", "delivery", "invited"}``. Exactly one invite
	goes out per booking. When Google sends it, no email does. When an Event whose
	earlier invite went by email moves onto Google, that email invite is withdrawn
	with a CANCEL, so nobody keeps both copies.

	``record(event, rescheduled)`` writes the source document's side (its link to
	the Event, its comment). It runs **before** Google is called, so the invite is
	the last thing to happen and the fewest writes can fail after it; a rollback
	after it is covered by ``handoff_calendar._undo_on_rollback``.
	"""
	description = _meeting_description(label, link, attendees, purpose=purpose)
	emailed_before = []
	if existing:
		previous = frappe.get_doc("Event", existing)
		if not previous.get("google_calendar_event_id"):
			emailed_before = _description_addresses(previous)
		event = _move_event(existing, subject, starts_on, ends_on, description, attendees)
	else:
		event = _create_event(
			subject=subject,
			starts_on=starts_on,
			ends_on=ends_on,
			description=description,
			attendees=attendees,
			reference_doctype=reference_doctype,
			reference_docname=reference_docname,
		)

	if record is not None:
		record(event, bool(existing))
	delivery = handoff_calendar.deliver(event, attendees, _calendar_text(purpose, link))
	if delivery["calendar_path"] == handoff_calendar.PATH_EMAIL:
		invited = _send_invite(event, attendees, subject, label, link, purpose=purpose)
		# Still by email: whoever was dropped from the list gets the cancellation,
		# or their calendar keeps a meeting they are no longer in.
		kept = {address.lower() for address in attendees}
		dropped = [address for address in emailed_before if address.lower() not in kept]
		if dropped:
			_send_invite(event, dropped, subject, label, link, purpose=purpose, method="CANCEL")
	else:
		invited = True
		if emailed_before:
			_send_invite(event, emailed_before, subject, label, link, purpose=purpose, method="CANCEL")
	return {"event": event, "rescheduled": bool(existing), "delivery": delivery, "invited": invited}


def _booking_response(booked, start, addresses, requested):
	"""What both schedule endpoints return. ``calendar_path`` says which way it went."""
	delivery = booked["delivery"]
	return {
		"event": booked["event"].name,
		"starts_on": str(start),
		"attendees": addresses,
		"invited": booked["invited"],
		"not_invited": _not_invited(requested),
		"rescheduled": booked["rescheduled"],
		"calendar_path": delivery["calendar_path"],
		"meet_link": delivery.get("meet_link"),
		"html_link": delivery.get("html_link"),
		"organizer": delivery.get("organizer"),
		"warnings": delivery.get("warnings") or [],
	}


def _cancel_meeting(event_name):
	"""Cancel a booked meeting: its invite (Google or email) and the Event itself.

	Never raises — it runs after the step it belongs to has been recorded, and a
	Google outage must not turn a recorded Skip into an error. Returns what
	happened, for the response, or ``None`` when there was nothing to cancel.
	"""
	if not event_name:
		return None
	try:
		event = frappe.get_doc("Event", event_name)
	except Exception:
		return None
	if event.get("status") == "Cancelled":
		return {"event": event_name, "already": True}
	try:
		outcome = handoff_calendar.cancel(event)
		if not outcome.get("google"):
			emailed = _description_addresses(event)
			if emailed:
				reference_doctype = event.get("reference_doctype")
				reference = event.get("reference_docname") or ""
				link = get_url_to_form(reference_doctype, reference) if reference_doctype else ""
				_send_invite(
					event, emailed, event.subject, reference, link, purpose=event.subject, method="CANCEL"
				)
		event.status = "Cancelled"
		event.flags.ee_handoff_calendar = True
		event.save(ignore_permissions=True)
		return {
			"event": event_name,
			"calendar_path": "google" if outcome.get("google") else handoff_calendar.PATH_EMAIL,
			"cancelled": bool(outcome.get("cancelled") or not outcome.get("google")),
			"warning": outcome.get("warning"),
		}
	except Exception:
		frappe.log_error(title="Hand-off meeting: cancel failed", message=frappe.get_traceback())
		return {
			"event": event_name,
			"cancelled": False,
			"warning": _("The meeting could not be cancelled; see the Error Log."),
		}


@frappe.whitelist(methods=["POST"])
def schedule_handoff_meeting(opportunity, starts_on=None, attendees=None, duration_minutes=None):
	"""Book (or move) the hand-off meeting and invite Sales, Production and Billing.

	``attendees`` is whatever the dialog ended up with (a list, or a
	comma/newline-separated string over HTTP); when omitted the configured
	defaults are resolved server-side, so the endpoint is usable without the
	dialog. Does **not** mark the step complete — holding the meeting and having
	held it are different facts, and the audit was about the difference.

	Booking again while a meeting is open **moves** it (v1.733.0): the same Event
	and the same Google invite change time and guests. Until then each re-schedule
	made a second Event and left the first invite on everyone's calendar.
	"""
	doc = frappe.get_doc("Opportunity", opportunity)
	if not doc.has_permission("write"):
		frappe.throw(_("Not permitted to modify this Opportunity."), frappe.PermissionError)

	addresses = _parse_attendees(attendees)
	if not addresses:
		resolved = resolve_attendees(opportunity)
		addresses = _dedupe([a for function in FUNCTIONS for a in resolved.get(function, [])])
	if not addresses:
		frappe.throw(
			_("No hand-off attendees could be resolved. Set them in ERPNext Enhancements Settings.")
		)

	start = _meeting_start(starts_on)
	minutes = cint(duration_minutes) or DEFAULT_DURATION_MINUTES
	end = add_to_date(start, minutes=minutes)

	label = doc.get("customer_name") or doc.get("party_name") or doc.name
	link = get_url_to_form("Opportunity", doc.name)
	subject = _("Hand-Off Meeting — {0}").format(label)

	def record(event, rescheduled):
		doc.db_set("custom_handoff_event", event.name, update_modified=False)
		doc.add_comment(
			"Comment",
			(
				_("Hand-off meeting moved to {0} with {1}.")
				if rescheduled
				else _("Hand-off meeting scheduled for {0} with {1}.")
			).format(frappe.utils.format_datetime(start), ", ".join(addresses)),
		)

	booked = _book_meeting(
		existing=_open_event(doc.get("custom_handoff_event")),
		subject=subject,
		starts_on=start,
		ends_on=end,
		attendees=addresses,
		label=label,
		link=link,
		purpose=_("Closed-Won hand-off for {0}.").format(label),
		reference_doctype="Opportunity",
		reference_docname=doc.name,
		record=record,
	)
	return _booking_response(booked, start, addresses, attendees)


def _attendee_entries(attendees):
	"""Accept a list, a JSON array, or a comma/newline-separated string."""
	if not attendees:
		return []
	if isinstance(attendees, str):
		try:
			attendees = frappe.parse_json(attendees)
		except Exception:
			attendees = attendees.replace("\n", ",").split(",")
	if isinstance(attendees, dict):
		attendees = [a for value in attendees.values() for a in (value or [])]
	return list(attendees)


def _parse_attendees(attendees):
	"""The valid, de-duplicated addresses in ``attendees``."""
	return _dedupe(_attendee_entries(attendees))


def _not_invited(attendees):
	"""Entries in ``attendees`` that :func:`_dedupe` drops for not being an address.

	Returned by both schedule endpoints so the dialog can say who was left off.
	The dialog checks addresses before submit, but with the browser's regex, which
	is looser than ``validate_email_address`` (an accented or quoted local part, an
	IP literal, a hyphen at the edge of a domain label), so without this a few
	shapes still vanished from the invite while the alert said it was sent.
	"""
	rejected = []
	for entry in _attendee_entries(attendees):
		entry = (entry or "").strip()
		if not entry:
			continue
		try:
			validate_email_address(entry, throw=True)
		except Exception:
			rejected.append(entry)
	return rejected


# ---------------------------------------------------------------------------
# Recording the step
# ---------------------------------------------------------------------------


def _stamp_handoff(doc, skip_reason=None):
	"""Write the completion stamps. Server clock and server session, always.

	``db_set`` rather than ``save``: these are read-only fields on a document the
	user may not otherwise be allowed to write, and going through ``save`` would
	re-run the whole Opportunity validation chain for what is a single-fact
	stamp.
	"""
	now = now_datetime()
	doc.db_set(
		{
			"custom_handoff_meeting_held": 1,
			"custom_handoff_meeting_on": now,
			"custom_handoff_meeting_by": frappe.session.user,
			"custom_handoff_skip_reason": skip_reason,
		},
		update_modified=False,
	)
	_mirror_onto_project(doc.name, now, frappe.session.user, skip_reason)
	return now


def _mirror_onto_project(opportunity, when, by, skip_reason):
	"""Carry the recorded hand-off onto a Project that already exists.

	Before v1.263.0 this could not happen: no project could exist until the
	hand-off was recorded, so ``_append_steps`` always found the completion
	waiting for it and seeded step 2 done. Now that booking the meeting opens the
	gate, the project is usually created *first* and its step 2 row sits Pending —
	so recording the meeting here has to reach across and close it, or the tracker
	nags forever about a meeting that already happened.

	Failures are logged, never raised: the stamp on the Opportunity is the record
	of the hand-off, and losing the mirror must not undo it.
	"""
	try:
		from erpnext_enhancements.process_steps import record_handoff_on_project

		record_handoff_on_project(opportunity, when=when, by=by, skip_reason=skip_reason)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Hand-off: mirror onto project failed")


@frappe.whitelist(methods=["POST"])
def mark_handoff_complete(opportunity):
	"""Record that the hand-off meeting happened. This is what opens the gate."""
	doc = frappe.get_doc("Opportunity", opportunity)
	if not doc.has_permission("write"):
		frappe.throw(_("Not permitted to modify this Opportunity."), frappe.PermissionError)
	if not _has_gate_fields():
		frappe.throw(_("The hand-off fields are not available yet — run migrations first."))
	if cint(doc.get("custom_handoff_meeting_held")):
		return {"already": True, "on": str(doc.get("custom_handoff_meeting_on") or "")}

	stamped = _stamp_handoff(doc)
	doc.add_comment("Comment", _("Hand-off meeting recorded (PRO-0204 step 2)."))
	return {"already": False, "on": str(stamped), "by": frappe.session.user}


@frappe.whitelist(methods=["POST"])
def skip_handoff(opportunity, reason):
	"""Skip the hand-off meeting, on the record, with a reason.

	System Manager only, and the reason is mandatory. The point is not to make
	skipping hard — sometimes a deal genuinely does not need a meeting — but to
	make it *impossible to do silently*. The reason is carried onto the Project's
	step 2 row prefixed ``[SKIPPED]``, so it shows up in the tracker and the
	compliance report rather than looking like a completion.
	"""
	if "System Manager" not in frappe.get_roles():
		frappe.throw(
			_("Only a System Manager can skip the hand-off meeting."), frappe.PermissionError
		)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required to skip the hand-off meeting."))

	doc = frappe.get_doc("Opportunity", opportunity)
	if not _has_gate_fields():
		frappe.throw(_("The hand-off fields are not available yet — run migrations first."))
	if cint(doc.get("custom_handoff_meeting_held")):
		return {"already": True}

	_stamp_handoff(doc, skip_reason=reason)
	doc.add_comment("Comment", _("Hand-off meeting SKIPPED by {0}: {1}").format(frappe.session.user, reason))
	# A skipped meeting is not going to happen, so its invite comes off everyone's
	# calendar. After the stamp, and unable to raise: the skip is the record.
	cancelled = _cancel_meeting(doc.get("custom_handoff_event"))
	return {"already": False, "reason": reason, "meeting": cancelled}


# ---------------------------------------------------------------------------
# Form state (client)
# ---------------------------------------------------------------------------


@frappe.whitelist()
def handoff_state(opportunity):
	"""Everything the Opportunity form needs to decide which button to show."""
	if not frappe.has_permission("Opportunity", "read", doc=opportunity):
		frappe.throw(_("Not permitted to read this Opportunity."), frappe.PermissionError)
	# A historical (pre-ERPNext, untouched) deal is excluded from hand-off warnings
	# (crm_enhancements/historical.py, v1.629.0): the form shows a quiet line instead of
	# offering Create Project as the next step. Reported on both branches so the prompt
	# never asks about one just because the gate fields are missing.
	historical = is_historical(opportunity)
	# A deal still on a Lead cannot hand off cleanly: the Project takes the Lead as its customer
	# and no Google Drive folder is made. The Closed Won prompt warns (the operations manager, 2026-10-13).
	on_lead = frappe.db.get_value("Opportunity", opportunity, "opportunity_from") == "Lead"
	# Product sale (v1.827.0, product_sale.py): a person's tick, which linked quotes can overrule.
	# is_product_sale: the prompt asks nothing and the tab offers only Create Project Anyway.
	# product_sale_suggested: the prompt and the tab ask the person. product_sale_conflict: ticked,
	# but a linked quote carries something else, so the deal is a job. Both branches, like the two
	# above, so it holds on a site without the gate fields too.
	products = product_sale.deal_state(opportunity)
	product_keys = {
		"is_product_sale": products["is_product_sale"],
		"product_sale_marked": products["marked"],
		"product_sale_suggested": products["suggested"],
		"product_sale_conflict": products["conflict"],
	}
	if not _has_gate_fields():
		return {"available": False, "is_historical": historical, "on_lead": on_lead, **product_keys}

	row = frappe.db.get_value(
		"Opportunity",
		opportunity,
		[
			"status",
			"custom_handoff_gate_applies",
			"custom_handoff_meeting_held",
			"custom_handoff_meeting_on",
			"custom_handoff_meeting_by",
			"custom_handoff_skip_reason",
			"custom_handoff_event",
			"custom_handoff_due_by",
			"custom_launch_deadline",
			"custom_created_project",
		],
		as_dict=True,
	) or frappe._dict()

	overdue = bool(
		row.get("custom_handoff_due_by")
		and not cint(row.get("custom_handoff_meeting_held"))
		and get_datetime(row.get("custom_handoff_due_by")) < now_datetime()
	)
	# When the booked meeting is, for the tab. Read from the Event rather than
	# stored on the Opportunity so a re-scheduled meeting reads correctly without
	# a second field to keep in sync; ``None`` if somebody deleted the Event.
	event = row.get("custom_handoff_event")
	meeting = handoff_calendar.meeting_summary(event)
	event_on = meeting["starts_on"] if meeting else None
	return {
		"available": True,
		"enabled": process_automation_enabled() and handoff_gate_enabled(),
		"is_won": row.get("status") == WON_STATUS,
		"gate_applies": cint(row.get("custom_handoff_gate_applies")),
		"held": cint(row.get("custom_handoff_meeting_held")),
		"held_on": str(row.get("custom_handoff_meeting_on") or ""),
		"held_by": row.get("custom_handoff_meeting_by"),
		"skip_reason": row.get("custom_handoff_skip_reason"),
		"event": event,
		"event_on": str(event_on or ""),
		# The Meet link and whether Google holds the invite, for step 2's card.
		"meeting": meeting,
		"due_by": str(row.get("custom_handoff_due_by") or ""),
		"launch_deadline": str(row.get("custom_launch_deadline") or ""),
		"project": row.get("custom_created_project"),
		"overdue": overdue,
		"can_skip": "System Manager" in frappe.get_roles(),
		# Whether a Project may be created *right now* — the same predicate the
		# three server-side enforcement layers use, so the tab's Create Project
		# button can never be offered for something the insert will refuse.
		"on_lead": on_lead,
		"gate_open": not handoff_block_reason(opportunity),
		"gate_message": _(GATE_MESSAGE),
		"is_historical": historical,
		**product_keys,
	}


@frappe.whitelist(methods=["POST"])
def mark_product_sale(opportunity, ticked=1):
	"""Tick or untick Product Sale (No Project) on a deal: a person's decision (v1.827.0).

	Called by the Closed Won prompt, the Hand-Off Process tab and the question after Create Quotation.
	Needs write on the deal. Written with ``set_value`` (which moves ``modified``, so a stale open
	form is told it changed) rather than a full save, which would run every Opportunity hook and
	could be refused by one unrelated to this, as the board's snooze does it. The parameter is
	``ticked``, not ``product_sale``: that name is the module this file reads the rule from.

	The hand-off gate follows the tick (:func:`product_sale_gate_updates`), exactly as a tick on the
	form does through :func:`follow_product_sale_tick`. Ticking also gives the deal the Products
	value stream, as the Task asked. Returns the deal's product-sale state.
	"""
	if not frappe.db.exists("Opportunity", opportunity):
		frappe.throw(_("Opportunity {0} was not found.").format(opportunity))
	if not frappe.has_permission("Opportunity", "write", doc=opportunity):
		frappe.throw(
			_("You can't change this Opportunity, so you can't mark it a product sale."),
			frappe.PermissionError,
		)
	if not frappe.db.has_column("Opportunity", product_sale.MARKER):
		frappe.throw(_("Product Sale (No Project) is not set up on this site yet. Run a migrate first."))
	value = 1 if cint(ticked) else 0
	updates = {product_sale.MARKER: value}
	if _has_gate_fields():
		row = frappe.db.get_value(
			"Opportunity",
			opportunity,
			["status", "custom_created_project", "custom_handoff_meeting_held", "custom_handoff_due_by"],
			as_dict=True,
		)
		is_product = bool(value) and product_sale.documents_agree(opportunity)
		updates.update(product_sale_gate_updates(value, row or {}, is_product))
	frappe.db.set_value("Opportunity", opportunity, updates)
	if value:
		_tag_products_stream(opportunity)
	return product_sale.deal_state(opportunity)


def product_sale_gate_updates(ticked, row, is_product):
	"""What the hand-off gate becomes when Product Sale is ticked or unticked (v1.827.0).

	Only on a won deal with no project and no recorded meeting: elsewhere the gate is either not
	stamped yet (it is at the win) or already done with.

	* **Ticked, and the deal really is a product sale** (``is_product``: no linked quote disagrees):
	  the gate lifts. There is nothing to hand off, the overdue escalation reads the gate, and a gate
	  left closed would refuse even Create Project Anyway. The deadline stamped at the win stays: it
	  is the record that the gate applied (the escalation and the tab read the flag, not the date).
	* **Unticked:** only a gate the tick lifted comes back, and the stamped deadline is how that is
	  known. :func:`stamp_handoff_gate` stamps it only on a deal it gates, so a Service Call's deal, a
	  deal won before the gate shipped, or a deal ticked before its win has none and stays ungated.
	  Create Project Anyway clears the tick with a bare ``set_value`` (``api._clear_product_sale``), so
	  it never comes through here and is never gated.
	"""
	if (
		row.get("status") != WON_STATUS
		or row.get("custom_created_project")
		or cint(row.get("custom_handoff_meeting_held"))
	):
		return {}
	if ticked:
		return {"custom_handoff_gate_applies": 0} if is_product else {}
	if not row.get("custom_handoff_due_by"):
		return {}
	return {"custom_handoff_gate_applies": 1}


def follow_product_sale_tick(doc, method=None):
	"""Opportunity ``before_save``: a tick or untick on the form moves the gate as the button does.

	Without it, ticking the field by hand left a won deal gated: Create Project Anyway was refused
	with "Hand-Off Required", the tab hid the booking buttons, and the escalation kept calling the
	deal overdue. Runs after :func:`stamp_handoff_gate`. Never raises.
	"""
	try:
		meta = doc.meta
		if not (meta.get_field(product_sale.MARKER) and meta.get_field("custom_handoff_gate_applies")):
			return
		before = doc.get_doc_before_save()
		if before is None:
			return
		ticked = cint(doc.get(product_sale.MARKER))
		if ticked == cint(before.get(product_sale.MARKER)):
			return
		row = {
			"status": doc.status,
			"custom_created_project": doc.get("custom_created_project"),
			"custom_handoff_meeting_held": doc.get("custom_handoff_meeting_held"),
			"custom_handoff_due_by": doc.get("custom_handoff_due_by"),
		}
		is_product = bool(ticked) and product_sale.is_product_sale_doc(doc)
		for field, value in product_sale_gate_updates(ticked, row, is_product).items():
			setattr(doc, field, value)
	except Exception:
		return


def _tag_products_stream(opportunity):
	"""The Products value stream on a deal a person has marked a product sale. Never raises.

	The row goes in directly and the tags are refreshed the way the form's own
	``sync_opportunity_tags_for_existing`` does it; the caller already checked write permission.
	"""
	try:
		if not frappe.db.exists("Value Streams", "Products"):
			return
		rows = frappe.get_all(
			"Value Stream",
			filters={
				"parent": opportunity,
				"parenttype": "Opportunity",
				"parentfield": "custom_value_stream",
			},
			fields=["value_stream", "value_streams", "idx"],
		)
		if any("Products" in (r.get("value_stream"), r.get("value_streams")) for r in rows):
			return
		frappe.db.savepoint("product_sale_tag")
		frappe.get_doc(
			{
				"doctype": "Value Stream",
				"parent": opportunity,
				"parenttype": "Opportunity",
				"parentfield": "custom_value_stream",
				"idx": max([r.get("idx") or 0 for r in rows] + [0]) + 1,
				"value_stream": "Products",
			}
		).db_insert()
		from erpnext_enhancements.crm_enhancements.api import sync_opportunity_tags_for_existing

		sync_opportunity_tags_for_existing(opportunity)
	except Exception:
		try:
			frappe.db.rollback(save_point="product_sale_tag")
		except Exception:
			pass
		frappe.log_error(title="Product sale: Products stream not tagged", message=frappe.get_traceback())


# ---------------------------------------------------------------------------
# SLA stamping (called from the Opportunity save chain)
# ---------------------------------------------------------------------------


def stamp_handoff_gate(doc, method=None):
	"""Opportunity ``before_save`` — stamp the gate flag and the two deadlines.

	Fires only on a genuine *transition* into Closed Won, detected the same way
	``project_prompt.prompt_create_project_on_won`` does it. That is what keeps
	the pre-existing Closed-Won backlog exempt: those records never transition
	again, so they never acquire the flag, and merely re-saving one cannot drag
	it into the gate.

	Deliberately **not** gated on ``process_automation_enabled`` — this is a
	silent data stamp, the same category as ``custom_stage_changed_on``, and
	``feature_flags`` documents why those stay ungated: the data has to already
	be meaningful on the day somebody flips a switch, not start from blank.

	Runs after ``stamp_won_date`` in the ``before_save`` chain, which fills an
	empty ``custom_date_closed_won`` on the same transition (transition-only since
	v1.629.0) — the deadlines are measured from the transition itself, so both
	stamps describe the same moment.

	Not for a Service Call's deal (v1.778.0; the operations manager, 2026-11-03): a one-off service client's
	approval on the link wins the deal, and there is no hand-off meeting to hold for a pump swap.
	The guard never raises (:func:`_is_service_call_deal`).

	Not for a product sale either (v1.827.0; decision 2026-11-18): a deal a person has ticked
	Product Sale (No Project), with nothing else on its linked quotes, has its Sales Order as the
	record, so there is no project to hand off to (:mod:`.product_sale`, which never raises).
	"""
	if doc.status != WON_STATUS:
		return
	if not doc.meta.get_field("custom_handoff_gate_applies"):
		return
	if _is_service_call_deal(doc):
		return
	if _is_product_sale_deal(doc):
		return

	before = doc.get_doc_before_save()
	if before is not None and before.status == WON_STATUS:
		return  # already won before this save — not a transition
	if cint(doc.get("custom_handoff_meeting_held")):
		return  # re-won after a recorded hand-off; leave the record alone

	doc.custom_handoff_gate_applies = 1

	now = now_datetime()
	holiday_list = _handoff_holiday_list()
	if not doc.get("custom_handoff_due_by"):
		doc.custom_handoff_due_by = add_working_days(
			now, HANDOFF_SLA_BUSINESS_DAYS, holiday_list=holiday_list
		)
	if not doc.get("custom_launch_deadline"):
		doc.custom_launch_deadline = add_working_days(
			now, LAUNCH_GOAL_BUSINESS_DAYS, holiday_list=holiday_list
		)


def _is_service_call_deal(doc):
	"""A Service Call's Opportunity, or False; never raises (a before_save hook on every deal)."""
	try:
		from erpnext_enhancements.sapphire_maintenance.service_calls import belongs_to_service_call

		return belongs_to_service_call(getattr(doc, "name", None) if not doc.is_new() else None)
	except Exception:
		return False


def _is_product_sale_deal(doc):
	"""A product sale's Opportunity (v1.827.0), or False; never raises, like the guard above.

	The deal's own tick, as this save holds it, checked against its linked documents
	(:func:`.product_sale.is_product_sale_doc`).
	"""
	return product_sale.is_product_sale_doc(doc)


def launch_deadline_for_project(project_row):
	"""The 7-business-day launch deadline for a project, via its Opportunity.

	Stored on the Opportunity at the transition rather than recomputed here, so a
	later edit to the Holiday List cannot silently move a deadline that has
	already been reported on. Falls back to computing from
	``custom_date_closed_won`` for projects that predate the field.
	"""
	opportunity = project_row.get("custom_opportunity")
	if not opportunity:
		return None
	row = frappe.db.get_value(
		"Opportunity", opportunity, ["custom_launch_deadline", "custom_date_closed_won"], as_dict=True
	)
	if not row:
		return None
	if row.custom_launch_deadline:
		return get_datetime(row.custom_launch_deadline)
	if row.custom_date_closed_won:
		return add_working_days(
			get_datetime(getdate(row.custom_date_closed_won)),
			LAUNCH_GOAL_BUSINESS_DAYS,
			holiday_list=_handoff_holiday_list(),
		)
	return None
