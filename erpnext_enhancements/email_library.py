# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The personal email library: merge helpers, starter templates and the staff signature (v1.923.0).

Options P1 and S1 of ``docs/email-templates-plan.md``, picked by the operations manager on
2026-12-15. Three pieces, all for the email a person writes themselves to a customer, not for
anything the app sends on its own:

* **Merge helpers.** The values an Email Template needs that a record does not hold directly: who
  to greet, who is writing, a date as a person says it. They are reached from a template through
  the ``ee_*`` Jinja globals in ``email_style`` (registered one by one in ``hooks.py``), and every
  one of them returns text and never raises, because a raise inside a template render is an empty
  composer for the person who picked it.
* **The starter templates** (:data:`STARTER_TEMPLATES`), seeded once by
  ``patches/seed_starter_email_templates.py``. After that they belong to whoever edits them.
* **The signature.** One design, drawn from the person's User and Employee records by the
  ``signature`` macro in ``templates/emails/_components.html``, which a person copies into Gmail
  and can also save as their ERPNext ``email_signature`` (the User form's **Email signature**
  button, ``public/js/user_email_signature.js``).

How a template is rendered, which is what the rules below follow from. The Desk composer sends the
open form's values to ``frappe.email.doctype.email_template.email_template.get_email_template``,
which renders the template with **the record's fields as top-level names** (``{{ name }}``,
``{{ valid_till }}``). A field the record lacks renders empty, so ``doctype`` and ``name``, which
every record has, are what a helper is handed: ``{{ ee_greeting_name(doctype, name) }}``.

Rules every starter template keeps, and that ``tests/test_email_library.py`` checks:

1. **Plain markup, kept in ``response`` with ``use_html`` off.** Paragraphs, lists, bold. With
   ``use_html`` on, the composer switches its message box to an HTML code editor; and Gmail's
   composer, where the Gmail add-on puts the same templates, drops layout anyway. No letterhead
   and no shell: a person's email is not a notification.
2. **No ``<``, ``>`` or ``&`` inside a Jinja tag.** ``response`` is a Text Editor, and the first
   time someone edits the template in the Desk the editor writes the text back with those three
   characters as entities. ``{% if a > b %}`` would become ``{% if a &gt; b %}`` and the template
   would stop rendering. Quotes survive, so ``ee_person(custom_project_owner, "full")`` is fine.
3. **No price, no person's name, no phone number.** This repository is public. A template links
   to the document or leaves a gap in square brackets for the sender to fill: ``[First time]``.
4. **Free text from the record is escaped** (``{{ visit_notes|e }}``): frappe's Jinja environment
   does not autoescape, and the body is HTML.
"""

import datetime
import re

import frappe
from frappe import _

FALLBACK_GREETING = "there"

# Where a record keeps the person to greet. A Link to the Contact on this deal first, then the
# party (a Lead's own name, a Customer's primary contact), then the record's Project, one level
# deep. Opportunity and Quotation name their party in `party_name`, typed by a second field.
_CONTACT_FIELDS = ("contact_person", "primary_contact")
_PARTY_TYPE_FIELD = {"Opportunity": "opportunity_from", "Quotation": "quotation_to"}

# Each value a person types into the signature dialog is capped here. A signature is a few short
# lines; anything longer is a paste gone wrong.
_SIGNATURE_FIELD_MAX = 80

# A web address after its scheme: a host name, an optional port, an optional path. Anything else
# (`javascript:alert(1)` given without a scheme, a space) is not a web address.
_HOST_AND_PATH = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d{1,5})?(/\S*)?$")


# ------------------------------------------------------------------------------- merge helpers


def greeting_name(doctype, name):
	"""The first name to greet on a record, or ``"there"`` (so ``Hi there,``).

	Looks only at a saved record the current user can read: a global is reachable from any
	template, so the record is loaded again by name after a read check rather than trusted from
	the values it was rendered with. An unsaved record (``new-opportunity-1``) is not in the
	database and gets the fallback. Never raises.
	"""
	try:
		if not (isinstance(doctype, str) and isinstance(name, str) and doctype and name):
			return FALLBACK_GREETING
		if not frappe.db.exists(doctype, name):
			return FALLBACK_GREETING
		if not frappe.has_permission(doctype, "read", name):
			return FALLBACK_GREETING
		return _first_name_on(doctype, name, follow_project=True) or FALLBACK_GREETING
	except Exception:
		return FALLBACK_GREETING


def _first_name_on(doctype, name, follow_project):
	if doctype == "Contact":
		return _contact_first_name(name)
	if doctype == "Lead":
		return _lead_first_name(name)
	if doctype == "Customer":
		return _contact_first_name(frappe.db.get_value("Customer", name, "customer_primary_contact"))

	meta = frappe.get_meta(doctype)
	party_type_field = _PARTY_TYPE_FIELD.get(doctype)
	wanted = [f for f in (*_CONTACT_FIELDS, "customer", "lead", "project") if meta.has_field(f)]
	if party_type_field and meta.has_field("party_name") and meta.has_field(party_type_field):
		wanted += ["party_name", party_type_field]
	if not wanted:
		return ""
	row = frappe.db.get_value(doctype, name, wanted, as_dict=True) or {}

	for field in _CONTACT_FIELDS:
		if found := _contact_first_name(row.get(field)):
			return found
	if party_type_field and row.get("party_name"):
		party_type = row.get(party_type_field)
		if party_type in ("Lead", "Customer", "Contact"):
			if found := _first_name_on(party_type, row.get("party_name"), follow_project=False):
				return found
	if row.get("customer"):
		if found := _first_name_on("Customer", row.get("customer"), follow_project=False):
			return found
	if row.get("lead"):
		if found := _lead_first_name(row.get("lead")):
			return found
	if follow_project and row.get("project") and doctype != "Project":
		return _first_name_on("Project", row.get("project"), follow_project=False)
	return ""


def _contact_first_name(contact):
	if not contact:
		return ""
	return (frappe.db.get_value("Contact", contact, "first_name") or "").strip()


def _lead_first_name(lead):
	if not lead:
		return ""
	row = frappe.db.get_value("Lead", lead, ["first_name", "lead_name"], as_dict=True) or {}
	first = (row.get("first_name") or "").strip()
	if first:
		return first
	words = (row.get("lead_name") or "").split()
	return words[0] if words else ""


def person_name(person=None, part="first"):
	"""A member of staff's first name (``part="first"``) or full name (``part="full"``).

	``person`` is a User (an email address, as a record's ``technician`` holds it) or an Employee
	id (as a Project's ``custom_project_owner`` holds it); with none, the person signed in, which
	in the composer is the person writing. ``""`` for Administrator, Guest or anything not found.
	Never raises.
	"""
	try:
		person = person or frappe.session.user
		if not person or person in ("Administrator", "Guest"):
			return ""
		if frappe.db.exists("User", person):
			row = frappe.db.get_value("User", person, ["first_name", "full_name"], as_dict=True) or {}
		elif frappe.db.exists("Employee", person):
			row = frappe.db.get_value("Employee", person, ["first_name", "employee_name"], as_dict=True) or {}
			row = {"first_name": row.get("first_name"), "full_name": row.get("employee_name")}
		else:
			return ""
		first = (row.get("first_name") or "").strip()
		full = (row.get("full_name") or "").strip() or first
		return full if part == "full" else (first or full)
	except Exception:
		return ""


def sender_phone(user=None):
	"""The phone a customer can reach the sender on: the Employee's cell number, else the User's
	mobile, else the User's phone. ``""`` when none is on record. Never raises."""
	try:
		user = user or frappe.session.user
		if not user or user in ("Administrator", "Guest"):
			return ""
		cell = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "cell_number")
		if cell:
			return cell.strip()
		row = frappe.db.get_value("User", user, ["mobile_no", "phone"], as_dict=True) or {}
		return (row.get("mobile_no") or row.get("phone") or "").strip()
	except Exception:
		return ""


def format_date(value, with_time=False, today=None):
	"""A date as a person writes it: ``Wednesday, March 3``, with the year when it is not this
	year (``Wednesday, March 3, 2027``), and with ``with_time`` the time of a datetime
	(``Wednesday, March 3 at 2:30 PM``).

	Takes a ``date``, a ``datetime`` or the ISO string the composer sends (``2027-03-03`` or
	``2027-03-03 14:30:00``). ``""`` for an empty value; anything it cannot read comes back as the
	text it was given rather than raising.
	"""
	if not value:
		return ""
	try:
		moment = None
		if isinstance(value, datetime.datetime):
			moment = value
		elif isinstance(value, datetime.date):
			day = value
		else:
			text = str(value).strip()
			if len(text) > 10:
				moment = datetime.datetime.fromisoformat(text.replace("T", " ", 1).split(".")[0])
			else:
				day = datetime.date.fromisoformat(text)
		if moment is not None:
			day = moment.date()
	except (TypeError, ValueError):
		return str(value)

	today = today or _today()
	out = f"{day:%A}, {day:%B} {day.day}"
	if day.year != today.year:
		out += f", {day.year}"
	if with_time and moment is not None and (moment.hour or moment.minute):
		hour = moment.hour % 12 or 12
		out += f" at {hour}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"
	return out


def _today():
	try:
		return frappe.utils.getdate()
	except Exception:
		return datetime.date.today()


# ------------------------------------------------------------------------------- the signature


def signature_details(user):
	"""What the signature says for ``user``, from their User and Employee records.

	``name`` (the User's full name), ``title`` (the Employee's designation), ``mobile`` (the
	Employee's cell number, else the User's mobile), ``office`` (the User's phone), ``company``
	and ``website`` (the Company's). Any of them may be empty: on 2026-12-15 only 3 of 15 active
	Employees with a login had a cell number, which is why the dialog lets the person type what is
	missing before they copy it.
	"""
	user_row = frappe.db.get_value("User", user, ["full_name", "mobile_no", "phone"], as_dict=True) or {}
	employee = (
		frappe.db.get_value(
			"Employee",
			{"user_id": user, "status": "Active"},
			["designation", "cell_number", "company"],
			as_dict=True,
		)
		or {}
	)
	company = employee.get("company") or frappe.defaults.get_global_default("company") or ""
	website = (frappe.db.get_value("Company", company, "website") if company else "") or ""
	return {
		"name": (user_row.get("full_name") or "").strip(),
		"title": (employee.get("designation") or "").strip(),
		"mobile": (employee.get("cell_number") or user_row.get("mobile_no") or "").strip(),
		"office": (user_row.get("phone") or "").strip(),
		"company": company.strip(),
		"website": website.strip(),
	}


def website_link(website):
	"""``(url, label)`` for a web address as a Company record holds it, or ``("", "")``.

	``www.example.com`` becomes ``https://www.example.com`` labelled ``example.com``: the label is
	what a person would say, the URL what a client can open. Only http and https.
	"""
	text = (website or "").strip()
	if not text:
		return "", ""
	url = text if "://" in text else f"https://{text}"
	scheme, rest = url.split("://", 1)
	if scheme.lower() not in ("http", "https") or not _HOST_AND_PATH.match(rest):
		return "", ""
	label = rest.rstrip("/")
	if label.lower().startswith("www."):
		label = label[4:]
	return url, label


def signature_lines(details):
	"""The signature's text, one line per item: what the plain-text copy is made of, and what the
	HTML version says in the same order."""
	lines = []
	if details.get("name"):
		lines.append(details["name"])
	role = " · ".join(v for v in (details.get("title"), details.get("company")) if v)
	if role:
		lines.append(role)
	phones = _phones(details)
	if phones:
		lines.append(" · ".join(phones))
	_url, label = website_link(details.get("website"))
	if label:
		lines.append(label)
	return lines


def _phones(details):
	phones = []
	if details.get("mobile"):
		phones.append(_("Mobile {0}").format(details["mobile"]))
	if details.get("office"):
		phones.append(_("Office {0}").format(details["office"]))
	return phones


def signature_html(details):
	"""The signature as HTML, through the design system's ``signature`` macro."""
	from erpnext_enhancements import email_style

	role = " · ".join(v for v in (details.get("title"), details.get("company")) if v)
	url, label = website_link(details.get("website"))
	return email_style.signature(details.get("name") or "", role, _phones(details), url, label)


def _require_desk_user():
	user = frappe.session.user
	if user == "Guest" or frappe.get_cached_value("User", user, "user_type") != "System User":
		frappe.throw(_("Only ERPNext staff accounts have an email signature."), frappe.PermissionError)
	return user


def _with_typed(details, **typed):
	"""``details`` with each value the person typed in the dialog put over the one on record.
	``None`` keeps the recorded value; an empty string clears it from the signature."""
	out = dict(details)
	for key, value in typed.items():
		if value is None:
			continue
		out[key] = str(value).strip()[:_SIGNATURE_FIELD_MAX]
	return out


@frappe.whitelist(methods=["GET"])
def my_signature():
	"""The signed-in person's signature as their records draw it: ``details`` (to fill the dialog),
	``html`` and ``text``. Reads only the person's own User and Employee rows."""
	user = _require_desk_user()
	details = signature_details(user)
	return {"details": details, "html": signature_html(details), "text": "\n".join(signature_lines(details))}


@frappe.whitelist(methods=["POST"])
def draw_signature(name=None, title=None, mobile=None, office=None):
	"""The signature with what the person typed in the dialog. Saves nothing: POST only because
	the values are a person's name and phone numbers, which do not belong in a URL."""
	user = _require_desk_user()
	details = _with_typed(signature_details(user), name=name, title=title, mobile=mobile, office=office)
	return {"html": signature_html(details), "text": "\n".join(signature_lines(details))}


@frappe.whitelist(methods=["POST"])
def use_signature_in_erpnext(name=None, title=None, mobile=None, office=None):
	"""Save the signature as the signed-in person's own ERPNext ``email_signature``, which the Desk
	composer adds under every email they write in ERPNext.

	Only ever the caller's own User row. The HTML is drawn here from the typed values, never
	accepted from the browser. ``db.set_value`` rather than a User save, because a save runs the
	whole User controller (roles, email checks) for one field the person is allowed to set on
	their own record anyway; the user's cache is cleared so the composer, which reads the signature
	from the boot info, has it after the next reload.
	"""
	user = _require_desk_user()
	details = _with_typed(signature_details(user), name=name, title=title, mobile=mobile, office=office)
	html = signature_html(details)
	if not html:
		frappe.throw(_("The signature came out empty, so nothing was saved."))
	frappe.db.set_value("User", user, "email_signature", html)
	frappe.clear_cache(user=user)
	return {"html": html}


# ------------------------------------------------------------------------------- starter templates

_GREETING = "<p>Hi {{ ee_greeting_name(doctype, name) }},</p>"
_SIGN_OFF = "<p>Thanks,</p><p>{{ ee_sender() }}</p>"


def _body(*paragraphs):
	"""A template body: the greeting, the paragraphs as given (each already a ``<p>`` or ``<ul>``,
	or a Jinja block around one), and the sign-off."""
	return _GREETING + "".join(paragraphs) + _SIGN_OFF


#: The starter library. ``name`` is the Email Template's name, which is what the composer's picker
#: shows, so it leads with the team. ``reference_doctype`` decides where the picker offers it
#: (``None``: everywhere). Wording is the operations manager's to change in the Desk after the seed.
STARTER_TEMPLATES = (
	{
		"name": "Sales - Thanks for reaching out",
		"reference_doctype": None,
		"subject": "Thanks for reaching out to Sapphire Fountains",
		"response": _body(
			"<p>Thank you for reaching out to Sapphire Fountains. I would be glad to help with your project.</p>",
			"<p>So I can point you in the right direction, could you tell me a little more: where the water "
			"feature will be, roughly how big you are picturing it, and when you hope to have it running?</p>",
			"<p>[Anything specific to their message.]</p>",
			"<p>You can reply to this email{% if ee_sender_phone() %} or call me at {{ ee_sender_phone() }}"
			"{% endif %}.</p>",
		),
	},
	{
		"name": "Sales - Design meeting or site visit",
		"reference_doctype": "Opportunity",
		"subject": "Meeting about your fountain project",
		"response": _body(
			"<p>Thanks again for your interest. The best next step is a short meeting, at the site or by "
			"video, so we can see the space and talk through what you have in mind.</p>",
			"<p>Would either of these work for you?</p>",
			"<ul><li>[First time]</li><li>[Second time]</li></ul>",
			"<p>If neither suits, send me a couple of times that do and I will make one work.</p>",
		),
	},
	{
		"name": "Sales - Your quote",
		"reference_doctype": "Quotation",
		"subject": "Your Sapphire Fountains quote {{ name }}",
		"response": _body(
			"<p>Attached is our quote {{ name }}. It sets out the scope we discussed, what is included, "
			"and the terms.</p>",
			"<p>{% if valid_till %}The quote is good until {{ ee_date(valid_till) }}. {% endif %}If anything "
			"in it does not match what you had in mind, tell me and I will adjust it.</p>",
			"<p>[A note about anything specific to this quote.]</p>",
		),
	},
	{
		"name": "Sales - Quote follow-up",
		"reference_doctype": "Quotation",
		"subject": "Following up on quote {{ name }}",
		"response": _body(
			"<p>I wanted to follow up on the quote we sent{% if transaction_date %} on "
			"{{ ee_date(transaction_date) }}{% endif %} ({{ name }}). Have you had a chance to look it over?</p>",
			"<p>I am happy to walk through it, answer questions, or adjust the scope to fit your budget or "
			"timeline.{% if valid_till %} The quote is good until {{ ee_date(valid_till) }}.{% endif %}</p>",
		),
	},
	{
		"name": "Sales - Checking in",
		"reference_doctype": "Opportunity",
		"subject": "Checking in on your fountain project",
		"response": _body(
			"<p>It has been a little while since we last talked, so I wanted to check in. Is the project "
			"still moving ahead?</p>",
			"<p>If the timing has changed, that is completely fine. Let me know where things stand and I "
			"will follow your lead.</p>",
		),
	},
	{
		"name": "PM - Welcome and next steps",
		"reference_doctype": "Project",
		"subject": "Welcome aboard: {{ ee_project(name) }}",
		"response": _body(
			"<p>Thank you for choosing Sapphire Fountains. We are excited to get started on "
			"{{ ee_project(name) }}.</p>",
			'<p>{% if custom_project_owner %}{{ ee_person(custom_project_owner, "full") }} will manage your '
			"project and is your main contact from here on. {% endif %}{% if expected_start_date %}We are "
			"planning to start on {{ ee_date(expected_start_date) }}.{% endif %}</p>",
			"<p>To keep things moving, here is what we need from you:</p>",
			"<ul><li>[First item]</li><li>[Second item]</li></ul>",
		),
	},
	{
		"name": "PM - Before we arrive",
		"reference_doctype": "Project",
		"subject": "Getting ready for installation: {{ ee_project(name) }}",
		"response": _body(
			"<p>We are getting ready to start work{% if custom_project_address %} at "
			"{{ custom_project_address|e }}{% endif %}{% if expected_start_date %} on "
			"{{ ee_date(expected_start_date) }}{% endif %}. A few things will help the crew get off to a "
			"good start:</p>",
			"<ul><li>Access: where the crew can park, unload and stage materials.</li>"
			"<li>Water: a hose bib or fill line we can use near the feature.</li>"
			"<li>Power: the electrical supply for the pumps and lights, and where it is.</li>"
			"<li>[Anything specific to this site.]</li></ul>",
			"<p>If anything here is a problem, tell me now and we will plan around it.</p>",
		),
	},
	{
		"name": "PM - Progress update",
		"reference_doctype": "Project",
		"subject": "Progress update: {{ ee_project(name) }}",
		"response": _body(
			"<p>Here is where {{ ee_project(name) }} stands{% if percent_complete %} (about "
			"{{ percent_complete|round|int }}% complete){% endif %}.</p>",
			"<p><strong>Done since the last update:</strong> [...]</p>",
			"<p><strong>Coming up next:</strong> [...]</p>",
			"<p><strong>Needed from you:</strong> [... or nothing right now]</p>",
		),
	},
	{
		"name": "PM - Walkthrough and handover",
		"reference_doctype": "Project",
		"subject": "Final walkthrough: {{ ee_project(name) }}",
		"response": _body(
			"<p>{{ ee_project(name) }} is nearly finished, and we would like to walk through it with you "
			"before we hand it over. We will show you how the system runs, what to check, and who to "
			"call.</p>",
			"<p>Would [date and time] work for you?</p>",
			"<p>A fountain stays beautiful with regular care. If you would like us to look after it, we "
			"offer maintenance plans covering startup, winterization and regular service, and I can send "
			"you the details.</p>",
		),
	},
	{
		"name": "Service - Your visit is scheduled",
		"reference_doctype": "Sapphire Maintenance Record",
		"subject": "Your service visit{% if scheduled_visit_date %} on {{ ee_date(scheduled_visit_date) }}{% endif %}",
		"response": _body(
			"<p>We have scheduled a service visit{% if project %} for {{ ee_project(project) }}{% endif %}"
			"{% if scheduled_visit_date %} on {{ ee_date(scheduled_visit_date) }}{% endif %}.{% if technician %} "
			'{{ ee_person(technician, "full") }} will be your technician.{% endif %}</p>',
			"<p>[Arrival window, and anything the technician needs, such as a gate code.]</p>",
			"<p>If that day no longer works, reply and we will find another.</p>",
		),
	},
	{
		"name": "Service - What we found today",
		"reference_doctype": "Sapphire Maintenance Record",
		"subject": "Notes from your fountain service{% if visit_date %} on {{ ee_date(visit_date) }}{% endif %}",
		"response": _body(
			"<p>We serviced {% if project %}{{ ee_project(project) }}{% else %}your fountain{% endif %}"
			"{% if visit_date %} on {{ ee_date(visit_date) }}{% endif %}. Here is what we found.</p>",
			"{% if visit_notes %}<p>{{ visit_notes|e }}</p>{% endif %}",
			"{% if has_out_of_range_readings %}<p>Some of the water readings were outside the range we aim "
			"for. [Which ones, and what we did or recommend.]</p>{% endif %}",
			"<p><strong>What we recommend:</strong> [...]</p>",
			"<p>Reply with any questions, or if you would like us to go ahead.</p>",
		),
	},
	{
		"name": "Service - Startup or winterization",
		"reference_doctype": "Sapphire Maintenance Contract",
		"subject": "Scheduling your seasonal fountain service",
		"response": _body(
			"<p>It is nearly time for the seasonal service{% if project %} on {{ ee_project(project) }}"
			"{% endif %}.{% if startup_month %} Your plan has startup in {{ startup_month }}"
			"{% if winterization_month %} and winterization in {{ winterization_month }}{% endif %}."
			"{% elif winterization_month %} Your plan has winterization in {{ winterization_month }}."
			"{% endif %}</p>",
			"<p>Would [date] work for the [startup or winterization] visit?</p>",
		),
	},
	{
		"name": "Service - Your plan renews soon",
		"reference_doctype": "Sapphire Maintenance Contract",
		"subject": "Your fountain maintenance plan{% if end_date %} runs until {{ ee_date(end_date) }}{% endif %}",
		"response": _body(
			"<p>Your maintenance plan{% if project %} for {{ ee_project(project) }}{% endif %}"
			"{% if end_date %} runs until {{ ee_date(end_date) }}{% endif %}. {% if auto_renew %}It renews "
			"by itself, so there is nothing you need to do to keep your service going.{% else %}To keep your "
			"service going without a gap, we will need to renew it before then.{% endif %}</p>",
			"<p>[Anything changing in the next term, such as visits or scope.]</p>",
			"<p>Reply with any questions, or if you would like to change the plan.</p>",
		),
	},
	{
		"name": "Rent - Your date is on hold",
		"reference_doctype": "Rental Booking",
		"subject": "Your rental date is on hold{% if event_name %}: {{ event_name }}{% endif %}",
		"response": _body(
			"<p>We are holding our equipment for {% if event_name %}{{ event_name|e }}{% else %}your event"
			"{% endif %}{% if event_start_datetime %} on {{ ee_date(event_start_datetime) }}{% endif %}.</p>",
			"<p>{% if hold_expires_on %}The hold runs until {{ ee_date(hold_expires_on) }}. {% endif %}To "
			"confirm the booking, we need the signed rental agreement and the deposit. [How to send "
			"them.]</p>",
		),
	},
	{
		"name": "Rent - Event site details",
		"reference_doctype": "Rental Booking",
		"subject": "Delivery and site details{% if event_name %} for {{ event_name }}{% endif %}",
		"response": _body(
			"<p>Here are the details we have for {% if event_name %}{{ event_name|e }}{% else %}your event"
			"{% endif %}. Please check them and tell me if anything has changed.</p>",
			"<ul><li><strong>Delivery:</strong> {% if delivery_datetime %}"
			"{{ ee_date(delivery_datetime, with_time=True) }}{% else %}[to be confirmed]{% endif %}</li>"
			"<li><strong>Site contact:</strong> {% if site_contact_name %}{{ site_contact_name|e }}"
			"{% else %}[who will meet the crew]{% endif %}</li>"
			"<li><strong>Power:</strong> {% if power_source %}{{ power_source|e }}{% else %}[where the crew "
			"can plug in]{% endif %}</li>"
			"<li><strong>Water:</strong> {% if water_source %}{{ water_source|e }}{% else %}[where the crew "
			"can fill up]{% endif %}</li></ul>",
		),
	},
	{
		"name": "Billing - Friendly payment reminder",
		"reference_doctype": "Sales Invoice",
		"subject": "Invoice {{ name }}{% if due_date %}, due {{ ee_date(due_date) }}{% endif %}",
		"response": _body(
			"<p>This is a friendly reminder that invoice {{ name }}{% if due_date %}, due "
			"{{ ee_date(due_date) }},{% endif %} is still open on our books. If you have already sent "
			"payment, thank you, and please disregard this note.</p>",
			"{% if custom_stripe_payment_link %}<p>You can pay online here: "
			"{{ custom_stripe_payment_link|e }}</p>{% endif %}",
			"<p>If you have any questions about the invoice, reply to this email and I will help sort it "
			"out.</p>",
		),
	},
)
