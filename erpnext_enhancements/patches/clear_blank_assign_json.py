"""One-time migration patch (post_model_sync; listed in patches.txt). v1.909.1.

Sets ``_assign`` to NULL wherever it holds an empty string, on every table that has the column.

``_assign`` is the JSON list of users a record is assigned to. A record that was never assigned
holds NULL, and one whose assignments were all closed holds ``[]``. About 1,400 production rows
hold ``''`` instead (2026-12-14: 600 Customers, 753 Tasks, 45 Opportunities, 30 Projects, 4
Contacts, 1 Lead), written by imports between 2025-07 and 2026-07. Nothing writes it now.

The empty string is not valid JSON, and Frappe parses the column without a guard. Merging two
records calls ``rename_doc.update_assignments``, which reads ``_assign`` on both records through
``frappe.parse_json``. That is ``orjson.loads`` from Frappe 16, and it raises on ``''``. So
**every merge that touches one of these records fails**: the background job rolls back, posts an
"Action Failed" comment on the record, and changes nothing. Merging duplicate Accounts on
2026-12-14 found 19 of them in 46 pairs (frappe 16.63.2).

NULL and ``''`` mean the same thing to every reader: no one is assigned. The list view's
"Assigned To" filter matches ``_assign LIKE '%user%'``, which neither value matches. So this patch
changes no visible state. It runs one bound-free ``UPDATE`` per table, with no hooks, no
``doc.save`` and no ``db.set_value``, so ``modified`` and ``modified_by`` do not move. The
comparison is the default collation's: PAD SPACE also matches a value of spaces only, which
``orjson`` rejects just the same.

**Writes production data on migrate.** Tables come from ``information_schema`` (only ``tab*``
tables, which are the DocType tables). Each table is wrapped, so one failure logs one Error Log
row and the rest still run. The deploy log gets per-table counts, never record names. Cannot
raise; a second run finds nothing to change.
"""

import frappe

#: The only value this patch replaces. NULL is what Frappe writes for "never assigned".
BLANK = ""


def execute():
	tables = _tables_with_assign()
	if not tables:
		return
	total = 0
	for table in tables:
		total += _clear(table)
	print(f"clear_blank_assign_json: {total} row(s) set to NULL across {len(tables)} table(s)")


def _tables_with_assign():
	"""Every DocType table in this database that has an ``_assign`` column."""
	try:
		rows = frappe.db.sql(
			"""
			SELECT table_name FROM information_schema.columns
			WHERE table_schema = DATABASE() AND column_name = '_assign'
			""",
			as_list=True,
		)
	except Exception:
		frappe.log_error(
			title="clear_blank_assign_json: could not list tables",
			message=frappe.get_traceback(),
		)
		return []
	return sorted({row[0] for row in rows if row and str(row[0]).startswith("tab")})


def _clear(table):
	"""Set ``_assign`` to NULL where it is blank in one table. Returns how many rows it found."""
	quoted = "`" + table.replace("`", "``") + "`"
	try:
		found = frappe.db.sql(f"SELECT COUNT(*) FROM {quoted} WHERE `_assign` = %s", (BLANK,))[0][0]
		if not found:
			return 0
		frappe.db.sql(f"UPDATE {quoted} SET `_assign` = NULL WHERE `_assign` = %s", (BLANK,))
	except Exception:
		frappe.log_error(
			title=f"clear_blank_assign_json: could not update {table}",
			message=frappe.get_traceback(),
		)
		return 0
	print(f"clear_blank_assign_json: {table}: {found}")
	return int(found)
