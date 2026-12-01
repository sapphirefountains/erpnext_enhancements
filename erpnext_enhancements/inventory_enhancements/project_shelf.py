# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The Project Shelf: where parts bought for a job wait (v1.817.0), now a set of locations
(v1.856.0).

The owner's decision of 2026-11-12, and every reason, is in ``project_shelf_rules`` (no
Frappe, tested bench-free). This module is the part that reads the database.

* **What makes a warehouse part of the Project Shelf is a setting and a tick, never a name.**
  ``Inventory Scanner Settings.project_shelf_warehouse`` names the shelf a job's purchase lines are
  received to (:func:`warehouse`). Since v1.856.0 every Warehouse ticked **Project Shelf**
  (``custom_project_shelf``) is part of the shelf too, and a ticked group brings every location
  under it (:func:`warehouses`, ``project_shelf_rules.shelf_locations``): production's bays under
  ``Project Shelf 1`` and ``Project Shelf 2``. Nothing set and nothing ticked means there is no
  shelf, and every function here answers "nothing", so every caller behaves as it did before.
* **Its stock is not shop stock** (:func:`not_shop_warehouses`): the same exclusion a job
  site has, and the one set every total reads, so the two cannot disagree.
* **None of it is ever an item's bin** (:func:`refuse_as_bin`): parts wait on it for a job and
  leave. The boneyard and a job site have the same rule for the same reason.
* **Whose stock is on it is read from the Stock Ledger** (:func:`shelf_stock`): the project
  on each row at any of its locations, the locations read as one pool
  (``project_shelf_rules.pool_ledger``). ``project_shelf_rules`` says how that can drift and how
  the drift is reported instead of hidden.

**Other modules call these and must not reach past them:** :func:`warehouse` (where a job's lines
are received), :func:`warehouses` and :func:`is_shelf` (which locations are the shelf),
:func:`not_shop_warehouses` and :func:`shelf_stock`. (v1.843.0 adds the count's: the
Stock Reconciliation hook :func:`tag_reconciliation`, and :func:`count_plan`,
:func:`latest_count`, :func:`change_whose` and :func:`settle_plan` for the Bin Manager and the
cleanup patch.) Their signatures and return shapes are
fixed; the reports and the Procurement Tracker read them.

Nothing here raises to answer a question: these run inside Stock Scan's boot, the Reorder
Board and the Purchase Order's save, and one exception would take all three down.

Indentation is tabs (new file).
"""

import frappe
from frappe import _

from erpnext_enhancements.inventory_enhancements import job_sites
from erpnext_enhancements.inventory_enhancements import project_shelf_rules as rules

SETTING = "project_shelf_warehouse"
FALLBACK_SETTING = "overhead_receiving_warehouse"

#: The Warehouse tick that makes a location, or every location under a group, part of the shelf
#: (v1.856.0, ``patches/add_project_shelf_locations``).
FIELD = rules.FLAG_FIELD

#: The record that names the job(s) of a shelf movement that carries none (v1.843.0).
TAG = "Project Shelf Tag"


def _settings():
	# Imported when asked: the Reorder Board imports this module, and its bench-free suite
	# runs on a small frappe stub that cannot load the settings controller at import time.
	from erpnext_enhancements.inventory_enhancements.doctype.inventory_scanner_settings.inventory_scanner_settings import (
		get_settings,
	)

	return get_settings()


def _name(value):
	return str(value or "").strip()


def _on(value):
	try:
		return bool(int(value or 0))
	except (TypeError, ValueError):
		return False


def _leaf(setting):
	"""The enabled leaf warehouse a setting names, as a row, or ``None``. Never raises."""
	try:
		name = _name(_settings().get(setting))
		if not name:
			return None
		row = frappe.db.get_value(
			"Warehouse", name, ["name", "warehouse_name", "company", "is_group", "disabled"], as_dict=True
		)
		if not row or _on(row.is_group) or _on(row.disabled):
			return None
		return row
	except Exception:
		return None


def row():
	"""The shelf a job's purchase lines are received to, as a warehouse row (``name``,
	``warehouse_name``, ``company``), or ``None``: the setting is blank, or names something that
	is not an enabled leaf."""
	return _leaf(SETTING)


def warehouse():
	"""The warehouse a job's purchase lines are received to (the setting), or ``None``. Never
	raises. **Not the whole shelf** since v1.856.0: ask :func:`warehouses` or :func:`is_shelf`
	whether a location is on the shelf."""
	shelf = row()
	return shelf.name if shelf else None


def label():
	"""What the shelf is called on a screen: the receiving shelf's ``warehouse_name``, "Project
	Shelf" when only ticked locations make it up, or ``None`` when there is no shelf."""
	shelf = row()
	if shelf:
		return shelf.warehouse_name or shelf.name
	return rules.SHELF_NAME if warehouses() else None


def flag_ready():
	"""Whether the Warehouse tick behind the shelf's locations exists yet (v1.856.0). Never raises:
	``frappe.db.has_column`` raises on a missing table rather than answering False."""
	try:
		return bool(frappe.db.has_column("Warehouse", FIELD))
	except Exception:
		return False


def warehouses():
	"""Every location that is part of the Project Shelf, as a frozenset of names (v1.856.0):
	the receiving shelf (:func:`warehouse`), every location ticked Project Shelf, and every location
	under a ticked group at any depth (``project_shelf_rules.shelf_locations``). Groups are never in
	it. Empty when there is no shelf. Never raises: a failed read answers with the receiving shelf
	alone, which is what the shelf was before this release."""
	setting = warehouse()
	try:
		if not flag_ready():
			return rules.shelf_locations(setting)
		flagged = frappe.get_all("Warehouse", filters={FIELD: 1}, fields=["name", "is_group"])
		if not flagged:
			return rules.shelf_locations(setting)
		parent_map, groups = {}, [found.name for found in flagged if _on(found.is_group)]
		if groups:
			tree = frappe.get_all("Warehouse", fields=["name", "parent_warehouse", "is_group"])
			parent_map = {found.name: found.parent_warehouse for found in tree}
			groups = [found.name for found in tree if _on(found.is_group)]
		return rules.shelf_locations(setting, [found.name for found in flagged], parent_map, groups)
	except Exception:
		return rules.shelf_locations(setting)


def is_shelf(name, shelves=None):
	"""Whether ``name`` is one of the Project Shelf's locations. ``shelves`` is a :func:`warehouses`
	answer the caller already has, for a loop."""
	return rules.in_shelf(name, warehouses() if shelves is None else shelves)


def _pool_name(shelves):
	"""The one name the shelf's pooled figures are filed under: the receiving shelf when it is one of
	the locations, else the first location by name. ``None`` when there is no shelf."""
	setting = warehouse()
	if setting and setting in shelves:
		return setting
	return sorted(shelves)[0] if shelves else None


def fallback_warehouse():
	"""Where an Overhead purchase lands when its item has no bin yet
	(``Inventory Scanner Settings.overhead_receiving_warehouse``), or ``None``."""
	found = _leaf(FALLBACK_SETTING)
	return found.name if found else None


def not_shop_warehouses():
	"""Every warehouse whose stock is not stock the shop has, as a set of names: each job
	site (``job_sites.site_warehouses``) and every location of the Project Shelf. Never raises."""
	try:
		sites = job_sites.site_warehouses()
	except Exception:
		sites = set()
	return rules.not_shop(sites, warehouses())


def former_name():
	"""The docname the shelf had before it was renamed, when nothing else has that name now.
	A label printed for ``Stores`` still opens the shelf through this
	(``api.stock_scan._warehouse``). ``None`` when there is nothing to honour."""
	try:
		shelf = warehouse()
		old = rules.former_docname(shelf) if shelf else None
		if not old or frappe.db.exists("Warehouse", old):
			return None
		return old
	except Exception:
		return None


def refuse_as_bin(location):
	"""No location of the Project Shelf is ever an item's bin: nothing is assigned to it and it is
	nobody's home. Stock lists there because it is on hand, and drops off when it is gone. Every bay
	under a ticked group is refused the same way as the receiving shelf (v1.856.0)."""
	if not location or not is_shelf(location.name):
		return
	label_here = location.get("warehouse_name") or location.name
	if location.name == warehouse():
		frappe.throw(
			_(
				"{0} is the Project Shelf. Parts wait there for their job; nothing is kept there as its bin."
			).format(label_here)
		)
	frappe.throw(
		_(
			"{0} is part of the Project Shelf. Parts wait there for their job; nothing is kept there as its bin."
		).format(label_here)
	)


def check_flag(doc, method=None):
	"""``doc_events``: Warehouse ``validate`` (v1.856.0). Refuse a save that would take the shop's own
	stock off its books by making it part of the Project Shelf. Two doors:

	* **The tick being turned on** (``project_shelf_rules.flag_problem``): on the top of the tree, or on
	  a group holding the Boneyard, the shop's receiving location, the Job Sites group or a job site.
	* **A move under a ticked group** (``project_shelf_rules.move_problem``): ``parent_warehouse``
	  changed, the new parent chain reaches a ticked group and the old one did not, and what moves holds
	  one of those places, stock, or an item's bin. A new warehouse (a new bay) is never refused.

	Neither runs on a save that changes neither, so an existing tick or place never makes a warehouse
	unsaveable. Defensive like every hook here: a site without the field yet answers nothing
	(``doc.get`` reads a missing field as ``None``)."""
	try:
		before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
	except Exception:
		before = None
	turned_on = _on(doc.get(FIELD)) and not (before is not None and _on(before.get(FIELD)))
	moved = (
		before is not None
		and not _on(doc.get(FIELD))
		and _name(before.get("parent_warehouse")) != _name(doc.get("parent_warehouse"))
	)
	if moved and not flag_ready():
		moved = False
	if not turned_on and not moved:
		return
	settings = _settings()
	protected = {
		_name(settings.get("boneyard_warehouse")),
		_name(settings.get(FALLBACK_SETTING)),
		_name(settings.get("job_sites_warehouse")),
	}
	try:
		protected |= set(job_sites.site_map())
	except Exception:
		pass
	protected.discard("")
	rows = frappe.get_all("Warehouse", fields=["name", "parent_warehouse"])
	parent_map = {found.name: found.parent_warehouse for found in rows}
	if doc.name:
		parent_map[doc.name] = doc.get("parent_warehouse")
	if turned_on:
		problem = rules.flag_problem(
			doc.name or doc.get("warehouse_name"),
			parent_map,
			protected,
			is_root=not _name(doc.get("parent_warehouse")),
		)
		if problem:
			frappe.throw(_(problem))
		return
	flagged = set(frappe.get_all("Warehouse", filters={FIELD: 1}, pluck="name"))
	flagged.discard(doc.name)
	old_map = dict(parent_map)
	old_map[doc.name] = before.get("parent_warehouse")
	if not rules.covered(doc.name, parent_map, flagged) or rules.covered(doc.name, old_map, flagged):
		return
	inside = sorted(
		{doc.name} | {name for name in parent_map if doc.name in rules._ancestors(name, parent_map)}
	)
	stocked = frappe.get_all(
		"Bin", filters={"warehouse": ["in", inside], "actual_qty": [">", 0]}, pluck="warehouse"
	)
	assigned = frappe.get_all(
		"Putaway Rule", filters={"warehouse": ["in", inside], "disable": 0}, pluck="warehouse"
	)
	problem = rules.move_problem(doc.name, parent_map, protected, stocked, assigned)
	if problem:
		frappe.throw(_(problem))


# ---------------------------------------------------------------------------
# What is on the shelf, by job
# ---------------------------------------------------------------------------

_EMPTY = {
	"warehouse": None,
	"rows": [],
	"projects": [],
	"untagged": [],
	"untagged_movements": [],
	"exact": True,
}


def _empty(shelf=None):
	out = {key: (list(value) if isinstance(value, list) else value) for key, value in _EMPTY.items()}
	out["warehouse"] = shelf
	return out


def _lookup(doctype, fields, names):
	"""``{name: row}`` for the given record names, in one query."""
	names = sorted({name for name in names if name})
	if not names:
		return {}
	rows = frappe.get_all(doctype, filters={"name": ["in", names]}, fields=["name", *fields])
	return {found.name: found for found in rows}


def _locations(shelves):
	"""``shelves`` (one name, or a set of them) as a sorted tuple for a query's ``in``."""
	return tuple(sorted(rules.shelf_names(shelves))) or ("",)


def _ledger(shelves, item_code=None):
	"""Every live Stock Ledger row at any of the shelf's locations, in ledger order (posting time,
	then creation), **read as one warehouse's** (``project_shelf_rules.pool_ledger``, v1.856.0):
	what ``project_shelf_rules.shelf_summary`` reads. ``shelves`` is one name or a set. Raises like
	any query; the callers catch."""
	params = {"warehouses": _locations(shelves)}
	condition = ""
	if _name(item_code):
		condition = " and item_code = %(item_code)s"
		params["item_code"] = _name(item_code)
	rows = frappe.db.sql(
		f"""
		select warehouse, item_code, project, actual_qty, qty_after_transaction,
			voucher_type, voucher_no, posting_date
		from `tabStock Ledger Entry`
		where warehouse in %(warehouses)s and is_cancelled = 0{condition}
		order by posting_datetime asc, creation asc
		""",
		params,
		as_dict=True,
	)
	return rules.pool_ledger(rows)


def _tags(shelves, item_code=None):
	"""The Project Shelf Tags at any of the shelf's locations (v1.843.0), oldest first, as the rules
	read them. A tag names its document's change to the whole shelf; its ``warehouse`` is only where
	the count was made.

	``[]`` when there are none, and when the table cannot be read: on a site where the DocType
	has not been migrated yet, the shelf's figures are what they were before tags existed
	rather than nothing at all."""
	filters = {"warehouse": ["in", list(_locations(shelves))]}
	if _name(item_code):
		filters["item_code"] = _name(item_code)
	try:
		return frappe.get_all(
			TAG,
			filters=filters,
			fields=["voucher_type", "voucher_no", "item_code", "project", "qty", "source"],
			order_by="creation asc",
		)
	except Exception:
		return []


def shelf_stock(project=None, item_code=None):
	"""What is on the Project Shelf, by job. **The one function that answers both "what is on
	the shelf for project X" and "which projects have stock on the shelf".**

	Read from the Stock Ledger: the live rows at every location of the shelf, read as one pool
	(v1.856.0), grouped by the project on each row (``project_shelf_rules.shelf_summary`` has the
	arithmetic and its limits). On hand is the item's ``tabBin`` quantity summed over every
	location, so a job's figure, its cap and its over-claim are the whole shelf's, whichever bays
	hold the units. ``project`` and ``item_code`` are optional filters. Returns::

		{
			"warehouse": the name the pooled figures are filed under (the receiving shelf when there
			             is one), or None when there is no shelf,
			"warehouses": every location of the shelf, sorted (v1.856.0),
			"rows": [{project, project_name, item_code, item_name, stock_uom,
			          qty, tagged, over_tagged, qty_in, qty_out, last_movement,
			          last_in, counted}],
			"projects": [{project, project_name, status, project_type, items, qty}],
			"untagged": [{item_code, item_name, stock_uom, on_hand, tagged, qty, over_tagged}],
			"untagged_movements": [{posting_date, voucher_type, voucher_no, item_code, qty, kind}],
			"exact": bool,
		}

	**Limits.** ERPNext keeps on-hand by item and warehouse, with no project. These numbers
	are derived from the project on each ledger row, and from the Project Shelf Tags that name
	the jobs of a movement with none (v1.843.0: every count posted since names its jobs). A
	movement with no project and no tag (a transfer made by hand in the Desk) makes them drift. The drift is in ``untagged`` and
	``untagged_movements`` and is never hidden. ``rows[].qty`` is a job's tag balance **capped
	by what is physically on the shelf**, so it is never negative and an item's rows never add
	up to more than its on-hand; the uncapped balance is ``rows[].tagged`` (it can be negative)
	and what the cap took off is ``over_tagged``. ``exact`` is true only when the tags account
	for every unit. Show it, or the ``untagged`` list, beside any total.

	Never raises: a failure is logged and the answer is the empty shape with ``exact`` false.
	Reads the ledger without permission checks, like a report; the caller decides who may see
	the answer.
	"""
	shelves = warehouses()
	shelf = _pool_name(shelves)
	if not shelf:
		return _empty()
	try:
		ledger = _ledger(shelves, item_code)
		on_hand = _on_hand(shelves, item_code)
		summary = rules.shelf_summary(
			ledger, on_hand, project=project, item_code=item_code, tags=_tags(shelves, item_code)
		)
		items = _lookup(
			"Item",
			["item_name", "stock_uom"],
			[r["item_code"] for r in summary["rows"]] + [r["item_code"] for r in summary["untagged"]],
		)
		jobs = _lookup(
			"Project", ["project_name", "status", "project_type"], [r["project"] for r in summary["rows"]]
		)
		for found in [*summary["rows"], *summary["untagged"]]:
			item = items.get(found["item_code"]) or {}
			found["item_name"] = item.get("item_name") or found["item_code"]
			found["stock_uom"] = item.get("stock_uom")
		for found in summary["rows"]:
			found["project_name"] = (jobs.get(found["project"]) or {}).get("project_name") or found["project"]
		projects = rules.projects_summary(summary["rows"])
		for found in projects:
			job = jobs.get(found["project"]) or {}
			found["project_name"] = job.get("project_name") or found["project"]
			found["status"] = job.get("status")
			found["project_type"] = job.get("project_type")
		return {
			"warehouse": shelf,
			"warehouses": sorted(shelves),
			"rows": summary["rows"],
			"projects": projects,
			"untagged": summary["untagged"],
			"untagged_movements": summary["untagged_movements"],
			"exact": summary["exact"],
		}
	except Exception:
		try:
			frappe.log_error(title="Project Shelf: could not read what is on the shelf")
		except Exception:
			pass
		out = _empty(shelf)
		out["warehouses"] = sorted(shelves)
		out["exact"] = False
		return out


def _on_hand(shelves, item_code=None):
	"""``{item_code: quantity}`` on hand on the whole shelf: ``tabBin`` summed over its locations."""
	filters = {"warehouse": ["in", list(_locations(shelves))]}
	if _name(item_code):
		filters["item_code"] = _name(item_code)
	out = {}
	for found in frappe.get_all("Bin", filters=filters, fields=["item_code", "actual_qty"]):
		out[found.item_code] = out.get(found.item_code, 0.0) + float(found.actual_qty or 0)
	return out


def places(item_code, shelves=None):
	"""``[(warehouse, on hand)]``: the shelf's locations that hold one item, for
	``project_shelf_rules.spread`` (v1.856.0)."""
	shelves = warehouses() if shelves is None else shelves
	if not shelves or not _name(item_code):
		return []
	rows = frappe.get_all(
		"Bin",
		filters={"warehouse": ["in", list(_locations(shelves))], "item_code": _name(item_code)},
		fields=["warehouse", "actual_qty"],
	)
	return [
		(found.warehouse, float(found.actual_qty or 0)) for found in rows if float(found.actual_qty or 0) > 0
	]


def holding(item_code, stock=None):
	"""``{"jobs": [{"project", "project_name", "qty"}], "exact": bool}`` for one item on the
	shelf: the jobs that hold it (:func:`holders`), and whether the tags account for every
	unit of it (``project_shelf_rules.item_exact``). ``exact`` false means some of what is
	there has no job on record, or more is tagged than is there: the jobs are shown, and none
	is picked for the person."""
	item_code = _name(item_code)
	if not item_code:
		return {"jobs": [], "exact": True}
	stock = stock if stock is not None else shelf_stock(item_code=item_code)
	return {"jobs": holders(item_code, stock), "exact": rules.item_exact(stock, item_code)}


def holders(item_code, stock=None):
	"""The jobs that hold one item on the shelf, most first:
	``[{"project", "project_name", "qty"}]``. ``stock`` is a :func:`shelf_stock` answer the
	caller already has; without it the item's own rows are read."""
	item_code = _name(item_code)
	if not item_code:
		return []
	stock = stock if stock is not None else shelf_stock(item_code=item_code)
	names = {found["project"]: found.get("project_name") for found in stock.get("rows") or ()}
	return [
		{"project": name, "project_name": names.get(name) or name, "qty": qty}
		for name, qty in rules.holders(stock.get("rows") or (), item_code)
	]


# ---------------------------------------------------------------------------
# Whose a count's change is (v1.843.0)
# ---------------------------------------------------------------------------
#
# A count is a Stock Reconciliation, which carries no project, so on its own it changes what is
# on the shelf without changing any job's share. A Project Shelf Tag beside it names the jobs.
# The tag posts nothing; the count's accounting is ERPNext's, unchanged. The arithmetic is
# ``project_shelf_rules.count_split``.


def _names(projects):
	"""``{project: project_name}`` for the given jobs, in one query."""
	return {
		name: (row.get("project_name") or name)
		for name, row in _lookup("Project", ["project_name"], projects).items()
	}


def _bin_qty(item_code, shelf):
	return float(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": shelf}, "actual_qty") or 0)


def _shelf_qty(item_code, shelves):
	"""What the whole shelf holds of one item: ``tabBin`` summed over its locations."""
	return float(_on_hand(shelves, item_code).get(_name(item_code), 0.0))


def _named_split(split, names=None):
	"""A ``count_split`` answer with each job's name beside its id, for a screen."""
	names = names if names is not None else _names([row["project"] for row in split.get("rows") or ()])
	for row in split.get("rows") or ():
		row["project_name"] = names.get(row["project"]) or row["project"]
	return split


def count_plan(item_code, counted, chosen=None, before=None, location=None):
	"""Who a count of one item at one shelf location, made now, would belong to: the
	``project_shelf_rules.count_split`` answer, with ``chosen`` (``{project: qty}``) or the default,
	and each job's name. ``None`` when there is no shelf.

	``counted`` is what was counted **at that location** (``location``; the receiving shelf when not
	given), and ``before`` what that location held (read from ``tabBin`` when not given). Since
	v1.856.0 the split is worked out on the whole shelf: the change at the location, against what
	every location holds and every job's claim on the item anywhere on the shelf, so a count in one bay
	takes from the job that holds the item even when its units were set down in another. ``before`` in
	the answer is the location's; ``shelf_before`` is the whole shelf's."""
	shelves = warehouses()
	if not shelves:
		return None
	item_code = _name(item_code)
	here = _name(location) or _pool_name(shelves)
	stock = shelf_stock(item_code=item_code)
	have = _bin_qty(item_code, here) if before is None else float(before or 0)
	total = _shelf_qty(item_code, shelves)
	change = float(counted or 0) - have
	split = rules.count_split(total, total + change, rules.claims_of(stock.get("rows"), item_code), chosen)
	split["before"] = have
	split["shelf_before"] = total
	return _named_split(split)


def write_tags(voucher_type, voucher_no, item_code, tags, source, stock_scan_log=None, note=None, shelf=None):
	"""Insert one Project Shelf Tag per ``(project, qty)`` in ``tags``. Past permissions: every
	caller has already been through the gate of the count it names (a submitted Stock
	Reconciliation, the Bin Manager's count permission, a patch). Returns the names written.
	``shelf`` is the location the change was made at (v1.856.0: any of the shelf's); the receiving
	shelf when not given."""
	shelf = shelf or warehouse() or _pool_name(warehouses())
	made = []
	for project, qty in tags or ():
		doc = frappe.get_doc(
			{
				"doctype": TAG,
				"voucher_type": voucher_type,
				"voucher_no": voucher_no,
				"item_code": item_code,
				"warehouse": shelf,
				"project": project,
				"qty": qty,
				"source": source,
				"stock_scan_log": stock_scan_log,
				"note": note,
			}
		)
		doc.insert(ignore_permissions=True)
		made.append(doc.name)
	return made


def _items_words(entries):
	items = ", ".join(entry["item_code"] for entry in entries[:5])
	more = len(entries) - 5
	if more > 0:
		items += _(" and {0} more").format(more)
	return items


def _choice_message(report):
	"""The sentences naming the items whose count the default split between several places, or
	``""``. Said where the count was posted, so the person can look. Change whose re-splits only an
	item's latest count, so an entry with ``latest`` false (a backdated count with a later one after
	it) is told so, rather than pointed at a button that would refuse it."""
	guessed = [entry for entry in report or () if entry.get("choice")]
	if not guessed:
		return ""
	latest = [entry for entry in guessed if entry.get("latest", True)]
	older = [entry for entry in guessed if not entry.get("latest", True)]
	parts = [
		_(
			"On the Project Shelf, the count of {0} was shared between jobs by the default rule (oldest delivery first)."
		).format(_items_words(guessed))
	]
	if latest:
		parts.append(
			_(
				"If that is not whose they were, use Change whose on the item's row in the Bin Manager ({0})."
			).format(_items_words(latest))
		)
	if older:
		parts.append(
			_(
				"{0}: a later count of the item is already on the shelf, so Change whose cannot re-split this one."
			).format(_items_words(older))
		)
	return " ".join(parts)


def _is_lock_error(exc):
	"""Whether ``exc`` (or what caused it) is a deadlock or a lock wait timeout: the transaction is
	already gone, so swallowing it inside ``on_submit`` would let the request carry on over a
	rolled-back transaction. Those are re-raised; anything else in the default branch is logged."""
	seen = set()
	while exc is not None and id(exc) not in seen:
		seen.add(id(exc))
		for name in ("is_deadlocked", "is_timedout"):
			check = getattr(frappe.db, name, None)
			try:
				if callable(check) and check(exc):
					return True
			except Exception:
				pass
		exc = exc.__cause__ or exc.__context__
	return False


def _split_at(doc, code, shelves, chosen=None):
	"""``count_split`` for one item of a submitted count, **as of the count's own place in the
	ledger** (``project_shelf_rules.count_context``): what the shelf held and which jobs claimed it
	just before the count's posting time, not today. A Count Desk draft submitted days later, or a
	reconciliation backdated in the Desk, is judged against the shelf as it was when it was counted;
	a delivery or a take posted in between belongs after it. ``None`` when the count changed nothing
	there. ``shelves`` is every location of the shelf (v1.856.0): the whole shelf is one pool, and a
	count with rows for the item in two bays is one change."""
	context = rules.count_context(_ledger(shelves, code), _tags(shelves, code), code, doc.doctype, doc.name)
	if context is None:
		return None
	before, change, claims = context
	split = rules.count_split(before, before + change, claims, chosen)
	split["before"] = before
	return _named_split(split)


def tag_reconciliation(doc, method=None):
	"""``doc_events``: Stock Reconciliation ``on_submit`` (v1.843.0). Name the jobs of every row
	the count changed at the Project Shelf.

	One hook for every way a count reaches the shelf: the Bin Manager's count, the Count Desk
	(posted, or drafted and submitted later by a Stock Manager), the phone Inventory Scanner
	Audit's draft, and a reconciliation made by hand in the Desk. Runs after ERPNext has written
	the count's ledger rows. **Each row is judged at the count's posting time** (:func:`_split_at`),
	never against today's claims: a draft counted on Monday and submitted on Wednesday takes its
	loss from the jobs that held the item on Monday. (A Count Desk draft is posted as of when it
	was drafted; the phone audit's draft fixes no posting time, so ERPNext posts it at submit, and
	that is when it is judged.)

	* **Only a count**: ``purpose`` Stock Reconciliation. ERPNext 16.60.0's Opening Stock and
	  Adjustment Entry reconciliations can read as a count up from nothing and would hand stock to
	  a job; they are left alone.
	* **A split the person named** comes in ``doc.flags.shelf_jobs`` (``{item_code: {project:
	  qty}}``, the Bin Manager's count): it was checked before the count was posted, and is
	  checked again here; a split that no longer adds up refuses the submit, and the count with
	  it, rather than post a count whose jobs are wrong. Tags carry ``source`` Count.
	* **Otherwise the default** (``project_shelf_rules.count_split``), ``source`` Default, each row
	  under its own savepoint. A failure is rolled back to that savepoint, logged, and the count
	  still posts: the drift it leaves is reported as untagged, and a count must never be lost to
	  it. A deadlock or a lock wait timeout is re-raised: the transaction is already gone.

	``doc.flags.shelf_tagged`` gets ``[{item_code, tags, choice}]`` for the caller. When the
	default had to choose between jobs, a short message says so (an alert in the Desk), unless
	the caller says it will tell the person itself (``doc.flags.shelf_quiet``, the Count Desk).

	Posts nothing: the count's own GL entries (the difference to the stock adjustment account,
	no project) are ERPNext's and are not touched.
	"""
	if (doc.get("purpose") or rules.RECONCILIATION) != rules.RECONCILIATION:
		return
	try:
		shelves = warehouses()
		# One entry per item, at the first shelf location the count has a row for it (v1.856.0): a
		# count with rows for the item in two bays is one change to the shelf, split once.
		at = {}
		for row in doc.get("items") or []:
			code = _name(row.get("item_code"))
			if code and code not in at and rules.in_shelf(row.get("warehouse"), shelves):
				at[code] = _name(row.get("warehouse"))
	except Exception:
		return
	if not at:
		return
	# Not ``or``: a Document's flags is a frappe._dict, and an empty one is falsy.
	flags = getattr(doc, "flags", None)
	if flags is None:
		flags = frappe._dict()
	named = flags.get("shelf_jobs") or {}
	log = flags.get("shelf_log")
	report = []
	for index, (code, shelf) in enumerate(at.items()):
		chosen = named.get(code)
		if chosen is not None:
			split = _split_at(doc, code, shelves, chosen=chosen)
			if split is None:
				continue
			if split["problem"]:
				frappe.throw(_("{0} on the Project Shelf: {1}").format(code, _(split["problem"])))
			write_tags(
				doc.doctype, doc.name, code, split["tags"], rules.TAG_COUNT, stock_scan_log=log, shelf=shelf
			)
			report.append({"item_code": code, "tags": split["tags"], "choice": False})
			continue
		point = f"shelf_tag_{index}"
		frappe.db.savepoint(point)
		try:
			split = _split_at(doc, code, shelves)
			if split is None:
				continue
			write_tags(
				doc.doctype, doc.name, code, split["tags"], rules.TAG_DEFAULT, stock_scan_log=log, shelf=shelf
			)
			choice = bool(split["choice"] and split["tags"])
			report.append(
				{
					"item_code": code,
					"tags": split["tags"],
					"choice": choice,
					"latest": (not choice) or rules.last_count(_ledger(shelves, code), code) == doc.name,
				}
			)
		except Exception as exc:
			if _is_lock_error(exc):
				raise
			frappe.db.rollback(save_point=point)
			try:
				frappe.log_error(title=f"Project Shelf: could not name the jobs of {doc.name}")
			except Exception:
				pass
	flags.shelf_tagged = report
	message = _choice_message(report)
	if message and not flags.get("shelf_quiet"):
		try:
			frappe.msgprint(message, alert=True, indicator="orange")
		except Exception:
			pass


def drop_tags(doc, method=None):
	"""``doc_events``: Stock Reconciliation and Stock Entry ``on_cancel`` (v1.843.0). Delete the
	document's Project Shelf Tags.

	They would count for nothing anyway (the shelf reads only live ledger rows), but a tag is a
	Dynamic Link to its document, and frappe refuses to delete a canceled document something still
	links to (``LinkExistsError``). The deleted tags stay in Deleted Document. An amended count is
	a new document, and its submit names its jobs afresh. Never raises: a cancel must not fail on
	this."""
	point = "shelf_drop_tags"
	try:
		frappe.db.savepoint(point)
		for name in frappe.get_all(
			TAG, filters={"voucher_type": doc.doctype, "voucher_no": doc.name}, pluck="name"
		):
			frappe.delete_doc(TAG, name, ignore_permissions=True, force=True)
	except Exception as exc:
		# A deadlock or a lock wait timeout means the cancel's transaction is gone: re-raised, so the
		# person is never told "canceled" over a document that stayed submitted.
		if _is_lock_error(exc):
			raise
		try:
			frappe.db.rollback(save_point=point)
		except Exception:
			pass
		try:
			frappe.log_error(title=f"Project Shelf: could not remove the job tags of {doc.name}")
		except Exception:
			pass


def latest_count(item_code):
	"""The item's latest live count at the shelf, for "Change whose": ``{voucher_no,
	posting_date, before, change, split, current}`` or ``None``. The only count that may be
	re-split (:func:`change_whose`).

	``split`` is ``count_split`` for that count against what the shelf held just before it
	(``project_shelf_rules.count_context``, with every tag but the count's own), filled with the
	count's current split as the person would have entered it (``current``,
	``project_shelf_rules.count_shares``: a count up's refill of a short claim included, though it
	wrote no tag)."""
	shelves = warehouses()
	item_code = _name(item_code)
	if not shelves or not item_code:
		return None
	ledger = _ledger(shelves, item_code)
	last = rules.last_count(ledger, item_code)
	if not last:
		return None
	return count_on(item_code, last, ledger=ledger)


def count_on(item_code, voucher_no, ledger=None, chosen=None):
	"""One count's split at the shelf: its change, what the shelf held just before it, and
	``chosen`` checked against that (``None``: the count's current split). ``None`` when the
	count has no live row for the item there. ``warehouse`` in the answer is the shelf location the
	count was made at (v1.856.0), which its re-written tags keep."""
	shelves = warehouses()
	item_code = _name(item_code)
	voucher_no = _name(voucher_no)
	if not shelves or not item_code or not voucher_no:
		return None
	ledger = ledger if ledger is not None else _ledger(shelves, item_code)
	tags = _tags(shelves, item_code)
	context = rules.count_context(ledger, tags, item_code, rules.RECONCILIATION, voucher_no)
	if context is None:
		return None
	before, change, claims = context
	own = [
		(tag.get("project"), float(tag.get("qty") or 0))
		for tag in tags
		if tag.get("voucher_type") == rules.RECONCILIATION and tag.get("voucher_no") == voucher_no
	]
	current = rules.count_shares(before, change, claims, own)
	split = rules.count_split(before, before + change, claims, dict(current) if chosen is None else chosen)
	own_row = next((row for row in ledger if row.get("voucher_no") == voucher_no), None) or {}
	day = str(own_row.get("posting_date") or "")[:10]
	return {
		"voucher_type": rules.RECONCILIATION,
		"voucher_no": voucher_no,
		"warehouse": _name(own_row.get("warehouse")) or None,
		"posting_date": day,
		"before": before,
		"change": change,
		"current": current,
		"own": own,
		"split": _named_split(split),
	}


def _split_words(shares, change):
	"""A split in words for a note: each job's share signed like the count's change, and the part
	under no job."""
	sign = -1 if change < 0 else 1
	words = [f"{project} {sign * qty:+g}" for project, qty in sorted(shares.items()) if project]
	none = shares.get(rules.NO_JOB, 0.0)
	if none > rules.TOLERANCE:
		words.append(f"no job {sign * none:+g}")
	return ", ".join(words) or "nothing"


def change_whose(item_code, voucher_no, chosen):
	"""Replace one count's tags for one item with ``chosen`` (``{project: qty}``), checked
	against what the shelf held just before that count. Raises the sentence when it does not
	add up. Returns the new split. The caller holds the permission (the Bin Manager's count).

	**Only the item's latest count at the shelf** (:func:`latest_count`): re-splitting an older one
	would change what every later count started from, and a later count's tags could then take
	from a job more than it held. Each new tag's ``note`` says who changed it, when, and what the
	split was before; the old tags themselves stay in Deleted Document."""
	latest = latest_count(item_code)
	if latest is None or latest["voucher_no"] != _name(voucher_no):
		frappe.throw(
			_("Only the latest count of {0} on the Project Shelf can be changed{1}.").format(
				item_code, _(", which is {0}").format(latest["voucher_no"]) if latest else ""
			)
		)
	answer = count_on(item_code, voucher_no, chosen=chosen or {})
	split = answer["split"]
	if split["problem"]:
		frappe.throw(_(split["problem"]))
	from frappe.utils import now_datetime

	after = {row["project"]: row["qty"] for row in split["rows"] if row["qty"] > rules.TOLERANCE}
	if split["no_job"] > rules.TOLERANCE:
		after[rules.NO_JOB] = split["no_job"]
	note = _("Changed by {0} on {1}. Before: {2}. After: {3}.").format(
		frappe.session.user,
		now_datetime(),
		_split_words(answer["current"], answer["change"]),
		_split_words(after, answer["change"]),
	)
	for name in frappe.get_all(
		TAG,
		filters={
			"voucher_type": rules.RECONCILIATION,
			"voucher_no": answer["voucher_no"],
			"item_code": _name(item_code),
		},
		pluck="name",
	):
		frappe.delete_doc(TAG, name, ignore_permissions=True, force=True)
	write_tags(
		rules.RECONCILIATION,
		answer["voucher_no"],
		_name(item_code),
		split["tags"],
		rules.TAG_CHANGED,
		note=note,
		shelf=answer.get("warehouse"),
	)
	# On the count itself as well: a new split that refills a short claim writes no tag at all, and
	# the change must still be on record somewhere a person will look.
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Comment",
			"reference_doctype": rules.RECONCILIATION,
			"reference_name": answer["voucher_no"],
			"content": _("Project Shelf, whose this count of {0} was: {1}").format(_name(item_code), note),
		}
	).insert(ignore_permissions=True)
	return split


def settle_plan():
	"""The tags the cleanup would write now (``project_shelf_rules.settle_untagged``): every
	movement off the shelf that names no job and has no tag, with the default split. ``[]``
	when there is no shelf. Reads only. Every location of the shelf, read as one pool (v1.856.0): a
	move between two bays is not a movement off the shelf."""
	shelves = warehouses()
	if not shelves:
		return []
	return rules.settle_untagged(_ledger(shelves), _tags(shelves))
