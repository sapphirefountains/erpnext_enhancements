"""Bench-free tests for received dates and turnaround on Purchase Orders (ER-2026-1368785).

Stubs a minimal ``frappe`` in ``setUpModule`` (at run time, not import), the same pattern as
``test_po_order_stage``, so ``erpnext_enhancements.po_received_dates`` and its backfill patch
run under plain unittest.

What is pinned, all of it invisible until production:

* **The rules the operations manager picked**: the latest receipt per line; turnaround from the
  PO Date, in calendar days, only once the order is fully received; a recompute that clears
  the dates when the last receipt is canceled.
* **Returns are left out and only submitted receipts count**, in the query itself, which is the
  rule ERPNext's Procurement Tracker uses for "Actual Delivery Date".
* **Nothing is written when nothing changed**, and every write passes ``update_modified=False``.
* **The hook cannot raise and no-ops before the columns exist**, because it hangs off
  Purchase Receipt submit and cancel, and fires during ERPNext's own test bootstrap.
* **The patch creates the fields before it backfills** (patches run before fixture sync), from
  the same definitions the fixture file carries, and one bad order cannot abort the migrate.
* **The wiring**: both hooks in ``hooks.py``, the patch in ``patches.txt``, the 100% boundary
  shared with ``po_order_stage``, and no SQL function written as a string in ``get_all``.

Run: python -m unittest erpnext_enhancements.tests.test_po_received_dates -v
"""

import ast
import datetime
import json
import re
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
MODULE = APP / "po_received_dates.py"
PATCH = APP / "patches/backfill_po_received_dates.py"
HOOKS = APP / "hooks.py"
PATCHES_TXT = APP / "patches.txt"
FIXTURE = APP / "fixtures/custom_field.json"

D = datetime.date
HOOK = "erpnext_enhancements.po_received_dates.on_receipt_change"

STATE = {}
prd = None
patch = None


def _reset(**kw):
	STATE.clear()
	STATE.update(
		has_column=True,
		raise_on=None,
		orders={},
		lines={},
		receipts={},
		received=[],
		writes=[],
		errors=[],
		custom_fields=set(),
		created=[],
	)
	STATE.update(kw)


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")

	def has_column(doctype, column):
		if STATE["raise_on"] == "has_column":
			raise RuntimeError("no table")
		return STATE["has_column"]

	def get_value(doctype, name, fields, as_dict=False):
		assert doctype == "Purchase Order" and as_dict
		order = STATE["orders"].get(name)
		return dict(order, name=name) if order else None

	def get_all(doctype, filters=None, fields=None):
		assert doctype == "Purchase Order Item"
		return [dict(row) for row in STATE["lines"].get(filters["parent"], [])]

	def sql(query, values=None):
		if STATE["raise_on"] == "sql":
			raise RuntimeError("database gone")
		STATE.setdefault("queries", []).append(query)
		if "group by pri.purchase_order_item" in query:
			po = values["po"]
			if STATE["raise_on"] == po:
				raise RuntimeError(f"bad order {po}")
			return [tuple(row) for row in STATE["receipts"].get(po, [])]
		if "select distinct pri.purchase_order" in query:
			return [(name,) for name in STATE["received"]]
		raise AssertionError(f"unexpected query: {query}")

	def set_value(doctype, name, field, value=None, update_modified=True):
		STATE["writes"].append((doctype, name, field, value, update_modified))

	def exists(doctype, name):
		assert doctype == "Custom Field"
		return name in STATE["custom_fields"]

	frappe.db = types.SimpleNamespace(
		has_column=has_column, get_value=get_value, sql=sql, set_value=set_value, exists=exists
	)
	frappe.get_all = get_all
	frappe.get_traceback = lambda: "Traceback (most recent call last):\nRuntimeError: database gone"

	def log_error(title=None, message=None, reference_doctype=None, reference_name=None, **kw):
		STATE["errors"].append((title, message, reference_name))

	frappe.log_error = log_error
	frappe.logger = lambda: types.SimpleNamespace(info=lambda msg: STATE.setdefault("logged", []).append(msg))
	sys.modules["frappe"] = frappe

	# frappe.custom.doctype.custom_field.custom_field.create_custom_field, for the patch.
	def create_custom_field(doctype, df, is_system_generated=True):
		STATE["created"].append((doctype, df["fieldname"], is_system_generated))
		STATE["custom_fields"].add(f"{doctype}-{df['fieldname']}")

	parts = ["frappe.custom", "frappe.custom.doctype", "frappe.custom.doctype.custom_field"]
	for name in parts:
		sys.modules[name] = types.ModuleType(name)
	leaf = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
	leaf.create_custom_field = create_custom_field
	sys.modules[leaf.__name__] = leaf


def setUpModule():
	global prd, patch
	_install_frappe_stub()
	for name in (
		"erpnext_enhancements.po_received_dates",
		"erpnext_enhancements.patches.backfill_po_received_dates",
	):
		sys.modules.pop(name, None)
	from erpnext_enhancements import po_received_dates as mod
	from erpnext_enhancements.patches import backfill_po_received_dates as patch_mod

	prd = mod
	patch = patch_mod


def _order(po_date="2026-11-02", per_received=100, last=None, days=0, docstatus=1):
	return {
		"docstatus": docstatus,
		"transaction_date": po_date,
		"per_received": per_received,
		"custom_last_received_date": last,
		"custom_turnaround_days": days,
	}


class _Receipt(dict):
	"""A Purchase Receipt as the hook sees it: ``doc.get("items")`` of rows with ``.get``."""

	def __init__(self, *orders):
		super().__init__(items=[{"purchase_order": po} for po in orders] + [{"purchase_order": None}])


class LatestByLine(unittest.TestCase):
	def test_latest_receipt_wins_per_line(self):
		got = prd.latest_by_line(
			[("L1", D(2026, 11, 3)), ("L1", D(2026, 11, 9)), ("L2", "2026-11-05"), ("L1", D(2026, 11, 4))]
		)
		self.assertEqual(got, {"L1": D(2026, 11, 9), "L2": D(2026, 11, 5)})

	def test_blank_lines_and_dates_are_ignored(self):
		self.assertEqual(prd.latest_by_line([(None, D(2026, 1, 1)), ("L1", None), ("L2", "not a date")]), {})

	def test_datetime_is_read_as_its_day(self):
		self.assertEqual(
			prd.latest_by_line([("L1", datetime.datetime(2026, 11, 3, 23, 59))]), {"L1": D(2026, 11, 3)}
		)


class TurnaroundDays(unittest.TestCase):
	def test_calendar_days_from_po_date_to_last_receipt(self):
		# A weekend in between still counts: calendar days, not working days.
		self.assertEqual(prd.turnaround_days("2026-11-06", D(2026, 11, 9), 100), 3)

	def test_same_day_is_a_real_zero(self):
		self.assertEqual(prd.turnaround_days(D(2026, 11, 9), D(2026, 11, 9), 100), 0)

	def test_part_received_order_has_no_turnaround_yet(self):
		self.assertEqual(prd.turnaround_days("2026-11-01", "2026-11-20", 99.99), 0)
		self.assertEqual(prd.turnaround_days("2026-11-01", "2026-11-20", None), 0)
		self.assertEqual(prd.turnaround_days("2026-11-01", "2026-11-20", "garbage"), 0)

	def test_over_received_order_counts(self):
		self.assertEqual(prd.turnaround_days("2026-11-01", "2026-11-20", 105), 19)

	def test_missing_dates_give_zero(self):
		self.assertEqual(prd.turnaround_days(None, "2026-11-20", 100), 0)
		self.assertEqual(prd.turnaround_days("2026-11-01", None, 100), 0)

	def test_boundary_is_po_order_stages(self):
		sys.modules.pop("erpnext_enhancements.po_order_stage", None)
		from erpnext_enhancements import po_order_stage

		self.assertEqual(prd.FULLY_RECEIVED, po_order_stage.FULLY_RECEIVED)


class Plan(unittest.TestCase):
	def test_first_receipt_stamps_lines_header_and_turnaround(self):
		lines, header = prd.plan(
			_order(po_date="2026-11-02", per_received=100),
			[{"name": "L1"}, {"name": "L2"}],
			[("L1", D(2026, 11, 5)), ("L2", D(2026, 11, 12))],
		)
		self.assertEqual(lines, {"L1": D(2026, 11, 5), "L2": D(2026, 11, 12)})
		self.assertEqual(header, {"custom_last_received_date": D(2026, 11, 12), "custom_turnaround_days": 10})

	def test_part_receipt_stamps_dates_but_no_turnaround(self):
		lines, header = prd.plan(
			_order(per_received=40), [{"name": "L1"}, {"name": "L2"}], [("L1", D(2026, 11, 5))]
		)
		self.assertEqual(lines, {"L1": D(2026, 11, 5)})
		self.assertEqual(header, {"custom_last_received_date": D(2026, 11, 5)})

	def test_nothing_changed_writes_nothing(self):
		lines, header = prd.plan(
			_order(per_received=100, last="2026-11-05", days=3),
			[{"name": "L1", "custom_received_date": "2026-11-05"}],
			[("L1", D(2026, 11, 5))],
		)
		self.assertEqual((lines, header), ({}, {}))

	def test_last_receipt_canceled_clears_everything(self):
		lines, header = prd.plan(
			_order(per_received=0, last="2026-11-05", days=3),
			[{"name": "L1", "custom_received_date": "2026-11-05"}, {"name": "L2"}],
			[],
		)
		self.assertEqual(lines, {"L1": None})
		self.assertEqual(header, {"custom_last_received_date": None, "custom_turnaround_days": 0})

	def test_cancel_of_the_later_receipt_falls_back_to_the_earlier(self):
		lines, header = prd.plan(
			_order(po_date="2026-11-02", per_received=100, last="2026-11-20", days=18),
			[{"name": "L1", "custom_received_date": "2026-11-20"}],
			[("L1", D(2026, 11, 6))],
		)
		self.assertEqual(lines, {"L1": D(2026, 11, 6)})
		self.assertEqual(header, {"custom_last_received_date": D(2026, 11, 6), "custom_turnaround_days": 4})

	def test_order_falling_below_full_loses_its_turnaround(self):
		_, header = prd.plan(
			_order(per_received=50, last="2026-11-06", days=4),
			[{"name": "L1", "custom_received_date": "2026-11-06"}],
			[("L1", D(2026, 11, 6))],
		)
		self.assertEqual(header, {"custom_turnaround_days": 0})


class Refresh(unittest.TestCase):
	def setUp(self):
		_reset(
			orders={"PO-1": _order(po_date="2026-11-02", per_received=100)},
			lines={
				"PO-1": [
					{"name": "L1", "custom_received_date": None},
					{"name": "L2", "custom_received_date": None},
				]
			},
			receipts={"PO-1": [("L1", D(2026, 11, 5)), ("L2", D(2026, 11, 9))]},
		)

	def test_writes_each_changed_row_and_the_header_without_moving_modified(self):
		self.assertEqual(prd.refresh_purchase_order("PO-1"), 3)
		self.assertIn(
			("Purchase Order Item", "L1", "custom_received_date", D(2026, 11, 5), False), STATE["writes"]
		)
		self.assertIn(
			("Purchase Order Item", "L2", "custom_received_date", D(2026, 11, 9), False), STATE["writes"]
		)
		header = [w for w in STATE["writes"] if w[0] == "Purchase Order"]
		self.assertEqual(
			header,
			[
				(
					"Purchase Order",
					"PO-1",
					{"custom_last_received_date": D(2026, 11, 9), "custom_turnaround_days": 7},
					None,
					False,
				)
			],
		)
		self.assertTrue(all(w[4] is False for w in STATE["writes"]))

	def test_draft_or_canceled_order_is_left_alone(self):
		STATE["orders"]["PO-1"]["docstatus"] = 2
		self.assertEqual(prd.refresh_purchase_order("PO-1"), 0)
		self.assertEqual(STATE["writes"], [])
		self.assertEqual(prd.refresh_purchase_order("PO-missing"), 0)

	def test_query_counts_only_submitted_receipts_and_leaves_returns_out(self):
		prd.refresh_purchase_order("PO-1")
		query = " ".join(STATE["queries"][0].split())
		self.assertIn("pr.docstatus = 1", query)
		self.assertIn("pr.is_return = 0", query)
		self.assertIn("max(pr.posting_date)", query)
		self.assertIn("pri.purchase_order = %(po)s", query)


class Hook(unittest.TestCase):
	def setUp(self):
		_reset(
			orders={"PO-1": _order(), "PO-2": _order(po_date="2026-11-01")},
			lines={"PO-1": [{"name": "A1"}], "PO-2": [{"name": "B1"}]},
			receipts={"PO-1": [("A1", D(2026, 11, 4))], "PO-2": [("B1", D(2026, 11, 3))]},
		)

	def test_every_order_the_receipt_touches_is_refreshed_once(self):
		prd.on_receipt_change(_Receipt("PO-2", "PO-1", "PO-1"), "on_submit")
		touched = sorted({w[1] for w in STATE["writes"] if w[0] == "Purchase Order"})
		self.assertEqual(touched, ["PO-1", "PO-2"])
		self.assertEqual(len([w for w in STATE["writes"] if w[0] == "Purchase Order"]), 2)

	def test_no_op_before_the_columns_exist(self):
		STATE["has_column"] = False
		prd.on_receipt_change(_Receipt("PO-1"), "on_submit")
		self.assertEqual(STATE["writes"], [])
		STATE["raise_on"] = "has_column"
		prd.on_receipt_change(_Receipt("PO-1"), "on_cancel")
		self.assertEqual(STATE["writes"], [])
		self.assertEqual(STATE["errors"], [])

	def test_never_raises_and_logs_under_its_own_title(self):
		STATE["raise_on"] = "sql"
		prd.on_receipt_change(_Receipt("PO-1"), "on_cancel")
		self.assertEqual(len(STATE["errors"]), 1)
		title, message, _ = STATE["errors"][0]
		self.assertEqual(title, prd.ERROR_TITLE)
		self.assertIn("Traceback", message)


class BackfillPatch(unittest.TestCase):
	def setUp(self):
		_reset(
			orders={"PO-1": _order(), "PO-2": _order(), "PO-3": _order()},
			lines={"PO-1": [{"name": "A1"}], "PO-2": [{"name": "B1"}], "PO-3": [{"name": "C1"}]},
			receipts={
				"PO-1": [("A1", D(2026, 11, 4))],
				"PO-2": [("B1", D(2026, 11, 4))],
				"PO-3": [("C1", D(2026, 11, 4))],
			},
			received=["PO-1", "PO-2", "PO-3"],
		)

	def test_creates_the_fields_as_not_system_generated_then_backfills(self):
		patch.execute()
		self.assertEqual(
			sorted(STATE["created"]),
			sorted(
				[
					("Purchase Order Item", "custom_received_date", False),
					("Purchase Order", "custom_last_received_date", False),
					("Purchase Order", "custom_turnaround_days", False),
				]
			),
		)
		touched = sorted({w[1] for w in STATE["writes"] if w[0] == "Purchase Order"})
		self.assertEqual(touched, ["PO-1", "PO-2", "PO-3"])
		self.assertEqual(STATE["logged"], ["PO received dates backfill: 3 orders, 6 rows written, 0 skipped"])

	def test_existing_fields_are_not_recreated(self):
		STATE["custom_fields"] = {
			"Purchase Order Item-custom_received_date",
			"Purchase Order-custom_last_received_date",
			"Purchase Order-custom_turnaround_days",
		}
		patch.execute()
		self.assertEqual(STATE["created"], [])

	def test_one_bad_order_is_logged_and_the_rest_still_run(self):
		STATE["raise_on"] = "PO-2"
		patch.execute()
		touched = sorted({w[1] for w in STATE["writes"] if w[0] == "Purchase Order"})
		self.assertEqual(touched, ["PO-1", "PO-3"])
		self.assertEqual([e[2] for e in STATE["errors"]], ["PO-2"])
		self.assertEqual(STATE["logged"], ["PO received dates backfill: 3 orders, 4 rows written, 1 skipped"])

	def test_second_run_writes_nothing(self):
		patch.execute()
		# Store what the first run wrote, as the database would.
		for doctype, name, field, value, _ in STATE["writes"]:
			if doctype == "Purchase Order":
				STATE["orders"][name].update(field)
			else:
				for po_lines in STATE["lines"].values():
					for row in po_lines:
						if row["name"] == name:
							row[field] = value
		STATE["writes"] = []
		patch.execute()
		self.assertEqual(STATE["writes"], [])

	def test_missing_columns_after_create_skip_with_a_log(self):
		STATE["has_column"] = False
		patch.execute()
		self.assertEqual(STATE["writes"], [])
		self.assertEqual(len(STATE["errors"]), 1)


class Wiring(unittest.TestCase):
	def test_fixture_records_match_the_definitions(self):
		records = {r["name"]: r for r in json.loads(FIXTURE.read_text(encoding="utf-8"))}
		for doctype, specs in prd.field_definitions().items():
			for spec in specs:
				name = f"{doctype}-{spec['fieldname']}"
				self.assertIn(name, records)
				record = records[name]
				self.assertEqual(record["dt"], doctype)
				self.assertEqual(record["is_system_generated"], 0, name)
				for key, value in spec.items():
					self.assertEqual(record[key], value, f"{name}.{key}")

	def test_fields_are_read_only_kept_after_submit_and_not_copied(self):
		for specs in prd.field_definitions().values():
			for spec in specs:
				self.assertEqual((spec["read_only"], spec["allow_on_submit"], spec["no_copy"]), (1, 1, 1))

	def test_turnaround_hides_below_full_receipt(self):
		spec = prd.field_definitions()["Purchase Order"][1]
		self.assertEqual(spec["fieldname"], prd.TURNAROUND_FIELD)
		self.assertEqual(spec["insert_after"], prd.LAST_FIELD)
		self.assertEqual(spec["depends_on"], f"eval:flt(doc.per_received) >= {int(prd.FULLY_RECEIVED)}")

	def test_header_anchor_is_free(self):
		# Two custom fields on one anchor land in an order nobody controls.
		records = json.loads(FIXTURE.read_text(encoding="utf-8"))
		mine = {f"Purchase Order-{s['fieldname']}" for s in prd.field_definitions()["Purchase Order"]}
		for anchor in ("custom_expected_delivery_date", prd.LAST_FIELD):
			others = [
				r["name"]
				for r in records
				if r["dt"] == "Purchase Order" and r["insert_after"] == anchor and r["name"] not in mine
			]
			self.assertEqual(others, [], anchor)

	def test_both_receipt_events_call_the_hook(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		doc_events = None
		for node in tree.body:
			if isinstance(node, ast.Assign) and any(
				getattr(t, "id", None) == "doc_events" for t in node.targets
			):
				doc_events = ast.literal_eval(node.value)
		receipt = doc_events["Purchase Receipt"]
		for event in ("on_submit", "on_cancel"):
			handlers = receipt[event] if isinstance(receipt[event], list) else [receipt[event]]
			self.assertIn(HOOK, handlers, event)
			# After po_order_stage, which reads per_received the same way: order is not load-bearing
			# today, but a reader should find the stage hook first.
			self.assertGreater(handlers.index(HOOK), 0)

	def test_patch_is_registered_post_model_sync_once(self):
		text = PATCHES_TXT.read_text(encoding="utf-8")
		lines = [line.strip() for line in text.splitlines()]
		entry = "erpnext_enhancements.patches.backfill_po_received_dates"
		self.assertEqual(lines.count(entry), 1)
		self.assertGreater(lines.index(entry), lines.index("[post_model_sync]"))

	def test_patch_creates_fields_before_backfilling(self):
		source = PATCH.read_text(encoding="utf-8")
		self.assertLess(source.index("create_custom_field(doctype"), source.index("refresh_purchase_order("))
		self.assertIn("is_system_generated=False", source)

	def test_no_sql_function_strings_in_get_all(self):
		tree = ast.parse(MODULE.read_text(encoding="utf-8"))
		for node in ast.walk(tree):
			if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in ("get_all", "get_list"):
				for kw in node.keywords:
					if kw.arg == "fields":
						for elt in getattr(kw.value, "elts", []):
							if isinstance(elt, ast.Constant):
								self.assertIsNone(re.search(r"\w+\s*\(", elt.value), elt.value)


if __name__ == "__main__":
	unittest.main()
