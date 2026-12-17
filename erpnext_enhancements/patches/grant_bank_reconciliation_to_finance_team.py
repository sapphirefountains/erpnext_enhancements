"""Let the Finance Team open ERPNext's Bank Reconciliation Tool, which ships for System Manager only.

ERPNext 16 gives ``Bank Reconciliation Tool`` exactly one permission row, System Manager
(``erpnext/accounts/doctype/bank_reconciliation_tool/bank_reconciliation_tool.json``, read at
v16.62.0), and production had no Custom DocPerm for it. So the Finance Hub's "Bank Reconciliation
Tool" shortcut opened for System Managers and failed for every other finance user, the chief
executive included. Raised at the operations review of 2026-12-17; the operations manager chose
**Finance Team** as the role that may reconcile.

**What the grant opens, and what it does not.** The tool is a Single used as a filter form, so a
user needs ``read`` to load it and ``write`` to pick a bank account and dates; without ``write``
the form is read-only. It does not widen what the user can do with money: every action the page
offers is a whitelisted method that checks the user's own rights on the record it touches --
``Bank Transaction`` write, the voucher's write, ``Account`` read or select, ``Bank Clearance``
write -- before it does anything (same file's ``.py``). The Finance Team already holds those
through Accounts User and Accounts Manager.

**Why ``setup_custom_perms`` runs first** (as in ``grant_labor_forecast_visibility``).
``Meta.set_custom_permissions`` replaces a doctype's standard DocPerms with its Custom DocPerm
rows the moment any exist, so inserting the Finance Team row alone would leave the tool with no
System Manager row at all. ``setup_custom_perms`` copies the standard row across first, when and
only when the doctype has no Custom DocPerm. The cost, accepted: a later ERPNext change to this
doctype's stock permissions no longer reaches a site that ran this.

A patch, not a ``custom_docperm.json`` fixture: fixtures import in file-name order before
``role.json``, and a fresh site may have no Finance Team role (patches seed it), so a fixture row
naming it could abort ``bench migrate``. Insert-only, keyed on ``(parent, role, permlevel 0)``; an
existing row is widened to read and write, never narrowed. Skipped when the doctype or the role is
missing. Never raises. Safe twice.
"""

import frappe

PARENT = "Bank Reconciliation Tool"
ROLE = "Finance Team"
#: What the role gets at permlevel 0: load the form and fill its filters.
RIGHTS = ("read", "write")


def execute() -> None:
	try:
		changed = grant_bank_reconciliation_to_finance_team()
		print(f"{PARENT}: {ROLE} {'granted' if changed else 'already granted or skipped'}")
	except Exception:
		frappe.log_error(title="grant_bank_reconciliation_to_finance_team", message=frappe.get_traceback())


def grant_bank_reconciliation_to_finance_team() -> bool:
	"""Return True when a row was inserted or widened."""
	if not frappe.db.exists("DocType", PARENT) or not frappe.db.exists("Role", ROLE):
		return False

	from frappe.permissions import setup_custom_perms

	setup_custom_perms(PARENT)

	existing = frappe.db.get_value(
		"Custom DocPerm",
		{"parent": PARENT, "role": ROLE, "permlevel": 0, "if_owner": 0},
		["name", *RIGHTS],
		as_dict=True,
	)
	if existing:
		missing = {right: 1 for right in RIGHTS if not existing.get(right)}
		if not missing:
			return False
		frappe.db.set_value("Custom DocPerm", existing.name, missing)
	else:
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": PARENT,
				"parenttype": "DocType",
				"parentfield": "permissions",
				"role": ROLE,
				"permlevel": 0,
				**{right: 1 for right in RIGHTS},
			}
		).insert(ignore_permissions=True)

	frappe.clear_cache(doctype=PARENT)
	return True
