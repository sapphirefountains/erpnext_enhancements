# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The campaign's own record of who it has sent to: one Campaign Recipient row per email (v1.931.0).

**The Email Queue cannot be that record.** frappe deletes Email Queue rows after 30 days (its
``"Email Queue": 30`` log setting), so a campaign that worked out "who is left" from the queue would
send to everyone again once its rows were cleared, for instance after sending had been switched off
for a month. And frappe sometimes queues nothing at all: it drops an address on the global
unsubscribe list or ending in ``.invalid``, and one it cannot parse, and returns an empty list. Such
an address would stay "to do" forever, take a slot in every run, and keep the campaign from ever
finishing.

So a row is written for every email the campaign tries to send, **before** frappe is asked, and an
address with a row is never tried again. The row then follows the email: Queued, Sent or Failed as
its Email Queue row finishes (``sync``), Failed at once when frappe queued nothing, Stopped when a
stop deleted it unsent. It also names the Contact or Lead and the Account the email went to.

From v1.932.0 the row also carries what the email did: when the open pixel first fired and how
often (an indicator, never a fact, see ``tracking``), and when the person unsubscribed from it. The
Contact, Lead and Account forms show their rows in a Campaigns panel (``history``), in place of
the Communication per email that frappe would otherwise put on every timeline.
"""

import frappe
from frappe import _

DOCTYPE = "Campaign Recipient"
CAMPAIGN = "Newsletter"

QUEUED = "Queued"
SENT = "Sent"
FAILED = "Failed"
STOPPED = "Stopped"
STATUSES = (QUEUED, SENT, FAILED, STOPPED)
#: Email Queue status -> row status. "Not Sent" and "Sending" leave the row Queued.
FROM_QUEUE = {"Sent": SENT, "Partially Sent": SENT, "Error": FAILED}
PANEL_LIMIT = 50


def available():
	"""Whether the log's table exists (a site mid-migrate, or ERPNext's test bootstrap, may lack it)."""
	try:
		return bool(frappe.db.has_column(DOCTYPE, "campaign"))
	except Exception:
		return False


def logged(campaign):
	"""Every address the campaign has a row for: everyone it has already tried."""
	if not available():
		return []
	return frappe.get_all(
		DOCTYPE, filters={"reference_doctype": CAMPAIGN, "campaign": campaign}, pluck="email"
	)


def start_row(doc, email, person):
	"""Write the row for one email about to be queued; returns its name."""
	person = person or {}
	row = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"reference_doctype": CAMPAIGN,
			"campaign": doc.name,
			"subject": str(doc.get("subject") or "")[:140],
			"email": email,
			"status": QUEUED,
			"queued_on": frappe.utils.now(),
			"contact": person.get("contact") or None,
			"lead": person.get("lead") or None,
			"customer": person.get("customer") or None,
		}
	)
	row.insert(ignore_permissions=True)
	return row.name


def queue_name(queued):
	"""The Email Queue name from what ``frappe.sendmail`` returned (a document, a list of them, or [])."""
	if isinstance(queued, list | tuple):
		queued = queued[0] if queued else None
	return getattr(queued, "name", None) if queued else None


def queued_as(row, queued):
	"""Record where the email went; when frappe queued nothing, the row is Failed and is not retried."""
	name = queue_name(queued)
	if name:
		frappe.db.set_value(DOCTYPE, row, "email_queue", name, update_modified=False)
	else:
		frappe.db.set_value(DOCTYPE, row, "status", FAILED, update_modified=False)


def sync(campaign):
	"""Move Queued rows on to Sent or Failed as their Email Queue rows finish. Returns how many moved."""
	if not available():
		return 0
	moved = 0
	for row in frappe.db.sql(
		"select cr.name, q.status, q.modified from `tabCampaign Recipient` cr "
		"join `tabEmail Queue` q on q.name = cr.email_queue "
		"where cr.reference_doctype = %s and cr.campaign = %s and cr.status = %s",
		(CAMPAIGN, campaign, QUEUED),
		as_dict=True,
	):
		status = FROM_QUEUE.get(row.status)
		if not status:
			continue
		values = {"status": status}
		if status == SENT:
			values["sent_on"] = row.modified
		frappe.db.set_value(DOCTYPE, row.name, values, update_modified=False)
		moved += 1
	return moved


def stopped(queue_names):
	"""The rows whose queued email a stop deleted before it went out."""
	if not queue_names or not available():
		return
	for name in frappe.get_all(
		DOCTYPE, filters={"email_queue": ("in", list(queue_names)), "status": QUEUED}, pluck="name"
	):
		frappe.db.set_value(DOCTYPE, name, "status", STOPPED, update_modified=False)


def opened(row):
	"""The pixel fired: count it, and keep the first time."""
	frappe.db.sql(
		"update `tabCampaign Recipient` set open_count = coalesce(open_count, 0) + 1, "
		"opened_on = coalesce(opened_on, %s) where name = %s",
		(frappe.utils.now(), row),
	)


def unsubscribed(email, campaign):
	"""The person unsubscribed through this campaign's email; the first date is kept."""
	if not campaign or not email or not available():
		return
	for name in frappe.get_all(
		DOCTYPE,
		filters={
			"reference_doctype": CAMPAIGN,
			"campaign": campaign,
			"email": email,
			"unsubscribed_on": ("is", "not set"),
		},
		pluck="name",
	):
		frappe.db.set_value(DOCTYPE, name, "unsubscribed_on", frappe.utils.now(), update_modified=False)


STATUS_KEYS = tuple(status.lower() for status in STATUSES)
COUNT_KEYS = (*STATUS_KEYS, "opened", "unsubscribed")


def counts(campaign):
	"""``{"queued", "sent", "failed", "stopped", "opened", "unsubscribed"}`` for the campaign, as of now.

	A Queued row whose Email Queue row has finished counts as finished here, so the form is right
	between two runs of ``sync``; reading never writes."""
	out = dict.fromkeys(COUNT_KEYS, 0)
	if not available():
		return out
	for row in frappe.db.sql(
		"select cr.status, q.status as queue_status, count(*) as n, "
		"sum(cr.opened_on is not null) as opened, sum(cr.unsubscribed_on is not null) as unsubscribed "
		"from `tabCampaign Recipient` cr left join `tabEmail Queue` q on q.name = cr.email_queue "
		"where cr.reference_doctype = %s and cr.campaign = %s group by cr.status, q.status",
		(CAMPAIGN, campaign),
		as_dict=True,
	):
		status = row.status
		if status == QUEUED:
			status = FROM_QUEUE.get(row.queue_status, QUEUED)
		key = str(status or "").lower()
		if key in STATUS_KEYS:
			out[key] += int(row.n or 0)
		out["opened"] += int(row.opened or 0)
		out["unsubscribed"] += int(row.unsubscribed or 0)
	return out


# --- the Campaigns panel on the Contact, Lead and Account forms -----------------------------------

PANEL_FIELD = {"Contact": "contact", "Lead": "lead", "Customer": "customer"}


def failed(emails):
	"""The addresses among ``emails`` that a campaign email has failed to: a Failed row in the log.

	That is a refusal at sending time (the mail server said no, or frappe queued nothing). frappe keeps
	no bounce record of its own for mail sent over SMTP: Communication's "Bounced" is set only by an
	email service's webhooks, so a bounce that comes back later as a message is not seen here."""
	wanted = {str(e or "").strip().lower() for e in emails or ()} - {""}
	found = set()
	if not wanted or not available():
		return found
	wanted_list = sorted(wanted)
	for start in range(0, len(wanted_list), 500):
		for address in frappe.db.sql(
			f"select distinct email from `tab{DOCTYPE}` where status = %(failed)s "
			"and lower(trim(`email`)) in %(emails)s",
			{"failed": FAILED, "emails": tuple(wanted_list[start : start + 500])},
			pluck=True,
		):
			address = str(address or "").strip().lower()
			if address in wanted:
				found.add(address)
	return found


@frappe.whitelist(methods=["GET"])
def history(doctype, name):
	"""The campaign emails a Contact, Lead or Account (Customer) was sent, newest first.

	Only for someone who can read the Campaign Recipient log itself (System Manager and Marketing
	Manager): the rows name each campaign's subject and recipients, and reading a Customer is not
	reason enough to see those. Anyone else gets no rows, and the form shows no panel. A Contact's
	or Lead's rows are the ones naming it and the ones sent to any address it holds, so an email
	that went to the address before this record existed shows here too."""
	field = PANEL_FIELD.get(doctype)
	if not field or not isinstance(name, str) or not name:
		frappe.throw(_("Campaign history is kept for Contacts, Leads and Accounts."))
	# The DocType first, then the record: has_permission on a missing name says so in its message.
	if not frappe.has_permission(doctype, "read") or not frappe.db.exists(doctype, name):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if not frappe.has_permission(doctype, "read", doc=name):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if not available() or not frappe.has_permission(DOCTYPE, "read"):
		return {"rows": []}
	# ``field`` comes from PANEL_FIELD, never from the request.
	conditions = [f"`{field}` = %(name)s"]
	params = {"name": name, "campaign_doctype": CAMPAIGN}
	if doctype in ("Contact", "Lead"):
		from erpnext_enhancements.marketing.email_campaigns import consent

		addresses = consent.addresses_of(doctype, name)
		if addresses:
			conditions.append("email in %(addresses)s")
			params["addresses"] = tuple(sorted(addresses))
	rows = frappe.db.sql(
		"select campaign, subject, email, status, queued_on, sent_on, opened_on, unsubscribed_on "
		"from `tabCampaign Recipient` where reference_doctype = %(campaign_doctype)s and ("
		+ " or ".join(conditions)
		+ f") order by queued_on desc limit {PANEL_LIMIT}",
		params,
		as_dict=True,
	)
	return {"rows": rows}
