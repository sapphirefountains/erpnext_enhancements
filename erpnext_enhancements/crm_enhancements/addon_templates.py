# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Email Templates inside Gmail, through the email capture add-on (v1.924.0).

Option P2 of ``docs/email-templates-plan.md``, picked by the operations manager on 2026-12-15: the
same template library the Desk composer offers (``email_library.STARTER_TEMPLATES`` and whatever
has been added since), rendered by ERPNext against a record and put into the Gmail draft the person
is writing. Two add-on actions reach this module through ``api/email_capture.addon``, which has
already proved who is clicking and runs as them (``frappe.set_user``):

* ``templates`` -- what can be offered for this email. The add-on sends the open thread's headers
  (Reply with a template) or the draft's recipients (Insert a template). The outside addresses are
  matched to Contacts and their Account exactly as email capture matches them, and each template
  is offered once per record of its ``reference_doctype`` on that Account that the person can read.
  A template with no ``reference_doctype`` is offered against the thread's Contacts and its Account.
* ``render_template`` -- one template against one record, as the person: a read check on the
  template, on the DocType and on the record, then frappe's own ``Email Template.get_formatted_email``
  with the record's fields, which is what the Desk composer does. Nothing is stored and nothing is
  sent: the add-on puts the text into a draft, and the person edits and sends it from Gmail.

**Which templates appear in Gmail.** A template whose name starts with a team and `` - ``
("Sales - Quote follow-up") and that keeps ``use_html`` off. The rule keeps out ERPNext's stock
templates (Leave Approval Notification, Dispatch Notification, ...) and this app's HTML ones, which
email is sent from by code (Supplier Return Request, the planner's date confirmation). A new
template a manager adds in the Desk under the same naming appears without a release.

Capture's opt-in is **not** required here: rendering a template logs nothing. The add-on as a whole
must be switched on in Email Capture Settings, as for every action.
"""

import re
from html import unescape

import frappe
from frappe import _

from erpnext_enhancements import email_library
from erpnext_enhancements.crm_enhancements import email_capture as capture
from erpnext_enhancements.crm_enhancements import email_capture_rules as rules

#: The name of a template offered in Gmail: a team, a spaced hyphen, a title.
OFFERED_NAME = re.compile(r"^[A-Z][A-Za-z]{1,20} - \S")
#: The DocTypes a template may be rendered against, and how each hangs off an Account (Customer).
#: The extra filters keep the list to records worth writing about.
ACCOUNT_FILTERS = {
	"Opportunity": lambda account: {"opportunity_from": "Customer", "party_name": account},
	"Quotation": lambda account: {"quotation_to": "Customer", "party_name": account, "docstatus": ["<", 2]},
	"Project": lambda account: {"customer": account},
	"Sales Invoice": lambda account: {"customer": account, "docstatus": 1, "outstanding_amount": [">", 0]},
	"Sapphire Maintenance Contract": lambda account: {"customer": account},
	"Sapphire Maintenance Record": lambda account: {"customer": account},
	"Rental Booking": lambda account: {"customer": account},
}
#: A template with no DocType is rendered against a Contact on the thread or the Account itself.
OPEN_DOCTYPES = ("Contact", "Customer")
#: Records of one DocType offered per template, newest first.
RECORDS_PER_DOCTYPE = 6
#: Most choices in the add-on's dropdown.
MAX_CHOICES = 60
#: Most addresses read from a draft's recipients.
MAX_RECIPIENTS = 50
SEP = "::"


def offered(template_row):
	"""Whether a template appears in Gmail (the naming rule in the module docstring)."""
	name = template_row.get("name") or ""
	return bool(OFFERED_NAME.match(name)) and SEP not in name and not template_row.get("use_html")


def offered_templates():
	"""The templates the person can read that are offered in Gmail, by name."""
	rows = frappe.get_list(
		"Email Template",
		fields=["name", "reference_doctype", "use_html"],
		order_by="name asc",
		limit_page_length=500,
	)
	return [r for r in rows if offered(r)]


def _outside_addresses(cfg, messages=None, recipients=None):
	staff = capture.internal_users()
	if messages is not None:
		addresses = []
		for m in capture._clean_messages(messages):
			for a in rules.message_addresses(m):
				if a not in addresses:
					addresses.append(a)
	else:
		recipients = capture._json_arg(recipients, list, _("No recipients were sent."))
		addresses = rules.split_addresses([str(r) for r in recipients[:MAX_RECIPIENTS]])
	return rules.external_addresses(addresses, cfg.internal_domains, staff)


def _match(user, cfg, messages=None, recipients=None, account=None):
	"""``(account, account_choices, contacts)`` for the email, as email capture would match it."""
	outside = _outside_addresses(cfg, messages=messages, recipients=recipients)
	contacts_by_address = capture.find_contacts(outside)
	all_contacts = sorted({c for cs in contacts_by_address.values() for c in cs})
	by_contact = capture.accounts_of_contacts(all_contacts)
	readable = [
		a
		for a in sorted({a for accs in by_contact.values() for a in accs})
		if capture.can_read("Customer", a, user)
	]
	picked = rules.pick_account(readable)
	chosen = None
	if account:
		if not isinstance(account, str) or not capture.can_read("Customer", account, user):
			raise capture.CaptureRefused("permission", _("You cannot open that Account."))
		chosen = account
	else:
		chosen = picked["account"]
	contacts = [
		c
		for c in all_contacts
		if (not chosen or chosen in by_contact.get(c, [])) and capture.can_read("Contact", c, user)
	]
	return chosen, picked["choices"], contacts


def _records(doctype, account):
	"""``[(name, title)]`` of the Account's records of ``doctype`` the person can read, newest first."""
	if doctype not in ACCOUNT_FILTERS or not account:
		return []
	if not frappe.db.exists("DocType", doctype) or not frappe.has_permission(doctype, "read"):
		return []
	title_field = frappe.get_meta(doctype).get_title_field() or "name"
	fields = ["name"] if title_field == "name" else ["name", title_field]
	rows = frappe.get_list(
		doctype,
		filters=ACCOUNT_FILTERS[doctype](account),
		fields=fields,
		order_by="modified desc",
		limit_page_length=RECORDS_PER_DOCTYPE,
	)
	return [(r.get("name"), r.get(title_field) or "") for r in rows]


def _label(template, name, title):
	record = name if not title or title == name else f"{name}: {title}"
	return f"{template} · {record}" if record else template


def templates(user, cfg, messages=None, recipients=None, account=None):
	"""The add-on's ``templates``: every (template, record) pair it can offer for this email.

	``choices`` are ``{"value": "template::doctype::name", "label": ...}``, the value being what
	``render_template`` takes back. ``missing`` names the offered templates that have no record to
	draw on here (no Quotation for this Account, say), so the card can say why they are absent."""
	if messages is None and recipients is None:
		raise capture.CaptureRefused("bad_request", _("No email was sent to match."))
	chosen, choices, contacts = _match(user, cfg, messages=messages, recipients=recipients, account=account)
	contact_titles = capture.titles("Contact", contacts)
	account_titles = capture.titles("Customer", set(choices) | ({chosen} if chosen else set()))
	cache = {}
	out, missing = [], []
	for t in offered_templates():
		reference = t.get("reference_doctype")
		pairs = []
		if not reference or reference == "Contact":
			pairs += [("Contact", c, contact_titles.get(c, c)) for c in contacts]
		if (not reference or reference == "Customer") and chosen:
			pairs.append(("Customer", chosen, account_titles.get(chosen, chosen)))
		if reference and reference not in OPEN_DOCTYPES:
			if reference not in cache:
				cache[reference] = _records(reference, chosen)
			pairs += [(reference, n, title) for n, title in cache[reference]]
		if not pairs and not reference:
			# Nobody matched: the template still works, greeting "there".
			pairs.append(("", "", ""))
		if not pairs:
			missing.append(t["name"])
			continue
		for doctype, name, title in pairs:
			out.append(
				{"value": SEP.join((t["name"], doctype, name)), "label": _label(t["name"], name, title)}
			)
	return {
		"ok": True,
		"account": {"name": chosen, "title": account_titles.get(chosen, chosen)} if chosen else None,
		"account_choices": [{"name": n, "title": account_titles.get(n, n)} for n in choices],
		"choices": out[:MAX_CHOICES],
		"missing": missing,
	}


def render_template(user, choice=None, template=None, doctype=None, name=None, sign_off=None):
	"""The add-on's ``render_template``: ``{"ok", "subject", "html", "text"}`` for one template and
	one record, rendered as the person. ``choice`` is a ``templates`` value, or pass the three parts.

	Every check runs before the record is loaded: the template must exist, be readable and be offered
	in Gmail; a record must be of the template's DocType (or a Contact or Account for one with none)
	and readable by the person. The record's fields reach the template only after frappe's field-level
	read permissions have removed the ones the person cannot read. Nothing is stored.

	``sign_off`` is how a personal template signs (``email_library.SIGN_OFF_MODES``): ``"full"`` for a
	reply draft, which Gmail makes without the person's signature, and what the person ticked for an
	insert into a draft that may already carry it. Anything else leaves the Desk's own rule. The answer's
	``signs`` says whether this template has a sign-off at all (``email_library.signs_off``)."""
	if isinstance(choice, str) and choice:
		parts = choice.split(SEP, 2)
		if len(parts) != 3:
			raise capture.CaptureRefused("bad_request", _("That template choice was not readable."))
		template, doctype, name = parts
	if not isinstance(template, str) or not template or not frappe.db.exists("Email Template", template):
		raise capture.CaptureRefused("not_found", _("That template is not in ERPNext any more."))
	doc = frappe.get_doc("Email Template", template)
	doc.check_permission("read")
	if not offered({"name": doc.name, "use_html": doc.use_html}):
		raise capture.CaptureRefused("bad_request", _("That template is not offered in Gmail."))
	return render_record(doc, user, doctype, name, sign_off)


def render_record(doc, user, doctype=None, name=None, sign_off=None):
	"""``doc``, an Email Template (saved, or changed in memory by the email editor's preview), rendered
	against one record as ``user``: the second half of ``render_template``, after the template's own
	checks. The record must fit the template and be readable, and reaches the template only through
	``merge_fields``."""
	reference = doc.reference_doctype
	context = {}
	if doctype or name:
		allowed = (reference,) if reference else OPEN_DOCTYPES
		if doctype not in allowed or not isinstance(name, str) or not name:
			raise capture.CaptureRefused("bad_request", _("That record does not fit this template."))
		if not capture.can_read(doctype, name, user):
			raise capture.CaptureRefused("permission", _("You cannot open that record."))
		context = merge_fields(frappe.get_doc(doctype, name))
	elif reference and reference not in OPEN_DOCTYPES:
		raise capture.CaptureRefused(
			"bad_request", _("This template needs a {0} to draw on.").format(_(reference))
		)

	# Set for this one render and cleared after it: frappe.flags lives for the whole request.
	frappe.flags.ee_sign_off = sign_off if sign_off in email_library.SIGN_OFF_MODES else None
	try:
		formatted = doc.get_formatted_email(context)
	finally:
		frappe.flags.ee_sign_off = None
	html = formatted.get("message") or ""
	return {
		"ok": True,
		"subject": formatted.get("subject") or "",
		"html": html,
		"text": plain_text(html),
		# Whether the sign-off tick meant anything for this template: the add-on remembers the tick
		# only when it did, so inserting a team template never overwrites the person's choice.
		"signs": email_library.signs_off(doc),
	}


def merge_fields(record):
	"""``record`` as a template's context, holding only what the person may read.

	frappe's ``apply_fieldlevel_read_permissions`` deletes every field of the record and of its child
	rows above the session's permlevel access, as the Desk form hides them: a Project's money totals sit
	at permlevel 3 on purpose, and must not reach a draft through a template that names one. The add-on
	endpoint has already switched the session to the person. ``as_dict`` then reads a deleted number back
	as 0.0 (``get_valid_dict`` casts every float-like field), which a template would print as if it were
	the figure, so each deleted field is blanked instead. Not removed: frappe renders with
	``DebugUndefined``, which prints a missing name back as its own placeholder."""
	tables = [t.fieldname for t in record.meta.get_table_fields(include_computed=True)]
	children = {f: list(record.get(f) or []) for f in tables}
	had = {id(d): set(vars(d)) for d in [record, *(c for rows in children.values() for c in rows)]}
	record.apply_fieldlevel_read_permissions()
	context = record.as_dict()
	pairs = [(record, context)]
	# Not strict: a table the person cannot read at all comes back empty while its rows were loaded.
	for f in tables:
		pairs += zip(children[f], context.get(f) or [], strict=False)
	for doc, values in pairs:
		for fieldname in had[id(doc)] - set(vars(doc)):
			if fieldname in values:
				values[fieldname] = ""
	return context


_BLOCK_END = re.compile(r"</(p|div|ul|ol|h[1-6])\s*>", re.IGNORECASE)
_ITEM_END = re.compile(r"</li\s*>", re.IGNORECASE)
_LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_LIST_ITEM = re.compile(r"<li[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def plain_text(html):
	"""The plain-text twin of a rendered template, for mail clients that do not show HTML: paragraphs
	as blank-line-separated lines, list items as ``- item``."""
	text = _LIST_ITEM.sub("- ", html or "")
	text = _ITEM_END.sub("\n", text)
	text = _BLOCK_END.sub("\n\n", text)
	text = _LINE_BREAK.sub("\n", text)
	text = unescape(_TAG.sub("", text))
	lines = [line.strip() for line in text.splitlines()]
	out, blank = [], False
	for line in lines:
		if not line:
			blank = bool(out)
			continue
		if blank:
			out.append("")
		out.append(line)
		blank = False
	return "\n".join(out)
