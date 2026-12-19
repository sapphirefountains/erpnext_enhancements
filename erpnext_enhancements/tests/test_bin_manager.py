# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free tests for the Bin Manager Desk page (v1.693.0, ER-2026-1320545).

Two halves:

* **The server.** ``bin_assignments.create_and_assign`` (a new Item made through the store run's
  quick-item path and put on the bin, in one request) and ``bin_assignments.manager_boot`` (the
  page's bins and what the caller may do), run against the **real** ``api/stock_scan.py`` and
  ``bin_assignments.py`` on ``tests/test_bin_assignments.py``'s ``frappe`` stub, reused rather
  than copied: its Putaway Rule mimics ERPNext's ``validate`` and its writes check permission
  unless ``ignore_permissions`` is passed. What it pins: the Item is inserted as the user and
  every refusal comes before it; a resend posts nothing twice; the log row is an *Assign* with
  ``created_item`` and ``needs_review``; Undo takes the item off the bin, clears the Item Default
  the save set (only while it still names the bin) and leaves the Item; the boot lists leaf bins
  only, marks the boneyard, and says what the caller may do from their permissions, not a role
  list.
* **The page.** ``scripts/test_bin_manager.mjs`` runs the page's pure module and its controller
  (``public/js/bin_manager/``) under node against a model of the v16 router: picking a bin pushes
  one entry, Back returns to the picker and Forward to the bin, dialogs push none, a deep link's
  ``frappe.route_options`` is read (and the address cleaned), the make-home box's default, which
  actions show for which permissions, and that every action calls its endpoint with a
  ``client_ref``. The static checks below pin the page's files: the roles, the namespaced CSS,
  the bundle, and the hub links.

Run: python -m unittest erpnext_enhancements.tests.test_bin_manager -v
"""

import ast
import json
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path

from erpnext_enhancements.inventory_enhancements import stock_scan_rules as rules
from erpnext_enhancements.tests import test_bin_assignments as base

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
PAGE_DIR = APP / "inventory_enhancements" / "page" / "bin_manager"
PAGE_JSON = PAGE_DIR / "bin_manager.json"
PAGE_JS = PAGE_DIR / "bin_manager.js"
PAGE_CSS = PAGE_DIR / "bin_manager.css"
BUNDLE = APP / "public" / "js" / "bin_manager.bundle.js"
LOGIC = APP / "public" / "js" / "bin_manager" / "logic.js"
VIEWS_JS = APP / "public" / "js" / "bin_manager" / "views.js"
CONTROLLER = APP / "public" / "js" / "bin_manager" / "controller.js"
HARNESS = REPO / "scripts" / "test_bin_manager.mjs"
OPS_HUB = APP / "enhancements_core" / "workspace" / "operations_hub" / "operations_hub.json"
INV_WS = (
	APP / "inventory_enhancements" / "workspace" / "inventory_enhancements" / "inventory_enhancements.json"
)
PATCH = APP / "patches" / "bin_manager_hub_links.py"
PATCHES_TXT = APP / "patches.txt"
MODULE = APP / "inventory_enhancements" / "bin_assignments.py"
API = APP / "api" / "stock_scan.py"

BIN_A, BIN_B, BONEYARD, STORES = base.BIN_A, base.BIN_B, base.BONEYARD, base.STORES
STATE = base.STATE

_ORIGINAL_INSERT = None
_ORIGINAL_SQL = None
_ORIGINAL_ERPNEXT = None
_NO_ERPNEXT = object()


def setUpModule():
	global _ORIGINAL_INSERT, _ORIGINAL_SQL, _ORIGINAL_ERPNEXT
	base.setUpModule()
	_ORIGINAL_INSERT = base.Doc.insert

	# ``create_item`` names the default company through ``erpnext.get_default_company``; the stub
	# has no erpnext, so give it the one function, answering from STATE (a test can clear it).
	_ORIGINAL_ERPNEXT = sys.modules.get("erpnext", _NO_ERPNEXT)
	erpnext = types.ModuleType("erpnext")
	erpnext.get_default_company = lambda user=None: STATE.get("default_company", base.COMPANY)
	sys.modules["erpnext"] = erpnext

	def insert(self, ignore_permissions=False):
		# ERPNext names an Item by its code and gives each Item Default row a name of its own;
		# Frappe stamps who made it and when, which a resend of create_item looks for.
		if self.doctype == "Item":
			self.name = self.item_code
			self.owner = base.FRAPPE.session.user
			self.creation = STATE["now"]
		_ORIGINAL_INSERT(self, ignore_permissions=ignore_permissions)
		if self.doctype == "Item":
			for idx, row in enumerate(self._data.get("item_defaults") or [], start=1):
				name = f"ID-{self.name}-{idx}"
				base._table("Item Default")[name] = {
					"name": name,
					"parent": self.name,
					"parenttype": "Item",
					"parentfield": "item_defaults",
					"idx": idx,
					**dict(row),
				}
		return self

	base.Doc.insert = insert

	_ORIGINAL_SQL = base.FRAPPE.db.sql

	def sql(query, values=None, as_dict=False, **kwargs):
		text = " ".join(query.split())
		if "coalesce(b.items, 0) as on_hand_items" in text:
			STATE["sql"].append(text)
			return _bin_rows_answer()
		return _ORIGINAL_SQL(query, values, as_dict=as_dict, **kwargs)

	base.FRAPPE.db.sql = sql


def tearDownModule():
	base.Doc.insert = _ORIGINAL_INSERT
	base.FRAPPE.db.sql = _ORIGINAL_SQL
	if _ORIGINAL_ERPNEXT is _NO_ERPNEXT:
		sys.modules.pop("erpnext", None)
	else:
		sys.modules["erpnext"] = _ORIGINAL_ERPNEXT
	base.tearDownModule()


def _bin_rows_answer():
	"""What ``_bin_rows``'s SQL returns, worked out from the stub's tables by its own where clause."""
	out = []
	for row in base._table("Warehouse").values():
		if row.get("is_group") or row.get("disabled") or (row.get("warehouse_type") or "") == "Transit":
			continue
		on_hand = sum(
			1
			for b in base._table("Bin").values()
			if b["warehouse"] == row["name"] and float(b.get("actual_qty") or 0) > 0
		)
		assigned = len(
			{
				r["item_code"]
				for r in base._table("Putaway Rule").values()
				if r["warehouse"] == row["name"] and not r.get("disable")
			}
		)
		out.append(
			base._dict(
				name=row["name"],
				warehouse_name=row["warehouse_name"],
				company=row["company"],
				lft=row.get("lft"),
				rgt=row.get("rgt"),
				on_hand_items=on_hand,
				assigned_items=assigned,
			)
		)
	return out


def _function(path, name):
	return next(
		n
		for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
		if isinstance(n, ast.FunctionDef) and n.name == name
	)


def _seed_quick_item_lists():
	for group, is_group in (("Fittings", 0), ("Pumps", 0), ("All Item Groups", 1)):
		base._table("Item Group")[group] = {"name": group, "is_group": is_group}
	for uom in rules.QUICK_ITEM_UOMS:
		base._table("UOM")[uom] = {"name": uom, "enabled": 1}


def _spec(**values):
	spec = {
		"item_code": "PDT-0420",
		"item_name": "FITTING, ELBOW, 2 IN",
		"item_group": "Fittings",
		"stock_uom": "Unit",
	}
	spec.update(values)
	return spec


class _Base(base._Base):
	def setUp(self):
		super().setUp()
		_seed_quick_item_lists()

	def create(self, ref=1, warehouse=BIN_A, **spec):
		return base.bins.create_and_assign(warehouse, base._ref(ref), **_spec(**spec))


class TestCreateAndAssign(_Base):
	def test_creates_the_item_as_the_user_and_puts_it_on_the_bin(self):
		out = self.create()
		item = base._table("Item")["PDT-0420"]
		self.assertEqual(
			(item["item_name"], item["is_stock_item"], item["stock_uom"]), ("FITTING, ELBOW, 2 IN", 1, "Unit")
		)
		self.assertIn(("insert", "Item", False), STATE["writes"], "as the user, never past the framework")
		(rule,) = base._rules_for("PDT-0420", BIN_A)
		self.assertEqual(rule["disable"], 0)
		log = base._log(out["log"])
		self.assertEqual(
			(log["action"], log["warehouse"], log["item_code"], log["created_item"], log["needs_review"]),
			("Assign", BIN_A, "PDT-0420", 1, 1),
		)
		changes = json.loads(log["rule_changes"])
		self.assertEqual(changes[0]["kind"], "rule")
		self.assertEqual(changes[0]["created"], 1)
		self.assertEqual(
			changes[1:],
			[{"kind": "item_default_set", "row": "ID-PDT-0420-1", "item": "PDT-0420", "warehouse": BIN_A}],
		)
		(default,) = base._table("Item Default").values()
		self.assertEqual((default["company"], default["default_warehouse"]), (base.COMPANY, BIN_A))

	def test_a_resend_posts_nothing_twice(self):
		first = self.create()
		again = self.create()
		self.assertEqual(again, {"log": first["log"], "repeated": True, "undone": False})
		self.assertEqual(len(base._table("Item")), 2, "the seeded item and the one created")
		self.assertEqual(len(base._table("Stock Scan Log")), 1)

	def test_refusals_come_before_anything_is_written(self):
		base._item("PDT-0999")
		cases = (
			({"warehouse": "Inventory - SF"}, "group of locations", None),
			({"warehouse": "Goods In Transit - SF"}, "transit", None),
			({"warehouse": BONEYARD}, "is the boneyard", None),
			({"warehouse": "Nowhere - SF"}, "no location", None),
			({"item_code": "PDT-0999"}, "already in ERPNext", None),
			({"item_code": ""}, "part or model number", None),
			({"item_name": ""}, "name for the item", None),
			({"item_group": "All Item Groups"}, "Choose a group", None),
			({"stock_uom": "Box"}, "units offered", None),
		)
		for kwargs, words, exc in cases:
			with self.subTest(**kwargs):
				base._reset()
				_seed_quick_item_lists()
				base._item("PDT-0999")
				warehouse = kwargs.pop("warehouse", BIN_A)
				with self.assertRaises(exc or base.FRAPPE.ValidationError) as caught:
					self.create(warehouse=warehouse, **kwargs)
				self.assertIn(words, str(caught.exception))
				self.assertEqual(STATE["writes"], [])
				self.assertEqual(base._table("Stock Scan Log"), {})

	def test_a_concurrent_retry_is_still_being_recorded_not_item_exists(self):
		"""A retry sent while the first attempt is mid-request: its Item insert loses on the primary
		key with Frappe's "Item X already exists". It must read as the 409 _begin_log gives a
		duplicate log row, so the page keeps the same reference and the next tap finds the first
		save, never as a refusal that would make the page mint a new one."""
		original = base.scan._quick_item

		def lost_the_race(spec, location):
			raise base.FRAPPE.DuplicateEntryError(f"Item {spec['item_code']} already exists")

		base.scan._quick_item = lost_the_race
		try:
			with self.assertRaises(base.FRAPPE.DuplicateEntryError) as caught:
				self.create()
		finally:
			base.scan._quick_item = original
		self.assertEqual(
			str(caught.exception), "This save is still being recorded. Wait a moment, then try again."
		)
		self.assertEqual(base._table("Stock Scan Log"), {})
		self.assertEqual(base._table("Putaway Rule"), {})

	def test_only_the_item_insert_is_caught(self):
		"""The catch wraps _quick_item and nothing else: a duplicate anywhere else is not this race."""
		fn = next(
			n
			for n in ast.walk(ast.parse(MODULE.read_text(encoding="utf-8")))
			if isinstance(n, ast.FunctionDef) and n.name == "create_and_assign"
		)
		tries = [n for n in ast.walk(fn) if isinstance(n, ast.Try)]
		self.assertEqual(len(tries), 1)
		self.assertEqual(
			[ast.unparse(s) for s in tries[0].body], ["created = scan._quick_item(spec, location)"]
		)
		self.assertEqual([ast.unparse(h.type) for h in tries[0].handlers], ["frappe.DuplicateEntryError"])
		self.assertNotIn(
			"DuplicateEntryError", ast.unparse(_function(API, "store_run")), "store_run unchanged"
		)

	def test_without_item_create_it_is_refused_before_anything_is_written(self):
		STATE["perm"][("Item", "create")] = False
		with self.assertRaises(base.FRAPPE.PermissionError) as caught:
			self.create()
		self.assertIn("Item Manager", str(caught.exception))
		self.assertEqual((STATE["writes"], base._table("Stock Scan Log")), ([], {}))

	def test_outside_the_gate_it_is_refused_before_anything_is_written(self):
		for setup in (base._without_item_read, lambda: STATE.update(roles=["Item Manager", "Employee"])):
			with self.subTest(setup=setup):
				base._reset()
				_seed_quick_item_lists()
				setup()
				with self.assertRaises(base.FRAPPE.PermissionError):
					self.create()
				self.assertEqual(STATE["writes"], [])
				self.assertNotIn("PDT-0420", base._table("Item"))

	def test_undo_takes_it_off_the_bin_and_the_item_stays(self):
		out = self.create()
		base.scan.undo(out["log"])
		(rule,) = base._rules_for("PDT-0420", BIN_A)
		self.assertEqual(rule["disable"], 1)
		self.assertIsNone(base._table("Item Default")["ID-PDT-0420-1"]["default_warehouse"])
		self.assertIn("PDT-0420", base._table("Item"), "the Item stays")
		self.assertEqual(base._log(out["log"])["status"], "Undone")
		self.assertIn(("Item", "PDT-0420"), STATE["cache_cleared"])

	def test_undo_leaves_a_default_somebody_changed_since(self):
		out = self.create()
		base._table("Item Default")["ID-PDT-0420-1"]["default_warehouse"] = STORES
		base.scan.undo(out["log"])
		self.assertEqual(base._table("Item Default")["ID-PDT-0420-1"]["default_warehouse"], STORES)
		self.assertEqual(base._rules_for("PDT-0420", BIN_A)[0]["disable"], 1)

	def test_a_stock_user_with_item_create_creates_and_undoes(self):
		base._as_stock_user()
		out = self.create()
		self.assertEqual(base._rules_for("PDT-0420", BIN_A)[0]["disable"], 0)
		self.assertIn(("insert", "Putaway Rule", True), STATE["writes"])
		base.scan.undo(out["log"])
		self.assertEqual(base._rules_for("PDT-0420", BIN_A)[0]["disable"], 1)

	def test_the_messages_say_the_item_was_created_and_that_it_stays(self):
		out = self.create()
		doc = base.FRAPPE.get_doc("Stock Scan Log", out["log"])
		self.assertEqual(
			base.scan._bin_message(doc, "0 Unit", "FITTING, ELBOW, 2 IN"),
			"FITTING, ELBOW, 2 IN is now on Bin A1-1-1. New item PDT-0420 created.",
		)
		self.assertEqual(
			base.scan._bin_message(doc, "0 Unit", "FITTING, ELBOW, 2 IN", undone=True),
			"Undone: FITTING, ELBOW, 2 IN is no longer on Bin A1-1-1. The new item PDT-0420 stays in ERPNext.",
		)

	def test_a_plain_assign_says_nothing_about_a_new_item(self):
		out = base.bins.assign("PDT-0001", BIN_A, base._ref(7))
		doc = base.FRAPPE.get_doc("Stock Scan Log", out["log"])
		self.assertNotIn("New item", base.scan._bin_message(doc, "0 Unit", "PART"))
		self.assertNotIn("stays", base.scan._bin_message(doc, "0 Unit", "PART", undone=True))


class TestCreateItem(_Base):
	"""The Bin Manager's *New item* with no bin chosen (v1.894.0): the same quick Item as
	create_and_assign, the same refusals before it, and nothing on any bin."""

	def create(self, **spec):
		return base.bins.create_item(**_spec(**spec))

	def test_creates_the_item_as_the_user_on_no_bin(self):
		out = self.create()
		item = base._table("Item")["PDT-0420"]
		self.assertEqual(
			(item["item_name"], item["item_group"], item["stock_uom"], item["is_stock_item"]),
			("FITTING, ELBOW, 2 IN", "Fittings", "Unit", 1),
		)
		self.assertEqual(STATE["writes"], [("insert", "Item", False)], "as the user, and nothing else")
		(default,) = base._table("Item Default").values()
		self.assertEqual((default["company"], default["default_warehouse"]), (base.COMPANY, None))
		self.assertEqual((base._table("Putaway Rule"), base._table("Stock Scan Log")), ({}, {}))
		self.assertEqual(
			out,
			{
				"item_code": "PDT-0420",
				"item_name": "FITTING, ELBOW, 2 IN",
				"repeated": False,
				"message": "Created FITTING, ELBOW, 2 IN (PDT-0420). It is on no bin yet: add it to its bin "
				"with Add existing item.",
			},
		)

	def test_a_resend_finds_the_item_its_first_request_made(self):
		self.create()
		STATE["now"] += base.datetime.timedelta(minutes=9)
		again = self.create()
		self.assertTrue(again["repeated"])
		self.assertEqual(again["item_code"], "PDT-0420")
		self.assertEqual(STATE["writes"], [("insert", "Item", False)], "one insert, not two")

	def test_anything_else_with_that_code_is_already_in_erpnext(self):
		cases = (
			("eleven minutes on", lambda: STATE.update(now=STATE["now"] + base.datetime.timedelta(minutes=11))),
			("somebody else made it", lambda: base._table("Item")["PDT-0420"].update(owner="someone@example.com")),
			("another name", None),
			("a clock behind its creation", lambda: STATE.update(now=STATE["now"] - base.datetime.timedelta(minutes=1))),
		)
		for label, change in cases:
			with self.subTest(label):
				base._reset()
				_seed_quick_item_lists()
				self.create()
				if change:
					change()
				STATE["writes"].clear()
				with self.assertRaises(base.FRAPPE.ValidationError) as caught:
					self.create(**({"item_name": "FITTING, TEE, 2 IN"} if label == "another name" else {}))
				self.assertIn("already in ERPNext", str(caught.exception))
				self.assertEqual(STATE["writes"], [])

	def test_an_item_made_on_a_bin_is_never_a_repeat(self):
		"""Same person, same name, a minute later: but create_and_assign made it, on a bin, with a
		created_item log row. Answering "on no bin yet" about it would be wrong."""
		base.bins.create_and_assign(BIN_A, base._ref(1), **_spec())
		STATE["now"] += base.datetime.timedelta(minutes=1)
		STATE["writes"].clear()
		with self.assertRaises(base.FRAPPE.ValidationError) as caught:
			self.create()
		self.assertIn("already in ERPNext", str(caught.exception))
		self.assertEqual(STATE["writes"], [])

	def test_refusals_come_before_anything_is_written(self):
		cases = (
			({"item_code": "PDT-0999"}, "already in ERPNext"),
			({"item_code": ""}, "part or model number"),
			({"item_name": ""}, "name for the item"),
			({"item_group": "All Item Groups"}, "Choose a group"),
			({"stock_uom": "Box"}, "units offered"),
		)
		for kwargs, words in cases:
			with self.subTest(**kwargs):
				base._reset()
				_seed_quick_item_lists()
				base._item("PDT-0999")
				with self.assertRaises(base.FRAPPE.ValidationError) as caught:
					self.create(**kwargs)
				self.assertIn(words, str(caught.exception))
				self.assertEqual(STATE["writes"], [])

	def test_without_item_create_it_is_refused_before_anything_is_read(self):
		STATE["perm"][("Item", "create")] = False
		with self.assertRaises(base.FRAPPE.PermissionError) as caught:
			self.create(item_code="PDT-0001")
		self.assertIn("Item Manager", str(caught.exception))
		self.assertNotIn("already", str(caught.exception), "an existing code is not told to someone who can't create")
		self.assertEqual(STATE["writes"], [])

	def test_outside_the_gate_it_is_refused_before_anything_is_written(self):
		for setup in (base._without_item_read, lambda: STATE.update(roles=["Item Manager", "Employee"])):
			with self.subTest(setup=setup):
				base._reset()
				_seed_quick_item_lists()
				setup()
				with self.assertRaises(base.FRAPPE.PermissionError):
					self.create()
				self.assertEqual(STATE["writes"], [])
				self.assertNotIn("PDT-0420", base._table("Item"))

	def test_no_default_company_is_refused_before_anything_is_written(self):
		STATE["default_company"] = None
		with self.assertRaises(base.FRAPPE.ValidationError) as caught:
			self.create()
		self.assertIn("No default company", str(caught.exception))
		self.assertEqual(STATE["writes"], [])

	def test_a_concurrent_retry_is_still_being_recorded(self):
		original = base.scan._quick_item

		def lost_the_race(spec, location):
			raise base.FRAPPE.DuplicateEntryError(f"Item {spec['item_code']} already exists")

		base.scan._quick_item = lost_the_race
		try:
			with self.assertRaises(base.FRAPPE.DuplicateEntryError) as caught:
				self.create()
		finally:
			base.scan._quick_item = original
		self.assertEqual(
			str(caught.exception), "This save is still being recorded. Wait a moment, then try again."
		)

	def test_only_the_item_insert_is_caught(self):
		tries = [n for n in ast.walk(_function(MODULE, "create_item")) if isinstance(n, ast.Try)]
		self.assertEqual(len(tries), 1)
		self.assertEqual(
			[ast.unparse(s) for s in tries[0].body], ["created = scan._quick_item(spec, location)"]
		)
		self.assertEqual([ast.unparse(h.type) for h in tries[0].handlers], ["frappe.DuplicateEntryError"])

	def test_a_stock_user_with_item_create_creates_it(self):
		base._as_stock_user()
		STATE["perm"][("Item", "create")] = True
		self.assertEqual(self.create()["item_code"], "PDT-0420")
		self.assertIn("PDT-0420", base._table("Item"))


class TestManagerBoot(_Base):
	def setUp(self):
		super().setUp()
		base._rule("PDT-0001", BIN_A)
		base._bin("PDT-0001", BIN_A, actual_qty=4)
		base._item("PDT-0002")
		base._bin("PDT-0002", BIN_A, actual_qty=0)
		base._bin("PDT-0002", BIN_B, actual_qty=2)
		base._warehouse("All Warehouses - SF", "All Warehouses", is_group=1, lft=0, rgt=100)

	def test_lists_every_usable_bin_with_its_counts_and_the_boneyard_marked(self):
		out = base.bins.manager_boot()
		names = [b["warehouse"] for b in out["bins"]]
		self.assertNotIn("Inventory - SF", names, "a group is not a bin")
		self.assertNotIn("Goods In Transit - SF", names, "nor is transit")
		by = {b["warehouse"]: b for b in out["bins"]}
		self.assertEqual((by[BIN_A]["on_hand_items"], by[BIN_A]["assigned_items"]), (1, 1))
		self.assertEqual((by[BIN_B]["on_hand_items"], by[BIN_B]["assigned_items"]), (1, 0))
		self.assertTrue(by[BONEYARD]["is_boneyard"])
		self.assertFalse(by[BIN_A]["is_boneyard"])
		self.assertEqual(by[BIN_A]["trail"], "Inventory", "the root is dropped from the trail")
		self.assertEqual(out["boneyard_warehouse"], BONEYARD)
		self.assertEqual(out["boneyard_name"], "Boneyard")
		self.assertEqual(names[:2], [BIN_A, BIN_B], "shelf-number order")

	def test_every_bin_says_what_kind_of_place_it_is(self):
		"""v1.812.0, on the real bin_views over this stub: no Project Shelf and no job sites are
		set up here, so every place is a shop bin and the boneyard is the boneyard."""
		out = base.bins.manager_boot()
		by = {b["warehouse"]: b for b in out["bins"]}
		self.assertEqual(by[BIN_A]["kind"], "shop_bin")
		self.assertEqual(by[BONEYARD]["kind"], "boneyard")
		for row in out["bins"]:
			self.assertIn("missing_items", row)
			self.assertIn("unassigned_items", row)
		self.assertEqual(by[BONEYARD]["unassigned_items"], 0, "nothing is ever assigned to the boneyard")
		self.assertIsNone(out["shelf_warehouse"])
		self.assertFalse(out["job_sites"])
		# No Project Shelf release on this stub: the page asks for no job and sends none.
		self.assertIs(out["shelf_job_moves"], False)
		self.assertIn("can_see_value", out)

	def test_the_views_data_failing_leaves_the_page_as_it_was(self):
		from erpnext_enhancements.inventory_enhancements import bin_views

		original = bin_views.decorate

		def broken(bins):
			raise RuntimeError("the views' data could not be read")

		logged = []
		original_log = base.FRAPPE.log_error
		bin_views.decorate = broken
		base.FRAPPE.log_error = lambda *a, **kw: logged.append((a, kw))
		try:
			out = base.bins.manager_boot()
		finally:
			bin_views.decorate = original
			base.FRAPPE.log_error = original_log
		self.assertEqual(len(out["bins"]), len(base.bins.manager_boot()["bins"]))
		self.assertTrue(out["can_manage"])
		self.assertNotIn("kind", out["bins"][0])
		self.assertEqual(len(logged), 1)

	def test_what_the_caller_may_do_comes_from_their_permissions(self):
		out = base.bins.manager_boot()
		self.assertEqual(
			(out["can_manage"], out["can_count"], out["can_move"], out["can_create_items"]),
			(True, True, True, True),
		)
		base._as_stock_user()
		STATE["perm"][("Item", "create")] = False
		out = base.bins.manager_boot()
		self.assertEqual(
			(out["can_manage"], out["can_count"], out["can_move"], out["can_create_items"]),
			(True, False, True, False),
		)
		base._without_item_read()
		self.assertFalse(base.bins.manager_boot()["can_manage"])

	def test_an_items_name_links_to_its_record_only_for_those_who_can_open_it(self):
		"""TASK-2026-02918: the page links an item's name to /desk/item/<code> when ``can_open_items``."""
		self.assertTrue(base.bins.manager_boot()["can_open_items"])
		STATE["perm"][("Item", "read")] = False
		self.assertFalse(base.bins.manager_boot()["can_open_items"])

	def test_the_quick_item_lists_are_the_store_runs(self):
		out = base.bins.manager_boot()
		self.assertEqual(out["uoms"], list(rules.QUICK_ITEM_UOMS))
		self.assertEqual(out["undo_window_minutes"], 30)
		self.assertTrue(out["refuse_from"])

	def test_an_unset_or_disabled_boneyard_hides_it(self):
		STATE["settings"]["boneyard_warehouse"] = None
		out = base.bins.manager_boot()
		self.assertIsNone(out["boneyard_warehouse"])
		self.assertFalse(any(b["is_boneyard"] for b in out["bins"]))
		STATE["settings"]["boneyard_warehouse"] = BONEYARD
		base._table("Warehouse")[BONEYARD]["disabled"] = 1
		self.assertIsNone(base.bins.manager_boot()["boneyard_warehouse"])

	def test_outside_the_scan_roles_it_is_refused(self):
		STATE["roles"] = ["Employee"]
		with self.assertRaises(base.FRAPPE.PermissionError):
			base.bins.manager_boot()

	def test_a_receipt_is_offered_only_to_who_may_post_one(self):
		"""v1.937.0: Add item here offers "Delivered on a purchase order" only with Purchase Receipt create and
		submit, the two api.stock_scan.add's receipt needs."""
		self.assertIs(base.bins.manager_boot()["can_receive"], True)
		STATE["perm"][("Purchase Receipt", "submit")] = False
		self.assertIs(base.bins.manager_boot()["can_receive"], False)
		STATE["perm"][("Purchase Receipt", "submit")] = True
		STATE["perm"][("Purchase Receipt", "create")] = False
		self.assertIs(base.bins.manager_boot()["can_receive"], False)


class TestAddItemHereOnTheServer(_Base):
	"""v1.937.0 (ER-2026-1360795): the server half of Add item here, on the real ``api/stock_scan.py``.

	The page saves through /stock-scan's own ``add``, ``move_here`` and ``take``. Two things changed in
	``add``: the reason given for stock on no record goes into the Stock Entry's remarks (``note``), and
	at a job's site an order line bought for another job is refused before anything is asked or posted.
	"""

	SITE_JOB = "PRJ-90001"

	def setUp(self):
		super().setUp()
		self._site_project = base.scan.job_sites.site_project
		self._price_prompt = base.scan._order_price_prompt
		self._procurement = sys.modules.get("erpnext_enhancements.api.procurement", _NO_ERPNEXT)
		self.received = []
		fake = types.ModuleType("erpnext_enhancements.api.procurement")

		def receive_order_line(line, qty, warehouse, **kwargs):
			self.received.append((line, qty, warehouse))
			return {"purchase_receipt": "MAT-PRE-0001"}

		fake.receive_order_line = receive_order_line
		sys.modules["erpnext_enhancements.api.procurement"] = fake
		# The line is priced: the order-price question is another suite's.
		base.scan._order_price_prompt = lambda *args, **kwargs: None
		for name, title in ((self.SITE_JOB, "Water Wall"), ("PRJ-80000", "Old Lobby")):
			base._table("Project")[name] = {"name": name, "project_name": title, "status": "Open"}
		for line, parent, project in (
			("poi-7", "PO-0007", self.SITE_JOB),
			("poi-8", "PO-0008", "PRJ-80000"),
			("poi-9", "PO-0009", None),
		):
			base._table("Purchase Order Item")[line] = {"name": line, "parent": parent, "project": project}

	def tearDown(self):
		base.scan.job_sites.site_project = self._site_project
		base.scan._order_price_prompt = self._price_prompt
		if self._procurement is _NO_ERPNEXT:
			sys.modules.pop("erpnext_enhancements.api.procurement", None)
		else:
			sys.modules["erpnext_enhancements.api.procurement"] = self._procurement

	def at_site(self, warehouse=BIN_A):
		"""Make ``warehouse`` the site of SITE_JOB, as job_sites answers it."""
		base.scan.job_sites.site_project = lambda name: self.SITE_JOB if name == warehouse else None

	def receive(self, line, ref=1):
		return base.scan.add("PDT-0001", BIN_A, 2, base._ref(ref), purchase_order_item=line)

	def test_the_reason_goes_into_the_entrys_remarks_as_one_clean_line(self):
		base.scan.add("PDT-0001", BIN_A, 2, base._ref(1), without_po=1, note="  left over\n from <b>the</b> job ")
		(se,) = base._vouchers("Stock Entry")
		self.assertTrue(se["remarks"].endswith("Reason given: left over from the job"), se["remarks"])
		(log,) = base._table("Stock Scan Log").values()
		self.assertEqual(log["needs_review"], 1, "still flagged for a stock manager")

	def test_without_a_reason_the_remarks_are_what_they_were(self):
		base.scan.add("PDT-0001", BIN_A, 2, base._ref(1), without_po=1)
		base.scan.add("PDT-0001", BIN_A, 2, base._ref(2), without_po=1, note="   ")
		for se in base._vouchers("Stock Entry"):
			self.assertNotIn("Reason given", se["remarks"])

	def test_at_a_site_another_jobs_line_is_refused_before_anything(self):
		self.at_site()
		self.assertRefused(
			self.receive,
			"PO-0008 was ordered for Old Lobby",
			"is the site of Water Wall",
			"Receive it in the shop or at the site of Old Lobby",
			line="poi-8",
		)
		self.assertEqual(self.received, [])
		self.assertEqual(base._table("Stock Scan Log"), {})

	def test_at_a_site_its_own_jobs_line_and_a_line_for_no_job_are_received(self):
		self.at_site()
		self.receive("poi-7", ref=1)
		self.receive("poi-9", ref=2)
		self.assertEqual(self.received, [("poi-7", 2.0, BIN_A), ("poi-9", 2.0, BIN_A)])

	def test_anywhere_else_any_line_is_received_as_before(self):
		self.receive("poi-8")
		self.assertEqual(self.received, [("poi-8", 2.0, BIN_A)])

	def test_the_site_is_checked_before_the_price_is_asked(self):
		"""A line the site will refuse must not first ask what it cost (and make purchasing a ToDo)."""
		asked = []
		base.scan._order_price_prompt = lambda *args, **kwargs: asked.append(args)
		self.at_site()
		with self.assertRaises(base.FRAPPE.ValidationError):
			self.receive("poi-8")
		self.assertEqual(asked, [])

	def test_the_endpoints_the_door_saves_through_are_posts(self):
		source = API.read_text(encoding="utf-8")
		for name in ("add", "move_here", "take"):
			with self.subTest(endpoint=name):
				self.assertRegex(source, rf'@frappe\.whitelist\(methods=\["POST"\]\)\ndef {name}\(')


# --------------------------------------------------------------------------- the page


def _code(path):
	"""Comments stripped: an absence assertion must not be satisfied by its own explanation."""
	src = re.sub(r"/\*[\s\S]*?\*/", "", path.read_text(encoding="utf-8"))
	return "\n".join(line for line in src.splitlines() if not line.strip().startswith("//"))


@unittest.skipUnless(shutil.which("node"), "node is not on PATH")
class TestThePageUnderNode(unittest.TestCase):
	def test_the_page_harness_passes(self):
		result = subprocess.run(
			[shutil.which("node"), str(HARNESS)], capture_output=True, text=True, timeout=300, cwd=REPO
		)
		output = (result.stdout + result.stderr)[-6000:]
		self.assertEqual(result.returncode, 0, output)
		self.assertIn("checks passed", result.stdout, output)
		self.assertNotIn("FAIL", result.stdout, output)

	def test_the_page_script_parses(self):
		result = subprocess.run(
			[shutil.which("node"), "--check", str(PAGE_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(result.returncode, 0, result.stderr)


class TestAStockedItemIsOneWithARule(unittest.TestCase):
	"""v1.732.0: the Stock Scan store run reads an item as *stocked* when it has a reorder rule, level 0
	included (a rule that reorders when the item runs out, allowed since v1.728.0). It asked for a level
	above 0, so that item was offered "Not something we stock". Run for real on SQLite
	(tests/sqlite_sql_helper.py); the KPI half of the same fix is tests/test_reorder_rule_counts.py."""

	def setUp(self):
		from erpnext_enhancements.tests import sqlite_sql_helper as sqlite_sql

		conn = sqlite_sql.connect(
			"create table `tabItem Reorder` (parent text, parenttype text, warehouse text, "
			"warehouse_reorder_level real, warehouse_reorder_qty real)"
		)
		conn.executemany(
			"insert into `tabItem Reorder` values (?, ?, 'Bin A', ?, ?)",
			[
				("AT-ZERO", "Item", 0, 12),
				("LEVEL-ONLY", "Item", 4, 0),
				("BOTH", "Item", 4, 10),
				("NEITHER", "Item", 0, 0),
				("NULLS", "Item", None, None),
				("OTHER-PARENT", "Warehouse", 5, 5),
			],
		)
		self._sql = base.FRAPPE.db.sql
		self._conn = conn
		base.FRAPPE.db.sql = sqlite_sql.sql_for(conn, strict=True)

	def tearDown(self):
		base.FRAPPE.db.sql = self._sql
		self._conn.close()

	def test_a_rule_at_level_zero_with_a_quantity_is_a_rule(self):
		self.assertTrue(base.scan._has_reorder_rule("AT-ZERO"))

	def test_a_level_alone_still_is(self):
		self.assertTrue(base.scan._has_reorder_rule("LEVEL-ONLY"))
		self.assertTrue(base.scan._has_reorder_rule("BOTH"))

	def test_no_rule_no_numbers_or_someone_elses_table_is_not(self):
		for item in ("NEITHER", "NULLS", "OTHER-PARENT", "NO-SUCH-ITEM"):
			with self.subTest(item=item):
				self.assertFalse(base.scan._has_reorder_rule(item))

	def test_the_level_shown_on_the_card_is_unchanged(self):
		# the card and the log line still show the level; the rule at 0 shows 0 and has_reorder_rule 1
		self.assertEqual(base.scan._reorder_level("AT-ZERO"), 0)
		self.assertEqual(base.scan._reorder_level("BOTH"), 4)

	def test_the_item_card_carries_the_flag(self):
		src = (APP / "api" / "stock_scan.py").read_text(encoding="utf-8")
		self.assertIn('"has_reorder_rule": cint(_has_reorder_rule(item.name)),', src)


BOARD = APP / "inventory_enhancements" / "reorder_board.py"
BOARD_PAGE_JSON = APP / "inventory_enhancements" / "page" / "reorder_board" / "reorder_board.json"
SCANNER_AUDIT_JS = APP / "inventory_enhancements" / "page" / "inventory_scanner_audit" / "inventory_scanner_audit.js"


def _board_roles():
	"""``reorder_board.BOARD_ROLES``, read with ast (the module imports frappe)."""
	for node in ast.parse(BOARD.read_text(encoding="utf-8")).body:
		if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "BOARD_ROLES" for t in node.targets):
			return tuple(ast.literal_eval(node.value))
	raise AssertionError("BOARD_ROLES not found")


class TestTheReorderBoardLink(unittest.TestCase):
	"""v1.732.0: the Bin Manager and the Inventory Scanner Audit link to the Reorder Board, for the roles
	that may open it. The behaviour (role-gated, one history entry, Back returns, no focus taken) runs
	under node in scripts/test_bin_manager.mjs and scripts/test_desk_page_history.js; these pin what a
	node stand-in cannot: that the role lists in the two pages are the board's own."""

	PAGES = {
		"bin_manager.js": (PAGE_JS, r"const BM_BOARD_ROLES = (\[[^\]]*\]);", "BM_BOARD_ROUTE"),
		"inventory_scanner_audit.js": (SCANNER_AUDIT_JS, r"const ISA_BOARD_ROLES = (\[[^\]]*\]);", "ISA_BOARD_ROUTE"),
	}

	def test_each_page_names_the_boards_roles_and_no_others(self):
		wanted = set(_board_roles())
		self.assertGreaterEqual(len(wanted), 4)
		for name, (path, pattern, _route) in self.PAGES.items():
			with self.subTest(page=name):
				match = re.search(pattern, path.read_text(encoding="utf-8"))
				self.assertIsNotNone(match, f"{name} has no board role list")
				listed = set(json.loads(match.group(1).replace("'", '"')))
				self.assertEqual(listed, wanted)

	def test_the_boards_own_page_admits_the_same_roles(self):
		page = json.loads(BOARD_PAGE_JSON.read_text(encoding="utf-8"))
		self.assertEqual({r["role"] for r in page["roles"]}, set(_board_roles()))

	def test_the_link_routes_to_the_board_and_reads_no_settings(self):
		for name, (path, _pattern, route) in self.PAGES.items():
			with self.subTest(page=name):
				code = _code(path)
				self.assertRegex(code, rf"{route} = ['\"]reorder-board['\"];")
				self.assertIn(f"frappe.set_route({route})", code)
				self.assertIn("frappe.user.has_role(role)", code)
				# a Settings Single read from desk JS is "No permission" for anyone but a System Manager
				self.assertNotIn("get_single_value", code)
				self.assertNotRegex(code, r"frappe\.db\.get_value\(\s*['\"][A-Za-z ]*Settings")

	def test_the_scanner_audit_button_takes_no_focus(self):
		code = _code(SCANNER_AUDIT_JS)
		self.assertIn("this.$board.on('mousedown', (e) => e.preventDefault());", code)
		# the button is only ever shown after the role check, never unconditionally
		self.assertIn("this.$board.toggle(isa_can_open_board());", code)

	def test_the_page_script_parses(self):
		if not shutil.which("node"):
			self.skipTest("node is not on PATH")
		for path in (PAGE_JS, SCANNER_AUDIT_JS):
			result = subprocess.run([shutil.which("node"), "--check", str(path)], capture_output=True, text=True, timeout=60)
			self.assertEqual(result.returncode, 0, result.stderr)


class TestThePageFiles(unittest.TestCase):
	def test_the_page_is_for_the_people_who_use_stock_scan(self):
		page = json.loads(PAGE_JSON.read_text(encoding="utf-8"))
		self.assertEqual((page["name"], page["page_name"]), ("bin-manager", "bin-manager"))
		self.assertEqual(page["module"], "Inventory Enhancements")
		self.assertEqual(page["standard"], "Yes")
		self.assertEqual({r["role"] for r in page["roles"]}, set(rules.SCAN_ROLES))

	def test_no_workspace_has_the_pages_slug(self):
		for path in APP.glob("*/workspace/*/*.json"):
			name = json.loads(path.read_text(encoding="utf-8")).get("name") or ""
			with self.subTest(workspace=name):
				self.assertNotEqual(name.lower().replace(" ", "-"), "bin-manager")

	def test_every_css_selector_is_namespaced(self):
		css = re.sub(r"/\*[\s\S]*?\*/", "", PAGE_CSS.read_text(encoding="utf-8"))
		selectors = []
		for block in re.findall(r"([^{}]+)\{[^{}]*\}", re.sub(r"@media[^{]+\{", "", css)):
			selectors += [s.strip() for s in block.split(",") if s.strip()]
		self.assertTrue(selectors)
		for selector in selectors:
			with self.subTest(selector=selector):
				self.assertTrue(
					re.match(r"^(\[data-theme=\"dark\"\]\s+)?\.bm-", selector),
					f"{selector!r} is not namespaced",
				)

	def test_the_page_loads_bundles_never_a_raw_assets_path(self):
		code = _code(PAGE_JS)
		self.assertIn('"bin_manager.bundle.js"', code)
		self.assertNotIn("/assets/", code)
		self.assertIn("window.sf_bin_manager", BUNDLE.read_text(encoding="utf-8"))

	def test_the_page_never_reads_a_settings_single_or_calls_frappe_dialogs(self):
		code = _code(PAGE_JS) + _code(CONTROLLER) + _code(LOGIC) + _code(VIEWS_JS)
		self.assertNotRegex(code, r"get_single_value|Inventory Scanner Settings|frappe\.db\.get_value")
		self.assertNotIn("frappe.call(", code, "every request goes through the quiet sf_kit call")
		self.assertNotIn("location.search", code, "route_options, never only the query string")

	def test_every_endpoint_the_page_names_exists_and_is_whitelisted(self):
		code = _code(LOGIC)
		sources = {
			"erpnext_enhancements.inventory_enhancements.bin_assignments.": (
				APP / "inventory_enhancements" / "bin_assignments.py"
			).read_text(encoding="utf-8"),
			"erpnext_enhancements.api.stock_scan.": (APP / "api" / "stock_scan.py").read_text(
				encoding="utf-8"
			),
		}
		sources["erpnext_enhancements.inventory_enhancements.bin_views."] = (
			APP / "inventory_enhancements" / "bin_views.py"
		).read_text(encoding="utf-8")
		prefixes = {
			"BA": "erpnext_enhancements.inventory_enhancements.bin_assignments.",
			"SCAN": "erpnext_enhancements.api.stock_scan.",
			"VIEWS": "erpnext_enhancements.inventory_enhancements.bin_views.",
		}
		found = re.findall(r'(BA|SCAN|VIEWS) \+ "(\w+)"', code)
		self.assertGreaterEqual(len(found), 18)
		# The two reads a move onto or off the Project Shelf makes: who holds the item, and a job by name.
		self.assertIn(("SCAN", "get_item"), found)
		self.assertIn(("SCAN", "search_projects"), found)
		self.assertEqual(
			sorted(name for prefix, name in found if prefix == "VIEWS"),
			["item_locations", "problems", "project_index", "project_view"],
		)
		self.assertIn(("SCAN", "job_site"), found, "By project opens a job's site before the first move to it")
		for prefix, name in found:
			module = prefixes[prefix]
			with self.subTest(endpoint=name):
				self.assertRegex(sources[module], rf"@frappe\.whitelist\([^)]*\)\ndef {name}\(")

	def test_a_filter_is_written_in_place_and_a_view_is_a_route(self):
		"""The operations manager's rule, read from the source: the page's only history write of its own is a
		replaceState, the tabs go through the router, and the views module is in the bundle."""
		page = _code(PAGE_JS)
		self.assertIn("window.history.replaceState(", page)
		self.assertNotIn("pushState(", page + _code(CONTROLLER))
		self.assertIn("this.ctl.open_tab(", page)
		bundle = BUNDLE.read_text(encoding="utf-8")
		self.assertIn('import * as views from "./bin_manager/views.js";', bundle)
		self.assertIn("{ version: VERSION, Controller, views }", bundle)


class TestWhereToFindIt(unittest.TestCase):
	def _links(self, path):
		return json.loads(path.read_text(encoding="utf-8"))

	def test_the_operations_hub_links_it(self):
		hub = self._links(OPS_HUB)
		self.assertIn(
			{"label": "Bin Manager", "type": "URL", "url": "/desk/bin-manager"},
			[{k: s.get(k) for k in ("label", "type", "url")} for s in hub["shortcuts"]],
		)
		content = json.loads(hub["content"])
		self.assertIn("Bin Manager", [b["data"].get("shortcut_name") for b in content])
		self._in_card(hub, "Inventory")
		self.assertGreaterEqual(hub["modified"], "2026-10-14 13:00")

	def test_the_inventory_workspace_links_it(self):
		ws = self._links(INV_WS)
		self._in_card(ws, "Counts")
		self.assertGreaterEqual(ws["modified"], "2026-10-14 13:00")

	def _in_card(self, ws, card):
		links = ws["links"]
		start = next(i for i, l in enumerate(links) if l["type"] == "Card Break" and l["label"] == card)
		rest = links[start + 1 :]
		end = next((i for i, l in enumerate(rest) if l["type"] == "Card Break"), len(rest))
		members = rest[:end]
		self.assertIn(
			("Bin Manager", "bin-manager", "Page"),
			[(l["label"], l.get("link_to"), l.get("link_type")) for l in members],
		)
		self.assertEqual(links[start]["link_count"], len(members))

	def test_the_patch_lands_both_files_and_is_registered(self):
		text = PATCH.read_text(encoding="utf-8")
		self.assertIn('"operations_hub"', text)
		self.assertIn('"inventory_enhancements"', text)
		self.assertIn("force=True", text)
		lines = [line.strip() for line in PATCHES_TXT.read_text(encoding="utf-8").splitlines()]
		self.assertIn("erpnext_enhancements.patches.bin_manager_hub_links", lines)
		self.assertGreater(
			lines.index("erpnext_enhancements.patches.bin_manager_hub_links"),
			lines.index("[post_model_sync]"),
		)


if __name__ == "__main__":
	unittest.main()
