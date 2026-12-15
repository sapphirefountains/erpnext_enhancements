# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The campaign's own record of who it has sent to: one Campaign Recipient row per email (v1.923.0).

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
"""

import frappe

DOCTYPE = "Campaign Recipient"
CAMPAIGN = "Newsletter"

QUEUED = "Queued"
SENT = "Sent"
FAILED = "Failed"
STOPPED = "Stopped"
STATUSES = (QUEUED, SENT, FAILED, STOPPED)
#: Email Queue status -> row status. "Not Sent" and "Sending" leave the row Queued.
FROM_QUEUE = {"Sent": SENT, "Partially Sent": SENT, "Error": FAILED}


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


def counts(campaign):
	"""``{"queued", "sent", "failed", "stopped"}`` for the campaign, as of now.

	A Queued row whose Email Queue row has finished counts as finished here, so the form is right
	between two runs of ``sync``; reading never writes."""
	out = {key.lower(): 0 for key in STATUSES}
	if not available():
		return out
	for row in frappe.db.sql(
		"select cr.status, q.status as queue_status, count(*) as n from `tabCampaign Recipient` cr "
		"left join `tabEmail Queue` q on q.name = cr.email_queue "
		"where cr.reference_doctype = %s and cr.campaign = %s group by cr.status, q.status",
		(CAMPAIGN, campaign),
		as_dict=True,
	):
		status = row.status
		if status == QUEUED:
			status = FROM_QUEUE.get(row.queue_status, QUEUED)
		key = str(status or "").lower()
		if key in out:
			out[key] += int(row.n or 0)
	return out
