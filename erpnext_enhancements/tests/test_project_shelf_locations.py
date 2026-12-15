# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free tests for the Project Shelf as a set of locations (v1.856.0, TASK-2026-03331).

In the week of 2026-11-23 the shop built bays for the Project Shelf: two groups, ``Project Shelf 1``
and ``Project Shelf 2``, with four bays each, and counted the old ``Project Shelf - SF`` down to zero to
recount the parts into the bays. Piper asked for the bays to carry the Project Shelf tag
(ER-2026-1360793). Now a location is on the shelf when the setting names it or it is ticked Project
Shelf, and a ticked group brings every location under it; the whole shelf is read as one pool.

Layers, cheapest first:

* ``project_shelf_rules`` run directly: which locations are the shelf (``shelf_locations``), where a
  tick is refused (``flag_problem``), the ledger of several locations read as one
  (``pool_ledger``), a job's share laid over the bays (``spread``), a move between two bays, and the
  totals that leave shelf stock out of the shop's. The same membership in
  ``inventory_report_rules``, ``project_stock_rules`` and ``warehouse_map_rules``.
* ``project_shelf``, ``bin_assignments`` and ``api/stock_scan`` on ``tests/test_project_shelf``'
  ``frappe`` stub (so this suite has its own CI step): the set read from the Warehouse tick, a bay
  refused as an item's bin, the shelf's figures summed over every location, a count at a bay naming
  its jobs from the whole shelf's claims, the Warehouse validate guard, and the patch that adds the
  tick and its first ticks.
* The wiring, read from source: patches.txt, hooks.py, the CI step.

What it cannot see: Frappe running ``create_custom_fields`` and the Warehouse ``validate`` hook,
ERPNext writing the count's ledger rows, and the Desk (``scripts/test_bin_manager.mjs`` runs the
page's bay rules).

Run: python -m unittest erpnext_enhancements.tests.test_project_shelf_locations -v
"""

import contextlib
import io
import sys
import unittest
from pathlib import Path

from erpnext_enhancements.inventory_enhancements import inventory_report_rules as report_rules
from erpnext_enhancements.inventory_enhancements import project_shelf_rules as rules
from erpnext_enhancements.inventory_enhancements import project_stock_rules as place_rules
from erpnext_enhancements.inventory_enhancements import warehouse_map_rules as map_rules
from erpnext_enhancements.tests import test_bin_assignments as base
from erpnext_enhancements.tests import test_project_shelf as shelf_base

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
CI = REPO / ".github" / "workflows" / "ci-suites.yml"

FIELD = rules.FLAG_FIELD
SHELF = shelf_base.SHELF
ITEM = shelf_base.ITEM
JOB_A = shelf_base.JOB_A
JOB_B = shelf_base.JOB_B
BIN_A = base.BIN_A
BONEYARD = base.BONEYARD
STATE = base.STATE
TAG = "Project Shelf Tag"
SETTINGS = "Inventory Scanner Settings"

PS1, PS2 = "Project Shelf 1 - SF", "Project Shelf 2 - SF"
BAY_1, BAY_2, BAY_3 = "PS1-Bay 1 - SF", "PS1-Bay 2 - SF", "PS2-Bay 3 - SF"
ROOT = "All Warehouses - SF"

PATCH_MODULE = "erpnext_enhancements.patches.add_project_shelf_locations"

shelf = None
bins = None
scan = None
patch = None
FRAPPE = None
_ORIGINAL = {}


def setUpModule():
	global shelf, bins, scan, patch, FRAPPE
	shelf_base.setUpModule()
	shelf, bins, scan, FRAPPE = shelf_base.shelf, shelf_base.bins, shelf_base.scan, shelf_base.FRAPPE
	_ORIGINAL["sql"] = FRAPPE.db.sql

	def sql(query, values=None, as_dict=False, **kwargs):
		text = " ".join(query.split())
		if text.startswith("select value from tabSingles where doctype = %s and field = %s"):
			value = STATE["singles"].get((values[0], values[1]))
			return [(value,)] if (values[0], values[1]) in STATE["singles"] else []
		return _ORIGINAL["sql"](query, values, as_dict=as_dict, **kwargs)

	FRAPPE.db.sql = sql
	sys.modules.pop(PATCH_MODULE, None)
	from erpnext_enhancements.patches import add_project_shelf_locations as patch_module

	patch = patch_module


def tearDownModule():
	FRAPPE.db.sql = _ORIGINAL["sql"]
	sys.modules.pop(PATCH_MODULE, None)
	shelf_base.tearDownModule()


def _bays(ticked=True, column=True):
	"""Production's shelf on 2026-12-01: the old shelf the setting names, and two groups of bays."""
	shelf_base._reset()
	if column:
		STATE["columns"] = set(STATE.get("columns", ())) | {("Warehouse", FIELD)}
	flag = {FIELD: 1} if ticked else {}
	base._warehouse(PS1, "Project Shelf 1", is_group=1, parent_warehouse=ROOT, **flag)
	base._warehouse(BAY_1, "PS1-Bay 1", parent_warehouse=PS1)
	base._warehouse(BAY_2, "PS1-Bay 2", parent_warehouse=PS1)
	base._warehouse(PS2, "Project Shelf 2", is_group=1, parent_warehouse=ROOT, **flag)
	base._warehouse(BAY_3, "PS2-Bay 3", parent_warehouse=PS2)


def _row(
	warehouse,
	item,
	qty,
	project=None,
	vtype="Purchase Receipt",
	vno="MAT-PRE-0001",
	after=None,
	day="2026-11-01",
):
	return {
		"warehouse": warehouse,
		"item_code": item,
		"project": project,
		"actual_qty": qty,
		"qty_after_transaction": after,
		"voucher_type": vtype,
		"voucher_no": vno,
		"posting_date": day,
	}


def _held_in_bays():
	"""JOB_A received 4 onto the old shelf on 11-02 and they were moved to PS1-Bay 1 for the job;
	JOB_B received 3 straight into PS2-Bay 3 on 11-20. Seven on the shelf, in two bays."""
	STATE["ledger"] = [
		_row(SHELF, ITEM, 4, JOB_A, vno="MAT-PRE-0001", after=4, day="2026-11-02"),
		_row(SHELF, ITEM, -4, JOB_A, vtype="Stock Entry", vno="MAT-STE-0001", after=0, day="2026-11-30"),
		_row(BAY_1, ITEM, 4, JOB_A, vtype="Stock Entry", vno="MAT-STE-0001", after=4, day="2026-11-30"),
		_row(BAY_3, ITEM, 3, JOB_B, vno="MAT-PRE-0002", after=3, day="2026-11-20"),
	]
	# In ledger order: the receipt into the bay was posted before the move.
	STATE["ledger"].sort(key=lambda r: r["posting_date"])
	base._bin(ITEM, SHELF, 0)
	base._bin(ITEM, BAY_1, 4)
	base._bin(ITEM, BAY_3, 3)


def _count(name, *rows):
	"""A submitted count as ERPNext leaves it before ``on_submit``: its ledger rows written (a count
	stores no change, the counted balance after), the new on-hand, and the document."""
	items = []
	for warehouse, counted in rows:
		STATE["ledger"].append(
			_row(
				warehouse,
				ITEM,
				0,
				vtype="Stock Reconciliation",
				vno=name,
				after=float(counted),
				day="2026-12-01",
			)
		)
		base._bin(ITEM, warehouse, float(counted))
		items.append({"item_code": ITEM, "warehouse": warehouse, "qty": counted})
	return base.Doc("Stock Reconciliation", {"name": name, "purpose": "Stock Reconciliation", "items": items})


def _tags():
	return sorted(
		(t["voucher_no"], t["project"], t["qty"], t["warehouse"], t["source"])
		for t in base._table(TAG).values()
	)


# --------------------------------------------------------------------------- the rules


class TestWhichLocationsAreTheShelf(unittest.TestCase):
	PARENTS = {
		SHELF: ROOT,
		PS1: ROOT,
		BAY_1: PS1,
		BAY_2: PS1,
		"PS1-Upper - SF": PS1,
		"PS1-Upper Bay - SF": "PS1-Upper - SF",
		PS2: ROOT,
		BAY_3: PS2,
		BIN_A: "Inventory - SF",
		"Inventory - SF": ROOT,
	}
	GROUPS = (ROOT, PS1, PS2, "PS1-Upper - SF", "Inventory - SF")

	def test_the_setting_and_every_location_under_a_ticked_group(self):
		self.assertEqual(
			rules.shelf_locations(SHELF, [PS1, PS2], self.PARENTS, self.GROUPS),
			{SHELF, BAY_1, BAY_2, "PS1-Upper Bay - SF", BAY_3},
		)

	def test_a_bay_added_deeper_later_is_on_the_shelf_with_nothing_else_ticked(self):
		self.assertIn("PS1-Upper Bay - SF", rules.shelf_locations(None, [PS1], self.PARENTS, self.GROUPS))

	def test_groups_are_never_in_it(self):
		found = rules.shelf_locations(SHELF, [PS1, PS2], self.PARENTS, self.GROUPS)
		self.assertFalse(found & set(self.GROUPS))

	def test_nothing_ticked_is_the_setting_alone_as_before(self):
		self.assertEqual(rules.shelf_locations(SHELF), {SHELF})
		self.assertEqual(rules.shelf_locations(None), frozenset())

	def test_a_ticked_location_is_on_the_shelf_by_itself(self):
		self.assertEqual(rules.shelf_locations(None, [BAY_3], self.PARENTS, self.GROUPS), {BAY_3})

	def test_a_loop_in_the_tree_never_hangs(self):
		loop = {"A": "B", "B": "A", "C": "A"}
		self.assertEqual(rules.shelf_locations(None, ["Z"], loop, ["Z"]), frozenset())

	def test_one_name_or_a_set_is_accepted_everywhere(self):
		self.assertEqual(rules.shelf_names(SHELF), {SHELF})
		self.assertEqual(rules.shelf_names([SHELF, "", None, BAY_1]), {SHELF, BAY_1})
		self.assertEqual(rules.shelf_names(None), frozenset())
		self.assertTrue(rules.in_shelf(BAY_1, {SHELF, BAY_1}))
		self.assertFalse(rules.in_shelf(BIN_A, {SHELF, BAY_1}))
		self.assertTrue(rules.in_shelf(SHELF, SHELF))


class TestWhereATickIsRefused(unittest.TestCase):
	PARENTS = {
		PS1: ROOT,
		"Inventory - SF": ROOT,
		BONEYARD: "Inventory - SF",
		"Job Sites - SF": ROOT,
		"Job Site PRJ-1 - SF": "Job Sites - SF",
	}
	PROTECTED = {BONEYARD, "Job Sites - SF", "Job Site PRJ-1 - SF"}

	def test_the_top_of_the_tree_is_refused(self):
		self.assertIn(
			"top of the warehouse tree", rules.flag_problem(ROOT, self.PARENTS, self.PROTECTED, is_root=True)
		)

	def test_a_group_holding_the_boneyard_is_refused(self):
		problem = rules.flag_problem("Inventory - SF", self.PARENTS, self.PROTECTED)
		self.assertIn(BONEYARD, problem)

	def test_a_group_holding_a_job_site_is_refused(self):
		self.assertIn(
			"Job Site PRJ-1 - SF", rules.flag_problem("Job Sites - SF", self.PARENTS, {"Job Site PRJ-1 - SF"})
		)
		# The Job Sites group is itself one of the places a tick never covers.
		self.assertIsNotNone(rules.flag_problem("Job Sites - SF", self.PARENTS, self.PROTECTED))

	def test_a_protected_place_itself_is_refused(self):
		self.assertIn("job of its own", rules.flag_problem(BONEYARD, self.PARENTS, self.PROTECTED))

	def test_the_shelfs_own_group_is_fine(self):
		self.assertIsNone(rules.flag_problem(PS1, self.PARENTS, self.PROTECTED))


class TestTheLedgerReadAsOnePool(unittest.TestCase):
	def test_a_move_between_two_bays_nets_to_nothing_with_or_without_a_job(self):
		ledger = [
			_row(BAY_1, ITEM, 5, JOB_A, after=5),
			_row(BAY_1, ITEM, -2, JOB_A, vtype="Stock Entry", vno="MAT-STE-1", after=3),
			_row(BAY_3, ITEM, 2, JOB_A, vtype="Stock Entry", vno="MAT-STE-1", after=2),
			_row(BAY_3, ITEM, -1, None, vtype="Stock Entry", vno="MAT-STE-2", after=1),
			_row(BAY_2, ITEM, 1, None, vtype="Stock Entry", vno="MAT-STE-2", after=1),
		]
		pooled = rules.pool_ledger(ledger)
		self.assertEqual(
			[(r["voucher_no"], r["actual_qty"], r["qty_after_transaction"]) for r in pooled],
			[("MAT-PRE-0001", 5, 5)],
		)
		summary = rules.shelf_summary(pooled, {ITEM: 5})
		self.assertEqual([(r["project"], r["qty"]) for r in summary["rows"]], [(JOB_A, 5.0)])
		self.assertTrue(summary["exact"])
		self.assertEqual(summary["untagged_movements"], [])

	def test_a_count_in_a_bay_is_its_change_there_on_the_whole_shelfs_balance(self):
		ledger = [
			_row(BAY_1, ITEM, 4, JOB_A, after=4),
			_row(BAY_3, ITEM, 3, JOB_B, vno="MAT-PRE-0002", after=3),
			_row(BAY_3, ITEM, 0, vtype="Stock Reconciliation", vno="MAT-RECO-1", after=1.0),
		]
		pooled = rules.pool_ledger(ledger)
		count = pooled[-1]
		self.assertTrue(rules.is_count(count))
		self.assertEqual(count["qty_after_transaction"], 5.0)  # 4 in bay 1 and the 1 counted in bay 3
		self.assertEqual(
			rules.count_context(pooled, [], ITEM, rules.RECONCILIATION, "MAT-RECO-1"),
			(7.0, -2.0, [(JOB_A, 4.0, "2026-11-01"), (JOB_B, 3.0, "2026-11-01")]),
		)

	def test_a_count_with_rows_in_two_bays_is_one_change(self):
		ledger = [
			_row(BAY_1, ITEM, 4, JOB_A, after=4),
			_row(BAY_3, ITEM, 3, JOB_B, vno="MAT-PRE-0002", after=3),
			_row(BAY_1, ITEM, 0, vtype="Stock Reconciliation", vno="MAT-RECO-2", after=1.0),
			_row(BAY_3, ITEM, 0, vtype="Stock Reconciliation", vno="MAT-RECO-2", after=0.0),
		]
		pooled = rules.pool_ledger(ledger)
		self.assertEqual(len([r for r in pooled if r["voucher_no"] == "MAT-RECO-2"]), 1)
		self.assertEqual(
			rules.count_context(pooled, [], ITEM, rules.RECONCILIATION, "MAT-RECO-2")[:2], (7.0, -6.0)
		)

	def test_one_location_reads_as_it_always_did(self):
		ledger = [
			_row(SHELF, ITEM, 6, JOB_A, after=6),
			_row(SHELF, ITEM, -2, JOB_A, vtype="Stock Entry", vno="MAT-STE-9", after=4),
			_row(SHELF, ITEM, 0, vtype="Stock Reconciliation", vno="MAT-RECO-3", after=3.0),
		]
		before = rules.shelf_summary(
			ledger,
			{ITEM: 3},
			tags=[
				{
					"voucher_type": rules.RECONCILIATION,
					"voucher_no": "MAT-RECO-3",
					"item_code": ITEM,
					"project": JOB_A,
					"qty": -1,
				}
			],
		)
		after = rules.shelf_summary(
			rules.pool_ledger(ledger),
			{ITEM: 3},
			tags=[
				{
					"voucher_type": rules.RECONCILIATION,
					"voucher_no": "MAT-RECO-3",
					"item_code": ITEM,
					"project": JOB_A,
					"qty": -1,
				}
			],
		)
		self.assertEqual(before["rows"], after["rows"])
		self.assertEqual(before["exact"], after["exact"])

	def test_a_receipt_into_a_bay_with_no_job_is_shelf_stock_no_job_claims(self):
		"""Production on 2026-11-30: eight adds to PS2-Bay 3 with no job, before the bays were the shelf."""
		pooled = rules.pool_ledger(
			[_row(BAY_3, ITEM, 6, None, vtype="Stock Entry", vno="MAT-STE-164", after=6)]
		)
		summary = rules.shelf_summary(pooled, {ITEM: 6})
		self.assertEqual([(u["item_code"], u["qty"]) for u in summary["untagged"]], [(ITEM, 6.0)])
		self.assertFalse(summary["exact"])
		# The cleanup's rule leaves an arrival alone: whose it is cannot be read from the ledger.
		self.assertEqual(rules.settle_untagged(pooled), [])

	def test_a_count_in_one_bay_takes_from_the_oldest_delivery_anywhere_on_the_shelf(self):
		"""The shelf is one pool: which bay a job's units sit in is not on record, so a count down in
		PS2-Bay 3 takes from JOB_A, the oldest delivery, though JOB_B's parts were put there."""
		ledger = [
			_row(BAY_1, ITEM, 4, JOB_A, after=4, day="2026-11-02"),
			_row(BAY_3, ITEM, 3, JOB_B, vno="MAT-PRE-0002", after=3, day="2026-11-20"),
			_row(BAY_3, ITEM, 0, vtype="Stock Reconciliation", vno="MAT-RECO-4", after=1.0, day="2026-12-01"),
		]
		before, change, claims = rules.count_context(
			rules.pool_ledger(ledger), [], ITEM, rules.RECONCILIATION, "MAT-RECO-4"
		)
		self.assertEqual(rules.count_split(before, before + change, claims)["tags"], [(JOB_A, -2.0)])


class TestMovesAndTotals(unittest.TestCase):
	def test_a_move_between_two_bays_is_never_refused(self):
		self.assertEqual(rules.move_project(True, True), (None, None))
		self.assertEqual(rules.move_project(True, True, given=JOB_A), (JOB_A, None))
		self.assertEqual(rules.move_project(True, True, holders=[(JOB_B, 3)]), (JOB_B, None))
		self.assertEqual(rules.move_project(True, True, holders=[(JOB_A, 1), (JOB_B, 3)]), (None, None))

	def test_off_the_shelf_still_asks(self):
		self.assertIsNotNone(rules.move_project(True, False)[1])
		self.assertIsNotNone(rules.move_project(False, True)[1])

	def test_every_bays_stock_is_on_the_shelf_not_the_shops(self):
		bins = [(BIN_A, 2), (SHELF, 1), (BAY_1, 4), (BAY_3, 3)]
		self.assertEqual(rules.split_totals(bins, (), {SHELF, BAY_1, BAY_3}), (2.0, 0.0, 8.0))
		self.assertEqual(rules.split_totals(bins, (), SHELF), (9.0, 0.0, 1.0))
		self.assertEqual(rules.not_shop({"Site - SF"}, {SHELF, BAY_1}), {"Site - SF", SHELF, BAY_1})

	def test_a_jobs_share_is_laid_over_the_bays_that_hold_the_item_fullest_first(self):
		self.assertEqual(rules.spread(5, [(BAY_1, 2), (BAY_3, 4), (BAY_2, 0)]), [(BAY_3, 4.0), (BAY_1, 1.0)])
		self.assertEqual(rules.spread(10, [(BAY_1, 2)]), [(BAY_1, 2.0)])
		self.assertEqual(rules.spread(0, [(BAY_1, 2)]), [])
		self.assertEqual(rules.spread(3, [(BAY_3, 2), (BAY_1, 2)]), [(BAY_1, 2.0), (BAY_3, 1.0)])


class TestTheOtherRulesKnowTheBays(unittest.TestCase):
	def test_the_reports_kind_of_place(self):
		shelves = {SHELF, BAY_1, BAY_3}
		self.assertEqual(report_rules.place_kind(BAY_1, shelf=shelves), report_rules.KIND_SHELF)
		self.assertEqual(report_rules.place_kind(BIN_A, shelf=shelves), report_rules.KIND_SHOP)
		self.assertEqual(report_rules.place_kind(SHELF, shelf=SHELF), report_rules.KIND_SHELF)

	def test_the_project_views_kind_of_place(self):
		self.assertEqual(place_rules.warehouse_kind(BAY_3, shelf={SHELF, BAY_3}), place_rules.KIND_SHELF)
		self.assertEqual(place_rules.warehouse_kind(BAY_3, shelf=SHELF), place_rules.KIND_BIN)
		self.assertEqual(
			place_rules.shelf_rows(
				[
					{"item_code": ITEM, "warehouse": SHELF, "qty": 4},
					{"item_code": ITEM, "warehouse": SHELF, "qty": -4},
					{"item_code": ITEM, "warehouse": BAY_1, "qty": 4},
				],
				{ITEM: 4},
				{SHELF, BAY_1},
			),
			{ITEM: 4.0},
		)

	def test_where_is_this_item_lists_the_shelf_once_per_item(self):
		places = {
			(ITEM, BAY_1): {
				"item_code": ITEM,
				"warehouse": BAY_1,
				"actual_qty": 4,
				"ordered_qty": 0,
				"stock_value": 40,
			},
			(ITEM, BAY_3): {
				"item_code": ITEM,
				"warehouse": BAY_3,
				"actual_qty": 3,
				"ordered_qty": 0,
				"stock_value": 30,
			},
			(ITEM, BIN_A): {"item_code": ITEM, "warehouse": BIN_A, "actual_qty": 1},
			("OTHER", BAY_3): {
				"item_code": "OTHER",
				"warehouse": BAY_3,
				"actual_qty": 2,
				"ordered_qty": 0,
				"stock_value": 2,
			},
		}
		names = {BAY_1: "PS1-Bay 1", BAY_3: "PS2-Bay 3"}
		pooled = report_rules.pool_shelf_places(places, {SHELF, BAY_1, BAY_3}, SHELF, names)
		self.assertEqual(sorted(pooled), sorted([(ITEM, SHELF), (ITEM, BIN_A), ("OTHER", BAY_3)]))
		self.assertEqual(pooled[(ITEM, SHELF)]["actual_qty"], 7)
		self.assertEqual(pooled[(ITEM, SHELF)]["held_in"], "PS1-Bay 1, PS2-Bay 3")
		# Held in one bay only: the row's Location is that bay.
		self.assertEqual(pooled[("OTHER", BAY_3)]["held_in"], "")

	def test_nothing_is_made_inside_a_bay_from_the_map_but_a_bay_group_takes_one(self):
		row = {"name": BAY_1, "warehouse_name": "PS1-Bay 1", "is_group": 0, "disabled": 0}
		self.assertIn("is the Project Shelf", map_rules.parent_problem(row, BAY_1, shelf={SHELF, BAY_1}))
		group = {"name": PS1, "warehouse_name": "Project Shelf 1", "is_group": 1, "disabled": 0}
		self.assertIsNone(map_rules.parent_problem(group, PS1, shelf={SHELF, BAY_1}))


class TestAMoveUnderAShelfGroup(unittest.TestCase):
	PARENTS = {
		PS1: ROOT,
		BAY_1: PS1,
		"Inventory - SF": ROOT,
		BONEYARD: "Inventory - SF",
		BIN_A: "Inventory - SF",
		"Rack 9 - SF": "Inventory - SF",
		"Bin 9-1 - SF": "Rack 9 - SF",
	}

	def test_covered_reads_the_parent_chain(self):
		self.assertTrue(rules.covered(BAY_1, self.PARENTS, {PS1}))
		self.assertFalse(rules.covered(BIN_A, self.PARENTS, {PS1}))
		moved = dict(self.PARENTS, **{BIN_A: PS1})
		self.assertTrue(rules.covered(BIN_A, moved, {PS1}))

	def test_a_protected_place_never_goes_under_the_shelf(self):
		moved = dict(self.PARENTS, **{BONEYARD: PS1})
		self.assertIn("job of its own", rules.move_problem(BONEYARD, moved, {BONEYARD}))

	def test_a_group_holding_a_protected_place_is_refused_too(self):
		moved = dict(self.PARENTS, **{"Inventory - SF": PS1})
		self.assertIn(BONEYARD, rules.move_problem("Inventory - SF", moved, {BONEYARD}))

	def test_stock_anywhere_inside_refuses_the_move(self):
		moved = dict(self.PARENTS, **{"Rack 9 - SF": PS1})
		problem = rules.move_problem("Rack 9 - SF", moved, (), stocked=["Bin 9-1 - SF"])
		self.assertIn("Bin 9-1 - SF holds stock", problem)
		self.assertIn("leave the shop's totals", problem)

	def test_an_items_bin_refuses_the_move(self):
		moved = dict(self.PARENTS, **{BIN_A: PS1})
		self.assertIn("is an item's bin", rules.move_problem(BIN_A, moved, (), assigned=[BIN_A]))

	def test_an_empty_location_with_no_rule_moves_in(self):
		moved = dict(self.PARENTS, **{"Rack 9 - SF": PS1})
		self.assertIsNone(
			rules.move_problem("Rack 9 - SF", moved, {BONEYARD}, stocked=[BIN_A], assigned=[BIN_A])
		)


# --------------------------------------------------------------------------- the module


class _World(unittest.TestCase):
	def setUp(self):
		_bays()

	def assertRefused(self, fn, *words):
		with self.assertRaises(FRAPPE.ValidationError) as caught:
			fn()
		for word in words:
			self.assertIn(word, str(caught.exception))


class TestTheSetFromTheWarehouseTick(_World):
	def test_the_old_shelf_and_every_bay(self):
		self.assertEqual(shelf.warehouses(), {SHELF, BAY_1, BAY_2, BAY_3})

	def test_the_receiving_shelf_is_still_the_setting(self):
		self.assertEqual(shelf.warehouse(), SHELF)

	def test_before_the_field_exists_it_is_the_setting_alone(self):
		_bays(column=False)
		self.assertEqual(shelf.warehouses(), {SHELF})

	def test_nothing_ticked_is_the_setting_alone(self):
		_bays(ticked=False)
		self.assertEqual(shelf.warehouses(), {SHELF})

	def test_a_bay_made_later_is_on_the_shelf_at_once(self):
		base._warehouse("PS1-Bay 5 - SF", "PS1-Bay 5", parent_warehouse=PS1)
		self.assertIn("PS1-Bay 5 - SF", shelf.warehouses())

	def test_a_bay_is_the_shelf_and_its_stock_is_not_the_shops(self):
		self.assertTrue(shelf.is_shelf(BAY_3))
		self.assertFalse(shelf.is_shelf(BIN_A))
		self.assertFalse(shelf.is_shelf(PS1))
		self.assertTrue({SHELF, BAY_1, BAY_2, BAY_3} <= shelf.not_shop_warehouses())

	def test_with_no_setting_the_ticked_bays_are_the_shelf(self):
		STATE["settings"]["project_shelf_warehouse"] = None
		self.assertEqual(shelf.warehouses(), {BAY_1, BAY_2, BAY_3})
		self.assertEqual(shelf.label(), "Project Shelf")


class TestTheBinManagerRefusesABay(_World):
	def test_nothing_is_assigned_to_a_bay(self):
		self.assertRefused(lambda: bins._assignable_location(BAY_1), "PS1-Bay 1 is part of the Project Shelf")

	def test_the_old_shelf_keeps_its_own_sentence(self):
		self.assertRefused(lambda: bins._assignable_location(SHELF), "is the Project Shelf")

	def test_a_shop_bin_is_still_assignable(self):
		self.assertEqual(bins._assignable_location(BIN_A).name, BIN_A)


class TestTheShelfsFiguresAreTheWholeShelfs(_World):
	def test_a_job_moved_into_a_bay_keeps_its_claim(self):
		_held_in_bays()
		stock = shelf.shelf_stock()
		self.assertEqual(
			sorted((r["project"], r["qty"]) for r in stock["rows"]), [(JOB_A, 4.0), (JOB_B, 3.0)]
		)
		self.assertTrue(stock["exact"])
		self.assertEqual(stock["warehouse"], SHELF)
		self.assertEqual(stock["warehouses"], sorted([SHELF, BAY_1, BAY_2, BAY_3]))

	def test_the_cap_is_what_every_bay_holds(self):
		_held_in_bays()
		base._bin(ITEM, BAY_3, 1)  # two units left PS2-Bay 3 with no record of it
		stock = shelf.shelf_stock(item_code=ITEM)
		# Five are on the shelf across both bays. The newest delivery (JOB_B, 11-20) keeps its three and
		# JOB_A's claim is cut to the two left, whichever bay the units went missing from. The move of
		# JOB_A's parts into PS1-Bay 1 on 11-30 is not a delivery: it stays inside the shelf.
		self.assertEqual(
			sorted((r["project"], r["qty"], r["over_tagged"]) for r in stock["rows"]),
			[(JOB_A, 2.0, 2.0), (JOB_B, 3.0, 0.0)],
		)
		self.assertFalse(stock["exact"])

	def test_the_places_that_hold_an_item(self):
		_held_in_bays()
		self.assertEqual(sorted(shelf.places(ITEM)), [(BAY_1, 4.0), (BAY_3, 3.0)])


class TestACountAtABayNamesItsJobs(_World):
	def test_the_plan_is_the_change_at_the_bay_on_the_whole_shelf(self):
		_held_in_bays()
		plan = shelf.count_plan(ITEM, 1, before=4, location=BAY_1)
		self.assertEqual((plan["before"], plan["shelf_before"], plan["change"]), (4.0, 7.0, -3.0))
		self.assertEqual(plan["tags"], [(JOB_A, -3.0)])

	def test_the_submit_hook_tags_a_count_at_a_bay(self):
		_held_in_bays()
		doc = _count("MAT-RECO-9001", (BAY_1, 1))
		shelf.tag_reconciliation(doc)
		self.assertEqual(_tags(), [("MAT-RECO-9001", JOB_A, -3.0, BAY_1, rules.TAG_DEFAULT)])
		stock = shelf.shelf_stock(item_code=ITEM)
		self.assertEqual(
			sorted((r["project"], r["qty"]) for r in stock["rows"]), [(JOB_A, 1.0), (JOB_B, 3.0)]
		)
		self.assertTrue(stock["exact"])

	def test_a_count_with_rows_in_two_bays_is_split_once(self):
		_held_in_bays()
		doc = _count("MAT-RECO-9002", (BAY_1, 1), (BAY_3, 0))
		shelf.tag_reconciliation(doc)
		self.assertEqual(
			_tags(),
			[
				("MAT-RECO-9002", JOB_A, -4.0, BAY_1, rules.TAG_DEFAULT),
				("MAT-RECO-9002", JOB_B, -2.0, BAY_1, rules.TAG_DEFAULT),
			],
		)
		self.assertTrue(shelf.shelf_stock(item_code=ITEM)["exact"])

	def test_a_count_in_a_shop_bin_names_no_job(self):
		_held_in_bays()
		base._bin(ITEM, BIN_A, 5)
		doc = base.Doc(
			"Stock Reconciliation",
			{
				"name": "MAT-RECO-9003",
				"purpose": "Stock Reconciliation",
				"items": [{"item_code": ITEM, "warehouse": BIN_A, "qty": 2}],
			},
		)
		shelf.tag_reconciliation(doc)
		self.assertEqual(_tags(), [])

	def test_change_whose_keeps_the_bay_on_its_new_tags(self):
		_held_in_bays()
		shelf.tag_reconciliation(_count("MAT-RECO-9004", (BAY_1, 1)))
		shelf.change_whose(ITEM, "MAT-RECO-9004", {JOB_B: 3})
		self.assertEqual(_tags(), [("MAT-RECO-9004", JOB_B, -3.0, BAY_1, rules.TAG_CHANGED)])


class TestStockScanBetweenBays(_World):
	def test_a_move_between_two_bays_needs_no_job(self):
		_held_in_bays()
		source, destination = scan._warehouse(BAY_1), scan._warehouse(BAY_3)
		item = base._dict(name=ITEM)
		# Two jobs hold the item, so none is picked; the move is still made.
		self.assertIsNone(scan._transfer_project(source, destination, item))
		self.assertEqual(scan._transfer_project(source, destination, item, JOB_A), JOB_A)

	def test_a_bay_to_a_shop_bin_still_asks_which_job(self):
		_held_in_bays()
		with self.assertRaises(FRAPPE.ValidationError):
			scan._transfer_project(scan._warehouse(BAY_1), scan._warehouse(BIN_A), base._dict(name=ITEM))


class TestTheTickIsGuarded(_World):
	def _doc(self, name, parent, ticked=1):
		return base.Doc(
			"Warehouse", {"name": name, "warehouse_name": name, "parent_warehouse": parent, FIELD: ticked}
		)

	def test_the_top_of_the_tree_is_refused(self):
		self.assertRefused(lambda: shelf.check_flag(self._doc(ROOT, None)), "top of the warehouse tree")

	def test_a_group_holding_the_boneyard_is_refused(self):
		self.assertRefused(lambda: shelf.check_flag(self._doc("Inventory - SF", ROOT)), BONEYARD)

	def test_the_shelfs_group_is_fine(self):
		self.assertIsNone(shelf.check_flag(self._doc(PS1, ROOT)))

	def test_no_tick_is_never_checked(self):
		self.assertIsNone(shelf.check_flag(self._doc(ROOT, None, ticked=0)))

	def test_a_tick_already_there_never_makes_a_warehouse_unsaveable(self):
		doc = self._doc("Inventory - SF", ROOT)
		doc.get_doc_before_save = lambda: {FIELD: 1}
		self.assertIsNone(shelf.check_flag(doc))


class TestAMoveUnderAShelfGroupIsGuarded(_World):
	def _moved(self, name, old_parent, new_parent, **values):
		doc = base.Doc(
			"Warehouse", {"name": name, "warehouse_name": name, "parent_warehouse": new_parent, **values}
		)
		doc.get_doc_before_save = lambda: {"parent_warehouse": old_parent, FIELD: values.get(FIELD, 0)}
		return doc

	def test_the_receiving_location_cannot_go_under_project_shelf_1(self):
		ROOM = shelf_base.ROOM
		self.assertRefused(
			lambda: shelf.check_flag(self._moved(ROOM, "Inventory - SF", PS1)), "job of its own"
		)

	def test_a_shop_bin_with_stock_cannot_go_under_it(self):
		base._bin(ITEM, BIN_A, 3)
		self.assertRefused(lambda: shelf.check_flag(self._moved(BIN_A, "Inventory - SF", PS1)), "holds stock")

	def test_an_items_bin_cannot_go_under_it(self):
		# An empty bin (the shared world keeps stock in BIN_A) that is still an item's bin.
		base._warehouse("Bin E - SF", "Bin E", parent_warehouse="Inventory - SF")
		base._rule(ITEM, "Bin E - SF")
		self.assertRefused(
			lambda: shelf.check_flag(self._moved("Bin E - SF", "Inventory - SF", PS1)), "an item's bin"
		)

	def test_an_empty_location_moves_in(self):
		base._warehouse("Spare - SF", "Spare", parent_warehouse="Inventory - SF")
		self.assertIsNone(shelf.check_flag(self._moved("Spare - SF", "Inventory - SF", PS1)))

	def test_a_bay_moved_from_one_shelf_group_to_another_is_not_checked(self):
		base._bin(ITEM, BAY_1, 4)
		self.assertIsNone(shelf.check_flag(self._moved(BAY_1, PS1, PS2)))

	def test_a_save_that_keeps_the_parent_is_never_checked(self):
		base._bin(ITEM, BIN_A, 3)
		self.assertIsNone(shelf.check_flag(self._moved(BIN_A, "Inventory - SF", "Inventory - SF")))

	def test_a_new_warehouse_under_a_shelf_group_is_never_refused(self):
		doc = base.Doc(
			"Warehouse", {"name": "PS1-Bay 6 - SF", "warehouse_name": "PS1-Bay 6", "parent_warehouse": PS1}
		)
		doc.get_doc_before_save = lambda: None
		self.assertIsNone(shelf.check_flag(doc))

	def test_before_the_field_exists_nothing_is_checked(self):
		_bays(column=False)
		base._bin(ITEM, BIN_A, 3)
		self.assertIsNone(shelf.check_flag(self._moved(BIN_A, "Inventory - SF", PS1)))


# --------------------------------------------------------------------------- the patch


class TestThePatch(unittest.TestCase):
	def setUp(self):
		_bays(ticked=False, column=False)
		STATE["singles"][(SETTINGS, "project_shelf_warehouse")] = SHELF
		STATE["singles"][(SETTINGS, "boneyard_warehouse")] = BONEYARD

	def _run(self):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			patch.execute()
		return out.getvalue()

	def _ticked(self):
		return sorted(name for name, row in base._table("Warehouse").items() if row.get(FIELD))

	def test_it_makes_the_field_and_ticks_the_shelf_and_its_groups(self):
		printed = self._run()
		self.assertIn(("Warehouse", FIELD), STATE["columns"])
		self.assertEqual(self._ticked(), sorted([SHELF, PS1, PS2]))
		self.assertIn("1. The Warehouse field: done", printed)
		self.assertIn("2. The first Project Shelf ticks: done", printed)
		self.assertEqual(shelf.warehouses(), {SHELF, BAY_1, BAY_2, BAY_3})
		self.assertFalse([e for e in STATE["errors"] if "Project Shelf locations patch" in str(e)])

	def test_it_writes_one_column_on_three_rows_and_nothing_else(self):
		self._run()
		self.assertEqual(
			sorted(STATE["set_values"]),
			sorted(
				[
					("Warehouse", SHELF, {FIELD: 1}),
					("Warehouse", PS1, {FIELD: 1}),
					("Warehouse", PS2, {FIELD: 1}),
				]
			),
		)
		self.assertEqual(base._table(TAG), {})

	def test_a_second_run_changes_nothing(self):
		self._run()
		STATE["set_values"].clear()
		printed = self._run()
		self.assertEqual(STATE["set_values"], [])
		self.assertIn("already", printed)

	def test_a_tick_removed_on_purpose_is_never_put_back(self):
		self._run()
		base._table("Warehouse")[PS2][FIELD] = 0
		self._run()
		self.assertEqual(self._ticked(), sorted([SHELF, PS1]))

	def test_a_group_named_project_shelf_that_holds_the_boneyard_is_left_alone(self):
		base._warehouse("Project Shelf Old - SF", "Project Shelf Old", is_group=1, parent_warehouse=ROOT)
		base._table("Warehouse")[BONEYARD]["parent_warehouse"] = "Project Shelf Old - SF"
		printed = self._run()
		self.assertNotIn("Project Shelf Old - SF", self._ticked())
		self.assertIn("Not ticked: Project Shelf Old - SF", printed)

	def test_a_site_with_no_shelf_ticks_nothing_and_raises_no_alarm(self):
		STATE["singles"].pop((SETTINGS, "project_shelf_warehouse"))
		for name in (PS1, PS2):
			base._table("Warehouse")[name]["warehouse_name"] = "Rack " + name[-6:]
		printed = self._run()
		self.assertEqual(self._ticked(), [])
		self.assertIn("skipped", printed)
		self.assertFalse([e for e in STATE["errors"] if "Project Shelf locations patch" in str(e)])

	def test_it_lists_the_rules_left_at_shelf_locations_and_changes_none(self):
		bay_rule = base._rule("429-030", BAY_3)
		old_rule = base._rule("401-020", SHELF)
		base._rule("401-030", BIN_A)
		base._rule("406-020", BAY_1, disable=1)
		printed = self._run()
		self.assertIn("Putaway Rules still enabled at Project Shelf locations", printed)
		self.assertIn(f"{BAY_3}: {bay_rule} (429-030)", printed)
		self.assertIn(f"{SHELF}: 1 left over from when it was Stores", printed)
		self.assertNotIn("401-030", printed)
		self.assertNotIn("406-020", printed)
		self.assertNotIn(old_rule, printed)
		self.assertEqual(base._table("Putaway Rule")[bay_rule]["disable"], 0)

	def test_a_failure_is_reported_and_never_raised(self):
		STATE["field_fails"] = True
		printed = self._run()
		self.assertIn("1. The Warehouse field: failed", printed)
		self.assertTrue(STATE["errors"])


# --------------------------------------------------------------------------- the wiring


class TestTheWiring(unittest.TestCase):
	def test_the_patch_runs_after_the_shelf_tag_cleanup(self):
		lines = [line.strip() for line in (APP / "patches.txt").read_text(encoding="utf-8").splitlines()]
		self.assertIn("erpnext_enhancements.patches.add_project_shelf_locations", lines)
		self.assertGreater(
			lines.index("erpnext_enhancements.patches.add_project_shelf_locations"),
			lines.index("erpnext_enhancements.patches.settle_project_shelf_untagged"),
		)

	def test_a_fresh_site_gets_the_field_and_every_warehouse_save_is_guarded(self):
		hooks = (APP / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"erpnext_enhancements.patches.add_project_shelf_locations.install_field"', hooks)
		self.assertIn(
			'"validate": "erpnext_enhancements.inventory_enhancements.project_shelf.check_flag"', hooks
		)

	def test_this_suite_has_its_own_ci_step(self):
		self.assertIn(
			"python -m unittest erpnext_enhancements.tests.test_project_shelf_locations -v",
			CI.read_text(encoding="utf-8"),
		)


if __name__ == "__main__":
	unittest.main()
