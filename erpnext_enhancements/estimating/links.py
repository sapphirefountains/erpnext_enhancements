# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Let an Estimate and its Quotation be deleted, either one first.

The two Link each other: ``Estimate.quotation`` names the quotation it issued, and the fixture field
``Quotation.custom_estimate`` names the estimate back. ``frappe.delete_doc`` refuses to delete
anything another row Links to (``LinkExistsError``), so without this neither could ever be deleted:
each blocks the other, and the test records made on prod would be there for good.

``delete_doc`` calls ``on_trash`` **before** it checks links (frappe v16.56.0
``model/delete_doc.py``: ``run_method("on_trash")``, then ``check_if_doc_is_linked``), in the same
transaction, so clearing the pointing fields here is what lets the delete through. Nothing is forced:
any *other* record that Links to either one still refuses the delete, as it should.

* Deleting a **Quotation** (a draft, or a cancelled one) clears ``quotation`` on every Estimate that
  names it, and an estimate that was "Issued" goes back to "Draft", because what it issued is gone.
* Deleting an **Estimate** clears ``custom_estimate`` on every Quotation that names it, submitted
  ones included (it is a read-only back-reference, not part of what was quoted), and points the
  revision that followed it at the one before it, so the chain survives and revisions can be deleted
  in any order.
* If it was the **newest** revision, the one before it is editable again; otherwise deleting the
  newest would leave nothing editable. It comes back **Issued** when its quotation still holds its
  own prices, and **Draft** otherwise: with no quotation, or when the deleted revision had issued
  onto the same draft quotation (a new revision takes the draft over), because that quotation now
  holds the deleted revision's prices. The link to that draft is kept, so the next Issue refreshes it
  rather than leaving a second draft.
"""

import frappe


def _estimates_ready():
	return frappe.db.table_exists("Estimate")


def release_quotation(doc, method=None):
	"""Quotation ``on_trash`` (hooks.py doc_events): unlink it from the Estimates that issued it."""
	if not doc.name or not _estimates_ready():
		return
	for est in frappe.get_all("Estimate", filters={"quotation": doc.name}, fields=["name", "status"]):
		values = {"quotation": None}
		if est.status == "Issued":
			values["status"] = "Draft"
		frappe.db.set_value("Estimate", est.name, values)


def release_estimate(doc):
	"""Estimate ``on_trash``: unlink it from its Quotations and from the revision after it."""
	if not doc.name:
		return
	if frappe.get_meta("Quotation").has_field("custom_estimate"):
		for name in frappe.get_all("Quotation", filters={"custom_estimate": doc.name}, pluck="name"):
			frappe.db.set_value("Quotation", name, "custom_estimate", None, update_modified=False)
	prev = doc.get("previous_revision") or None
	for name in frappe.get_all("Estimate", filters={"previous_revision": doc.name}, pluck="name"):
		frappe.db.set_value("Estimate", name, "previous_revision", prev, update_modified=False)
	if prev and doc.get("status") != "Superseded":
		row = frappe.db.get_value("Estimate", prev, ["status", "quotation"], as_dict=True)
		if row and row.status == "Superseded":
			repriced = (
				doc.get("status") == "Issued" and row.quotation and row.quotation == doc.get("quotation")
			)
			issued = row.quotation and not repriced
			frappe.db.set_value("Estimate", prev, "status", "Issued" if issued else "Draft")


def apply_approved_change_order(doc, method=None):
	"""Change Order ``on_submit`` (hooks.py doc_events): put it on the project's schedule of values now.

	Submit needs both approvals, so a submitted change order is an approved one, and approval is what
	changes the contract (v1.909.0). A change order with lines names its schedule
	(``schedule_of_values``, set and checked by the change order itself, which needs the schedule
	locked): saving the schedule applies it (``ScheduleofValues.apply_change_orders``). A lump-sum one
	becomes a change-order row at its price when the project's schedule is locked and lacks it. A draft
	schedule is left alone, since its lines are still edited directly; Add Approved Change Orders picks a
	lump sum up after the lock. A refusal on the schedule (a line below what has been billed) refuses the
	submit, in the same transaction, so nothing is half-applied.
	"""
	if not doc.name or not doc.get("customer_approved") or not frappe.db.table_exists("Schedule of Values"):
		return
	from erpnext_enhancements.api.estimating import _co_description
	from erpnext_enhancements.estimating import sov_changes

	name = doc.get("schedule_of_values")
	if not name and doc.get("project"):
		name = frappe.db.get_value("Schedule of Values", {"project": doc.project, "status": "Locked"}, "name")
	if not name:
		return
	# Read for update: the schedule's row first, then its lines, the order a pay application's certify
	# takes them in (PayApplication.validate), so the two cannot deadlock, and either the certify sees this
	# change or this change sees the certify's billed figures. A locking read is a current read, so it sees
	# what committed while it waited, whatever this transaction read before.
	sov = frappe.get_doc("Schedule of Values", name, for_update=True)
	if sov.status != "Locked":
		return
	net = sov_changes.money(sov_changes.pm.cents(doc.get("cost_impact")))
	if doc.get("schedule_of_values"):
		message = frappe._("Change order {0} was approved; its lines changed this schedule by {1}.")
	else:
		if any(r.change_order == doc.name for r in sov.lines):
			return
		sov.append(
			"lines",
			{
				"item_no": sov_changes.lump_item_no(doc.get("co_number"), doc.name, [r.item_no for r in sov.lines]),
				"description": _co_description(doc),
				"change_order": doc.name,
			},
		)
		message = frappe._("Change order {0} was approved and added to this schedule at {1}.")
	sov.flags.ignore_permissions = True
	sov.save()
	sov.add_comment("Info", message.format(doc.name, net))


def guard_change_order_cancel(doc, method=None):
	"""Change Order ``before_cancel`` (hooks.py doc_events): refuse when a certified application has it.

	A change order's row on a certified pay application moved that certificate's lines 2 and 3 (the
	contract sum to date) whether or not work was billed on it yet; canceling the change order would
	leave the certificate counting scope that no longer exists. A compensating change order is the
	instrument (TASK-2026-02131). A change order with lines changes rows that are not its own, so the
	applications that counted it are read from what each one stored (``change_orders_on``) rather than
	from its rows.
	"""
	if not doc.name or not frappe.db.table_exists("Pay Application Line"):
		return
	from erpnext_enhancements.estimating import sov_changes

	if doc.get("schedule_of_values"):
		counted = []
		for app in frappe.get_all(
			"Pay Application",
			filters={"schedule_of_values": doc.schedule_of_values, "docstatus": 1},
			fields=["name", "application_no", "change_orders_on"],
			order_by="application_no asc",
		):
			if doc.name in sov_changes.counted(app.change_orders_on):
				counted.append(app.name)
		if counted:
			frappe.throw(
				frappe._(
					"This change order is counted on certified pay application {0}. Raise a compensating change order instead of canceling it."
				).format(", ".join(counted))
			)
	rows = frappe.db.sql(
		"""select distinct pa.name, pa.application_no from `tabPay Application` pa
		join `tabPay Application Line` pal on pal.parent = pa.name
		join `tabSchedule of Values Line` sl on sl.line_key = pal.line_key and sl.parent = pa.schedule_of_values
		where sl.change_order = %s and pa.docstatus = 1
		order by pa.application_no""",
		(doc.name,),
		as_dict=True,
	)
	if rows:
		frappe.throw(
			frappe._(
				"This change order is billed on certified pay application {0}. Raise a compensating change order instead of canceling it."
			).format(", ".join(r.name for r in rows))
		)


def drop_canceled_change_order(doc, method=None):
	"""Change Order ``on_cancel``: take its rows off every schedule of values, and its changes with them.

	The guard above has already refused when a certified application carries the row, so the row is
	on drafts at most. A draft application drops it on its next save (``sync_lines``), or keeps it to be
	refused by name when a percent was typed on it. A change order with lines is resaved off its
	schedule too when it added no row: the schedule derives its lines from the approved change orders
	on every save, and this one is canceled now (Frappe has written the cancel before ``on_cancel``).
	"""
	if not doc.name or not frappe.db.table_exists("Schedule of Values Line"):
		return
	parents = {
		r.parent
		for r in frappe.get_all(
			"Schedule of Values Line", filters={"change_order": doc.name}, fields=["parent"]
		)
	}
	if doc.get("schedule_of_values") and frappe.db.exists("Schedule of Values", doc.schedule_of_values):
		parents.add(doc.schedule_of_values)
	for name in sorted(parents):
		sov = frappe.get_doc("Schedule of Values", name, for_update=True)  # as apply_approved_change_order
		sov.set("lines", [r for r in sov.lines if r.change_order != doc.name])
		sov.flags.ignore_permissions = True
		sov.add_comment(
			"Info", frappe._("Change order {0} was canceled; its changes were taken back off.").format(doc.name)
		)
		sov.save()
