# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Give documents canceled before v1.898.2 the status their cancel meant to store.

Four controllers set their status in ``on_cancel``. Frappe 16 writes the row before it runs
``on_cancel`` and does not run ``validate`` on a cancel, so none of those statuses was ever stored.
The controllers now set it in ``before_cancel``. This fixes the rows canceled before that:

- Project Contract: Void (production on 2026-12-10: one row, SF-WAR-2026-0002, reading "Signed")
- Project Scope of Work: Superseded (none on production)
- Budget Reallocation: Canceled (none on production)
- Change Order: Canceled (none on production)

Only ``docstatus = 2`` rows whose status differs are touched, with ``update_modified=False``: the
document was not edited, its stored status was simply wrong. A missing table is skipped. Prints the
counts; safe to run twice.
"""

import frappe

TARGETS = (
	("Project Contract", "Void"),
	("Project Scope of Work", "Superseded"),
	("Budget Reallocation", "Canceled"),
	("Change Order", "Canceled"),
)


def execute():
	for doctype, status in TARGETS:
		if not frappe.db.table_exists(doctype):
			continue
		# coalesce: a NULL status is wrong too, and NULL <> 'Void' is not true in SQL.
		names = frappe.db.sql_list(
			f"select name from `tab{doctype}` where docstatus = 2 and coalesce(status, '') <> %s",
			(status,),
		)
		for name in names:
			frappe.db.set_value(doctype, name, "status", status, update_modified=False)
		print(f"fix_status_of_canceled_documents: {doctype} -> {status}: {len(names)}")
