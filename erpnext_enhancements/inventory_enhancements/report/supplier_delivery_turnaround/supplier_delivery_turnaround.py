# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Supplier Delivery Turnaround (v1.936.0, ER-2026-1368785, TASK-2026-03591).

The question it answers: **how long does each supplier take to deliver, and do they keep their
promised date?** One row per supplier, from its fully received Purchase Orders whose last receipt
falls in the date range (the last 12 months by default):

* **Received Orders**, and the turnaround in calendar days from PO Date to last receipt:
  **Average**, **Median**, **Fastest** and **Slowest**;
* **Avg Days Late vs Expected**: last receipt minus the supplier's Expected Delivery Date, over
  the orders that have one (how many is the next column). Negative is early;
* **Avg Days Late vs Required By**: the same against the order's Required By, which is our need
  date, not the supplier's promise;
* **Last Received**.

The figures come from the fields ``po_received_dates`` keeps on each order (v1.935.0), and the
rules are ``supplier_turnaround``'s: only fully received orders count, because a part-received
order's turnaround is 0 (an Int column cannot be blank). To see the orders behind a row, open the
Purchase Order list filtered on the supplier, with the Last Received and Turnaround (Days)
columns.

**A Script Report**, because every filter is optional: frappe 16 sends only the filters that hold
a value, and a Query Report's ``%(supplier)s`` with Supplier blank is a missing key.

**Permissions.** The orders come from ``frappe.get_list``, so the reader's Purchase Order read
permission and any User Permissions apply. ``ref_doctype`` is Purchase Order, so frappe also wants
"report" on it: on prod that is PO Creator, Purchase User, Purchase Manager and Stock User, the four
roles listed on the report.
"""

import frappe
from frappe import _

from erpnext_enhancements import supplier_turnaround


def execute(filters=None):
	filters = frappe._dict(filters or {})
	orders = supplier_turnaround.received_orders(
		from_date=filters.get("from_date"),
		to_date=filters.get("to_date"),
		supplier=filters.get("supplier"),
		project=filters.get("project"),
	)
	rows = supplier_turnaround.summarize(orders)
	return _columns(), rows, None, None, _summary(rows)


def _columns():
	return [
		{
			"label": _("Supplier"),
			"fieldname": "supplier",
			"fieldtype": "Link",
			"options": "Supplier",
			"width": 160,
		},
		{"label": _("Supplier Name"), "fieldname": "supplier_name", "fieldtype": "Data", "width": 200},
		{"label": _("Received Orders"), "fieldname": "orders", "fieldtype": "Int", "width": 120},
		{
			"label": _("Average Days"),
			"fieldname": "average_days",
			"fieldtype": "Float",
			"precision": 1,
			"width": 110,
		},
		{
			"label": _("Median Days"),
			"fieldname": "median_days",
			"fieldtype": "Float",
			"precision": 1,
			"width": 110,
		},
		{"label": _("Fastest (Days)"), "fieldname": "min_days", "fieldtype": "Int", "width": 110},
		{"label": _("Slowest (Days)"), "fieldname": "max_days", "fieldtype": "Int", "width": 110},
		{
			"label": _("Avg Days Late vs Expected"),
			"fieldname": "average_late_vs_expected",
			"fieldtype": "Float",
			"precision": 1,
			"width": 170,
		},
		{
			"label": _("Orders With Expected Date"),
			"fieldname": "orders_with_expected",
			"fieldtype": "Int",
			"width": 170,
		},
		{
			"label": _("Avg Days Late vs Required By"),
			"fieldname": "average_late_vs_required",
			"fieldtype": "Float",
			"precision": 1,
			"width": 190,
		},
		{"label": _("Last Received"), "fieldname": "last_received", "fieldtype": "Date", "width": 120},
	]


def _summary(rows):
	orders = sum(row["orders"] for row in rows)
	return [
		{"label": _("Suppliers"), "value": len(rows), "datatype": "Int", "indicator": "blue"},
		{"label": _("Received orders"), "value": orders, "datatype": "Int", "indicator": "blue"},
	]
