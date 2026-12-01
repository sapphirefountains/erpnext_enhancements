"""Bench-free tests for the QuickBooks Invoice Total Check report (v1.850.0), cutover gate G12.

What is pinned:

* **The classification.** Only a draft whose mapping is Clean, whose total differs by more than
  the mapper's rounding allowance and that nobody has edited since its last sync is
  ``refreshable``. A difference within ``mapping._sales_rounding_tolerance`` (the real function,
  read from ``mapping.py``) is "rounding", a match. A flagged draft goes to the Record Matching
  page, a posted invoice and an edited draft to a person, and a payload with no ``TotalAmt`` is
  "no total", never a $0 total, and it keeps G12 red.
* **Both QuickBooks types that become a Sales Invoice** (Invoice, SalesReceipt) are checked, and
  each row is refreshed as its own type.
* **The query reads the payload Refresh draft reads.** ``ROWS_SQL`` takes the newest stored
  payload by ``creation``, the order ``mapping._latest_raw_payload`` uses.
* **The button.** The page script calls the real, POST-only ``core.api.refresh_drafts``, sends
  only ``refreshable`` rows, chunks under the server's own ceiling (``matching.MAX_REVIEW_ITEMS``)
  and is shown only to the roles that endpoint accepts (``QBO_OPERATOR_ROLES``).
* **The index patch** skips an existing index, builds it online (``INPLACE``, ``LOCK=NONE``) with
  a short lock wait, never raises, and shares its name and columns with the controller's
  ``on_doctype_update``.
* **The wiring.** The report JSON, its roles and its gate line in the cutover runbook.

A frappe stub (and a stand-in ``core.mapping`` holding the real ``_sales_rounding_tolerance``) is
installed in ``setUpModule`` and removed in ``tearDownModule``; the suite has its own CI step so it
cannot cross-talk with the other QuickBooks suites' stubs.

Run: python -m unittest erpnext_enhancements.tests.test_quickbooks_invoice_total_check -v
"""

import ast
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
REPORT_JS = REPORT_DIR / "quickbooks_invoice_total_check.js"
REPORT_JSON = REPORT_DIR / "quickbooks_invoice_total_check.json"
CORE = APP / "quickbooks_online" / "core"
PATCHES_TXT = APP / "patches.txt"
RUNBOOK = REPO_ROOT / "docs" / "migration" / "wi051-cutover-runbook.md"
MODULE = "erpnext_enhancements.quickbooks_online.report.quickbooks_invoice_total_check.quickbooks_invoice_total_check"
MAPPING = "erpnext_enhancements.quickbooks_online.core.mapping"
CONTROLLER = "erpnext_enhancements.quickbooks_online.doctype.quickbooks_raw_payload.quickbooks_raw_payload"
PATCH = "erpnext_enhancements.patches.add_raw_payload_lookup_index"
STUBBED = ("frappe", "frappe.utils", "frappe.model", "frappe.model.document", MAPPING)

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


def _get_datetime(value=None):
	if isinstance(value, datetime.datetime):
		return value
	return datetime.datetime.fromisoformat(str(value))


def _throw(message, *args, **kwargs):
	raise _Thrown(message)


def _real_mapping_function(name):
	"""Compile one top-level function out of ``core/mapping.py`` on its own, so the report is
	tested against the mapper's real rule without importing the whole mapper."""
	tree = ast.parse((CORE / "mapping.py").read_text(encoding="utf-8"))
	node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
	namespace = {}
	exec(compile(ast.Module(body=[node], type_ignores=[]), "mapping.py", "exec"), namespace)
	return namespace[name]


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
	utils.get_datetime = _get_datetime
	utils.today = lambda: "2026-11-30"
	frappe.utils = utils
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = type("Document", (), {})
	mapping = types.ModuleType(MAPPING)
	mapping._sales_rounding_tolerance = _real_mapping_function("_sales_rounding_tolerance")
	for name, module in zip(STUBBED, (frappe, utils, model, document, mapping), strict=True):
		_SAVED[name] = sys.modules.get(name)
		sys.modules[name] = module
	for name in (MODULE, CONTROLLER, PATCH):
		sys.modules.pop(name, None)
	report = importlib.import_module(MODULE)


def tearDownModule():
	for name, module in _SAVED.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module
	for name in (MODULE, CONTROLLER, PATCH):
		sys.modules.pop(name, None)


SYNCED = datetime.datetime(2026, 11, 10, 15, 20, 9)


def _raw(
	name,
	docstatus=0,
	conflict="Clean",
	total=100.0,
	payload="px",
	entity="Invoice",
	item_rows=1,
	modified=datetime.datetime(2026, 11, 10, 15, 20, 8),
	modified_by="Administrator",
	last_synced_at=SYNCED,
):
	return _Dict(
		sales_invoice=name,
		posting_date=datetime.date(2026, 3, 1),
		docstatus=docstatus,
		erpnext_total=total,
		currency="USD",
		modified=modified,
		modified_by=modified_by,
		item_rows=item_rows,
		qbo_entity_type=entity,
		qbo_id="Q" + name,
		conflict_status=conflict,
		last_synced_at=last_synced_at,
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


class Rounding(unittest.TestCase):
	def test_tolerance_is_the_mappers(self):
		self.assertEqual(report.rounding_tolerance(1), 0.02)
		self.assertEqual(report.rounding_tolerance(2), 0.02)
		self.assertAlmostEqual(report.rounding_tolerance(17), 0.17)
		self.assertEqual(report.rounding_tolerance(None), 0.02)

	def test_a_penny_on_one_line_is_rounding_not_a_refresh(self):
		# The three Wave 1 drafts of 2026-12-01: off by exactly $0.01.
		self.assertEqual(
			report.classify(0, "Clean", 0.01, report.rounding_tolerance(1)), report.ACTION_ROUNDING
		)
		self.assertEqual(
			report.classify(0, "Clean", -0.02, report.rounding_tolerance(1)), report.ACTION_ROUNDING
		)

	def test_past_the_allowance_is_a_difference(self):
		self.assertEqual(
			report.classify(0, "Clean", 0.03, report.rounding_tolerance(2)), report.ACTION_REFRESH
		)
		self.assertEqual(
			report.classify(0, "Clean", 0.17, report.rounding_tolerance(17)), report.ACTION_ROUNDING
		)
		self.assertEqual(
			report.classify(0, "Clean", 0.18, report.rounding_tolerance(17)), report.ACTION_REFRESH
		)

	def test_rounding_rows_are_hidden_and_never_refreshed(self):
		(row,) = report.build_rows([_raw("A", total=100.01, item_rows=1, payload="pa")], {"pa": 100.0})
		self.assertEqual(row["action"], report.ACTION_ROUNDING)
		self.assertEqual(row["refreshable"], 0)
		self.assertIn(report.ACTION_ROUNDING, report.AGREEING)


class Classify(unittest.TestCase):
	def test_no_total(self):
		self.assertEqual(report.classify(0, "Clean", None), report.ACTION_NO_TOTAL)

	def test_exact_match(self):
		self.assertEqual(report.classify(0, "Clean", 0.0), report.ACTION_MATCHES)

	def test_posted_goes_to_a_person(self):
		self.assertEqual(report.classify(1, "Clean", 435.0), report.ACTION_POSTED)

	def test_clean_draft_is_refreshed(self):
		self.assertEqual(report.classify(0, "Clean", 435.0), report.ACTION_REFRESH)

	def test_edited_clean_draft_is_held_for_a_person(self):
		self.assertEqual(report.classify(0, "Clean", 435.0, edited=True), report.ACTION_EDITED)

	def test_flagged_draft_stays_on_record_matching(self):
		for state in ("Pending Review", "QuickBooks Changed", "Conflict", "", None):
			with self.subTest(state=state):
				self.assertEqual(report.classify(0, state, -12.5), report.ACTION_FLAGGED)
				self.assertEqual(report.classify(0, state, -12.5, edited=True), report.ACTION_FLAGGED)

	def test_what_keeps_g12_red(self):
		self.assertEqual(
			report.BLOCKS_G12, {report.ACTION_REFRESH, report.ACTION_EDITED, report.ACTION_NO_TOTAL}
		)


class EditedSinceSync(unittest.TestCase):
	def test_the_import_is_not_a_person(self):
		self.assertFalse(
			report.edited_since_sync(SYNCED + datetime.timedelta(days=3), "Administrator", SYNCED)
		)
		self.assertFalse(report.edited_since_sync(SYNCED, "", SYNCED))

	def test_a_person_saving_after_the_sync(self):
		later = SYNCED + datetime.timedelta(minutes=5)
		self.assertTrue(report.edited_since_sync(later, "lisa@example.com", SYNCED))

	def test_a_persons_own_refresh_is_not_an_edit(self):
		# Refresh draft saves, then save_mapping stamps last_synced_at after it.
		earlier = SYNCED - datetime.timedelta(seconds=1)
		self.assertFalse(report.edited_since_sync(earlier, "lisa@example.com", SYNCED))

	def test_no_sync_stamp_and_a_person_saved_it(self):
		self.assertTrue(report.edited_since_sync(SYNCED, "lisa@example.com", None))

	def test_string_datetimes(self):
		self.assertTrue(
			report.edited_since_sync("2026-11-12 09:00:00", "lisa@example.com", "2026-11-10 15:20:09")
		)


class BuildRows(unittest.TestCase):
	def test_only_an_unedited_clean_draft_that_differs_is_refreshable(self):
		raw = [
			_raw("A", total=1150.0, payload="pa"),
			_raw("B", total=700.0, payload="pb"),
			_raw("C", conflict="QuickBooks Changed", total=900.0, payload="pc"),
			_raw("D", docstatus=1, total=935.0, payload="pd"),
			_raw("E", total=50.0, payload="pe"),
			_raw(
				"F",
				total=200.0,
				payload="pf",
				modified_by="lisa@example.com",
				modified=SYNCED.replace(day=20),
			),
			_raw("G", total=310.0, payload="pg", entity="SalesReceipt"),
		]
		totals = {"pa": 715.0, "pb": 700.0, "pc": 800.0, "pd": 500.0, "pe": None, "pf": 150.0, "pg": 300.0}
		rows = {row["sales_invoice"]: row for row in report.build_rows(raw, totals)}
		self.assertEqual(rows["A"]["difference"], 435.0)
		self.assertEqual(rows["B"]["action"], report.ACTION_MATCHES)
		self.assertEqual(rows["C"]["action"], report.ACTION_FLAGGED)
		self.assertEqual(rows["D"]["action"], report.ACTION_POSTED)
		self.assertEqual(rows["D"]["status"], "Submitted")
		self.assertIsNone(rows["E"]["difference"])
		self.assertEqual(rows["E"]["action"], report.ACTION_NO_TOTAL)
		self.assertEqual(rows["F"]["action"], report.ACTION_EDITED)
		self.assertEqual(rows["G"]["qbo_entity_type"], "SalesReceipt")
		self.assertEqual(sorted(k for k, r in rows.items() if r["refreshable"]), ["A", "G"])

	def test_missing_payload_reads_as_no_total(self):
		(row,) = report.build_rows([_raw("A", payload=None)], {})
		self.assertEqual(row["action"], report.ACTION_NO_TOTAL)

	def test_summary_counts(self):
		raw = [
			_raw("A", total=1150.0, payload="pa"),
			_raw("B", payload="pb"),
			_raw("C", payload="pc"),
			_raw("D", total=100.01, payload="pd"),
		]
		rows = report.build_rows(raw, {"pa": 715.0, "pb": 100.0, "pc": None, "pd": 100.0})
		summary = {item["label"]: item["value"] for item in report.get_summary(rows)}
		self.assertEqual(summary["Linked invoices checked"], 4)
		self.assertEqual(summary["Keeping gate G12 red"], 2)
		self.assertEqual(summary["Clean drafts to refresh"], 1)
		self.assertEqual(summary["Totals that differ"], 1)
		self.assertEqual(summary["ERPNext minus QuickBooks"], 435.0)
		self.assertEqual(summary["Within rounding"], 1)
		self.assertEqual(summary["No QuickBooks total"], 1)


class Execute(unittest.TestCase):
	def setUp(self):
		self.calls = []
		frappe = sys.modules["frappe"]

		def sql(query, values=None, as_dict=False):
			self.calls.append(values)
			return [
				_raw("A", total=1150.0, payload="pa"),
				_raw("B", payload="pb"),
				_raw("C", total=100.01, payload="pc"),
			]

		def get_all(doctype, filters=None, fields=None):
			self.assertEqual(doctype, "QuickBooks Raw Payload")
			self.assertEqual(filters, {"name": ["in", ["pa", "pb", "pc"]]})
			return [
				_Dict(name="pa", payload=json.dumps({"TotalAmt": 715})),
				_Dict(name="pb", payload=json.dumps({"TotalAmt": 100})),
				_Dict(name="pc", payload=json.dumps({"TotalAmt": 100})),
			]

		frappe.db.sql = sql
		frappe.get_all = get_all

	def test_defaults_hide_matches_and_rounding_and_read_drafts(self):
		columns, data, _message, _chart, summary = report.execute({})
		self.assertEqual([row["sales_invoice"] for row in data], ["A"])
		self.assertEqual(self.calls[0]["docstatuses"], (0,))
		self.assertEqual(self.calls[0]["entities"], ("Invoice", "SalesReceipt"))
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
		self.assertEqual(len(data), 3)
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

	def test_query_joins_only_live_sales_invoice_mappings(self):
		sql = re.sub(r"\s+", " ", report.ROWS_SQL)
		self.assertIn("m.erpnext_doctype = 'Sales Invoice'", sql)
		self.assertIn("m.deleted = 0", sql)
		self.assertIn("m.qbo_entity_type IN %(entities)s", sql)
		self.assertIn("item.parent = si.name AND item.parenttype = 'Sales Invoice'", sql)
		self.assertEqual(report.ENTITIES, ("Invoice", "SalesReceipt"))

	def test_both_types_are_ones_refresh_draft_accepts(self):
		constants = (CORE / "constants.py").read_text(encoding="utf-8")
		block = constants.split("TRANSACTION_ENTITIES = [", 1)[1].split("]", 1)[0]
		for entity in report.ENTITIES:
			self.assertIn(f'"{entity}"', block)


class TheButton(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.js = REPORT_JS.read_text(encoding="utf-8")
		cls.api = (CORE / "api.py").read_text(encoding="utf-8")

	def test_calls_the_real_post_only_endpoint(self):
		match = re.search(r'REFRESH_METHOD = "([\w.]+)"', self.js)
		self.assertIsNotNone(match)
		module_path, function = match.group(1).rsplit(".", 1)
		self.assertEqual(module_path, "erpnext_enhancements.quickbooks_online.core.api")
		self.assertRegex(
			self.api, r'@frappe\.whitelist\(methods=\["POST"\]\)\ndef ' + function + r"\(items\):"
		)

	def test_chunks_under_the_server_ceiling(self):
		chunk = int(re.search(r"const CHUNK = (\d+);", self.js).group(1))
		matching = (CORE / "matching.py").read_text(encoding="utf-8")
		ceiling = int(re.search(r"^MAX_REVIEW_ITEMS = (\d+)", matching, re.M).group(1))
		self.assertLessEqual(chunk, ceiling)

	def test_sends_only_refreshable_rows_as_their_own_type(self):
		self.assertIn("row && row.refreshable && row.qbo_id && row.qbo_entity_type", self.js)
		self.assertIn("entity_type: row.qbo_entity_type, qbo_id: row.qbo_id", self.js)
		self.assertNotIn('entity_type: "Invoice"', self.js)

	def test_shown_only_to_the_roles_the_endpoint_accepts(self):
		js_roles = json.loads(re.search(r"const OPERATOR_ROLES = (\[[^\]]*\]);", self.js).group(1))
		api_roles = ast.literal_eval(re.search(r"^QBO_OPERATOR_ROLES = (\([^)]*\))", self.api, re.M).group(1))
		self.assertEqual(set(js_roles), set(api_roles))
		self.assertRegex(
			self.js, r"if \(frappe\.user\.has_role\(OPERATOR_ROLES\)\) \{\s*report\.page\.add_inner_button"
		)

	def test_asks_first_and_escapes_server_text(self):
		self.assertIn("frappe.confirm(", self.js)
		self.assertIn("frappe.utils.escape_html", self.js)

	def test_registers_under_the_report_name(self):
		data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
		self.assertIn(f'frappe.query_reports["{data["report_name"]}"]', self.js)


class IndexPatch(unittest.TestCase):
	def setUp(self):
		self.sql = []
		self.logged = []
		self.has_index = False
		frappe = sys.modules["frappe"]
		frappe.db = types.SimpleNamespace(
			has_index=lambda table, name: self.has_index,
			commit=lambda: None,
			sql=self._sql,
			add_index=lambda doctype, fields, index_name=None: self.sql.append(
				("add_index", doctype, fields, index_name)
			),
		)
		frappe.log_error = lambda title=None, message=None: self.logged.append((title, message))
		self.fail_on = None
		sys.modules.pop(PATCH, None)
		sys.modules.pop(CONTROLLER, None)
		self.patch = importlib.import_module(PATCH)
		self.controller = importlib.import_module(CONTROLLER)

	def _sql(self, query, *args, **kwargs):
		self.sql.append(query)
		if self.fail_on and self.fail_on in query:
			raise RuntimeError("Lock wait timeout exceeded")

	def test_skips_an_existing_index(self):
		self.has_index = True
		self.patch.execute()
		self.assertEqual(self.sql, [])

	def test_builds_it_online_with_a_short_lock_wait(self):
		self.patch.execute()
		alter = next(q for q in self.sql if q.startswith("ALTER TABLE"))
		self.assertIn("ADD INDEX IF NOT EXISTS `qbo_entity_type_qbo_id_creation_index`", alter)
		self.assertIn("(`qbo_entity_type`, `qbo_id`, `creation`)", alter)
		self.assertIn("ALGORITHM=INPLACE, LOCK=NONE", alter)
		self.assertEqual(self.sql[0], "SET SESSION lock_wait_timeout = 60")
		self.assertEqual(self.sql[-1], "SET SESSION lock_wait_timeout = DEFAULT")

	def test_a_failure_is_logged_never_raised(self):
		self.fail_on = "ALTER TABLE"
		self.patch.execute()  # must not raise: a raising patch stops the deploy's migrate
		self.assertEqual(len(self.logged), 1)
		self.assertIn("Lock wait timeout exceeded", self.logged[0][1])
		self.assertEqual(self.sql[-1], "SET SESSION lock_wait_timeout = DEFAULT")

	def test_controller_and_patch_name_the_same_index(self):
		self.controller.on_doctype_update()
		(call,) = [entry for entry in self.sql if isinstance(entry, tuple)]
		self.assertEqual(call[1], "QuickBooks Raw Payload")
		self.assertEqual(tuple(call[2]), self.patch.PAYLOAD_LOOKUP_FIELDS)
		self.assertEqual(call[3], self.patch.PAYLOAD_LOOKUP_INDEX)

	def test_registered_after_model_sync(self):
		text = PATCHES_TXT.read_text(encoding="utf-8")
		post = text.split("[post_model_sync]", 1)[1]
		lines = [line.strip() for line in post.splitlines() if line.strip() and not line.startswith("#")]
		self.assertIn(PATCH, lines)


class Wiring(unittest.TestCase):
	def test_report_record(self):
		data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
		self.assertEqual(data["report_type"], "Script Report")
		self.assertEqual(data["module"], "QuickBooks Online")
		self.assertEqual(data["ref_doctype"], "Sales Invoice")
		# Revenue rule (2026-11-19): Accounts Manager and System Manager only.
		self.assertEqual({row["role"] for row in data["roles"]}, {"System Manager", "Accounts Manager"})

	def test_runbook_gate_names_the_report_and_every_blocking_row(self):
		text = RUNBOOK.read_text(encoding="utf-8")
		gate = [line for line in text.splitlines() if line.startswith("| G12 |")]
		self.assertEqual(len(gate), 1)
		self.assertIn("QuickBooks Invoice Total Check", gate[0])
		for phrase in ("Refresh draft", "Edited in ERPNext since the last sync", "has no total", "Rounding"):
			self.assertIn(phrase, gate[0])


if __name__ == "__main__":
	unittest.main()
