"""Bench-free tests for change orders against a schedule of values (estimating/sov_changes.py, v1.909.0).

The arithmetic behind "make change orders simple and a change order could be used to remove scoped items
too" (the operations manager, 2026-12-11), with no frappe at all. What it holds, in made-up numbers:

* a change order's lines add a line, change one up or down, or remove one, and its cost impact is their
  sum, so a removal is a deduction and a mixed change order is whatever it nets to;
* the floor is refused, never clipped: a line cannot go below what has been billed on it (retainage and
  stored included), exactly that is allowed, and removing a billed line names the change that would do;
* approval keeps every row: a changed line keeps its key at its new value, a removed one stays at zero
  and flagged, an added one becomes a change-order row numbered after its change order;
* a line's value at the end of a period leaves out a change approved after it;
* the G702 summary splits additions from deductions by each change order's net, previous months and
  this month.

Run: python -m unittest erpnext_enhancements.tests.test_sov_changes -v
"""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

from erpnext_enhancements.estimating import sov_changes as sc

ROWS = [
	{"line_key": "a", "item_no": "1.1", "description": "Design", "scheduled_value": 4000, "billed_to_date": 0},
	{"line_key": "b", "item_no": "5.1", "description": "Pumps", "scheduled_value": 6000, "billed_to_date": 3000},
	{"line_key": "c", "item_no": "7.1", "description": "Tile", "scheduled_value": 0, "by_others": 1},
	{"line_key": "d", "item_no": "8.1", "description": "Lights", "scheduled_value": 0, "billed_to_date": 0},
]


def minter():
	n = {"i": 0}

	def mint():
		n["i"] += 1
		return f"new{n['i']}"

	return mint


def prepare(*lines):
	return sc.prepare_lines(list(lines), ROWS, minter())


class TestPrepareLines(unittest.TestCase):
	def test_add_change_and_remove(self):
		prepared, problems = prepare(
			{"action": "Add", "description": "Fog ring", "amount": 2500},
			{"action": "Change", "line_key": "b", "amount": -1000},
			{"action": "remove", "item_no": "1.1"},
		)
		self.assertEqual(problems, [])
		add, change, remove = prepared
		self.assertEqual((add["action"], add["line_key"], add["new_value"]), ("Add", "new1", 2500.0))
		self.assertEqual((change["current_value"], change["amount"], change["new_value"]), (6000.0, -1000.0, 5000.0))
		self.assertEqual((change["billed_to_date"], change["item_no"]), (3000.0, "5.1"))
		# A removal's amount is the line's whole value now, whatever was typed.
		self.assertEqual((remove["action"], remove["line_key"], remove["amount"], remove["new_value"]), ("Remove", "a", -4000.0, 0.0))
		self.assertEqual(sc.split(prepared), {"additions": 250000, "deductions": -500000, "net": -250000})

	def test_a_line_can_go_down_to_what_was_billed_but_no_lower(self):
		prepared, problems = prepare({"action": "Change", "line_key": "b", "amount": -3000})
		self.assertEqual(problems, [])
		self.assertEqual(prepared[0]["new_value"], 3000.0)
		_, problems = prepare({"action": "Change", "line_key": "b", "amount": -3000.01})
		self.assertEqual(len(problems), 1)
		self.assertIn("$3,000.00 billed to date, retainage included", problems[0])
		self.assertIn("the most this line can change by is -$3,000.00", problems[0])

	def test_a_billed_line_cannot_be_removed_and_the_message_names_the_change_that_would_do(self):
		_, problems = prepare({"action": "Remove", "line_key": "b"})
		self.assertEqual(len(problems), 1)
		self.assertIn("cannot be removed", problems[0])
		self.assertIn("Change it by -$3,000.00 to $3,000.00 instead", problems[0])
		self.assertIn("takes off the $3,000.00 not billed yet", problems[0])

	def test_every_problem_at_once_in_line_order(self):
		_, problems = prepare(
			{"action": "Add", "description": "", "amount": 0},
			{"action": "Change", "line_key": "b", "amount": 0},
			{"action": "Change", "item_no": "9.9", "amount": 10},
			{"action": "Remove", "line_key": "d"},
			{"action": "Change", "line_key": "c", "amount": 100},
			{"action": "Bump", "line_key": "a"},
		)
		self.assertTrue(problems[0].startswith("Line 1: say what the new line is"))
		self.assertTrue(problems[1].startswith("Line 1: give the new line's amount"))
		self.assertIn("Line 2: give the change for 5.1 Pumps", problems[2])
		self.assertIn("Line 3: there is no line 9.9", problems[3])
		self.assertIn("Line 4: 8.1 Lights is already at nothing", problems[4])
		self.assertIn("Line 5: 7.1 Tile is work by others", problems[5])
		self.assertIn("Line 6: pick Add, Change or Remove", problems[6])

	def test_a_line_is_changed_once_per_change_order(self):
		_, problems = prepare(
			{"action": "Change", "line_key": "a", "amount": 100},
			{"action": "Remove", "item_no": "1.1"},
		)
		self.assertEqual(len(problems), 1)
		self.assertIn("already on line 1", problems[0])

	def test_an_added_line_never_reuses_a_key_on_the_schedule(self):
		prepared, problems = prepare({"action": "Add", "line_key": "a", "description": "Copy", "amount": 5})
		self.assertEqual(problems, [])
		self.assertEqual(prepared[0]["line_key"], "new1")

	def test_a_negative_line_is_held_to_its_own_floor(self):
		rows = [{"line_key": "n", "item_no": "CO-01", "description": "Credit", "scheduled_value": -500, "billed_to_date": -300}]
		_, problems = sc.prepare_lines([{"action": "Change", "line_key": "n", "amount": 400}], rows, minter())
		self.assertEqual(len(problems), 1, "-500 to -100 would leave -300 billed past the line")
		_, problems = sc.prepare_lines([{"action": "Change", "line_key": "n", "amount": 200}], rows, minter())
		self.assertEqual(problems, [])

	def test_a_line_cannot_be_taken_past_nothing(self):
		# Lights is worth nothing and has nothing billed, so the floor alone would let it go negative.
		_prepared, problems = prepare({"action": "Change", "line_key": "d", "amount": -500})
		self.assertEqual(
			problems, ["Line 1: 8.1 Lights is worth nothing, so a change order can add to it but not take anything off."]
		)
		_prepared, problems = prepare({"action": "Change", "line_key": "a", "amount": -4500})
		self.assertIn("the most this line can change by is -$4,000.00: to take all of it off, remove it.", problems[0])
		self.assertEqual(prepare({"action": "Change", "line_key": "a", "amount": -4000})[1], [], "down to nothing is fine")

	def test_describe_reads_as_a_sentence(self):
		prepared, _ = prepare(
			{"action": "Add", "description": "Fog ring", "amount": 2500},
			{"action": "Change", "line_key": "b", "amount": -1000},
			{"action": "Remove", "line_key": "a"},
		)
		self.assertEqual(sc.describe(prepared[0]), "Add: Fog ring, $2,500.00")
		self.assertEqual(sc.describe(prepared[1]), "Change: 5.1 Pumps, $6,000.00 to $5,000.00 (-$1,000.00)")
		self.assertEqual(sc.describe(prepared[2]), "Remove: 1.1 Design, $4,000.00")

	def test_a_new_value_becomes_the_signed_change(self):
		self.assertEqual(sc.change_from_new_value(6000, 4500.5), -1499.5)
		self.assertEqual(sc.change_from_new_value(0, 10), 10.0)


def entry(co, approved_on, action, key, amount, number=0, idx=1, item_no="", description=""):
	return {
		"change_order": co,
		"co_number": number,
		"approved_on": approved_on,
		"action": action,
		"line_key": key,
		"item_no": item_no,
		"description": description,
		"amount": amount,
		"idx": idx,
	}


class TestApply(unittest.TestCase):
	def test_changed_removed_and_added_lines(self):
		rows = [{"line_key": "a"}, {"line_key": "b"}, {"line_key": "x", "change_order": "CO-1"}]
		entries = sc.ledger(
			[
				entry("CO-1", "2026-11-15", "Add", "x", 1500, 1),
				entry("CO-2", "2026-12-05", "Change", "b", -1000, 2),
				entry("CO-2", "2026-12-05", "Remove", "a", -4000, 2, idx=2),
				entry("CO-3", "2026-12-06", "Add", "y", 700, 3, item_no="CO-03", description="Fog ring"),
				entry("CO-3", "2026-12-06", "Change", "x", -500, 3, idx=2),
			]
		)
		out = sc.apply(rows, entries, {"a": 400000, "b": 600000})
		values = out["values"]
		self.assertEqual(values["a"], {"scheduled_value": 0.0, "co_adjustment": -4000.0, "removed": 1, "changed_by": "CO-2"})
		self.assertEqual(values["b"]["scheduled_value"], 5000.0)
		self.assertEqual((values["b"]["co_adjustment"], values["b"]["removed"]), (-1000.0, 0))
		# A lump-sum row changed later carries both: its price and the change to it.
		self.assertEqual((values["x"]["scheduled_value"], values["x"]["changed_by"]), (1000.0, "CO-1, CO-3"))
		self.assertEqual(len(out["new_rows"]), 1)
		self.assertEqual(
			{k: out["new_rows"][0][k] for k in ("line_key", "item_no", "change_order", "scheduled_value")},
			{"line_key": "y", "item_no": "CO-03", "change_order": "CO-3", "scheduled_value": 700.0},
		)
		self.assertEqual(out["orphans"], [])

	def test_with_no_change_orders_a_line_is_what_it_was_signed_at(self):
		out = sc.apply([{"line_key": "a"}], [], {"a": 400000})
		self.assertEqual(out["values"]["a"], {"scheduled_value": 4000.0, "co_adjustment": 0.0, "removed": 0, "changed_by": ""})

	def test_a_change_naming_a_row_that_is_gone_is_an_orphan(self):
		out = sc.apply([{"line_key": "a"}], [entry("CO-2", "2026-12-05", "Change", "zz", -10)], {"a": 100})
		self.assertEqual([e["line_key"] for e in out["orphans"]], ["zz"])

	def test_a_removed_line_put_back_is_no_longer_flagged(self):
		entries = sc.ledger(
			[entry("CO-2", "2026-12-05", "Remove", "a", -4000, 2), entry("CO-4", "2026-12-20", "Change", "a", 1000, 4)]
		)
		values = sc.apply([{"line_key": "a"}], entries, {"a": 400000})["values"]
		self.assertEqual((values["a"]["scheduled_value"], values["a"]["removed"]), (1000.0, 0))

	def test_a_lump_sum_rows_number_falls_back_to_the_change_orders_name(self):
		self.assertEqual(sc.lump_item_no(3, "PRJ-1-CO-003", ["1.1", "5.1"]), "CO-03")
		self.assertEqual(sc.lump_item_no(3, "PRJ-1-CO-003", ["co-03 "]), "PRJ-1-CO-003", "taken, any case or spacing")
		self.assertEqual(sc.lump_item_no(0, "PRJ-1-CO-003", []), "PRJ-1-CO-003", "no number")

	def test_item_numbers_for_added_lines(self):
		changes = [
			entry("CO-3", "", "Add", "p", 1, 3, idx=2),
			entry("CO-3", "", "Change", "q", 1, 3, idx=1),
			entry("CO-3", "", "Add", "r", 1, 3, idx=3),
			entry("CO-4", "", "Add", "s", 1, 12, idx=1),
		]
		sc.add_item_numbers(changes)
		self.assertEqual([c["item_no"] for c in changes], ["CO-03.1", "", "CO-03.2", "CO-12"])

	def test_the_floor_is_checked_again_when_the_schedule_takes_the_change(self):
		rows = [{"line_key": "b", "item_no": "5.1", "description": "Pumps", "scheduled_value": 6000, "billed_to_date": 3500}]
		values = {"b": {"scheduled_value": 3000.0, "removed": 0}}
		problems = sc.floor_refusals(rows, values, {"b"})
		self.assertEqual(len(problems), 1)
		self.assertIn("$3,500.00 billed", problems[0])
		self.assertEqual(sc.floor_refusals(rows, values, set()), [], "only the change orders being applied")


class TestStanding(unittest.TestCase):
	"""Every row whose value moved, however it moved (review of #1607: a cancel under a later change)."""

	ROW = {"line_key": "b", "item_no": "5.1", "description": "Pumps", "billed_to_date": 3500}

	def entry(self, co, action, amount, day):
		return {"change_order": co, "action": action, "line_key": "b", "amount": amount, "approved_on": f"2026-12-{day:02d}"}

	def standing(self, entries, prior, row=None, canceled=None, originals=None):
		row = row or self.ROW
		originals = {"b": 600000} if originals is None else originals
		values = sc.apply([row], sc.ledger(entries), originals)["values"]
		return sc.standing_refusals([row], sc.ledger(entries), values, originals, {"b": prior}, {"b"}, canceled)

	def test_a_cancel_under_a_later_change_below_the_billed_figure(self):
		# +1,000 (CO-5) then -3,500 (CO-6) sat exactly on the 3,500 billed; CO-5 is canceled.
		problems = self.standing([self.entry("CO-6", "Change", -3500, 6)], 350000, canceled={"CO-5": "2026-12-05"})
		self.assertEqual(
			problems,
			[
				"Canceling CO-5 would leave 5.1 Pumps at $2,500.00, below the $3,500.00 billed on it, retainage "
				"included. CO-6 changed this line after it: cancel CO-6 first."
			],
		)

	def test_a_removed_line_must_stay_at_nothing(self):
		row = dict(self.ROW, billed_to_date=0)
		# +500 then removed (-6,500); without the +500 the removal leaves -500.
		problems = self.standing([self.entry("CO-6", "Remove", -6500, 6)], 0, row=row, canceled={"CO-5": "2026-12-05"})
		self.assertEqual(len(problems), 1)
		self.assertIn("at -$500.00 although CO-6 removed it", problems[0])
		# -500 then removed (-5,500); without the -500 the removal leaves 500, above nothing but not removed.
		problems = self.standing([self.entry("CO-6", "Remove", -5500, 6)], 0, row=row, canceled={"CO-5": "2026-12-05"})
		self.assertIn("at $500.00 although CO-6 removed it", problems[0])

	def test_a_sound_move_and_a_hand_edit_pass(self):
		self.assertEqual(self.standing([self.entry("CO-6", "Change", 200, 6)], 720000, canceled={"CO-5": "2026-12-05"}), [])
		row = dict(self.ROW, billed_to_date=0)
		values = {"b": {"scheduled_value": -10.0, "removed": 0}}
		self.assertEqual(
			sc.standing_refusals([row], [], values, {"b": -1000}, {"b": 600000}, touched=(), canceled=None),
			[],
			"no change order touched it: a draft schedule edited by hand",
		)

	def test_an_earlier_change_still_on_the_line_is_not_named_as_later(self):
		problems = self.standing(
			[self.entry("CO-4", "Change", 100, 4), self.entry("CO-6", "Change", -3600, 6)],
			350000,
			canceled={"CO-5": "2026-12-05"},
		)
		self.assertIn("CO-6 changed this line after it: cancel CO-6 first.", problems[0])
		self.assertNotIn("CO-4", problems[0])

	def test_without_a_cancel_the_message_says_what_it_would_leave(self):
		problems = self.standing([self.entry("CO-6", "Change", -7000, 6)], 600000)
		self.assertEqual(problems, ["This would leave 5.1 Pumps at -$1,000.00, past nothing."])


class TestPeriods(unittest.TestCase):
	def test_a_change_approved_after_the_period_is_taken_back_off(self):
		row = {"scheduled_value": 0, "co_adjustment": -4000}
		entries = [entry("CO-2", "2026-12-05", "Remove", "a", -4000)]
		self.assertEqual(sc.as_of(row, entries, "2026-11-30"), (400000, 0, 0))
		self.assertEqual(sc.as_of(row, entries, "2026-12-31"), (0, -400000, 1))
		self.assertEqual(sc.as_of(row, entries, None), (0, -400000, 1), "no period end: as it stands now")

	def test_a_change_order_row_as_of_a_period(self):
		row = {"scheduled_value": 1000, "change_order": "CO-1"}
		entries = [entry("CO-1", "2026-11-15", "Add", "x", 1500), entry("CO-3", "2026-12-06", "Change", "x", -500)]
		self.assertEqual(sc.as_of(row, entries, "2026-11-30"), (150000, 150000, 0))

	def test_rows_from_before_the_history_get_an_entry(self):
		rows = [
			{"line_key": "x", "change_order": "CO-1", "scheduled_value": 1500, "approved_on": "2026-11-15"},
			{"line_key": "a", "scheduled_value": 4000},
		]
		entries = sc.effective_entries(rows, [])
		self.assertEqual([(e["change_order"], e["action"], e["amount"]) for e in entries], [("CO-1", "Add", 1500.0)])
		self.assertEqual(len(sc.effective_entries(rows, entries)), 1, "a row with its Add entry gets no second")

	def test_the_stored_history_reads_back_as_entries(self):
		stored = [
			{"change_order": "CO-2", "approved_on": "2026-12-05", "action": "Change", "line_key": "b", "amount": -1000, "idx": 2},
			{"change_order": "CO-1", "approved_on": "2026-11-15", "action": "Add", "line_key": "x", "amount": 1500, "idx": 1},
		]
		self.assertEqual([e["change_order"] for e in sc.entries_from_rows(stored)], ["CO-1", "CO-2"])

	def test_what_an_application_counted(self):
		self.assertEqual(sc.counted('["CO-1", "CO-2"]'), ["CO-1", "CO-2"])
		for value in (None, "", "not json", "{}", "[1, 2]"):
			self.assertEqual(sc.counted(value), [], value)


class TestG702(unittest.TestCase):
	ENTRIES = [
		entry("CO-1", "2026-11-15", "Add", "x", 1500),
		entry("CO-2", "2026-12-05", "Change", "b", -1000),
		entry("CO-2", "2026-12-05", "Remove", "a", -4000, idx=2),
		entry("CO-3", "2026-12-06", "Add", "y", 700),
		entry("CO-3", "2026-12-06", "Change", "b", -200, idx=2),
		entry("CO-4", "2026-12-07", "Add", "z", 300),
		entry("CO-4", "2026-12-07", "Change", "x", -300, idx=2),
	]

	def test_each_change_order_is_classed_by_its_net(self):
		nets = sc.nets_in_effect(self.ENTRIES, "2026-12-31")
		self.assertEqual(nets, {"CO-1": 150000, "CO-2": -500000, "CO-3": 50000, "CO-4": 0})
		split = sc.g702_split(nets, {"CO-1"})
		self.assertEqual(
			{k: split[k] for k in ("previous_additions", "previous_deductions", "this_additions", "this_deductions")},
			{"previous_additions": 150000, "previous_deductions": 0, "this_additions": 50000, "this_deductions": -500000},
		)
		self.assertEqual((split["previous_net"], split["this_net"], split["net"]), (150000, -450000, -300000))
		self.assertEqual((split["additions"], split["deductions"]), (200000, -500000))

	def test_a_period_counts_only_what_was_approved_by_its_end(self):
		self.assertEqual(sc.nets_in_effect(self.ENTRIES, "2026-11-30"), {"CO-1": 150000})
		self.assertEqual(sc.nets_in_effect(self.ENTRIES, "2026-12-31", skip={"CO-2"}).get("CO-2"), None)

	def test_the_first_application_counts_everything_as_this_month(self):
		split = sc.g702_split({"CO-1": 150000, "CO-2": -500000}, set())
		self.assertEqual((split["previous_net"], split["this_additions"], split["this_deductions"]), (0, 150000, -500000))


class TestMoney(unittest.TestCase):
	def test_money_and_signed(self):
		self.assertEqual(sc.money(123456), "$1,234.56")
		self.assertEqual(sc.money(-50), "-$0.50")
		self.assertEqual(sc.signed(50000), "+$500.00")
		self.assertEqual(sc.signed(-50000), "-$500.00")
		self.assertEqual(sc.signed(0), "$0.00")


if __name__ == "__main__":
	unittest.main()
