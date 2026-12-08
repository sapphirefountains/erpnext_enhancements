# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The Quotes overview: every quotation of a deal or a project, read-only, on one screen (v1.890.0).

Three GET endpoints feed the same panel: :func:`for_opportunity` and :func:`for_project` (a section on
those forms) and :func:`for_estimate` (the Estimate's *Quotes* button, which opens the deal the
estimate belongs to). The rules that decide each column are in :mod:`quotes_overview_math` (pure);
this module only finds what the viewer may read and hands it over.

**Which quotations belong to a deal.** A quotation is the deal's when any of these is true: its
``custom_source_opportunity`` (Issue Quotation's link, and the product configurator's) or its
ERPNext ``opportunity`` names the deal; it is the ``quotation`` of one of the deal's estimates; or its
``custom_estimate`` names one. A project's quotations are those of its source opportunity
(``Project.custom_opportunity``, or an Opportunity whose ``custom_project`` or ``custom_created_project``
names it) plus the estimates filed on the project. The other way round, a deal's projects are those
that name it, plus the one its own ``custom_created_project`` stamps (the hand-off engine writes that).
Revisions of an estimate each keep the quotation they issued, so the
list is the whole history, nothing replaced.

**Permissions, in order.**

* A Quotation is listed only when ``frappe.get_list`` returns it *and* ``frappe.has_permission`` says
  the viewer may read that document. The deal or project itself must be readable, or the endpoint
  refuses.
* ``grand_total`` is requested only when the viewer's field-level read includes it
  (``get_permitted_fields``); otherwise every amount is ``None`` and the panel says so.
* Estimates are never read through the cost wall: the endpoint exposes only an estimate's name,
  revision and status (no money), and only when the viewer may open that estimate. For a viewer who
  may not, the group title is the bare name, with no link, revision or status, and nothing is inferred
  from the estimate (its Accepted status, its schedules): they keep the Quotation rows they can open.
* Emails are shown with the same visibility as the Quotation's own timeline: who it went to (To and
  Cc, never Bcc), when, and whether it went. The email queue contributes only its status word.

**No SQL functions as strings in ``get_all``** (frappe 16 refuses them): every query here is a plain
field list with ``in`` filters.

**An optional lookup never takes the screen down.** Sales Orders, schedules, lost reasons, the queue
and users only sharpen a column; a failure logs one Error Log and the column falls back to what it
has. A permission refusal is not an error and logs nothing.
"""

import frappe
from frappe import _
from frappe.utils import getdate, nowdate

from erpnext_enhancements.estimating import quotes_overview_math as qm

#: More than this and the panel says so rather than drawing a wall (a deal has a handful).
MAX_QUOTATIONS = 100

#: Columns every document has; read for anyone who may read the document at all.
STANDARD_FIELDS = ("name", "owner", "creation", "modified", "docstatus")
#: Quotation fields wanted when the viewer's field-level read allows them.
QUOTE_FIELDS = (
	"status",
	"transaction_date",
	"valid_till",
	"currency",
	"customer_name",
	"party_name",
	"order_lost_reason",
	"grand_total",
	"custom_estimate",
)


def _optional(what, default, func, *args):
	"""Run a lookup that only sharpens a column: a refusal is quiet, any other fault is one Error Log."""
	try:
		return func(*args)
	except frappe.PermissionError:
		return default
	except Exception:
		frappe.log_error(title=f"Quotes overview: {what}", message=frappe.get_traceback())
		return default


def _has_field(doctype, field):
	return bool(frappe.get_meta(doctype).has_field(field))


def _estimate_rows(opportunities, projects, names):
	"""Estimates of the deal or the project, plus any named: ``{name: {...}}``. Names, status, links only."""
	if not frappe.db.table_exists("Estimate"):
		return {}
	rows = {}
	fields = ["name", "revision", "status", "quotation", "opportunity", "project"]
	for field, values in (("opportunity", opportunities), ("project", projects), ("name", names)):
		if values:
			for row in frappe.get_all("Estimate", filters={field: ["in", list(values)]}, fields=fields):
				rows[row.name] = row
	return rows


def _candidate_names(opportunities, projects, estimates):
	"""Names of quotations that may belong, before any permission is applied."""
	names = set()
	for field in ("custom_source_opportunity", "opportunity"):
		if opportunities and _has_field("Quotation", field):
			names.update(
				frappe.get_all(
					"Quotation",
					filters={field: ["in", list(opportunities)]},
					pluck="name",
					order_by="creation desc",
					limit_page_length=MAX_QUOTATIONS + 1,
				)
			)
	names.update(row.quotation for row in estimates.values() if row.get("quotation"))
	if estimates and _has_field("Quotation", "custom_estimate"):
		names.update(
			frappe.get_all(
				"Quotation",
				filters={"custom_estimate": ["in", list(estimates)]},
				pluck="name",
				order_by="creation desc",
				limit_page_length=MAX_QUOTATIONS + 1,
			)
		)
	return names


def _quote_fields():
	"""(fields to read, may the viewer see amounts). Field-level read, as ``fieldlevel_read`` applies it."""
	from frappe.model import get_permitted_fields

	meta = frappe.get_meta("Quotation")
	permitted = set(get_permitted_fields("Quotation", permission_type="read"))
	fields = list(STANDARD_FIELDS) + [f for f in QUOTE_FIELDS if f in permitted and meta.has_field(f)]
	return fields, "grand_total" in permitted


def _readable_quotations(names, fields):
	"""``(quotations, truncated)``: those the viewer may read, by both the list rules and the document rules.

	``truncated`` is decided on the list, **before** the per-document filter: the list is asked for one
	row past the cap, and a row past the cap means there are more than the panel draws. Counting after
	the filter would call a full page complete whenever the filter dropped a row.
	"""
	if not names:
		return [], False
	rows = frappe.get_list(
		"Quotation",
		filters={"name": ["in", sorted(names)]},
		fields=fields,
		order_by="creation desc",
		limit_page_length=MAX_QUOTATIONS + 1,
	)
	truncated = len(rows) > MAX_QUOTATIONS
	readable = [r for r in rows if frappe.has_permission("Quotation", "read", doc=r["name"])]
	return readable[:MAX_QUOTATIONS], truncated


def _lost_reasons(names):
	rows = frappe.get_all(
		"Quotation Lost Reason Detail",
		filters={"parent": ["in", names], "parenttype": "Quotation"},
		fields=["parent", "lost_reason"],
	)
	out = {}
	for row in rows:
		out.setdefault(row.parent, []).append(row.lost_reason)
	return out


def _communications(names):
	rows = frappe.get_all(
		"Communication",
		filters={
			"reference_doctype": "Quotation",
			"reference_name": ["in", names],
			"communication_type": "Communication",
			"communication_medium": "Email",
			"sent_or_received": "Sent",
		},
		fields=["name", "reference_name", "creation", "sender", "recipients", "cc", "delivery_status"],
		order_by="creation desc",
		limit_page_length=500,
	)
	out = {}
	for row in rows:
		out.setdefault(row.reference_name, []).append(row)
	return out


def _queue_status(comm_names):
	if not comm_names:
		return {}
	# Oldest first, so the newest row for a Communication is the one left standing in the dict.
	rows = frappe.get_all(
		"Email Queue",
		filters={"communication": ["in", comm_names]},
		fields=["communication", "status"],
		order_by="creation asc",
	)
	return {r.communication: r.status for r in rows}


def _orders(quotes):
	"""Sales Orders made from the ordered quotations: ``{quotation: [{name, transaction_date}]}``."""
	ordered = [q["name"] for q in quotes if q.get("status") in qm.ORDERED]
	if not ordered or not frappe.has_permission("Sales Order", "read"):
		return {}
	items = frappe.get_all(
		"Sales Order Item",
		filters={"prevdoc_docname": ["in", ordered], "parenttype": "Sales Order"},
		fields=["parent", "prevdoc_docname"],
	)
	parents = sorted({i.parent for i in items})
	if not parents:
		return {}
	orders = {
		o.name: o
		for o in frappe.get_list(
			"Sales Order",
			filters={"name": ["in", parents], "docstatus": 1},
			fields=["name", "transaction_date"],
		)
	}
	out = {}
	for item in items:
		if item.parent in orders:
			out.setdefault(item.prevdoc_docname, [])
			if orders[item.parent] not in out[item.prevdoc_docname]:
				out[item.prevdoc_docname].append(orders[item.parent])
	return out


def _schedules(estimate_names):
	if not estimate_names or not frappe.db.table_exists("Schedule of Values"):
		return {}
	if not frappe.has_permission("Schedule of Values", "read"):
		return {}
	rows = frappe.get_list(
		"Schedule of Values",
		filters={"estimate": ["in", estimate_names], "status": ["in", list(qm.ACCEPTED_SCHEDULE_STATUSES)]},
		fields=["name", "estimate", "status"],
	)
	out = {}
	for row in rows:
		out.setdefault(row.estimate, []).append(row)
	return out


def _users(owners):
	if not owners:
		return {}
	rows = frappe.get_all("User", filters={"name": ["in", owners]}, fields=["name", "full_name"])
	return {r.name: r.full_name or r.name for r in rows}


def fetch_responses(names):
	"""A customer's or salesperson's recorded answers, ``{quotation: [{state, kind, on, by, via, note}]}``.

	Nothing records one today, so this is empty. When the Accept / Reject design lands, this is the one
	function that reads its doctype; ``quotes_overview_math.explicit_response`` already ranks those
	records above every inference. Keep it permission-aware: read through ``frappe.get_list``.
	"""
	return {}


def _overview(opportunities=(), projects=(), estimate_names=()):
	estimates = _estimate_rows(opportunities, projects, estimate_names)
	names = _candidate_names(opportunities, projects, estimates)
	fields, show_amounts = _quote_fields()
	quotes, truncated = _readable_quotations(names, fields)
	quote_names = [q["name"] for q in quotes]

	# An estimate a readable quotation names, found or not by the deal: its revision belongs on the row.
	referenced = {q.get("custom_estimate") for q in quotes if q.get("custom_estimate")} - set(estimates)
	if referenced:
		estimates.update(_estimate_rows((), (), referenced))
	readable_estimates = []
	for row in estimates.values():
		row["can_open"] = bool(frappe.has_permission("Estimate", "read", doc=row.name))
		if row["can_open"]:
			readable_estimates.append(row.name)
		else:
			# Not this viewer's to read: keep the name (the Quotation names it too), drop everything the
			# Estimate alone says, so no revision, status, Accepted answer or schedule is inferred from it.
			row.update({"revision": None, "status": None, "quotation": None})

	communications = _optional("emails", {}, _communications, quote_names) if quote_names else {}
	comm_names = [c.name for rows in communications.values() for c in rows]
	queue = _optional("email queue", {}, _queue_status, comm_names)
	reasons = _optional("lost reasons", {}, _lost_reasons, quote_names) if quote_names else {}
	orders = _optional("sales orders", {}, _orders, quotes)
	schedules = _optional("schedules", {}, _schedules, sorted(readable_estimates))
	responses = _optional("responses", {}, fetch_responses, quote_names)
	users = _optional("users", {}, _users, sorted({q["owner"] for q in quotes if q.get("owner")}))

	result = qm.build(
		quotes,
		today=getdate(nowdate()),
		estimates=estimates,
		communications=communications,
		queue=queue,
		reasons=reasons,
		orders=orders,
		schedules=schedules,
		responses=responses,
		users=users,
		show_amounts=show_amounts,
	)
	result["truncated"] = truncated
	result["max"] = MAX_QUOTATIONS
	return result


def _check_read(doctype, name):
	if not name or not frappe.db.exists(doctype, name):
		frappe.throw(_("{0} {1} was not found.").format(_(doctype), name), frappe.DoesNotExistError)
	frappe.has_permission(doctype, "read", doc=name, throw=True)


def _projects_of_opportunity(opportunity):
	"""Projects that name the deal, plus the one the deal names (``custom_created_project``, hand-off)."""
	out = []
	if _has_field("Project", "custom_opportunity"):
		out += frappe.get_all("Project", filters={"custom_opportunity": opportunity}, pluck="name")
	if _has_field("Opportunity", "custom_created_project"):
		created = frappe.db.get_value("Opportunity", opportunity, "custom_created_project")
		if created and frappe.db.exists("Project", created):
			out.append(created)
	return sorted(set(out))


def _opportunities_of_project(project):
	out = []
	linked = (
		frappe.db.get_value("Project", project, "custom_opportunity")
		if _has_field("Project", "custom_opportunity")
		else None
	)
	if linked:
		out.append(linked)
	for field in ("custom_project", "custom_created_project"):
		if _has_field("Opportunity", field):
			out += frappe.get_all("Opportunity", filters={field: project}, pluck="name")
	return sorted(set(out))


@frappe.whitelist(methods=["GET"])
def for_opportunity(opportunity):
	"""Every quotation of the deal and of the projects made from it. Needs read on the Opportunity."""
	_check_read("Opportunity", opportunity)
	result = _overview([opportunity], _projects_of_opportunity(opportunity))
	result["scope"] = {"doctype": "Opportunity", "name": opportunity}
	return result


@frappe.whitelist(methods=["GET"])
def for_project(project):
	"""Every quotation of the project's source deal and of the estimates filed on it. Needs read on the Project."""
	_check_read("Project", project)
	result = _overview(_opportunities_of_project(project), [project])
	result["scope"] = {"doctype": "Project", "name": project}
	return result


@frappe.whitelist(methods=["GET"])
def for_estimate(estimate):
	"""The overview of the deal an estimate belongs to (or of the estimate alone). Needs read on the Estimate."""
	_check_read("Estimate", estimate)
	row = frappe.db.get_value("Estimate", estimate, ["opportunity", "project"], as_dict=True)
	opportunities = [row.opportunity] if row.opportunity else []
	projects = [row.project] if row.project else []
	if row.opportunity:
		projects += _projects_of_opportunity(row.opportunity)
	if row.project:
		opportunities += _opportunities_of_project(row.project)
	result = _overview(sorted(set(opportunities)), sorted(set(projects)), [estimate])
	result["scope"] = {"doctype": "Estimate", "name": estimate}
	return result
