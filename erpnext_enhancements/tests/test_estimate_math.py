"""Bench-free tests for the Estimate's pricing engine (``estimating/estimate_math.py``).

The cases live in ``tests/data/estimate_math_cases.json`` and are shared with
``scripts/test_estimate_math.mjs``, which runs the browser twin against the same expectations. So a
change to the money math has to land in both engines and in the cases, or one of the two suites
fails - the form must never show a total the server will not save.

The numbers are made up. This repository is public.

Run: python -m unittest erpnext_enhancements.tests.test_estimate_math -v
"""

import json
import os
import unittest

from erpnext_enhancements.estimating import estimate_math as em

CASES = json.load(open(os.path.join(os.path.dirname(__file__), "data", "estimate_math_cases.json")))


class TestRounding(unittest.TestCase):
	def test_shared_cases(self):
		for value, expected in CASES["round_money"]:
			self.assertEqual(em.round_money(value), expected, value)
		for value, expected in CASES["round_money_1dp"]:
			self.assertEqual(em.round_money(value, 1), expected, value)

	def test_float_noise_is_not_a_half(self):
		# WI-077's pinned case: 2.10 x 2.45 is 5.1450000000000005 in floating point.
		self.assertEqual(em.round_money(2.10 * 2.45), 5.14)


class TestRates(unittest.TestCase):
	def test_factor_pct(self):
		for raw, expected in CASES["factor_pct"]:
			self.assertEqual(em.factor_pct(raw), expected, raw)
		self.assertEqual(em.pct_factor(35), 1.35)
		self.assertEqual(em.pct_factor(0), 1.0)
		self.assertEqual(em.pct_factor(6), 1.06)
		with self.assertRaises(ValueError):
			em.factor_pct("x1.5")

	def test_factor_problem_refuses_a_percent_and_holds_each_band(self):
		# Review of A4: labor burden 1 to 3, insurance 1 to 1.25; a "%" is refused with the multiplier to type.
		for name, raw in (
			("labor_burden_factor", 1.6),
			("labor_burden_factor", 3),
			("labor_burden_factor", "2"),
			("insurance_factor", 1.06),
			("insurance_factor", 1.25),
			("insurance_override", " 1.05 "),
			("insurance_factor", 0),
			("insurance_factor", None),
			("insurance_override", ""),
			("insurance_factor", 1),
		):
			self.assertIsNone(em.factor_problem(name, raw), (name, raw))
		for name, raw, words in (
			("insurance_override", "3%", "3% is a percent. Insurance is a multiplier: type 1.02 for 2%"),
			(
				"insurance_factor",
				2,
				"2 is outside the band. Insurance is a multiplier: type 1.02 for 2% (from 1.00 to 1.25",
			),
			("insurance_factor", 1.3, "outside the band"),
			(
				"labor_burden_factor",
				40,
				"40 is outside the band. The labor burden is a multiplier: type 1.50 for 50% (from 1.00 to 3.00",
			),
			("labor_burden_factor", "35%", "35% is a percent"),
			("insurance_override", "abc", "abc is not a number"),
			("insurance_factor", 0.9, "outside the band"),
		):
			self.assertIn(words, em.factor_problem(name, raw) or "", (name, raw))

	def test_factor_problem_refuses_odd_input_and_never_rounds_into_the_band(self):
		# Re-review of A4: what the JS twin refuses, Python refuses, and a message shows the value as typed.
		for raw in (True, False, float("nan"), float("inf"), "0x1", "1_000", "\uff11.1", "inf", "1.2.3"):
			self.assertIn("is not a number", em.factor_problem("insurance_factor", raw) or "", repr(raw))
		self.assertIn("1.250004 is outside the band", em.factor_problem("insurance_factor", 1.250004))
		self.assertIn("1000000 is outside the band", em.factor_problem("insurance_factor", 1e6))
		self.assertIn("1.2500001 is outside the band", em.factor_problem("insurance_factor", "1.2500001"))
		for raw in ("0x1", "1_000", "\uff15"):
			with self.assertRaises(ValueError):
				em.parse_rate(raw)
		self.assertEqual(
			[em.shown(v) for v in (2.0, 2, 1.25, 7.25, 1e6)], ["2", "2", "1.25", "7.25", "1000000"]
		)

	def test_factor_readout_says_what_a_multiplier_adds(self):
		# The band cannot catch insurance of 1.2 meant as 1.2%: the readout shows it adds 20%.
		cases = [
			("insurance_factor", 1.2, "= 20% added"),
			("insurance_factor", "1.06", "= 6% added"),
			("labor_burden_factor", 1.35, "= 35% added"),
			("labor_burden_factor", "1.0725", "= 7.25% added"),
			("insurance_factor", 1, "= none"),
			("insurance_factor", 0, "= none"),
			("insurance_override", "", ""),
			("insurance_factor", None, ""),
			("insurance_factor", 2, ""),
			("insurance_override", "2%", ""),
		]
		for name, raw, said in cases:
			self.assertEqual(em.factor_readout(name, raw), said, (name, raw))

	def test_a_multiplier_prices_like_the_percent_it_adds(self):
		lines = [
			{"phase_number": 100, "cost_type": "Labor", "qty": 10, "unit_cost": 85, "cost_code": "13-100-L"}
		]
		phases = [{"phase_number": 100}]
		by_factor = em.price_estimate(
			{"labor_burden_factor": 1.46, "insurance_factor": 1.06, "fee_pct": 10}, phases, lines
		)
		line = by_factor["lines"][0]
		self.assertEqual((line["burden_pct"], line["insurance_pct"]), (46.0, 6.0))
		self.assertEqual(line["burden_amount"], 391.0)
		self.assertEqual(line["cost_amount"], 1241.0)
		# Blank, 0 and 1 all mean no burden and no insurance.
		for value in (None, 0, 1):
			plain = em.price_estimate(
				{"labor_burden_factor": value, "insurance_factor": value}, phases, lines
			)
			self.assertEqual(plain["lines"][0]["amount"], 850.0, value)

	def test_parse_rate(self):
		for raw, expected in CASES["parse_rate"]:
			self.assertEqual(em.parse_rate(raw), expected, raw)
		with self.assertRaises(ValueError):
			em.parse_rate("five")

	def test_phase_chain(self):
		for number, chain in CASES["phase_chain"]:
			self.assertEqual(em.phase_chain(number), chain)
		self.assertEqual(em.top_phase(130), 100)
		self.assertEqual(em.top_phase(""), 0)
		self.assertEqual(em.phase_number("not a number"), 0)

	def test_phase_code(self):
		"""General Conditions is stored as 50 and written 050 (docs/fountain-cost-codes.md, choice C2)."""
		for number, code in CASES["phase_code"]:
			self.assertEqual(em.phase_code(number), code, number)

	def test_zero_override_is_a_rate_not_a_blank(self):
		est = {"fee_pct": 12}
		phases = {100: {"phase_number": 100, "fee_override": "0"}}
		self.assertEqual(em.resolve("fee", {"phase_number": 100}, phases, est), 0)
		self.assertEqual(em.resolve("fee", {"phase_number": 200}, phases, est), 12)

	def test_line_beats_subphase_beats_phase_beats_estimate(self):
		est = {"contingency_pct": 5}
		phases = {
			100: {"contingency_override": "4"},
			120: {"contingency_override": "3"},
		}
		line = {"phase_number": 120}
		self.assertEqual(em.resolve("contingency", line, phases, est), 3)
		self.assertEqual(em.resolve("contingency", {"phase_number": 110}, phases, est), 4)
		self.assertEqual(em.resolve("contingency", dict(line, contingency_override="2"), phases, est), 2)

	def test_markup_comes_from_the_cost_type(self):
		est = {"markup_material": 15, "markup_labor": 0}
		self.assertEqual(em.resolve_markup({"cost_type": "Material"}, est), 15)
		self.assertEqual(em.resolve_markup({"cost_type": "Labor"}, est), 0)
		self.assertEqual(em.resolve_markup({"cost_type": "Material", "markup_override": "20"}, est), 20)
		self.assertEqual(em.resolve_markup({"cost_type": ""}, est), 0)


class TestLine(unittest.TestCase):
	RATES = dict(
		markup_pct=15, tax_pct=7.25, contingency_pct=5, insurance_pct=7, fee_pct=12, commission_pct=10
	)

	def test_worked_example(self):
		# Worked by hand: 120 ft at 5.91.
		r = em.price_line(120, 5.91, "Material", **self.RATES)
		self.assertEqual(r["base_cost"], 709.20)
		self.assertEqual(r["tax_amount"], 51.42)
		self.assertEqual(r["cost_amount"], 760.62)
		self.assertEqual(r["markup_amount"], 114.09)
		self.assertEqual(r["cost_of_work"], 874.71)
		self.assertEqual(r["contingency_amount"], 43.74)
		self.assertEqual(r["insurance_amount"], 61.23)
		self.assertEqual(r["fee_amount"], 104.97)
		self.assertEqual(r["amount"], 1084.65)
		# 108.465 is a true half after the noise is gone, so it goes to the even cent.
		self.assertEqual(r["commission_amount"], 108.46)
		self.assertEqual(r["margin_amount"], 324.03)

	def test_add_ons_are_on_cost_of_work_not_stacked(self):
		r = em.price_line(1, 1000, "Labor", contingency_pct=5, insurance_pct=7, fee_pct=12)
		self.assertEqual(r["amount"], 1240.0)

	def test_commission_is_internal(self):
		with_c = em.price_line(1, 1000, "Labor", fee_pct=12, commission_pct=10)
		without = em.price_line(1, 1000, "Labor", fee_pct=12)
		self.assertEqual(with_c["amount"], without["amount"])
		self.assertEqual(with_c["commission_amount"], 112.0)

	def test_tax_only_on_material_and_equipment(self):
		for ct in ("Labor", "Subcontract", "Expense"):
			self.assertEqual(em.price_line(1, 100, ct, tax_pct=8)["tax_amount"], 0, ct)
		for ct in ("Material", "Equipment"):
			self.assertEqual(em.price_line(1, 100, ct, tax_pct=8)["tax_amount"], 8, ct)

	def test_parts_sum_exactly(self):
		for qty in (0.333, 1, 2.1, 7, 13.37, 88, 1000.5):
			for cost in (0.01, 2.45, 5.91, 58, 1234.567):
				r = em.price_line(qty, cost, "Material", **self.RATES)
				self.assertEqual(r["cost_of_work"], em.round_money(r["cost_amount"] + r["markup_amount"]))
				self.assertEqual(
					r["amount"],
					em.round_money(
						r["cost_of_work"] + r["contingency_amount"] + r["insurance_amount"] + r["fee_amount"]
					),
				)

	def test_sheet_price_without_cost(self):
		r = em.price_line(1, 0, "Subcontract", sheet_price=2500, commission_pct=10)
		self.assertTrue(r["needs_cost"])
		self.assertFalse(r["priced"])
		self.assertEqual(r["amount"], 2500)
		self.assertEqual(r["cost_amount"], 0)
		self.assertEqual(r["commission_amount"], 250)

	def test_by_others_is_worth_nothing(self):
		r = em.price_line(1, 9999, "Subcontract", by_others=True, **self.RATES)
		self.assertEqual(r["amount"], 0)
		self.assertFalse(r["needs_cost"])


class TestLaborBurden(unittest.TestCase):
	"""The labor burden counts as cost and labor takes no markup (the operations manager, 2026-12-08)."""

	EST = {"labor_burden_factor": 1.35, "markup_labor": 20, "markup_material": 20, "fee_pct": 10}

	def price(self, line):
		return em.price_estimate(self.EST, [], [line])["lines"][0]

	def test_hours_times_rate_times_one_plus_burden_is_the_cost(self):
		r = self.price({"cost_type": "Labor", "qty": 10, "unit_cost": 85})
		self.assertEqual((r["base_cost"], r["burden_amount"], r["cost_amount"]), (850, 297.5, 1147.5))
		self.assertEqual((r["markup_pct"], r["markup_amount"]), (0, 0))
		self.assertEqual(r["amount"], 1262.25)  # the fee is the profit on labor
		self.assertEqual(r["margin_amount"], 114.75, "the margin is after the burden")

	def test_the_old_labor_markup_field_and_a_labor_override_are_ignored(self):
		plain = self.price({"cost_type": "Labor", "qty": 10, "unit_cost": 85})
		over = self.price({"cost_type": "Labor", "qty": 10, "unit_cost": 85, "markup_override": "45"})
		self.assertEqual(plain, over)

	def test_only_labor_carries_the_burden(self):
		r = self.price({"cost_type": "Material", "qty": 1, "unit_cost": 100})
		self.assertEqual((r["burden_pct"], r["burden_amount"], r["markup_amount"]), (0, 0, 20))

	def test_moving_a_labor_markup_to_the_burden_keeps_the_price(self):
		# What the estimate_labor_burden patch relies on: same percent, same price to the cent.
		line = {"cost_type": "Labor", "qty": 37.25, "unit_cost": 83.17}
		old = em.price_line(
			37.25, 83.17, "Labor", markup_pct=35, contingency_pct=5, insurance_pct=2, fee_pct=10
		)
		new = em.price_estimate(
			{"labor_burden_factor": 1.35, "contingency_pct": 5, "insurance_factor": 1.02, "fee_pct": 10},
			[],
			[line],
		)["lines"][0]
		self.assertEqual(new["amount"], old["amount"])
		self.assertEqual(new["burden_amount"], old["markup_amount"])
		self.assertEqual(new["cost_amount"], round(old["cost_amount"] + old["markup_amount"], 2))


class TestBackfill(unittest.TestCase):
	def test_shared_cases(self):
		for case in CASES["backfill"]:
			uc = em.backfill_unit_cost(case["price"], case["qty"], case["cost_type"], **case["rates"])
			self.assertEqual(uc, case["unit_cost"])
			amount = em.price_line(case["qty"], uc, case["cost_type"], **case["rates"])["amount"]
			self.assertEqual(amount, case["reprices_to"])
			self.assertLessEqual(abs(amount - case["price"]), 0.011 * max(1, case["qty"]))


class TestEstimate(unittest.TestCase):
	def test_shared_cases(self):
		for case in CASES["estimates"]:
			got = em.price_estimate(case["estimate"], case["phases"], case["lines"])
			self.assertEqual(got, case["expect"], case["name"])

	def test_totals_equal_the_sum_of_lines(self):
		case = CASES["estimates"][0]
		got = em.price_estimate(case["estimate"], case["phases"], case["lines"])
		self.assertEqual(got["totals"]["amount"], em.round_money(sum(r["amount"] for r in got["lines"])))
		top = [k for k in got["phases"] if int(k) % 100 == 0]
		self.assertEqual(
			got["totals"]["amount"], em.round_money(sum(got["phases"][k]["amount"] for k in top))
		)

	def test_unphased_lines_group_under_zero(self):
		case = CASES["estimates"][1]
		got = em.price_estimate(case["estimate"], case["phases"], case["lines"])
		self.assertEqual(list(got["phases"]), ["0"])


if __name__ == "__main__":
	unittest.main()
