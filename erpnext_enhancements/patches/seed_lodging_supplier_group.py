"""One-time migration patch (post_model_sync; listed in patches.txt). v1.925.0.

Seeds the Supplier Group a hotel made on Plan a Trip is filed under: **Lodging**
(``travel_management.hotels.HOTEL_SUPPLIER_GROUP``). Production had no hotel group on
2026-12-15: its 177 groups name trades and materials, and all 19 hotel vendors, the 4 on trips
and the 15 QuickBooks brought over, have no group at all.

A leaf under the root ("All Supplier Groups"), as every one of production's groups is. Insert
only: an existing group of that name is left alone, whatever its case or parent, and no Supplier
is moved into it — the hotels already in the system stay as they are, and only a hotel made on
the room card is filed here. Wrapped, so a failure logs one Error Log row and the migrate goes
on; the room card then makes hotels with no group, as before. Safe twice.
"""

import frappe

GROUP = "Lodging"
ROOT = "All Supplier Groups"


def execute():
	if not frappe.db.exists("DocType", "Supplier Group"):
		return
	if frappe.db.exists("Supplier Group", GROUP):
		return
	parent = ROOT if frappe.db.get_value("Supplier Group", ROOT, "is_group") else None
	try:
		frappe.get_doc(
			{
				"doctype": "Supplier Group",
				"supplier_group_name": GROUP,
				"parent_supplier_group": parent,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# Made between the check and the insert, or present under another case: it exists, which
		# is all this patch wants.
		return
	except Exception:
		frappe.log_error(
			title=f"seed_lodging_supplier_group: could not create Supplier Group {GROUP}",
			message=frappe.get_traceback(),
		)
