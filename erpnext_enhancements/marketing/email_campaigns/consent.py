# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Marketing-email consent on Contacts and Leads (v1.931.0).

Each Contact and Lead has a "Marketing emails" field (Not asked, Subscribed, Unsubscribed) with
the date, the source and, for the person's own unsubscribe, the IP address beside it. It is kept
in step with the stock ``unsubscribed`` box, which ERPNext's own Email Campaign reads.

An address counts as one person: when any Contact or Lead holding it says Unsubscribed, no
campaign goes to it (``rules.may_receive``), and an unsubscribe sets every one of them. So does an
unsubscribed Email Group Member row in any group, and an Email Unsubscribe row frappe holds for it
(``refusals_elsewhere``): an address with no Contact or Lead keeps its refusal there.

**A person's own unsubscribe stays until they take it back themselves.** Staff and a Data Import
can neither clear it nor set anyone Subscribed (``rules.consent_edit``), and the date, source and
IP beside the field are written only when the consent changes, never from a form or a sheet.

**An unsubscribe never writes frappe's global Email Unsubscribe.** That row stops every email
frappe sends to the address, so it would also stop contracts, sign-off requests, payment links and
service-visit notices. A campaign unsubscribe is about campaigns.

Addresses live in more than one field here: most customer Contacts keep theirs in
``custom_email`` rather than the Contact Email table, and Leads in ``email_id`` and two custom
fields. Every one is read. A column that does not exist yet (a site mid-migrate, ERPNext's test
bootstrap) is skipped, never assumed.
"""

import frappe
from frappe import _

from erpnext_enhancements.marketing.email_campaigns import recipients, rules

CONSENT_FIELD = "custom_marketing_email"
ON_FIELD = "custom_marketing_email_on"
SOURCE_FIELD = "custom_marketing_email_source"
IP_FIELD = "custom_marketing_email_ip"

#: Every field that holds an address, per doctype. The Contact Email table is read as well.
ADDRESS_FIELDS = {
	"Contact": ("email_id", "custom_email", "custom_secondary_email_address"),
	"Lead": ("email_id", "custom_contact_email", "custom_account_email"),
}
CHUNK = 500

#: Why ``refusals_elsewhere`` refuses an address: the doctype that holds the refusal. Email
#: Unsubscribe is only ever read here (``unsubscribe`` never writes it).
MEMBER_REFUSAL = "Email Group Member"
LIST_REFUSAL = "Email Unsubscribe"
#: Email Unsubscribe rows that speak for campaigns: frappe's own newsletter and group unsubscribes.
CAMPAIGN_REFERENCES = ("Newsletter", "Email Group")


def _has_column(doctype, field):
	# has_column raises, rather than returning False, when the table itself is missing.
	try:
		return bool(frappe.db.has_column(doctype, field))
	except Exception:
		return False


def _address_columns(doctype):
	return [field for field in ADDRESS_FIELDS[doctype] if _has_column(doctype, field)]


def _chunks(items):
	items = sorted(items)
	for start in range(0, len(items), CHUNK):
		yield tuple(items[start : start + CHUNK])


def _wanted(emails):
	return {rules.normalize_email(e) for e in emails or ()} - {""}


def _matchable(column):
	"""An address column as the lookups compare it: ``lower(trim(column))``.

	``wanted`` is already trimmed and lower-cased (``rules.normalize_email``). MariaDB's default
	collation ignores case and *trailing* spaces in a comparison, but not leading ones, so a stored
	" pat@example.com" would never match and that person's refusal would be missed. The function
	keeps the lookup off the column's index; these tables are small enough for that."""
	return f"lower(trim(`{column}`))"


def _rows_by_address(doctype, wanted, extra):
	"""``{address: [row]}`` for rows of ``doctype`` holding one of the ``wanted`` addresses."""
	columns = _address_columns(doctype)
	found = {}
	if not columns or not wanted:
		return found
	# Column names come from ADDRESS_FIELDS and the callers' constants, never from a request.
	select = ", ".join(f"`{c}`" for c in ("name", *columns, *extra))
	where = " or ".join(f"{_matchable(c)} in %(emails)s" for c in columns)
	for chunk in _chunks(wanted):
		for row in frappe.db.sql(
			f"select {select} from `tab{doctype}` where {where}", {"emails": chunk}, as_dict=True
		):
			for column in columns:
				address = rules.normalize_email(row.get(column))
				if address in wanted:
					found.setdefault(address, {})[row.name] = row
	return {address: list(rows.values()) for address, rows in found.items()}


def _contacts_from_table(wanted):
	"""``{address: {contact name}}`` from the Contact Email table."""
	found = {}
	if not wanted:
		return found
	for chunk in _chunks(wanted):
		for row in frappe.db.sql(
			"select parent, email_id from `tabContact Email` "
			f"where parenttype = 'Contact' and {_matchable('email_id')} in %(emails)s",
			{"emails": chunk},
			as_dict=True,
		):
			address = rules.normalize_email(row.email_id)
			if address in wanted:
				found.setdefault(address, set()).add(row.parent)
	return found


def _contacts_by_name(names, extra):
	rows = {}
	for chunk in _chunks(names):
		for row in frappe.db.sql(
			f"select {', '.join(f'`{c}`' for c in ('name', *extra))} from `tabContact` where name in %(names)s",
			{"names": chunk},
			as_dict=True,
		):
			rows[row.name] = row
	return rows


def _consent_columns(doctype):
	return ["unsubscribed", *(f for f in (CONSENT_FIELD, SOURCE_FIELD) if _has_column(doctype, f))]


def records_for(emails):
	"""``{address: [{"doctype", "name", "value", "box", "source"}]}``: every Contact and Lead holding
	each address.

	An address with no record maps to an empty list."""
	wanted = _wanted(emails)
	found = {address: {} for address in wanted}

	def add(doctype, row, address):
		found[address][(doctype, row.name)] = {
			"doctype": doctype,
			"name": row.name,
			"value": row.get(CONSENT_FIELD) or rules.NOT_ASKED,
			"box": 1 if row.get("unsubscribed") else 0,
			"source": row.get(SOURCE_FIELD) or "",
		}

	for doctype in ADDRESS_FIELDS:
		extra = _consent_columns(doctype)
		for address, rows in _rows_by_address(doctype, wanted, extra).items():
			for row in rows:
				add(doctype, row, address)

	by_table = _contacts_from_table(wanted)
	names = set().union(*by_table.values()) if by_table else set()
	contacts = _contacts_by_name(names, _consent_columns("Contact")) if names else {}
	for address, contact_names in by_table.items():
		for name in contact_names:
			if name in contacts:
				add("Contact", contacts[name], address)

	return {address: list(records.values()) for address, records in found.items()}


def addresses_of(doctype, name):
	"""Every address one Contact or Lead holds, normalized: its address fields, and for a Contact
	the Contact Email table too (v1.932.0, for the Campaigns panel)."""
	if doctype not in ADDRESS_FIELDS or not name:
		return set()
	found = set()
	columns = _address_columns(doctype)
	if columns:
		# Column names come from ADDRESS_FIELDS, never from a request.
		select = ", ".join(f"`{c}`" for c in columns)
		for row in frappe.db.sql(
			f"select {select} from `tab{doctype}` where name = %s", (name,), as_dict=True
		):
			found.update(rules.normalize_email(row.get(column)) for column in columns)
	if doctype == "Contact":
		found.update(
			rules.normalize_email(email)
			for email in frappe.db.sql(
				"select email_id from `tabContact Email` where parenttype = 'Contact' and parent = %s",
				(name,),
				pluck=True,
			)
		)
	return found - {""}


def refusals_elsewhere(emails):
	"""``{address: MEMBER_REFUSAL | LIST_REFUSAL}`` for the addresses among ``emails`` refused outside
	any Contact or Lead.

	An unsubscribed Email Group Member row in *any* group, not only the campaign's own (the
	newsletter app's ``get_recipients`` already leaves those out), and an Email Unsubscribe row that
	is global or was made for a Newsletter or an Email Group. Without them an address with no
	Contact or Lead, unsubscribed through one group, would get the next campaign sent to another."""
	wanted = _wanted(emails)
	found = {}
	if not wanted:
		return found
	# Each refusal is named after the doctype it is read from.
	for doctype, condition in (
		(MEMBER_REFUSAL, "unsubscribed = 1"),
		(LIST_REFUSAL, "(global_unsubscribe = 1 or reference_doctype in %(references)s)"),
	):
		if not _has_column(doctype, "email"):
			continue
		for chunk in _chunks(wanted):
			for address in frappe.db.sql(
				f"select email from `tab{doctype}` where {condition} and {_matchable('email')} in %(emails)s",
				{"emails": chunk, "references": CAMPAIGN_REFERENCES},
				pluck=True,
			):
				address = rules.normalize_email(address)
				if address in wanted:
					found.setdefault(address, doctype)
	return found


def refused(emails):
	"""The addresses among ``emails`` that must get no campaign: a Contact or Lead says so, or an
	Email Group Member row or an Email Unsubscribe row does (``refusals_elsewhere``)."""
	elsewhere = refusals_elsewhere(emails)
	return {
		address
		for address, records in records_for(emails).items()
		if address in elsewhere or not rules.may_receive(records)
	}


def consent_by_address(emails):
	"""``{address: Not asked | Subscribed | Unsubscribed}`` (``rules.consent_of``)."""
	return {address: rules.consent_of(records) for address, records in records_for(emails).items()}


def unsubscribe(email, source, ip=None, campaign=None):
	"""Set ``email`` to Unsubscribed everywhere it appears. Returns what changed.

	Every Contact and Lead holding it, with the date, source and IP, and every Email Group Member
	for it. Never writes Email Unsubscribe.

	A record the person already unsubscribed themselves keeps its first date. One that staff
	unsubscribed is written again, with this source: the refusal is now the person's own, which
	only they can take back (``rules.consent_edit``)."""
	email = rules.normalize_email(email)
	changed = {"records": 0, "members": 0}
	if not email:
		return changed
	now = frappe.utils.now_datetime()
	for record in records_for([email]).get(email, []):
		if (
			record["value"] == rules.UNSUBSCRIBED
			and record["box"]
			and (record["source"] in rules.SELF_SOURCES or not _has_column(record["doctype"], SOURCE_FIELD))
		):
			continue
		doctype = record["doctype"]
		values = {"unsubscribed": 1}
		if _has_column(doctype, CONSENT_FIELD):
			values.update({CONSENT_FIELD: rules.UNSUBSCRIBED, ON_FIELD: now, SOURCE_FIELD: source})
			values[IP_FIELD] = (ip or "")[:140]
		frappe.db.set_value(doctype, record["name"], values)
		_note(doctype, record["name"], source, campaign)
		changed["records"] += 1

	# Matched as the lookups match (``_matchable``): a row stored as " pat@example.com" is the same
	# person, and a plain filter would leave it subscribed.
	for member in frappe.db.sql(
		f"select name from `tab{MEMBER_REFUSAL}` where unsubscribed = 0 and {_matchable('email')} = %(email)s",
		{"email": email},
		pluck=True,
	):
		frappe.db.set_value("Email Group Member", member, "unsubscribed", 1)
		changed["members"] += 1
	# The campaign's own row says which email the person left from (v1.932.0).
	recipients.unsubscribed(email, campaign)
	return changed


def _note(doctype, name, source, campaign):
	"""A line on the record's timeline, so whoever opens it sees why the box is ticked."""
	text = f"Unsubscribed from marketing emails ({source})"
	if campaign:
		text += f", from the campaign {campaign}"
	try:
		frappe.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Info",
				"reference_doctype": doctype,
				"reference_name": name,
				"content": frappe.utils.escape_html(text) + ".",
			}
		).insert(ignore_permissions=True)
	except Exception:
		# The unsubscribe itself is already written; a missing timeline line must not undo it.
		frappe.log_error(title="Email campaigns: unsubscribe note failed")


STAMP_FIELDS = (ON_FIELD, SOURCE_FIELD, IP_FIELD)


def _stored(doc):
	"""The record's consent as saved, ``{field: value}``, or None for a new one.

	The before-copy frappe keeps for the save, or the row itself when there is none: what decides
	this must never come from the request."""
	if doc.is_new():
		return None
	before = doc.get_doc_before_save()
	if before is not None:
		return {f: before.get(f) for f in (CONSENT_FIELD, "unsubscribed", *STAMP_FIELDS)}
	return (
		frappe.db.get_value(
			doc.doctype, doc.name, [CONSENT_FIELD, "unsubscribed", *STAMP_FIELDS], as_dict=True
		)
		or {}
	)


def on_validate(doc, method=None):
	"""Contact and Lead ``validate``: keep the field and the box in step, refuse what only the person
	may do, and stamp a change.

	A change made here is a staff edit or a Data Import, so it records the date and the source and
	leaves the IP blank: the IP is the person's own, from their unsubscribe. When the consent does
	not change, the date, source and IP stay as stored, whatever the form or the sheet carried: the
	source is what tells a person's own unsubscribe from a staff one."""
	if not doc.meta.has_field(CONSENT_FIELD):
		return
	stored = _stored(doc)
	before = (
		None
		if stored is None
		else {
			"value": stored.get(CONSENT_FIELD),
			"box": stored.get("unsubscribed"),
			"source": stored.get(SOURCE_FIELD),
		}
	)
	value, box, source, problem = rules.consent_edit(
		before,
		doc.get(CONSENT_FIELD),
		doc.get("unsubscribed"),
		importing=bool(getattr(frappe.flags, "in_import", False)),
	)
	if problem:
		frappe.throw(_(problem), title=_("Marketing emails"))
	doc.set(CONSENT_FIELD, value)
	doc.set("unsubscribed", box)
	if source:
		doc.set(ON_FIELD, frappe.utils.now_datetime())
		doc.set(SOURCE_FIELD, source)
		doc.set(IP_FIELD, "")
	else:
		for field in STAMP_FIELDS:
			doc.set(field, (stored or {}).get(field))


def people(emails):
	"""``{address: {"first_name", "last_name", "full_name", "account_name", "contact", "lead", "customer"}}``.

	The first four are merge fields; the last three name the records for the campaign's log. A
	Contact wins over a Lead, and a Contact with a first name over one without."""
	wanted = _wanted(emails)
	found = {}

	contact_rows = _rows_by_address("Contact", wanted, ["first_name", "last_name", "full_name"])
	by_table = _contacts_from_table(wanted)
	extra_names = set().union(*by_table.values()) if by_table else set()
	table_rows = (
		_contacts_by_name(extra_names, ["first_name", "last_name", "full_name"]) if extra_names else {}
	)
	for address, names in by_table.items():
		contact_rows.setdefault(address, []).extend(table_rows[n] for n in names if n in table_rows)

	all_contacts = {row.name for rows in contact_rows.values() for row in rows}
	accounts = _accounts_of(all_contacts)
	for address, rows in contact_rows.items():
		rows = sorted(rows, key=lambda r: (not (r.get("first_name") or "").strip(), r.name))
		if rows:
			best = rows[0]
			found[address] = {
				"first_name": best.get("first_name"),
				"last_name": best.get("last_name"),
				"full_name": best.get("full_name"),
				"account_name": accounts.get(best.name, ("", ""))[1],
				"contact": best.name,
				"lead": None,
				"customer": accounts.get(best.name, ("", ""))[0] or None,
			}

	missing = wanted - set(found)
	lead_rows = _rows_by_address("Lead", missing, ["first_name", "last_name", "lead_name", "company_name"])
	for address, rows in lead_rows.items():
		best = sorted(rows, key=lambda r: (not (r.get("first_name") or "").strip(), r.name))[0]
		found[address] = {
			"first_name": best.get("first_name"),
			"last_name": best.get("last_name"),
			"full_name": best.get("lead_name"),
			"account_name": best.get("company_name"),
			"contact": None,
			"lead": best.name,
			"customer": None,
		}
	return found


def _accounts_of(contact_names):
	"""``{contact: (customer, customer_name)}`` for the first Account (Customer) it is linked to."""
	accounts = {}
	for chunk in _chunks(contact_names):
		for row in frappe.db.sql(
			"select dl.parent, dl.link_name, c.customer_name from `tabDynamic Link` dl "
			"join `tabCustomer` c on c.name = dl.link_name "
			"where dl.parenttype = 'Contact' and dl.link_doctype = 'Customer' and dl.parent in %(names)s "
			"order by dl.idx",
			{"names": chunk},
			as_dict=True,
		):
			accounts.setdefault(row.parent, (row.link_name, row.customer_name or ""))
	return accounts
