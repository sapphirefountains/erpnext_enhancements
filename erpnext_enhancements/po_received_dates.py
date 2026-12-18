"""When a Purchase Order's goods actually arrived, kept on the order itself (ER-2026-1368785).

Three read-only fields, all written by the Purchase Receipt and never by a person:

* ``Purchase Order Item.custom_received_date``: the posting date of the **latest** submitted
  Purchase Receipt for that line.
* ``Purchase Order.custom_last_received_date``: the latest of those, across the order.
* ``Purchase Order.custom_turnaround_days``: calendar days from the PO Date
  (``transaction_date``) to that last receipt, **only once the order is fully received**.

**What ERPNext already has, and why these are still needed.** ERPNext's own *Procurement
Tracker* report (Buying) works out the same per-line date, as "Actual Delivery Date":
``MAX(posting_date)`` over submitted receipts that are not returns (read at v16.62.0, which prod
ran when this was written). That rule is copied here on purpose, so the order and the report
can never disagree. But the report works it out each time it runs and stores nothing. The
order itself, which is where the purchasing role looks, never said when anything arrived, and
nothing measured how long a supplier took. ``received_qty`` and ``per_received`` say *how much*
is here, never *when*.

The rules, each picked by the operations manager on 2026-12-18:

* **Turnaround starts at the PO Date.** On prod the approval stamp (``custom_approved_on``) fell
  on the PO Date for 196 of 200 received orders, and the supplier confirmation date had never
  been filled in, so neither was a better start.
* **The latest receipt per line, not the first.** Only 8 of 539 received lines had more than one
  receipt. The latest is the day the line was last added to, and it is the date ERPNext's
  report already shows.
* **Turnaround only once the order is fully received** (``per_received`` at 100, the same
  boundary ``po_order_stage`` and ERPNext's status map use). Until then the last received date
  is shown and the turnaround is 0 and hidden. A part-received order has not been turned
  around yet, and counting it would make a slow supplier look fast. The column is an Int, and
  frappe makes every Int column ``NOT NULL DEFAULT 0``, so "not yet" cannot be stored as
  blank. The form hides the field below 100%, and anything that reads it must check
  ``per_received`` too, because a same-day order is a real 0 (13 of 223 on prod).
* **A return is not an arrival.** A Purchase Return is a Purchase Receipt with ``is_return``,
  and it is left out, exactly as ERPNext's report leaves it out. Returning goods does not undo
  the day they came.
* **A canceled receipt is undone by recomputing, not by remembering.** Every write works the
  dates out again from the receipts still submitted, so cancelling one of two receipts falls back
  to the other's date, and cancelling the last clears them. Submit and cancel share one code
  path for that reason.
* **Calendar days**, not working days.

**One hook covers every way of receiving.** The Receive Items dialog (``api/procurement``),
the Desk's Create > Purchase Receipt and the drafts Document Intake makes all end in a submitted
Purchase Receipt. A Purchase Invoice with Update Stock can also receive against an order in
ERPNext. Prod had none when this was written, so this does not listen to it.

**The date is the receipt's posting date, which is the day it was entered** unless someone
changed it. On prod, 250 of 251 receipts were posted the day they were entered. The Receive
Items dialog has a date field for a late entry.

Both hooks follow ``po_order_stage``: guarded on the columns existing (they fire during
ERPNext's own test bootstrap, before the fields do), and swallow-and-log, because a date that
failed to stamp is a gap in a report, while a hook that raised would be a receipt that cannot
be submitted. Writes use ``update_modified=False``: ERPNext's own receipt hooks have already
moved the order's ``modified`` in the same request, and these fields should not move it again.
"""

import datetime

import frappe

LINE_FIELD = "custom_received_date"
LAST_FIELD = "custom_last_received_date"
TURNAROUND_FIELD = "custom_turnaround_days"

# The same boundary po_order_stage uses for "Received", which is ERPNext's own >= 100 for
# "Completed". Kept as a name so the stage and the turnaround cannot disagree about it.
FULLY_RECEIVED = 100.0

ERROR_TITLE = "Purchase Order received dates"


def field_definitions():
	"""The three Custom Fields, as ``{doctype: [spec, ...]}``, in one place.

	``fixtures/custom_field.json`` carries the same records, and the backfill patch creates
	them from this, because patches run before fixture sync. On the deploy that brings them
	the columns would not exist yet when the patch runs. Fixture sync then adopts the same
	records by name. ``tests/test_po_received_dates.py`` holds the two copies equal.

	* **``read_only`` and ``allow_on_submit``.** Only the receipt writes them, and it writes them
	  on a submitted order. ``allow_on_submit`` also keeps ERPNext's "Update Items" save (an
	  update after submit) from refusing a value it did not expect to change.
	* **``no_copy``.** A duplicated or amended order has received nothing.
	* **Header fields after ``custom_expected_delivery_date``.** They sit in the first section
	  with PO Date, Required By and the supplier's Expected Delivery Date: when it was ordered,
	  when it was needed, when it was promised, when it came. Nothing else is anchored there.
	* **The line field after ``received_qty``**, in the row's own form. It is not a grid column:
	  the grid's ten column units are already over-full (``received_qty`` and
	  ``expected_delivery_date`` were squeezed to one unit each), and a new ``in_list_view``
	  would push out a column somebody chose. Anyone can add it with the grid's column picker.
	"""
	return {
		"Purchase Order Item": [
			{
				"fieldname": LINE_FIELD,
				"label": "Received Date",
				"fieldtype": "Date",
				"insert_after": "received_qty",
				"read_only": 1,
				"allow_on_submit": 1,
				"no_copy": 1,
				"print_hide": 1,
				"description": (
					"The posting date of the latest submitted Purchase Receipt for this line. Set by "
					"the receipt, and cleared if every receipt for it is canceled. A return does not "
					"change it."
				),
			},
		],
		"Purchase Order": [
			{
				"fieldname": LAST_FIELD,
				"label": "Last Received",
				"fieldtype": "Date",
				"insert_after": "custom_expected_delivery_date",
				"read_only": 1,
				"allow_on_submit": 1,
				"no_copy": 1,
				"print_hide": 1,
				"description": (
					"The posting date of the latest submitted Purchase Receipt against this order. "
					"Set by the receipt; a return does not change it."
				),
			},
			{
				"fieldname": TURNAROUND_FIELD,
				"label": "Turnaround (Days)",
				"fieldtype": "Int",
				"insert_after": LAST_FIELD,
				"read_only": 1,
				"allow_on_submit": 1,
				"no_copy": 1,
				"print_hide": 1,
				"depends_on": "eval:flt(doc.per_received) >= 100",
				"description": (
					"Calendar days from the PO Date to the last receipt. Filled in once the whole "
					"order is received."
				),
			},
		],
	}


def _as_date(value):
	"""A ``datetime.date`` from a date, a datetime or a ``YYYY-MM-DD`` string, else ``None``."""
	if not value:
		return None
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	try:
		return datetime.date.fromisoformat(str(value)[:10])
	except ValueError:
		return None


def latest_by_line(receipt_rows):
	"""``{purchase_order_item: latest posting date}`` from ``(purchase_order_item, posting_date)``.

	The query already groups and takes the maximum. This takes it again, so the rule holds
	whatever shape the rows arrive in (one per receipt line, say) and a test can pin it.
	"""
	latest = {}
	for line, posted in receipt_rows:
		day = _as_date(posted)
		if not line or not day:
			continue
		if line not in latest or day > latest[line]:
			latest[line] = day
	return latest


def turnaround_days(po_date, last_received, per_received):
	"""Calendar days from the PO Date to the last receipt, or 0 while it does not apply.

	0 for an order that is not fully received or has no receipt, because the Int column
	cannot hold a blank. See the module docstring for why a reader must check ``per_received``.
	"""
	start, end = _as_date(po_date), _as_date(last_received)
	if not start or not end:
		return 0
	try:
		received = float(per_received or 0)
	except (TypeError, ValueError):
		received = 0.0
	if received < FULLY_RECEIVED:
		return 0
	return (end - start).days


def plan(order, lines, receipt_rows):
	"""What to write, as a pure function: ``(line_changes, header_changes)``.

	``order`` holds the stored ``transaction_date``, ``per_received`` and the two header fields;
	``lines`` the order's rows with ``name`` and their stored line field; ``receipt_rows`` the
	``(purchase_order_item, posting_date)`` pairs of its submitted, non-return receipts. Only
	what differs from what is stored comes back, so a recompute that changes nothing writes
	nothing.
	"""
	latest = latest_by_line(receipt_rows)
	line_changes = {}
	for row in lines:
		want = latest.get(row.get("name"))
		if _as_date(row.get(LINE_FIELD)) != want:
			line_changes[row.get("name")] = want

	last = max(latest.values()) if latest else None
	days = turnaround_days(order.get("transaction_date"), last, order.get("per_received"))
	header_changes = {}
	if _as_date(order.get(LAST_FIELD)) != last:
		header_changes[LAST_FIELD] = last
	stored_days = order.get(TURNAROUND_FIELD)
	try:
		stored_days = int(stored_days or 0)
	except (TypeError, ValueError):
		stored_days = None
	if stored_days != days:
		header_changes[TURNAROUND_FIELD] = days
	return line_changes, header_changes


def fields_exist():
	"""All three columns are there. ``has_column`` raises on a missing table, so it is caught."""
	try:
		return bool(
			frappe.db.has_column("Purchase Order Item", LINE_FIELD)
			and frappe.db.has_column("Purchase Order", LAST_FIELD)
			and frappe.db.has_column("Purchase Order", TURNAROUND_FIELD)
		)
	except Exception:
		return False


def _receipt_rows(po_name):
	"""``(purchase_order_item, latest posting_date)`` for one order's submitted, non-return receipts.

	Raw SQL with a bound parameter. Frappe 16 refuses a SQL function written as a string in
	``get_all``. The rule is the one ERPNext's Procurement Tracker uses for "Actual Delivery Date".
	"""
	return frappe.db.sql(
		"""
		select pri.purchase_order_item, max(pr.posting_date)
		from `tabPurchase Receipt Item` pri
		inner join `tabPurchase Receipt` pr on pr.name = pri.parent
		where pri.purchase_order = %(po)s
			and pr.docstatus = 1
			and pr.is_return = 0
			and pri.purchase_order_item is not null
			and pri.purchase_order_item != ''
		group by pri.purchase_order_item
		""",
		{"po": po_name},
	)


def refresh_purchase_order(po_name):
	"""Work one order's dates out again from its receipts and write what changed.

	Returns the number of rows written (lines plus the header), for the backfill. Raises on a
	database error. The hooks and the patch each decide what a failure means for them.
	"""
	order = frappe.db.get_value(
		"Purchase Order",
		po_name,
		["name", "docstatus", "transaction_date", "per_received", LAST_FIELD, TURNAROUND_FIELD],
		as_dict=True,
	)
	if not order or order.get("docstatus") != 1:
		return 0
	lines = frappe.get_all(
		"Purchase Order Item",
		filters={"parent": po_name, "parenttype": "Purchase Order"},
		fields=["name", LINE_FIELD],
	)
	line_changes, header_changes = plan(order, lines, _receipt_rows(po_name))
	for row_name, day in line_changes.items():
		frappe.db.set_value("Purchase Order Item", row_name, LINE_FIELD, day, update_modified=False)
	if header_changes:
		frappe.db.set_value("Purchase Order", po_name, header_changes, update_modified=False)
	return len(line_changes) + (1 if header_changes else 0)


def _linked_purchase_orders(receipt):
	"""The distinct Purchase Orders a Purchase Receipt draws on."""
	names = set()
	for row in receipt.get("items") or []:
		name = row.get("purchase_order") if hasattr(row, "get") else getattr(row, "purchase_order", None)
		if name:
			names.add(name)
	return sorted(names)


def on_receipt_change(doc, method=None):
	"""``on_submit`` and ``on_cancel`` on Purchase Receipt: recompute every order it touches.

	Runs as a doc_event, so after the receipt's own controller has written its new docstatus
	and pushed ``per_received`` back onto the orders, which is why reading both fresh here gives
	the post-receipt figures. A return is recomputed too and changes nothing, because the query
	leaves returns out; skipping it would save two queries and add a rule to keep in step.
	"""
	try:
		if not fields_exist():
			return
		for po_name in _linked_purchase_orders(doc):
			refresh_purchase_order(po_name)
	except Exception:
		# Swallowed on purpose: a date that failed to stamp is a gap in a report; a hook that
		# raised would be a Purchase Receipt that cannot be submitted or canceled.
		frappe.log_error(title=ERROR_TITLE, message=frappe.get_traceback())


def received_purchase_orders():
	"""Every submitted Purchase Order with at least one submitted, non-return receipt."""
	return [
		row[0]
		for row in frappe.db.sql(
			"""
			select distinct pri.purchase_order
			from `tabPurchase Receipt Item` pri
			inner join `tabPurchase Receipt` pr on pr.name = pri.parent
			inner join `tabPurchase Order` po on po.name = pri.purchase_order
			where pr.docstatus = 1
				and pr.is_return = 0
				and po.docstatus = 1
			order by pri.purchase_order
			"""
		)
	]
