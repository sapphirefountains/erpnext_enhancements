"""Change the price or the warehouse of a line on a submitted Purchase Order (ER-2026-1360779).

TASK-2026-03329 (this module) and TASK-2026-03330 (the dialog, ``public/js/po_line_edit.js``).
The purchasing agent asked to correct an item's cost and the warehouse it is going to after the order was
submitted, without canceling and amending it. Every rule and every sentence is
``po_line_edit_rules`` (no Frappe, tested bench-free); this module reads the facts and talks to
ERPNext. Read at erpnext and frappe **v16.61.0**, prod's version on 2026-12-01.

* :func:`line_edit_state` (GET) -- what the dialog may offer: per line, whether its rate and its
  warehouse can change and, if not, why. Needs read on the order.
* :func:`update_lines` (POST) -- the change. Needs write on the order, which is what ERPNext's
  *Update Items* asks. Every line is judged first and **any refusal refuses the whole request**,
  in one message naming each line; nothing is written unless every line passes. Each change carries
  the line's ``modified`` as the dialog read it, and a stamp that moved since refuses the request
  (somebody saved the order or received against it), so one person's change is never written over
  another's unseen.
* :func:`onload` -- the Purchase Order's ``onload`` hook. Tells the form whether a received line's
  price is locked (Buying Settings stop a mismatched invoice), so the button is shown only on an order
  where something can still change. On prod nearly every submitted order is fully received, and
  every field of such an order is locked.

How each change is written, and what it leaves to ERPNext:

* **A rate goes through ERPNext's own Update Items** (``accounts_controller.update_child_qty_rate``),
  as the receiving screens already do (``receipt_price.price_order_lines``), with every line sent
  as it is but the new rates (``receipt_price_rules.price_changes``: a line left out is deleted).
  So ERPNext recalculates the line, the taxes and totals, the payment schedule and the last purchase
  rate, and re-runs its own checks (status, billed amount, Authorization Control, budget). Its
  ``parent.save()`` fires this app's after-submit gates: the approval threshold (WI-013) and the
  requester separation (WI-066).
* **A warehouse is this app's own write**, because Update Items never moves an existing line. The
  line's new place is checked with ERPNext's own validators (company, disabled, group: the three
  ``get_new_child_item_warehouse`` runs for a line it adds), set on the order, and the order is saved
  the way Update Items saves it (``flags.ignore_validate_update_after_submit``, then ``save()``), so
  the same after-submit gates fire and Frappe writes a Version row with the line's old and new
  warehouse (Purchase Order has ``track_changes``). Then the Bins are recounted with ERPNext's own
  functions: ``PurchaseOrder.update_ordered_qty`` for the new places and
  ``stock_balance.get_ordered_qty`` + ``update_bin_qty`` for the old ones, which the order's own
  method cannot reach once the line has left them. ``update_bin_columns`` recomputes
  ``projected_qty`` with them.
* **A Material Request's figures do not move.** ERPNext counts what is still requested at the
  request's own warehouse (``get_indented_qty`` reads ``Material Request Item.warehouse`` and its
  ``ordered_qty``), and the request's ordered quantity does not depend on where the order sends the
  goods. ERPNext says as much in ``update_bin_on_delete``: "the request's warehouse, which the order
  row may have changed".
* **The order's Set Target Warehouse follows only when the whole order moved** from it
  (``po_line_edit_rules.header_target_after``). ERPNext puts a line added later with Update Items
  there.
* **Project and accounting dimensions are not touched.** Neither write sends or sets a project,
  cost center or dimension; the procurement tracker reads the order line's ``rate`` / ``base_rate``
  and ``warehouse`` live, so it shows the change on the next load.
* **One Info comment on the order** names who changed which line from what to what. Info, so its
  author can neither edit nor delete it. It is written last, inside the same request, so a refusal
  from ERPNext or a gate leaves no comment behind: a whitelisted call that raises is rolled back
  whole.

Refusals reach the person as words. ERPNext's and the gates' own (``frappe.ValidationError`` and
``frappe.PermissionError``) pass through as they say them; anything else is logged and replaced by
one sentence, never a traceback. That log is written with ``defer_insert``: the refusal rolls the
request's transaction back, and a plainly inserted Error Log row would go with it.

Tabs, per ``CLAUDE.md`` (new file).
"""

import html
import json

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money, get_fullname

from erpnext_enhancements import po_line_edit_rules as rules

#: The Buying Settings fields that decide whether an invoice must match its order and its receipt.
SAME_RATE_FIELDS = ("maintain_same_rate", "maintain_same_rate_action", "role_to_override_stop_action")


def _escape(text):
	return html.escape(text or "", quote=False)


def _refuse(problems, title=None, exc=None):
	"""Throw ``problems`` (one sentence or a list) as one message, each sentence escaped."""
	if isinstance(problems, str):
		problems = [problems]
	frappe.throw(
		"<br>".join(_escape(p) for p in problems),
		exc or frappe.ValidationError,
		title=title or _("Nothing was changed"),
	)


def _order(purchase_order):
	name = (purchase_order or "").strip() if isinstance(purchase_order, str) else ""
	if not name:
		_refuse(_("Say which Purchase Order to change."))
	return frappe.get_doc("Purchase Order", name)


def _caller_block(po):
	"""Why this person may not change ``po``'s lines, or ``None``: no write on it, or they raised a
	Material Request it fills (the separation-of-duties gate would refuse them at the save)."""
	try:
		if not frappe.has_permission("Purchase Order", "write", doc=po):
			return rules.no_write_sentence(po.name)
	except Exception:
		return rules.no_write_sentence(po.name)
	try:
		from erpnext_enhancements import po_segregation

		if po_segregation.is_enforcement_enabled() and not po_segregation.is_separation_exempt():
			conflicts = po_segregation.get_conflicting_material_requests(po)
			if conflicts:
				return rules.requester_sentence(po.name, conflicts)
	except Exception:
		# The gate itself decides at the save; this is only the early answer.
		pass
	return None


def _rate_precision():
	try:
		return cint(frappe.get_precision("Purchase Order Item", "rate")) or 2
	except Exception:
		return 2


def _same_rate_settings():
	return {field: frappe.db.get_single_value("Buying Settings", field) for field in SAME_RATE_FIELDS}


def _receipts(po, names):
	"""``{line: [{"parent", "rate"}]}``: the submitted, non-return Purchase Receipt rows of ``names``."""
	names = [name for name in names if name]
	if not names:
		return {}
	rows = frappe.get_all(
		"Purchase Receipt Item",
		filters={"purchase_order": po.name, "purchase_order_item": ["in", names], "docstatus": 1},
		fields=["parent", "rate", "purchase_order_item"],
		order_by="creation asc",
	)
	parents = sorted({row.get("parent") for row in rows if row.get("parent")})
	returns = set()
	if parents:
		returns = set(
			frappe.get_all(
				"Purchase Receipt", filters={"name": ["in", parents], "is_return": 1}, pluck="name"
			)
		)
	out = {}
	for row in rows:
		if row.get("parent") in returns:
			continue
		out.setdefault(row.get("purchase_order_item"), []).append(
			{"parent": row.get("parent"), "rate": flt(row.get("rate"))}
		)
	return out


def _places(po, warehouses):
	"""``{warehouse: {"is_group", "disabled", "wrong_company"}}`` for each of ``warehouses`` that exists."""
	warehouses = sorted({w for w in warehouses if w})
	if not warehouses:
		return {}
	found = frappe.get_all(
		"Warehouse",
		filters={"name": ["in", warehouses]},
		fields=["name", "company", "is_group", "disabled"],
	)
	return {
		row.get("name"): {
			"is_group": cint(row.get("is_group")),
			"disabled": cint(row.get("disabled")),
			"wrong_company": bool(row.get("company") and row.get("company") != po.company),
		}
		for row in found
	}


def _shelf_locations(project_shelf):
	"""Every location of the Project Shelf, as a frozenset, read once.

	Since v1.856.0 the shelf is a set of locations (the PS1/PS2 bays under a ticked group as well as
	the receiving shelf) and ``project_shelf.warehouses()`` answers it. Before that release only
	``warehouse()`` exists, and the shelf is that one place; this falls back to it, so the module works
	on either side of that merge.
	"""
	read_all = getattr(project_shelf, "warehouses", None)
	if callable(read_all):
		try:
			return frozenset(read_all() or ())
		except Exception:
			pass
	try:
		one = project_shelf.warehouse()
	except Exception:
		one = None
	return frozenset([one]) if one else frozenset()


def _on_shelf(project_shelf, name, shelves):
	"""Whether ``name`` is one of ``shelves``, asked the shelf module's own way when it can be
	(``is_shelf(name, shelves)`` since v1.856.0), else by plain membership."""
	if callable(getattr(project_shelf, "warehouses", None)):
		try:
			return bool(project_shelf.is_shelf(name, shelves))
		except Exception:
			pass
	return name in shelves


def _overhead_shelf(po, changes):
	"""``{line: {warehouse}}`` for each change that would put an Overhead line on any location of the
	Project Shelf."""
	moving = {c["name"]: c["warehouse"] for c in changes if c.get("warehouse")}
	if not moving:
		return {}
	from erpnext_enhancements import procurement_project
	from erpnext_enhancements.inventory_enhancements import project_shelf

	shelves = _shelf_locations(project_shelf)
	if not shelves:
		return {}
	out = {}
	for row in po.get("items") or []:
		new = moving.get(row.name)
		if (
			new
			and _on_shelf(project_shelf, new, shelves)
			and procurement_project.is_overhead(row.get("project"))
		):
			out[row.name] = {new}
	return out


def _rows(po):
	"""The order's lines as plain dicts, for the rules."""
	return [
		{
			"name": row.name,
			"idx": row.idx,
			"item_code": row.get("item_code"),
			"item_name": row.get("item_name"),
			"qty": flt(row.get("qty")),
			"uom": row.get("uom"),
			"rate": flt(row.get("rate")),
			"warehouse": row.get("warehouse") or "",
			"received_qty": flt(row.get("received_qty")),
			"returned_qty": flt(row.get("returned_qty")),
			"billed_amt": flt(row.get("billed_amt")),
			"delivered_by_supplier": cint(row.get("delivered_by_supplier")),
			"project": row.get("project") or "",
			# The stamp the dialog sends back; a string both ways, so it compares as sent.
			"modified": str(row.get("modified") or ""),
		}
		for row in po.get("items") or []
	]


def _money(po):
	currency = po.get("currency")
	return lambda value: fmt_money(flt(value), currency=currency)


def onload(doc, method=None):
	"""``onload`` on Purchase Order: put ``__onload.po_line_edit = {"stop": bool}`` on a submitted
	order, for the form's button.

	``stop`` is :func:`po_line_edit_rules.stop_applies` for the person opening the form: whether a
	received line's price is locked. The form needs nothing else to tell whether any line can still
	change (it has each line's billed amount and received quantity), so the button is not drawn on an
	order where every field would be read-only. Two cached Single reads; nothing for a draft or a
	canceled order. **Never raises**: a failing ``onload`` would stop the order's form from opening.
	"""
	try:
		if doc.get("docstatus") != 1:
			return
		stop = rules.stop_applies(_same_rate_settings(), frappe.get_roles())
		doc.set_onload("po_line_edit", {"stop": bool(stop)})
	except Exception:
		pass


@frappe.whitelist(methods=["GET"])
def line_edit_state(purchase_order: str):
	"""What the dialog may offer on ``purchase_order``.

	Returns ``{"name", "company", "currency", "precision", "refusal", "lines"}``. ``refusal`` is the
	sentence that says why nothing here can change (the order's status, no write, the requester
	separation), or ``""``. Each line carries ``rate_lock`` and ``warehouse_lock``: why that field is
	read-only, or ``""``. The locks are the early answer; :func:`update_lines` judges again.
	"""
	po = _order(purchase_order)
	if not frappe.has_permission("Purchase Order", "read", doc=po):
		_refuse(_("You can't read Purchase Order {0}.").format(po.name), exc=frappe.PermissionError)
	refusal = rules.order_refusal({"name": po.name, "docstatus": po.docstatus, "status": po.get("status")})
	if not refusal:
		refusal = _caller_block(po)
	rows = _rows(po)
	stop = rules.stop_applies(_same_rate_settings(), frappe.get_roles())
	receipts = _receipts(po, [row["name"] for row in rows if row["received_qty"] > 0]) if stop else {}
	subcontracted = bool(cint(po.get("is_subcontracted")))
	for row in rows:
		row["rate_lock"] = rules.rate_lock(row, receipts.get(row["name"]) or (), stop)
		row["warehouse_lock"] = rules.warehouse_lock(row, subcontracted)
		row.pop("project", None)
	return {
		"name": po.name,
		"company": po.company,
		"currency": po.get("currency"),
		"precision": _rate_precision(),
		"refusal": refusal or "",
		"lines": rows,
	}


@frappe.whitelist(methods=["POST"])
def update_lines(purchase_order: str, changes):
	"""Change the rate and/or warehouse of lines on a submitted ``purchase_order``.

	``changes``: a JSON list of ``{"name": <Purchase Order Item>, "rate": <number>?, "warehouse":
	<Warehouse>?, "modified": <the line's stamp as read>?}``. Only those keys are read. Returns
	``{"changed", "rates", "moves", "message"}``.
	"""
	if isinstance(changes, str):
		try:
			changes = json.loads(changes)
		except ValueError:
			_refuse(_("The changes sent could not be read."))
	cleaned, problems = rules.parse_changes(changes)
	if problems:
		_refuse(problems)

	po = _order(purchase_order)
	if not frappe.has_permission("Purchase Order", "write", doc=po):
		_refuse(rules.no_write_sentence(po.name), exc=frappe.PermissionError)
	refusal = rules.order_refusal({"name": po.name, "docstatus": po.docstatus, "status": po.get("status")})
	if refusal:
		_refuse(refusal)
	block = _caller_block(po)
	if block:
		_refuse(block, exc=frappe.PermissionError)
	if not cleaned:
		return {"changed": 0, "rates": 0, "moves": 0, "message": _("Nothing to change.")}

	rows = _rows(po)
	stop = rules.stop_applies(_same_rate_settings(), frappe.get_roles())
	priced = [c["name"] for c in cleaned if "rate" in c]
	facts = {
		"order": po.name,
		"precision": _rate_precision(),
		"stop": stop,
		"receipts": _receipts(po, priced) if stop else {},
		"places": _places(po, [c.get("warehouse") for c in cleaned]),
		"subcontracted": bool(cint(po.get("is_subcontracted"))),
		"overhead_shelf": _overhead_shelf(po, cleaned),
		"currency_text": _money(po),
	}
	plan, problems = rules.plan(rows, cleaned, facts)
	if problems:
		_refuse(problems)
	if not plan["rates"] and not plan["moves"]:
		return {
			"changed": 0,
			"rates": 0,
			"moves": 0,
			"message": _("Nothing changed: every value is what the order already has."),
		}

	try:
		if plan["moves"]:
			_move_lines(po, plan["moves"])
		if plan["rates"]:
			_reprice_lines(po.name, plan["rates"])
	except (frappe.ValidationError, frappe.PermissionError):
		# ERPNext's and this app's gates say it in their own words.
		raise
	except Exception:
		# defer_insert: queued in Redis and written by the scheduler. A plain insert is part of this
		# request's transaction, which the refusal below rolls back -- the row would vanish while the
		# person is told to look for it. (api/desk_search.py does the same for the same reason.)
		frappe.log_error(
			title="Purchase Order line change failed", message=frappe.get_traceback(), defer_insert=True
		)
		_refuse(
			_(
				"Purchase Order {0} could not be changed, and nothing was saved. The reason is in the "
				"Error Log."
			).format(po.name)
		)

	text = _comment(po, rows, plan)
	return {
		"changed": len(set(plan["rates"]) | set(plan["moves"])),
		"rates": len(plan["rates"]),
		"moves": len(plan["moves"]),
		"message": text,
	}


def _move_lines(po, moves):
	"""Put each line of ``moves`` (``{line: (old, new)}``) in its new warehouse and recount the Bins."""
	from erpnext.stock.stock_balance import get_ordered_qty, update_bin_qty
	from erpnext.stock.utils import (
		is_group_warehouse,
		validate_disabled_warehouse,
		validate_warehouse_company,
	)

	left = set()
	for row in po.get("items") or []:
		if row.name not in moves:
			continue
		old, new = moves[row.name]
		# ERPNext's own checks on a place, the three get_new_child_item_warehouse runs for a line it adds.
		validate_warehouse_company(new, po.company)
		validate_disabled_warehouse(new)
		is_group_warehouse(new)
		row.warehouse = new
		if old:
			left.add((row.item_code, old))

	header = rules.header_target_after(
		po.get("set_warehouse"),
		[row.get("warehouse") for row in po.get("items") or [] if not cint(row.get("delivered_by_supplier"))],
		[old for old, _new in moves.values()],
	)
	if header != (po.get("set_warehouse") or ""):
		po.set_warehouse = header

	po.flags.ignore_validate_update_after_submit = True
	po.save()

	# The new places: ERPNext's own recount, for exactly the lines that moved.
	po.update_ordered_qty(list(moves))
	# The old places: the order's method only walks the places its lines are in now.
	for item_code, warehouse in sorted(left):
		if frappe.get_cached_value("Item", item_code, "is_stock_item"):
			update_bin_qty(item_code, warehouse, {"ordered_qty": get_ordered_qty(item_code, warehouse)})


def _reprice_lines(name, rates):
	"""Put ``rates`` (``{line: rate}``) on the order through ERPNext's own Update Items."""
	from erpnext.controllers.accounts_controller import update_child_qty_rate

	from erpnext_enhancements.inventory_enhancements.receipt_price_rules import price_changes

	# Read again, now: Update Items deletes any line it is not sent, and the warehouse move above
	# has just saved the order.
	fresh = frappe.get_doc("Purchase Order", name)
	update_child_qty_rate("Purchase Order", json.dumps(price_changes(fresh.items, rates)), name)


def _comment(po, rows, plan):
	"""Leave one Comment on the order naming each changed line, and return its text."""
	money = _money(po)
	lines = []
	for row in sorted(rows, key=lambda r: r.get("idx") or 0):
		entry = {"idx": row["idx"], "item_code": row["item_code"]}
		if row["name"] in plan["rates"]:
			entry["rate"] = (money(row["rate"]), money(plan["rates"][row["name"]]))
		if row["name"] in plan["moves"]:
			entry["warehouse"] = plan["moves"][row["name"]]
		if len(entry) > 2:
			lines.append(entry)
	text = rules.change_comment(get_fullname(frappe.session.user), lines)
	if text:
		# "Info", not "Comment": an audit line its author can neither edit nor delete.
		frappe.get_doc("Purchase Order", po.name).add_comment("Info", _escape(text))
	return text
