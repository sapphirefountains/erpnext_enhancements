"""The supplier turnaround hint on a draft Purchase Order (ER-2026-1368785, TASK-2026-03591).

One read-only endpoint behind ``public/js/po_supplier_turnaround.js``. It returns the median
calendar days from PO Date to last receipt over the supplier's fully received orders in the last
12 months, and how many orders that rests on. The rules and the arithmetic are
``erpnext_enhancements.supplier_turnaround``'s; this file only checks who is asking.

GET, because it changes nothing. It needs read on Purchase Order, and the orders themselves come
from ``frappe.get_list``, so the figures are worked out from only the orders the caller may read.
"""

import frappe
from frappe import _

from erpnext_enhancements import supplier_turnaround


@frappe.whitelist(methods=["GET"])
def get_supplier_turnaround(supplier: str):
	"""``{"supplier", "orders", "median_days", "since"}``; ``orders`` is 0 with nothing received."""
	if not frappe.has_permission("Purchase Order", "read"):
		frappe.throw(_("You need to be able to read Purchase Orders to see this."), frappe.PermissionError)
	supplier = (supplier or "").strip()
	if not supplier:
		return {"supplier": "", "orders": 0, "median_days": None, "since": None}
	return supplier_turnaround.supplier_hint(supplier)
