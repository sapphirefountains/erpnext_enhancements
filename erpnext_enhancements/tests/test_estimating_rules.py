"""Bench-free tests for the Estimate's rules, its seeded templates and its cost-visibility contract.

* ``estimating/rules.py``: cost codes checked against the catalog (never a pattern), phases as the
  integers Task carries, and what the Quotation says - one price per phase, allowances named,
  "by others" listed as exclusions, never a cost.
* ``estimating/data/estimate_templates.json``: every seeded line's code is in the catalog and its
  phase is one its template lists; the three job kinds the operations manager set for the first test are there.
* The Fountain Cost Codes activity code (choice C1-B of ``docs/fountain-cost-codes.md``): three-digit
  text beside the phase, 970 refused, the combined ``600-E``, the soft code note, the suggestions that
  carry it, and every seeded template line's code. The JS twins answer ``tests/data/activity_code_cases.json``
  the same way (``scripts/test_estimate_math.mjs``).
* The doctype JSON: every cost, markup, margin and rate field is at permlevel 1, and only the
  2026-09-21 audience (Estimator, Finance Team, Executive Team, System Manager) can read level 1.
  That is the rule that keeps a wage from being worked out of a labor line.

Run: python -m unittest erpnext_enhancements.tests.test_estimating_rules -v
"""

import ast
import json
import os
import unittest

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.estimating import rules

APP = os.path.join(os.path.dirname(__file__), "..")
DOCTYPES = os.path.join(APP, "estimating", "doctype")
COST_AUDIENCE = {"System Manager", "Estimator", "Finance Team", "Executive Team"}


def doctype_json(name):
	folder = name.lower().replace(" ", "_")
	with open(os.path.join(DOCTYPES, folder, folder + ".json")) as fh:
		return json.load(fh)


class TestCostCodes(unittest.TestCase):
	def test_normalize(self):
		self.assertEqual(rules.normalize_code(" lab-pm "), "LAB-PM")
		self.assertEqual(rules.normalize_code("22 5216"), "22 5216")
		self.assertEqual(rules.normalize_code("22   5216 "), "22 5216")
		self.assertEqual(rules.normalize_code(None), "")

	def test_catalog_not_pattern(self):
		self.assertIsNone(rules.code_problem("22 5216"))
		self.assertIsNone(rules.code_problem("LAB-PM"))
		self.assertIsNone(rules.code_problem(""))
		# A legal shape that is not a section: an invented six-digit sibling (WI-077).
		self.assertIn("not in the cost code catalog", rules.code_problem("22 5214"))

	def test_old_codes_point_forward(self):
		self.assertIn("22 5216", rules.code_problem("22 3100"))

	def test_computed_codes_are_refused(self):
		self.assertIn("computed", rules.code_problem("FEE"))
		self.assertIn("computed", rules.code_problem("01 2116"))
		codes = {o["code"] for o in rules.code_options()}
		self.assertNotIn("FEE", codes)
		self.assertIn("LAB-DIRECT", codes)

	def test_default_cost_type(self):
		self.assertEqual(rules.default_cost_type("22 5216"), "Equipment")
		self.assertEqual(rules.default_cost_type("LAB-PM"), "Labor")
		self.assertIsNone(rules.default_cost_type("nope"))


class TestPhases(unittest.TestCase):
	def test_labels(self):
		self.assertEqual(rules.phase_label(120), "Schematic design")
		self.assertEqual(rules.phase_label(300, {300: "Underground"}), "Underground")
		self.assertEqual(rules.phase_label(350), "Phase 350")

	def test_missing_phases_add_parents(self):
		self.assertEqual(rules.missing_phases([300], [120, 300, 0, 500]), [100, 120, 500])
		self.assertEqual(rules.missing_phases([], [0, 0]), [])


class TestQuotation(unittest.TestCase):
	def setUp(self):
		self.phases = [
			{"phase_number": 100, "label": "Design and planning"},
			{"phase_number": 120, "label": "Schematic design", "scope_text": "Concept layout."},
			{"phase_number": 700, "label": "Features and finishes"},
		]
		self.lines = [
			{
				"phase_number": 120,
				"description": "Schematic design",
				"cost_type": "Labor",
				"qty": 10,
				"unit_cost": 100,
			},
			{
				"phase_number": 700,
				"description": "Basin rocks",
				"cost_type": "Material",
				"qty": 1,
				"sheet_price": 2000,
				"basis": "Allowance",
			},
			{
				"phase_number": 700,
				"description": "Nozzles",
				"cost_type": "Material",
				"qty": 4,
				"unit_cost": 50,
			},
			{
				"phase_number": 700,
				"description": "Tile",
				"cost_type": "Subcontract",
				"qty": 1,
				"unit_cost": 999,
				"by_others": 1,
			},
		]
		self.results = em.price_estimate({"fee_pct": 10}, self.phases, self.lines)["lines"]

	def test_one_row_per_phase_in_order_never_cost(self):
		rows, exclusions = rules.quotation_rows(self.phases, self.lines, self.results)
		self.assertEqual(
			[r["item_name"] for r in rows], ["120 Schematic design", "700 Features and finishes"]
		)
		self.assertEqual(rows[0]["amount"], 1100.0)
		self.assertEqual(rows[1]["amount"], 2220.0)
		self.assertIn("Part of 100 Design and planning.", rows[0]["description"])
		self.assertIn("Concept layout.", rows[0]["description"])
		self.assertIn("allowance: Basin rocks, 2,000.00", rows[1]["description"])
		self.assertEqual(exclusions, ["Tile"])
		for row in rows:
			self.assertNotIn("cost", row["description"].lower())

	def test_quotation_total_is_estimate_total(self):
		rows, _ = rules.quotation_rows(self.phases, self.lines, self.results)
		total = em.price_estimate({"fee_pct": 10}, self.phases, self.lines)["totals"]["amount"]
		self.assertEqual(em.round_money(sum(r["amount"] for r in rows)), total)

	def test_unphased_lines_are_rows_of_their_own(self):
		lines = [
			{
				"phase_number": 0,
				"description": "Fountain rental",
				"cost_type": "Equipment",
				"qty": 2,
				"uom": "ea",
				"unit_cost": 100,
			},
			{
				"phase_number": 0,
				"description": "Setup labor",
				"cost_type": "Labor",
				"qty": 6,
				"uom": "h",
				"unit_cost": 40,
			},
		]
		results = em.price_estimate({}, [], lines)["lines"]
		rows, _ = rules.quotation_rows([], lines, results)
		self.assertEqual([r["item_name"] for r in rows], ["Fountain rental", "Setup labor"])
		self.assertIn("2 ea", rows[0]["description"])

	def test_unpriced_lines(self):
		lines = self.lines + [
			{"phase_number": 700, "description": "Mystery", "cost_type": "Material", "qty": 1}
		]
		results = em.price_estimate({}, self.phases, lines)["lines"]
		self.assertEqual([l["description"] for l in rules.unpriced_lines(lines, results)], ["Mystery"])

	def test_exclusions_are_escaped(self):
		html = rules.exclusions_html(["<b>Tile</b> & grout"])
		self.assertIn("&lt;b&gt;Tile&lt;/b&gt; &amp; grout", html)
		self.assertEqual(rules.exclusions_html([]), "")


class TestActivityCodes(unittest.TestCase):
	"""Choice C1-B: the Fountain Cost Codes activity is its own field on each line, never the phase."""

	@classmethod
	def setUpClass(cls):
		with open(os.path.join(APP, "tests", "data", "activity_code_cases.json"), encoding="utf-8") as fh:
			cls.cases = json.load(fh)

	def test_the_shared_cases(self):
		for raw, want in self.cases["normalize"]:
			self.assertEqual(rules.normalize_activity(raw), want, raw)
		for code, want in self.cases["problem"]:
			self.assertEqual(rules.activity_problem(code), want, code)
		for code, want in self.cases["title"]:
			self.assertEqual(rules.activity_title(code), want, code)
		for activity, cost_type, want in self.cases["combined"]:
			self.assertEqual(rules.activity_cost_code(activity, cost_type), want, (activity, cost_type))
		for code, activity, want in self.cases["note"]:
			self.assertEqual(rules.code_activity_note(code, activity), want, (code, activity))

	def test_the_picker_offers_every_activity_but_rework(self):
		codes = [row["code"] for row in rules.activity_options()]
		self.assertEqual(codes[0], "000")
		self.assertNotIn("970", codes)
		self.assertEqual(len(codes), 17)
		self.assertEqual(rules.activity_options()[8], {
			"code": "600", "title": "Equipment Set", "field_use": 1, "cost_types": ["L", "M", "E"],
		})

	def test_a_code_suggests_its_home_activity_never_a_phase(self):
		by_code = {row["code"]: row for row in rules.code_options()}
		self.assertEqual(by_code["22 5216"]["activity"], "600")
		self.assertEqual(by_code["LAB-PM"]["activity"], "000")
		self.assertIsNone(by_code["LAB-DIRECT"]["activity"], "direct labor belongs to every field activity")
		self.assertEqual(rules.home_activity("22 5216"), "600")
		self.assertEqual(rules.home_activity("NOPE"), "")
		self.assertEqual(rules.home_activity(""), "")

	def test_the_letters_and_other(self):
		self.assertEqual(rules.cost_type_letter("Expense"), "O")
		self.assertEqual(rules.cost_type_letter("Labor"), "L")
		self.assertEqual(rules.cost_type_letter(""), "")
		self.assertEqual(rules.cost_type_letter(None), "")

	def test_suggestions_carry_the_activity_used_most_else_the_templates(self):
		template_lines = [
			{"phase_number": 500, "description": "Fountain pumps", "cost_type": "Equipment", "cost_code": "22 5216", "activity_code": "600", "uom": "ea", "value_stream": "Build"},
			{"phase_number": 500, "description": "Pump vault", "cost_type": "Subcontract", "cost_code": "03 3000", "activity_code": "400", "uom": "LS", "value_stream": "Build"},
			{"phase_number": 500, "description": "Rework", "cost_type": "Labor", "cost_code": "LAB-DIRECT", "activity_code": "970", "uom": "h", "value_stream": "Build"},
		]
		used = [
			# Lines made before the field existed: no activity, and they must not outvote the template's.
			{"phase_number": 500, "description": "Fountain pumps", "cost_type": "Equipment", "cost_code": "22 5216", "activity_code": "", "uom": "ea", "n": 9},
			{"phase_number": 500, "description": "Pump vault", "cost_type": "Subcontract", "cost_code": "03 3000", "activity_code": "300", "uom": "LS", "n": 2},
			{"phase_number": 500, "description": "Pump vault", "cost_type": "Subcontract", "cost_code": "03 3000", "activity_code": None, "uom": "LS", "n": 5},
		]
		out = {r["description"]: r for r in rules.line_suggestions(template_lines, used)["500"]}
		self.assertEqual(out["Fountain pumps"]["activity_code"], "600", "the template's, over uncoded use")
		self.assertEqual(out["Pump vault"]["activity_code"], "300", "coded use beats the template")
		self.assertEqual(out["Rework"]["activity_code"], "", "970 is never offered")

	def test_the_suggested_activity_goes_with_the_winning_type_and_code(self):
		# Review of #1598: the activity was counted across variants, so a suggestion could pair the type and
		# code used most with an activity only ever set on another type's lines.
		template_lines = [
			{"phase_number": 500, "description": "Pump vault", "cost_type": "Subcontract", "cost_code": "03 3000", "activity_code": "400", "uom": "LS", "value_stream": "Build"},
			{"phase_number": 500, "description": "Basin liner", "cost_type": "Material", "cost_code": "07 1000", "activity_code": "450", "uom": "LS", "value_stream": "Build"},
		]
		used = [
			{"phase_number": 500, "description": "Pump vault", "cost_type": "Subcontract", "cost_code": "03 3000", "activity_code": "", "uom": "LS", "n": 5},
			{"phase_number": 500, "description": "Pump vault", "cost_type": "Material", "cost_code": "03 3000", "activity_code": "300", "uom": "LS", "n": 3},
			{"phase_number": 500, "description": "Basin liner", "cost_type": "Subcontract", "cost_code": "07 1000", "activity_code": "", "uom": "LS", "n": 4},
			{"phase_number": 500, "description": "Basin liner", "cost_type": "Material", "cost_code": "07 1000", "activity_code": "800", "uom": "LS", "n": 1},
			{"phase_number": 500, "description": "Fountain pumps", "cost_type": "Equipment", "cost_code": "22 5216", "activity_code": "970", "uom": "ea", "n": 6},
			{"phase_number": 500, "description": "Fountain pumps", "cost_type": "Equipment", "cost_code": "22 5216", "activity_code": "600", "uom": "ea", "n": 2},
		]
		out = {r["description"]: r for r in rules.line_suggestions(template_lines, used)["500"]}
		vault = out["Pump vault"]
		self.assertEqual((vault["cost_type"], vault["activity_code"]), ("Subcontract", "400"), "the template's, whose variant won")
		liner = out["Basin liner"]
		self.assertEqual((liner["cost_type"], liner["activity_code"]), ("Subcontract", ""),
			"no coded use of the winner and a template of another type: none, not the Material lines' 800")
		self.assertEqual(out["Fountain pumps"]["activity_code"], "600", "a refused activity is not counted")

	def test_the_line_doctypes_store_it_as_three_characters(self):
		for name in ("Estimate Line", "Estimate Template Line"):
			doc = doctype_json(name)
			field = next(f for f in doc["fields"] if f["fieldname"] == "activity_code")
			self.assertEqual((field["fieldtype"], field.get("length")), ("Data", 3), name)
			order = doc["field_order"]
			self.assertEqual(order.index("activity_code"), order.index("cost_code") + 1, name)
			self.assertEqual(field.get("permlevel", 0), 0, name)  # not a cost: everyone who sees the line sees it


class TestActivityBudget(unittest.TestCase):
	"""The Estimate Budget by Activity report's rows (section 0.2 of docs/fountain-cost-codes.md)."""

	LINES = [
		{"activity_code": "600", "cost_type": "Equipment", "phase_number": 500, "amount": 100.10, "cost_amount": 80, "needs_cost": 0},
		{"activity_code": "", "cost_type": "Labor", "phase_number": 120, "amount": 50, "cost_amount": 30},
		{"activity_code": "600", "cost_type": "Labor", "phase_number": 510, "amount": 20, "cost_amount": 10, "needs_cost": 1},
		{"activity_code": "000", "cost_type": "Labor", "phase_number": 0, "amount": 5, "cost_amount": 4},
		{"activity_code": "600", "cost_type": "Equipment", "phase_number": 700, "amount": 0.20, "cost_amount": 0.10},
		{"activity_code": "600", "cost_type": "Equipment", "phase_number": 500, "amount": 9, "cost_amount": 9, "by_others": 1},
		{"activity_code": None, "cost_type": "Expense", "phase_number": 200, "amount": 1, "cost_amount": 1},
	]

	def test_rows_in_work_order_then_not_coded_and_phases_alongside(self):
		rows, total = rules.activity_budget_rows(self.LINES, {500: "Mechanical room", 700: "Features"})
		self.assertEqual(
			[(r["activity_title"], r["code"], r["cost_type_text"], r["phases"], r["line_count"]) for r in rows],
			[
				("000 General Conditions / Project Management", "000-L", "Labor (L)", "No phase", 1),
				("600 Equipment Set", "600-E", "Equipment (E)", "500 Mechanical room, 700 Features", 2),
				("600 Equipment Set", "600-L", "Labor (L)", "510", 1),
				("Not coded", "", "Labor (L)", "120 Schematic design", 1),
				("Not coded", "", "Other (O)", "200 Groundwork and prep", 1),
			],
		)
		self.assertEqual(rows[1]["amount"], 100.30)
		self.assertEqual(rows[1]["cost_amount"], 80.10)
		self.assertEqual(rows[2]["missing_cost"], 1)

	def test_the_total_is_the_rows_to_the_cent_and_by_others_counts_nowhere(self):
		rows, total = rules.activity_budget_rows(self.LINES)
		self.assertEqual(total["line_count"], 6, "the by-others line is left out, as in the estimate's totals")
		self.assertEqual(total["amount"], 176.30)
		self.assertEqual(total["cost_amount"], 125.10)
		self.assertEqual(total["amount"], round(sum(r["amount"] for r in rows), 2))
		self.assertEqual(total["share"], 100.0)
		self.assertAlmostEqual(sum(r["share"] for r in rows), 100.0, delta=0.3)
		self.assertEqual(total["missing_cost"], 1)

	def test_without_cost_read_the_cost_is_zero_and_nothing_breaks(self):
		lines = [{k: v for k, v in line.items() if k != "cost_amount"} for line in self.LINES]
		rows, total = rules.activity_budget_rows(lines)
		self.assertEqual({r["cost_amount"] for r in rows}, {0.0})
		self.assertEqual(total["amount"], 176.30)

	def test_an_odd_stored_code_sits_after_the_list_and_before_not_coded(self):
		rows, _total = rules.activity_budget_rows(
			[
				{"activity_code": "", "cost_type": "Labor", "amount": 1},
				{"activity_code": "123", "cost_type": "Labor", "amount": 1},
				{"activity_code": "990", "cost_type": "Labor", "amount": 1},
				{"activity_code": "50", "cost_type": "Labor", "amount": 1},
			]
		)
		self.assertEqual([r["activity_title"] for r in rows], ["990 Service & Maintenance", "050", "123", "Not coded"])

	def test_nothing_to_count(self):
		self.assertEqual(rules.activity_budget_rows([]), ([], None))
		self.assertEqual(rules.activity_budget_rows([{"by_others": 1, "amount": 5}]), ([], None))
		self.assertEqual(rules.activity_budget_rows(None), ([], None))

	def test_cost_type_text_is_the_editors(self):
		self.assertEqual(rules.cost_type_text("Expense"), "Other (O)")
		self.assertEqual(rules.cost_type_text("Subcontract"), "Subcontract (S)")
		self.assertEqual(rules.cost_type_text(""), "")
		self.assertEqual(rules.cost_type_text(None), "")
		self.assertEqual(rules.cost_type_text("Odd"), "Odd")

	def test_the_report_definition(self):
		base = os.path.join(APP, "estimating", "report", "estimate_budget_by_activity", "estimate_budget_by_activity")
		with open(base + ".json", encoding="utf-8") as fh:
			doc = json.load(fh)
		with open(base + ".py", encoding="utf-8") as fh:
			src = fh.read()
		self.assertEqual(
			(doc["name"], doc["report_type"], doc["module"], doc["is_standard"], doc["ref_doctype"], doc["add_total_row"]),
			("Estimate Budget by Activity", "Script Report", "Estimating", "Yes", "Estimate", 0),
		)
		perms = doctype_json("Estimate")["permissions"]
		may = {p["role"] for p in perms if p.get("report") and p.get("read") and not p.get("permlevel")}
		self.assertEqual({r["role"] for r in doc["roles"]}, may, "exactly the roles that report on Estimate")
		consts = {}
		for node in ast.parse(src).body:
			if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
				try:
					consts[node.targets[0].id] = ast.literal_eval(node.value)
				except ValueError:
					pass
		meta = {f["fieldname"]: f for f in doctype_json("Estimate Line")["fields"]}
		for field in consts["LINE_FIELDS"]:
			self.assertEqual(meta[field].get("permlevel", 0), 0, field)
		for field in consts["COST_FIELDS"]:
			self.assertEqual(meta[field].get("permlevel", 0), 1, field)
		estimate = {f["fieldname"]: f for f in doctype_json("Estimate")["fields"]}
		self.assertEqual(estimate[consts["COST_PROBE"]].get("permlevel"), 1)
		self.assertIn("has_permlevel_access_to(COST_PROBE)", src)
		self.assertIn("LINE_FIELDS + (COST_FIELDS if with_cost else ())", src, "cost is read only with access")


class TestSeededTemplates(unittest.TestCase):
	def setUp(self):
		with open(os.path.join(APP, "estimating", "data", "estimate_templates.json")) as fh:
			self.templates = json.load(fh)["templates"]

	def test_the_job_kinds_the_first_test_needs(self):
		kinds = {t["job_kind"]: t for t in self.templates}
		for kind in ("Design-Build", "Event", "Custom Panel"):
			self.assertIn(kind, kinds)
		design_build = [p[0] for p in kinds["Design-Build"]["phases"]]
		self.assertEqual([n for n in design_build if em.top_phase(n) == 100], [100, 110, 120, 130, 140])
		self.assertEqual(kinds["Event"]["phases"], [])
		self.assertNotIn(300, [p[0] for p in kinds["Custom Panel"]["phases"]])

	def test_every_line_is_valid(self):
		job_kinds = set(doctype_json("Estimate Template")["fields"][1]["options"].split("\n"))
		for t in self.templates:
			self.assertIn(t["job_kind"], job_kinds)
			numbers = {p[0] for p in t["phases"]}
			for number, include, description, cost_type, code, uom, activity in t["lines"]:
				where = f"{t['template_name']}: {description}"
				self.assertIn(cost_type, em.COST_TYPES, where)
				self.assertIsNone(rules.code_problem(code), where)
				self.assertEqual(activity, rules.normalize_activity(activity), where)
				self.assertIsNone(rules.activity_problem(activity), where)
				self.assertIn(include, (0, 1), where)
				if numbers:
					self.assertIn(number, numbers, where)
				else:
					self.assertEqual(number, 0, where)
				if code:
					self.assertEqual(rules.default_cost_type(code), cost_type, where)

	def test_the_seeded_activity_codes(self):
		"""Section 0.4 of docs/fountain-cost-codes.md: every build-template line coded, PM on 000 (C4), and
		in Event and Rental only the travel, delivery and teardown lines (200)."""
		counts = {}
		for t in self.templates:
			coded = [line for line in t["lines"] if line[6]]
			counts[t["template_name"]] = (len(coded), len(t["lines"]))
			for line in t["lines"]:
				if line[2] == "Project management":
					self.assertEqual(line[6], "000", t["template_name"])
		self.assertEqual(
			counts,
			{"Design-Build": (38, 38), "Build": (19, 19), "Design": (8, 8), "Custom Panel": (10, 10), "Event": (3, 7), "Rental": (3, 6)},
		)
		for name in ("Event", "Rental"):
			t = next(t for t in self.templates if t["template_name"] == name)
			self.assertEqual(
				{line[2] for line in t["lines"] if line[6]},
				{"Delivery and setup labor", "Teardown and pickup labor", "Travel"},
			)
			self.assertEqual({line[6] for line in t["lines"] if line[6]}, {"200"})

	def test_seeded_lines_sit_in_their_codes_home_activity_but_one(self):
		"""Each coded line agrees with its code's home activity, so none shows the soft note (C5), except
		"Plan check and submittals": 150 Submittals & Permits work, done by the project manager (LAB-PM, home
		000). That note is right, and stays."""
		notes = []
		for t in self.templates:
			for line in t["lines"]:
				note = rules.code_activity_note(line[4], line[6])
				if note:
					notes.append((t["template_name"], line[2]))
		self.assertEqual(notes, [("Build", "Plan check and submittals")])

	def test_no_prices_are_seeded(self):
		raw = open(os.path.join(APP, "estimating", "data", "estimate_templates.json")).read()
		self.assertNotIn("unit_cost", raw)
		self.assertNotIn("$", raw)


class TestValueStreams(unittest.TestCase):
	"""The owner's review, 2026-12-08: a job ticks value streams; each adds its template's phases once."""

	def setUp(self):
		with open(os.path.join(APP, "estimating", "data", "estimate_templates.json")) as fh:
			self.templates = json.load(fh)["templates"]

	def test_job_kind_follows_the_streams(self):
		self.assertIsNone(rules.job_kind_for([]))
		self.assertEqual(rules.job_kind_for(["Design", "Build"]), "Design-Build")
		self.assertEqual(rules.job_kind_for(["Build"]), "Build")
		self.assertEqual(rules.job_kind_for(["Design"]), "Design")
		self.assertEqual(rules.job_kind_for(["Event"]), "Event")
		self.assertEqual(rules.job_kind_for(["Rental", "Event"]), "Event")
		# Product (the only kind the quotation taxes) only when nothing improving real property is ticked
		self.assertEqual(rules.job_kind_for(["Product"]), "Product")
		self.assertEqual(rules.job_kind_for(["Build", "Product"]), "Build")
		self.assertEqual(rules.job_kind_for(["Custom Panel", "Product"]), "Custom Panel")
		job_kind = next(f for f in doctype_json("Estimate")["fields"] if f["fieldname"] == "job_kind")
		options = set(job_kind["options"].split("\n"))
		for streams in rules.JOB_KIND_STREAMS.values():
			self.assertIn(rules.job_kind_for(streams), options)
		for kind in rules.JOB_KIND_STREAMS:
			self.assertIn(kind, options)

	def test_ticked_streams(self):
		self.assertEqual(rules.ticked_streams({"stream_build": 1, "stream_design": 1, "stream_event": 0}), ["Design", "Build"])
		self.assertEqual(rules.ticked_streams({}), [])

	def test_one_template_per_stream_and_design_build_is_design_plus_build(self):
		by_stream = {}
		for t in self.templates:
			if t.get("value_stream"):
				self.assertNotIn(t["value_stream"], by_stream, t["template_name"])
				by_stream[t["value_stream"]] = t
		stream_names = {name for _field, name in rules.STREAMS}
		self.assertTrue(set(by_stream) <= stream_names)
		for name in ("Design", "Build", "Event", "Rental", "Custom Panel"):
			self.assertIn(name, by_stream)
		specs = [
			{"value_stream": t["value_stream"], "phases": [{"phase_number": n, "label": l, "scope_text": s} for n, l, s in t["phases"]]}
			for t in by_stream.values()
		]
		union = [r["phase_number"] for r in rules.stream_phases(["Design", "Build"], specs)]
		design_build = next(t for t in self.templates if t["template_name"] == "Design-Build")
		self.assertEqual(union, [p[0] for p in design_build["phases"]])
		first = rules.stream_phases(["Design", "Build"], specs)[0]
		self.assertEqual(first["scope_text"], by_stream["Design"]["phases"][0][2], "the first stream's 100 wins")
		self.assertEqual(rules.stream_phases(["Event", "Rental", "Product"], specs), [])

	def test_template_value_stream_options_match_the_streams(self):
		field = next(f for f in doctype_json("Estimate Template")["fields"] if f["fieldname"] == "value_stream")
		self.assertEqual(set(filter(None, field["options"].split("\n"))), {name for _f, name in rules.STREAMS})

	def test_suggestions_merge_count_and_rank(self):
		template_lines = [
			{"phase_number": 700, "description": "Manifold materials", "cost_type": "Material", "cost_code": "22 5213.26", "uom": "LS", "value_stream": "Build"},
			{"phase_number": 100, "description": "Project management", "cost_type": "Labor", "cost_code": "LAB-PM", "uom": "h", "value_stream": "Design"},
			{"phase_number": 100, "description": "Project management", "cost_type": "Labor", "cost_code": "LAB-PM", "uom": "h", "value_stream": "Build"},
		]
		used = [
			{"phase_number": 700, "description": "Start-up and  training", "cost_type": "Labor", "cost_code": "01 7900", "uom": "h", "n": 4},
			{"phase_number": 700, "description": "start-up and training", "cost_type": "Labor", "cost_code": "13 0812", "uom": "h", "n": 1},
			{"phase_number": 700, "description": "manifold materials", "cost_type": "Material", "cost_code": "22 5213.29", "uom": "ea", "n": 2},
			{"phase_number": 0, "description": "  ", "cost_type": "Labor", "cost_code": "", "uom": "h", "n": 7},
		]
		out = rules.line_suggestions(template_lines, used)
		self.assertNotIn("0", out, "a blank description suggests nothing")
		seven = out["700"]
		self.assertEqual([r["description"] for r in seven], ["Start-up and training", "manifold materials"])
		self.assertEqual(seven[0]["uses"], 5, "one suggestion whatever the case or spacing")
		self.assertEqual(seven[0]["cost_code"], "01 7900", "the code used most")
		self.assertEqual(seven[1]["cost_code"], "22 5213.29", "use beats the template")
		self.assertEqual(seven[1]["streams"], ["Build"])
		self.assertEqual(out["100"], [
			{
				"description": "Project management",
				"cost_type": "Labor",
				"cost_code": "LAB-PM",
				"code_title": rules.CATALOG["LAB-PM"]["title"],
				"activity_code": "",
				"uom": "h",
				"streams": ["Build", "Design"],
				"phases": ["Design and planning"],
				"uses": 0,
			}
		])

	def test_a_suggestion_with_a_code_the_catalog_refuses_is_left_out(self):
		used = [
			{"phase_number": 300, "description": "Old code", "cost_type": "Labor", "cost_code": "01 1100", "uom": "h", "n": 3},
			{"phase_number": 300, "description": "Computed code", "cost_type": "Labor", "cost_code": "FEE", "uom": "h", "n": 2},
			{"phase_number": 300, "description": "No code", "cost_type": "Labor", "cost_code": "", "uom": "h", "n": 1},
		]
		self.assertEqual([r["description"] for r in rules.line_suggestions([], used)["300"]], ["No code"])

	def test_suggestions_are_capped_per_phase(self):
		used = [{"phase_number": 300, "description": f"Line {i:03d}", "cost_type": "Material", "n": 1} for i in range(60)]
		self.assertEqual(len(rules.line_suggestions([], used)["300"]), rules.SUGGESTIONS_PER_PHASE)


class TestPhaseLabels(unittest.TestCase):
	"""Suggestions follow what a phase is called (the 2026-12-10 meeting: "Water treatment equipment" was
	offered under 500 Electrical and controls, because the Build template's 500 is the mechanical room).
	The cases are shared with the editor's twin (``scripts/test_estimate_math.mjs``)."""

	@classmethod
	def setUpClass(cls):
		with open(os.path.join(APP, "tests", "data", "phase_label_cases.json"), encoding="utf-8") as fh:
			cls.cases = json.load(fh)

	def test_words(self):
		for label, words in self.cases["words"]:
			self.assertEqual(rules.phase_words(label), words, label)

	def test_scores(self):
		for a, b, score in self.cases["scores"]:
			self.assertEqual(rules.label_score(a, b), score, (a, b))
			self.assertEqual(rules.label_score(b, a), score, "the score has no direction")

	def test_same_word(self):
		for a, b, same in self.cases["same_word"]:
			self.assertEqual(rules.same_word(a, b), same, (a, b))

	def test_matches(self):
		for a, b, same_number, expected in self.cases["matches"]:
			self.assertEqual(rules.labels_match(a, b, same_number), expected, (a, b, same_number))
			self.assertEqual(rules.labels_match(b, a, same_number), expected, "a match has no direction")

	def test_no_two_default_labels_match_across_numbers(self):
		"""The PR #1595 review: 100 "Design and planning", 120 "Schematic design" and 130 "Design development"
		scored 0.5 against each other, so 120 was offered 130's lines. A phase that keeps its default label is
		offered its own number's lines, as before the labels counted."""
		defaults = {n: rules.phase_label(n) for n in (100, 110, 120, 130, 140, 200, 300, 400, 500, 600, 700)}
		self.assertEqual(defaults[120], "Schematic design")
		for n, label in defaults.items():
			for m, other in defaults.items():
				if n != m:
					self.assertFalse(rules.labels_match(label, other, False), (n, label, m, other))

	def test_the_seeded_templates_labels_stay_apart_too(self):
		for template in self.templates():
			rows = [(n, label) for n, label, _scope in template["phases"]]
			for n, label in rows:
				for m, other in rows:
					if n != m:
						self.assertFalse(rules.labels_match(label, other, False), (template["template_name"], label, other))

	def test_suggestions_carry_the_labels_they_were_seen_under(self):
		template_lines = [
			{"phase_number": 500, "phase_label": "Mechanical room", "description": "Water treatment equipment", "cost_type": "Equipment", "cost_code": "22 5219", "uom": "LS", "value_stream": "Build"},
		]
		used = [
			{"phase_number": 500, "phase_label": "Electrical and controls", "description": "Electrical connection", "cost_type": "Subcontract", "cost_code": "", "uom": "LS", "n": 1},
			{"phase_number": 500, "phase_label": "", "description": "water treatment equipment", "cost_type": "Equipment", "cost_code": "22 5219", "uom": "LS", "n": 2},
		]
		out = {r["description"]: r for r in rules.line_suggestions(template_lines, used)["500"]}
		self.assertEqual(out["Electrical connection"]["phases"], ["Electrical and controls"])
		# A blank label is the number's usual one ("Mechanical room" for 500), so the two spellings are one
		# suggestion seen under one label.
		self.assertEqual(rules.phase_label(500), "Mechanical room")
		self.assertEqual(out["water treatment equipment"]["phases"], ["Mechanical room"])
		self.assertEqual(out["water treatment equipment"]["code_title"], rules.CATALOG["22 5219"]["title"])
		self.assertEqual(out["Electrical connection"]["code_title"], "")

	def test_catalog_phase_follows_the_label_and_the_number_breaks_a_tie(self):
		build = next(t for t in self.templates() if t["template_name"] == "Build")
		phases = [{"phase_number": n, "label": label} for n, label, _scope in build["phases"]]
		self.assertEqual(rules.catalog_phase("Electrical and controls", 500, phases), 600)
		self.assertEqual(rules.catalog_phase("Mechanical", 400, phases), 500)
		self.assertEqual(rules.catalog_phase("", 500, phases), rules.catalog_phase(rules.phase_label(500), 500, phases))
		self.assertIsNone(rules.catalog_phase("Water wall and lighting", 600, phases), "no phase of that name")
		design = next(t for t in self.templates() if t["template_name"] == "Design")
		design_phases = [{"phase_number": n, "label": label} for n, label, _scope in design["phases"]]
		self.assertEqual(rules.catalog_phase("Schematic design", 120, design_phases), 120)
		self.assertEqual(rules.catalog_phase("Schematic design", 150, design_phases), 120, "the same name, renumbered")
		self.assertIsNone(
			rules.catalog_phase("Concept design", 150, design_phases),
			"one shared word is not enough under another number: not 100, 120 or 130",
		)
		twins = [{"phase_number": 300, "label": "Rough-in"}, {"phase_number": 310, "label": "Rough-in"}]
		self.assertEqual(rules.catalog_phase("Rough-in", 310, twins), 310)
		self.assertEqual(rules.catalog_phase("Anything", 0, []), 0, "a template with no phases takes a phase-0 line")
		self.assertIsNone(rules.catalog_phase("Anything", 300, []))

	def templates(self):
		with open(os.path.join(APP, "estimating", "data", "estimate_templates.json"), encoding="utf-8") as fh:
			return json.load(fh)["templates"]


class TestCustomLineReview(unittest.TestCase):
	"""rules.review_status: the server decides a line's review on every save (the 2026-12-10 meeting)."""

	KNOWN = {rules.catalog_key("Fountain pumps"), rules.catalog_key("Control panel enclosure")}

	def status(self, line, before=None, review_on=True, copied=False):
		return rules.review_status(line, before, self.KNOWN, review_on, copied)

	def test_custom_means_in_no_template(self):
		self.assertTrue(rules.custom_line("Electrical connection", self.KNOWN))
		self.assertFalse(rules.custom_line(" fountain\u00a0 PUMPS ", self.KNOWN), "case and spacing do not count")
		self.assertFalse(rules.custom_line("  ", self.KNOWN), "a blank line is not a line yet")

	def test_a_new_custom_line_waits_only_while_the_review_is_on(self):
		self.assertEqual(self.status({"description": "Electrical connection"}), rules.REVIEW_NEEDED)
		self.assertEqual(self.status({"description": "Electrical connection"}, review_on=False), "")
		self.assertEqual(self.status({"description": "Fountain pumps"}), "", "a catalog line needs no review")

	def test_the_browser_cannot_approve_a_line(self):
		line = {"description": "Electrical connection", "review_status": rules.REVIEW_ONE_OFF}
		self.assertEqual(self.status(line), rules.REVIEW_NEEDED)
		stored = {"description": "Electrical connection", "review_status": rules.REVIEW_NEEDED}
		self.assertEqual(self.status(line, before=stored), rules.REVIEW_NEEDED)

	def test_an_approval_is_kept_until_the_description_changes(self):
		stored = {"description": "Electrical connection", "review_status": rules.REVIEW_ONE_OFF}
		self.assertEqual(self.status({"description": "Electrical  connection "}, before=stored), rules.REVIEW_ONE_OFF)
		self.assertEqual(self.status({"description": "Electrical connection"}, before=stored, review_on=False), rules.REVIEW_ONE_OFF)
		self.assertEqual(self.status({"description": "Lighting connection"}, before=stored), rules.REVIEW_NEEDED)
		self.assertEqual(self.status({"description": "Lighting connection"}, before=stored, review_on=False), "")

	def test_a_line_now_in_the_catalog_stops_waiting(self):
		stored = {"description": "Fountain pumps", "review_status": rules.REVIEW_NEEDED}
		self.assertEqual(self.status({"description": "Fountain pumps"}, before=stored), "")
		added = {"description": "Fountain pumps", "review_status": rules.REVIEW_CATALOG}
		self.assertEqual(self.status({"description": "Fountain pumps"}, before=added), rules.REVIEW_CATALOG)

	def test_a_new_revision_keeps_what_the_old_one_approved(self):
		line = {"description": "Electrical connection", "review_status": rules.REVIEW_ONE_OFF}
		self.assertEqual(self.status(line, copied=True), rules.REVIEW_ONE_OFF)
		self.assertEqual(self.status(dict(line, review_status="Made up"), copied=True), rules.REVIEW_NEEDED)

	def test_the_select_options_are_the_review_states(self):
		field = next(f for f in doctype_json("Estimate Line")["fields"] if f["fieldname"] == "review_status")
		self.assertEqual(field["options"].split("\n"), [""] + list(rules.REVIEW_STATES))
		self.assertEqual(field.get("read_only"), 1, "the server sets it")
		self.assertFalse(field.get("no_copy"), "a new revision copies it")

	def test_the_switches_are_off_by_default(self):
		settings = doctype_json("Estimating Settings")
		self.assertEqual(settings["issingle"], 1)
		switches = {f["fieldname"]: f for f in settings["fields"] if f["fieldtype"] == "Check"}
		self.assertEqual(set(switches), {"custom_line_review", "custom_line_notice"})
		for field in switches.values():
			self.assertEqual(field.get("default"), "0", field["fieldname"])

	def test_decided_statuses_are_estimate_statuses(self):
		field = next(f for f in doctype_json("Estimate")["fields"] if f["fieldname"] == "status")
		options = [o for o in field["options"].split("\n") if o]
		for status in rules.DECIDED_STATUSES + ("Superseded", "Draft", "Issued"):
			self.assertIn(status, options)
		self.assertEqual(
			sorted(rules.UNDECIDED_STATUSES + rules.DECIDED_STATUSES + ("Superseded",)),
			sorted(options),
			"every status is undecided, decided or superseded",
		)
		link = next(f for f in doctype_json("Estimate")["fields"] if f["fieldname"] == "change_order")
		self.assertEqual((link["options"], link.get("read_only"), link.get("no_copy")), ("Change Order", 1, 1))

	def test_the_forms_change_order_causes_are_the_change_orders(self):
		import re

		from erpnext_enhancements.quality.change_orders import CAUSES

		with open(os.path.join(DOCTYPES, "estimate", "estimate.js"), encoding="utf-8") as fh:
			form = fh.read()
		listed = json.loads(re.search(r"const CO_CAUSES = (\[[^\]]*\]);", form).group(1))
		self.assertEqual(listed, list(CAUSES))

	def test_which_estimates_fill_a_schedule_of_values(self):
		"""The PR #1595 review: a turned-down request could be billed, and an approved one billed twice."""
		self.assertEqual(rules.schedule_refusal("Superseded"), "superseded")
		self.assertEqual(rules.schedule_refusal("Not Approved"), "not_approved")
		self.assertEqual(rules.schedule_refusal("Approved", "PRJ-1-CO-002"), "change_order")
		for status in ("Draft", "Issued", "Accepted"):
			self.assertIsNone(rules.schedule_refusal(status), status)
			self.assertIsNone(rules.schedule_refusal(status, "PRJ-1-CO-002"), status)

	def test_the_forms_buttons_twin_the_server(self):
		"""Create > Schedule of Values and the decision buttons show for exactly what the server accepts."""
		import re

		with open(os.path.join(DOCTYPES, "estimate", "estimate.js"), encoding="utf-8") as fh:
			form = fh.read()
		refused = json.loads(re.search(r'const schedulable = !(\[[^\]]*\])\.includes\(frm\.doc\.status\)', form).group(1))
		self.assertEqual(sorted(refused), ["Not Approved", "Superseded"])
		self.assertIn('!(frm.doc.status === "Approved" && frm.doc.change_order)', form)
		open_ = json.loads(re.search(r"const open = !!frm\.doc\.project && !frm\.is_new\(\) && (\[[^\]]*\])", form).group(1))
		self.assertEqual(open_, list(rules.UNDECIDED_STATUSES))


class TestScheduleOfValuesLayout(unittest.TestCase):
	"""The schedule opens on its lines (the 2026-12-10 meeting): lines and scheduled values on the first
	tab, the billing terms (retainage step-down, stored materials, milestones) on the second."""

	def test_lines_first_and_billing_terms_on_their_own_tab(self):
		meta = doctype_json("Schedule of Values")
		order = meta["field_order"]
		kinds = {f["fieldname"]: f["fieldtype"] for f in meta["fields"]}
		tabs = [f for f in order if kinds[f] == "Tab Break"]
		self.assertEqual(order[0], tabs[0], "the form starts on a tab")
		terms = order.index("tab_terms")
		for field in ("lines", "contract_sum", "scheduled_total", "difference", "reconcile_html"):
			self.assertLess(order.index(field), terms, field)
		for field in ("retainage_steps", "retainage_pct", "stored_materials", "stored_retainage_pct", "milestones", "billing_mode"):
			self.assertGreater(order.index(field), terms, field)
		self.assertEqual(set(order), set(kinds), "every field is placed once")
		self.assertEqual(len(order), len(set(order)))


class TestRevisionChain(unittest.TestCase):
	"""The revision dropdown and "open on the latest revision" (the owner's review, 2026-12-08)."""

	def chain(self, start, prev, readable=None, limit=100):
		nxt = {}
		for name, p in prev.items():
			if p:
				nxt[p] = name
		rows = {n: {"name": n, "revision": i + 1, "status": "Draft"} for i, n in enumerate(sorted(prev))}
		return rules.revision_chain(
			start,
			prev.get,
			nxt.get,
			lambda names: [rows[n] for n in names if readable is None or n in readable],
			limit,
		)

	def test_any_revision_finds_the_whole_chain_and_the_newest(self):
		prev = {"E1": None, "E2": "E1", "E3": "E2"}
		for start in ("E1", "E2", "E3"):
			out = self.chain(start, prev)
			self.assertEqual(out["latest"], "E3")
			self.assertEqual([r["name"] for r in out["revisions"]], ["E1", "E2", "E3"])

	def test_a_single_estimate_is_its_own_latest(self):
		out = self.chain("E1", {"E1": None})
		self.assertEqual(out, {"latest": "E1", "revisions": [{"name": "E1", "revision": 1, "status": "Draft"}]})

	def test_unreadable_revisions_are_left_out_and_an_unreadable_latest_is_not_named(self):
		out = self.chain("E1", {"E1": None, "E2": "E1", "E3": "E2"}, readable={"E1", "E2"})
		self.assertEqual([r["name"] for r in out["revisions"]], ["E1", "E2"])
		self.assertIsNone(out["latest"], "E2 is not the newest, and E3 is not the user's to see")

	def test_a_fork_never_labels_the_start_as_the_latest(self):
		# two New Revisions of E1 at once: the forward walk follows E3, so E2 is the start off the walk
		out = rules.revision_chain(
			"E2",
			{"E1": None, "E2": "E1", "E3": "E1"}.get,
			{"E1": "E3"}.get,
			lambda names: [{"name": n} for n in names],
		)
		self.assertEqual(out["latest"], "E3")
		self.assertEqual([r["name"] for r in out["revisions"]], ["E1", "E3", "E2"])

	def test_a_looping_previous_revision_cannot_hang(self):
		out = self.chain("E2", {"E1": "E2", "E2": "E1"})
		self.assertEqual({r["name"] for r in out["revisions"]}, {"E1", "E2"})
		long = {f"E{i}": (f"E{i - 1}" if i else None) for i in range(300)}
		self.assertLessEqual(len(self.chain("E299", long, limit=50)["revisions"]), 51)


class TestCostVisibility(unittest.TestCase):
	COST_WORDS = (
		"cost",
		"markup",
		"margin",
		"commission",
		"contingency",
		"insurance",
		"fee",
		"tax",
		"labor_rate",
		"override",
	)

	def test_cost_fields_are_permlevel_1(self):
		for name in ("Estimate", "Estimate Line", "Estimate Phase"):
			for field in doctype_json(name)["fields"]:
				fn = field["fieldname"]
				if field["fieldtype"] in ("Section Break", "Column Break", "HTML", "Table"):
					continue
				if fn in ("missing_cost_count", "needs_cost", "line_count", "cost_type", "cost_code"):
					continue  # counts, flags and classification, not money
				if any(w in fn for w in self.COST_WORDS):
					self.assertEqual(field.get("permlevel", 0), 1, f"{name}.{fn}")

	def test_price_fields_stay_at_level_0(self):
		fields = {f["fieldname"]: f for f in doctype_json("Estimate Line")["fields"]}
		for fn in ("amount", "unit_price", "qty", "description", "sheet_price"):
			self.assertEqual(fields[fn].get("permlevel", 0), 0, fn)

	def test_only_the_cost_audience_reads_level_1(self):
		perms = doctype_json("Estimate")["permissions"]
		level1 = {p["role"] for p in perms if p.get("permlevel") == 1 and p.get("read")}
		self.assertEqual(level1, COST_AUDIENCE)
		level0 = {p["role"] for p in perms if not p.get("permlevel") and p.get("read")}
		self.assertTrue(level0 <= COST_AUDIENCE, level0 - COST_AUDIENCE)

	def test_rate_cards_and_templates_only_for_the_cost_audience(self):
		for name in ("Estimate Rate Card", "Estimate Template"):
			roles = {p["role"] for p in doctype_json(name)["permissions"] if p.get("read")}
			self.assertEqual(roles, COST_AUDIENCE, name)

	def test_controller_writes_only_real_fields(self):
		src = open(os.path.join(DOCTYPES, "estimate", "estimate.py")).read()
		line_fields = {f["fieldname"] for f in doctype_json("Estimate Line")["fields"]}
		block = src.split("LINE_RESULTS = (")[1].split(")")[0]
		for fn in [x.strip().strip('",') for x in block.split("\n") if x.strip().strip('",')]:
			self.assertIn(fn, line_fields, fn)
		for fn in ("needs_cost",):
			self.assertIn(fn, line_fields)
		est_fields = {f["fieldname"] for f in doctype_json("Estimate")["fields"]}
		block = src.split("RATE_FIELDS = (")[1].split(")")[0]
		for fn in [x.strip().strip('",') for x in block.split("\n") if x.strip().strip('",')]:
			self.assertIn(fn, est_fields, fn)
		card_fields = {f["fieldname"] for f in doctype_json("Estimate Rate Card")["fields"]}
		for fn in [x.strip().strip('",') for x in block.split("\n") if x.strip().strip('",')]:
			self.assertIn(fn, card_fields, fn)


class TestBillingDocuments(unittest.TestCase):
	"""The schedule of values and the pay application leave the building (milestone 2)."""

	BILLING = ("Schedule of Values", "Schedule of Values Line", "Pay Application", "Pay Application Line", "Retainage Step")

	def test_no_cost_and_no_markup_at_all(self):
		# Absent, not hidden (TASK-2026-02117): a field that exists is one export away from a GC.
		for name in self.BILLING:
			for field in doctype_json(name)["fields"]:
				fn = field["fieldname"]
				if fn == "cost_type":
					continue  # a classification of the work, carries no money
				for word in ("cost", "markup", "margin", "commission", "contingency", "insurance", "fee", "labor_rate"):
					self.assertNotIn(word, fn, f"{name}.{fn}")
				if fn in (
					"certified_less",
					"amount_certified",
					"work_retainage_override",
					"stored_retainage_override",
					"retainage_release",  # B9: releasing retainage is accounting's
				):
					self.assertEqual(field.get("permlevel"), 1, fn)  # accounting's to write
				else:
					self.assertEqual(field.get("permlevel", 0), 0, f"{name}.{fn}")

	def test_only_accounting_certifies(self):
		perms = doctype_json("Pay Application")["permissions"]
		submit = {p["role"] for p in perms if p.get("submit")}
		self.assertEqual(submit, {"System Manager", "Finance Team", "Executive Team", "Accounts Manager"})
		writers = {p["role"] for p in perms if p.get("write") and not p.get("permlevel")}
		self.assertTrue({"Projects Manager", "Project Manager"} <= writers)
		certifiers = {p["role"] for p in perms if p.get("write") and p.get("permlevel") == 1}
		self.assertEqual(certifiers, submit)

	def test_controllers_write_only_real_fields(self):
		src = open(os.path.join(DOCTYPES, "pay_application", "pay_application.py")).read()
		parent = {f["fieldname"] for f in doctype_json("Pay Application")["fields"]}
		child = {f["fieldname"] for f in doctype_json("Pay Application Line")["fields"]}
		for const, fields in (("LINE_RESULTS", child), ("LINE_SYNC", child), ("TOTALS", parent)):
			block = src.split(f"{const} = (")[1].split(")")[0]
			for fn in [x.strip().strip('",') for x in block.replace(",", "\n").split("\n") if x.strip().strip('", ')]:
				self.assertIn(fn.strip('" '), fields, f"{const}: {fn}")

	def test_the_engine_totals_are_all_stored(self):
		from erpnext_enhancements.estimating import pay_app_math as pm

		priced = pm.price_application({"contract_sum": 1}, {}, [{"line_key": "a", "scheduled_value": 1}], {})
		parent = {f["fieldname"] for f in doctype_json("Pay Application")["fields"]}
		child = {f["fieldname"] for f in doctype_json("Pay Application Line")["fields"]}
		self.assertTrue(set(priced["totals"]) <= parent, set(priced["totals"]) - parent)
		self.assertTrue(set(priced["lines"][0]) <= child, set(priced["lines"][0]) - child)


if __name__ == "__main__":
	unittest.main()
