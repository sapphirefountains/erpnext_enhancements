"""Bench-free tests for changing a submitted Purchase Order's rate and warehouse (ER-2026-1360779).

TASK-2026-03329. Two halves:

* ``po_line_edit_rules`` -- every judgement and sentence, no Frappe: what a client may send, which
  orders are locked, the billed and received refusals, the "stranded receipt" refusal that mirrors
  ERPNext's maintain-same-rate Stop, the Project Shelf refusal for an Overhead line, the order's Set
  Target Warehouse, and the Comment.
* ``api/po_line_edit`` on a minimal ``frappe`` and ``erpnext`` stand-in: that a warehouse move saves
  the order the way Update Items does and recounts the Bin at **both** places with ERPNext's own
  functions; that a rate goes through ERPNext's own ``update_child_qty_rate`` with every line sent;
  that any refusal writes nothing; that ERPNext's own refusals pass through in its words and anything
  else becomes one sentence; and that the endpoints declare their HTTP methods.

What it cannot see: ERPNext really recalculating a submitted order, Frappe writing the Version row,
and the Bin figures on a real database. Those were read at erpnext/frappe v16.61.0 and are written in
the module docstrings; a bench proves them.

The stand-ins are installed in ``setUpModule`` (execution time, not import), so they never fool the
bench-only suites' ``import frappe`` skip-guards.

Run: python -m unittest erpnext_enhancements.tests.test_po_line_edit -v
"""

import ast
import json
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP = REPO_ROOT / "erpnext_enhancements"
HOOKS = APP / "hooks.py"
CI = REPO_ROOT / ".github" / "workflows" / "ci-suites.yml"
API_FILE = APP / "api" / "po_line_edit.py"
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

from erpnext_enhancements import po_line_edit_rules as rules

API = "erpnext_enhancements.api.po_line_edit"
STUBBED = (
	"frappe",
	"frappe.utils",
	"erpnext",
	"erpnext.stock",
	"erpnext.stock.utils",
	"erpnext.stock.stock_balance",
	"erpnext.controllers",
	"erpnext.controllers.accounts_controller",
	"erpnext_enhancements.procurement_project",
	"erpnext_enhancements.inventory_enhancements.project_shelf",
)
api = None
F = None

ORDER = "PUR-ORD-2026-00099"
COMPANY = "Test Company"
SHELF = "Project Shelf - TC"
OLD_WH = "Stores - TC"
NEW_WH = "Shop Bin A - TC"
BAY = "PS1-A - TC"
STAMP = "2026-12-01 08:00:00.000001"


class _Thrown(Exception):
	"""What the stand-in ``frappe.throw`` raises unless an exception class is given."""


class ValidationError(Exception):
	pass


class PermissionError_(Exception):
	pass


def money(value):
	return f"${float(value):,.2f}"


# --------------------------------------------------------------------------- pure rules


class TestParseChanges(unittest.TestCase):
	def test_a_clean_list_keeps_only_the_three_keys(self):
		out, problems = rules.parse_changes(
			[{"name": "L1", "rate": "12.5", "warehouse": " W1 ", "qty": 99, "project": "X"}]
		)
		self.assertEqual(problems, [])
		self.assertEqual(out, [{"name": "L1", "rate": 12.5, "warehouse": "W1"}])

	def test_not_a_list(self):
		self.assertEqual(rules.parse_changes({"name": "L1"}), ([], ["Nothing to change was sent."]))
		self.assertEqual(rules.parse_changes(None)[1], ["Nothing to change was sent."])

	def test_a_line_named_twice_is_a_problem(self):
		_out, problems = rules.parse_changes([{"name": "L1", "rate": 1}, {"name": "L1", "rate": 2}])
		self.assertEqual(problems, ["Line L1 was sent twice."])

	def test_a_rate_that_is_not_a_number(self):
		for bad in ("abc", True, float("nan"), float("inf"), [], {}):
			_out, problems = rules.parse_changes([{"name": "L1", "rate": bad}])
			self.assertEqual(problems, ["The rate sent for line L1 is not a number."], bad)

	def test_a_blank_warehouse_is_a_problem_not_a_clear(self):
		_out, problems = rules.parse_changes([{"name": "L1", "warehouse": "  "}])
		self.assertEqual(problems, ["The warehouse sent for line L1 is blank."])

	def test_a_change_with_nothing_in_it_is_dropped(self):
		self.assertEqual(rules.parse_changes([{"name": "L1"}, {"name": "L2", "rate": None}]), ([], []))

	def test_unnamed_and_non_dict_entries(self):
		_out, problems = rules.parse_changes(["L1", {"rate": 3}])
		self.assertEqual(
			problems,
			["One of the changes sent is not a line.", "One of the changes sent does not name its line."],
		)

	def test_a_cap_on_how_many(self):
		out, problems = rules.parse_changes(
			[{"name": f"L{i}", "rate": 1} for i in range(rules.MAX_CHANGES + 1)]
		)
		self.assertEqual(out, [])
		self.assertIn("Too many lines at once", problems[0])


class TestOrderRefusal(unittest.TestCase):
	def order(self, docstatus=1, status="To Receive and Bill"):
		return {"name": ORDER, "docstatus": docstatus, "status": status}

	def test_open_orders_pass(self):
		for status in ("To Receive and Bill", "To Bill", "To Receive"):
			self.assertIsNone(rules.order_refusal(self.order(status=status)), status)

	def test_a_draft_is_edited_on_its_form(self):
		self.assertIn("still a draft", rules.order_refusal(self.order(docstatus=0, status="Draft")))

	def test_canceled_with_one_l(self):
		self.assertEqual(
			rules.order_refusal(self.order(docstatus=2, status="Cancelled")),
			f"Purchase Order {ORDER} is canceled, so its lines cannot change.",
		)

	def test_locked_statuses(self):
		for status in ("Closed", "On Hold", "Delivered", "Completed"):
			self.assertEqual(
				rules.order_refusal(self.order(status=status)),
				f"Purchase Order {ORDER} is {status}, so its lines cannot change.",
			)


class TestSameRateStop(unittest.TestCase):
	PROD = {
		"maintain_same_rate": "1",
		"maintain_same_rate_action": "Stop",
		"role_to_override_stop_action": None,
	}

	def test_prod_settings_stop(self):
		# Read on prod 2026-12-01: on, Stop, no override role.
		self.assertTrue(rules.stop_applies(self.PROD, ["PO Creator"]))

	def test_warn_or_off_never_stops(self):
		self.assertFalse(rules.stop_applies({**self.PROD, "maintain_same_rate_action": "Warn"}))
		self.assertFalse(rules.stop_applies({**self.PROD, "maintain_same_rate": "0"}))
		self.assertFalse(rules.stop_applies({}))
		self.assertFalse(rules.stop_applies(None))

	def test_the_override_role_is_erpnexts_own_way_past(self):
		settings = {**self.PROD, "role_to_override_stop_action": "Accounts Manager"}
		self.assertFalse(rules.stop_applies(settings, ["Accounts Manager"]))
		self.assertTrue(rules.stop_applies(settings, ["PO Creator"]))

	def test_erpnexts_tolerance(self):
		receipts = [
			{"parent": "PR-1", "rate": 10.0},
			{"parent": "PR-2", "rate": 10.004},
			{"parent": "PR-1", "rate": 9},
		]
		self.assertEqual(rules.stranded_receipts(10.0, receipts, 2), ["PR-1"])
		self.assertEqual(rules.stranded_receipts(10.009, [{"parent": "PR-3", "rate": 10.0}], 3), [])
		self.assertEqual(rules.stranded_receipts(10.01, [{"parent": "PR-3", "rate": 10.0}], 2), ["PR-3"])


def _row(**values):
	base = {
		"name": "L1",
		"idx": 1,
		"item_code": "TST-PUMP",
		"rate": 10.0,
		"warehouse": OLD_WH,
		"received_qty": 0,
		"returned_qty": 0,
		"billed_amt": 0,
		"delivered_by_supplier": 0,
		"project": "PRJ-1",
	}
	base.update(values)
	return base


class TestRateProblem(unittest.TestCase):
	def test_negative(self):
		self.assertEqual(rules.rate_problem(_row(), -1), "Row 1 (TST-PUMP): a rate can't be negative.")

	def test_zero_is_a_price_erpnext_allows(self):
		self.assertIsNone(rules.rate_problem(_row(), 0))

	def test_billed_lines_keep_their_price(self):
		text = rules.rate_problem(_row(billed_amt=40), 12, currency_text=money)
		self.assertEqual(
			text,
			"Row 1 (TST-PUMP): already billed ($40.00), so its rate stays as billed. Correct the price on "
			"the Purchase Invoice.",
		)

	def test_a_receipt_at_another_rate_is_stranded_under_stop(self):
		receipts = [{"parent": "MAT-PRE-1", "rate": 10.0}]
		text = rules.rate_problem(_row(received_qty=4), 12, receipts, stop=True, currency_text=money)
		self.assertIn("received on MAT-PRE-1 at $10.00", text)
		self.assertIn("cancel the receipt, change the rate here, then receive it again", text)

	def test_a_receipt_at_the_new_rate_passes(self):
		receipts = [{"parent": "MAT-PRE-1", "rate": 12.0}]
		self.assertIsNone(rules.rate_problem(_row(received_qty=4, rate=10), 12, receipts, stop=True))

	def test_without_stop_a_received_line_may_change_as_erpnext_allows(self):
		receipts = [{"parent": "MAT-PRE-1", "rate": 10.0}]
		self.assertIsNone(rules.rate_problem(_row(received_qty=4), 12, receipts, stop=False))


class TestWarehouseProblem(unittest.TestCase):
	PLACE = {"is_group": 0, "disabled": 0, "wrong_company": False}

	def test_ok(self):
		self.assertIsNone(rules.warehouse_problem(_row(), NEW_WH, self.PLACE))

	def test_received_or_returned(self):
		for values in ({"received_qty": 1}, {"returned_qty": 1}):
			text = rules.warehouse_problem(_row(**values), NEW_WH, self.PLACE)
			self.assertEqual(
				text,
				f"Row 1 (TST-PUMP): already received, so the goods are in {OLD_WH}. Its warehouse can't "
				"change now; move the goods with a stock transfer instead.",
			)

	def test_drop_ship_and_subcontracted(self):
		self.assertIn(
			"drop-shipped", rules.warehouse_problem(_row(delivered_by_supplier=1), NEW_WH, self.PLACE)
		)
		self.assertIn(
			"subcontracted order", rules.warehouse_problem(_row(), NEW_WH, self.PLACE, subcontracted=True)
		)

	def test_the_place_itself(self):
		self.assertIn(
			"there is no warehouse called Nowhere", rules.warehouse_problem(_row(), "Nowhere", None)
		)
		self.assertIn(
			"belongs to another company",
			rules.warehouse_problem(_row(), NEW_WH, {**self.PLACE, "wrong_company": True}),
		)
		self.assertIn(
			"is a group of warehouses", rules.warehouse_problem(_row(), NEW_WH, {**self.PLACE, "is_group": 1})
		)
		self.assertIn("is disabled", rules.warehouse_problem(_row(), NEW_WH, {**self.PLACE, "disabled": 1}))

	def test_overhead_never_goes_to_the_shelf(self):
		text = rules.warehouse_problem(_row(), SHELF, self.PLACE, overhead_shelf=True)
		self.assertIn(f"Overhead stock never goes on the Project Shelf ({SHELF})", text)


class TestLocks(unittest.TestCase):
	def test_rate_lock(self):
		self.assertEqual(rules.rate_lock(_row()), "")
		self.assertEqual(
			rules.rate_lock(_row(billed_amt=1)), "billed already, so the price is the invoice's now."
		)
		self.assertIn(
			"Cancel the receipt first", rules.rate_lock(_row(received_qty=1), [{"parent": "PR"}], stop=True)
		)
		self.assertEqual(rules.rate_lock(_row(received_qty=1), [{"parent": "PR"}], stop=False), "")

	def test_warehouse_lock(self):
		self.assertEqual(rules.warehouse_lock(_row()), "")
		self.assertIn("received already", rules.warehouse_lock(_row(received_qty=2)))
		self.assertIn("drop-shipped", rules.warehouse_lock(_row(delivered_by_supplier=1)))
		self.assertIn("Subcontracting Order", rules.warehouse_lock(_row(), subcontracted=True))


class TestPlan(unittest.TestCase):
	def facts(self, **values):
		base = {
			"precision": 2,
			"stop": True,
			"receipts": {},
			"places": {NEW_WH: {"is_group": 0, "disabled": 0, "wrong_company": False}},
			"subcontracted": False,
			"overhead_shelf": {},
			"currency_text": money,
		}
		base.update(values)
		return base

	def rows(self):
		return [
			_row(),
			_row(name="L2", idx=2, item_code="TST-PIPE", rate=3.0, received_qty=5),
			_row(name="L3", idx=3, item_code="TST-NOZ", rate=7.0, billed_amt=7),
		]

	def test_a_rate_and_a_move(self):
		changes = [{"name": "L1", "rate": 11.004, "warehouse": NEW_WH}]
		plan, problems = rules.plan(self.rows(), changes, self.facts())
		self.assertEqual(problems, [])
		self.assertEqual(plan, {"rates": {"L1": 11.0}, "moves": {"L1": (OLD_WH, NEW_WH)}})

	def test_a_value_the_line_already_has_is_no_change(self):
		changes = [{"name": "L1", "rate": 10.001, "warehouse": OLD_WH}, {"name": "L3", "rate": 7}]
		self.assertEqual(rules.plan(self.rows(), changes, self.facts()), ({"rates": {}, "moves": {}}, []))

	def test_any_problem_refuses_and_every_line_is_named(self):
		changes = [
			{"name": "L1", "rate": 11},
			{"name": "L2", "warehouse": NEW_WH},
			{"name": "L3", "rate": 8},
			{"name": "ELSEWHERE", "rate": 1},
		]
		_plan, problems = rules.plan(self.rows(), changes, self.facts())
		self.assertEqual(len(problems), 3)
		self.assertTrue(problems[0].startswith("Row 2 (TST-PIPE): already received"))
		self.assertTrue(problems[1].startswith("Row 3 (TST-NOZ): already billed ($7.00)"))
		self.assertEqual(problems[2], "Line ELSEWHERE is not on this order.")

	def test_a_received_lines_rate_under_stop(self):
		facts = self.facts(receipts={"L2": [{"parent": "MAT-PRE-9", "rate": 3.0}]})
		_plan, problems = rules.plan(self.rows(), [{"name": "L2", "rate": 3.5}], facts)
		self.assertIn("received on MAT-PRE-9 at $3.00", problems[0])

	def test_the_overhead_shelf_fact_reaches_the_rule(self):
		facts = self.facts(places={SHELF: {"is_group": 0, "disabled": 0}}, overhead_shelf={"L1": {SHELF}})
		_plan, problems = rules.plan(self.rows(), [{"name": "L1", "warehouse": SHELF}], facts)
		self.assertIn("Overhead stock never goes on the Project Shelf", problems[0])


class TestHeaderTarget(unittest.TestCase):
	def test_follows_when_the_whole_order_moved_from_it(self):
		self.assertEqual(rules.header_target_after(OLD_WH, [NEW_WH, NEW_WH], [OLD_WH]), NEW_WH)

	def test_stays_when_lines_differ(self):
		self.assertEqual(rules.header_target_after(OLD_WH, [NEW_WH, OLD_WH], [OLD_WH]), OLD_WH)

	def test_stays_when_it_was_not_where_they_moved_from(self):
		self.assertEqual(rules.header_target_after("Other - TC", [NEW_WH], [OLD_WH]), "Other - TC")

	def test_blank_stays_blank(self):
		self.assertEqual(rules.header_target_after(None, [NEW_WH], [OLD_WH]), "")


class TestComment(unittest.TestCase):
	def test_names_each_line_from_and_to(self):
		text = rules.change_comment(
			"Test Buyer",
			[
				{
					"idx": 1,
					"item_code": "TST-PUMP",
					"rate": ("$10.00", "$11.00"),
					"warehouse": (OLD_WH, NEW_WH),
				},
				{"idx": 3, "item_code": "TST-NOZ", "warehouse": ("", NEW_WH)},
			],
		)
		self.assertEqual(
			text,
			f"Test Buyer changed this submitted order: row 1 (TST-PUMP) rate $10.00 → $11.00 and warehouse "
			f"{OLD_WH} → {NEW_WH}; row 3 (TST-NOZ) warehouse none → {NEW_WH}.",
		)

	def test_nothing_changed_is_no_comment(self):
		self.assertEqual(rules.change_comment("Test Buyer", [{"idx": 1, "item_code": "X"}]), "")


class TestSentences(unittest.TestCase):
	def test_no_write_names_the_role(self):
		self.assertIn("PO Creator", rules.no_write_sentence(ORDER))

	def test_requester(self):
		text = rules.requester_sentence(ORDER, ["MAT-MR-1"])
		self.assertTrue(
			text.startswith(f"You raised Material Request MAT-MR-1, which Purchase Order {ORDER} fills")
		)
		self.assertIn(
			"Material Requests MAT-MR-1, MAT-MR-2", rules.requester_sentence(ORDER, ["MAT-MR-1", "MAT-MR-2"])
		)


# --------------------------------------------------------------------------- the endpoint, stubbed


class _Flags(types.SimpleNamespace):
	pass


class _Row(types.SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class _Order:
	"""A submitted Purchase Order as the endpoint reads and writes it."""

	def __init__(self, items, **values):
		self.name = ORDER
		self.doctype = "Purchase Order"
		self.docstatus = 1
		self.status = "To Receive and Bill"
		self.company = COMPANY
		self.currency = "USD"
		self.set_warehouse = OLD_WH
		self.is_subcontracted = 0
		self.items = [_Row(**{"modified": STAMP, **item}) for item in items]
		self.flags = _Flags()
		self.onload = {}
		self.__dict__.update(values)

	def set_onload(self, key, value):
		self.onload[key] = value

	def get(self, key, default=None):
		return getattr(self, key, default)

	def save(self):
		F.calls.append(
			(
				"save",
				self.flags.__dict__.get("ignore_validate_update_after_submit"),
				[(r.name, r.warehouse) for r in self.items],
			)
		)
		F.saved_warehouses = {r.name: r.warehouse for r in self.items}
		if F.SAVE_RAISES:
			raise F.SAVE_RAISES

	def update_ordered_qty(self, po_item_rows=None):
		F.calls.append(("update_ordered_qty", sorted(po_item_rows or [])))

	def add_comment(self, comment_type, text):
		F.calls.append(("comment", comment_type, text))


def _install_stubs():
	frappe = types.ModuleType("frappe")
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError_
	frappe.session = types.SimpleNamespace(user="buyer@example.com")
	frappe.calls = []
	frappe.thrown = []
	frappe.logged = []
	frappe.log_kwargs = []
	frappe.WRITE = True
	frappe.READ = True
	frappe.ROLES = ["PO Creator"]
	frappe.SETTINGS = {
		("Buying Settings", "maintain_same_rate"): "1",
		("Buying Settings", "maintain_same_rate_action"): "Stop",
		("Buying Settings", "role_to_override_stop_action"): None,
		("ERPNext Enhancements Settings", "po_sod_enforcement_enabled"): 0,
	}
	frappe.TABLES = {}
	frappe.ITEMS_STOCK = {"TST-PUMP": 1, "TST-PIPE": 1, "TST-SVC": 0}
	frappe.ORDER = None
	frappe.SAVE_RAISES = None
	frappe.UPDATE_RAISES = None
	frappe.saved_warehouses = {}

	def whitelist(methods=None, **kw):
		def wrap(fn):
			fn._methods = methods
			return fn

		return wrap

	def throw(message, exc=None, title=None, **kw):
		frappe.thrown.append((message, title))
		raise (exc or _Thrown)(message)

	def get_doc(doctype, name=None):
		assert doctype == "Purchase Order", doctype
		if name != ORDER:
			raise ValidationError(f"Purchase Order {name} not found")
		frappe.calls.append(("get_doc", name))
		return frappe.ORDER

	def has_permission(doctype, ptype="read", doc=None, **kw):
		return frappe.WRITE if ptype == "write" else frappe.READ

	def get_all(doctype, filters=None, fields=None, pluck=None, **kw):
		frappe.calls.append(("get_all", doctype))
		rows = list(frappe.TABLES.get(doctype, []))
		filters = filters or {}
		out = []
		for row in rows:
			ok = True
			for key, value in filters.items():
				if isinstance(value, list) and value and value[0] == "in":
					ok = ok and row.get(key) in value[1]
				elif isinstance(value, tuple) and value and value[0] == "in":
					ok = ok and row.get(key) in value[1]
				else:
					ok = ok and row.get(key) == value
			if ok:
				out.append(_Row(**row))
		if pluck:
			return [r.get(pluck) for r in out]
		return out

	def get_single_value(doctype, field):
		return frappe.SETTINGS.get((doctype, field))

	def get_cached_value(doctype, name, field):
		assert (doctype, field) == ("Item", "is_stock_item")
		return frappe.ITEMS_STOCK.get(name, 0)

	def log_error(title=None, message=None, **kw):
		frappe.logged.append(title)
		frappe.log_kwargs.append(kw)

	frappe.whitelist = whitelist
	frappe._ = lambda text: text
	frappe.throw = throw
	frappe.get_doc = get_doc
	frappe.has_permission = has_permission
	frappe.get_all = get_all
	frappe.get_roles = lambda user=None: list(frappe.ROLES)
	frappe.get_precision = lambda doctype, field, **kw: 2
	frappe.get_cached_value = get_cached_value
	frappe.get_traceback = lambda: "Traceback (stub)"
	frappe.log_error = log_error
	frappe.db = types.SimpleNamespace(get_single_value=get_single_value)

	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v: int(float(v or 0))
	utils.flt = (
		lambda v, precision=None: round(float(v or 0), precision) if precision is not None else float(v or 0)
	)
	utils.fmt_money = lambda v, currency=None, **kw: money(v)
	utils.get_fullname = lambda user=None: "Test Buyer"
	frappe.utils = utils

	erpnext = types.ModuleType("erpnext")
	stock = types.ModuleType("erpnext.stock")
	stock_utils = types.ModuleType("erpnext.stock.utils")
	stock_utils.validate_warehouse_company = lambda w, c: frappe.calls.append(("validate_company", w, c))
	stock_utils.validate_disabled_warehouse = lambda w: frappe.calls.append(("validate_disabled", w))
	stock_utils.is_group_warehouse = lambda w: frappe.calls.append(("validate_group", w))
	balance = types.ModuleType("erpnext.stock.stock_balance")
	balance.get_ordered_qty = lambda item, wh: frappe.calls.append(("get_ordered_qty", item, wh)) or 7.0
	balance.update_bin_qty = lambda item, wh, qty: frappe.calls.append(("update_bin_qty", item, wh, qty))
	controllers = types.ModuleType("erpnext.controllers")
	accounts = types.ModuleType("erpnext.controllers.accounts_controller")

	def update_child_qty_rate(parent_doctype, trans_items, parent_doctype_name, child_docname="items"):
		frappe.calls.append(
			("update_child_qty_rate", parent_doctype, json.loads(trans_items), parent_doctype_name)
		)
		if frappe.UPDATE_RAISES:
			raise frappe.UPDATE_RAISES

	accounts.update_child_qty_rate = update_child_qty_rate

	procurement_project = types.ModuleType("erpnext_enhancements.procurement_project")
	procurement_project.OVERHEAD = {"OVH-SHOP"}
	procurement_project.is_overhead = lambda project: project in procurement_project.OVERHEAD
	project_shelf = types.ModuleType("erpnext_enhancements.inventory_enhancements.project_shelf")
	project_shelf.warehouse = lambda: SHELF
	# v1.856.0's API: the shelf is a set of locations (the bays too), asked through warehouses() once and
	# is_shelf(name, shelves). A test deletes both to stand for a site before that release.
	project_shelf.SHELVES = frozenset({SHELF, BAY})
	project_shelf.reads = []

	def warehouses():
		project_shelf.reads.append("warehouses")
		return project_shelf.SHELVES

	project_shelf.warehouses = warehouses
	project_shelf.is_shelf = lambda name, shelves=None: name in (
		project_shelf.SHELVES if shelves is None else shelves
	)

	for name, module in (
		("frappe", frappe),
		("frappe.utils", utils),
		("erpnext", erpnext),
		("erpnext.stock", stock),
		("erpnext.stock.utils", stock_utils),
		("erpnext.stock.stock_balance", balance),
		("erpnext.controllers", controllers),
		("erpnext.controllers.accounts_controller", accounts),
		("erpnext_enhancements.procurement_project", procurement_project),
		("erpnext_enhancements.inventory_enhancements.project_shelf", project_shelf),
	):
		sys.modules[name] = module
	return frappe


def setUpModule():
	global api, F
	F = _install_stubs()
	for name in (API, "erpnext_enhancements.po_segregation"):
		sys.modules.pop(name, None)
	import importlib

	api = importlib.import_module(API)


def tearDownModule():
	for name in (API, "erpnext_enhancements.po_segregation", *STUBBED):
		sys.modules.pop(name, None)


ITEMS = [
	{
		"name": "L1",
		"idx": 1,
		"item_code": "TST-PUMP",
		"item_name": "Test pump",
		"qty": 2,
		"uom": "Nos",
		"conversion_factor": 1,
		"rate": 10.0,
		"warehouse": OLD_WH,
		"received_qty": 0,
		"returned_qty": 0,
		"billed_amt": 0,
		"delivered_by_supplier": 0,
		"project": "PRJ-1",
		"schedule_date": "2026-12-10",
		"description": "Pump",
	},
	{
		"name": "L2",
		"idx": 2,
		"item_code": "TST-PIPE",
		"item_name": "Test pipe",
		"qty": 10,
		"uom": "Ft",
		"conversion_factor": 1,
		"rate": 3.0,
		"warehouse": OLD_WH,
		"received_qty": 4,
		"returned_qty": 0,
		"billed_amt": 0,
		"delivered_by_supplier": 0,
		"project": "PRJ-1",
		"schedule_date": "2026-12-10",
		"description": "Pipe",
	},
	{
		"name": "L3",
		"idx": 3,
		"item_code": "TST-SVC",
		"item_name": "Test service",
		"qty": 1,
		"uom": "Nos",
		"conversion_factor": 1,
		"rate": 50.0,
		"warehouse": OLD_WH,
		"received_qty": 0,
		"returned_qty": 0,
		"billed_amt": 50,
		"delivered_by_supplier": 0,
		"project": "OVH-SHOP",
		"schedule_date": "2026-12-10",
		"description": "Service",
	},
]


def _shelf():
	return sys.modules["erpnext_enhancements.inventory_enhancements.project_shelf"]


class _EndpointCase(unittest.TestCase):
	def setUp(self):
		F.calls.clear()
		F.thrown.clear()
		F.logged.clear()
		F.WRITE = True
		F.READ = True
		F.ROLES = ["PO Creator"]
		F.SETTINGS[("Buying Settings", "maintain_same_rate_action")] = "Stop"
		F.SETTINGS[("ERPNext Enhancements Settings", "po_sod_enforcement_enabled")] = 0
		F.SAVE_RAISES = None
		F.UPDATE_RAISES = None
		F.ORDER = _Order(ITEMS)
		F.log_kwargs.clear()
		_shelf().SHELVES = frozenset({SHELF, BAY})
		_shelf().reads.clear()
		F.TABLES = {
			"Warehouse": [
				{"name": OLD_WH, "company": COMPANY, "is_group": 0, "disabled": 0},
				{"name": NEW_WH, "company": COMPANY, "is_group": 0, "disabled": 0},
				{"name": SHELF, "company": COMPANY, "is_group": 0, "disabled": 0},
				{"name": BAY, "company": COMPANY, "is_group": 0, "disabled": 0},
				{"name": "All Warehouses - TC", "company": COMPANY, "is_group": 1, "disabled": 0},
				{"name": "Other Co - OC", "company": "Other Co", "is_group": 0, "disabled": 0},
			],
			"Purchase Receipt Item": [
				{
					"parent": "MAT-PRE-1",
					"rate": 3.0,
					"purchase_order": ORDER,
					"purchase_order_item": "L2",
					"docstatus": 1,
				},
			],
			"Purchase Receipt": [],
			"Material Request": [],
		}

	def update(self, changes):
		return api.update_lines(ORDER, json.dumps(changes))

	def names(self, kind):
		return [c for c in F.calls if c[0] == kind]

	def wrote_nothing(self):
		for kind in ("save", "update_child_qty_rate", "update_bin_qty", "update_ordered_qty", "comment"):
			self.assertEqual(self.names(kind), [], kind)


class TestMove(_EndpointCase):
	def test_a_move_saves_like_update_items_and_recounts_both_bins(self):
		out = self.update([{"name": "L1", "warehouse": NEW_WH}])
		self.assertEqual(out["moves"], 1)
		self.assertEqual(out["rates"], 0)
		# ERPNext's three checks on the new place, before the save.
		self.assertIn(("validate_company", NEW_WH, COMPANY), F.calls)
		self.assertIn(("validate_disabled", NEW_WH), F.calls)
		self.assertIn(("validate_group", NEW_WH), F.calls)
		saves = self.names("save")
		self.assertEqual(len(saves), 1)
		self.assertTrue(saves[0][1], "saved without ignore_validate_update_after_submit")
		self.assertEqual(F.saved_warehouses["L1"], NEW_WH)
		self.assertEqual(F.saved_warehouses["L2"], OLD_WH)
		# New place: the order's own method for the moved line. Old place: ERPNext's recount.
		self.assertEqual(self.names("update_ordered_qty"), [("update_ordered_qty", ["L1"])])
		self.assertIn(("get_ordered_qty", "TST-PUMP", OLD_WH), F.calls)
		self.assertIn(("update_bin_qty", "TST-PUMP", OLD_WH, {"ordered_qty": 7.0}), F.calls)
		# Lines still at the old place: the header target stays.
		self.assertEqual(F.ORDER.set_warehouse, OLD_WH)
		self.assertEqual(self.names("update_child_qty_rate"), [])
		comments = self.names("comment")
		self.assertEqual(len(comments), 1)
		self.assertIn(f"row 1 (TST-PUMP) warehouse {OLD_WH} → {NEW_WH}", comments[0][2])
		self.assertEqual(comments[0][1], "Info", "an audit line its author cannot edit or delete")

	def test_a_non_stock_lines_old_bin_is_not_touched(self):
		F.ORDER.items[2].billed_amt = 0
		self.update([{"name": "L3", "warehouse": NEW_WH}])
		self.assertEqual(self.names("update_bin_qty"), [])
		self.assertEqual(self.names("update_ordered_qty"), [("update_ordered_qty", ["L3"])])

	def test_the_header_follows_when_every_line_left_it(self):
		F.ORDER = _Order([dict(ITEMS[0])])
		self.update([{"name": "L1", "warehouse": NEW_WH}])
		self.assertEqual(F.ORDER.set_warehouse, NEW_WH)

	def test_a_received_line_cannot_move_and_nothing_is_written(self):
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L1", "warehouse": NEW_WH}, {"name": "L2", "warehouse": NEW_WH}])
		self.assertIn("Row 2 (TST-PIPE): already received", str(caught.exception))
		self.assertEqual(F.thrown[-1][1], "Nothing was changed")
		self.wrote_nothing()

	def test_overhead_line_onto_the_shelf(self):
		F.ORDER.items[2].billed_amt = 0
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L3", "warehouse": SHELF}])
		self.assertIn(f"Overhead stock never goes on the Project Shelf ({SHELF})", str(caught.exception))
		self.wrote_nothing()

	def test_a_job_line_may_go_to_the_shelf(self):
		self.update([{"name": "L1", "warehouse": SHELF}])
		self.assertEqual(F.saved_warehouses["L1"], SHELF)

	def test_bad_places(self):
		for place, words in (
			("Nowhere - TC", "there is no warehouse called"),
			("All Warehouses - TC", "group of warehouses"),
			("Other Co - OC", "belongs to another company"),
		):
			F.calls.clear()
			with self.assertRaises(ValidationError) as caught:
				self.update([{"name": "L1", "warehouse": place}])
			self.assertIn(words, str(caught.exception), place)
			self.wrote_nothing()

	def test_a_subcontracted_order(self):
		F.ORDER.is_subcontracted = 1
		with self.assertRaises(ValidationError):
			self.update([{"name": "L1", "warehouse": NEW_WH}])
		self.wrote_nothing()


class TestRate(_EndpointCase):
	def test_a_rate_goes_through_erpnexts_update_items_with_every_line(self):
		out = self.update([{"name": "L1", "rate": "12.5"}])
		self.assertEqual(out["rates"], 1)
		calls = self.names("update_child_qty_rate")
		self.assertEqual(len(calls), 1)
		_kind, doctype, rows, name = calls[0]
		self.assertEqual((doctype, name), ("Purchase Order", ORDER))
		self.assertEqual([r["docname"] for r in rows], ["L1", "L2", "L3"], "a line left out is deleted")
		self.assertEqual([r["rate"] for r in rows], [12.5, 3.0, 50.0])
		self.assertEqual([r["qty"] for r in rows], [2.0, 10.0, 1.0])
		self.assertTrue(all(r["description"] for r in rows))
		self.assertEqual(self.names("save"), [], "a rate alone never saves the order itself")
		self.assertIn("row 1 (TST-PUMP) rate $10.00 → $12.50", self.names("comment")[0][2])

	def test_a_billed_line_keeps_its_price(self):
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L3", "rate": 45}])
		self.assertIn("Row 3 (TST-SVC): already billed ($50.00)", str(caught.exception))
		self.wrote_nothing()

	def test_a_received_line_at_another_rate_under_stop(self):
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L2", "rate": 3.25}])
		self.assertIn("received on MAT-PRE-1 at $3.00", str(caught.exception))
		self.wrote_nothing()

	def test_a_return_receipt_is_not_a_receipt_to_bill(self):
		F.TABLES["Purchase Receipt Item"].append(
			{
				"parent": "MAT-PRE-RET",
				"rate": 3.0,
				"purchase_order": ORDER,
				"purchase_order_item": "L1",
				"docstatus": 1,
			}
		)
		F.TABLES["Purchase Receipt"].append({"name": "MAT-PRE-RET", "is_return": 1})
		self.update([{"name": "L1", "rate": 11}])
		self.assertEqual(len(self.names("update_child_qty_rate")), 1)

	def test_with_warn_a_received_line_changes_as_erpnext_allows(self):
		F.SETTINGS[("Buying Settings", "maintain_same_rate_action")] = "Warn"
		self.update([{"name": "L2", "rate": 3.25}])
		self.assertEqual(len(self.names("update_child_qty_rate")), 1)

	def test_negative(self):
		with self.assertRaises(ValidationError):
			self.update([{"name": "L1", "rate": -1}])
		self.wrote_nothing()


class TestBoth(_EndpointCase):
	def test_move_first_then_reprice_then_one_comment(self):
		self.update([{"name": "L1", "rate": 11, "warehouse": NEW_WH}])
		kinds = [c[0] for c in F.calls if c[0] in ("save", "update_child_qty_rate", "comment")]
		self.assertEqual(kinds, ["save", "update_child_qty_rate", "comment"])
		text = self.names("comment")[0][2]
		self.assertIn(f"rate $10.00 → $11.00 and warehouse {OLD_WH} → {NEW_WH}", text)

	def test_nothing_different_writes_nothing(self):
		out = self.update([{"name": "L1", "rate": 10, "warehouse": OLD_WH}])
		self.assertEqual(out["changed"], 0)
		self.wrote_nothing()


class TestWhoAndWhen(_EndpointCase):
	def test_no_write_is_a_permission_error(self):
		F.WRITE = False
		with self.assertRaises(PermissionError_) as caught:
			self.update([{"name": "L1", "rate": 11}])
		self.assertIn("PO Creator", str(caught.exception))
		self.wrote_nothing()

	def test_locked_orders(self):
		for docstatus, status in ((1, "Closed"), (1, "On Hold"), (2, "Cancelled"), (0, "Draft")):
			F.calls.clear()
			F.ORDER = _Order(ITEMS, docstatus=docstatus, status=status)
			with self.assertRaises(ValidationError):
				self.update([{"name": "L1", "rate": 11}])
			self.wrote_nothing()

	def test_the_requester_separation_said_for_this_dialog(self):
		F.SETTINGS[("ERPNext Enhancements Settings", "po_sod_enforcement_enabled")] = 1
		F.ORDER.items[0].material_request = "MAT-MR-7"
		F.TABLES["Material Request"] = [{"name": "MAT-MR-7", "owner": "buyer@example.com"}]
		with self.assertRaises(PermissionError_) as caught:
			self.update([{"name": "L1", "warehouse": NEW_WH}])
		self.assertIn("You raised Material Request MAT-MR-7", str(caught.exception))
		self.wrote_nothing()

	def test_a_line_from_another_order(self):
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "NOT-MINE", "rate": 1}])
		self.assertIn("Line NOT-MINE is not on this order.", str(caught.exception))
		self.wrote_nothing()

	def test_unreadable_changes(self):
		with self.assertRaises(ValidationError):
			api.update_lines(ORDER, "{not json")
		self.wrote_nothing()


class TestFailures(_EndpointCase):
	def test_erpnexts_own_refusal_passes_through_in_its_words(self):
		F.UPDATE_RAISES = ValidationError(
			"This change would leave the Purchase Order total above the threshold"
		)
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L1", "rate": 900}])
		self.assertIn("above the threshold", str(caught.exception))
		self.assertEqual(F.logged, [])
		self.assertEqual(self.names("comment"), [])

	def test_anything_else_is_logged_and_said_in_one_sentence(self):
		F.SAVE_RAISES = KeyError("boom")
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L1", "warehouse": NEW_WH}])
		self.assertIn("could not be changed, and nothing was saved", str(caught.exception))
		self.assertNotIn("boom", str(caught.exception))
		self.assertEqual(F.logged, ["Purchase Order line change failed"])
		self.assertTrue(
			F.log_kwargs[-1].get("defer_insert"),
			"the refusal rolls the request back; a plain insert would take the Error Log row with it",
		)
		self.assertEqual(self.names("comment"), [])


class TestState(_EndpointCase):
	def test_locks_per_line(self):
		state = api.line_edit_state(ORDER)
		self.assertEqual(state["refusal"], "")
		self.assertEqual(state["company"], COMPANY)
		by = {line["name"]: line for line in state["lines"]}
		self.assertEqual((by["L1"]["rate_lock"], by["L1"]["warehouse_lock"]), ("", ""))
		self.assertIn("Cancel the receipt first", by["L2"]["rate_lock"])
		self.assertIn("received already", by["L2"]["warehouse_lock"])
		self.assertIn("billed already", by["L3"]["rate_lock"])
		self.assertEqual(by["L3"]["warehouse_lock"], "")
		self.assertNotIn("project", by["L1"])

	def test_without_stop_a_received_rate_is_open(self):
		F.SETTINGS[("Buying Settings", "maintain_same_rate_action")] = "Warn"
		by = {line["name"]: line for line in api.line_edit_state(ORDER)["lines"]}
		self.assertEqual(by["L2"]["rate_lock"], "")

	def test_refusals(self):
		F.WRITE = False
		self.assertIn("PO Creator", api.line_edit_state(ORDER)["refusal"])
		F.WRITE = True
		F.ORDER.status = "Closed"
		self.assertIn("is Closed", api.line_edit_state(ORDER)["refusal"])

	def test_no_read_is_a_permission_error(self):
		F.READ = False
		with self.assertRaises(PermissionError_):
			api.line_edit_state(ORDER)

	def test_reads_nothing_it_does_not_need(self):
		api.line_edit_state(ORDER)
		self.wrote_nothing()


class TestShelfBays(_EndpointCase):
	"""Since v1.856.0 the Project Shelf is a set of locations, the PS1/PS2 bays included."""

	def setUp(self):
		super().setUp()
		F.ORDER.items[2].billed_amt = 0  # L3 is the Overhead line

	def test_an_overhead_line_into_a_bay_is_refused(self):
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L3", "warehouse": BAY}])
		self.assertIn(f"Overhead stock never goes on the Project Shelf ({BAY})", str(caught.exception))
		self.wrote_nothing()

	def test_the_locations_are_read_once(self):
		with self.assertRaises(ValidationError):
			self.update([{"name": "L1", "warehouse": BAY}, {"name": "L3", "warehouse": BAY}])
		self.assertEqual(_shelf().reads, ["warehouses"])

	def test_a_job_line_may_go_into_a_bay(self):
		self.update([{"name": "L1", "warehouse": BAY}])
		self.assertEqual(F.saved_warehouses["L1"], BAY)

	def test_before_that_release_the_one_shelf_is_still_refused(self):
		module = _shelf()
		saved = module.warehouses, module.is_shelf
		del module.warehouses
		del module.is_shelf
		try:
			with self.assertRaises(ValidationError) as caught:
				self.update([{"name": "L3", "warehouse": SHELF}])
			self.assertIn("Overhead stock never goes on the Project Shelf", str(caught.exception))
			F.calls.clear()
			# A bay is just a warehouse to a site that has not got v1.856.0 yet.
			self.update([{"name": "L3", "warehouse": BAY}])
			self.assertEqual(F.saved_warehouses["L3"], BAY)
		finally:
			module.warehouses, module.is_shelf = saved

	def test_a_failing_read_falls_back_to_the_receiving_shelf(self):
		module = _shelf()
		saved = module.warehouses

		def broken():
			raise RuntimeError("database gone")

		module.warehouses = broken
		try:
			with self.assertRaises(ValidationError):
				self.update([{"name": "L3", "warehouse": SHELF}])
		finally:
			module.warehouses = saved


class TestStale(_EndpointCase):
	def test_a_stamp_that_moved_refuses_and_writes_nothing(self):
		with self.assertRaises(ValidationError) as caught:
			self.update([{"name": "L1", "rate": 11, "modified": "2026-11-30 07:00:00.000000"}])
		self.assertIn(f"Purchase Order {ORDER} changed after you opened this dialog", str(caught.exception))
		self.wrote_nothing()

	def test_the_stamp_as_read_passes(self):
		self.update([{"name": "L1", "rate": 11, "warehouse": NEW_WH, "modified": STAMP}])
		self.assertEqual(len(self.names("update_child_qty_rate")), 1)

	def test_a_stale_stamp_is_the_whole_answer(self):
		with self.assertRaises(ValidationError) as caught:
			self.update(
				[
					{"name": "L1", "rate": 11, "modified": STAMP},
					{"name": "L2", "warehouse": NEW_WH, "modified": "stale"},
				]
			)
		self.assertNotIn("already received", str(caught.exception))
		self.wrote_nothing()

	def test_state_hands_out_each_lines_stamp(self):
		lines = api.line_edit_state(ORDER)["lines"]
		self.assertEqual({line["modified"] for line in lines}, {STAMP})


class TestOnload(_EndpointCase):
	def test_a_submitted_order_is_told_whether_a_received_price_is_locked(self):
		api.onload(F.ORDER)
		self.assertEqual(F.ORDER.onload, {"po_line_edit": {"stop": True}})
		F.SETTINGS[("Buying Settings", "maintain_same_rate_action")] = "Warn"
		api.onload(F.ORDER)
		self.assertEqual(F.ORDER.onload, {"po_line_edit": {"stop": False}})

	def test_nothing_for_a_draft_or_canceled_order(self):
		for docstatus in (0, 2):
			order = _Order(ITEMS, docstatus=docstatus)
			api.onload(order)
			self.assertEqual(order.onload, {})

	def test_never_raises(self):
		saved = F.db.get_single_value

		def broken(*a, **kw):
			raise RuntimeError("database gone")

		F.db.get_single_value = broken
		try:
			api.onload(F.ORDER)
		finally:
			F.db.get_single_value = saved
		self.assertEqual(F.ORDER.onload, {})


class TestNewRules(unittest.TestCase):
	def test_parse_keeps_the_stamp_only_beside_a_change(self):
		out, problems = rules.parse_changes(
			[{"name": "L1", "rate": 2, "modified": " S1 "}, {"name": "L2", "modified": "S2"}]
		)
		self.assertEqual((out, problems), ([{"name": "L1", "rate": 2.0, "modified": "S1"}], []))

	def test_nothing_editable(self):
		locked = {"rate_lock": "billed", "warehouse_lock": "received"}
		self.assertTrue(rules.nothing_editable([locked, locked]))
		self.assertFalse(rules.nothing_editable([locked, {**locked, "warehouse_lock": ""}]))
		self.assertFalse(rules.nothing_editable([]))


# --------------------------------------------------------------------------- wiring


def _decorators(path):
	tree = ast.parse(path.read_text(encoding="utf-8"))
	out = {}
	for node in tree.body:
		if isinstance(node, ast.FunctionDef):
			for dec in node.decorator_list:
				if isinstance(dec, ast.Call) and getattr(dec.func, "attr", "") == "whitelist":
					methods = [k.value for k in dec.keywords if k.arg == "methods"]
					out[node.name] = ast.literal_eval(methods[0]) if methods else None
	return out


class TestWiring(unittest.TestCase):
	def test_methods_are_declared(self):
		self.assertEqual(_decorators(API_FILE), {"line_edit_state": ["GET"], "update_lines": ["POST"]})

	def test_the_form_script_is_loaded_on_the_purchase_order(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		doctype_js = None
		for node in tree.body:
			if isinstance(node, ast.Assign) and any(
				getattr(t, "id", "") == "doctype_js" for t in node.targets
			):
				doctype_js = ast.literal_eval(node.value)
		self.assertIsNotNone(doctype_js)
		self.assertIn("public/js/po_line_edit.js", doctype_js["Purchase Order"])

	def test_the_onload_hook_is_registered_on_the_purchase_order(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		events = None
		for node in tree.body:
			if isinstance(node, ast.Assign) and any(
				getattr(t, "id", "") == "doc_events" for t in node.targets
			):
				events = ast.literal_eval(node.value)
		self.assertEqual(
			events["Purchase Order"].get("onload"), "erpnext_enhancements.api.po_line_edit.onload"
		)

	def test_ci_runs_this_suite_and_the_dialog_test(self):
		text = CI.read_text(encoding="utf-8")
		for command in (
			"python -m unittest erpnext_enhancements.tests.test_po_line_edit",
			"node scripts/test_po_line_edit.js",
		):
			self.assertTrue(command in text, f"ci-suites.yml does not run: {command}")

	def test_the_rules_import_no_frappe(self):
		tree = ast.parse((APP / "po_line_edit_rules.py").read_text(encoding="utf-8"))
		names = set()
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				names.update(alias.name.split(".")[0] for alias in node.names)
			elif isinstance(node, ast.ImportFrom) and node.module:
				names.add(node.module.split(".")[0])
		self.assertNotIn("frappe", names)
		self.assertNotIn("erpnext", names)


if __name__ == "__main__":
	unittest.main()
