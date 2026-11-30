"""Bench-free tests for the QuickBooks Invoice Total Check report (v1.850.0), cutover gate G12.

What is pinned:

* **The classification.** Only a draft whose mapping is Clean and whose total differs is
  ``refreshable``; a flagged draft goes to the Record Matching page, a posted invoice to a
  person, and a payload with no ``TotalAmt`` is "no total", never a $0 total.
* **The query reads the payload Refresh draft reads.** ``ROWS_SQL`` takes the newest stored
  payload by ``creation``, the order ``mapping._latest_raw_payload`` uses. If the two drift,
  the report would call a draft wrong that Refresh draft then rebuilds from different data.
* **The button.** The page script calls the real, POST-only ``core.api.refresh_drafts``, sends
  only ``refreshable`` rows as ``{entity_type: "Invoice", qbo_id}``, and chunks under the
  server's own ceiling (``matching.MAX_REVIEW_ITEMS``).
* **The wiring.** The report JSON, its roles and its gate line in the cutover runbook.

A frappe stub is installed in ``setUpModule`` and removed in ``tearDownModule``; the suite has
its own CI step so it cannot cross-talk with the other QuickBooks suites' stubs.

Run: python -m unittest erpnext_enhancements.tests.test_quickbooks_invoice_total_check -v
"""

import datetime
import importlib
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
REPORT_DIR = APP / "quickbooks_online" / "report" / "quickbooks_invoice_total_check"
REPORT_PY = REPORT_DIR / "quickbooks_invoice_total_check.py"
REPORT_JS = REPORT_DIR / "quickbooks_invoice_total_check.js"
REPORT_JSON = REPORT_DIR / "quickbooks_invoice_total_check.json"
CORE = APP / "quickbooks_online" / "core"
RUNBOOK = REPO_ROOT / "docs" / "migration" / "wi051-cutover-runbook.md"
MODULE = "erpnext_enhancements.quickbooks_online.report.quickbooks_invoice_total_check.quickbooks_invoice_total_check"

_SAVED = {}
report = None


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc


class _Thrown(Exception):
	pass


def _flt(value, precision=None):
	number = float(value or 0)
	return round(number, precision) if precision is not None else number


def _cint(value):
	try:
		return int(float(value or 0))
	except (TypeError, ValueError):
		return 0


def _getdate(value=None):
	if isinstance(value, datetime.date):
		return value
	return datetime.date.fromisoformat(str(value)[:10])


def _throw(message, *args, **kwargs):
	raise _Thrown(message)


def setUpModule():
	global report
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe._dict = _Dict
	frappe.throw = _throw
	frappe.db = types.SimpleNamespace(sql=None)
	frappe.get_all = None
	utils = types.ModuleType("frappe.utils")
	utils.cint = _cint
	utils.flt = _flt
	utils.getdate = _getdate
	utils.today = lambda: "2026-11-30"
	frappe.utils = utils
	for name, module in (("frappe", frappe), ("frappe.utils", utils)):
		_SAVED[name] = sys.modules.get(name)
		sys.modules[name] = module
	sys.modules.pop(MODULE, None)
	report = importlib.import_module(MODULE)


def tearDownModule():
	for name, module in _SAVED.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module
	sys.modules.pop(MODULE, None)


def _raw(name, docstatus=0, conflict="Clean", total=100.0, payload="px"):
	return _Dict(
		sales_invoice=name,
		posting_date=datetime.date(2026, 3, 1),
		docstatus=docstatus,
		erpnext_total=total,
		currency="USD",
		qbo_id="Q" + name,
		conflict_status=conflict,
		payload_name=payload,
	)


class QboTotal(unittest.TestCase):
	def test_reads_total_amt(self):
		self.assertEqual(report.qbo_total(json.dumps({"TotalAmt": 1234.56})), 1234.56)

	def test_a_real_zero_is_zero(self):
		self.assertEqual(report.qbo_total(json.dumps({"TotalAmt": 0})), 0.0)

	def test_no_total_is_none_not_zero(self):
		for text in (json.dumps({"Id": "1"}), json.dumps({"TotalAmt": ""}), "", None, "not json", "[1]"):
			with self.subTest(text=text):
				self.assertIsNone(report.qbo_total(text))


class Classify(unittest.TestCase):
	def test_no_total(self):
		self.assertEqual(report.classify(0, "Clean", None), report.ACTION_NO_TOTAL)

	def test_match_within_a_cent(self):
		self.assertEqual(report.classify(0, "Clean", 0.004), report.ACTION_MATCHES)
		self.assertEqual(report.classify(1, "Clean", -0.009), report.ACTION_MATCHES)

	def test_posted_goes_to_a_person(self):
		self.assertEqual(report.classify(1, "Clean", 435.0), report.ACTION_POSTED)

	def test_clean_draft_is_refreshed(self):
		self.assertEqual(report.classify(0, "Clean", 435.0), report.ACTION_REFRESH)

	def test_flagged_draft_stays_on_record_matching(self):
		for state in ("Pending Review", "QuickBooks Changed", "Conflict", "", None):
			with self.subTest(state=state):
				self.assertEqual(report.classify(0, state, -12.5), report.ACTION_FLAGGED)


class BuildRows(unittest.TestCase):
	def test_only_a_clean_draft_that_differs_is_refreshable(self):
		raw = [
			_raw("A", total=1150.0, payload="pa"),
			_raw("B", total=700.0, payload="pb"),
			_raw("C", conflict="QuickBooks Changed", total=900.0, payload="pc"),
			_raw("D", docstatus=1, total=935.0, payload="pd"),
			_raw("E", total=50.0, payload="pe"),
		]
		totals = {"pa": 715.0, "pb": 700.0, "pc": 800.0, "pd": 500.0, "pe": None}
		rows = {row["sales_invoice"]: row for row in report.build_rows(raw, totals)}
		self.assertEqual(rows["A"]["difference"], 435.0)
		self.assertEqual(rows["A"]["refreshable"], 1)
		self.assertEqual(rows["B"]["action"], report.ACTION_MATCHES)
		self.assertEqual(rows["C"]["action"], report.ACTION_FLAGGED)
		self.assertEqual(rows["D"]["action"], report.ACTION_POSTED)
		self.assertEqual(rows["D"]["status"], "Submitted")
		self.assertIsNone(rows["E"]["difference"])
		self.assertEqual(rows["E"]["action"], report.ACTION_NO_TOTAL)
		self.assertEqual([k for k, r in rows.items() if r["refreshable"]], ["A"])

	def test_missing_payload_reads_as_no_total(self):
		(row,) = report.build_rows([_raw("A", payload=None)], {})
		self.assertEqual(row["action"], report.ACTION_NO_TOTAL)

	def test_summary_counts(self):
		raw = [_raw("A", total=1150.0, payload="pa"), _raw("B", payload="pb"), _raw("C", payload="pc")]
		rows = report.build_rows(raw, {"pa": 715.0, "pb": 100.0, "pc": None})
		summary = {item["label"]: item["value"] for item in report.get_summary(rows)}
		self.assertEqual(summary["Linked invoices checked"], 3)
		self.assertEqual(summary["Totals that differ"], 1)
		self.assertEqual(summary["Clean drafts to refresh"], 1)
		self.assertEqual(summary["ERPNext minus QuickBooks"], 435.0)
		self.assertEqual(summary["No QuickBooks total"], 1)


class Execute(unittest.TestCase):
	def setUp(self):
		self.calls = []
		frappe = sys.modules["frappe"]

		def sql(query, values=None, as_dict=False):
			self.calls.append(values)
			return [_raw("A", total=1150.0, payload="pa"), _raw("B", payload="pb")]

		def get_all(doctype, filters=None, fields=None):
			self.assertEqual(doctype, "QuickBooks Raw Payload")
			self.assertEqual(filters, {"name": ["in", ["pa", "pb"]]})
			return [
				_Dict(name="pa", payload=json.dumps({"TotalAmt": 715})),
				_Dict(name="pb", payload=json.dumps({"TotalAmt": 100})),
			]

		frappe.db.sql = sql
		frappe.get_all = get_all

	def test_defaults_hide_matches_and_read_drafts(self):
		columns, data, _message, _chart, summary = report.execute({})
		self.assertEqual([row["sales_invoice"] for row in data], ["A"])
		self.assertEqual(self.calls[0]["docstatuses"], (0,))
		self.assertEqual(self.calls[0]["entity"], "Invoice")
		self.assertEqual(self.calls[0]["from_date"], datetime.date(2026, 1, 1))
		self.assertEqual(self.calls[0]["to_date"], datetime.date(2026, 11, 30))
		self.assertIn("refreshable", data[0])
		self.assertNotIn("refreshable", [c["fieldname"] for c in columns])

	def test_show_everything_and_status_choice(self):
		_columns, data, *_rest = report.execute(
			{
				"only_mismatches": 0,
				"status": "Draft and Submitted",
				"from_date": "2026-01-01",
				"to_date": "2026-09-30",
			}
		)
		self.assertEqual(len(data), 2)
		self.assertEqual(self.calls[0]["docstatuses"], (0, 1))

	def test_from_after_to_is_refused(self):
		with self.assertRaises(_Thrown):
			report.execute({"from_date": "2026-10-01", "to_date": "2026-09-30"})


class SameDataAsRefreshDraft(unittest.TestCase):
	def test_newest_payload_by_creation_in_both(self):
		mapping = (CORE / "mapping.py").read_text(encoding="utf-8")
		body = mapping.split("def _latest_raw_payload", 1)[1].split("\ndef ", 1)[0]
		self.assertIn('order_by="creation desc"', body)
		sql = re.sub(r"\s+", " ", report.ROWS_SQL)
		self.assertIn("ORDER BY p.creation DESC LIMIT 1", sql)
		self.assertIn("p.qbo_entity_type = m.qbo_entity_type AND p.qbo_id = m.qbo_id", sql)

	def test_query_joins_only_live_invoice_mappings(self):
		sql = re.sub(r"\s+", " ", report.ROWS_SQL)
		self.assertIn("m.erpnext_doctype = 'Sales Invoice'", sql)
		self.assertIn("m.deleted = 0", sql)
		self.assertIn("m.qbo_entity_type = %(entity)s", sql)
		self.assertEqual(report.ENTITY, "Invoice")


class TheButton(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.js = REPORT_JS.read_text(encoding="utf-8")

	def test_calls_the_real_post_only_endpoint(self):
		match = re.search(r'REFRESH_METHOD = "([\w.]+)"', self.js)
		self.assertIsNotNone(match)
		module_path, function = match.group(1).rsplit(".", 1)
		self.assertEqual(module_path, "erpnext_enhancements.quickbooks_online.core.api")
		api = (CORE / "api.py").read_text(encoding="utf-8")
		self.assertRegex(api, r'@frappe\.whitelist\(methods=\["POST"\]\)\ndef ' + function + r"\(items\):")

	def test_chunks_under_the_server_ceiling(self):
		chunk = int(re.search(r"const CHUNK = (\d+);", self.js).group(1))
		matching = (CORE / "matching.py").read_text(encoding="utf-8")
		ceiling = int(re.search(r"^MAX_REVIEW_ITEMS = (\d+)", matching, re.M).group(1))
		self.assertLessEqual(chunk, ceiling)

	def test_sends_only_refreshable_rows_as_invoices(self):
		self.assertIn("row && row.refreshable && row.qbo_id", self.js)
		self.assertIn('entity_type: "Invoice", qbo_id: row.qbo_id', self.js)

	def test_asks_first_and_escapes_server_text(self):
		self.assertIn("frappe.confirm(", self.js)
		self.assertIn("frappe.utils.escape_html", self.js)

	def test_registers_under_the_report_name(self):
		data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
		self.assertIn(f'frappe.query_reports["{data["report_name"]}"]', self.js)


class Wiring(unittest.TestCase):
	def test_report_record(self):
		data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
		self.assertEqual(data["report_type"], "Script Report")
		self.assertEqual(data["module"], "QuickBooks Online")
		self.assertEqual(data["ref_doctype"], "Sales Invoice")
		self.assertEqual(
			{row["role"] for row in data["roles"]}, {"System Manager", "Accounts Manager", "Accounts User"}
		)

	def test_runbook_gate_names_the_report(self):
		text = RUNBOOK.read_text(encoding="utf-8")
		gate = [line for line in text.splitlines() if line.startswith("| G12 |")]
		self.assertEqual(len(gate), 1)
		self.assertIn("QuickBooks Invoice Total Check", gate[0])


if __name__ == "__main__":
	unittest.main()
