# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bin assignments: which items a bin holds, and changing that (v1.689.0).

ER-2026-1319376 asked for a way to take an item off a bin on ``/stock-scan`` and move it to
another; ER-2026-1320545 for a Desk page to manage one bin's items. This module is the server
side both pages share. A "bin" is a leaf Warehouse (``Storage Location`` has no rows).

**An assignment is an ERPNext Putaway Rule.** One enabled rule per (item, warehouse) says the
item lives on that bin. The people using it never see the rule, its capacity or its priority:
they put an item on a bin and take it off. A Putaway Rule rather than a doctype of our own,
because it is ERPNext's own record of "this item is kept here", it carries the company, it is
already unique per pair, and a Purchase Receipt or Stock Entry with *Apply Putaway Rule*
ticked routes stock by it. Taking an item off disables its rule rather than deleting it:
ERPNext counts a disabled rule as still there (one rule per pair, disabled included), and a
receipt that routed stock by a rule keeps a Link to it, so a delete would be refused later.

Every rule this module writes has the same shape:

* **capacity** :data:`CAPACITY` in the stock unit (so ``conversion_factor`` 1 and
  ``stock_capacity`` the same number). Not a real capacity; see the constant.
* **priority** 1, **company** the warehouse's, **uom** the item's stock unit.

What the endpoints do, each idempotent on the page's ``client_ref`` and recorded on a
``Stock Scan Log`` row that Undo reads (``api.stock_scan.undo``):

* :func:`assign` -- put an item on a bin.
* :func:`unassign` -- take it off: disable its rule there **and** clear an Item Default whose
  warehouse is that bin (for the bin's company), because the listing reads both. Refused
  while stock is still recorded there: move it first. A pair with no rule at all (listed as
  undecided) is taken off by recording a *disabled* rule.
* :func:`move_to` -- push stock out of the bin being managed into another, a submitted
  Material Transfer built by the same helper as *Move here*; with ``make_home=1`` the
  assignment moves too (a rule at the destination; the source is taken off only if the move
  empties it).
* :func:`send_to_boneyard` -- send stock the bin no longer keeps to the Boneyard warehouse
  (Inventory Scanner Settings; a Material Transfer through the same helper) and take the item
  off the source bin if that empties it. Never makes a rule at the Boneyard.
* :func:`set_count` -- correct what is on hand: a submitted **Stock Reconciliation** for one
  item at one bin, never a Material Issue, so the ledger says it was a count and the stock
  value moves at the item's rate. At the Project Shelf (v1.843.0) it names the job(s) the
  change belongs to (:func:`count_plan` fills the dialog; :func:`count_whose` and
  :func:`change_whose` say it again afterwards), with Project Shelf Tags that post nothing.
* :func:`create_and_assign` (v1.693.0, the Bin Manager page) -- create a new Item through the
  store run's quick-item path (``api.stock_scan._check_quick_item`` / ``_quick_item``: the same
  checks, the same refusals, the naming guard on insert, as the user) and put it on the bin, in
  one request. Logged as an *Assign* with ``created_item``; Undo takes it off the bin again and
  the Item stays, as a store run's quick Item does.
* :func:`create_item` (v1.894.0, the Bin Manager's *New item* with no bin chosen) -- the same
  quick Item, the same checks and refusals, on no bin: its Item Default names the default
  company and no warehouse. Nothing is logged, because a Stock Scan Log row needs a warehouse;
  a resend finds the Item its first request made instead (:func:`_repeat_of`).

:func:`manager_boot` (v1.693.0) is the Bin Manager page's one read of its own: every bin with
how many items are on hand and assigned there, and what the caller may do. Everything else the
page shows comes from ``api.stock_scan`` (``get_location``, ``get_recent``, the searches).

:func:`ensure_assignment` is the plain helper underneath, also called by the guided Item flow
(``api.item_flow.save_stock``), and :func:`release_if_empty` is its other half for that flow:
the old bin is taken off when the flow moves the item and nothing is left there, as a *Move
to* that empties its source does. No logging, no ``client_ref``.

The same principles as ``api.stock_scan``, whose helpers this reuses (the reference check, the
log row, the transfer builder, the rate and the accounts): every Stock Entry and Stock
Reconciliation is inserted, submitted and canceled **as the session user**, never with
``ignore_permissions``; refusals are sentences raised before anything is written; the log row
goes in before anything else, in the same transaction.

**Permissions: one module gate, and the one exception it buys.** The owner decided on
2026-10-14 to open bin assignments to everyone who already works the inventory and can see the
items, rather than only to Stock Manager (who alone may write a Putaway Rule in stock ERPNext)
and Item Manager (who alone may write an Item on production). So the assignment records sit
behind :func:`require_manage`: one of ``stock_scan_rules.SCAN_ROLES`` **and** read on Item.
Past that gate this module writes exactly two things with ``ignore_permissions`` -- the Putaway
Rule (create, enable, disable, and deleting a disabled rule an undo made redundant) and the
``default_warehouse`` of the matching Item Default row -- and nothing else: no other field of
the Item, no other doctype, and never a stock voucher, which still posts as the user, so moving
and counting stock needs exactly the permission it needed before. It is the one exception to
"permissions are the framework's", kept that narrow on purpose, and every such write is logged
with the state before it and undoable.

The Item Default write is one child row (``frappe.db.set_value`` on ``Item Default``, the
Item's ``modified`` moved and its cache cleared -- the same thing ERPNext's own
``set_item_default`` does) rather than ``Item.save()``: a full save runs every Item validator,
including this app's naming guard, which refuses some older items outright, and a stock person
taking a part off a shelf should not be told the part's name breaks a naming rule. Moving
``modified`` makes a form someone has open on that Item refuse its next save as stale, rather
than quietly writing the old warehouse back.

Indentation is tabs (new file).
"""

import datetime
import json

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, get_datetime, now_datetime

from erpnext_enhancements.api import stock_scan as scan
from erpnext_enhancements.inventory_enhancements import job_sites
from erpnext_enhancements.inventory_enhancements import project_shelf
from erpnext_enhancements.inventory_enhancements import stock_scan_rules as rules

RULE = "Putaway Rule"

#: The capacity every rule gets, in the item's stock unit. A Putaway Rule must have a capacity
#: above 0 and at least what is already there (ERPNext's "Insufficient Capacity"), and it is
#: read in two places that bite if it is a real number:
#:
#: * a receipt or transfer with *Apply Putaway Rule* ticked fills each rule only up to its
#:   free space and splits the rest elsewhere, so a capacity equal to today's stock would send
#:   the next delivery anywhere but the bin it belongs on;
#: * ``StockController.validate_putaway_capacity`` runs on **every** Purchase Receipt, Stock
#:   Entry and Stock Reconciliation once any rule exists, ticked or not, and refuses "Over
#:   Receipt" past the free space -- and on v16 it reads ``rule.disabled`` where the field is
#:   ``disable``, so it checks disabled rules too.
#:
#: Nobody here manages bin capacity, so the number is simply one no bin will reach (the most
#: of any item in any warehouse on production was 200 on 2026-10-14).
CAPACITY = 1_000_000

#: Every rule's priority. ERPNext needs one >= 1; with *Apply Putaway Rule* ticked it fills the
#: lowest number first. All equal, because nothing here ranks one bin above another.
PRIORITY = 1

#: The two kinds of change a save records in ``Stock Scan Log.rule_changes``.
CHANGE_RULE = "rule"
CHANGE_ITEM_DEFAULT = "item_default"
#: An Item Default that a save *set* to the bin (v1.693.0): the quick Item's own row, which
#: ``api.stock_scan._quick_item`` points at the bin it is created for. Undo clears it again.
CHANGE_ITEM_DEFAULT_SET = "item_default_set"
#: Not a change: what a move or a boneyard trip did about its source bin (released, or kept
#: because stock is still there), for the result's sentence. Undo skips it.
CHANGE_SOURCE = "source"

_ITEM_FIELDS = ["name", "item_name", "stock_uom", "is_stock_item", "disabled", "has_variants"]


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


def can_manage():
	"""Whether the caller may put items on bins and take them off: the module gate (one of
	``SCAN_ROLES`` and read on Item). The pages hide the buttons without it
	(``api.stock_scan._can_manage`` puts the same answer in the boot and location payloads)."""
	return scan._can_manage()


def require_manage():
	"""Refuse, in a sentence, a caller outside the module gate. Every rule and Item Default
	write here, and every undo of one, comes after this."""
	if not can_manage():
		frappe.throw(
			_(
				"Putting items on bins and taking them off needs a stock role and permission to see items. Ask a Stock Manager."
			),
			frappe.PermissionError,
		)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def _item(item_code):
	code = cstr(item_code).strip()
	row = frappe.db.get_value("Item", code, _ITEM_FIELDS, as_dict=True) if code else None
	if not row:
		frappe.throw(_("There is no item {0}.").format(code or _("with that code")))
	return row


def _assignable(item_code, warehouse):
	"""``(item, location)`` that may be assigned, or throw ERPNext's refusals as sentences.

	Checked here rather than caught from ERPNext: "Invalid Warehouse" cannot happen because the
	rule takes the warehouse's own company, and "Duplicate" cannot because an existing rule is
	re-enabled instead of a second one made. :func:`_check_capacity` covers the third.
	"""
	item = _item(item_code)
	label = item.item_name or item.name
	if cint(item.disabled):
		frappe.throw(_("{0} is disabled, so it cannot be put on a bin.").format(label))
	if not cint(item.is_stock_item):
		frappe.throw(_("{0} is not kept in stock, so it cannot be put on a bin.").format(label))
	if cint(item.has_variants):
		frappe.throw(_("{0} is a template. Put one of its variants on the bin instead.").format(label))
	return item, _assignable_location(warehouse)


def _assignable_location(warehouse):
	"""The location an item may be put on, or throw: a usable leaf of a company, not the
	boneyard. Shared by :func:`_assignable` and :func:`create_and_assign`, which has to know
	before it creates the Item."""
	name = cstr(warehouse).strip()
	location = scan._warehouse(name)
	problem = scan._location_problem(location, name)
	if problem:
		frappe.throw(problem)
	if not location.company:
		frappe.throw(_("{0} belongs to no company, so nothing can be put on it.").format(name))
	_refuse_boneyard(location)
	# Nor to a job's site (v1.801.0): stock is sent there and used there, never kept there.
	job_sites.refuse_as_bin(location)
	# Nor to the Project Shelf (v1.817.0), any of its locations (v1.856.0: the bays under a ticked
	# group): parts wait there for their job and leave.
	project_shelf.refuse_as_bin(location)
	return location


def _refuse_boneyard(location):
	"""Nothing is ever assigned to the boneyard: stock there lists because it is on hand, and
	drops off when it is gone. Shared by :func:`_assignable` and *make it the item's home*."""
	if location.name == cstr(scan.get_settings().get("boneyard_warehouse")).strip():
		frappe.throw(
			_("{0} is the boneyard. Nothing is put on it; send stock there with Send to boneyard.").format(
				location.warehouse_name or location.name
			)
		)


def _rule_for(item_code, warehouse):
	"""The pair's Putaway Rule, enabled first, or ``None``. ERPNext allows one per pair whether
	it is disabled or not, so this is the rule to re-enable rather than a reason to make one."""
	rows = frappe.get_all(
		RULE,
		filters={"item_code": item_code, "warehouse": warehouse},
		fields=["name", "disable"],
		order_by="disable asc, creation asc",
		limit=1,
	)
	return rows[0] if rows else None


def _enabled_rules(item_code, warehouse):
	return frappe.get_all(
		RULE,
		filters={"item_code": item_code, "warehouse": warehouse, "disable": 0},
		pluck="name",
		order_by="creation asc",
	)


def _balance(item_code, warehouse):
	"""What is on hand: the Bin's ``actual_qty`` (ERPNext's capacity check reads the ledger
	balance as of today, which is the same number unless a voucher is dated in the future)."""
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))


def _check_capacity(item, location, adding=0.0):
	"""ERPNext's "Insufficient Capacity", said first: never in practice (see :data:`CAPACITY`)."""
	if _balance(item.name, location.name) + flt(adding) > CAPACITY:
		frappe.throw(
			_(
				"{0} has more of {1} than a bin assignment allows. Ask a Stock Manager to look at the count."
			).format(location.warehouse_name or location.name, item.item_name or item.name)
		)


def _defaults_at(item_code, warehouse, company):
	"""The Item Default rows that make ``warehouse`` this item's default for ``company``."""
	rows = frappe.db.sql(
		"""
		select name from `tabItem Default`
		where parent = %(item)s and parenttype = 'Item' and parentfield = 'item_defaults'
			and default_warehouse = %(warehouse)s and company = %(company)s
		order by idx
		""",
		{"item": item_code, "warehouse": warehouse, "company": company},
	)
	return [row[0] for row in rows]


# ---------------------------------------------------------------------------
# Writes (each returns the change it made, for Undo)
# ---------------------------------------------------------------------------


def _set_capacity(rule, stock_uom):
	"""Give a rule :data:`CAPACITY` in the stock unit.

	``stock_capacity`` is set here because ERPNext's ``validate`` checks it *before* it computes
	it (``validate_capacity`` runs ahead of ``set_stock_capacity``), so a new rule left to
	ERPNext reads 0 and is refused "Insufficient Capacity" wherever there is stock."""
	rule.uom = stock_uom
	rule.conversion_factor = 1
	rule.capacity = CAPACITY
	rule.stock_capacity = CAPACITY


def _save_rule(rule, stock_uom, balance):
	"""Save an existing rule, past the module gate (``ignore_permissions``; see the module
	docstring). A rule made by hand in the Desk with a real capacity below what is now on hand
	would be refused on any save, a disable included, so it is given :data:`CAPACITY` first."""
	if flt(rule.stock_capacity) < flt(balance):
		_set_capacity(rule, stock_uom)
	rule.save(ignore_permissions=True)


def _ensure(item, location):
	"""Make the pair assigned. ``(rule name, change)``; the change is ``None`` when it already was."""
	existing = _rule_for(item.name, location.name)
	if existing and not cint(existing.disable):
		return existing.name, None
	balance = _balance(item.name, location.name)
	if existing:
		require_manage()
		rule = frappe.get_doc(RULE, existing.name)
		rule.disable = 0
		_save_rule(rule, item.stock_uom, balance)
		return rule.name, _rule_change(rule.name, location, created=0, disable=1)
	name = _new_rule(item, location, disable=0)
	return name, _rule_change(name, location)


def _rule_change(name, location, created=1, disable=None, created_disabled=0):
	change = {"kind": CHANGE_RULE, "rule": name, "created": created, "disable": disable}
	change["warehouse"] = location.name
	if created_disabled:
		change["created_disabled"] = 1
	return change


def _new_rule(item, location, disable):
	"""Insert the pair's rule (:data:`CAPACITY`, :data:`PRIORITY`), past the module gate."""
	require_manage()
	rule = frappe.new_doc(RULE)
	rule.item_code = item.name
	rule.warehouse = location.name
	rule.company = location.company
	rule.priority = PRIORITY
	rule.disable = disable
	_set_capacity(rule, item.stock_uom)
	rule.insert(ignore_permissions=True)
	return rule.name


def _disable_rules(item, location):
	"""Disable the pair's enabled rules (one, unless a duplicate slipped past ERPNext)."""
	changes = []
	names = _enabled_rules(item.name, location.name)
	if not names:
		return changes
	require_manage()
	balance = _balance(item.name, location.name)
	for name in names:
		rule = frappe.get_doc(RULE, name)
		rule.disable = 1
		_save_rule(rule, item.stock_uom, balance)
		changes.append(_rule_change(name, location, created=0, disable=0))
	return changes


def _undecided(item_code, warehouse):
	"""Whether the pair lists only because nobody has decided on it yet: a Bin row and no
	Putaway Rule at all (``api.stock_scan._items_at``'s fifth clause)."""
	return bool(
		frappe.db.exists("Bin", {"item_code": item_code, "warehouse": warehouse})
		and not _rule_for(item_code, warehouse)
	)


def _release(item, location, defaults):
	"""Take the item off ``location``: what *unassign* does, and the source side of a move that
	empties it. Disables the enabled rule; where the pair has **no rule at all** (stock first
	put there after v1.689.0, listed as undecided), records the decision as a new **disabled**
	rule, because without one an emptied Bin row keeps listing; and clears ``defaults``."""
	changes = _disable_rules(item, location)
	if not changes and not _rule_for(item.name, location.name):
		name = _new_rule(item, location, disable=1)
		changes.append(_rule_change(name, location, created=1, created_disabled=1))
	return changes + _clear_defaults(item.name, defaults, location.name)


def _source_note(location, left, released):
	"""The marker a move records about its source in ``rule_changes`` (Undo skips it): whether
	the source was released, or kept because stock is still there, and how much."""
	return {"kind": CHANGE_SOURCE, "warehouse": location.name, "released": int(released), "left": left}


def _touch_item(item_code):
	"""Move the Item's ``modified`` and drop its cached copy after a child-row write."""
	frappe.db.set_value(
		"Item",
		item_code,
		{"modified": now_datetime(), "modified_by": frappe.session.user},
		update_modified=False,
	)
	frappe.clear_document_cache("Item", item_code)


def _clear_defaults(item_code, rows, warehouse):
	"""Clear ``default_warehouse`` on these Item Default rows, and only that field: the row's
	other defaults (supplier, price list, accounts) stay. See the module docstring for why this
	is a row write rather than ``Item.save()``."""
	changes = []
	for name in rows:
		frappe.db.set_value("Item Default", name, "default_warehouse", None, update_modified=False)
		changes.append({"kind": CHANGE_ITEM_DEFAULT, "row": name, "item": item_code, "warehouse": warehouse})
	if changes:
		_touch_item(item_code)
	return changes


def _dump(changes):
	return json.dumps([change for change in changes if change], sort_keys=True)


def parse_changes(value):
	"""``Stock Scan Log.rule_changes`` as a list (empty when the save changed none).

	Written only by this module. If it cannot be read, Undo refuses rather than marking the
	save undone with its bin changes still in place."""
	if value in (None, ""):
		return []
	try:
		changes = json.loads(value) if isinstance(value, str) else value
	except ValueError:
		changes = None
	if not isinstance(changes, list) or not all(isinstance(c, dict) for c in changes):
		frappe.throw(
			_(
				"This save's record of its bin changes cannot be read, so it cannot be undone here. Ask a Stock Manager."
			)
		)
	return changes


def restore(changes):
	"""Put back what a save changed, newest change first, past the module gate (the caller,
	``api.stock_scan.undo``, has run :func:`require_manage`; the writes are the module's two).

	* A rule the save **created** is disabled, not deleted: disabled is how every reader here
	  and in ERPNext treats "no assignment", and a delete would be refused once a receipt has
	  routed stock by the rule.
	* A rule the save created **disabled** (:func:`_release` on a pair nobody had decided on) is
	  deleted while it is still disabled: the pair had no rule, and only
	  with none does an emptied Bin row list again as undecided. Nothing can link to it, because
	  ERPNext routes stock only by enabled rules. If someone has enabled it since, it stays.
	* A rule the save enabled or disabled gets its previous ``disable`` back.
	* An Item Default the save cleared gets its warehouse back, but only while it is still
	  blank: if somebody has since given the item another default warehouse, theirs stands.
	* An Item Default the save **set** to the bin (:func:`create_and_assign`'s new Item) is
	  cleared again, but only while it still names that bin: the same "theirs stands" rule.

	A rule deleted in the Desk since is skipped, and so is the ``source`` marker. Called by
	``api.stock_scan.undo`` after :func:`require_manage` and after any voucher is canceled, in
	the same transaction.
	"""
	touched = set()
	for change in reversed(changes):
		if change.get("kind") == CHANGE_RULE:
			name = change.get("rule")
			if not name or not frappe.db.exists(RULE, name):
				continue
			rule = frappe.get_doc(RULE, name)
			require_manage()
			if cint(change.get("created_disabled")):
				if cint(rule.disable):
					frappe.delete_doc(RULE, name, ignore_permissions=True)
				continue
			target = 1 if cint(change.get("created")) else cint(change.get("disable"))
			if cint(rule.disable) != target:
				rule.disable = target
				stock_uom = frappe.db.get_value("Item", rule.item_code, "stock_uom")
				_save_rule(rule, stock_uom, _balance(rule.item_code, rule.warehouse))
		elif change.get("kind") == CHANGE_ITEM_DEFAULT:
			row = frappe.db.get_value(
				"Item Default", change.get("row"), ["parent", "default_warehouse"], as_dict=True
			)
			if not row or row.parent != change.get("item") or row.default_warehouse:
				continue
			require_manage()
			frappe.db.set_value(
				"Item Default",
				change.get("row"),
				"default_warehouse",
				change.get("warehouse"),
				update_modified=False,
			)
			touched.add(row.parent)
		elif change.get("kind") == CHANGE_ITEM_DEFAULT_SET:
			row = frappe.db.get_value(
				"Item Default", change.get("row"), ["parent", "default_warehouse"], as_dict=True
			)
			if (
				not row
				or row.parent != change.get("item")
				or row.default_warehouse != change.get("warehouse")
			):
				continue
			require_manage()
			frappe.db.set_value(
				"Item Default", change.get("row"), "default_warehouse", None, update_modified=False
			)
			touched.add(row.parent)
	for item_code in touched:
		_touch_item(item_code)


# ---------------------------------------------------------------------------
# The plain helper
# ---------------------------------------------------------------------------


def ensure_assignment(item_code, warehouse):
	"""Put ``item_code`` on the bin ``warehouse``; return the Putaway Rule's name.

	Idempotent: the existing enabled rule is returned as it is, a disabled one is re-enabled,
	and otherwise one is created (:data:`CAPACITY`, :data:`PRIORITY`, the stock unit, the
	warehouse's company). Passes the module gate (:func:`require_manage`: a stock role and read
	on Item) only when it changes something -- an existing enabled rule comes back to anyone --
	and then writes the rule past ERPNext's own Putaway Rule permission, as every assignment
	here does (module docstring). Refuses in a sentence -- an unknown, disabled,
	non-stock or template item, a group, disabled or transit warehouse, a caller who may not --
	before writing. Writes no log row and takes no ``client_ref``: it is a building block for
	callers that keep their own record (the guided Item flow, ``api.item_flow.save_stock``).
	Keep this signature stable; that flow calls it.
	"""
	item, location = _assignable(item_code, warehouse)
	existing = _rule_for(item.name, location.name)
	if not (existing and not cint(existing.disable)):
		_check_capacity(item, location)
	name, _change = _ensure(item, location)
	return name


def release_if_empty(item_code, warehouse):
	"""Take ``item_code`` off the bin ``warehouse`` if nothing of it is on hand there (v1.692.1).

	What *Move to* with ``make_home`` does to its source (:func:`_plan_source`, :func:`_release`),
	for a caller that moved the item's home some other way: the guided Item flow when its bin
	changes (``api.item_flow.save_stock``). Returns what is still on hand there:
	``0.0`` when the item was taken off; more when that stock keeps the bin's claim on it (the
	rule that refuses *unassign* with stock on hand); ``None`` when nothing claims the pair (no
	enabled rule, and not listed as undecided), so there was nothing to take off. Passes the
	module gate only when it changes something. Like :func:`ensure_assignment`, writes no log
	row and takes no ``client_ref``. Keep this signature stable; that flow calls it.
	"""
	item = _item(item_code)
	location = scan._warehouse(warehouse)
	if not location:
		return None
	if not _enabled_rules(item.name, location.name) and not _undecided(item.name, location.name):
		return None
	left = _balance(item.name, location.name)
	if left > rules.TOLERANCE:
		return left
	_release(item, location, _defaults_at(item.name, location.name, location.company))
	return 0.0


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def assign(item_code, warehouse, client_ref):
	"""Put an item on a bin."""
	scan._check_access()
	ref = scan._client_ref(client_ref)
	done = scan._already_saved(ref)
	if done:
		return done

	item, location = _assignable(item_code, warehouse)
	require_manage()
	if _enabled_rules(item.name, location.name):
		frappe.throw(
			_("{0} is already on {1}.").format(
				item.item_name or item.name, location.warehouse_name or location.name
			)
		)
	_check_capacity(item, location)

	log = scan._begin_log(ref, rules.ACTION_ASSIGN, item, 0, location)
	rule, change = _ensure(item, location)
	scan._finish_log(log, None, None, putaway_rule=rule, rule_changes=_dump([change]))
	return scan._result(log.name)


@frappe.whitelist(methods=["POST"])
def unassign(item_code, warehouse, client_ref):
	"""Take an item off a bin: disable its rule there and clear an Item Default pointing at it.

	Refused while stock is still recorded there (``stock_scan_rules.unassign_refusal``): the
	page offers Move first. An item still **on order** to the bin is taken off, and the result
	says it stays listed until that order is received or closed (``api.stock_scan._items_at``).
	A disabled or non-stock item may still be taken off. An item listed only because it has a
	Bin row there and no rule at all is taken off by recording a **disabled** rule
	(:func:`_release`).
	"""
	scan._check_access()
	ref = scan._client_ref(client_ref)
	done = scan._already_saved(ref)
	if done:
		return done

	item = _item(item_code)
	location = scan._location(warehouse)
	require_manage()
	label, where = item.item_name or item.name, location.warehouse_name or location.name
	on_hand, _reserved = scan._bin(item.name, location.name)
	problem = rules.unassign_refusal(on_hand, item.stock_uom, label, where)
	if problem:
		frappe.throw(problem)
	assigned = _enabled_rules(item.name, location.name)
	defaults = _defaults_at(item.name, location.name, location.company)
	if not assigned and not defaults and not _undecided(item.name, location.name):
		frappe.throw(_("{0} is not on {1}.").format(label, where))

	log = scan._begin_log(ref, rules.ACTION_UNASSIGN, item, 0, location)
	changes = _release(item, location, defaults)
	scan._finish_log(log, None, None, putaway_rule=_first_rule(changes), rule_changes=_dump(changes))
	return scan._result(log.name)


def _first_rule(changes):
	return next((c["rule"] for c in changes if c and c.get("kind") == CHANGE_RULE), None)


def _plan_source(item, source, qty):
	"""``(release, left, defaults)`` for a move out of ``source``, decided before anything is
	posted: the source is released (its rule disabled, its Item Default cleared) only when the
	move empties it. Stock left behind keeps the bin's claim on it -- the same rule that refuses
	*unassign* with stock on hand."""
	left = max(_balance(item.name, source.name) - flt(qty), 0.0)
	release = left <= rules.TOLERANCE
	defaults = _defaults_at(item.name, source.name, source.company) if release else []
	return release, (0.0 if release else left), defaults


@frappe.whitelist(methods=["POST"])
def move_to(item_code, from_warehouse, to_warehouse, qty, client_ref, make_home=0, project=None):
	"""Push stock out of the bin being managed (``from_warehouse``) into another bin: a submitted
	Material Transfer, the same voucher *Move here* posts (``api.stock_scan._transfer_entry``).

	``make_home=1`` also moves the assignment: the item is put on ``to_warehouse`` and, **when
	the move empties** ``from_warehouse``, taken off it (:func:`_release`: its rule disabled, an
	Item Default pointing at it cleared). A partial move keeps the source assigned and says so
	(``log.source_kept`` and the message). The boneyard is refused as a home before anything is
	posted. Off by default; the pages tick it when the whole quantity moves.

	**To or from a job's site** (v1.801.0, ``job_sites``) this is the same transfer, and it
	carries that job: on the stock entry, so both ledger rows name the Project, and on the log
	row. A site is refused as a home exactly as the boneyard is. The page reaches a site through
	``api.stock_scan.job_site``, which opens the job's site warehouse the first time.

	**To or from the Project Shelf** (v1.817.0) the transfer always carries a job
	(``api.stock_scan._transfer_project``): ``project`` is the job the stock was bought for when
	it is released to a bin, or the job it is set aside for when it goes onto the shelf. Left
	out on a move off the shelf, the one job that holds the item there is used; with several or
	none, the move is refused and says to name one. The shelf is refused as a home too.
	"""
	scan._check_access()
	ref = scan._client_ref(client_ref)
	done = scan._already_saved(ref)
	if done:
		return done

	location = scan._location(from_warehouse)
	destination = scan._location(to_warehouse)
	item = scan._stock_item(item_code)
	qty = scan._checked_qty(qty, item)
	source = scan._transfer_source(location.name, destination, item, qty)
	home = bool(cint(make_home))
	release, left, defaults = False, 0.0, []
	if home:
		_refuse_boneyard(destination)
		job_sites.refuse_as_bin(destination)
		project_shelf.refuse_as_bin(destination)
		require_manage()
		_check_capacity(item, destination, adding=qty)
		release, left, defaults = _plan_source(item, source, qty)
	job = scan._transfer_project(source, destination, item, project)
	scan._require("Stock Entry", "create", "submit")

	log = scan._begin_log(
		ref,
		rules.ACTION_MOVE_TO,
		item,
		qty,
		destination,
		from_warehouse=source.name,
		project=job,
	)
	se = scan._transfer_entry(rules.ACTION_MOVE_TO, item, qty, source, destination, project=job)
	scan._post(se)
	rule, changes = None, []
	if home:
		rule, change = _ensure(item, destination)
		changes = [change, *(_release(item, source, defaults) if release else [])]
		changes.append(_source_note(source, left, release))
	scan._finish_log(
		log, "Stock Entry", se.name, putaway_rule=rule, rule_changes=_dump(changes) if home else None
	)
	return scan._result(log.name)


def _boneyard_for(source):
	"""The Boneyard warehouse for stock leaving ``source``, or throw a sentence.

	Read from Inventory Scanner Settings (``boneyard_warehouse``, through ``get_settings``),
	which ``patches/add_boneyard_warehouse`` fills with the ``Boneyard`` warehouse it creates.
	It must be a usable location (a leaf, enabled, not transit), of ``source``'s company, and
	not ``source`` itself. Blank or disabled is a Stock Manager's to fix, so the sentence says so.
	"""
	name = cstr(scan.get_settings().get("boneyard_warehouse")).strip()
	row = scan._warehouse(name) if name else None
	if not row or cint(row.disabled):
		frappe.throw(
			_(
				"There is no boneyard to send stock to. A Stock Manager has to set the Boneyard Warehouse in Inventory Scanner Settings."
			)
		)
	problem = scan._location_problem(row, name)
	if problem:
		frappe.throw(
			_(
				"The boneyard in Inventory Scanner Settings cannot take stock: {0} Ask a Stock Manager."
			).format(problem)
		)
	if row.company != source.company:
		frappe.throw(
			_("The boneyard {0} belongs to {1}, not {2}. Ask a Stock Manager.").format(
				row.warehouse_name or row.name, row.company, source.company
			)
		)
	if row.name == source.name:
		frappe.throw(_("This is the boneyard already."))
	return row


@frappe.whitelist(methods=["POST"])
def send_to_boneyard(item_code, from_warehouse, qty, client_ref, project=None):
	"""Send stock a bin no longer keeps to the boneyard, and take the item off that bin.

	A submitted Material Transfer of ``qty`` from ``from_warehouse`` into the Boneyard set in
	Inventory Scanner Settings (:func:`_boneyard_for`), built by the same helper as *Move To*
	and *Move here*. When that empties the source bin, the item is taken off it as
	:func:`unassign` would (:func:`_release`); when stock is left there, the source keeps it and
	the result says so (``log.source_kept``). **No rule is ever made at the Boneyard**: stock
	there lists because it is on hand, and drops off when it is gone. Undo cancels the transfer
	and restores exactly what was changed (``api.stock_scan.undo``).

	Needs the module gate (it is an assignment action) as well as Stock Entry create and submit
	(the transfer posts as the user), whether or not the item had a rule at the source.

	From the Project Shelf (v1.817.0) the trip carries the job the stock was bought for
	(``project``, or the one job that holds the item there), as every move off the shelf does.
	"""
	scan._check_access()
	ref = scan._client_ref(client_ref)
	done = scan._already_saved(ref)
	if done:
		return done

	location = scan._location(from_warehouse)
	item = scan._stock_item(item_code)
	qty = scan._checked_qty(qty, item)
	boneyard = _boneyard_for(location)
	source = scan._transfer_source(location.name, boneyard, item, qty)
	require_manage()
	release, left, defaults = _plan_source(item, source, qty)
	job = scan._transfer_project(source, boneyard, item, project)
	scan._require("Stock Entry", "create", "submit")

	log = scan._begin_log(
		ref,
		rules.ACTION_BONEYARD,
		item,
		qty,
		boneyard,
		from_warehouse=source.name,
		project=job,
	)
	se = scan._transfer_entry(rules.ACTION_BONEYARD, item, qty, source, boneyard, project=job)
	scan._post(se)
	changes = _release(item, source, defaults) if release else []
	changes.append(_source_note(source, left, release))
	scan._finish_log(
		log,
		"Stock Entry",
		se.name,
		putaway_rule=_first_rule(changes),
		rule_changes=_dump(changes),
	)
	return scan._result(log.name)


def _require_count():
	if not (
		frappe.has_permission("Stock Reconciliation", "create")
		and frappe.has_permission("Stock Reconciliation", "submit")
	):
		frappe.throw(
			_(
				"Correcting a count posts a Stock Reconciliation, which needs the Stock Manager role. Ask a Stock Manager."
			),
			frappe.PermissionError,
		)


def _reconciliation(item, qty, rate, location):
	"""The unsaved Stock Reconciliation setting ``item`` at ``location`` to ``qty``.

	* ``expense_account`` from the one resolver every stock voucher here uses
	  (``stock_accounts.difference_account``): ERPNext's own default is the Company's Stock
	  Adjustment Account, which production does not have, and ``validate_expense_account``
	  refuses a reconciliation without one.
	* ``valuation_rate`` only when the bin is empty now (``rate``): from zero there is no
	  current rate for ERPNext to keep, and its own fallback is a buying price or the Item's
	  Valuation Rate, or zero. Otherwise it is left blank, which ERPNext reads as "keep the
	  current rate", so a recount changes the quantity and not the value of each unit.
	"""
	settings = scan.get_settings()
	sr = frappe.new_doc("Stock Reconciliation")
	sr.purpose = "Stock Reconciliation"
	sr.company = location.company
	sr.expense_account = scan._difference_account(location.company, item.name)
	cost_center = scan._cost_center(settings.get("scan_cost_center"), location.company)
	if cost_center:
		sr.cost_center = cost_center
	row = {"item_code": item.name, "warehouse": location.name, "qty": qty}
	if rate:
		row["valuation_rate"] = rate
	sr.append("items", row)
	return sr


@frappe.whitelist(methods=["POST"])
def set_count(item_code, warehouse, qty, client_ref, rate=None, jobs=None):
	"""Correct what is on hand at a bin to ``qty`` (zero allowed): a submitted Stock
	Reconciliation for one item at one warehouse.

	Not a Material Issue: a count is not parts used, it must not charge a job or read as
	consumption, and it has to be able to go *up* as well as down. Refused in a sentence when
	it matches what the system already shows, when it is below what is reserved there, and when
	the bin is empty and the item has no cost on record (``api.stock_scan._receipt_rate``).

	**At the Project Shelf the count names its jobs** (v1.843.0). ``jobs`` is the person's split
	of the change, ``{project: qty}`` of positive amounts with ``""`` for the part that is no
	job's (the page's count dialog, filled from :func:`count_plan`). It is checked before
	anything is written (``project_shelf_rules.count_split``: the shares add up to the change,
	and a count down takes from a job no more than it holds; a job named must exist) and handed
	to the Stock Reconciliation's submit hook (``project_shelf.tag_reconciliation``), which
	writes the Project Shelf Tags. Without ``jobs`` (a tab open across the deploy) the hook's
	default split applies. The tags post nothing: the count's difference still goes to the stock
	adjustment account with no project. A job named alone is also the log row's ``project``.
	"""
	scan._check_access()
	ref = scan._client_ref(client_ref)
	done = scan._already_saved(ref)
	if done:
		return done

	location = scan._location(warehouse)
	item = scan._stock_item(item_code)
	count, problem = rules.check_count(
		qty, whole_number=scan._whole_number(item.stock_uom), uom=item.stock_uom
	)
	if problem:
		frappe.throw(problem)
	on_hand, reserved = scan._bin(item.name, location.name)
	problem = rules.check_recount(
		count, on_hand, reserved, item.stock_uom, location.warehouse_name or location.name
	)
	if problem:
		frappe.throw(problem)
	_require_count()
	split = _shelf_split(item, location, on_hand, count, jobs)
	typed_cost = False
	cost = None
	if on_hand <= rules.TOLERANCE and count > rules.TOLERANCE:
		# From an empty bin there is no rate for ERPNext to keep. One on record is used; with none the
		# page is asked for a unit cost (TASK-2026-02914), after the permission above so a person who
		# cannot post the count is not asked for a price.
		cost, prompt, typed_cost = scan._receipt_cost(item, location, rate, count)
		if prompt:
			return prompt
	rate = cost

	named = [project for project, _qty in (split or {}).get("tags") or ()]
	log = scan._begin_log(
		ref,
		rules.ACTION_COUNT,
		item,
		count,
		location,
		qty_before=on_hand,
		rate=rate if typed_cost else None,
		project=named[0] if len(named) == 1 else None,
	)
	sr = _reconciliation(item, count, rate, location)
	if split is not None:
		# Read by project_shelf.tag_reconciliation when the submit below fires it.
		sr.flags.shelf_jobs = {item.name: split["chosen"]}
	if project_shelf.is_shelf(location.name):
		sr.flags.shelf_log = log.name
	scan._post(sr)
	scan._finish_log(log, "Stock Reconciliation", sr.name)
	return scan._result(log.name)


def _shelf_split(item, location, on_hand, count, jobs):
	"""The person's split of a count at the Project Shelf, checked: ``{"chosen", "tags"}``, or
	``None`` when the count is not at the shelf or names no split (the submit hook's default
	then applies). Raises the sentence when the split cannot be posted, before anything is
	written (v1.843.0)."""
	if not project_shelf.is_shelf(location.name):
		return None
	chosen = project_shelf.rules.chosen_split(jobs)
	if chosen is None:
		return None
	_check_jobs(chosen)
	plan = project_shelf.count_plan(item.name, count, chosen=chosen, before=on_hand, location=location.name)
	if plan is None:
		return None
	if plan["problem"]:
		frappe.throw(_(plan["problem"]))
	return {"chosen": chosen, "tags": plan["tags"]}


def _check_jobs(chosen):
	"""Every job a split gives a share to must exist."""
	for project, qty in (chosen or {}).items():
		if project and qty > rules.TOLERANCE and not frappe.db.exists("Project", project):
			frappe.throw(_("There is no job {0}.").format(project))


def _plan_out(plan):
	"""A ``count_split`` answer as the page reads it."""
	return {
		"before": plan.get("before"),
		"change": plan.get("change"),
		"unclaimed": plan.get("unclaimed"),
		"no_job": plan.get("no_job"),
		"choice": bool(plan.get("choice")),
		"rows": [
			{
				"project": row["project"],
				"project_name": row.get("project_name") or row["project"],
				"holds": row["holds"],
				"short": row["short"],
				"qty": row["qty"],
			}
			for row in plan.get("rows") or ()
		],
	}


@frappe.whitelist(methods=["GET"])
def count_plan(item_code, warehouse, qty):
	"""Who a count of one item at the Project Shelf would belong to (v1.843.0): the jobs that
	hold it there, what each holds, and the default share of the change for each
	(``project_shelf.count_plan``). The count dialog shows it and lets the person change it.

	Answers ``{"shelf": False}`` anywhere but the shelf, and for a quantity that is not a
	number. Role-checked like every read here. GET, reads only."""
	scan._check_access()
	location = scan._location(warehouse)
	if not project_shelf.is_shelf(location.name):
		return {"shelf": False}
	item = scan._stock_item(item_code)
	try:
		counted = float(qty)
	except (TypeError, ValueError):
		return {"shelf": False}
	on_hand, _reserved = scan._bin(item.name, location.name)
	plan = project_shelf.count_plan(item.name, counted, before=on_hand, location=location.name) or {}
	return {"shelf": True, "item_code": item.name, "stock_uom": item.stock_uom, **_plan_out(plan)}


@frappe.whitelist(methods=["GET"])
def count_whose(item_code):
	"""The item's latest count at the Project Shelf and whose its change was (v1.843.0), for the
	Bin Manager's *Change whose*: ``{"count": None}`` when it has none, else ``{"count":
	{voucher_no, posting_date, before, change, rows, no_job, unclaimed}}`` with each job's
	current share (``project_shelf.latest_count``). GET, reads only."""
	scan._check_access()
	item = scan._stock_item(item_code)
	answer = project_shelf.latest_count(item.name)
	if not answer:
		return {"count": None, "stock_uom": item.stock_uom}
	return {
		"stock_uom": item.stock_uom,
		"count": {
			"voucher_no": answer["voucher_no"],
			"posting_date": answer["posting_date"],
			**_plan_out(answer["split"]),
			"before": answer["before"],
			"change": answer["change"],
		},
	}


@frappe.whitelist(methods=["POST"])
def change_whose(item_code, voucher_no, jobs):
	"""Say again whose one count's change at the Project Shelf was (v1.843.0): the count's
	Project Shelf Tags for the item are replaced by ``jobs`` (``{project: qty}``, ``""`` for no
	job), checked against what the shelf held just before that count. Changes no stock and no
	GL: only whose the units were.

	Needs what a count needs (Stock Reconciliation create and submit, :func:`_require_count`):
	the person who may post the count may say whose it was. Replacing is its own repeat, so a
	retry after a dropped reply writes the same tags again."""
	scan._check_access()
	_require_count()
	item = scan._stock_item(item_code)
	chosen = project_shelf.rules.chosen_split(jobs) or {}
	_check_jobs(chosen)
	split = project_shelf.change_whose(item.name, voucher_no, chosen)
	return {
		"message": _("Saved whose the count of {0} was.").format(item.item_name or item.name),
		**_plan_out(split),
	}


@frappe.whitelist(methods=["POST"])
def create_and_assign(warehouse, client_ref, item_code=None, item_name=None, item_group=None, stock_uom=None):
	"""Create a new Item and put it on the bin ``warehouse``, in one request (v1.693.0, the Bin
	Manager page's *New item*).

	The Item is made by the store run's quick-item path, unchanged: ``_quick_item_spec`` reads
	the four fields, ``_check_quick_item`` refuses what an insert would (a missing or overlong
	code or name, a group or unit not offered, a code already in ERPNext, no Item create), and
	``_quick_item`` inserts it **as the user**, with no ``ignore_permissions`` and no way past
	the naming guard, as a stock item whose Item Default for the bin's company is this bin.
	Then the bin gets its Putaway Rule (:func:`_ensure`), past the module gate like every
	assignment. All of it is one transaction: a refusal anywhere leaves no Item behind.

	Every refusal about the bin comes first (a group, transit or disabled location, the
	boneyard, a bin of no company), then the gate, then the Item's own. The log row is an
	*Assign* with ``created_item`` and ``needs_review`` set, so the new Item lands in the same
	weekly review a store run's does (Inventory Scanner Settings, "New Items From Store Runs";
	without ``needs_review`` the row could never be ticked reviewed and would sit there for
	good). It is written after the Item exists, because its ``item_code`` is a Link; a retry with
	the same ``client_ref`` still finds this save first (``_already_saved``).

	Undo (``api.stock_scan.undo``) restores what ``rule_changes`` records: the rule it made is
	disabled and the Item Default it set is cleared while it still names this bin. **The Item
	stays**, exactly as a store run's quick Item does, and the undo says so.
	"""
	scan._check_access()
	ref = scan._client_ref(client_ref)
	done = scan._already_saved(ref)
	if done:
		return done

	location = _assignable_location(warehouse)
	require_manage()
	spec = scan._quick_item_spec(
		{"item_code": item_code, "item_name": item_name, "item_group": item_group, "stock_uom": stock_uom}
	)
	scan._check_quick_item(spec)

	try:
		created = scan._quick_item(spec, location)
	except frappe.DuplicateEntryError:
		# A retry with this client_ref sent while the first attempt is still mid-request: its Item
		# insert waited on the first one's primary key and lost. That attempt is about to commit, so
		# this is the same answer _begin_log gives a duplicate log row (HTTP 409): the page keeps the
		# SAME reference, and the next tap gets the first save back from _already_saved.
		frappe.throw(
			_("This save is still being recorded. Wait a moment, then try again."),
			frappe.DuplicateEntryError,
		)
	item = _item(created.name)
	log = scan._begin_log(ref, rules.ACTION_ASSIGN, item, 0, location, created_item=1, needs_review=1)
	rule, change = _ensure(item, location)
	changes = [change] + [
		{"kind": CHANGE_ITEM_DEFAULT_SET, "row": row, "item": item.name, "warehouse": location.name}
		for row in _defaults_at(item.name, location.name, location.company)
	]
	scan._finish_log(log, None, None, putaway_rule=rule, rule_changes=_dump(changes))
	return scan._result(log.name)


#: How long a resend of :func:`create_item` finds the Item its first request made: a reply lost on the
#: way back, then the same Save tapped again. Past it, the code is just a code already in ERPNext.
CREATE_REPEAT_MINUTES = 10


def _require_item_create():
	"""Refuse, in a sentence, a caller who may not create an Item. Asked first, before anything is
	read about the item: ``_check_quick_item`` asks it too, but only after it has said whether the code
	already exists, and the Item's own insert asks it again as the user."""
	if not frappe.has_permission("Item", "create"):
		frappe.throw(
			_("Creating an item needs the Item Manager role. Ask a Stock Manager or a System Manager."),
			frappe.PermissionError,
		)


def _no_bin():
	"""``_quick_item``'s location for an Item made on no bin: the default company, no warehouse.

	``_quick_item`` adds the Item Default row ``{company, default_warehouse}`` either way. With no
	warehouse here its ``default_warehouse`` is blank, which is the point: without the row ERPNext
	copies the Item Group's defaults or the Company's default warehouse (the Project Shelf since
	v1.817.0) into the new Item, and it would be on record as kept in a place it has never been.
	The company is ERPNext's own default (``erpnext.get_default_company``: the user's default, else
	Global Defaults), never a copy of that rule."""
	from erpnext import get_default_company

	company = get_default_company()
	if not company:
		frappe.throw(_("No default company is set, so the item cannot be created. Ask a System Manager."))
	return frappe._dict(name=None, company=company)


def _repeat_of(spec):
	"""The Item a resend's first request already made, or ``None``.

	:func:`create_item` writes no log row (a Stock Scan Log needs a warehouse), so the Item itself is
	the record: one with this code, made by this person in the last :data:`CREATE_REPEAT_MINUTES`,
	with the name they sent. Anything else with the code is an Item already in ERPNext, and
	``_check_quick_item`` refuses it in those words.

	Never an Item a ``created_item`` log row records: that one was made on a bin
	(:func:`create_and_assign`) or on a store run, so answering "on no bin" about it would be wrong.
	It is refused as already in ERPNext instead."""
	if not spec.get("item_code"):
		return None
	row = frappe.db.get_value(
		"Item", spec["item_code"], ["name", "item_name", "owner", "creation"], as_dict=True
	)
	if not row or row.owner != frappe.session.user or cstr(row.item_name).strip() != spec["item_name"]:
		return None
	if not row.creation:
		return None
	age = now_datetime() - get_datetime(row.creation)
	if age < datetime.timedelta(0) or age > datetime.timedelta(minutes=CREATE_REPEAT_MINUTES):
		return None
	if frappe.db.exists(scan.LOG, {"item_code": row.name, "created_item": 1}):
		return None
	return row


def _created(item, repeated=False):
	label = item.item_name or item.name
	return {
		"item_code": item.name,
		"item_name": label,
		"repeated": bool(repeated),
		"message": _("Created {0} ({1}). It is on no bin yet: add it to its bin with Add existing item.").format(
			label, item.name
		),
	}


@frappe.whitelist(methods=["POST"])
def create_item(item_code=None, item_name=None, item_group=None, stock_uom=None):
	"""Create a new Item on no bin (v1.894.0, the Bin Manager's *New item* with no bin chosen).

	The operations manager asked on 2026-12-09 for "an add item to the database button in the BIN
	Manager". *New item* had only been inside one bin, and only onto that bin
	(:func:`create_and_assign`); most parts are made before anyone knows their bin, then bought and
	received into Receiving or onto a job's Project Shelf bay.

	The same quick Item as :func:`create_and_assign`, by the same helpers and nothing new:
	``_quick_item_spec`` reads the four fields, ``_check_quick_item`` refuses what an insert would
	(a missing or overlong code or name, a group or unit not offered, a code already in ERPNext), and
	``_quick_item`` inserts it **as the user**, naming guard on, as a stock item. Its Item Default
	names the default company and no warehouse (:func:`_no_bin`).

	The gate is the page's (:func:`require_manage`) and Item create (:func:`_require_item_create`),
	both before anything is read about the item. Nothing is logged: a Stock Scan Log row needs a
	warehouse, so there is no Undo and no line in the weekly new-items review, as for an Item made on
	its form. A resend after a lost reply gets the first answer back with ``repeated`` (:func:`_repeat_of`);
	one sent while the first is still mid-request loses the Item's primary key and is told to wait
	(HTTP 409), as :func:`create_and_assign` tells it.
	"""
	scan._check_access()
	require_manage()
	_require_item_create()
	spec = scan._quick_item_spec(
		{"item_code": item_code, "item_name": item_name, "item_group": item_group, "stock_uom": stock_uom}
	)
	repeat = _repeat_of(spec)
	if repeat:
		return _created(repeat, repeated=True)
	scan._check_quick_item(spec)
	location = _no_bin()
	try:
		created = scan._quick_item(spec, location)
	except frappe.DuplicateEntryError:
		frappe.throw(
			_("This save is still being recorded. Wait a moment, then try again."),
			frappe.DuplicateEntryError,
		)
	return _created(created)


# ---------------------------------------------------------------------------
# The Bin Manager page's read (v1.693.0)
# ---------------------------------------------------------------------------


def _bin_rows():
	"""Every bin a person could manage: a leaf Warehouse, enabled, not transit, with how many
	items are on hand there (``tabBin.actual_qty > 0``) and how many are assigned there (an
	enabled Putaway Rule). Two grouped derived tables in one ``frappe.db.sql``: Frappe 16
	refuses ``count(...)`` as a string field in ``get_all``."""
	return frappe.db.sql(
		"""
		select w.name, w.warehouse_name, w.company, w.lft, w.rgt,
			coalesce(b.items, 0) as on_hand_items,
			coalesce(r.items, 0) as assigned_items
		from `tabWarehouse` w
		left join (
			select warehouse, count(*) as items from `tabBin`
			where actual_qty > 0 group by warehouse
		) b on b.warehouse = w.name
		left join (
			select warehouse, count(distinct item_code) as items from `tabPutaway Rule`
			where disable = 0 group by warehouse
		) r on r.warehouse = w.name
		where w.is_group = 0 and w.disabled = 0 and coalesce(w.warehouse_type, '') <> 'Transit'
		""",
		as_dict=True,
	)


def _trails(rows):
	"""Each bin's breadcrumb (``stock_scan_rules.location_trail``), worked out from one read of
	the group warehouses rather than one query per bin (production had 221 bins on 2026-10-14)."""
	groups = frappe.get_all(
		"Warehouse", filters={"is_group": 1}, fields=["name", "warehouse_name", "lft", "rgt"]
	)
	groups.sort(key=lambda g: cint(g.lft))
	out = {}
	for row in rows:
		if row.lft is None:
			out[row.name] = ""
			continue
		names = [
			g.warehouse_name or g.name
			for g in groups
			if g.lft is not None and cint(g.lft) < cint(row.lft) and cint(g.rgt) > cint(row.rgt)
		]
		out[row.name] = rules.location_trail(names)
	return out


def _show_reorder(screen):
	from erpnext_enhancements.api.planner_views_prefs import show_reorder

	return show_reorder(screen)


@frappe.whitelist(methods=["GET"])
def manager_boot():
	"""What the Bin Manager Desk page (``inventory_enhancements/page/bin_manager``) needs before
	it can draw anything: the bins, and what the caller may do there.

	* ``bins`` -- :func:`_bin_rows` with each one's ``trail``, in shelf-number order
	  (``natural_key``), the boneyard marked ``is_boneyard``.
	* ``can_manage`` -- the module gate (:func:`can_manage`): put on, take off, boneyard, new item.
	* ``can_count`` -- Stock Reconciliation create **and** submit (:func:`set_count` posts one as
	  the user); ``can_move`` -- Stock Entry create and submit (a move posts a transfer).
	* ``can_create_items`` -- Item create, which the quick Item is inserted with.
	* ``can_receive`` -- Purchase Receipt create and submit (v1.937.0): *Add item here* offers
	  "Delivered on a purchase order" only to a caller who could post the receipt.
	* ``can_open_items`` -- Item read: the page links an item's name to its Item record only for those who
	  can open it.
	* ``show_reorder`` -- the caller's own switch for the Reorder column (``planner_views_prefs``), off by
	  default; ``False`` too when it cannot be read.
	* ``boneyard_warehouse`` / ``boneyard_name`` -- from Inventory Scanner Settings, read here so
	  the page never reads a Settings Single from the browser (a non-System-Manager would be
	  refused). ``None`` when it is unset or disabled, which hides *Send to boneyard*.
	* ``item_groups`` / ``uoms`` / ``refuse_from`` -- the quick Item's pick lists and the naming
	  guard's go-live date, the same ones the store run offers.
	* Since v1.812.0, what the page's filters and views need (``bin_views.decorate``): on each bin
	  its ``kind`` (shop bin, Project Shelf, job site, boneyard, vehicle), a job site's ``project``
	  / ``project_name`` / ``customer``, and ``missing_items`` / ``unassigned_items`` /
	  ``stock_value``; and on the boot ``shelf_warehouse`` / ``shelf_name``, ``job_sites`` and
	  ``can_see_value``. If that part cannot be read the page still gets everything above.

	Role-checked like every endpoint here (``api.stock_scan._check_access``). Read-only, GET.
	"""
	scan._check_access()
	settings = scan.get_settings()
	boneyard = cstr(settings.get("boneyard_warehouse")).strip() or None
	boneyard_row = scan._warehouse(boneyard) if boneyard else None
	if not boneyard_row or cint(boneyard_row.disabled):
		boneyard, boneyard_row = None, None
	rows = _bin_rows()
	trails = _trails(rows)
	bins = [
		{
			"warehouse": row.name,
			"warehouse_name": row.warehouse_name or row.name,
			"trail": trails.get(row.name) or "",
			"company": row.company,
			"on_hand_items": cint(row.on_hand_items),
			"assigned_items": cint(row.assigned_items),
			"is_boneyard": bool(boneyard and row.name == boneyard),
		}
		for row in rows
	]
	bins.sort(key=lambda b: rules.natural_key(b["warehouse_name"]))
	extras = {}
	try:
		# Imported here: bin_views imports this module's neighbours, and the page must load even
		# if that module cannot.
		from erpnext_enhancements.inventory_enhancements import bin_views

		extras = bin_views.decorate(bins)
	except Exception:
		frappe.log_error(title="Bin Manager: the views' data could not be read")
	return {
		**extras,
		"bins": bins,
		"can_manage": can_manage(),
		"can_count": bool(
			frappe.has_permission("Stock Reconciliation", "create")
			and frappe.has_permission("Stock Reconciliation", "submit")
		),
		"can_move": bool(
			frappe.has_permission("Stock Entry", "create") and frappe.has_permission("Stock Entry", "submit")
		),
		"can_create_items": bool(frappe.has_permission("Item", "create")),
		# Add item here's "Delivered on a purchase order" (v1.937.0): api.stock_scan.add posts a
		# Purchase Receipt as the user for it.
		"can_receive": bool(
			frappe.has_permission("Purchase Receipt", "create")
			and frappe.has_permission("Purchase Receipt", "submit")
		),
		# A count at the Project Shelf names its jobs (v1.843.0): the dialog asks count_plan, and the
		# shelf's rows offer Change whose. A page that does not see this flag counts as it always did.
		"shelf_count_jobs": bool(project_shelf.warehouses()),
		# Whether an item's name links to its Item record (TASK-2026-02918).
		"can_open_items": bool(frappe.has_permission("Item", "read")),
		# Whether the caller has turned the reorder boxes on here (TASK-2026-02920): hidden unless they have,
		# and hidden when the preference cannot be read.
		"show_reorder": _show_reorder("bin_manager"),
		"boneyard_warehouse": boneyard,
		"boneyard_name": (boneyard_row.warehouse_name or boneyard_row.name) if boneyard_row else None,
		"undo_window_minutes": cint(settings.get("undo_window_minutes")),
		"item_groups": scan._item_groups_by_use(),
		"uoms": scan._quick_uoms(),
		"refuse_from": scan._naming_go_live(),
	}
