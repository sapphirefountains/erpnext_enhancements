"""Bench-free tests for the Estimate's rules, its seeded templates and its cost-visibility contract.

* ``estimating/rules.py``: cost codes checked against the catalog (never a pattern), phases as the
  integers Task carries, and what the Quotation says - one price per phase, allowances named,
  "by others" listed as exclusions, never a cost.
* ``estimating/data/estimate_templates.json``: every seeded line's code is in the catalog and its
  phase is one its template lists; the three job kinds the operations manager set for the first test are there.
* The doctype JSON: every cost, markup, margin and rate field is at permlevel 1, and only the
  2026-09-21 audience (Estimator, Finance Team, Executive Team, System Manager) can read level 1.
  That is the rule that keeps a wage from being worked out of a labor line.

Run: python -m unittest erpnext_enhancements.tests.test_estimating_rules -v
"""

import json
import os
import unittest

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.estimating import rules
from erpnext_enhancements.quality import cost_codes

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
		self.assertEqual(rules.missing_phases([], [150, 960]), [150, 960], "only the design stages nest")


class TestActivityPhases(unittest.TestCase):
	"""The Fountain Cost Codes activities as phases (docs/fountain-cost-codes.md)."""

	def test_the_default_labels_are_the_activity_titles_and_the_design_stages(self):
		from erpnext_enhancements.quality import cost_codes

		expected = {r["number"]: r["title"] for r in cost_codes.ACTIVITY_CODES}
		expected.update(dict(cost_codes.DESIGN_STAGES))
		self.assertEqual(rules.DEFAULT_PHASE_LABELS, expected)
		self.assertEqual(list(rules.DEFAULT_PHASE_LABELS), sorted(rules.DEFAULT_PHASE_LABELS), "in work order")
		self.assertEqual(rules.phase_label(50), "General Conditions / Project Management")
		self.assertEqual(rules.phase_label(800), "Finishes, Tile & Stone", "800 is no longer Maintenance")
		self.assertNotIn(0, rules.DEFAULT_PHASE_LABELS, "0 stays 'no phase'")

	def test_a_phase_title_writes_the_code(self):
		self.assertEqual(rules.phase_title(50), "050 General Conditions / Project Management")
		self.assertEqual(rules.phase_title(500, {500: "Pipe"}), "500 Pipe")

	def test_rework_is_refused_on_an_estimate(self):
		self.assertEqual(rules.REFUSED_PHASES, (970,))
		self.assertIn("970 Rework", rules.phase_problem(970))
		for number in (0, 50, 960, 990, 120, 975):
			self.assertIsNone(rules.phase_problem(number), number)

	def test_a_code_under_another_activity_gets_a_note_never_a_refusal(self):
		self.assertEqual(
			rules.code_activity_note("22 5216", 500),
			"22 5216 Fountain Pumps usually goes in 600 Equipment Set.",
		)
		self.assertIsNone(rules.code_activity_note("22 5216", 600))
		self.assertIsNone(rules.code_activity_note("LAB-DESIGN", 120), "a design stage counts as 100")
		self.assertIsNone(rules.code_activity_note("LAB-DIRECT", 500), "direct labor goes anywhere")
		self.assertIsNone(rules.code_activity_note("22 5216", 0), "no phase, no note")
		self.assertIsNone(rules.code_activity_note("", 500))
		self.assertIsNone(rules.code_problem("22 5216"), "the save still takes it")

	def test_the_picker_knows_each_codes_home(self):
		homes = {o["code"]: o["activity"] for o in rules.code_options()}
		self.assertEqual(homes["22 5216"], 600)
		self.assertEqual(homes["LAB-PM"], 50)
		self.assertIsNone(homes["LAB-DIRECT"])
		self.assertIn("10 3000", homes, "the sections added for the activities are pickable")

	def test_field_codes(self):
		self.assertEqual(rules.activity_cost_code(500, "Labor"), "500-L")
		self.assertEqual(rules.activity_cost_code(50, "Expense"), "050-O", "Expense is the sheet's Other")
		self.assertEqual(rules.activity_cost_code(500, ""), "500")
		self.assertEqual(rules.activity_cost_code(0, "Labor"), "")
		self.assertEqual(rules.cost_type_letter("Subcontract"), "S")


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

	def test_general_conditions_is_written_050(self):
		lines = [{"phase_number": 50, "description": "Supervision", "cost_type": "Labor", "qty": 1, "unit_cost": 100}]
		results = em.price_estimate({}, [], lines)["lines"]
		rows, _ = rules.quotation_rows([], lines, results)
		self.assertEqual(rows[0]["item_name"], "050 General Conditions / Project Management")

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
			for number, include, description, cost_type, code, uom in t["lines"]:
				where = f"{t['template_name']}: {description}"
				self.assertIn(cost_type, em.COST_TYPES, where)
				self.assertIsNone(rules.code_problem(code), where)
				self.assertIn(include, (0, 1), where)
				if numbers:
					self.assertIn(number, numbers, where)
				else:
					self.assertEqual(number, 0, where)
				if code:
					self.assertEqual(rules.default_cost_type(code), cost_type, where)

	def test_no_prices_are_seeded(self):
		raw = open(os.path.join(APP, "estimating", "data", "estimate_templates.json")).read()
		self.assertNotIn("unit_cost", raw)
		self.assertNotIn("$", raw)

	def test_phases_are_the_activity_codes_titled_as_the_list(self):
		# v1.901.0 (docs/fountain-cost-codes.md, section 7). Custom Panel keeps its own scope texts: the
		# list's are written for a fountain on site, not a panel built in the shop.
		kinds = {t["template_name"]: t for t in self.templates}
		self.assertEqual(
			[p[0] for p in kinds["Build"]["phases"]], [50, 150, 200, 300, 400, 450, 500, 600, 650, 700, 800, 900, 950]
		)
		self.assertEqual([p[0] for p in kinds["Design"]["phases"]], [50, 100, 110, 120, 130, 140])
		self.assertEqual([p[0] for p in kinds["Custom Panel"]["phases"]], [50, 100, 200, 700, 900])
		self.assertEqual(
			[p[0] for p in kinds["Design-Build"]["phases"]],
			sorted({p[0] for p in kinds["Design"]["phases"] + kinds["Build"]["phases"]}),
		)
		includes = {a["number"]: a["includes"] for a in cost_codes.ACTIVITY_CODES}
		for t in self.templates:
			for number, label, scope in t["phases"]:
				self.assertEqual(label, rules.DEFAULT_PHASE_LABELS[number], f"{t['template_name']} {number}")
				self.assertIsNone(rules.phase_problem(number))
				if t["template_name"] != "Custom Panel" and number in includes:
					self.assertEqual(scope, includes[number], f"{t['template_name']} {number}")

	def test_project_management_is_one_line_in_050(self):
		for t in self.templates:
			pm = [line[0] for line in t["lines"] if line[4] == "LAB-PM"]
			self.assertIn(pm, ([], [50]), t["template_name"])

	def test_every_line_sits_in_its_codes_activity(self):
		for t in self.templates:
			for number, _include, description, _cost_type, code, _uom in t["lines"]:
				self.assertIsNone(rules.code_activity_note(code, number), f"{t['template_name']}: {description}")

	def test_the_frozen_seed_is_the_seed_before_the_activity_codes(self):
		# patches/estimate_templates_activity_codes.py compares each site's template with this copy, so it
		# must stay the seed as it was: the 100 to 700 phases, a PM line in every build phase.
		with open(os.path.join(APP, "estimating", "data", "estimate_templates_before_activity_codes.json")) as fh:
			frozen = {t["template_name"]: t for t in json.load(fh)["templates"]}
		self.assertEqual(set(frozen), {t["template_name"] for t in self.templates})
		self.assertEqual([p[0] for p in frozen["Build"]["phases"]], [100, 200, 300, 400, 500, 600, 700])
		self.assertEqual((len(frozen["Design-Build"]["phases"]), len(frozen["Design-Build"]["lines"])), (11, 38))
		self.assertEqual(sum(1 for line in frozen["Build"]["lines"] if line[4] == "LAB-PM"), 2)
		for name in ("Event", "Rental"):
			current = next(t for t in self.templates if t["template_name"] == name)
			self.assertEqual(frozen[name], current, "untouched by the change")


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
				"uom": "h",
				"streams": ["Build", "Design"],
				"phases": ["Design & Engineering"],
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

	def test_close_word(self):
		for a, b, close in self.cases["close_word"]:
			self.assertEqual(rules.close_word(a, b), close, (a, b))
			self.assertEqual(rules.close_word(b, a), close, "no direction")

	def test_matches(self):
		for a, b, same_number, expected in self.cases["matches"]:
			self.assertEqual(rules.labels_match(a, b, same_number), expected, (a, b, same_number))
			self.assertEqual(rules.labels_match(b, a, same_number), expected, "a match has no direction")

	def test_no_two_default_labels_match_across_numbers(self):
		"""The PR #1595 review: 100 "Design and planning", 120 "Schematic design" and 130 "Design development"
		scored 0.5 against each other, so 120 was offered 130's lines. A phase that keeps its default label is
		offered its own number's lines, as before the labels counted."""
		defaults = dict(rules.DEFAULT_PHASE_LABELS)
		self.assertEqual(defaults[120], "Schematic design")
		self.assertGreater(len(defaults), 20, "every activity and design stage")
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
			{"phase_number": 500, "phase_label": "Plumbing Rough-in", "description": "Water treatment equipment", "cost_type": "Equipment", "cost_code": "22 5219", "uom": "LS", "value_stream": "Build"},
		]
		used = [
			{"phase_number": 500, "phase_label": "Electrical and controls", "description": "Electrical connection", "cost_type": "Subcontract", "cost_code": "", "uom": "LS", "n": 1},
			{"phase_number": 500, "phase_label": "", "description": "water treatment equipment", "cost_type": "Equipment", "cost_code": "22 5219", "uom": "LS", "n": 2},
		]
		out = {r["description"]: r for r in rules.line_suggestions(template_lines, used)["500"]}
		self.assertEqual(out["Electrical connection"]["phases"], ["Electrical and controls"])
		# A blank label is the number's usual one ("Plumbing Rough-in" for 500), so the two spellings are one
		# suggestion seen under one label.
		self.assertEqual(rules.phase_label(500), "Plumbing Rough-in")
		self.assertEqual(out["water treatment equipment"]["phases"], ["Plumbing Rough-in"])
		self.assertEqual(out["water treatment equipment"]["code_title"], rules.CATALOG["22 5219"]["title"])
		self.assertEqual(out["Electrical connection"]["code_title"], "")

	def test_catalog_phase_follows_the_label_and_the_number_breaks_a_tie(self):
		build = next(t for t in self.templates() if t["template_name"] == "Build")
		phases = [{"phase_number": n, "label": label} for n, label, _scope in build["phases"]]
		# The Build template on the activity codes (v1.901.0): an old estimate's labels find their new homes.
		self.assertEqual(rules.catalog_phase("Electrical and controls", 500, phases), 700)
		self.assertEqual(rules.catalog_phase("Plumbing", 400, phases), 500)
		self.assertEqual(rules.catalog_phase("Equipment", 400, phases), 600)
		self.assertEqual(rules.catalog_phase("", 500, phases), rules.catalog_phase(rules.phase_label(500), 500, phases))
		self.assertEqual(rules.catalog_phase("Water wall and lighting", 600, phases), 650, "the same word is enough")
		self.assertIsNone(rules.catalog_phase("Water wall", 600, phases), "not Waterproofing: no phase of that name")
		self.assertIsNone(rules.catalog_phase("Mechanical", 400, phases), "no phase of that name")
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
