"""Fill in received dates and turnaround on Purchase Orders received before v1.935.0.

``po_received_dates`` stamps ``Purchase Order Item.custom_received_date``,
``Purchase Order.custom_last_received_date`` and ``Purchase Order.custom_turnaround_days``
when a Purchase Receipt is submitted or canceled. Orders received before that hook shipped
would keep blank dates forever, and the supplier turnaround figures would start from nothing.
This runs the hook's own recompute once over every submitted order with a submitted,
non-return receipt. It is the same function, so the history and the new receipts follow one
rule.

**It writes production data on migrate.** On 2026-12-18 that was 223 Purchase Orders and their
539 received lines, worked out from 251 submitted Purchase Receipts. None were part received,
canceled or returns. Writes use ``update_modified=False``, so no order shows as edited.

Ordering note: patches run **before** fixture sync, so on the deploy that brings these fields
the columns would not exist yet. The patch creates the three Custom Fields first if missing, from
``po_received_dates.field_definitions()`` (the same records ``fixtures/custom_field.json``
carries), with ``is_system_generated=False`` so fixture sync adopts them by name, as
``backfill_stage_changed_on`` does.

Safe to run twice: the recompute writes only what differs. It cannot abort the migrate either.
One order that fails is logged and skipped, because a patch that raises stops every patch after
it, and on this repo the migrate is the deploy.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_field

from erpnext_enhancements import po_received_dates


def execute():
	for doctype, specs in po_received_dates.field_definitions().items():
		for spec in specs:
			if not frappe.db.exists("Custom Field", f"{doctype}-{spec['fieldname']}"):
				create_custom_field(doctype, dict(spec), is_system_generated=False)

	if not po_received_dates.fields_exist():
		frappe.log_error(
			title=po_received_dates.ERROR_TITLE,
			message="Backfill skipped: the received-date columns are still missing after creating the fields.",
		)
		return

	orders = po_received_dates.received_purchase_orders()
	written = failed = 0
	for po_name in orders:
		try:
			written += po_received_dates.refresh_purchase_order(po_name)
		except Exception:
			failed += 1
			frappe.log_error(
				title=po_received_dates.ERROR_TITLE,
				message=f"Backfill skipped {po_name}:\n{frappe.get_traceback()}",
				reference_doctype="Purchase Order",
				reference_name=po_name,
			)
	# Counted, because a backfill that matched nothing otherwise looks exactly like one that worked
	# (backfill_po_order_stage does the same).
	frappe.logger().info(
		f"PO received dates backfill: {len(orders)} orders, {written} rows written, {failed} skipped"
	)
