"""Percent-complete accounting (estimating), without a bench.

* the arithmetic in ``estimating/wip_math.py``: the EAC and its revisions, percent complete, earned
  revenue, over/under billing and margin to the cent, EAC 0, no cost recorded, the coverage line, the
  journal-entry pairs and their reversal, the settings refusals;
* the cost wall: the EAC doctype and the WIP report admit only cost roles, the month-end entry only
  Finance Team and System Manager, every report role may report on the reference doctype and read
  what the report reads, and every schedule/application field it reads is permlevel 0;
* ``wip_schedule.build_month_end_entry`` and the Estimated Cost at Completion controller against an
  in-memory frappe stub: the switch off, accounts unset, a period built twice, the two draft entries;
  a revision needing a note and history the browser cannot edit.

Every number is made up: the repository is public.

Run: python -m unittest erpnext_enhancements.tests.test_wip_accounting
"""

import ast
import datetime
import importlib
import json
import os
import sys
import types
import unittest

from erpnext_enhancements.estimating import wip_math as wm

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EST = os.path.join(APP, "estimating")


def doctype_json(name):
	folder = name.lower().replace(" ", "_")
	with open(os.path.join(EST, "doctype", folder, folder + ".json"), encoding="utf-8") as fh:
		return json.load(fh)


def read(path):
	with open(path, encoding="utf-8", errors="ignore") as fh:
		return fh.read()


def report_json(name):
	folder = name.lower().replace(" ", "_")
	with open(os.path.join(EST, "report", folder, folder + ".json"), encoding="utf-8") as fh:
		return json.load(fh)


def job(contract, billed, eac_dollars, **sources):
	return {
		"project": "PRJ-T1",
		"schedule_of_values": "SOV-T1",
		"customer": "Example Account",
		"contract_sum": contract,
		"billed_to_date": billed,
		"eac": round(eac_dollars * 100),
		"eac_source": wm.EAC_BUDGET,
		"sources": sources,
	}


SETTINGS = {
	"enabled": 1,
	"company": "Example Co",
	"cost_center": "Main - EX",
	"billings_in_excess_account": "2400 - Billings in Excess - EX",
	"costs_in_excess_account": "1400 - Costs in Excess - EX",
	"revenue_adjustment_account": "4900 - Revenue Adjustment - EX",
	"cpa_confirmed_on": "2026-12-15",
	"cpa_confirmed_by": "Example CPA",
}
ACCOUNTS = {
	SETTINGS["billings_in_excess_account"]: {
		"root_type": "Liability",
		"is_group": 0,
		"company": "Example Co",
	},
	SETTINGS["costs_in_excess_account"]: {"root_type": "Asset", "is_group": 0, "company": "Example Co"},
	SETTINGS["revenue_adjustment_account"]: {"root_type": "Income", "is_group": 0, "company": "Example Co"},
}


# ============================================================================ arithmetic


class TestEac(unittest.TestCase):
	def test_budget_eac_is_committed_plus_remaining_per_line(self):
		lines = [
			{"budgeted_amount": 1000, "committed_amount": 400, "actual_amount": 0},  # 400 + 600 left
			{"budgeted_amount": 500, "committed_amount": 700.25, "actual_amount": 0},  # over budget
			{"budgeted_amount": 0, "committed_amount": 0, "actual_amount": 250.10},  # spent, never budgeted
		]
		self.assertEqual(wm.budget_eac(lines), 100000 + 70025 + 25010)
		self.assertEqual(wm.budget_eac([]), 0)

	def test_new_document_on_the_budget_is_no_revision(self):
		self.assertEqual(
			wm.revision_for(None, {"use_revised": 0, "revised_eac": 0}, "", 500000), (None, None)
		)

	def test_a_revision_needs_a_note(self):
		row, refusal = wm.revision_for(None, {"use_revised": 1, "revised_eac": 6200}, "  ", 500000)
		self.assertIsNone(row)
		self.assertIn("note", refusal)

	def test_revision_keeps_the_old_figure(self):
		row, refusal = wm.revision_for(
			None, {"use_revised": 1, "revised_eac": 6200}, " pump upsized ", 500000
		)
		self.assertIsNone(refusal)
		self.assertEqual(
			row,
			{
				"previous_source": "Budget",
				"previous_eac": 5000.0,
				"new_source": "Revised",
				"new_eac": 6200.0,
				"note": "pump upsized",
			},
		)
		before = {"use_revised": 1, "revised_eac": 6200}
		self.assertEqual(wm.revision_for(before, dict(before), "", 500000), (None, None))
		row, _ = wm.revision_for(before, {"use_revised": 1, "revised_eac": 6300.01}, "more stone", 500000)
		self.assertEqual((row["previous_eac"], row["new_eac"]), (6200.0, 6300.01))
		row, _ = wm.revision_for(before, {"use_revised": 0, "revised_eac": 6200}, "back to budget", 500000)
		self.assertEqual((row["new_source"], row["new_eac"]), ("Budget", 5000.0))

	def test_negative_eac_refused(self):
		self.assertIn("negative", wm.revision_for(None, {"use_revised": 1, "revised_eac": -1}, "x", 0)[1])

	def test_eac_in_force_on_a_date(self):
		revs = [
			{"idx": 1, "changed_on": "2026-10-10 09:00:00", "new_source": "Revised", "new_eac": 6200},
			{"idx": 2, "changed_on": "2026-12-03 09:00:00", "new_source": "Budget", "new_eac": 5000},
		]
		self.assertEqual(wm.eac_in_force(500000, revs, "2026-09-30"), ("Budget", 500000))
		self.assertEqual(wm.eac_in_force(500000, revs, "2026-11-30"), ("Revised", 620000))
		# A revision after the month end never restates the month.
		self.assertEqual(wm.eac_in_force(510000, revs, "2026-12-31"), ("Budget", 510000))


class TestJobRow(unittest.TestCase):
	def test_over_billed_to_the_cent(self):
		row = wm.job_row(
			job(100000, 45000, 60000, purchase_invoices=20000, kiosk_labor=4000.50, journal_entries=1999.50)
		)
		self.assertEqual(row["cost_to_date"], 26000.0)
		self.assertEqual(row["percent_complete"], 43.33)
		self.assertEqual(row["earned_revenue"], 43333.33)  # 100000 x 26000 / 60000, rounded once
		self.assertEqual(row["over_billing"], 1666.67)
		self.assertEqual(row["under_billing"], 0.0)
		self.assertEqual(row["projected_margin"], 40000.0)
		self.assertEqual(row["projected_margin_pct"], 40.0)
		self.assertEqual(row["coverage"], wm.COVERAGE_COMPLETE)

	def test_under_billed(self):
		row = wm.job_row(job(100000, 30000, 60000, purchase_invoices=26000))
		self.assertEqual((row["over_billing"], row["under_billing"]), (0.0, 13333.33))

	def test_earned_is_rounded_once_bankers(self):
		# 100 cents x 1/8 = 12.5 -> 12; x 3/8 = 37.5 -> 38: half to even, from the exact fraction.
		self.assertEqual(wm.earned(100, 1, 8), 12)
		self.assertEqual(wm.earned(100, 3, 8), 38)
		self.assertEqual(wm.earned(100, 9, 8), 100)  # cost past the EAC earns the contract, no more

	def test_eac_zero_has_no_percent(self):
		row = wm.job_row(job(100000, 45000, 0, purchase_invoices=5000))
		for key in (
			"percent_complete",
			"earned_revenue",
			"over_billing",
			"under_billing",
			"projected_margin",
		):
			self.assertIsNone(row[key], key)
		self.assertIn("No EAC", row["notes"])

	def test_no_cost_recorded_is_never_zero_percent(self):
		row = wm.job_row(job(100000, 45000, 60000, uncosted_hours=12, unpriced_po_lines=3))
		self.assertEqual(row["coverage"], wm.COVERAGE_NONE)
		self.assertIsNone(row["percent_complete"])
		self.assertIsNone(row["over_billing"])  # never "every dollar billed is a liability"
		self.assertIn("not nothing spent", row["notes"])
		self.assertIn("12.0 kiosk hours", row["notes"])
		self.assertIn("3 purchase-order lines", row["notes"])

	def test_partial_coverage_is_computed_and_flagged(self):
		row = wm.job_row(
			job(
				100000,
				45000,
				60000,
				purchase_invoices=26000,
				unpriced_po_lines=1,
				committed_not_invoiced=812.40,
			)
		)
		self.assertEqual(row["coverage"], wm.COVERAGE_PARTIAL)
		self.assertEqual(row["percent_complete"], 43.33)
		self.assertIn("$812.40 on purchase orders not yet invoiced", row["notes"])

	def test_cost_past_eac_holds_at_100(self):
		row = wm.job_row(job(100000, 90000, 60000, purchase_invoices=61000))
		self.assertEqual(row["percent_complete"], 100.0)
		self.assertEqual(row["earned_revenue"], 100000.0)
		self.assertEqual(row["under_billing"], 10000.0)
		self.assertIn("revise the EAC", row["notes"])

	def test_projected_loss_flagged_not_posted(self):
		row = wm.job_row(job(50000, 10000, 60000, purchase_invoices=12000))
		self.assertEqual(row["projected_margin"], -10000.0)
		self.assertEqual(row["projected_margin_pct"], -20.0)
		self.assertIn("Projected loss", row["notes"])


class TestCoverageAndTotal(unittest.TestCase):
	def rows(self):
		return [
			wm.job_row(
				job(100000, 45000, 60000, purchase_invoices=20000, journal_entries=6000, unclassified=8000.25)
			),
			wm.job_row(job(20000, 5000, 10000, kiosk_labor=1000, uncosted_hours=7.25, unpriced_po_lines=2)),
			wm.job_row(job(30000, 3000, 25000)),
		]

	def test_unclassified_and_missing_in_the_coverage_line(self):
		summary = wm.coverage_summary(self.rows(), ["Timesheets"])
		self.assertEqual((summary["complete"], summary["partial"], summary["none"]), (1, 1, 1))
		self.assertEqual(summary["unclassified"], 8000.25)
		self.assertEqual(summary["uncosted_hours"], 7.2)  # 7.25 to one place, half to even
		self.assertEqual(summary["unpriced_po_lines"], 2)
		self.assertIn("$8,000.25 of $27,000.00 cost to date names no budget category", summary["text"])
		self.assertIn("1 with no cost recorded", summary["text"])
		self.assertIn("Timesheets", summary["text"])

	def test_total_row_from_cents_never_an_average(self):
		rows = self.rows()
		total = wm.total_row(rows)
		self.assertEqual(total["contract_sum"], 150000.0)
		self.assertEqual(total["earned_revenue"], 43333.33 + 2000.0)
		# Earned over the contract of the jobs that have a figure, not the mean of 43.33 and 10.
		self.assertEqual(total["percent_complete"], round(4533333 * 100 / 12000000, 2))
		self.assertEqual(total["projected_margin"], 40000.0 + 10000.0 + 5000.0)
		self.assertEqual(total["projected_margin_pct"], round(55000 * 100 / 150000, 2))


class TestJournalEntry(unittest.TestCase):
	def rows(self):
		over = wm.job_row({**job(100000, 45000, 60000, purchase_invoices=26000), "project": "PRJ-OVER"})
		under = wm.job_row({**job(100000, 30000, 60000, purchase_invoices=26000), "project": "PRJ-UNDER"})
		none = wm.job_row({**job(100000, 30000, 60000), "project": "PRJ-NONE"})
		noeac = wm.job_row({**job(100000, 30000, 0, purchase_invoices=10), "project": "PRJ-NOEAC"})
		exact = wm.job_row({**job(100000, 50000, 60000, purchase_invoices=30000), "project": "PRJ-EXACT"})
		return [over, under, none, noeac, exact, wm.total_row([over, under])]

	def test_one_pair_per_job_into_the_right_accounts(self):
		lines, skipped = wm.journal_lines(self.rows(), SETTINGS)
		self.assertEqual(len(lines), 4)
		over_debit, over_credit, under_debit, under_credit = lines
		self.assertEqual(
			(over_debit["account"], over_debit["debit"]), (SETTINGS["revenue_adjustment_account"], 166667)
		)
		self.assertEqual(
			(over_credit["account"], over_credit["credit"]), (SETTINGS["billings_in_excess_account"], 166667)
		)
		self.assertEqual(
			(under_debit["account"], under_debit["debit"]), (SETTINGS["costs_in_excess_account"], 1333333)
		)
		self.assertEqual(
			(under_credit["account"], under_credit["credit"]),
			(SETTINGS["revenue_adjustment_account"], 1333333),
		)
		for line in lines:
			self.assertEqual(line["cost_center"], SETTINGS["cost_center"])
		self.assertEqual([line["project"] for line in lines], ["PRJ-OVER"] * 2 + ["PRJ-UNDER"] * 2)
		self.assertEqual(sum(l["debit"] for l in lines), sum(l["credit"] for l in lines))
		self.assertEqual(
			skipped,
			[
				("PRJ-NONE", wm.COVERAGE_NONE),
				("PRJ-NOEAC", "No EAC"),
				("PRJ-EXACT", "Billed exactly as earned"),
			],
		)

	def test_reversal_takes_it_all_back(self):
		lines, _ = wm.journal_lines(self.rows(), SETTINGS)
		rev = wm.reversal_lines(lines)
		net = {}
		for line in lines + rev:
			net[line["account"]] = net.get(line["account"], 0) + line["debit"] - line["credit"]
		self.assertEqual(set(net.values()), {0})
		self.assertTrue(all(r["remark"].startswith("Reversal: ") for r in rev))
		self.assertEqual(lines[0]["debit"], rev[0]["credit"])

	def test_period_dates_and_markers(self):
		self.assertEqual(
			wm.period_dates("2026-11"),
			(datetime.date(2026, 11, 1), datetime.date(2026, 11, 30), datetime.date(2026, 12, 1)),
		)
		self.assertEqual(wm.period_dates("2026-12")[2], datetime.date(2027, 1, 1))
		self.assertEqual(wm.period_dates("2028-02-10")[1], datetime.date(2028, 2, 29))
		self.assertEqual(wm.entry_marker("2026-11"), ("WIP-2026-11", "WIP-2026-11-R"))


class TestSettingsRefusals(unittest.TestCase):
	def test_switch_off_refuses_alone(self):
		reasons = wm.settings_refusals({**SETTINGS, "enabled": 0})
		self.assertEqual(len(reasons), 1)
		self.assertIn("off", reasons[0])
		self.assertEqual(len(wm.settings_refusals({})), 1)  # a never-saved Single reads as off

	def test_unset_accounts_refused_all_at_once(self):
		reasons = wm.settings_refusals({"enabled": 1})
		self.assertEqual(len(reasons), 6)
		text = " ".join(reasons)
		for word in (
			"CPA",
			"company",
			"cost center",
			"Billings in Excess",
			"Costs in Excess",
			"Revenue Adjustment",
		):
			self.assertIn(word, text)
		self.assertEqual(wm.settings_refusals(SETTINGS), [])

	def test_wrong_accounts_refused(self):
		self.assertEqual(wm.account_refusals(SETTINGS, ACCOUNTS), [])
		bad = dict(ACCOUNTS)
		bad[SETTINGS["billings_in_excess_account"]] = {
			"root_type": "Asset",
			"is_group": 1,
			"company": "Other Co",
		}
		del bad[SETTINGS["revenue_adjustment_account"]]
		text = " ".join(wm.account_refusals(SETTINGS, bad))
		self.assertIn("must be an Liability account", text)
		self.assertIn("is a group", text)
		self.assertIn("belongs to Other Co", text)
		self.assertIn("does not exist", text)
		same = {**SETTINGS, "costs_in_excess_account": SETTINGS["billings_in_excess_account"]}
		self.assertIn("three different accounts", " ".join(wm.account_refusals(same, ACCOUNTS)))


# ============================================================================ the cost wall


class TestCostWall(unittest.TestCase):
	def roles(self, name, **flags):
		return {
			p["role"]
			for p in doctype_json(name)["permissions"]
			if not p.get("permlevel") and all(p.get(k) for k in flags)
		}

	def test_eac_only_for_cost_roles(self):
		self.assertEqual(self.roles("Estimated Cost at Completion", read=1), set(wm.COST_ROLES))
		self.assertEqual(doctype_json("EAC Revision")["permissions"], [])
		self.assertTrue(doctype_json("EAC Revision")["istable"])
		for field in doctype_json("EAC Revision")["fields"]:
			self.assertTrue(field.get("read_only"), field["fieldname"])  # the server's rows
		eac = {f["fieldname"]: f for f in doctype_json("Estimated Cost at Completion")["fields"]}
		for fn in ("budget_eac", "eac", "eac_source", "revised_by", "revised_on", "revisions"):
			self.assertTrue(eac[fn].get("read_only"), fn)

	def test_settings_only_for_finance(self):
		self.assertEqual(self.roles("WIP Accounting Settings", read=1), set(wm.ENTRY_ROLES))
		settings = doctype_json("WIP Accounting Settings")
		self.assertTrue(settings["issingle"])
		enabled = next(f for f in settings["fields"] if f["fieldname"] == "enabled")
		self.assertEqual(enabled.get("default"), "0")
		self.assertTrue(set(wm.ENTRY_ROLES) <= set(wm.COST_ROLES))

	def test_report_roles_may_run_it_and_read_what_it_reads(self):
		rep = report_json("WIP Schedule")
		self.assertEqual(rep["add_total_row"], 0)  # our own total row: frappe averages percents
		roles = {r["role"] for r in rep["roles"]}
		self.assertTrue(roles <= set(wm.COST_ROLES))
		self.assertEqual(rep["ref_doctype"], "Estimated Cost at Completion")
		self.assertTrue(roles <= self.roles(rep["ref_doctype"], report=1))
		for doctype in ("Schedule of Values", "Pay Application"):
			self.assertTrue(roles <= self.roles(doctype, read=1), doctype)

	def test_fields_read_from_billing_documents_are_permlevel_0(self):
		src = read(os.path.join(EST, "wip_schedule.py"))
		tree = ast.parse(src)
		consts = {
			t.id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign)
			for t in node.targets
			if isinstance(t, ast.Name) and t.id in ("SOV_FIELDS", "APP_FIELDS")
		}
		for const, doctype in (("SOV_FIELDS", "Schedule of Values"), ("APP_FIELDS", "Pay Application")):
			fields = {f["fieldname"]: f for f in doctype_json(doctype)["fields"]}
			for fn in consts[const]:
				if fn == "name":
					continue
				self.assertIn(fn, fields, f"{doctype}.{fn}")
				self.assertEqual(fields[fn].get("permlevel", 0), 0, f"{doctype}.{fn}")

	def test_entry_endpoint_is_post_and_finance_only(self):
		src = read(os.path.join(EST, "wip_schedule.py"))
		fn = next(
			n
			for n in ast.parse(src).body
			if isinstance(n, ast.FunctionDef) and n.name == "build_month_end_entry"
		)
		deco = ast.unparse(fn.decorator_list[0])
		self.assertEqual(deco, "frappe.whitelist(methods=['POST'])")
		first = ast.unparse(fn.body[1])  # after the docstring
		self.assertEqual(first, "frappe.only_for(list(wip_math.ENTRY_ROLES))")

	def test_nothing_creates_accounts_or_turns_it_on(self):
		for folder in ("patches", "fixtures"):
			for root, _dirs, files in os.walk(os.path.join(APP, folder)):
				for name in files:
					text = read(os.path.join(root, name))
					self.assertNotIn("WIP Accounting Settings", text, name)
					self.assertNotIn("Billings in Excess", text, name)


# ============================================================================ against a frappe stub


class Thrown(Exception):
	pass


class Denied(Exception):
	pass


STATE = {}


def reset():
	STATE.clear()
	STATE.update(
		roles={"Finance Team"},
		settings=dict(SETTINGS),
		accounts={k: {**v, "disabled": 0, "freeze_account": "No"} for k, v in ACCOUNTS.items()},
		cost_center={"company": "Example Co", "is_group": 0, "disabled": 0},
		existing=[],
		inserted=[],
		budget_lines=[],
		stored=None,
	)


class Doc:
	"""Just enough of frappe's Document for the controller and the journal entries."""

	def __init__(self, doctype=None, **fields):
		self.__dict__["doctype"] = doctype
		self.__dict__["_rows"] = {}
		for k, v in fields.items():
			setattr(self, k, v)

	def __getattr__(self, name):
		return None

	def get(self, key, default=None):
		if key in self._rows:
			return self._rows[key]
		return self.__dict__.get(key, default)

	def set(self, key, value):
		self._rows[key] = list(value)

	def append(self, key, row):
		self._rows.setdefault(key, []).append(Doc(None, **row) if isinstance(row, dict) else row)

	def is_new(self):
		return STATE["stored"] is None

	def get_doc_before_save(self):
		return STATE["stored"]

	def insert(self):
		self.name = f"ACC-JV-{len(STATE['inserted']) + 1:04d}"
		STATE["inserted"].append(self)


def setUpModule():
	reset()
	frappe = types.ModuleType("frappe")
	frappe._ = lambda s: s
	frappe._dict = dict
	frappe.session = types.SimpleNamespace(user="finance@example.com")
	frappe.whitelist = lambda **k: lambda fn: fn

	def throw(msg, exc=None, title=None, **k):
		raise Thrown(msg)

	def only_for(roles, message=False):
		if not STATE["roles"] & set(roles):
			raise Denied(roles)

	frappe.throw = throw
	frappe.only_for = only_for
	frappe.has_permission = lambda *a, **k: True
	frappe.get_single = lambda name: Doc(name, **STATE["settings"])
	frappe.new_doc = lambda doctype: Doc(doctype)
	frappe.log_error = lambda *a, **k: None
	frappe.get_traceback = lambda: ""

	def get_all(doctype, filters=None, fields=None, pluck=None, **k):
		if doctype == "Journal Entry":
			return list(STATE["existing"])
		if doctype == "Project Budget Line":
			return [dict(r) for r in STATE["budget_lines"]]
		return []

	frappe.get_all = get_all

	class DB:
		def get_value(self, doctype, name, fields=None, as_dict=False, **k):
			if doctype == "Account":
				return STATE["accounts"].get(name)
			if doctype == "Cost Center":
				return STATE["cost_center"]
			if doctype == "Schedule of Values":
				return "SOV-T1"
			return None

		def savepoint(self, name):
			STATE["savepoint"] = name

		def rollback(self, save_point=None):
			STATE["rolled_back"] = save_point

	frappe.db = DB()
	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda s: str(s).replace("<", "&lt;")
	utils.getdate = lambda v=None: (
		datetime.date.fromisoformat(str(v)[:10]) if v else datetime.date(2026, 12, 1)
	)
	utils.nowdate = lambda: "2026-12-01"
	utils.now_datetime = lambda: datetime.datetime(2026, 12, 1, 9, 30)
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = Doc
	frappe.utils, frappe.model = utils, model
	model.document = document
	sys.modules.update(
		{"frappe": frappe, "frappe.utils": utils, "frappe.model": model, "frappe.model.document": document}
	)
	for mod in ("erpnext_enhancements.estimating.wip_schedule",):
		sys.modules.pop(mod, None)


def tearDownModule():
	for name in ("frappe", "frappe.utils", "frappe.model", "frappe.model.document"):
		sys.modules.pop(name, None)
	for mod in (
		"erpnext_enhancements.estimating.wip_schedule",
		"erpnext_enhancements.estimating.doctype.estimated_cost_at_completion.estimated_cost_at_completion",
	):
		sys.modules.pop(mod, None)


class TestMonthEndEntry(unittest.TestCase):
	def setUp(self):
		reset()
		self.ws = importlib.import_module("erpnext_enhancements.estimating.wip_schedule")
		over = wm.job_row({**job(100000, 45000, 60000, purchase_invoices=26000), "project": "PRJ-OVER"})
		none = wm.job_row({**job(100000, 30000, 60000), "project": "PRJ-NONE"})
		self.calls = []

		def build_rows(as_of=None, company=None, project=None):
			self.calls.append((as_of, company))
			return [over, none], wm.coverage_summary([over, none])

		self._real = self.ws.build_rows
		self.ws.build_rows = build_rows

	def tearDown(self):
		self.ws.build_rows = self._real

	def test_switch_off_builds_nothing(self):
		STATE["settings"]["enabled"] = 0
		with self.assertRaises(Thrown) as ctx:
			self.ws.build_month_end_entry("2026-11")
		self.assertIn("off", str(ctx.exception))
		self.assertEqual(STATE["inserted"], [])
		self.assertEqual(self.calls, [])

	def test_unset_accounts_refused(self):
		for field, _label, _root in wm.ACCOUNT_FIELDS:
			STATE["settings"][field] = None
		with self.assertRaises(Thrown) as ctx:
			self.ws.build_month_end_entry("2026-11")
		self.assertEqual(str(ctx.exception).count("<br>"), 2)
		self.assertEqual(STATE["inserted"], [])

	def test_wrong_kind_of_account_refused(self):
		STATE["accounts"][SETTINGS["costs_in_excess_account"]]["root_type"] = "Expense"
		with self.assertRaises(Thrown):
			self.ws.build_month_end_entry("2026-11")
		self.assertEqual(STATE["inserted"], [])

	def test_only_finance(self):
		STATE["roles"] = {"Estimator", "Projects Manager"}
		with self.assertRaises(Denied):
			self.ws.build_month_end_entry("2026-11")

	def test_period_built_twice_refused(self):
		STATE["existing"] = ["ACC-JV-0001"]
		with self.assertRaises(Thrown) as ctx:
			self.ws.build_month_end_entry("2026-11")
		self.assertIn("ACC-JV-0001", str(ctx.exception))

	def test_two_draft_entries_one_reversing_the_other(self):
		out = self.ws.build_month_end_entry("2026-11")
		self.assertEqual(self.calls, [(datetime.date(2026, 11, 30), "Example Co")])
		entry, reversal = STATE["inserted"]
		self.assertEqual((out["entry"], out["reversal"]), (entry.name, reversal.name))
		self.assertEqual(
			(entry.posting_date, reversal.posting_date),
			(datetime.date(2026, 11, 30), datetime.date(2026, 12, 1)),
		)
		self.assertEqual((entry.cheque_no, reversal.cheque_no), ("WIP-2026-11", "WIP-2026-11-R"))
		self.assertEqual(reversal.reversal_of, entry.name)
		self.assertIsNone(entry.docstatus)  # inserted, never submitted
		rows = entry.get("accounts")
		self.assertEqual(
			[(r.account, r.debit_in_account_currency, r.credit_in_account_currency, r.project) for r in rows],
			[
				(SETTINGS["revenue_adjustment_account"], 1666.67, 0, "PRJ-OVER"),
				(SETTINGS["billings_in_excess_account"], 0, 1666.67, "PRJ-OVER"),
			],
		)
		back = reversal.get("accounts")
		self.assertEqual([r.debit_in_account_currency for r in back], [0, 1666.67])
		self.assertEqual(out["skipped"], [{"project": "PRJ-NONE", "reason": wm.COVERAGE_NONE}])
		self.assertIn("PRJ-NONE", entry.user_remark)


class TestEacController(unittest.TestCase):
	def setUp(self):
		reset()
		STATE["budget_lines"] = [{"budgeted_amount": 5000, "committed_amount": 1200, "actual_amount": 0}]
		mod = importlib.import_module(
			"erpnext_enhancements.estimating.doctype.estimated_cost_at_completion.estimated_cost_at_completion"
		)
		self.cls = mod.EstimatedCostatCompletion

	def test_class_name_is_the_one_frappe_derives(self):
		self.assertEqual(self.cls.__name__, "Estimated Cost at Completion".replace(" ", ""))

	def test_budget_figure_without_a_revision(self):
		doc = self.cls("Estimated Cost at Completion", project="PRJ-T1", use_revised=0)
		doc.validate()
		self.assertEqual((doc.eac_source, doc.eac, doc.budget_eac), ("Budget", 5000.0, 5000.0))
		self.assertEqual(doc.get("revisions"), [])

	def test_revision_needs_a_note(self):
		doc = self.cls("Estimated Cost at Completion", project="PRJ-T1", use_revised=1, revised_eac=6200)
		with self.assertRaises(Thrown):
			doc.validate()

	def test_revision_appended_and_history_kept_by_the_server(self):
		old_row = Doc(
			None, changed_on="2026-10-10 09:00:00", new_source="Revised", new_eac=5800, note="first"
		)
		STATE["stored"] = Doc(
			"Estimated Cost at Completion", project="PRJ-T1", use_revised=1, revised_eac=5800
		)
		STATE["stored"].set("revisions", [old_row])
		doc = self.cls(
			"Estimated Cost at Completion",
			project="PRJ-T1",
			use_revised=1,
			revised_eac=6200,
			revision_note="stone up",
		)
		doc.set("revisions", [])  # the browser dropped the history
		doc.validate()
		rows = doc.get("revisions")
		self.assertIs(rows[0], old_row)
		self.assertEqual((rows[1].previous_eac, rows[1].new_eac, rows[1].note), (5800.0, 6200.0, "stone up"))
		self.assertEqual(rows[1].changed_by, "finance@example.com")
		self.assertIsNone(doc.revision_note)
		self.assertEqual((doc.eac_source, doc.eac), ("Revised", 6200.0))


if __name__ == "__main__":
	unittest.main()
