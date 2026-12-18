"""Bench-free tests for supplier turnaround (ER-2026-1368785, TASK-2026-03591).

Stubs a minimal ``frappe`` in ``setUpModule``, the same pattern as ``test_po_received_dates``, so
``supplier_turnaround``, its endpoint and the Supplier Delivery Turnaround report run under plain
unittest. The hint's help line is run in node when node is there (CI's runner has it).

What is pinned:

* **The arithmetic**: average, median, fastest and slowest per supplier; a same-day order is a
  real 0 and counts; a part-received order (turnaround 0 because an Int column cannot be blank)
  never counts; lateness against the supplier's Expected Delivery Date only over the orders that
  have one, and separately against Required By; negative is early.
* **The hint**: median and count over the last 365 days by the site's own today, and nothing but
  "no orders" for a supplier with none.
* **The query**: through ``frappe.get_list`` (the reader's permissions), fully received and
  submitted orders only, every filter optional, no SQL function as a string, and nothing at all
  before the v1.935.0 columns exist.
* **The endpoint**: GET only, refuses a caller who cannot read Purchase Orders.
* **The report**: its columns are the summary's keys, its JSON is a Script Report on Purchase
  Order for the four roles that may report on it, and its filters are the ones it reads.
* **The form script**: loaded on the Purchase Order, calls the endpoint by GET, writes no field.

Run: python -m unittest erpnext_enhancements.tests.test_supplier_turnaround -v
"""

import ast
import datetime
import json
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
MODULE = APP / "supplier_turnaround.py"
API = APP / "api/supplier_turnaround.py"
REPORT_DIR = APP / "inventory_enhancements/report/supplier_delivery_turnaround"
REPORT_JSON = REPORT_DIR / "supplier_delivery_turnaround.json"
REPORT_JS = REPORT_DIR / "supplier_delivery_turnaround.js"
FORM_JS = APP / "public/js/po_supplier_turnaround.js"
HOOKS = APP / "hooks.py"

D = datetime.date
STATE = {}
st = None
api = None
report = None


def _reset(**kw):
	STATE.clear()
	STATE.update(has_column=True, raise_on=None, orders=[], calls=[], may_read=True, today="2026-12-18")
	STATE.update(kw)


class _Dict(dict):
	__getattr__ = dict.get


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")

	def has_column(doctype, column):
		if STATE["raise_on"] == "has_column":
			raise RuntimeError("no table")
		return STATE["has_column"]

	def get_list(doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		STATE["calls"].append(
			{"doctype": doctype, "filters": filters, "fields": fields, "limit": limit_page_length}
		)
		return [_Dict(o) for o in STATE["orders"]]

	class PermissionError(Exception):
		pass

	def throw(message, exc=Exception):
		raise exc(message)

	def whitelist(methods=None, **kw):
		def wrap(fn):
			fn._methods = methods
			return fn

		return wrap

	frappe.db = types.SimpleNamespace(has_column=has_column)
	frappe.get_list = get_list
	frappe.has_permission = lambda doctype, ptype="read", *a, **k: STATE["may_read"]
	frappe.PermissionError = PermissionError
	frappe.throw = throw
	frappe.whitelist = whitelist
	frappe._ = lambda text: text
	frappe._dict = _Dict
	utils = types.ModuleType("frappe.utils")
	utils.nowdate = lambda: STATE["today"]
	frappe.utils = utils
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils


def setUpModule():
	global st, api, report
	_install_frappe_stub()
	for name in (
		"erpnext_enhancements.supplier_turnaround",
		"erpnext_enhancements.api.supplier_turnaround",
		"erpnext_enhancements.inventory_enhancements.report.supplier_delivery_turnaround.supplier_delivery_turnaround",
	):
		sys.modules.pop(name, None)
	from erpnext_enhancements import supplier_turnaround as mod
	from erpnext_enhancements.api import supplier_turnaround as api_mod
	from erpnext_enhancements.inventory_enhancements.report.supplier_delivery_turnaround import (
		supplier_delivery_turnaround as report_mod,
	)

	st, api, report = mod, api_mod, report_mod


def _o(supplier="SUP-A", days=5, last="2026-11-10", per=100, expected=None, required=None, name=None):
	return {
		"name": name or f"PO-{supplier}-{days}-{last}",
		"supplier": supplier,
		"supplier_name": f"{supplier} Inc",
		"custom_turnaround_days": days,
		"custom_last_received_date": last,
		"per_received": per,
		"custom_expected_delivery_date": expected,
		"schedule_date": required,
	}


class DaysLate(unittest.TestCase):
	def test_positive_is_late_negative_is_early(self):
		self.assertEqual(st.days_late("2026-11-01", "2026-11-08"), 7)
		self.assertEqual(st.days_late(D(2026, 11, 8), D(2026, 11, 1)), -7)
		self.assertEqual(st.days_late(None, "2026-11-08"), None)


class Summarize(unittest.TestCase):
	def test_average_median_fastest_slowest(self):
		rows = st.summarize([_o(days=d) for d in (2, 3, 4, 90)])
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row["orders"], 4)
		self.assertEqual(row["average_days"], 24.8)
		self.assertEqual(row["median_days"], 3.5)
		self.assertEqual((row["min_days"], row["max_days"]), (2, 90))

	def test_same_day_counts_and_part_received_does_not(self):
		rows = st.summarize([_o(days=0, last="2026-11-01"), _o(days=0, per=60), _o(days=0, last=None)])
		self.assertEqual(rows[0]["orders"], 1)
		self.assertEqual(rows[0]["median_days"], 0.0)

	def test_lateness_against_expected_only_where_set_and_against_required(self):
		rows = st.summarize(
			[
				_o(last="2026-11-10", expected="2026-11-05", required="2026-11-01"),
				_o(last="2026-11-10", expected="2026-11-12", required="2026-11-15", days=6),
				_o(last="2026-11-10", expected=None, required="2026-11-10", days=7),
			]
		)
		row = rows[0]
		self.assertEqual(row["orders_with_expected"], 2)
		self.assertEqual(row["average_late_vs_expected"], 1.5)  # (5 + -2) / 2
		self.assertEqual(row["average_late_vs_required"], 1.3)  # (9 + -5 + 0) / 3
		self.assertEqual(row["last_received"], D(2026, 11, 10))

	def test_no_expected_dates_leaves_that_average_blank(self):
		row = st.summarize([_o()])[0]
		self.assertEqual((row["orders_with_expected"], row["average_late_vs_expected"]), (0, None))

	def test_one_row_per_supplier_by_name(self):
		rows = st.summarize([_o(supplier="ZED"), _o(supplier="abc"), _o(supplier="ZED", days=9)])
		self.assertEqual([(r["supplier"], r["orders"]) for r in rows], [("abc", 1), ("ZED", 2)])

	def test_nothing_received_is_no_rows(self):
		self.assertEqual(st.summarize([]), [])
		self.assertEqual(st.summarize([_o(per=0, days=0, last=None)]), [])


class Hint(unittest.TestCase):
	def test_median_and_count(self):
		got = st.hint([_o(days=d) for d in (3, 30, 5)], D(2025, 12, 18))
		self.assertEqual(got, {"orders": 3, "median_days": 5.0, "since": "2025-12-18"})

	def test_supplier_with_nothing_received(self):
		self.assertEqual(st.hint([], D(2025, 12, 18))["orders"], 0)
		self.assertIsNone(st.hint([], D(2025, 12, 18))["median_days"])

	def test_window_is_365_days_to_the_sites_today(self):
		_reset(orders=[_o(days=4)], today="2026-12-18")
		got = st.supplier_hint("SUP-A")
		self.assertEqual(got, {"orders": 1, "median_days": 4.0, "since": "2025-12-18", "supplier": "SUP-A"})
		filters = STATE["calls"][0]["filters"]
		self.assertIn(["custom_last_received_date", ">=", "2025-12-18"], filters)
		self.assertIn(["custom_last_received_date", "<=", "2026-12-18"], filters)
		self.assertIn(["supplier", "=", "SUP-A"], filters)


class Query(unittest.TestCase):
	def test_fully_received_submitted_only_and_every_filter_optional(self):
		_reset()
		st.received_orders()
		call = STATE["calls"][0]
		self.assertEqual(call["doctype"], "Purchase Order")
		self.assertEqual(
			call["filters"],
			[
				["docstatus", "=", 1],
				["per_received", ">=", 100.0],
				["custom_last_received_date", "is", "set"],
			],
		)
		self.assertEqual(call["limit"], 0)

	def test_project_filter(self):
		_reset()
		st.received_orders(project="PRJ-1")
		self.assertIn(["project", "=", "PRJ-1"], STATE["calls"][0]["filters"])

	def test_nothing_before_the_columns_exist(self):
		_reset(has_column=False)
		self.assertEqual(st.received_orders(), [])
		_reset(raise_on="has_column")
		self.assertEqual(st.received_orders(), [])
		self.assertEqual(STATE["calls"], [])

	def test_fields_are_plain_names(self):
		for field in st.ORDER_FIELDS:
			self.assertRegex(field, r"^[a-z_]+$")

	def test_boundary_is_po_received_dates(self):
		sys.modules.pop("erpnext_enhancements.po_received_dates", None)
		from erpnext_enhancements import po_received_dates

		self.assertEqual(st.FULLY_RECEIVED, po_received_dates.FULLY_RECEIVED)
		self.assertIn("custom_last_received_date", st.ORDER_FIELDS)
		self.assertEqual(po_received_dates.LAST_FIELD, "custom_last_received_date")
		self.assertEqual(po_received_dates.TURNAROUND_FIELD, "custom_turnaround_days")


class Endpoint(unittest.TestCase):
	def test_get_only(self):
		self.assertEqual(api.get_supplier_turnaround._methods, ["GET"])

	def test_refuses_a_caller_who_cannot_read_orders(self):
		_reset(may_read=False)
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			api.get_supplier_turnaround("SUP-A")
		self.assertEqual(STATE["calls"], [])

	def test_blank_supplier_asks_nothing(self):
		_reset()
		self.assertEqual(api.get_supplier_turnaround("  ")["orders"], 0)
		self.assertEqual(STATE["calls"], [])

	def test_answer(self):
		_reset(orders=[_o(days=2), _o(days=8)])
		self.assertEqual(api.get_supplier_turnaround("SUP-A")["median_days"], 5.0)


class Report(unittest.TestCase):
	def test_columns_are_the_summary_keys(self):
		_reset(orders=[_o(expected="2026-11-08", required="2026-11-09")])
		columns, rows, _, _, summary = report.execute({"supplier": "SUP-A"})
		self.assertEqual({c["fieldname"] for c in columns}, set(rows[0]))
		self.assertEqual([s["value"] for s in summary], [1, 1])
		self.assertIn(["supplier", "=", "SUP-A"], STATE["calls"][0]["filters"])

	def test_no_filters_at_all(self):
		_reset()
		_columns, rows, *_ = report.execute(None)
		self.assertEqual(rows, [])

	def test_report_json(self):
		doc = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
		self.assertEqual(doc["name"], "Supplier Delivery Turnaround")
		self.assertEqual(doc["report_type"], "Script Report")
		self.assertEqual(doc["ref_doctype"], "Purchase Order")
		self.assertEqual(doc["module"], "Inventory Enhancements")
		self.assertEqual(
			sorted(r["role"] for r in doc["roles"]),
			["PO Creator", "Purchase Manager", "Purchase User", "Stock User"],
		)

	def test_js_filters_are_the_ones_the_server_reads(self):
		js = REPORT_JS.read_text(encoding="utf-8")
		self.assertIn('frappe.query_reports["Supplier Delivery Turnaround"]', js)
		filters = set(re.findall(r'fieldname: "(\w+)"', js))
		self.assertEqual(filters, {"from_date", "to_date", "supplier", "project"})
		source = (REPORT_DIR / "supplier_delivery_turnaround.py").read_text(encoding="utf-8")
		self.assertEqual(set(re.findall(r'filters\.get\("(\w+)"\)', source)), filters)
		# No filter is required: frappe 16 sends only filters that hold a value.
		self.assertNotIn("reqd", js)


class FormScript(unittest.TestCase):
	def test_loaded_on_the_purchase_order(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		for node in tree.body:
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "doctype_js":
				doctype_js = ast.literal_eval(node.value)
		self.assertIn("public/js/po_supplier_turnaround.js", doctype_js["Purchase Order"])

	def test_calls_the_endpoint_by_get_and_writes_no_field(self):
		js = FORM_JS.read_text(encoding="utf-8")
		self.assertIn('method: "erpnext_enhancements.api.supplier_turnaround.get_supplier_turnaround"', js)
		self.assertIn('type: "GET"', js)
		self.assertTrue(hasattr(api, "get_supplier_turnaround"))
		code = re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)
		for write in ("frm.set_value", "frappe.model.set_value", "frm.doc.schedule_date =", "frm.dirty"):
			self.assertNotIn(write, code)
		self.assertIn("frm.doc.docstatus !== 0", code)

	@unittest.skipUnless(shutil.which("node"), "node is not installed")
	def test_help_line_in_node(self):
		harness = """
const fs = require("fs");
global.frappe = { provide: (path) => { let o = global; for (const p of path.split(".")) o = o[p] = o[p] || {}; },
	ui: { form: { on: () => {} } } };
global.__ = (text, args) => text.replace(/\\{(\\d)\\}/g, (_, i) => String(args[i]));
global.cint = (v) => parseInt(v || 0, 10) || 0;
global.flt = (v) => parseFloat(v || 0) || 0;
eval(fs.readFileSync(process.argv[1], "utf8"));
const m = erpnext_enhancements.po_turnaround.message;
console.log(JSON.stringify([m(null), m({orders: 0}), m({orders: 1, median_days: 6}),
	m({orders: 4, median_days: 8.5}), m({orders: 3, median_days: 9.0})]));
"""
		out = subprocess.run(
			["node", "-e", harness, str(FORM_JS)], capture_output=True, text=True, timeout=60, check=True
		).stdout
		got = json.loads(out)
		self.assertEqual(got[0], "")
		self.assertIn("No orders", got[1])
		self.assertIn("took 6 days", got[2])
		self.assertIn("Usually 8.5 days", got[3])
		self.assertIn("median of 4 orders", got[3])
		self.assertIn("Usually 9 days", got[4])


if __name__ == "__main__":
	unittest.main()
