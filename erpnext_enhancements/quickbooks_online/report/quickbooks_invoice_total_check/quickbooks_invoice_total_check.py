# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""QuickBooks Invoice Total Check: linked Sales Invoices whose total differs from QuickBooks.

Built for the cutover's posting waves (``docs/migration/wi051-cutover-runbook.md``, gate G12).
On 2026-11-30, 39 QuickBooks-linked 2026 draft invoices had a Clean mapping and still totaled
more than QuickBooks did. When they were built, a QuickBooks line with no amount was given its
item's list price: the repricing ``mapping._priced_line`` has stopped since 2026-11-11
(PR #1437). New imports are right; drafts built before that are not. A Clean mapping is on no
list -- the Record Matching page shows only flagged rows -- so nothing stood between those
drafts and Wave 1.

**The comparison** is the one ``core.reconcile.reconcile_transactions`` makes (``grand_total``
against the stored payload's ``TotalAmt``, both in the invoice's own currency), narrowed to one
doctype, a date range and a docstatus, so it is one query for the rows and one for their
payloads instead of a lookup per mapping. "The stored payload" is the newest by ``creation``,
the order ``mapping._latest_raw_payload`` uses, so this report and *Refresh draft* read the
same QuickBooks data.

**Read-only.** The page's *Refresh Clean drafts* button sends the rows marked ``refreshable``
to ``core.api.refresh_drafts``, which keeps its own operator gate (System Manager or Accounts
Manager) and rebuilds each draft from that payload. Only a draft whose mapping is Clean is
refreshable here. A flagged row stays with the Record Matching page, where *Keep ERPNext* is an
answer too; a posted invoice needs a person (cancel and amend, or the WI-035 residual).
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

ENTITY = "Invoice"
CLEAN = "Clean"

#: The report's "Invoice Status" choices and the docstatus values each covers.
STATUS_DOCSTATUS = {
	"Draft": (0,),
	"Submitted": (1,),
	"Draft and Submitted": (0, 1),
}
DEFAULT_STATUS = "Draft"

#: What a row means, in the order a reader acts on them.
ACTION_REFRESH = "Refresh draft (button above)"
ACTION_FLAGGED = "Decide on the Record Matching page"
ACTION_POSTED = "Posted: cancel and amend, or the WI-035 residual"
ACTION_NO_TOTAL = "QuickBooks' stored data has no total"
ACTION_MATCHES = "Matches"

ROWS_SQL = """
	SELECT
		si.name AS sales_invoice,
		si.posting_date,
		si.docstatus,
		si.grand_total AS erpnext_total,
		si.currency,
		m.qbo_id,
		m.conflict_status,
		(
			SELECT p.name
			FROM `tabQuickBooks Raw Payload` p
			WHERE p.qbo_entity_type = m.qbo_entity_type AND p.qbo_id = m.qbo_id
			ORDER BY p.creation DESC
			LIMIT 1
		) AS payload_name
	FROM `tabSales Invoice` si
	JOIN `tabQuickBooks Sync Mapping` m
		ON m.erpnext_doctype = 'Sales Invoice'
		AND m.erpnext_name = si.name
		AND m.deleted = 0
		AND m.qbo_entity_type = %(entity)s
	WHERE si.posting_date BETWEEN %(from_date)s AND %(to_date)s
		AND si.docstatus IN %(docstatuses)s
	ORDER BY si.posting_date, si.name
"""


def execute(filters=None):
	filters = frappe._dict(filters or {})
	from_date, to_date = _date_range(filters)
	docstatuses = STATUS_DOCSTATUS.get(
		filters.get("status") or DEFAULT_STATUS, STATUS_DOCSTATUS[DEFAULT_STATUS]
	)
	raw_rows = frappe.db.sql(
		ROWS_SQL,
		{"entity": ENTITY, "from_date": from_date, "to_date": to_date, "docstatuses": docstatuses},
		as_dict=True,
	)
	totals = payload_totals({row.get("payload_name") for row in raw_rows if row.get("payload_name")})
	rows = build_rows(raw_rows, totals)
	shown = [row for row in rows if row["action"] != ACTION_MATCHES] if _only_mismatches(filters) else rows
	return get_columns(), shown, None, None, get_summary(rows)


def _date_range(filters):
	year = str(today())[:4]
	from_date = getdate(filters.get("from_date") or f"{year}-01-01")
	to_date = getdate(filters.get("to_date") or today())
	if from_date > to_date:
		frappe.throw(_("From Date must be on or before To Date."))
	return from_date, to_date


def _only_mismatches(filters):
	value = filters.get("only_mismatches")
	return True if value is None else bool(cint(value))


def payload_totals(names):
	"""``{payload name: QuickBooks total or None}`` for the stored payloads named."""
	if not names:
		return {}
	stored = frappe.get_all(
		"QuickBooks Raw Payload",
		filters={"name": ["in", sorted(names)]},
		fields=["name", "payload"],
	)
	return {row.name: qbo_total(row.payload) for row in stored}


def qbo_total(payload_text):
	"""QuickBooks' own ``TotalAmt`` from a stored payload, or None when it carries none.

	None is a real answer, not a zero: a payload with no total (a delete, say) cannot be
	compared, and reporting it as $0 would claim the invoice is overstated by its whole
	amount."""
	try:
		payload = json.loads(payload_text or "")
	except (TypeError, ValueError):
		return None
	if not isinstance(payload, dict) or payload.get("TotalAmt") in (None, ""):
		return None
	return flt(payload.get("TotalAmt"), 2)


def classify(docstatus, conflict_status, difference):
	"""The action a row calls for. ``difference`` is None when QuickBooks has no total."""
	if difference is None:
		return ACTION_NO_TOTAL
	if abs(difference) < 0.01:
		return ACTION_MATCHES
	if cint(docstatus) == 1:
		return ACTION_POSTED
	if (conflict_status or "") == CLEAN:
		return ACTION_REFRESH
	return ACTION_FLAGGED


def build_rows(raw_rows, totals):
	"""Every checked invoice as a report row, matches included (the caller filters)."""
	rows = []
	for raw in raw_rows:
		erpnext_total = flt(raw.get("erpnext_total"), 2)
		quickbooks_total = totals.get(raw.get("payload_name"))
		difference = None if quickbooks_total is None else flt(erpnext_total - quickbooks_total, 2)
		action = classify(raw.get("docstatus"), raw.get("conflict_status"), difference)
		rows.append(
			{
				"sales_invoice": raw.get("sales_invoice"),
				"posting_date": raw.get("posting_date"),
				"status": _("Submitted") if cint(raw.get("docstatus")) == 1 else _("Draft"),
				"currency": raw.get("currency"),
				"erpnext_total": erpnext_total,
				"quickbooks_total": quickbooks_total,
				"difference": difference,
				"qbo_id": raw.get("qbo_id"),
				"mapping_state": raw.get("conflict_status") or "",
				"action": action,
				# Read by the page's Refresh Clean drafts button, never shown.
				"refreshable": 1 if action == ACTION_REFRESH else 0,
			}
		)
	return rows


def get_columns():
	return [
		{
			"label": _("Sales Invoice"),
			"fieldname": "sales_invoice",
			"fieldtype": "Link",
			"options": "Sales Invoice",
			"width": 190,
		},
		{"label": _("Posting Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 110},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 95},
		{
			"label": _("ERPNext Total"),
			"fieldname": "erpnext_total",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 130,
		},
		{
			"label": _("QuickBooks Total"),
			"fieldname": "quickbooks_total",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 140,
		},
		{
			"label": _("Difference"),
			"fieldname": "difference",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{"label": _("QuickBooks Id"), "fieldname": "qbo_id", "fieldtype": "Data", "width": 110},
		{"label": _("Mapping"), "fieldname": "mapping_state", "fieldtype": "Data", "width": 140},
		{"label": _("What to do"), "fieldname": "action", "fieldtype": "Data", "width": 300},
		{
			"label": _("Currency"),
			"fieldname": "currency",
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]


def get_summary(rows):
	differ = [row for row in rows if row["action"] not in (ACTION_MATCHES, ACTION_NO_TOTAL)]
	refreshable = sum(row["refreshable"] for row in rows)
	no_total = sum(1 for row in rows if row["action"] == ACTION_NO_TOTAL)
	net = flt(sum(row["difference"] for row in differ), 2)
	return [
		{"value": len(rows), "label": _("Linked invoices checked"), "datatype": "Int"},
		{
			"value": len(differ),
			"label": _("Totals that differ"),
			"datatype": "Int",
			"indicator": "Red" if differ else "Green",
		},
		{
			"value": refreshable,
			"label": _("Clean drafts to refresh"),
			"datatype": "Int",
			"indicator": "Red" if refreshable else "Green",
		},
		{"value": net, "label": _("ERPNext minus QuickBooks"), "datatype": "Currency"},
		{"value": no_total, "label": _("No QuickBooks total"), "datatype": "Int"},
	]
