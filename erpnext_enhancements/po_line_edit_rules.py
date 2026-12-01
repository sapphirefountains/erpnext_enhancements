"""Changing the price or the warehouse of a line on a submitted Purchase Order: the rules.

ER-2026-1360779 (TASK-2026-03329). Every judgement and every sentence lives here, with no Frappe and
no I/O, so the whole rule set runs bench-free. ``api/po_line_edit.py`` reads the facts, asks these
functions, and talks to ERPNext.

What ERPNext already does, read at erpnext **v16.61.0** (prod's version on 2026-12-01):

* **Rate.** ``accounts_controller.update_child_qty_rate`` (the Desk's *Update Items*) changes a
  submitted order's rate, qty, unit and Required By. It refuses an order that is Closed, On Hold or
  Delivered, and a rate that would leave a line's amount below what is already billed. It allows
  any other rate change, on a received line too. The Desk hides its button once an order is fully
  received (``purchase_order.js``: ``per_received < 100``), which on prod is nearly every
  submitted order.
* **Warehouse.** It never changes the warehouse of an existing line. It sets one only on a line it
  adds. So moving a line is this app's own write, and the Bin recount is ERPNext's own functions
  (``PurchaseOrder.update_ordered_qty`` for the new place, ``stock_balance.get_ordered_qty`` +
  ``update_bin_qty`` for the old one).

What this module refuses on top, and why:

* **A rate on a line that has been billed** (``billed_amt``). ERPNext allows raising it; the request
  asks for none at all, and a billed price is the invoice's to correct.
* **A rate that would strand a receipt.** Prod keeps the same rate from order to receipt to invoice
  and stops on a mismatch (Buying Settings ``maintain_same_rate`` = 1, action Stop, no override
  role). An invoice made from a receipt is checked against *both* the order line and the receipt
  line (``purchase_invoice.validate_with_previous_doc``), so once the order's rate differs from a
  submitted receipt's, no invoice for that receipt can ever be submitted. ERPNext's Update Items
  does not look; this does, with ERPNext's own tolerance (0.01) and its own override role. Read
  from Buying Settings each time, never assumed: with the check off or set to Warn, nothing here
  refuses. Not in the Task's text; the owner chose on 2026-12-01 to keep the refusal rather than
  allow the change with a warning, so the way to re-price a received line is ERPNext's own: cancel
  the receipt, change the rate, receive it again.
* **A warehouse on a line that has been received.** The goods are already in the old place.
* **A warehouse on a drop-ship line** (no warehouse is used) **or on a subcontracted order** (its
  supplied raw materials are reserved by warehouse).
* **An Overhead line moved onto the Project Shelf** -- any of its locations, the PS1/PS2 bays included
  since v1.856.0 (``project_shelf.warehouses``). The one place this app never lets an Overhead line
  hold (``project_shelf_rules.overhead_on_shelf``): shop supplies there would drop out of the shop's
  stock under a project that is not a job.
* **A change made from a stale dialog.** Each change may carry the line's ``modified`` as the dialog
  read it. Frappe stamps every line of an order whenever the order is saved, and a receipt stamps the
  line it receives, so a stamp that no longer matches means somebody changed the order since the
  dialog opened; the request is refused rather than written over their change
  (:func:`stale_sentence`).

Who may: whoever has **write** on the order, which is what ERPNext's Update Items asks
(``doc.check_permission("write")``); on prod that is the PO Creator role alone (Custom DocPerm). The
write runs through the order's own ``save()``, so this app's after-submit gates still fire: the
approval threshold (WI-013) and the requester separation (WI-066). :func:`requester_sentence` is that
second gate's refusal said for this dialog, asked early so the person is not shown a form that can
only fail.

Tabs, per ``CLAUDE.md`` (new file).
"""

import math

#: Order statuses whose lines cannot change. ERPNext's Update Items refuses the first three; a
#: Completed order is fully received and billed, so every line would be refused one by one anyway.
LOCKED_STATUSES = ("Closed", "On Hold", "Delivered", "Completed")

#: ERPNext's own tolerance for "the same rate" (``transaction_base.validate_rate_with_reference_doc``).
RATE_TOLERANCE = 0.01

#: More lines than any order on this site has; a cap so a hostile payload cannot make the server work.
MAX_CHANGES = 500

ALLOWED_KEYS = ("name", "rate", "warehouse", "modified")


def _text(value):
	return value.strip() if isinstance(value, str) else ""


def number(value):
	"""``value`` as a float, ``None`` when it is not a finite number. A bool is not a number."""
	if isinstance(value, bool) or value is None:
		return None
	if isinstance(value, str):
		value = value.strip()
		if not value:
			return None
	try:
		out = float(value)
	except (TypeError, ValueError):
		return None
	return out if math.isfinite(out) else None


def _rounded(value, precision):
	try:
		precision = int(precision)
	except (TypeError, ValueError):
		precision = 2
	return round(float(value or 0), max(precision, 0))


def same_rate(a, b, precision=2):
	"""Whether two rates are the same at the line's precision (what ERPNext stores)."""
	return _rounded(a, precision) == _rounded(b, precision)


def line_label(row):
	"""``row 2 (ITEM-CODE)``: how a person finds the line on the form."""
	idx = row.get("idx")
	code = _text(row.get("item_code"))
	label = f"row {idx}" if idx not in (None, "") else "a row"
	return f"{label} ({code})" if code else label


def _sentence(row, text):
	label = line_label(row)
	return f"{label[0].upper()}{label[1:]}: {text}"


def parse_changes(changes):
	"""The changes a client sent, cleaned. Returns ``(changes, problems)``.

	``changes`` is a list (or what ``json.loads`` made of the request) of
	``{"name": <line>, "rate": <number>?, "warehouse": <name>?, "modified": <stamp>?}``. Only those
	four keys are read; ``modified`` is the line's stamp as the dialog read it, and is checked by
	:func:`plan` when sent. A change with neither rate nor warehouse is dropped; a line named twice, a
	rate that is not a number and a blank warehouse are problems, so a typo is never silently
	half-applied.
	"""
	if not isinstance(changes, (list, tuple)):
		return [], ["Nothing to change was sent."]
	if len(changes) > MAX_CHANGES:
		return [], [f"Too many lines at once ({len(changes)}). Change at most {MAX_CHANGES}."]
	out, problems, seen = [], [], set()
	for entry in changes:
		if not isinstance(entry, dict):
			problems.append("One of the changes sent is not a line.")
			continue
		name = _text(entry.get("name"))
		if not name:
			problems.append("One of the changes sent does not name its line.")
			continue
		if name in seen:
			problems.append(f"Line {name} was sent twice.")
			continue
		seen.add(name)
		clean = {"name": name}
		if "rate" in entry and entry.get("rate") is not None:
			rate = number(entry.get("rate"))
			if rate is None:
				problems.append(f"The rate sent for line {name} is not a number.")
				continue
			clean["rate"] = rate
		if "warehouse" in entry and entry.get("warehouse") is not None:
			warehouse = _text(entry.get("warehouse"))
			if not warehouse:
				problems.append(f"The warehouse sent for line {name} is blank.")
				continue
			clean["warehouse"] = warehouse
		if "rate" in clean or "warehouse" in clean:
			stamp = _text(entry.get("modified"))
			if stamp:
				clean["modified"] = stamp
			out.append(clean)
	return out, problems


def order_refusal(order):
	"""Why no line of ``order`` may change at all, or ``None``. ``order``: name, docstatus, status."""
	name = order.get("name")
	docstatus = order.get("docstatus")
	status = _text(order.get("status"))
	if docstatus == 0:
		return (
			f"Purchase Order {name} is still a draft. Change its lines on the form and save; this is "
			"for an order that has been submitted."
		)
	if docstatus == 2:
		return f"Purchase Order {name} is canceled, so its lines cannot change."
	if docstatus != 1:
		return f"Purchase Order {name} cannot be changed here."
	if status in LOCKED_STATUSES:
		return f"Purchase Order {name} is {status}, so its lines cannot change."
	return None


def no_write_sentence(order_name):
	return (
		f"You can't change Purchase Order {order_name}: changing a submitted order needs write "
		"permission on it (the PO Creator role)."
	)


def requester_sentence(order_name, requests):
	"""The separation-of-duties refusal (WI-066), said for this dialog."""
	requests = [r for r in (requests or ()) if r]
	which = ", ".join(requests)
	subject = f"Material Request {which}" if len(requests) == 1 else f"Material Requests {which}"
	return (
		f"You raised {subject}, which Purchase Order {order_name} fills, so another PO Creator has to "
		"change its lines (separation of duties). No role overrides this."
	)


def stale_sentence(order_name):
	"""The refusal when the order changed after the dialog read it."""
	return (
		f"Purchase Order {order_name} changed after you opened this dialog (somebody saved it or "
		"received against it), so nothing was changed. Close the dialog and open it again to see the "
		"order as it is now."
	)


def nothing_editable(lines):
	"""Whether every line of the dialog is locked on both fields (``rate_lock`` and ``warehouse_lock``
	both set): there is nothing to offer."""
	lines = list(lines or ())
	return bool(lines) and all(line.get("rate_lock") and line.get("warehouse_lock") for line in lines)


def stop_applies(settings, roles=()):
	"""Whether ERPNext stops an invoice whose rate differs from its order or receipt.

	``settings``: Buying Settings' ``maintain_same_rate``, ``maintain_same_rate_action`` and
	``role_to_override_stop_action``. Mirrors ``validate_rate_with_reference_doc``: the check on, the
	action Stop, and the caller not holding the override role.
	"""
	settings = settings or {}
	try:
		on = int(settings.get("maintain_same_rate") or 0)
	except (TypeError, ValueError):
		on = 0
	if not on or _text(settings.get("maintain_same_rate_action")) != "Stop":
		return False
	override = _text(settings.get("role_to_override_stop_action"))
	return not (override and override in set(roles or ()))


def stranded_receipts(new_rate, receipts, precision=2):
	"""The submitted receipts of a line whose rate would differ from ``new_rate`` by ERPNext's
	tolerance. ``receipts``: ``[{"parent", "rate"}]``. Each receipt named once, in the order given."""
	out = []
	for receipt in receipts or ():
		name = _text(receipt.get("parent"))
		if not name or name in out:
			continue
		if abs(_rounded(float(new_rate) - float(receipt.get("rate") or 0), precision)) >= RATE_TOLERANCE:
			out.append(name)
	return out


def rate_lock(row, receipts=(), stop=False):
	"""Why the dialog shows ``row``'s rate read-only, or ``""``. Read after "Rate can't change:" on
	the dialog, and after the row's label in a refusal. The dialog's early answer: a rate that
	matches every receipt would still pass :func:`rate_problem`, but that is the rate the line
	already has in every case but one, so the field is simply locked."""
	if (number(row.get("billed_amt")) or 0) > 0:
		return "billed already, so the price is the invoice's now."
	if stop and receipts:
		return "received already. Cancel the receipt first to change the price."
	return ""


def warehouse_lock(row, subcontracted=False):
	"""Why the dialog shows ``row``'s warehouse read-only, or ``""``. Read after "Warehouse can't
	change:"."""
	if (number(row.get("received_qty")) or 0) > 0 or (number(row.get("returned_qty")) or 0) > 0:
		return "received already, so the goods are in that warehouse."
	if row.get("delivered_by_supplier"):
		return "drop-shipped, so no warehouse is used."
	if subcontracted:
		return "a subcontracted order's warehouses are set on its Subcontracting Order."
	return ""


def rate_problem(row, new_rate, receipts=(), stop=False, precision=2, currency_text=str):
	"""Why ``row`` may not take ``new_rate``, or ``None``. ``currency_text`` formats an amount."""
	if new_rate < 0:
		return _sentence(row, "a rate can't be negative.")
	if (number(row.get("billed_amt")) or 0) > 0:
		return _sentence(
			row,
			f"already billed ({currency_text(number(row.get('billed_amt')) or 0)}), so its rate stays as "
			"billed. Correct the price on the Purchase Invoice.",
		)
	if stop:
		stranded = stranded_receipts(new_rate, receipts, precision)
		if stranded:
			at = {}
			for receipt in receipts or ():
				name = _text(receipt.get("parent"))
				if name in stranded and name not in at:
					at[name] = currency_text(number(receipt.get("rate")) or 0)
			where = ", ".join(f"{name} at {at[name]}" for name in stranded)
			return _sentence(
				row,
				f"received on {where}. Buying Settings stop an invoice whose rate differs from its order "
				"or its receipt, so after this change that receipt could never be billed. To change the "
				"price, cancel the receipt, change the rate here, then receive it again.",
			)
	return None


def warehouse_problem(row, new_warehouse, place=None, subcontracted=False, overhead_shelf=False):
	"""Why ``row`` may not move to ``new_warehouse``, or ``None``.

	``place``: the warehouse as read (``is_group``, ``disabled``, and ``wrong_company`` when it is
	not the order's company) or ``None`` when it does not exist. ``overhead_shelf``: the line is on
	an Overhead project and the new place is one of the Project Shelf's locations.
	"""
	if (number(row.get("received_qty")) or 0) > 0 or (number(row.get("returned_qty")) or 0) > 0:
		old = _text(row.get("warehouse")) or "its warehouse"
		return _sentence(
			row,
			f"already received, so the goods are in {old}. Its warehouse can't change now; move the "
			"goods with a stock transfer instead.",
		)
	if row.get("delivered_by_supplier"):
		return _sentence(row, "drop-shipped from the supplier to the customer, so it has no warehouse.")
	if subcontracted:
		return _sentence(
			row, "this is a subcontracted order, and its warehouses are set on the Subcontracting Order."
		)
	if place is None:
		return _sentence(row, f"there is no warehouse called {new_warehouse}.")
	if place.get("wrong_company"):
		return _sentence(row, f"{new_warehouse} belongs to another company.")
	if place.get("is_group"):
		return _sentence(row, f"{new_warehouse} is a group of warehouses. Pick one inside it.")
	if place.get("disabled"):
		return _sentence(row, f"{new_warehouse} is disabled.")
	if overhead_shelf:
		return _sentence(
			row,
			f"it is for an Overhead project, and Overhead stock never goes on the Project Shelf "
			f"({new_warehouse}). Pick the item's own bin or another shop location.",
		)
	return None


def plan(rows, changes, facts):
	"""Sort the cleaned ``changes`` into what to write. Returns ``(plan, problems)``.

	``rows``: the order's lines as dicts (name, idx, item_code, rate, warehouse, received_qty,
	returned_qty, billed_amt, delivered_by_supplier, project, modified). ``facts``:

	* ``order``: the order's name, for the stale refusal;

	* ``precision``: the rate's precision;
	* ``stop``: :func:`stop_applies` for the caller;
	* ``receipts``: ``{line: [{"parent", "rate"}]}``, submitted receipts that are not returns;
	* ``places``: ``{warehouse: {"is_group", "disabled", "wrong_company"}}`` for each warehouse
	  that exists;
	* ``subcontracted``: the order is subcontracted;
	* ``overhead_shelf``: ``{line: set of warehouses}``, the Project Shelf locations an Overhead line
	  may not move to;
	* ``currency_text``: formats an amount.

	``plan`` is ``{"rates": {line: rate}, "moves": {line: (old, new)}}``. A value equal to what the
	line holds is no change and is left out. Any problem refuses the whole request: nothing is
	written unless every line passes. **A stale stamp is the whole answer:** when any change carries a
	``modified`` that is not the line's now, the one problem is :func:`stale_sentence`, because every
	other judgement was made against an order the person no longer has in front of them.
	"""
	by_name = {row.get("name"): row for row in rows or ()}
	precision = facts.get("precision", 2)
	receipts = facts.get("receipts") or {}
	places = facts.get("places") or {}
	shelf_for = facts.get("overhead_shelf") or {}
	currency_text = facts.get("currency_text") or str
	out = {"rates": {}, "moves": {}}
	for change in changes or ():
		row = by_name.get(change["name"])
		stamp = change.get("modified")
		if row is not None and stamp and stamp != _text(str(row.get("modified") or "")):
			return out, [stale_sentence(facts.get("order") or "")]
	problems = []
	for change in changes or ():
		row = by_name.get(change["name"])
		if row is None:
			problems.append(f"Line {change['name']} is not on this order.")
			continue
		if "rate" in change and not same_rate(change["rate"], row.get("rate"), precision):
			problem = rate_problem(
				row,
				change["rate"],
				receipts.get(row.get("name")) or (),
				facts.get("stop", False),
				precision,
				currency_text,
			)
			if problem:
				problems.append(problem)
			else:
				out["rates"][row.get("name")] = _rounded(change["rate"], precision)
		if "warehouse" in change and change["warehouse"] != _text(row.get("warehouse")):
			new = change["warehouse"]
			problem = warehouse_problem(
				row,
				new,
				places.get(new),
				facts.get("subcontracted", False),
				new in (shelf_for.get(row.get("name")) or ()),
			)
			if problem:
				problems.append(problem)
			else:
				out["moves"][row.get("name")] = (_text(row.get("warehouse")), new)
	return out, problems


def header_target_after(set_warehouse, warehouses_after, moved_from):
	"""The order's Set Target Warehouse after lines moved.

	It is a person's choice for the whole order, and ERPNext puts a line added later with Update
	Items there. So it follows only when it was the place the lines moved *from* and every line now
	shares one new place: "the whole order goes elsewhere". Anything else keeps it as it is.
	"""
	current = _text(set_warehouse)
	if not current or current not in {_text(w) for w in moved_from or ()}:
		return current
	after = {_text(w) for w in warehouses_after or () if _text(w)}
	if len(after) == 1:
		return next(iter(after))
	return current


def change_comment(full_name, lines):
	"""The Comment left on the order: who changed which line, from what to what.

	``lines``: ``[{"idx", "item_code", "rate": (old text, new text)?, "warehouse": (old, new)?}]``
	in row order. Amounts are in: the order's own lines show them to everyone who can read it, and
	the request asked for the old and new price.
	"""
	parts = []
	for line in lines or ():
		bits = []
		if line.get("rate"):
			old, new = line["rate"]
			bits.append(f"rate {old} → {new}")
		if line.get("warehouse"):
			old, new = line["warehouse"]
			bits.append(f"warehouse {old or 'none'} → {new}")
		if bits:
			parts.append(f"{line_label(line)} {' and '.join(bits)}")
	if not parts:
		return ""
	return f"{full_name} changed this submitted order: " + "; ".join(parts) + "."
