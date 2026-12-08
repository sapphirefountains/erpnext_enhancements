# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Which quotation went out, to whom, and which one the customer said yes to. Pure: no frappe.

The Quotes overview (v1.889.0) puts every quotation of a deal or a project on one screen. This module
is the whole decision: :mod:`quotes_overview` only fetches what the viewer may read and hands it here,
so every rule below runs under plain ``unittest`` (``tests/test_quotes_overview_math.py``).

A quotation row answers four questions:

* **What is it?** Number, estimate and revision, price, valid-till date, and a display status that
  folds ERPNext's ``docstatus`` and ``status`` into one word (Draft, Open, Expired, Ordered, Lost,
  Canceled).
* **Who issued it?** The Quotation's owner and creation time: Issue Quotation creates it, so that is
  who pressed the button and when.
* **Was it sent?** From the emails recorded against the Quotation (``Communication``) and, when a
  delivery failed, the email queue. A printed or hand-delivered quote leaves no record, so the answer
  is "No email on record", never "not sent".
* **Did the customer answer?** The ``response`` block, below.

**The response block is the extension point.** Today nobody records a customer's answer, so it is
worked out from what exists, by *providers* tried strongest first (``RESPONSE_PROVIDERS``): an
explicit response record, then a Sales Order, then Lost, then the Estimate's own Accepted status, then
a contract schedule built from the estimate. Each returns the same small shape::

    {"state": "accepted" | "rejected" | "none",
     "kind": "customer" | "salesperson" | "sales_order" | "lost" | "estimate" | "contract_schedule" | ...,
     "label": "what to print", "on": "date or None", "by": "who or None", "note": "...",
     "recorded": True when somebody (or the system) recorded it, False when it is inferred}

The later design (login-free Accept/Reject links and a salesperson's accept-on-behalf record) needs
no change here beyond feeding its records in as ``responses`` (a list of ``{quotation, state, kind,
on, by, via, note}``): ``explicit_response`` already reads them and wins over every inference, the
newest record deciding. ``quotes_overview.fetch_responses`` is the one loader to fill.

Dates and times arrive and leave as the ISO strings frappe's ``get_all`` returns or as ``date`` and
``datetime`` objects; they are only ever compared, never parsed, except ``valid_till``.
"""

import datetime

#: Statuses ERPNext gives a quotation the customer ordered from.
ORDERED = ("Ordered", "Partially Ordered")
#: Communication / email queue states that mean the email did not go.
FAILED = ("Error", "Bounced", "Rejected", "Expired", "Soft-Bounced", "Failed")
#: ...and the ones that mean it is still on its way.
PENDING = ("Not Sent", "Sending", "Delayed", "Queued", "Scheduled")
#: A state that means the mail server took it.
DELIVERED = ("Sent", "Opened", "Delivered", "Clicked")

#: What the cards call each state of the estimate the quotation came from.
ESTIMATE_NOTES = {"Superseded": "A newer revision replaced this estimate."}


def _text(value):
	return "" if value is None else str(value)


def _day(value):
	"""A date from a date, a datetime or an ISO string; None when it is none of them."""
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	if isinstance(value, str) and len(value) >= 10:
		try:
			return datetime.date.fromisoformat(value[:10])
		except ValueError:
			return None
	return None


def _stamp(value):
	"""A sortable string for a creation / modified value."""
	if isinstance(value, (datetime.datetime, datetime.date)):
		return value.isoformat()
	return _text(value)


def display_status(quotation, today, reasons=None):
	"""The one word and tone for a quotation. ``tone`` is good / warn / danger / neutral.

	``Open`` past its ``valid_till`` reads Expired even before ERPNext's nightly job writes it down.
	A cancelled document is Canceled whatever its stored ``status`` says.
	"""
	docstatus = int(quotation.get("docstatus") or 0)
	status = _text(quotation.get("status"))
	reasons = [r for r in (reasons or []) if r]
	if docstatus == 2 or status == "Cancelled":
		return {"key": "canceled", "label": "Canceled", "tone": "neutral", "detail": ""}
	if docstatus == 0 or status == "Draft":
		return {"key": "draft", "label": "Draft", "tone": "neutral", "detail": "Not yet submitted."}
	if status == "Lost":
		detail = ", ".join(reasons) or _text(quotation.get("order_lost_reason"))
		return {"key": "lost", "label": "Lost", "tone": "danger", "detail": detail}
	if status in ORDERED:
		return {
			"key": "ordered" if status == "Ordered" else "partially_ordered",
			"label": status,
			"tone": "good",
			"detail": "",
		}
	valid = _day(quotation.get("valid_till"))
	if status == "Expired" or (valid and valid < today):
		return {
			"key": "expired",
			"label": "Expired",
			"tone": "warn",
			"detail": f"Valid until {valid.isoformat()}." if valid else "",
		}
	label = status or "Open"
	return {"key": "open", "label": label, "tone": "neutral", "detail": ""}


def _addresses(*fields):
	"""Distinct addresses from comma-separated strings, in the order written (compared without case)."""
	seen, out = set(), []
	for field in fields:
		for raw in _text(field).replace(";", ",").split(","):
			address = raw.strip()
			if address and address.lower() not in seen:
				seen.add(address.lower())
				out.append(address)
	return out


def _email_state(comm, queue_status):
	"""``sent`` / ``failed`` / ``pending`` for one email. The queue knows better than the Communication."""
	for status in (queue_status, comm.get("delivery_status")):
		status = _text(status).strip()
		if status in FAILED:
			return "failed"
		if status in PENDING:
			return "pending"
		if status in DELIVERED:
			return "sent"
	# A sent Communication with no status at all was handed to the mail server.
	return "sent"


def sent_summary(quotation, communications, queue_status):
	"""When it was emailed, to whom, and whether it got there.

	``communications`` are the Sent emails recorded against this quotation; ``queue_status`` maps a
	Communication name to its Email Queue status. Counts the newest email's state first: a failure
	followed by a good resend reads Sent.
	"""
	docstatus = int(quotation.get("docstatus") or 0)
	entries = []
	for comm in sorted(communications, key=lambda c: _stamp(c.get("creation")), reverse=True):
		entries.append(
			{
				"communication": comm.get("name"),
				"on": _stamp(comm.get("creation")) or None,
				"to": _addresses(comm.get("recipients")),
				"cc": _addresses(comm.get("cc")),
				"sender": _text(comm.get("sender")),
				"state": _email_state(comm, queue_status.get(comm.get("name"))),
			}
		)
	if not entries:
		if docstatus == 0:
			return {
				"state": "none",
				"label": "Draft, not sent",
				"entries": [],
				"to": [],
				"last_on": None,
				"count": 0,
			}
		return {
			"state": "none",
			"label": "No email on record",
			"note": "A printed or hand-delivered quotation leaves no record here.",
			"entries": [],
			"to": [],
			"last_on": None,
			"count": 0,
		}
	delivered = [e for e in entries if e["state"] == "sent"]
	newest = entries[0]
	if newest["state"] == "sent" or delivered:
		state = "sent" if delivered else newest["state"]
		# A newer failed attempt after a good one is still worth saying.
		failed_after = newest["state"] == "failed" and delivered
		basis = delivered[0] if delivered else newest
		label = "Emailed"
		if failed_after:
			label = "Emailed, a later email failed"
	elif newest["state"] == "failed":
		state, basis, label = "failed", newest, "Email failed"
	else:
		state, basis, label = "pending", newest, "Email on its way"
	to = []
	for entry in delivered or [newest]:
		for address in entry["to"] + entry["cc"]:
			if address.lower() not in [t.lower() for t in to]:
				to.append(address)
	return {
		"state": state,
		"label": label,
		"entries": entries,
		"to": to,
		"last_on": basis["on"],
		"count": len(entries),
	}


# --------------------------------------------------------------------------- the customer's answer


def _none(label="No answer on record"):
	return {
		"state": "none",
		"kind": "",
		"label": label,
		"on": None,
		"by": None,
		"note": "",
		"recorded": False,
	}


def explicit_response(ctx):
	"""A customer's (or a salesperson's) recorded answer. None until such records exist.

	``ctx["responses"]`` is a list of ``{state, kind, on, by, via, note}`` for this quotation, state
	``accepted`` or ``rejected``. The newest wins: a customer who said no and then yes is a yes.
	"""
	records = [r for r in ctx.get("responses") or [] if r.get("state") in ("accepted", "rejected")]
	if not records:
		return None
	record = sorted(records, key=lambda r: _stamp(r.get("on")))[-1]
	kind = record.get("kind") or "customer"
	who = {"customer": "the customer", "salesperson": "a salesperson, for the customer"}.get(kind, kind)
	word = "Accepted" if record["state"] == "accepted" else "Rejected"
	return {
		"state": record["state"],
		"kind": kind,
		"label": f"{word} by {who}",
		"on": _stamp(record.get("on")) or None,
		"by": record.get("by"),
		"note": _text(record.get("note")),
		"recorded": True,
	}


def sales_order_response(ctx):
	"""Ordered or Partially Ordered: a Sales Order was made from it, which is as good as a yes."""
	q = ctx["quotation"]
	if int(q.get("docstatus") or 0) != 1 or _text(q.get("status")) not in ORDERED:
		return None
	orders = ctx.get("orders") or []
	first = sorted(orders, key=lambda o: _stamp(o.get("transaction_date")))[0] if orders else None
	partly = _text(q.get("status")) == "Partially Ordered"
	return {
		"state": "accepted",
		"kind": "sales_order",
		"label": "Partly ordered" if partly else "Ordered",
		"on": _stamp(first.get("transaction_date")) if first else None,
		"by": None,
		"note": ("Sales Order " + ", ".join(o["name"] for o in orders)) if orders else "",
		"recorded": True,
	}


def lost_response(ctx):
	"""Marked Lost, with its reasons: the closest thing to a recorded no."""
	q = ctx["quotation"]
	if int(q.get("docstatus") or 0) != 1 or _text(q.get("status")) != "Lost":
		return None
	reasons = [r for r in ctx.get("reasons") or [] if r] or (
		[_text(q.get("order_lost_reason"))] if q.get("order_lost_reason") else []
	)
	return {
		"state": "rejected",
		"kind": "lost",
		"label": "Marked lost",
		"on": _stamp(q.get("modified")) or None,
		"by": None,
		"note": ", ".join(reasons),
		"recorded": True,
	}


def estimate_response(ctx):
	"""The estimate behind it was marked Accepted and this is the quotation it issued last."""
	est = ctx.get("estimate")
	q = ctx["quotation"]
	if not est or est.get("status") != "Accepted" or est.get("quotation") != q.get("name"):
		return None
	if int(q.get("docstatus") or 0) == 2:
		return None
	return {
		"state": "accepted",
		"kind": "estimate",
		"label": "Estimate marked Accepted",
		"on": None,
		"by": None,
		"note": f"{est.get('name')}",
		"recorded": True,
	}


def schedule_response(ctx):
	"""A contract schedule of values was built from this quotation's estimate: work was agreed on it.

	Inferred, not recorded: nobody typed "the customer accepted". Only the estimate's newest quotation
	counts, so an older revision's quote does not pick up a schedule made from a later one.
	"""
	est = ctx.get("estimate")
	q = ctx["quotation"]
	schedules = ctx.get("schedules") or []
	if not est or not schedules or est.get("quotation") != q.get("name"):
		return None
	if int(q.get("docstatus") or 0) != 1:
		return None
	return {
		"state": "accepted",
		"kind": "contract_schedule",
		"label": "Contract schedule built from it",
		"on": None,
		"by": None,
		"note": ", ".join(s["name"] for s in schedules),
		"recorded": False,
	}


#: Strongest first. A later customer-response record joins at the top and nothing else moves.
RESPONSE_PROVIDERS = (
	explicit_response,
	sales_order_response,
	lost_response,
	estimate_response,
	schedule_response,
)


def response_for(ctx):
	for provider in RESPONSE_PROVIDERS:
		found = provider(ctx)
		if found:
			return found
	status = _text(ctx["quotation"].get("status"))
	if int(ctx["quotation"].get("docstatus") or 0) == 1 and status == "Expired":
		return _none("Expired with no answer")
	return _none()


# ------------------------------------------------------------------------------------ the overview


def _row(q, ctx_all, today, show_amounts):
	name = q["name"]
	reasons = ctx_all["reasons"].get(name, [])
	estimate = ctx_all["estimates"].get(q.get("custom_estimate")) if q.get("custom_estimate") else None
	status = display_status(q, today, reasons)
	ctx = {
		"quotation": q,
		"estimate": estimate,
		"reasons": reasons,
		"orders": ctx_all["orders"].get(name, []),
		"schedules": ctx_all["schedules"].get(q.get("custom_estimate"), []) if estimate else [],
		"responses": ctx_all["responses"].get(name, []),
	}
	sent = sent_summary(q, ctx_all["communications"].get(name, []), ctx_all["queue"])
	response = response_for(ctx)
	owner = _text(q.get("owner"))
	flags = []
	if estimate and estimate.get("status") == "Superseded":
		flags.append(ESTIMATE_NOTES["Superseded"])
	if status["key"] in ("open", "expired", "ordered", "partially_ordered") and sent["state"] == "none":
		flags.append("Submitted but never emailed from here.")
	if sent["state"] == "failed":
		flags.append("The email did not go through. Send it again.")
	return {
		"name": name,
		"status": status,
		"docstatus": int(q.get("docstatus") or 0),
		"grand_total": q.get("grand_total") if show_amounts else None,
		"currency": q.get("currency"),
		"valid_till": _text(q.get("valid_till")) or None,
		"transaction_date": _text(q.get("transaction_date")) or None,
		"customer_name": _text(q.get("customer_name") or q.get("party_name")),
		"estimate": (
			{
				"name": estimate["name"],
				"revision": estimate.get("revision"),
				"status": estimate.get("status"),
				"can_open": bool(estimate.get("can_open")),
			}
			if estimate
			else (
				{"name": q.get("custom_estimate"), "revision": None, "status": None, "can_open": False}
				if q.get("custom_estimate")
				else None
			)
		),
		"issued_by": ctx_all["users"].get(owner) or owner,
		"issued_on": _stamp(q.get("creation")) or None,
		"updated_on": _stamp(q.get("modified")) or None,
		"sent": sent,
		"response": response,
		"flags": flags,
	}


def build(
	quotations,
	today,
	estimates=None,
	communications=None,
	queue=None,
	reasons=None,
	orders=None,
	schedules=None,
	responses=None,
	users=None,
	show_amounts=True,
):
	"""The overview: ``{"groups": [...], "rows": [...], "summary": {...}}``.

	``quotations`` are dicts the viewer may read; ``estimates`` maps an estimate name to ``{name,
	revision, status, quotation, can_open}``; ``communications`` / ``reasons`` / ``orders`` /
	``responses`` map a quotation name to its lists; ``schedules`` maps an estimate name to the schedules
	built from it; ``queue`` maps a Communication to its email queue status. Newest quotation first,
	grouped by estimate (newest revision first; quotations with no estimate last).
	"""
	ctx_all = {
		"estimates": estimates or {},
		"communications": communications or {},
		"queue": queue or {},
		"reasons": reasons or {},
		"orders": orders or {},
		"schedules": schedules or {},
		"responses": responses or {},
		"users": users or {},
	}
	rows = [
		_row(q, ctx_all, today, show_amounts)
		for q in sorted(quotations, key=lambda q: (_stamp(q.get("creation")), q["name"]), reverse=True)
	]
	groups = {}
	for row in rows:
		est = row["estimate"]
		key = est["name"] if est else ""
		group = groups.setdefault(
			key,
			{
				"estimate": est["name"] if est else None,
				"revision": est.get("revision") if est else None,
				"estimate_status": est.get("status") if est else None,
				"can_open": bool(est and est.get("can_open")),
				"rows": [],
			},
		)
		group["rows"].append(row)
	ordered = sorted(
		groups.values(),
		key=lambda g: (g["estimate"] is not None, g["revision"] or 0, g["rows"][0]["issued_on"] or ""),
		reverse=True,
	)
	accepted = [r["name"] for r in rows if r["response"]["state"] == "accepted" and r["docstatus"] == 1]
	rejected = [r["name"] for r in rows if r["response"]["state"] == "rejected"]
	emailed = [r["name"] for r in rows if r["sent"]["state"] in ("sent",)]
	summary = {
		"total": len(rows),
		"emailed": len(emailed),
		"accepted": accepted,
		"rejected": rejected,
		"warnings": [],
	}
	if len(accepted) > 1:
		summary["warnings"].append(
			f"{len(accepted)} quotations show as accepted ({', '.join(accepted)}). Check which one the customer agreed to."
		)
	elif emailed and not accepted and not rejected:
		summary["warnings"].append("No answer is on record for the quotations that were emailed.")
	return {"groups": ordered, "rows": rows, "summary": summary, "show_amounts": bool(show_amounts)}
