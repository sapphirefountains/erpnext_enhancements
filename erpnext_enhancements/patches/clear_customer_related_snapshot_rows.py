"""Empty the Customer form's two hidden snapshot tables (v1.876.7).

Until v1.876.5 the Customer form script filled the read-only tables ``custom_projects``
(child DocType **Accounts Project**) and ``custom_opportunities`` (**Accounts Opportunity**)
on every load, and every save stored what it had drawn. The rows were never a live list. Each
Customer kept a copy of its Projects and Opportunities as they stood at its last save. v1.876.5
hid both tables and draws the lists from the live records instead, so nothing writes these
rows any more and nothing reads them. The owner approved emptying them on 2026-12-04.

**Why they cannot just be left.** Some of them are wrong. On production on 2026-12-04, 17
project rows and 4 opportunity rows pointed at records that now belong to a different account.
And a frozen row is a Link: if the record it names is ever deleted or renamed, that Customer
stops saving, with an error about a field nobody can see.

**What it changes.** It deletes the child rows whose ``parenttype`` is ``Customer`` and whose
``parentfield`` is ``custom_projects`` (from ``tabAccounts Project``) or
``custom_opportunities`` (from ``tabAccounts Opportunity``), and nothing else. Read-only
counts on 2026-12-04:

- Production: 189 project rows on 85 Customers, and 528 opportunity rows on 217 Customers.
- TEST: 189 project rows, and 527 opportunity rows.

On both sites no other parent and no other field used either DocType, and no row was orphaned.

**What it never changes.** The Customers themselves, the Projects and Opportunities, and the
two Custom Fields and two child DocTypes. The fields stay hidden, per the repo's rule that
Custom Fields are hidden, never deleted. The rows go with ``frappe.db.delete``, one plain
``DELETE`` per table. No Customer is loaded or saved, so no Version, ``modified`` stamp or
doc_event is written.

A site without either table (a fresh install before model sync, or one where the CRM
Enhancements DocTypes never synced) skips that table. A table missing ``parenttype`` or
``parentfield`` is skipped too. ``frappe.db.has_column`` raises on an unknown table rather
than returning False, so ``table_exists`` is asked first. Each table is handled on its own: a
failure on one is logged and the other still runs. The counts removed are printed to the deploy
log. It never raises, because a patch that raises aborts ``bench migrate``, which here is the
deploy. It is safe to run twice: the second run finds nothing to delete.
"""

import frappe

LOG = "clear_customer_related_snapshot_rows"

# (child DocType, Customer table field holding it)
TABLES = (
	("Accounts Project", "custom_projects"),
	("Accounts Opportunity", "custom_opportunities"),
)


def execute():
	try:
		clear_customer_related_snapshot_rows()
	except Exception:
		try:
			frappe.log_error(title="Customer snapshot rows cleanup failed", message=frappe.get_traceback())
		except Exception:
			pass
		print(f"{LOG}: aborted early; see the Error Log.")


def clear_customer_related_snapshot_rows():
	"""Return ``{child doctype: rows removed}``, or ``None`` for a table skipped or failed."""
	removed = {}
	for doctype, parentfield in TABLES:
		try:
			removed[doctype] = _clear(doctype, parentfield)
		except Exception:
			removed[doctype] = None
			try:
				frappe.log_error(
					title=f"Customer snapshot rows cleanup failed on {doctype}",
					message=frappe.get_traceback(),
				)
			except Exception:
				pass
			print(f"{LOG}: {doctype} failed; see the Error Log.")
	return removed


def _clear(doctype, parentfield):
	"""Delete the Customer rows of one table. ``None`` when the table or its columns are absent."""
	if not frappe.db.table_exists(doctype, cached=False):
		print(f"{LOG}: no table for {doctype}; skipped.")
		return None
	if not (frappe.db.has_column(doctype, "parenttype") and frappe.db.has_column(doctype, "parentfield")):
		print(f"{LOG}: {doctype} has no parenttype/parentfield column; skipped.")
		return None

	filters = {"parenttype": "Customer", "parentfield": parentfield}
	count = frappe.db.count(doctype, filters)
	if count:
		frappe.db.delete(doctype, filters)
	print(f"{LOG}: removed {count} {doctype} rows from Customer.{parentfield}.")
	return count
