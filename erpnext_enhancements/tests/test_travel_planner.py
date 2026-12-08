"""Bench-free tests for Plan a Trip: the trip checklist and the booking fan-out.

``travel_management/completeness.py`` decides what a trip is still missing, and
``travel_management/planner.py`` turns the page's booking cards (one flight, four people) into
one Travel Trip row per person and back. Both are written to run without a site; a minimal
``frappe`` stub is installed in ``setUpModule`` before they are imported.

The failures guarded here all leave the screen looking right:

1. **A checklist that says "complete" when someone has no bed.** A shared room has to count for
   everyone in it, a whole-crew row for the whole crew, and a traveler who joins late must not
   be flagged for nights before they arrive.
2. **One person's booking on another person's itinerary.** Each member of a card must become
   their own row, pinned to them, carrying their own confirmation number.
3. **An unrelated edit rewriting data typed on the form.** Two rows of one booking can differ;
   a shared field the page did not change must not be copied across them, and an uneven cost
   split must survive an edit that did not touch the cost or the people.
4. **Money that has left the trip being moved.** A row already on an Expense Claim is never
   deleted and its cost is never rewritten.
5. **The page and the server disagreeing about a field.** The page's list of shared fields must
   equal the server's, or an edit is dropped with no error.
6. **A checklist that asks for what was never needed** (``TestTheKaptureTrip``): a bed for
   someone out and back on one day, half a room's cost for a guest staying free in it, and a
   cost on the flight home of a round-trip ticket, whose fare is one charge on the way there.

unittest, not pytest, with its own CI step: a pytest-style suite in a unittest list is collected
as nothing, and this module's ``frappe`` stub must not share a process with another suite's.

Run: python -m unittest erpnext_enhancements.tests.test_travel_planner -v
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import types
import unittest
from datetime import date
from unittest import mock

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRAVEL_DIR = os.path.join(APP_DIR, "travel_management")
PAGE_DIR = os.path.join(TRAVEL_DIR, "page", "plan_a_trip")

completeness = None
planner = None


def _install_frappe_stub():
	frappe = sys.modules.get("frappe") or types.ModuleType("frappe")
	utils = sys.modules.get("frappe.utils") or types.ModuleType("frappe.utils")

	def flt(value, precision=None):
		try:
			result = float(value or 0)
		except (TypeError, ValueError):
			result = 0.0
		return round(result, precision) if precision is not None else result

	def cint(value):
		try:
			return int(float(value or 0))
		except (TypeError, ValueError):
			return 0

	def whitelist(*args, **kwargs):
		if args and callable(args[0]) and not kwargs:
			return args[0]
		return lambda fn: fn

	utils.flt = flt
	utils.cint = cint
	frappe.utils = utils
	frappe._ = lambda text, *a, **k: text
	frappe.whitelist = whitelist
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils


def setUpModule():
	global completeness, planner
	_install_frappe_stub()
	from erpnext_enhancements.travel_management import completeness as c
	from erpnext_enhancements.travel_management import planner as p

	completeness = c
	planner = p


def row(**kwargs):
	kwargs.setdefault("name", None)
	return types.SimpleNamespace(**kwargs)


def traveler(employee, name=None, from_date=None, to_date=None):
	return row(
		name=f"T-{employee}",
		employee=employee,
		employee_name=name or employee,
		is_trip_lead=0,
		from_date=from_date,
		to_date=to_date,
	)


def trip(**kwargs):
	base = dict(
		start_date="2026-10-05",
		end_date="2026-10-08",
		travelers=[traveler("EMP-A", "Ann"), traveler("EMP-B", "Bo")],
		flights=[],
		accommodations=[],
		ground_transport=[],
	)
	base.update(kwargs)
	return types.SimpleNamespace(**base)


def stay(traveler_id, check_in, check_out, **kwargs):
	return row(
		traveler=traveler_id,
		check_in_date=check_in,
		check_out_date=check_out,
		hotel_lodging=kwargs.pop("hotel", "Hilton"),
		booking_confirmation=kwargs.pop("ref", "H1"),
		cost=kwargs.pop("cost", 100),
		**kwargs,
	)


def flight(traveler_id, leg, when, **kwargs):
	return row(
		traveler=traveler_id,
		leg=leg,
		departure_time=when,
		airline=kwargs.pop("airline", "Southwest"),
		flight_number=kwargs.pop("flight_number", "WN1"),
		booking_reference=kwargs.pop("ref", "PNR1"),
		cost=kwargs.pop("cost", 200),
		**kwargs,
	)


def checks(gaps, check):
	return [g for g in gaps if g["check"] == check]


# The Travel Trip form's checklist headline, executed: public/js/travel_trip.js is run in a node
# vm with just enough of frappe to load it, and show_trip_checklist is called once per list of
# gaps (as __onload.trip_gaps). Prints, per case, every headline call as {html, color}.
_FORM_HEADLINE_JS = r"""
const fs = require("fs");
const vm = require("vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const escape = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const ctx = {
	__: (text, args) => String(text).replace(/\{(\d+)\}/g, (_m, i) => (args || [])[i]),
	cint: (v) => parseInt(v, 10) || 0,
	frappe: { ui: { form: { on() {} } }, utils: { escape_html: escape } },
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(input.path, "utf8"), ctx, { filename: input.path });
const out = input.cases.map((gaps) => {
	const shown = [];
	ctx.show_trip_checklist({
		doc: { name: "TRIP-2026-00001", status: "Planning", __onload: { trip_gaps: gaps } },
		is_new: () => false,
		dashboard: {
			set_headline_alert: (html, color) => shown.push({ html: String(html), color: color }),
			clear_headline: () => shown.push({ html: "", color: "" }),
		},
	});
	return shown;
});
process.stdout.write(JSON.stringify(out));
"""


def form_headlines(cases):
	node = shutil.which("node")
	if not node:
		raise unittest.SkipTest("node is not installed")
	result = subprocess.run(
		[node, "-e", _FORM_HEADLINE_JS],
		input=json.dumps({"path": os.path.join(APP_DIR, "public", "js", "travel_trip.js"), "cases": cases}),
		capture_output=True,
		text=True,
		encoding="utf-8",
		check=False,
		timeout=60,
	)
	if result.returncode:
		raise AssertionError(result.stderr)
	return json.loads(result.stdout)


# --------------------------------------------------------------------------- checklist


class TestBedEveryNight(unittest.TestCase):
	def test_a_room_covers_only_the_people_in_it(self):
		t = trip(accommodations=[stay("EMP-A", "2026-10-05", "2026-10-08")])
		gaps = checks(completeness.lodging_gaps(t), "lodging")
		self.assertEqual(len(gaps), 1)
		self.assertEqual(gaps[0]["employee"], "EMP-B")
		self.assertEqual(gaps[0]["nights"], ["2026-10-05", "2026-10-06", "2026-10-07"])

	def test_a_shared_room_counts_for_both(self):
		t = trip(
			accommodations=[
				stay("EMP-A", "2026-10-05", "2026-10-08", booking_group="g1"),
				stay("EMP-B", "2026-10-05", "2026-10-08", booking_group="g1"),
			]
		)
		self.assertEqual(completeness.lodging_gaps(t), [])

	def test_a_whole_crew_row_covers_everyone(self):
		t = trip(accommodations=[stay(None, "2026-10-05", "2026-10-08")])
		self.assertEqual(completeness.lodging_gaps(t), [])

	def test_checkout_day_is_not_a_night(self):
		t = trip(accommodations=[stay(None, "2026-10-05", "2026-10-07")])
		gaps = completeness.lodging_gaps(t)
		self.assertEqual([g["nights"] for g in gaps], [["2026-10-07"], ["2026-10-07"]])

	def test_a_late_arrival_is_not_flagged_before_they_arrive(self):
		t = trip(
			travelers=[traveler("EMP-A", from_date="2026-10-07")],
			accommodations=[stay("EMP-A", "2026-10-07", "2026-10-08")],
		)
		self.assertEqual(completeness.lodging_gaps(t), [])

	def test_a_one_day_trip_needs_no_bed(self):
		t = trip(start_date="2026-10-05", end_date="2026-10-05")
		self.assertEqual(completeness.lodging_gaps(t), [])

	def test_a_room_without_dates_is_flagged_on_its_own(self):
		t = trip(accommodations=[stay(None, None, None, name="R1")])
		kinds = [g["kind"] for g in completeness.lodging_gaps(t)]
		self.assertIn("dates", kinds)
		self.assertEqual(kinds.count("nights"), 2)


class TestTravelBothWays(unittest.TestCase):
	def test_missing_return_is_named(self):
		t = trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00"),
				flight("EMP-B", "Outbound", "2026-10-05 07:00:00"),
				flight("EMP-A", "Return", "2026-10-08 18:00:00"),
			]
		)
		gaps = completeness.travel_gaps(t)
		self.assertEqual([(g["employee"], g["kind"], g["step"]) for g in gaps], [("EMP-B", "Return", "back")])

	def test_a_blank_leg_is_read_from_the_date(self):
		t = trip(
			travelers=[traveler("EMP-A")],
			flights=[flight(None, None, "2026-10-05 07:00:00"), flight(None, None, "2026-10-08 18:00:00")],
		)
		self.assertEqual(completeness.travel_gaps(t), [])

	def test_a_company_truck_counts(self):
		t = trip(
			travelers=[traveler("EMP-A")],
			ground_transport=[
				row(traveler="EMP-A", leg="Outbound", transport_type="Company Fleet", pickup_datetime=None),
				row(traveler="EMP-A", leg="Return", transport_type="Company Fleet", pickup_datetime=None),
			],
		)
		self.assertEqual(completeness.travel_gaps(t), [])

	def test_getting_around_is_not_a_way_there(self):
		t = trip(
			travelers=[traveler("EMP-A")],
			ground_transport=[row(traveler="EMP-A", leg="During Trip", transport_type="Rental/Third Party")],
		)
		self.assertEqual(len(completeness.travel_gaps(t)), 2)


class TestLegFromItsPeoplesDates(unittest.TestCase):
	"""The first real trip on prod (TRIP-2026-00001, entered on the form before the page
	existed): four people, two of whom start a day late, and whole-crew flights with no leg.
	Reading legs off the TRIP's dates put the day-two flight — the late starters' way there —
	under "Getting around"."""

	def real_trip(self):
		return trip(
			start_date="2026-09-27",
			end_date="2026-10-02",
			travelers=[
				traveler("EMP-K", "K", "2026-09-27", "2026-10-02"),
				traveler("EMP-J", "J", "2026-09-27", "2026-10-02"),
				traveler("EMP-B", "B", "2026-09-28", "2026-09-28"),
				traveler("EMP-L", "L", "2026-09-28", "2026-09-29"),
			],
			flights=[
				flight(None, None, "2026-09-27 05:10:00", name="F1", airline="Delta"),
				flight(None, None, "2026-09-28 07:20:00", name="F2", airline="Southwest"),
			],
			ground_transport=[
				row(name="G1", traveler=None, leg=None, transport_type="Rental/Third Party", pickup_datetime=None,
					supplier="FOX", booking_reference=None, cost=0),
			],
		)

	def test_the_day_two_flight_is_a_way_there(self):
		t = self.real_trip()
		self.assertEqual(completeness.booking_leg("flights", [t.flights[1]], t), "Outbound")
		# And the checklist agrees: nobody lacks a way there.
		self.assertEqual({g["kind"] for g in completeness.travel_gaps(t)}, {"Return"})

	def test_an_undated_rental_is_getting_around(self):
		t = self.real_trip()
		self.assertEqual(completeness.booking_leg("ground_transport", t.ground_transport, t), "During Trip")

	def test_fix_links_point_at_the_step_the_page_shows_it_on(self):
		t = self.real_trip()
		t.flights[1].booking_reference = ""  # as on prod: no confirmation numbers yet
		steps = {g["label"]: g["step"] for g in completeness.confirmation_gaps(t)}
		self.assertEqual(steps["Southwest WN1"], "there")
		self.assertEqual(steps["FOX"], "around")

	def test_an_explicit_leg_always_wins(self):
		t = self.real_trip()
		t.flights[1].leg = "During Trip"
		self.assertEqual(completeness.booking_leg("flights", [t.flights[1]], t), "During Trip")

	def test_the_page_uses_the_same_rule(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		body = re.search(r"\n\tinfer_legs\(\) \{(.*?)\n\t\}\n", source, re.S).group(1)
		# Per-person windows, not the trip's dates alone; hired transport undated = around.
		self.assertIn("c.from_date || t.start_date", body)
		self.assertIn('"Rental/Third Party", "Taxi/Rideshare"', body)
		self.assertEqual(
			sorted(completeness.HIRED_TRANSPORT), ["Rental/Third Party", "Taxi/Rideshare"]
		)


class TestConfirmationAndCost(unittest.TestCase):
	def test_only_the_person_without_a_number_is_named(self):
		t = trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref="ABC"),
				flight("EMP-B", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref=""),
			]
		)
		gaps = completeness.confirmation_gaps(t)
		self.assertEqual(len(gaps), 1)
		self.assertEqual(gaps[0]["employee_names"], ["Bo"])
		self.assertEqual(gaps[0]["group"], "g1")
		self.assertEqual(gaps[0]["step"], "there")

	def test_unbooked_vehicles_are_exempt(self):
		for kind in ("Company Fleet", "Personal Vehicle"):
			t = trip(
				ground_transport=[
					row(name="G1", traveler="EMP-A", leg="Outbound", transport_type=kind, booking_reference=None, cost=0)
				]
			)
			self.assertEqual(completeness.confirmation_gaps(t), [], kind)
			self.assertEqual(completeness.cost_gaps(t), [], kind)

	def test_a_booking_with_no_cost_at_all_is_flagged_once(self):
		t = trip(
			accommodations=[
				stay("EMP-A", "2026-10-05", "2026-10-08", booking_group="g1", cost=0),
				stay("EMP-B", "2026-10-05", "2026-10-08", booking_group="g1", cost=0),
			]
		)
		gaps = completeness.cost_gaps(t)
		self.assertEqual(len(gaps), 1)
		self.assertEqual(gaps[0]["step"], "lodging")

	def test_a_cost_on_one_row_of_the_booking_is_enough(self):
		t = trip(
			accommodations=[
				stay("EMP-A", "2026-10-05", "2026-10-08", booking_group="g1", cost=150),
				stay("EMP-B", "2026-10-05", "2026-10-08", booking_group="g1", cost=0),
			]
		)
		self.assertEqual(completeness.cost_gaps(t), [])

	def test_find_gaps_runs_in_step_order(self):
		# Paperwork (trip files, 2026-09-26) is the fifth check and runs last.
		t = trip(
			accommodations=[
				stay(None, "2026-10-05", "2026-10-08", ref="", cost=0),
				stay(None, None, None, name="R9", booking_group="r9"),
			],
			flights=[flight("EMP-A", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref="ABC")],
		)
		every = ["travel", "lodging", "confirmation", "cost", "documents"]
		order = [g["check"] for g in completeness.find_gaps(t)]
		self.assertEqual(order, sorted(order, key=every.index))
		self.assertEqual(set(order), set(every))


# --------------------------------------------------------------------------- fan-out


def card(group, values, members, changed=None, origin=None):
	return {
		"group": group,
		"origin": origin if origin is not None else group,
		"values": values,
		"changed": changed or [],
		"members": members,
	}


class TestHelpers(unittest.TestCase):
	def test_split_even_adds_back_up(self):
		self.assertEqual(planner.split_even(100, 3), [33.34, 33.33, 33.33])
		self.assertAlmostEqual(sum(planner.split_even(1640.2, 4)), 1640.2)
		self.assertEqual(planner.split_even(0, 2), [0.0, 0.0])
		self.assertEqual(planner.split_even(50, 0), [])

	def test_group_ids(self):
		self.assertEqual(planner.normalize_group("a1b2c3d4e5f6"), "a1b2c3d4e5f6")
		for key in ("row:TF-0001", "new:3", "x' OR 1=1 --", "", None):
			fresh = planner.normalize_group(key)
			self.assertRegex(fresh, r"^[0-9a-f]{12}$")

	def test_plain_formats_time_values(self):
		from datetime import datetime, timedelta

		self.assertEqual(planner.plain(timedelta(hours=14, minutes=5)), "14:05:00")
		self.assertEqual(planner.plain(datetime(2026, 10, 5, 7, 30)), "2026-10-05 07:30:00")
		self.assertEqual(planner.plain(date(2026, 10, 5)), "2026-10-05")
		self.assertIsNone(planner.plain(""))


class TestMergeBookings(unittest.TestCase):
	def test_a_new_card_becomes_one_row_per_person(self):
		values = {"leg": "Outbound", "airline": "Southwest", "flight_number": "WN1", "cost": 300, "paid_by": "Company"}
		cards = [
			card(
				"g1",
				values,
				[{"traveler": "EMP-A", "ref": "AAA"}, {"traveler": "EMP-B", "ref": "BBB"}],
				changed=list(values),
				origin="new:1",
			)
		]
		rows, notes = planner.merge_bookings([], cards, "flights")
		self.assertEqual(notes, [])
		self.assertEqual([r["traveler"] for r in rows], ["EMP-A", "EMP-B"])
		self.assertEqual([r["booking_reference"] for r in rows], ["AAA", "BBB"])
		self.assertEqual([r["cost"] for r in rows], [150.0, 150.0])
		self.assertTrue(all(r["booking_group"] == "g1" and r["airline"] == "Southwest" for r in rows))

	def test_an_unchanged_field_is_not_copied_across_rows(self):
		a = row(name="F1", traveler="EMP-A", airline="Southwest", departure_time="x", booking_group="g1", cost=60)
		b = row(name="F2", traveler="EMP-B", airline="Delta", departure_time="x", booking_group="g1", cost=40)
		cards = [
			card(
				"g1",
				{"airline": "Southwest", "departure_time": "2026-10-05 09:00:00", "cost": 100},
				[{"name": "F1", "traveler": "EMP-A"}, {"name": "F2", "traveler": "EMP-B"}],
				changed=["departure_time"],
			)
		]
		planner.merge_bookings([a, b], cards, "flights")
		self.assertEqual(b.airline, "Delta")
		self.assertEqual((a.departure_time, b.departure_time), ("2026-10-05 09:00:00",) * 2)
		# Neither the total nor the people changed, so the 60/40 split typed on the form stays.
		self.assertEqual((a.cost, b.cost), (60, 40))

	def test_dropping_a_person_drops_their_row_and_resplits(self):
		a = row(name="F1", traveler="EMP-A", booking_group="g1", cost=60)
		b = row(name="F2", traveler="EMP-B", booking_group="g1", cost=40)
		cards = [card("g1", {"cost": 100}, [{"name": "F1", "traveler": "EMP-A"}])]
		rows, _notes = planner.merge_bookings([a, b], cards, "flights")
		self.assertEqual(rows, [a])
		self.assertEqual(a.cost, 100.0)

	def test_a_claimed_row_is_kept_and_its_money_untouched(self):
		claimed = row(
			name="F1",
			traveler="EMP-A",
			booking_group="g1",
			cost=80,
			paid_by="Employee",
			paid_by_traveler="EMP-A",
			expense_claim="HR-EXP-1",
		)
		other = row(name="F2", traveler="EMP-B", booking_group="g2", cost=10)
		cards = [
			card(
				"g1",
				{"cost": 500, "paid_by": "Company", "paid_by_traveler": None},
				[{"name": "F1", "traveler": "EMP-B"}],
				changed=["cost", "paid_by", "paid_by_traveler"],
			)
		]
		rows, _notes = planner.merge_bookings([claimed, other], cards, "flights")
		self.assertEqual((claimed.cost, claimed.paid_by, claimed.traveler), (80, "Employee", "EMP-A"))
		self.assertNotIn(other, rows)

		rows, notes = planner.merge_bookings([claimed], [], "flights")
		self.assertEqual(rows, [claimed])
		self.assertEqual(len(notes), 1)

	def test_a_whole_crew_row_stays_whole_crew(self):
		legacy = row(name="H1", traveler=None, hotel_lodging="Hilton", booking_confirmation="X", cost=300)
		cards = [card("row:H1", {"cost": 300}, [{"name": "H1", "traveler": "", "ref": "X"}])]
		rows, _notes = planner.merge_bookings([legacy], planner.prepare_cards(cards), "accommodations")
		self.assertEqual(rows, [legacy])
		self.assertIsNone(legacy.traveler)
		self.assertRegex(legacy.booking_group, r"^[0-9a-f]{12}$")
		self.assertEqual(legacy.cost, 300)

	def test_a_booking_with_nobody_on_it_is_refused(self):
		with self.assertRaises(planner.PlanError):
			planner.merge_bookings([], [card("g1", {}, [])], "flights")


class TestMergeMileageTravelersStops(unittest.TestCase):
	def _pv(self, group, driver, miles):
		c = card(
			group,
			{
				"transport_type": "Personal Vehicle",
				"pickup_datetime": "2026-10-05 06:00:00",
				"pickup_location": "Shop",
				"dropoff_location": "Site",
			},
			[{"traveler": driver}],
		)
		c["mileage"] = {"driver": driver, "distance": miles}
		return c

	def test_a_personal_drive_gets_one_mileage_row_for_the_driver(self):
		hand_typed = row(name="M0", booking_group=None, traveler="EMP-B", distance=5)
		rows, _notes = planner.merge_mileage([hand_typed], [self._pv("g1", "EMP-A", 120)], set())
		self.assertEqual(rows[0], hand_typed)
		new = rows[1]
		self.assertEqual(
			(new["traveler"], new["distance"], new["date"], new["booking_group"]),
			("EMP-A", 120.0, "2026-10-05", "g1"),
		)

	def test_removing_the_drive_removes_its_mileage(self):
		old = row(name="M1", booking_group="g1", traveler="EMP-A", distance=120, expense_claim=None)
		rows, _notes = planner.merge_mileage([old], [], {"g1"})
		self.assertEqual(rows, [])

	def test_claimed_mileage_survives(self):
		old = row(name="M1", booking_group="g1", traveler="EMP-A", distance=120, expense_claim="HR-EXP-1")
		rows, notes = planner.merge_mileage([old], [], {"g1"})
		self.assertEqual(rows, [old])
		self.assertEqual(len(notes), 1)

	def test_travelers_keep_their_rows(self):
		existing = row(name="T1", employee="EMP-A", is_trip_lead=1, per_diem_claimed=1)
		rows = planner.merge_travelers(
			[existing],
			[
				{"employee": "EMP-B", "is_trip_lead": 1},
				{"employee": "EMP-A", "is_trip_lead": 0},
				{"employee": "EMP-B"},
			],
		)
		self.assertEqual(len(rows), 2)
		self.assertIs(rows[1], existing)
		self.assertEqual(existing.per_diem_claimed, 1)
		self.assertEqual((rows[0]["is_trip_lead"], existing.is_trip_lead), (1, 0))

	def test_a_stop_that_made_a_lead_is_kept(self):
		made = row(name="S1", date="2026-10-06", outcome_name="CRM-LEAD-1", outcome_doctype="Lead")
		plain_stop = row(name="S2", date="2026-10-06", outcome_name=None)
		rows, notes = planner.merge_stops([made, plain_stop], [])
		self.assertEqual(rows, [made])
		self.assertEqual(len(notes), 1)


# --------------------------------------------------------------------------- beds, guests, fares


class TestTheKaptureTrip(unittest.TestCase):
	"""TRIP-2026-00001 as it stood on prod on 2026-09-25, and what the office said its checklist
	got wrong. Four people: two for the week; one out at 7:20 AM and home at 3:45 PM the same
	day, but down on the crew step for the whole trip; one for a single night, staying free in a
	colleague's upgraded room. Every flight home is the second half of a round-trip ticket with
	the fare on the way there, so the flights home have no cost.

	Before: the checklist wanted five nights of hotel for the day-tripper, a room for the
	one-nighter (and adding him to the room would have split its cost in half), and a cost on
	all four flights home."""

	def real_trip(self):
		return trip(
			start_date="2026-09-27",
			end_date="2026-10-02",
			travelers=[
				traveler("EMP-K", "K", "2026-09-27", "2026-10-02"),
				traveler("EMP-J", "J", "2026-09-27", "2026-10-02"),
				traveler("EMP-B", "B", "2026-09-27", "2026-10-02"),
				traveler("EMP-L", "L", "2026-09-28", "2026-09-29"),
			],
			flights=[
				flight(
					"EMP-K", "Outbound", "2026-09-27 17:10:00", booking_group="k1", ref="KKK111", cost=351.8
				),
				flight(
					"EMP-J", "Outbound", "2026-09-27 17:10:00", booking_group="j1", ref="JJJ222", cost=326.8
				),
				flight(
					"EMP-B", "Outbound", "2026-09-28 07:20:00", booking_group="b1", ref="BBB333", cost=261.81
				),
				flight(
					"EMP-L", "Outbound", "2026-09-28 07:20:00", booking_group="l1", ref="LLL444", cost=732.8
				),
				flight("EMP-B", "Return", "2026-09-28 15:45:00", booking_group="b2", ref="BBB333", cost=0),
				flight("EMP-L", "Return", "2026-09-29 07:30:00", booking_group="l2", ref="LLL444", cost=0),
				flight("EMP-K", "Return", "2026-10-02 13:36:00", booking_group="k2", ref="KKK111", cost=0),
				flight("EMP-J", "Return", "2026-10-02 13:36:00", booking_group="j2", ref="JJJ222", cost=0),
			],
			accommodations=[
				stay(
					"EMP-J",
					"2026-09-27",
					"2026-10-02",
					name="R1",
					booking_group="jroom",
					ref="H-1001",
					cost=942.88,
				),
				stay(
					"EMP-K",
					"2026-09-27",
					"2026-10-02",
					name="R2",
					booking_group="kroom",
					ref="H-1001",
					cost=942.88,
				),
			],
		)

	def test_the_day_tripper_needs_no_bed(self):
		t = self.real_trip()
		blake = t.travelers[2]
		start, end = completeness.stay_window(t, blake)
		self.assertEqual((start, end), (date(2026, 9, 28), date(2026, 9, 28)))
		gaps = checks(completeness.lodging_gaps(t), "lodging")
		self.assertEqual([(g["employee"], g["nights"]) for g in gaps], [("EMP-L", ["2026-09-28"])])

	def test_the_flights_home_need_no_cost(self):
		self.assertEqual(completeness.cost_gaps(self.real_trip()), [])

	def with_the_guest(self):
		"""The trip once the one-nighter is ticked into his colleague's room as a guest: the
		rows ``merge_bookings`` writes, with ``fit_guest_stays`` run."""
		t = self.real_trip()
		cards = [
			card(
				"jroom",
				{
					"hotel_lodging": "The Guild Hotel",
					"check_in_date": "2026-09-27",
					"check_out_date": "2026-10-02",
					"cost": 942.88,
				},
				[
					{"name": "R1", "traveler": "EMP-J", "ref": "H-1001"},
					{"traveler": "EMP-L", "ref": "H-1001", "guest": 1},
				],
			),
			card("kroom", {"cost": 942.88}, [{"name": "R2", "traveler": "EMP-K", "ref": "H-1001"}]),
		]
		rows, notes = planner.merge_bookings(t.accommodations, cards, "accommodations")
		self.assertEqual(notes, [])
		t.accommodations = rows
		planner.fit_guest_stays(t)
		return t

	def test_the_guest_fills_the_last_gap_and_pays_nothing(self):
		t = self.with_the_guest()
		jett, liam, kurt = t.accommodations
		self.assertEqual((jett.cost, liam["cost"], kurt.cost), (942.88, 0.0, 942.88))
		self.assertEqual(liam["guest"], 1)
		# His own night, so his itinerary does not have him checking in before he flies out.
		self.assertEqual((liam["check_in_date"], liam["check_out_date"]), ("2026-09-28", "2026-09-29"))
		self.assertEqual((jett.check_in_date, jett.check_out_date), ("2026-09-27", "2026-10-02"))
		# Changed on purpose twice with trip files (was: find_gaps == []). The checklist gained a
		# fifth check, paperwork, and this trip has every confirmation number and no files, so
		# each booking asks for its own: eight flights (one person each) and two rooms. Then the operations manager
		# made paperwork a separate, quieter tally: the checklist still COUNTS nothing on this
		# trip, as it did after 1.544.0, and the ten are counted apart, as files.
		gaps = completeness.find_gaps(t)
		self.assertEqual(completeness.counted_gaps(gaps), [])
		paperwork = completeness.paperwork_gaps(gaps)
		self.assertEqual(len(paperwork), 10)
		self.assertEqual(
			sorted(g["group"] for g in paperwork),
			sorted(["k1", "j1", "b1", "l1", "b2", "l2", "k2", "j2", "jroom", "kroom"]),
		)
		self.assertEqual(completeness.files_not_attached(gaps), 10)
		# Still data: every consumer gets them, told apart by their check.
		self.assertEqual(len(gaps), 10)
		self.assertTrue(all(completeness.is_paperwork(g) for g in gaps))

	def test_the_forms_headline_reads_all_set_with_a_quiet_files_line(self):
		# travel_trip.js, run: nothing counted is missing, so the headline is green and says so;
		# the ten are one muted line under it, linked to the Files step. Before the quieter
		# tally it read "Trip checklist: 10 missing paperwork" in orange.
		(shown,) = form_headlines([completeness.find_gaps(self.with_the_guest())])
		self.assertEqual(len(shown), 1)
		html, color = shown[0]["html"], shown[0]["color"]
		self.assertEqual(color, "green")
		self.assertTrue(html.startswith("Trip checklist: nothing missing."), html)
		self.assertIn("10 files not attached yet", html)
		self.assertIn('href="/desk/plan-a-trip?trip=TRIP-2026-00001&step=files"', html)
		self.assertIn('class="small text-muted"', html)
		self.assertNotIn("paperwork", html.lower())


class TestStayWindow(unittest.TestCase):
	def test_travel_only_narrows_the_dates(self):
		t = trip(
			travelers=[traveler("EMP-A", from_date="2026-10-06", to_date="2026-10-07")],
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00"),
				flight("EMP-A", "Return", "2026-10-08 18:00:00"),
			],
		)
		self.assertEqual(completeness.stay_window(t, t.travelers[0]), (date(2026, 10, 6), date(2026, 10, 7)))

	def test_a_late_flight_and_an_early_one_home(self):
		t = trip(
			travelers=[traveler("EMP-A")],
			flights=[
				flight("EMP-A", "Outbound", "2026-10-06 07:00:00"),
				flight("EMP-A", "Return", "2026-10-07 18:00:00"),
			],
		)
		self.assertEqual(completeness.stay_window(t, t.travelers[0]), (date(2026, 10, 6), date(2026, 10, 7)))
		self.assertEqual(checks(completeness.lodging_gaps(t), "lodging")[0]["nights"], ["2026-10-06"])

	def test_the_earliest_leg_counts_and_other_peoples_travel_does_not(self):
		t = trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-06 07:00:00"),
				flight("EMP-A", "Outbound", "2026-10-07 07:00:00"),  # a connection
				flight("EMP-B", "Return", "2026-10-05 18:00:00"),  # somebody else's
			],
		)
		self.assertEqual(completeness.stay_window(t, t.travelers[0]), (date(2026, 10, 6), date(2026, 10, 8)))

	def test_undated_or_getting_around_travel_changes_nothing(self):
		t = trip(
			ground_transport=[
				row(traveler=None, leg="Outbound", transport_type="Company Fleet", pickup_datetime=None),
				row(
					traveler=None,
					leg="During Trip",
					transport_type="Rental/Third Party",
					pickup_datetime="2026-10-06 09:00:00",
				),
			],
		)
		self.assertEqual(completeness.stay_window(t, t.travelers[0]), (date(2026, 10, 5), date(2026, 10, 8)))

	def test_the_page_uses_the_same_rule(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		body = re.search(r"\n\tstay_window\(traveler\) \{(.*?)\n\t\}\n", source, re.S).group(1)
		self.assertIn('["flights", "ground_transport"]', body)
		self.assertIn("first.Outbound > from", body)
		self.assertIn("first.Return < to", body)
		draw = re.search(r"\n\tdraw_nights\(\$matrix\) \{(.*?)\n\t\}\n", source, re.S).group(1)
		self.assertIn("this.stay_window(traveler)", draw)


class TestRoundTripFares(unittest.TestCase):
	def test_a_flight_home_on_the_same_ticket_needs_no_cost(self):
		t = trip(
			flights=[
				flight(
					"EMP-A", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref="ABC123", cost=400
				),
				flight("EMP-A", "Return", "2026-10-08 18:00:00", booking_group="g2", ref=" abc123 ", cost=0),
			]
		)
		self.assertEqual(completeness.cost_gaps(t), [])

	def test_a_separate_one_way_ticket_still_needs_its_cost(self):
		t = trip(
			flights=[
				flight(
					"EMP-A", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref="ABC123", cost=400
				),
				flight("EMP-A", "Return", "2026-10-08 18:00:00", booking_group="g2", ref="XYZ789", cost=0),
			]
		)
		self.assertEqual([g["group"] for g in completeness.cost_gaps(t)], ["g2"])

	def test_no_fare_anywhere_flags_both_halves(self):
		t = trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref="ABC123", cost=0),
				flight("EMP-A", "Return", "2026-10-08 18:00:00", booking_group="g2", ref="ABC123", cost=0),
			]
		)
		self.assertEqual([g["group"] for g in completeness.cost_gaps(t)], ["g1", "g2"])

	def test_everyone_on_the_flight_needs_a_paid_ticket(self):
		t = trip(
			flights=[
				flight(
					"EMP-A", "Outbound", "2026-10-05 07:00:00", booking_group="g1", ref="ABC123", cost=400
				),
				flight("EMP-A", "Return", "2026-10-08 18:00:00", booking_group="g2", ref="ABC123", cost=0),
				flight("EMP-B", "Return", "2026-10-08 18:00:00", booking_group="g2", ref="", cost=0),
			]
		)
		self.assertEqual([g["group"] for g in completeness.cost_gaps(t)], ["g2"])

	def test_rooms_sharing_a_confirmation_still_each_need_a_cost(self):
		# Only flights: two rooms on one hotel confirmation are still two charges.
		t = trip(
			accommodations=[
				stay("EMP-A", "2026-10-05", "2026-10-08", booking_group="r1", ref="H1", cost=500),
				stay("EMP-B", "2026-10-05", "2026-10-08", booking_group="r2", ref="H1", cost=0),
			]
		)
		self.assertEqual([g["group"] for g in completeness.cost_gaps(t)], ["r2"])

	def test_the_page_uses_the_same_rule_and_copies_the_confirmation_home(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		body = re.search(r"\n\tfare_card\(card\) \{(.*?)\n\t\}\n", source, re.S).group(1)
		self.assertIn('card.table !== "flights" || flt(card.values.cost)', body)
		self.assertIn("refs.some((ref) => !ref)", body)
		self.assertIn("toUpperCase()", body)
		copy = re.search(r"\n\tcopy_reversed\(\) \{(.*?)\n\t\}\n", source, re.S).group(1)
		self.assertIn("member.ref = source ? source.ref", copy)


class TestRoomGuests(unittest.TestCase):
	def test_a_guest_pays_no_share_and_sorts_after_the_room(self):
		cards = [
			card(
				"g1",
				{"hotel_lodging": "Hilton", "cost": 300},
				[{"traveler": "EMP-B", "guest": 1}, {"traveler": "EMP-A"}, {"traveler": "EMP-C"}],
				changed=["hotel_lodging", "cost"],
				origin="new:1",
			)
		]
		rows, _notes = planner.merge_bookings([], cards, "accommodations")
		self.assertEqual(
			[(r["traveler"], r["guest"], r["cost"]) for r in rows],
			[
				("EMP-A", 0, 150.0),
				("EMP-C", 0, 150.0),
				("EMP-B", 1, 0.0),
			],
		)

	def test_making_someone_a_guest_resplits_without_a_cost_edit(self):
		a = row(name="H1", traveler="EMP-A", booking_group="g1", cost=150, guest=0)
		b = row(name="H2", traveler="EMP-B", booking_group="g1", cost=150, guest=0)
		cards = [
			card(
				"g1",
				{"cost": 300},
				[{"name": "H1", "traveler": "EMP-A"}, {"name": "H2", "traveler": "EMP-B", "guest": 1}],
			)
		]
		planner.merge_bookings([a, b], cards, "accommodations")
		self.assertEqual((a.cost, b.cost, b.guest), (300.0, 0.0, 1))

	def test_a_room_of_guests_only_splits_as_usual(self):
		cards = [
			card(
				"g1",
				{"cost": 200},
				[{"traveler": "EMP-A", "guest": 1}, {"traveler": "EMP-B", "guest": 1}],
				origin="new:1",
			)
		]
		rows, _notes = planner.merge_bookings([], cards, "accommodations")
		self.assertEqual([r["cost"] for r in rows], [100.0, 100.0])

	def test_only_rooms_have_guests(self):
		cards = [card("g1", {"cost": 200}, [{"traveler": "EMP-A", "guest": 1}], origin="new:1")]
		rows, _notes = planner.merge_bookings([], cards, "flights")
		self.assertNotIn("guest", rows[0])
		self.assertEqual(rows[0]["cost"], 200.0)

	def test_a_guest_outside_the_room_keeps_the_rooms_dates(self):
		t = trip(
			travelers=[traveler("EMP-A"), traveler("EMP-B", from_date="2026-10-08", to_date="2026-10-08")],
			accommodations=[
				stay("EMP-A", "2026-10-05", "2026-10-07", booking_group="g1"),
				stay("EMP-B", "2026-10-05", "2026-10-07", booking_group="g1", guest=1),
			],
		)
		planner.fit_guest_stays(t)
		guest = t.accommodations[1]
		self.assertEqual((guest.check_in_date, guest.check_out_date), ("2026-10-05", "2026-10-07"))

	def test_the_card_reads_the_rooms_dates_not_the_guests(self):
		doc = FakeDoc(
			travelers=[],
			accommodations=[
				stay("EMP-B", "2026-10-06", "2026-10-07", name="H2", booking_group="g1", guest=1, cost=0),
				stay("EMP-A", "2026-10-05", "2026-10-08", name="H1", booking_group="g1", guest=0, cost=300),
			],
		)
		(room,) = planner._cards(doc, "accommodations", {})
		self.assertEqual(
			(room["values"]["check_in_date"], room["values"]["check_out_date"]), ("2026-10-05", "2026-10-08")
		)
		self.assertEqual([m["guest"] for m in room["members"]], [1, 0])

	def test_the_cards_address_line_never_fails_the_page(self):
		"""The room card shows its street address (``_room_address``: the row holds the Address
		record's name, resolved through ``api.travel._address_text``, which
		``tests/test_travel_views.py`` runs against a site). Resolving it must never cost the page
		its trip: with ``api.travel`` unimportable the value shows as stored, and a room with no
		address shows nothing."""
		with mock.patch.dict(sys.modules, {"erpnext_enhancements.api.travel": None}):
			stored = planner._room_address(" Harborview Suites-Billing ", {})
			self.assertEqual(stored, "Harborview Suites-Billing")
			self.assertEqual(planner._room_address(None, {}), "")
			doc = FakeDoc(
				travelers=[],
				accommodations=[stay("EMP-A", "2026-10-05", "2026-10-08", name="H1", address="12 Typed Rd")],
			)
			(room,) = planner._cards(doc, "accommodations", {}, {})
		self.assertEqual(room["address"], "12 Typed Rd")
		bare = FakeDoc(accommodations=[stay("EMP-A", "2026-10-05", "2026-10-08")])
		self.assertEqual(planner._cards(bare, "accommodations", {})[0]["address"], "")

	def test_the_page_sends_the_guest_flag_and_the_field_exists(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		payload = re.search(r"\n\tpayload\(\) \{(.*?)\n\t\}\n", source, re.S).group(1)
		self.assertIn('table === "accommodations" ? { guest: m.guest ? 1 : 0 } : {}', payload)
		meta = _load_json(TRAVEL_DIR, "doctype", "trip_accommodation", "trip_accommodation.json")
		fields = {f["fieldname"]: f for f in meta["fields"]}
		self.assertEqual((fields["guest"]["fieldtype"], fields["guest"]["default"]), ("Check", "0"))
		self.assertIn("guest", meta["field_order"])
		# Child doctype JSON is age-gated on migrate: the new field needs a newer stamp.
		self.assertGreater(meta["modified"], "2026-09-23 15:00:00.000000")


class TestFreight(unittest.TestCase):
	def test_a_shipment_is_one_row_and_writes_only_its_fields(self):
		rows, notes = planner.merge_freight(
			[],
			[
				{
					"name": None,
					"carrier": "Old Dominion",
					"tracking_number": "PRO 123",
					"delivery_from": "2026-10-06 08:00:00",
					"delivery_to": "2026-10-06 12:00:00",
					"cost": "310.5",
					"expense_claim": "HR-EXP-SNEAKY",
				}
			],
		)
		self.assertEqual(notes, [])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["cost"], 310.5)
		self.assertEqual(rows[0]["delivery_to"], "2026-10-06 12:00:00")
		self.assertNotIn("expense_claim", rows[0])

	def test_a_claimed_shipment_keeps_its_money_and_survives(self):
		claimed = row(name="FR1", carrier="ODFL", cost=300, paid_by="Employee", expense_claim="HR-EXP-1")
		planner.merge_freight([claimed], [{"name": "FR1", "carrier": "ODFL", "cost": 999, "paid_by": "Company"}])
		self.assertEqual((claimed.cost, claimed.paid_by), (300, "Employee"))
		rows, notes = planner.merge_freight([claimed], [])
		self.assertEqual((rows, len(notes)), ([claimed], 1))

	def test_freight_gaps_ask_for_a_tracking_number_and_a_cost(self):
		t = trip(freight=[row(name="FR1", carrier="ODFL", tracking_number="", cost=0, traveler="EMP-A")])
		confirmation = completeness.confirmation_gaps(t)
		self.assertEqual([(g["table"], g["step"], g["group"]) for g in confirmation], [("freight", "freight", "row:FR1")])
		# The receiver is not whose number is missing.
		self.assertEqual(confirmation[0]["employee_names"], [])
		self.assertEqual([g["step"] for g in completeness.cost_gaps(t)], ["freight"])

	def test_freight_never_counts_as_a_way_there(self):
		t = trip(travelers=[traveler("EMP-A")], freight=[row(name="FR1", traveler="EMP-A", carrier="ODFL")])
		self.assertEqual(len(completeness.travel_gaps(t)), 2)

	def test_every_shipment_gets_an_id_of_its_own_and_keeps_it(self):
		# A file (a bill of lading) belongs to a shipment by its booking_group, so a shipment
		# needs one that does not change: minted once, then kept whatever the page sends.
		legacy = row(name="FR1", carrier="ODFL", booking_group=None, cost=0)
		saved = row(name="FR2", carrier="Estes", booking_group="keepme123456", cost=0)
		group_map = {}
		rows, _notes = planner.merge_freight(
			[legacy, saved],
			[
				{"name": "FR1", "carrier": "ODFL", "booking_group": ""},
				{"name": "FR2", "carrier": "Estes", "booking_group": "otherid99999"},
				{"name": None, "carrier": "Saia", "booking_group": "new:3"},
				{"name": None, "carrier": "XPO", "booking_group": "safeid777777"},
			],
			group_map,
		)
		minted_legacy, kept, minted_new, safe = (planner._get(r, "booking_group") for r in rows)
		self.assertRegex(minted_legacy, r"^[0-9a-f]{12}$")
		self.assertEqual(kept, "keepme123456")
		self.assertRegex(minted_new, r"^[0-9a-f]{12}$")
		self.assertEqual(safe, "safeid777777")
		self.assertEqual(
			group_map,
			{
				"row:FR1": minted_legacy,
				"otherid99999": "keepme123456",
				"new:3": minted_new,
				"safeid777777": "safeid777777",
			},
		)
		# ...and the next save keeps what this one stored.
		again, _notes = planner.merge_freight(rows, [{"name": "FR1", "carrier": "ODFL", "booking_group": ""}])
		self.assertEqual(legacy.booking_group, minted_legacy)
		self.assertEqual(again, [legacy])

	def test_two_shipments_never_share_an_id(self):
		rows, _notes = planner.merge_freight(
			[],
			[
				{"name": None, "carrier": "ODFL", "booking_group": "same00000001"},
				{"name": None, "carrier": "ODFL", "booking_group": "same00000001"},
			],
		)
		self.assertEqual(rows[0]["booking_group"], "same00000001")
		self.assertNotEqual(rows[1]["booking_group"], "same00000001")
		# A new one sent first with a saved shipment's id does not take it from that shipment.
		saved = row(name="FR1", carrier="ODFL", booking_group="saved0000001", cost=0)
		rows, _notes = planner.merge_freight(
			[saved],
			[
				{"name": None, "carrier": "Estes", "booking_group": "saved0000001"},
				{"name": "FR1", "carrier": "ODFL", "booking_group": "saved0000001"},
			],
		)
		self.assertNotEqual(rows[0]["booking_group"], "saved0000001")
		self.assertEqual(saved.booking_group, "saved0000001")

	def test_the_checklist_keys_a_shipment_by_its_id(self):
		t = trip(freight=[row(name="FR1", carrier="ODFL", tracking_number="", cost=0, booking_group="s1s1s1")])
		self.assertEqual([g["group"] for g in completeness.confirmation_gaps(t)], ["s1s1s1"])

	def test_a_shipment_duplicated_on_the_form_does_not_take_the_originals_files(self):
		# The form's grid Duplicate copies the hidden booking_group too (v16 duplicate_row
		# ignores no_copy): two shipments arrive under one id. The page sends both with it. The
		# copy is given a new id, and the original's bill of lading must stay on the original —
		# the last write to group_map used to win, and it moved to the copy.
		doc = files_trip(
			freight=[
				row(name="FR1", carrier="ODFL", tracking_number="PRO1", booking_group="aaaaaaaaaaaa", traveler=None, cost=500),
				row(name="FR2", carrier="ODFL", tracking_number="PRO2", booking_group="aaaaaaaaaaaa", traveler=None, cost=0),
			],
			documents=[doc_row("D1", "Bill of lading", "/f/bol1.pdf", "aaaaaaaaaaaa", title="BOL 1")],
		)
		plan = {
			"freight": [
				{"name": "FR1", "carrier": "ODFL", "tracking_number": "PRO1", "booking_group": "aaaaaaaaaaaa"},
				{"name": "FR2", "carrier": "ODFL", "tracking_number": "PRO2", "booking_group": "aaaaaaaaaaaa"},
			],
			"documents": [
				{"name": "D1", "title": "BOL 1", "kind": "Bill of lading", "file": "/f/bol1.pdf", "booking_group": "aaaaaaaaaaaa"}
			],
		}
		notes = planner.apply_plan(doc, plan)
		self.assertEqual(notes, [])
		original, copy = doc.freight
		self.assertEqual(original.booking_group, "aaaaaaaaaaaa")
		self.assertRegex(copy.booking_group, r"^[0-9a-f]{12}$")
		self.assertNotEqual(copy.booking_group, "aaaaaaaaaaaa")
		self.assertEqual([(d.booking_group, d.booking_label) for d in doc.documents], [("aaaaaaaaaaaa", "ODFL PRO1")])
		# A key a shipment kept as its id stays its own, whichever order they are sent in.
		group_map = {}
		planner.merge_freight(
			[row(name="FR1", carrier="ODFL", booking_group="saved0000001", cost=0)],
			[
				{"name": None, "carrier": "Estes", "booking_group": "saved0000001"},
				{"name": "FR1", "carrier": "ODFL", "booking_group": "saved0000001"},
			],
			group_map,
		)
		self.assertEqual(group_map, {"saved0000001": "saved0000001"})

	def test_the_controller_clears_a_copied_shipments_id(self):
		# What the controller runs on every save (TravelTrip._validate_trip_files): the later of
		# two shipments sharing an id gives it up, and reads as its own row until the page
		# gives it one. Bookings are not touched: sharing an id is how a flight holds four.
		first = row(name="FR1", booking_group="aaaaaaaaaaaa")
		copy = row(name="FR2", booking_group="aaaaaaaaaaaa")
		alone = row(name="FR3", booking_group=None)
		other = row(name="FR4", booking_group="bbbbbbbbbbbb")
		third = row(name="FR5", booking_group="aaaaaaaaaaaa")
		self.assertEqual(completeness.repeated_freight_groups([first, copy, alone, other, third]), [copy, third])
		self.assertEqual(completeness.repeated_freight_groups(None), [])
		# Read through the checklist, the copy stands alone once cleared.
		copy.booking_group = None
		self.assertEqual([completeness.group_key(r) for r in (first, copy)], ["aaaaaaaaaaaa", "row:FR2"])


# --------------------------------------------------------------------------- trip files


def doc_row(name, kind, url, booking_group=None, traveler=None, **kwargs):
	return row(
		name=name, kind=kind, file=url, booking_group=booking_group, traveler=traveler, **kwargs
	)


class FakeTrip(types.SimpleNamespace):
	"""Enough of a Travel Trip for apply_plan: tables that turn dict rows into objects, the way
	``Document.append`` makes a child row of them."""

	def get(self, key, default=None):
		return getattr(self, key, default)

	def is_new(self):
		return not self.name

	def set(self, key, value):
		setattr(self, key, list(value))

	def append(self, key, value):
		if isinstance(value, dict):
			value = row(**value)
		getattr(self, key).append(value)
		return value


def files_trip(**kwargs):
	base = dict(
		name="TRIP-1",
		company="SF",
		status="Planning",
		start_date="2026-10-05",
		end_date="2026-10-08",
		travelers=[traveler("EMP-A", "Ann"), traveler("EMP-B", "Bo")],
		flights=[],
		accommodations=[],
		ground_transport=[],
		mileage=[],
		freight=[],
		other_costs=[],
		itinerary=[],
		documents=[],
	)
	base.update(kwargs)
	return FakeTrip(**base)


def attached(*urls, public=()):
	"""A stand-in for the File check (``planner._file_on_trip``): these URLs are attached to
	the trip as private files, ``public`` ones as public files, and nothing else is (None)."""
	return lambda url: True if url in urls else (False if url in public else None)


class TestDocuments(unittest.TestCase):
	"""Trip files: a boarding pass, a hotel confirmation, a bill of lading, or a file for the
	whole trip, one Trip Document row each (``planner.merge_documents``). What must not
	happen: a file for someone not on the trip, a file pointed at a booking that is not there,
	a URL that is not this trip's upload, a receipt shown to the crew, or a file left pointing
	at the page's temporary key for a booking."""

	CREW = {"EMP-A", "EMP-B"}

	def flight_trip(self, **kwargs):
		return files_trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00", name="F1", booking_group="g1flight", ref="A1"),
				flight("EMP-B", "Outbound", "2026-10-05 07:00:00", name="F2", booking_group="g1flight", ref="B1"),
			],
			**kwargs,
		)

	def merge(self, doc, documents, group_map=None, check=None):
		return planner.merge_documents(
			doc, documents, group_map or {}, self.CREW, file_check=check or attached(*[d["file"] for d in documents])
		)

	def test_add_update_and_drop_by_name(self):
		old = doc_row("D1", "Other", "/private/files/old.pdf", title="Old")
		gone = doc_row("D2", "Site map", "/private/files/map.png", title="Map")
		doc = self.flight_trip(documents=[old, gone])
		rows, notes = self.merge(
			doc,
			[
				{"name": "D1", "title": "Job packet", "kind": "Job packet", "file": "/private/files/old.pdf"},
				{"name": None, "title": "", "kind": "Boarding pass", "file": "/private/files/pass.png",
					"traveler": "EMP-B", "booking_group": "g1flight"},
			],
		)
		self.assertEqual(notes, [])
		self.assertIs(rows[0], old)
		self.assertEqual((old.title, old.kind), ("Job packet", "Job packet"))
		self.assertNotIn(gone, rows)  # dropped from the table; its File is left alone
		new = rows[1]
		self.assertEqual(new["title"], "pass.png")  # blank title: the file's name
		self.assertEqual((new["traveler"], new["booking_group"]), ("EMP-B", "g1flight"))
		self.assertEqual(new["booking_label"], "Southwest WN1")

	def test_for_everyone_or_for_one_person(self):
		rows, _notes = self.merge(
			self.flight_trip(),
			[
				{"kind": "Booking confirmation", "file": "/f/conf.pdf", "traveler": "", "booking_group": "g1flight"},
				{"kind": "Boarding pass", "file": "/f/ann.png", "traveler": "EMP-A", "booking_group": "g1flight"},
				{"kind": "Site map", "file": "/f/map.png", "traveler": None, "booking_group": ""},
			],
		)
		self.assertEqual([r["traveler"] for r in rows], [None, "EMP-A", None])
		# A file for the whole trip belongs to no booking and is named after none.
		self.assertEqual((rows[2]["booking_group"], rows[2]["booking_label"]), (None, None))

	def test_someone_not_on_the_trip_is_refused(self):
		# Named with its file: the refusal stops the whole save, so it must say which file.
		with self.assertRaises(planner.PlanError) as refused:
			self.merge(self.flight_trip(), [{"kind": "Other", "file": "/f/x.pdf", "traveler": "EMP-Z"}])
		self.assertEqual(str(refused.exception), "x.pdf: EMP-Z is not on this trip.")
		# ...and so is an existing file the page re-pins to them.
		kept = doc_row("D1", "Other", "/f/x.pdf", traveler="EMP-A", title="Packet")
		with self.assertRaises(planner.PlanError) as refused:
			self.merge(
				self.flight_trip(documents=[kept]),
				[{"name": "D1", "title": "Packet", "kind": "Other", "file": "/f/x.pdf", "traveler": "EMP-Z"}],
			)
		self.assertEqual(str(refused.exception), "Packet: EMP-Z is not on this trip.")

	def test_a_file_left_pinned_to_someone_taken_off_the_crew_on_the_form_comes_off_not_refused(self):
		# Bo was removed on the form's Travelers table, which checks nothing on the Documents
		# tab, and the page sends every file on every save. Refusing his boarding pass refused
		# every save of the trip, each step change included, naming only an employee id.
		stale = doc_row("D1", "Boarding pass", "/f/bo.png", "g1flight", "EMP-C", title="Bo's pass", traveler_name="Bo")
		other = doc_row("D2", "Site map", "/f/map.png", title="Map")
		doc = self.flight_trip(documents=[stale, other])
		rows, notes = self.merge(
			doc,
			[
				{"name": "D1", "title": "Bo's pass", "kind": "Boarding pass", "file": "/f/bo.png", "traveler": "EMP-C", "booking_group": "g1flight"},
				{"name": "D2", "title": "Map", "kind": "Site map", "file": "/f/map.png"},
			],
			check=attached(),
		)
		self.assertEqual(rows, [other])
		self.assertEqual(
			notes,
			["Bo's pass was only for Bo, who is no longer on the trip, so it is off the trip's files. It is still attached to the trip on the full form."],
		)

	def test_a_kind_that_is_not_an_option_is_refused_and_a_blank_one_is_other(self):
		with self.assertRaises(planner.PlanError):
			self.merge(self.flight_trip(), [{"kind": "Receipt", "file": "/f/x.pdf"}])
		rows, _notes = self.merge(self.flight_trip(), [{"kind": "", "file": "/f/x.pdf"}])
		self.assertEqual(rows[0]["kind"], "Other")

	def test_a_row_with_no_file_is_refused(self):
		with self.assertRaises(planner.PlanError):
			self.merge(self.flight_trip(), [{"kind": "Other", "file": " "}])

	def test_a_file_not_attached_to_this_trip_is_refused(self):
		with self.assertRaises(planner.PlanError) as refused:
			self.merge(self.flight_trip(), [{"kind": "Other", "file": "/private/files/hr.pdf"}], check=attached())
		self.assertEqual(str(refused.exception), "That file is not attached to this trip.")

	def test_a_public_file_is_refused_with_its_own_reason(self):
		# frappe's uploader offers "Set all public" unless told not to, and a public File is
		# served to anyone at /files/<the name it was uploaded with>: a boarding pass there is a
		# name and a PNR one guess away. Not "not attached": it is, and that would mislead.
		with self.assertRaises(planner.PlanError) as refused:
			self.merge(
				self.flight_trip(),
				[{"kind": "Boarding pass", "file": "/files/pass.png", "booking_group": "g1flight"}],
				check=attached(public=("/files/pass.png",)),
			)
		self.assertEqual(
			str(refused.exception),
			"pass.png is public: anyone with the link can open it, without signing in. Upload it again as private.",
		)

	def test_the_file_is_checked_only_when_it_is_new_or_changed(self):
		# A File deleted since it was put on the row must not make the trip unsaveable.
		kept = doc_row("D1", "Other", "/private/files/deleted-since.pdf")
		rows, _notes = self.merge(
			self.flight_trip(documents=[kept]),
			[{"name": "D1", "kind": "Other", "file": "/private/files/deleted-since.pdf"}],
			check=attached(),
		)
		self.assertEqual(rows, [kept])
		with self.assertRaises(planner.PlanError):
			self.merge(
				self.flight_trip(documents=[doc_row("D1", "Other", "/private/files/a.pdf")]),
				[{"name": "D1", "kind": "Other", "file": "/private/files/elsewhere.pdf"}],
				check=attached(),
			)

	def test_the_real_check_asks_for_a_file_attached_to_this_trip_and_whether_it_is_private(self):
		calls = []
		found = {}

		def get_all(doctype, filters=None, pluck=None, **kwargs):
			calls.append((doctype, filters, pluck, kwargs))
			return found.get(filters["file_url"], [])

		with mock.patch.object(planner, "frappe", types.SimpleNamespace(get_all=get_all)):
			check = planner._file_on_trip("TRIP-1")
			found.update({"/private/files/pass.png": [1], "/files/pass.png": [0], "/private/files/twice.png": [1, 0]})
			self.assertIs(check("/private/files/pass.png"), True)
			self.assertIs(check("/files/pass.png"), False)
			self.assertIs(check("/private/files/twice.png"), False, "one public copy is a public file")
			self.assertIsNone(check("/private/files/elsewhere.png"))
		self.assertEqual(
			calls[0],
			(
				"File",
				{
					"file_url": "/private/files/pass.png",
					"attached_to_doctype": "Travel Trip",
					"attached_to_name": "TRIP-1",
				},
				"is_private",
				{},
			),
		)

	def test_a_receipt_cannot_become_a_trip_file(self):
		# A receipt is money: it stays on its cost row, which the views never show.
		doc = self.flight_trip(
			other_costs=[row(name="X1", cost=40, attachment="/private/files/parking-receipt.pdf")]
		)
		doc.flights[0].attachment = "/private/files/fare-receipt.pdf"
		for url in ("/private/files/parking-receipt.pdf", "/private/files/fare-receipt.pdf"):
			with self.assertRaises(planner.PlanError):
				self.merge(doc, [{"kind": "Booking confirmation", "file": url, "booking_group": "g1flight"}])

	def test_a_file_that_became_a_receipt_since_is_never_sent_and_comes_off_with_a_note(self):
		# Paperwork first, then the same PDF as the flight's Receipt: frappe reuses the URL, so
		# both name one file. The page is never sent it (a receipt is money), and a save —
		# whether or not an old page sends it back — takes it off rather than refusing every
		# save of the trip.
		url = "/private/files/wn1.pdf"
		became = doc_row("D1", "Booking confirmation", url, "g1flight", title="WN1")
		kept = doc_row("D2", "Site map", "/f/map.png", title="Map")
		doc = self.flight_trip(documents=[became, kept])
		doc.flights[0].attachment = url
		self.assertEqual([d["name"] for d in planner._documents_state(doc)], ["D2"])
		note = "WN1 is a receipt on one of this trip's costs, so it is off the trip's files. A receipt stays with its cost, where the trip views never show it."
		sent_back = {"name": "D1", "title": "WN1", "kind": "Booking confirmation", "file": url, "booking_group": "g1flight"}
		map_row = {"name": "D2", "title": "Map", "kind": "Site map", "file": "/f/map.png"}
		for documents in ([map_row], [sent_back, map_row]):
			rows, notes = self.merge(doc, documents, check=attached())
			self.assertEqual((rows, notes), ([kept], [note]))
		# ...and it covers no booking's paperwork meanwhile.
		self.assertEqual(completeness.receipt_urls(doc), {url})
		self.assertEqual(completeness._papers_by_group(doc), {})

	def test_a_booking_that_is_not_on_the_trip_is_refused(self):
		with self.assertRaises(planner.PlanError):
			self.merge(self.flight_trip(), [{"kind": "Other", "file": "/f/x.pdf", "booking_group": "nothere12345"}])

	def test_a_file_whose_booking_was_removed_becomes_a_file_for_the_whole_trip(self):
		# Removed on the form, or on the page in this same save: the file stays on the trip.
		orphan = doc_row("D1", "Boarding pass", "/f/pass.png", booking_group="gone00000001", title="Pass")
		rows, notes = self.merge(
			self.flight_trip(documents=[orphan]),
			[
				{
					"name": "D1",
					"title": "Pass",
					"kind": "Boarding pass",
					"file": "/f/pass.png",
					"booking_group": "gone00000001",
				}
			],
		)
		self.assertEqual((orphan.booking_group, orphan.booking_label), (None, None))
		self.assertEqual(notes, ["Pass is now a file for the whole trip: its booking was removed."])

	def test_a_trip_not_saved_yet_has_no_files(self):
		with self.assertRaises(planner.PlanError):
			self.merge(files_trip(name=None), [{"kind": "Other", "file": "/f/x.pdf"}])
		rows, _notes = self.merge(files_trip(name=None), [])
		self.assertEqual(rows, [])

	def test_the_pages_card_keys_become_the_stored_ids(self):
		# The page names a booking by its own key: new:<n> for a card not saved yet,
		# row:<name> for one typed on the form. Both get an id in this same save, and the file
		# must be stored under that id, not the key.
		doc = files_trip(
			flights=[
				row(name="F9", traveler="EMP-A", booking_group=None, leg="Outbound", airline="Delta",
					flight_number="DL9", departure_time="2026-10-05 06:00:00", booking_reference="Q1", cost=0),
			],
			freight=[
				row(name="FR1", carrier="ODFL", tracking_number="PRO1", booking_group=None, traveler=None, cost=0)
			],
		)
		plan = {
			"bookings": {
				"flights": [
					{
						"group": "new:1",
						"values": {"leg": "Outbound", "airline": "Southwest", "flight_number": "WN1", "cost": 100},
						"changed": ["leg", "airline", "flight_number", "cost"],
						"members": [{"traveler": "EMP-A", "ref": "A1"}, {"traveler": "EMP-B", "ref": "B1"}],
					},
					{
						"group": "row:F9",
						"values": {"airline": "Delta", "flight_number": "DL9", "cost": 0},
						"members": [{"name": "F9", "traveler": "EMP-A", "ref": "Q1"}],
					},
				]
			},
			"freight": [
				{"name": "FR1", "carrier": "ODFL", "tracking_number": "PRO1", "booking_group": ""},
				{"name": None, "carrier": "Estes", "tracking_number": "E2", "booking_group": "new:7"},
			],
			"documents": [
				{"kind": "Boarding pass", "file": "/f/bo.png", "traveler": "EMP-B", "booking_group": "new:1"},
				{"kind": "Booking confirmation", "file": "/f/dl9.pdf", "booking_group": "row:F9"},
				{"kind": "Bill of lading", "file": "/f/bol1.pdf", "booking_group": "row:FR1"},
				{"kind": "Bill of lading", "file": "/f/bol2.pdf", "booking_group": "new:7"},
				{"kind": "Site map", "file": "/f/map.png", "booking_group": ""},
			],
		}
		with mock.patch.object(planner, "_file_on_trip", lambda trip: (lambda url: True)):
			notes = planner.apply_plan(doc, plan)
		self.assertEqual(notes, [])
		southwest = next(r for r in doc.flights if r.airline == "Southwest").booking_group
		delta = next(r for r in doc.flights if r.airline == "Delta").booking_group
		odfl, estes = (r.booking_group for r in doc.freight)
		for stored in (southwest, delta, odfl, estes):
			self.assertRegex(stored, r"^[0-9a-f]{12}$")
		self.assertEqual(
			[(d.booking_group, d.booking_label) for d in doc.documents],
			[
				(southwest, "Southwest WN1"),
				(delta, "Delta DL9"),
				(odfl, "ODFL PRO1"),
				(estes, "Estes E2"),
				(None, None),
			],
		)
		self.assertEqual([d.idx for d in doc.documents], [1, 2, 3, 4, 5])
		# ...and the state the page gets back names them the same way.
		state_docs = planner._documents_state(doc)
		self.assertEqual([d["booking_group"] for d in state_docs], [southwest, delta, odfl, estes, ""])

	def test_the_doctype_is_the_one_the_planner_writes(self):
		meta = _load_json(TRAVEL_DIR, "doctype", "trip_document", "trip_document.json")
		fields = {f["fieldname"]: f for f in meta["fields"]}
		self.assertEqual((meta["name"], meta["module"], meta["istable"]), ("Trip Document", "Travel Management", 1))
		self.assertEqual(
			meta["field_order"],
			["title", "kind", "file", "traveler", "traveler_name", "booking_group", "booking_label"],
		)
		self.assertEqual(tuple(fields["kind"]["options"].split("\n")), completeness.DOCUMENT_KINDS)
		self.assertEqual((fields["kind"]["default"], fields["kind"]["reqd"]), ("Other", 1))
		self.assertEqual((fields["file"]["fieldtype"], fields["file"]["reqd"]), ("Attach", 1))
		self.assertEqual((fields["traveler"]["options"], fields["traveler"]["ignore_user_permissions"]), ("Employee", 1))
		self.assertEqual(fields["traveler_name"]["fetch_from"], "traveler.employee_name")
		self.assertEqual((fields["booking_group"]["hidden"], fields["booking_group"]["read_only"]), (1, 1))
		self.assertEqual(fields["booking_label"]["read_only"], 1)
		self.assertLessEqual(set(planner.DOCUMENT_FIELDS), set(fields))
		# The server names the booking; the page never writes it.
		self.assertNotIn("booking_label", planner.DOCUMENT_FIELDS)
		controller = _read(os.path.join(TRAVEL_DIR, "doctype", "trip_document", "trip_document.py"))
		self.assertIn("class TripDocument(Document):", controller)

	def test_the_trip_has_a_documents_tab(self):
		meta = _load_json(TRAVEL_DIR, "doctype", "travel_trip", "travel_trip.json")
		fields = {f["fieldname"]: f for f in meta["fields"]}
		order = meta["field_order"]
		self.assertEqual((fields["documents"]["fieldtype"], fields["documents"]["options"]), ("Table", "Trip Document"))
		self.assertEqual(fields["documents"]["label"], "Trip Documents")
		self.assertEqual(fields["documents_tab"]["fieldtype"], "Tab Break")
		self.assertEqual(order.index("documents"), order.index("documents_tab") + 1)
		# The form's Duplicate copies a table's rows unless it is no_copy (v16 copy_doc), and a
		# copy's rows would point at Files attached to the ORIGINAL trip: its crew gets
		# "Forbidden" at the gate, and the checklist counts the old trip's paperwork as done.
		self.assertEqual(fields["documents"].get("no_copy"), 1)
		# Child doctype and parent JSON are age-gated on migrate.
		self.assertGreater(meta["modified"], "2026-09-26 12:00:00.000000")

	def test_booking_paperwork_is_sent_to_its_booking_never_to_the_files_step(self):
		# A file added on the Files step, or on the form's Documents tab, is for the whole
		# trip and can never be moved onto a booking: a boarding pass there is not on the flight
		# at the gate, and its paperwork gap never clears. Every text that says where booking
		# paperwork goes must say "on its booking".
		for doctype in ("trip_flight", "trip_accommodation", "trip_ground_transport", "trip_freight"):
			meta = _load_json(TRAVEL_DIR, "doctype", doctype, f"{doctype}.json")
			receipt = next(f for f in meta["fields"] if f["fieldname"] == "attachment")
			self.assertIn("goes on its booking", receipt["description"], doctype)
			self.assertNotIn("Files", receipt["description"], doctype)
			self.assertGreater(meta["modified"], "2026-09-26 12:00:00.000000", doctype)
		trip_meta = _load_json(TRAVEL_DIR, "doctype", "travel_trip", "travel_trip.json")
		table = next(f for f in trip_meta["fields"] if f["fieldname"] == "documents")
		self.assertIn("always for the whole trip", table["description"])
		policy = re.sub(r"\s+", " ", _read(os.path.join(APP_DIR, "www", "travel_guidelines.html")))
		self.assertNotIn("files instead (Plan a Trip → <i>Files</i>", policy)
		self.assertIn("goes on its booking instead", policy)

	def test_the_row_attachments_are_receipts_in_the_cost_section(self):
		# A receipt is money. Booking paperwork is a Trip Document now; the old per-row field
		# is the cost's Receipt, and sits with the cost. Prod had no row attachments on any
		# travel table (checked 2026-09-26), so nothing moves.
		for doctype in ("trip_flight", "trip_accommodation", "trip_ground_transport", "trip_freight", "trip_expense"):
			meta = _load_json(TRAVEL_DIR, "doctype", doctype, f"{doctype}.json")
			fields = {f["fieldname"]: f for f in meta["fields"]}
			order = meta["field_order"]
			self.assertEqual(fields["attachment"]["label"], "Receipt", doctype)
			if doctype != "trip_expense":  # a misc cost is all cost; its Receipt was already there
				self.assertGreater(order.index("attachment"), order.index("cost_section"), doctype)
				self.assertGreater(meta["modified"], "2026-09-25 16:00:00.000000", doctype)
		freight = _load_json(TRAVEL_DIR, "doctype", "trip_freight", "trip_freight.json")
		group = next(f for f in freight["fields"] if f["fieldname"] == "booking_group")
		self.assertEqual((group["fieldtype"], group["hidden"], group["read_only"]), ("Data", 1, 1))
		self.assertEqual(planner.FREIGHT_FIELDS[-1], "booking_group")


class TestPaperworkGaps(unittest.TestCase):
	"""The fifth check: a booking that is made (it has its confirmation or tracking number)
	but whose paperwork is not on the trip. It flags, never blocks, and never flags a booking
	twice: one with no number is the confirmation check's."""

	def two_on_a_flight(self, documents=(), refs=("A1", "B1"), leg="Outbound", when="2026-10-05 07:00:00"):
		return trip(
			flights=[
				flight("EMP-A", leg, when, name="F1", booking_group="g1", ref=refs[0]),
				flight("EMP-B", leg, when, name="F2", booking_group="g1", ref=refs[1]),
			],
			documents=list(documents),
		)

	def paperwork(self, t):
		return checks(completeness.find_gaps(t), "documents")

	def test_each_person_on_a_flight_needs_their_boarding_pass(self):
		gaps = self.paperwork(self.two_on_a_flight([doc_row("D1", "Boarding pass", "/f/a.png", "g1", "EMP-A")]))
		self.assertEqual(len(gaps), 1)
		gap = gaps[0]
		self.assertEqual(
			(gap["table"], gap["group"], gap["step"], gap["label"], gap["employee_names"]),
			("flights", "g1", "there", "Southwest WN1", ["Bo"]),
		)
		self.assertEqual(gap["kinds"], ["Boarding pass", "Booking confirmation"])
		# Nobody has one: both are named.
		self.assertEqual(self.paperwork(self.two_on_a_flight())[0]["employee_names"], ["Ann", "Bo"])

	def test_a_file_for_everyone_on_the_flight_covers_everyone(self):
		t = self.two_on_a_flight([doc_row("D1", "Booking confirmation", "/f/conf.pdf", "g1", None)])
		self.assertEqual(self.paperwork(t), [])

	def test_a_boarding_pass_for_nobody_in_particular_covers_a_shared_flight_for_nobody(self):
		# One person's boarding pass, uploaded without saying whose it is, used to clear the
		# whole flight: everyone's gap went, and it showed on everyone's itinerary as theirs.
		t = self.two_on_a_flight([doc_row("D1", "Boarding pass", "/f/ann.png", "g1", None)])
		self.assertEqual(self.paperwork(t)[0]["employee_names"], ["Ann", "Bo"])
		# A whole-crew row is a shared flight too: two on the crew.
		t = trip(
			flights=[flight(None, "Outbound", "2026-10-05 07:00:00", name="F1", ref="X1")],
			documents=[doc_row("D1", "Boarding pass", "/f/pass.png", "row:F1", None)],
		)
		self.assertEqual(self.paperwork(t)[0]["employee_names"], ["Ann", "Bo"])
		# On a flight with one person it can only be theirs.
		t = trip(
			flights=[flight("EMP-A", "Outbound", "2026-10-05 07:00:00", name="F1", booking_group="g1", ref="A1")],
			documents=[doc_row("D1", "Boarding pass", "/f/ann.png", "g1", None)],
		)
		self.assertEqual(self.paperwork(t), [])
		# Each person's own pass still covers them, beside a pass for nobody.
		t = self.two_on_a_flight(
			[doc_row("D1", "Boarding pass", "/f/x.png", "g1", None), doc_row("D2", "Boarding pass", "/f/bo.png", "g1", "EMP-B")]
		)
		self.assertEqual(self.paperwork(t)[0]["employee_names"], ["Ann"])

	def test_no_number_no_paperwork_flag(self):
		t = self.two_on_a_flight(refs=("", "B1"))
		self.assertEqual(checks(completeness.find_gaps(t), "confirmation")[0]["employee_names"], ["Ann"])
		# Ann is the confirmation check's; only Bo is asked for paperwork.
		self.assertEqual(self.paperwork(t)[0]["employee_names"], ["Bo"])
		self.assertEqual(self.paperwork(self.two_on_a_flight(refs=("", " "))), [])

	def test_the_wrong_kind_booking_or_an_empty_file_does_not_count(self):
		for document in (
			doc_row("D1", "Site map", "/f/map.png", "g1", None),
			doc_row("D1", "Boarding pass", "/f/pass.png", "other1", None),
			doc_row("D1", "Boarding pass", "", "g1", None),
		):
			self.assertEqual(len(self.paperwork(self.two_on_a_flight([document]))), 1, document.kind)

	def test_a_whole_crew_flight_row_is_everyones_seat(self):
		t = trip(flights=[flight(None, "Outbound", "2026-10-05 07:00:00", name="F1", ref="X1")])
		self.assertEqual(self.paperwork(t)[0]["employee_names"], ["Ann", "Bo"])
		t.documents = [doc_row("D1", "Boarding pass", "/f/ann.png", "row:F1", "EMP-A")]
		self.assertEqual(self.paperwork(t)[0]["employee_names"], ["Bo"])

	def test_the_step_is_the_one_the_confirmation_gap_names(self):
		t = self.two_on_a_flight(refs=("", "B1"), leg="Return", when="2026-10-08 18:00:00")
		self.assertEqual(checks(completeness.find_gaps(t), "confirmation")[0]["step"], "back")
		self.assertEqual(self.paperwork(t)[0]["step"], "back")

	def test_a_room_needs_its_confirmation_once(self):
		rooms = [
			stay("EMP-A", "2026-10-05", "2026-10-08", name="R1", booking_group="r1", ref="H-A"),
			stay("EMP-B", "2026-10-05", "2026-10-08", name="R2", booking_group="r1", ref="H-B"),
		]
		gaps = self.paperwork(trip(accommodations=rooms))
		self.assertEqual(
			[(g["group"], g["step"], g["employee_names"], g["kinds"]) for g in gaps],
			[("r1", "lodging", [], ["Booking confirmation"])],
		)
		# One confirmation on the booking is enough, whoever it names.
		t = trip(accommodations=rooms, documents=[doc_row("D1", "Booking confirmation", "/f/h.pdf", "r1", "EMP-A")])
		self.assertEqual(self.paperwork(t), [])
		# A room where someone still has no number is flagged for that, not for its paperwork.
		rooms[1].booking_confirmation = ""
		self.assertEqual(self.paperwork(trip(accommodations=rooms)), [])

	def test_a_rental_needs_its_agreement_and_our_own_vehicles_do_not(self):
		def ride(kind, **kwargs):
			return row(
				name="G1", traveler=None, booking_group="v1", leg="During Trip", transport_type=kind,
				supplier="Enterprise", booking_reference="RC-1", cost=10, pickup_datetime=None, **kwargs
			)

		gaps = self.paperwork(trip(ground_transport=[ride("Rental/Third Party")]))
		self.assertEqual([(g["group"], g["step"], g["label"]) for g in gaps], [("v1", "around", "Enterprise")])
		agreement = [doc_row("D1", "Rental agreement", "/f/ra.pdf", "v1")]
		self.assertEqual(self.paperwork(trip(ground_transport=[ride("Rental/Third Party")], documents=agreement)), [])
		for kind in ("Company Fleet", "Personal Vehicle", "Taxi/Rideshare"):
			self.assertEqual(self.paperwork(trip(ground_transport=[ride(kind)])), [], kind)

	def test_a_shipment_needs_its_bill_of_lading(self):
		def shipment(tracking):
			return row(name="S1", carrier="ODFL", tracking_number=tracking, booking_group="s1s1s1", cost=5, traveler=None)

		gaps = self.paperwork(trip(freight=[shipment("PRO 1")]))
		self.assertEqual(
			[(g["table"], g["group"], g["step"], g["label"], g["employee_names"]) for g in gaps],
			[("freight", "s1s1s1", "freight", "ODFL PRO 1", [])],
		)
		bol = [doc_row("D1", "Bill of lading", "/f/bol.pdf", "s1s1s1")]
		self.assertEqual(self.paperwork(trip(freight=[shipment("PRO 1")], documents=bol)), [])
		self.assertEqual(self.paperwork(trip(freight=[shipment("")])), [])


class TestTheQuieterTally(unittest.TestCase):
	"""The operations manager, 2026-09-26: paperwork is a separate, quieter tally. find_gaps keeps it as data; what
	a headline counts is counted_gaps, and the paperwork is counted on its own, as files."""

	def mixed(self):
		# Ann has no number (a counted gap); Bo has his and no boarding pass (paperwork); the
		# room has its number and no confirmation attached (paperwork).
		return trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00", name="F1", booking_group="g1", ref=""),
				flight("EMP-B", "Outbound", "2026-10-05 07:00:00", name="F2", booking_group="g1", ref="B1"),
				flight(
					"EMP-A", "Return", "2026-10-08 18:00:00", name="F3", booking_group="g2", ref="A2", cost=0
				),
				flight(
					"EMP-B", "Return", "2026-10-08 18:00:00", name="F4", booking_group="g2", ref="B1", cost=0
				),
			],
			accommodations=[
				stay("EMP-A", "2026-10-05", "2026-10-08", name="R1", booking_group="r1"),
				stay("EMP-B", "2026-10-05", "2026-10-08", name="R2", booking_group="r1"),
			],
			documents=[],
		)

	def test_the_counted_gaps_are_every_check_but_paperwork(self):
		gaps = completeness.find_gaps(self.mixed())
		counted = completeness.counted_gaps(gaps)
		paperwork = completeness.paperwork_gaps(gaps)
		self.assertEqual(len(counted) + len(paperwork), len(gaps))
		self.assertNotIn("documents", {g["check"] for g in counted})
		self.assertEqual({g["check"] for g in paperwork}, {"documents"})
		self.assertIn("confirmation", {g["check"] for g in counted})
		# Ann's flight home rides on no paid ticket (A2 has no fare anywhere): a cost gap, counted.
		self.assertIn("cost", {g["check"] for g in counted})

	def test_files_are_counted_per_person_on_a_flight_and_one_per_other_booking(self):
		gaps = completeness.find_gaps(self.mixed())
		by_group = {g["group"]: g["employee_names"] for g in completeness.paperwork_gaps(gaps)}
		# The way there: Bo (Ann has no number yet); the way home: both; the room: one file.
		self.assertEqual(by_group, {"g1": ["Bo"], "g2": ["Ann", "Bo"], "r1": []})
		self.assertEqual(completeness.files_not_attached(gaps), 1 + 2 + 1)
		# The same shapes as the page's harness ("3 files not attached yet").
		pair = {"check": "documents", "table": "flights", "employee_names": ["Ana", "Ben"]}
		room = {"check": "documents", "table": "accommodations", "employee_names": []}
		self.assertEqual(completeness.files_not_attached([pair, room, {"check": "cost"}]), 3)
		self.assertEqual(completeness.files_not_attached([]), 0)
		self.assertEqual(completeness.files_not_attached(None), 0)

	def test_it_is_only_ever_the_documents_check(self):
		self.assertEqual(completeness.PAPERWORK_CHECK, "documents")
		self.assertTrue(completeness.is_paperwork({"check": "documents"}))
		for check in ("travel", "lodging", "confirmation", "cost", None):
			self.assertFalse(completeness.is_paperwork({"check": check}), check)
		self.assertFalse(completeness.is_paperwork(None))
		# The page names the same check (TP_PAPERWORK), and so does the form.
		page = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		form = _read(os.path.join(APP_DIR, "public", "js", "travel_trip.js"))
		self.assertIn('const TP_PAPERWORK = "documents";', page)
		self.assertIn("const PAPERWORK_CHECK = 'documents';", form)


class TestTheFormsChecklistHeadline(unittest.TestCase):
	"""The Travel Trip form's headline counts every gap but paperwork. Paperwork is one muted
	line under it ("N files not attached yet", to the Files step), and never turns it orange."""

	CONFIRMATION = {"check": "confirmation", "step": "there", "group": "g1", "employee_names": ["Ann"]}
	PAPER = {
		"check": "documents",
		"step": "there",
		"group": "g2",
		"table": "flights",
		"employee_names": ["Ann", "Bo"],
	}

	def test_the_headline_never_counts_paperwork(self):
		clear, only_paper, mixed, only_counted = form_headlines(
			[[], [self.PAPER], [self.CONFIRMATION, self.PAPER], [self.CONFIRMATION]]
		)
		self.assertEqual(clear, [{"html": "Trip checklist: nothing missing.", "color": "green"}])

		(shown,) = only_paper
		self.assertEqual(shown["color"], "green", "only paperwork open: all set")
		self.assertTrue(shown["html"].startswith("Trip checklist: nothing missing."))
		self.assertIn(">2 files not attached yet</a>", shown["html"])
		self.assertIn("&step=files", shown["html"])

		(shown,) = mixed
		self.assertEqual(shown["color"], "orange")
		headline, _sep, quiet = shown["html"].partition('<div class="small text-muted"')
		self.assertIn("1 missing a confirmation number.", headline)
		self.assertNotIn("paperwork", headline)
		self.assertNotIn("2 missing", headline)
		self.assertIn("&step=review", headline)
		self.assertIn("2 files not attached yet", quiet)
		self.assertIn("&step=files", quiet)

		(shown,) = only_counted
		self.assertEqual(shown["color"], "orange")
		self.assertNotIn("not attached", shown["html"])

	def test_one_file_is_singular(self):
		((shown,),) = form_headlines([[dict(self.PAPER, employee_names=["Ann"])]])
		self.assertIn(">1 file not attached yet</a>", shown["html"])

	def test_the_labels_it_counts_leave_paperwork_out(self):
		form = _strip_js_comments(_read(os.path.join(APP_DIR, "public", "js", "travel_trip.js")))
		labels = re.search(r"const CHECKLIST_LABELS = \{(.*?)\n\};", form, re.S).group(1)
		self.assertEqual(
			re.findall(r"^\t(\w+):", labels, re.M), ["travel", "lodging", "confirmation", "cost"]
		)


class TestPlaces(unittest.TestCase):
	def test_a_picked_point_becomes_the_geojson_the_maps_read(self):
		geo = json.loads(planner.poi_geolocation(36.1147, -115.1728))
		self.assertEqual(geo["features"][0]["geometry"], {"type": "Point", "coordinates": [-115.1728, 36.1147]})

	def test_no_point_or_a_bad_one_stores_nothing(self):
		for lat, lng in ((None, None), ("", ""), (0, 0), (91, 10), ("x", 5)):
			self.assertIsNone(planner.poi_geolocation(lat, lng), (lat, lng))


class TestEmailLines(unittest.TestCase):
	def setUp(self):
		from erpnext_enhancements.travel_management import itinerary_text

		self.text = itinerary_text

	def test_times_read_on_a_12_hour_clock(self):
		clock = self.text.clock
		self.assertEqual(clock("07:15:00"), "7:15 AM")
		self.assertEqual(clock("2026-10-05 17:40:00"), "5:40 PM")
		self.assertEqual(clock("12:05:00"), "12:05 PM")
		# A datetime at midnight is "time not known yet"; a bare Time of midnight is real.
		self.assertEqual(clock("2026-10-05 00:00:00"), "")
		self.assertEqual(clock("00:00:00"), "12:00 AM")
		self.assertEqual(self.text.span("08:00:00", "12:00:00"), "8:00 AM – 12:00 PM")

	def test_every_booking_carries_its_number_or_says_it_is_missing(self):
		itinerary = {
			"days": [
				{
					"date": "2026-10-05",
					"items": [
						{
							"type": "flight",
							"airline": "Southwest",
							"flight_number": "WN 1234",
							"departure_airport": "PHX",
							"arrival_airport": "LAS",
							"departure_time": "2026-10-05 07:15:00",
							"booking_reference": "SW4KQ1",
						},
						{"type": "hotel_checkin", "hotel": "Hilton", "time": "15:00:00", "booking_confirmation": None},
						{
							"type": "ground",
							"transport_type": "Company Fleet",
							"pickup_location": "Shop",
							"dropoff_location": "Site",
							"pickup_datetime": "2026-10-05 06:00:00",
							"arrival_datetime": "2026-10-05 11:30:00",
							"cargo": "12 ft basin",
						},
						{"type": "agenda", "activity": "Walk the site", "time": "13:00:00", "end_time": "14:30:00"},
					],
				},
				{
					"date": "2026-10-06",
					"items": [
						{
							"type": "freight",
							"carrier": "Old Dominion",
							"delivery_from": "2026-10-06 08:00:00",
							"delivery_to": "2026-10-06 12:00:00",
							"tracking_number": "PRO 123",
						},
						{"type": "hotel_checkout", "hotel": "Hilton"},
					],
				},
			]
		}
		lines = self.text.booking_lines(itinerary)
		self.assertEqual(len(lines), 4)  # the stop and the check-out are not bookings
		self.assertEqual(lines[0], "✈ Southwest WN 1234 PHX → LAS, Mon Oct 5, departs 7:15 AM · PNR SW4KQ1")
		self.assertIn("from 3:00 PM · no confirmation number yet", lines[1])
		# Our own truck: nothing to confirm, so nothing flagged.
		self.assertIn("6:00 AM – 11:30 AM · hauling 12 ft basin", lines[2])
		self.assertNotIn("confirmation", lines[2])
		self.assertIn("delivers 8:00 AM – 12:00 PM · Tracking PRO 123", lines[3])

		days = self.text.day_lines(itinerary)
		self.assertEqual([d["date"] for d in days], ["2026-10-05", "2026-10-06"])
		self.assertIn("📍 1:00 PM – 2:30 PM · Walk the site", days[0]["lines"])


class FakeDoc(types.SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)

	def is_new(self):
		return False


class TestState(unittest.TestCase):
	def test_rows_of_one_booking_read_back_as_one_card(self):
		doc = FakeDoc(
			name="TRIP-1",
			modified="2026-09-23 12:00:00",
			status="Planning",
			purpose="Install",
			travel_type="Domestic",
			company="SF",
			start_date="2026-10-05",
			end_date="2026-10-08",
			travel_for_doctype=None,
			travel_for_name=None,
			billable=0,
			trip_description=None,
			travelers=[
				row(name="T1", employee="EMP-A", employee_name="Ann", is_trip_lead=1, from_date=None, to_date=None)
			],
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00", name="F1", booking_group="g1", cost=100),
				flight("EMP-B", "Outbound", "2026-10-05 07:00:00", name="F2", booking_group="g1", cost=50),
				flight("EMP-A", "Return", "2026-10-08 07:00:00", name="F3", booking_group=None, cost=90),
			],
			accommodations=[],
			ground_transport=[],
			mileage=[],
			itinerary=[],
		)
		state = planner.get_state(doc)
		cards = state["bookings"]["flights"]
		self.assertEqual([c["group"] for c in cards], ["g1", "row:F3"])
		self.assertEqual([m["traveler"] for m in cards[0]["members"]], ["EMP-A", "EMP-B"])
		self.assertEqual(cards[0]["values"]["cost"], 150)
		self.assertIn("gaps", state)
		self.assertEqual(state["documents"], [])

	def test_the_trips_files_read_back_for_the_page(self):
		doc = files_trip(
			flights=[
				flight("EMP-A", "Outbound", "2026-10-05 07:00:00", name="F1", booking_group="g1", airline="Delta"),
			],
			freight=[row(name="S1", carrier="ODFL", tracking_number="PRO 1", booking_group="s1s1s1", cost=0,
				billable=0, traveler=None)],
			documents=[
				doc_row("D1", "Boarding pass", "/private/files/Ann Pass.PNG", "g1", "EMP-A", title="",
					booking_label="stale"),
				doc_row("D2", "Bill of lading", "/files/bol.pdf?v=1", "s1s1s1", None, title="BOL"),
				doc_row("D3", "Site map", "/files/map.pdf", None, None, title="Site"),
				# Its booking was removed on the form: shown where the next save puts it.
				doc_row("D4", "Other", "/files/x.heic", "gone00000001", None, title="X", booking_label="Gone"),
			],
		)
		doc.modified = "2026-09-26 09:00:00"
		doc.purpose = doc.travel_type = doc.travel_for_doctype = doc.travel_for_name = None
		doc.billable = 0
		doc.trip_description = None
		state = planner.get_state(doc)
		self.assertEqual(
			state["documents"],
			[
				{
					"name": "D1",
					"title": "Ann Pass.PNG",
					"kind": "Boarding pass",
					"file": "/private/files/Ann Pass.PNG",
					"traveler": "EMP-A",
					"booking_group": "g1",
					"booking_label": "Delta WN1",  # read from the booking as it is now
					"file_name": "Ann Pass.PNG",
					"is_image": True,
				},
				{
					"name": "D2",
					"title": "BOL",
					"kind": "Bill of lading",
					"file": "/files/bol.pdf?v=1",
					"traveler": "",
					"booking_group": "s1s1s1",
					"booking_label": "ODFL PRO 1",
					"file_name": "bol.pdf",
					"is_image": False,
				},
				{
					"name": "D3",
					"title": "Site",
					"kind": "Site map",
					"file": "/files/map.pdf",
					"traveler": "",
					"booking_group": "",
					"booking_label": "",
					"file_name": "map.pdf",
					"is_image": False,
				},
				{
					"name": "D4",
					"title": "X",
					"kind": "Other",
					"file": "/files/x.heic",
					"traveler": "",
					"booking_group": "",
					"booking_label": "",
					"file_name": "x.heic",
					"is_image": True,
				},
			],
		)
		# A shipment's id reaches the page with the rest of its fields.
		self.assertEqual(state["freight"][0]["booking_group"], "s1s1s1")


# --------------------------------------------------------------------------- copying a trip


class Refused(Exception):
	"""What the stubbed ``frappe.throw`` raises when it is given no exception of its own."""


class NewTrip(FakeTrip):
	"""A Travel Trip not saved yet, for a copy's first save: ``apply_plan`` sets the header's
	values with ``set`` too, and a header value is not a table."""

	def set(self, key, value):
		setattr(self, key, list(value) if isinstance(value, list) else value)


def new_trip():
	return NewTrip(
		name=None,
		status=None,
		company=None,
		start_date=None,
		end_date=None,
		travelers=[],
		flights=[],
		accommodations=[],
		ground_transport=[],
		mileage=[],
		freight=[],
		other_costs=[],
		itinerary=[],
		documents=[],
	)


def repeat_job(**kwargs):
	"""A finished trip worth copying: a pump rebuild at the same site every year. Ann and Bo on
	one flight out, with Ann's seat already on an Expense Claim; a flight home typed on the form
	for the whole crew, with a day and no time yet; one room, with Bo as Ann's guest for his two
	nights; a rental; Ann's own car, its miles claimed; a shipment for Bo; a stop that made a
	Lead; and Ann's boarding pass. Cy was on the crew and has since left the company."""
	from datetime import timedelta

	base = dict(
		name="TRIP-2026-00007",
		modified="2026-10-09 12:00:00",
		status="Completed",
		purpose="Pump rebuild",
		travel_type="Domestic",
		company="SF",
		start_date="2026-10-05",
		end_date="2026-10-08",
		travel_for_doctype="Project",
		travel_for_name="PRJ-00580",
		billable=1,
		trip_description="<p>Annual rebuild</p>",
		travelers=[
			row(name="T1", employee="EMP-A", employee_name="Ann", is_trip_lead=1, from_date="2026-10-05",
				to_date="2026-10-08"),
			row(name="T2", employee="EMP-B", employee_name="Bo", is_trip_lead=0, from_date="2026-10-06",
				to_date="2026-10-08"),
			row(name="T3", employee="EMP-C", employee_name="Cy", is_trip_lead=0, from_date=None, to_date=None),
		],
		flights=[
			flight("EMP-A", "Outbound", "2026-10-05 07:05:00", name="F1", booking_group="a1a1a1a1a1a1", ref="PNR-A",
				cost=150, arrival_time="2026-10-05 08:20:00", billable=1, paid_by="Employee",
				paid_by_traveler="EMP-A", expense_claim="HR-EXP-1"),
			flight("EMP-B", "Outbound", "2026-10-05 07:05:00", name="F2", booking_group="a1a1a1a1a1a1", ref="PNR-B",
				cost=150, arrival_time="2026-10-05 08:20:00", billable=1, paid_by="Company"),
			flight(None, "Return", "2026-10-08 00:00:00", name="F3", booking_group=None, ref="PNR-H", cost=0,
				airline="Delta", flight_number="DL9"),
		],
		accommodations=[
			stay("EMP-A", "2026-10-05", "2026-10-08", name="H1", booking_group="b2b2b2b2b2b2", ref="CONF-1",
				cost=600, guest=0, check_in_time=timedelta(hours=15)),
			stay("EMP-B", "2026-10-06", "2026-10-08", name="H2", booking_group="b2b2b2b2b2b2", ref="CONF-1",
				cost=0, guest=1),
		],
		ground_transport=[
			row(name="G1", traveler="EMP-A", booking_group="c3c3c3c3c3c3", transport_type="Rental/Third Party",
				supplier="Enterprise", leg="During Trip", pickup_datetime="2026-10-05 09:00:00",
				return_datetime="2026-10-08 12:00:00", booking_reference="R-77", cost=300),
			row(name="G2", traveler="EMP-B", booking_group="c3c3c3c3c3c3", transport_type="Rental/Third Party",
				supplier="Enterprise", leg="During Trip", pickup_datetime="2026-10-05 09:00:00",
				return_datetime="2026-10-08 12:00:00", booking_reference="R-77", cost=0),
			row(name="G3", traveler="EMP-A", booking_group="d4d4d4d4d4d4", transport_type="Personal Vehicle",
				leg="Outbound", pickup_datetime="2026-10-05 05:00:00", pickup_location="Shop",
				dropoff_location="Site", booking_reference=None, cost=0),
		],
		mileage=[row(name="M1", booking_group="d4d4d4d4d4d4", traveler="EMP-A", distance=42, expense_claim="HR-EXP-2")],
		freight=[
			row(name="S1", carrier="ODFL", tracking_number="PRO1", contents="Pump", booking_group="e5e5e5e5e5e5",
				traveler="EMP-B", ship_from="Shop", deliver_to="Site", pickup_from="2026-09-30 08:00:00",
				pickup_to="2026-09-30 17:00:00", delivery_from="2026-10-05 00:00:00", delivery_to=None, cost=400,
				billable=1, paid_by="Company", paid_by_traveler=None),
		],
		itinerary=[
			row(name="S-1", date="2026-10-06", time=timedelta(hours=8), end_time=timedelta(hours=12),
				activity_description="Pump rebuild", related_party_doctype="Customer", related_party_name="Bellagio",
				location="POI-1", outcome_doctype="Lead", outcome_name="CRM-LEAD-9"),
		],
		documents=[doc_row("D1", "Boarding pass", "/private/files/ann.png", "a1a1a1a1a1a1", "EMP-A", title="Pass")],
	)
	base.update(kwargs)
	return files_trip(**base)


_POIS = [types.SimpleNamespace(name="POI-1", poi_name="Bellagio loading dock")]


def page_payload(state):
	"""What ``plan_a_trip.js`` ``payload()`` posts for a state it adopted as it came: the copy's
	first save. The description goes too, as it does once the page marks it changed."""
	bookings = {
		table: [
			{
				"group": card["group"],
				"label": "",
				"values": card["values"],
				"changed": card["changed"],
				"members": [
					dict(
						{"name": m["name"], "traveler": m["traveler"], "ref": m["ref"]},
						**({"guest": 1 if m.get("guest") else 0} if table == "accommodations" else {}),
					)
					for m in card["members"]
				],
				"mileage": card.get("mileage"),
			}
			for card in cards
		]
		for table, cards in state["bookings"].items()
	}
	freight = []
	for item in state["freight"]:
		out = {"name": item["name"]}
		for field in planner.FREIGHT_FIELDS:
			out[field] = "" if item.get(field) is None else item[field]
		out["booking_group"] = item["booking_group"] or (f"row:{item['name']}" if item["name"] else "")
		freight.append(out)
	payload = {
		"trip": dict(state["trip"]),
		"status": state["status"],
		"travelers": [
			{
				"employee": t["employee"],
				"is_trip_lead": 1 if t["is_trip_lead"] else 0,
				"from_date": t["from_date"] or "",
				"to_date": t["to_date"] or "",
			}
			for t in state["travelers"]
		],
		"bookings": bookings,
		"freight": freight,
		"documents": [],
		"stops": [
			{
				"name": stop["name"],
				"date": stop["date"] or "",
				"time": stop["time"] or "",
				"end_time": stop["end_time"] or "",
				"activity_description": stop["activity_description"] or "",
				"related_party_doctype": stop["related_party_doctype"] or "",
				"related_party_name": stop["related_party_name"] or "",
				"location": stop["location"] or "",
				"location_title": "",
			}
			for stop in state["stops"]
		],
	}
	# Over the wire, as the page sends it.
	return json.loads(json.dumps(payload))


class TestCopyATrip(unittest.TestCase):
	"""Copy a past trip: "Plan another trip like this one" (``planner.copy_plan``, PR 4). A repeat
	job at the same site brings over the crew, the rooms, the rental, the schedule and the freight
	on the new dates. What must not happen: a date that moves by the wrong amount, or a time of
	day that moves at all; anything the old trip's bookings were (a confirmation number, a cost,
	who paid, a claim, a Lead, a file) turning up on the new one; a copy that the first save
	cannot create; and a copy for someone who may not see the trip or plan one."""

	def source(self, **kwargs):
		with mock.patch.object(planner.frappe, "get_all", lambda *a, **k: _POIS, create=True):
			return planner.get_state(repeat_job(**kwargs))

	def copy(self, start="2026-11-02", keep_crew=True, active=("EMP-A", "EMP-B")):
		return planner.copy_state(
			self.source(),
			date.fromisoformat(start),
			keep_crew=keep_crew,
			active=None if active is None else set(active),
		)

	def call(self, *args, create=True, read=True, **kwargs):
		"""``copy_plan`` against a stubbed frappe; what it asked for is in ``self.calls``."""
		self.calls = calls = []
		source = repeat_job()

		def check_permission(ptype):
			calls.append(("check_permission", ptype))
			if not read:
				raise planner.frappe.PermissionError("No permission for Travel Trip")

		source.check_permission = check_permission

		def has_permission(doctype, ptype="read", *a, **k):
			calls.append(("has_permission", doctype, ptype))
			return create

		def get_doc(doctype, name):
			calls.append(("get_doc", doctype, name))
			return source

		def throw(message, exc=None, **k):
			raise (exc or Refused)(message)

		lookups = {"employees": [{"name": "EMP-A"}, {"name": "EMP-B"}], "companies": ["SF"]}
		with mock.patch.multiple(
			planner.frappe,
			create=True,
			has_permission=has_permission,
			get_doc=get_doc,
			throw=throw,
			get_all=lambda *a, **k: _POIS,
		), mock.patch.object(planner, "_lookups", lambda: lookups):
			return planner.copy_plan(*args, **kwargs)

	# ------------------------------------------------------------------ dates

	def test_every_date_moves_by_the_days_between_the_first_days(self):
		# 2026-10-05 to 2026-11-02: 28 days, both Mondays.
		state = self.copy()
		self.assertEqual((state["trip"]["start_date"], state["trip"]["end_date"]), ("2026-11-02", "2026-11-05"))
		self.assertEqual(
			[(t["from_date"], t["to_date"]) for t in state["travelers"]],
			[("2026-11-02", "2026-11-05"), ("2026-11-03", "2026-11-05")],
		)
		out, home = state["bookings"]["flights"]
		self.assertEqual(
			(out["values"]["departure_time"], out["values"]["arrival_time"], home["values"]["departure_time"]),
			("2026-11-02 07:05:00", "2026-11-02 08:20:00", "2026-11-05 00:00:00"),
		)
		room = state["bookings"]["accommodations"][0]["values"]
		self.assertEqual(
			(room["check_in_date"], room["check_out_date"], room["check_in_time"]),
			("2026-11-02", "2026-11-05", "15:00:00"),
		)
		rental = state["bookings"]["ground_transport"][0]["values"]
		self.assertEqual(
			(rental["pickup_datetime"], rental["return_datetime"], rental["arrival_datetime"]),
			("2026-11-02 09:00:00", "2026-11-05 12:00:00", None),
		)
		shipment = state["freight"][0]
		self.assertEqual(
			(shipment["pickup_from"], shipment["pickup_to"], shipment["delivery_from"], shipment["delivery_to"]),
			("2026-10-28 08:00:00", "2026-10-28 17:00:00", "2026-11-02 00:00:00", None),
		)
		stop = state["stops"][0]
		self.assertEqual((stop["date"], stop["time"], stop["end_time"]), ("2026-11-03", "08:00:00", "12:00:00"))

	def test_month_ends_year_ends_and_leap_days(self):
		from datetime import datetime

		shift = planner.shift_date
		self.assertEqual(shift("2026-12-30", 3), "2027-01-02")
		self.assertEqual(shift("2027-01-31 18:30:00", 28), "2027-02-28 18:30:00")
		self.assertEqual(shift("2028-02-28", 1), "2028-02-29")
		self.assertEqual(shift("2027-02-28", 1), "2027-03-01")
		self.assertEqual(shift("2026-10-05", -7), "2026-09-28", "a copy can start earlier than its source")
		# A Document holds dates and datetimes, not text.
		self.assertEqual(shift(datetime(2026, 12, 31, 23, 30), 1), "2027-01-01 23:30:00")
		self.assertEqual(shift(date(2026, 12, 31), 1), "2027-01-01")
		for blank in (None, ""):
			self.assertEqual(shift(blank, 5), blank)
		self.assertEqual(shift("soon", 5), "soon")

		# The whole trip over New Year: 2026-10-05 to 2026-12-30 is 86 days.
		state = self.copy(start="2026-12-30")
		self.assertEqual((state["trip"]["start_date"], state["trip"]["end_date"]), ("2026-12-30", "2027-01-02"))
		self.assertEqual(state["stops"][0]["date"], "2026-12-31")
		self.assertEqual(state["bookings"]["flights"][1]["values"]["departure_time"], "2027-01-02 00:00:00")
		self.assertEqual(state["bookings"]["accommodations"][0]["values"]["check_out_date"], "2027-01-02")
		self.assertEqual(state["freight"][0]["pickup_from"], "2026-12-25 08:00:00")

	def test_a_time_of_day_never_moves_when_the_clocks_change(self):
		# October to November crosses the end of daylight saving time (2026-11-01 in the US).
		# frappe stores the site's wall time, so 7:05 AM is 7:05 AM on the new day: nothing is
		# converted, and nothing is added in hours.
		source, state = self.source(), self.copy()
		for table, cards in state["bookings"].items():
			for old, new in zip(source["bookings"][table], cards, strict=True):
				for field in planner.DATED_FIELDS & set(new["values"]):
					if old["values"][field]:
						self.assertEqual(old["values"][field][10:], new["values"][field][10:], f"{table}.{field}")
		# Into daylight saving time too, and a wall time that does not exist on that day in the
		# US is kept as typed rather than "corrected".
		self.assertEqual(planner.shift_date("2027-03-13 02:30:00", 1), "2027-03-14 02:30:00")
		self.assertEqual(planner.shift_date("2027-03-12 22:30:00", 3), "2027-03-15 22:30:00")

	def test_midnight_stays_midnight(self):
		# The page stores a flight or drive with a day and no time yet at 00:00:00, and reads it
		# back as "no time given".
		from datetime import datetime

		state = self.copy()
		self.assertEqual(state["bookings"]["flights"][1]["values"]["departure_time"], "2026-11-05 00:00:00")
		self.assertEqual(state["freight"][0]["delivery_from"], "2026-11-02 00:00:00")
		self.assertEqual(planner.shift_date("2026-10-05 00:00:00", 400), "2027-11-09 00:00:00")
		self.assertEqual(planner.shift_date(datetime(2026, 10, 5), 3), "2026-10-08 00:00:00")

	def test_every_date_the_page_writes_moves_and_no_time_of_day_does(self):
		# A Date or Datetime the page writes that is not on the list would keep the old trip's
		# date on the new one; a Time on it would be mangled.
		written = {
			"travel_trip": set(planner.TRIP_FIELDS),
			"trip_traveler": {"from_date", "to_date"},
			"trip_flight": set(planner.BOOKING_TABLES["flights"]["shared"]),
			"trip_accommodation": set(planner.BOOKING_TABLES["accommodations"]["shared"]),
			"trip_ground_transport": set(planner.BOOKING_TABLES["ground_transport"]["shared"]),
			"trip_freight": set(planner.FREIGHT_FIELDS),
			"trip_agenda": set(planner.STOP_FIELDS),
		}
		dated, timed = set(), set()
		for doctype, fields in written.items():
			meta = _load_json(TRAVEL_DIR, "doctype", doctype, f"{doctype}.json")
			fieldtypes = {f["fieldname"]: f["fieldtype"] for f in meta["fields"]}
			for field in fields:
				self.assertIn(field, fieldtypes, f"{doctype}.{field}")
				if fieldtypes[field] in ("Date", "Datetime"):
					dated.add(field)
				elif fieldtypes[field] == "Time":
					timed.add(field)
		self.assertEqual(dated, set(planner.DATED_FIELDS))
		self.assertEqual(timed, {"check_in_time", "check_out_time", "time", "end_time"})

	def test_the_page_moves_a_copy_by_the_same_list(self):
		# A copy not saved yet moves every date with a new First day on the page (shift_copy): a
		# field on one list and not the other would be left on the old day there, or here.
		page = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		found = re.search(r"\nconst TP_DATED = \[(.*?)\];", page, re.S)
		self.assertIsNotNone(found, "TP_DATED is gone")
		self.assertEqual(set(re.findall(r'"([a-z_]+)"', found.group(1))), set(planner.DATED_FIELDS))
		# ...and the same whole-day, keep-the-time rule as shift_date.
		shift = re.search(r"\nfunction tp_shift_date\(value, days\) \{(.*?)\n\}\n", page, re.S)
		self.assertIsNotNone(shift, "tp_shift_date is gone")
		self.assertIn("text.slice(10)", shift.group(1))

	# ------------------------------------------------------------------ what comes over

	def test_nothing_the_old_bookings_were_comes_over(self):
		source, state = self.source(), self.copy()
		self.assertEqual(
			(state["name"], state["modified"], state["status"], state["can_write"], state["documents"]),
			(None, None, "Planning", True, []),
		)
		self.assertTrue(source["documents"], "the old trip had a boarding pass")
		keys = []
		for table, cards in state["bookings"].items():
			for card in cards:
				keys.append(card["group"])
				self.assertFalse(card["protected"])
				# The page's new_card marks: every shared field, and the cost.
				self.assertEqual(card["changed"], [*planner.BOOKING_TABLES[table]["shared"], "cost"])
				values = card["values"]
				self.assertEqual((values["cost"], values["paid_by"], values["paid_by_traveler"]), (0, "", ""))
				for member in card["members"]:
					self.assertEqual((member["name"], member["ref"], member["protected"]), (None, "", False))
		shipment = state["freight"][0]
		keys.append(shipment["booking_group"])
		self.assertEqual(
			(shipment["name"], shipment["tracking_number"], shipment["cost"], shipment["paid_by"],
				shipment["paid_by_traveler"], shipment["protected"]),
			(None, "", 0, "", "", False),
		)
		# Every booking and shipment keyed as not saved yet, no two alike.
		self.assertEqual(keys, [f"new:{n}" for n in range(1, len(keys) + 1)])
		stop = state["stops"][0]
		self.assertEqual((stop["name"], stop["outcome_name"]), (None, None))
		self.assertEqual(source["stops"][0]["outcome_name"], "CRM-LEAD-9")
		# The drive is the same distance; its claim was the old trip's.
		self.assertTrue(source["bookings"]["ground_transport"][1]["mileage"]["claimed"])
		self.assertEqual(
			state["bookings"]["ground_transport"][1]["mileage"], {"driver": "EMP-A", "distance": 42.0, "claimed": False}
		)

		# No money anywhere in it, however deep.
		def costs(value):
			if isinstance(value, dict):
				return [v for k, v in value.items() if k == "cost"] + [c for v in value.values() for c in costs(v)]
			if isinstance(value, list):
				return [c for v in value for c in costs(v)]
			return []

		self.assertTrue(costs(state))
		self.assertEqual(set(costs(state)), {0})
		for card in [c for cards in state["bookings"].values() for c in cards]:
			self.assertEqual((card["values"]["paid_by"], card["values"]["paid_by_traveler"]), ("", ""))
		json.dumps(state)  # the page gets it as JSON: nothing a Document holds is left in it

	def test_the_jobs_pattern_comes_over(self):
		state = self.copy()
		trip = state["trip"]
		self.assertEqual(
			{k: trip[k] for k in ("purpose", "travel_type", "company", "travel_for_doctype", "travel_for_name",
				"billable", "trip_description")},
			{
				"purpose": "Pump rebuild",
				"travel_type": "Domestic",
				"company": "SF",
				"travel_for_doctype": "Project",
				"travel_for_name": "PRJ-00580",
				"billable": 1,
				"trip_description": "<p>Annual rebuild</p>",
			},
		)
		out, home = state["bookings"]["flights"]
		self.assertEqual((out["values"]["airline"], out["values"]["flight_number"], out["values"]["leg"]),
			("Southwest", "WN1", "Outbound"))
		self.assertEqual(out["values"]["billable"], 1)
		room = state["bookings"]["accommodations"][0]
		self.assertEqual(room["values"]["hotel_lodging"], "Hilton")
		rental, drive = state["bookings"]["ground_transport"]
		self.assertEqual((rental["values"]["transport_type"], rental["values"]["supplier"]),
			("Rental/Third Party", "Enterprise"))
		self.assertEqual((drive["values"]["pickup_location"], drive["values"]["dropoff_location"]), ("Shop", "Site"))
		shipment = state["freight"][0]
		self.assertEqual((shipment["carrier"], shipment["contents"], shipment["ship_from"], shipment["deliver_to"],
			shipment["billable"]), ("ODFL", "Pump", "Shop", "Site", 1))
		stop = state["stops"][0]
		self.assertEqual(
			(stop["activity_description"], stop["related_party_doctype"], stop["related_party_name"],
				stop["location"], stop["location_title"]),
			("Pump rebuild", "Customer", "Bellagio", "POI-1", "Bellagio loading dock"),
		)

	def test_the_same_people_on_the_same_bookings(self):
		state = self.copy()
		# Cy has left the company: he is not on the crew, and on no booking.
		self.assertEqual(
			[(t["name"], t["employee"], t["employee_name"], t["is_trip_lead"]) for t in state["travelers"]],
			[(None, "EMP-A", "Ann", 1), (None, "EMP-B", "Bo", 0)],
		)
		out, home = state["bookings"]["flights"]
		self.assertEqual([m["traveler"] for m in out["members"]], ["EMP-A", "EMP-B"])
		# The flight home was typed on the form for the whole crew; the page cannot write a row for
		# nobody, so its copy seats everyone on the new crew.
		self.assertEqual([m["traveler"] for m in home["members"]], ["EMP-A", "EMP-B"])
		room = state["bookings"]["accommodations"][0]
		self.assertEqual([(m["traveler"], m["guest"]) for m in room["members"]], [("EMP-A", 0), ("EMP-B", 1)])
		self.assertEqual(state["freight"][0]["traveler"], "EMP-B")

		# With no one to leave off, everyone comes.
		everyone = self.copy(active=None)
		self.assertEqual([t["employee"] for t in everyone["travelers"]], ["EMP-A", "EMP-B", "EMP-C"])
		self.assertEqual([m["traveler"] for m in everyone["bookings"]["flights"][1]["members"]],
			["EMP-A", "EMP-B", "EMP-C"])

		# The lead left behind: the next person leads, and Ann's own car stays behind with her.
		# A booking with nobody on it could never be saved: the page refuses it on its first step,
		# where no booking can be reached ("Every booking needs at least one person ticked").
		without_ann = self.copy(active=("EMP-B",))
		self.assertEqual([(t["employee"], t["is_trip_lead"]) for t in without_ann["travelers"]], [("EMP-B", 1)])
		self.assertEqual([m["traveler"] for m in without_ann["bookings"]["flights"][0]["members"]], ["EMP-B"])
		(rental,) = without_ann["bookings"]["ground_transport"]
		self.assertEqual(rental["values"]["transport_type"], "Rental/Third Party")
		self.assertEqual([m["traveler"] for m in rental["members"]], ["EMP-B"])
		self.assertEqual(
			without_ann["notes"],
			[
				"The Personal Vehicle drive was only for Ann, who can no longer travel, "
				"so it is not on the copy."
			],
		)
		self.assertEqual(state["notes"], [], "nobody left: nothing to say")

	def test_a_copy_with_its_crew_is_always_one_the_page_can_save(self):
		# What plan_a_trip.js problems() refuses before the first save, which runs on the first
		# step — where no booking can be reached to fix it: a booking with nobody ticked, and a
		# personal drive with a distance and no driver. For every set of people still able to
		# travel, the copy with its crew has neither.
		from itertools import combinations

		people = ("EMP-A", "EMP-B", "EMP-C")
		source = self.source()
		for size in range(1, len(people) + 1):
			for active in combinations(people, size):
				state = planner.copy_state(source, date(2026, 11, 2), keep_crew=True, active=set(active))
				crew = {t["employee"] for t in state["travelers"]}
				self.assertTrue(crew, active)
				for table, cards in state["bookings"].items():
					for card in cards:
						people_on_it = [m["traveler"] for m in card["members"]]
						self.assertTrue(people_on_it, (active, table, card["values"]))
						self.assertLessEqual(set(people_on_it), crew, (active, table))
						mileage = card.get("mileage") or {}
						if float(mileage.get("distance") or 0) > 0:
							self.assertIn(mileage.get("driver"), people_on_it, (active, table))
				# Everything left off is said.
				dropped = sum(len(c) for c in source["bookings"].values()) - sum(
					len(c) for c in state["bookings"].values()
				)
				self.assertEqual(dropped, sum("not on the copy" in n for n in state["notes"]), active)

	def test_a_drive_whose_driver_left_is_driven_by_someone_still_on_it(self):
		source = self.source()
		drive = source["bookings"]["ground_transport"][1]
		self.assertEqual(drive["mileage"]["driver"], "EMP-A")
		drive["members"].append({"name": "G9", "traveler": "EMP-B", "ref": "", "protected": False})
		state = planner.copy_state(source, date(2026, 11, 2), keep_crew=True, active={"EMP-B"})
		copied = state["bookings"]["ground_transport"][1]
		self.assertEqual([m["traveler"] for m in copied["members"]], ["EMP-B"])
		self.assertEqual(copied["mileage"], {"driver": "EMP-B", "distance": 42.0, "claimed": False})
		self.assertEqual(
			state["notes"],
			["Bo now drives on the Personal Vehicle drive: whoever drove it before can no longer travel."],
		)

	def test_without_the_crew_every_booking_waits_for_its_people(self):
		state = self.copy(keep_crew=False)
		self.assertEqual(state["travelers"], [])
		# The bookings still come, with nobody on them until the office ticks someone.
		self.assertEqual({t: len(c) for t, c in state["bookings"].items()},
			{"flights": 2, "accommodations": 1, "ground_transport": 2})
		self.assertEqual([c["members"] for cards in state["bookings"].values() for c in cards], [[]] * 5)
		self.assertEqual(state["freight"][0]["traveler"], "", "a shipment for nobody goes to the whole crew")
		self.assertEqual(state["bookings"]["ground_transport"][1]["mileage"]["driver"], "")
		self.assertEqual([g for g in state["gaps"] if g.get("employee")], [])
		# Nobody on the crew yet: nothing is dropped, the page seats whoever is ticked.
		self.assertEqual(state["notes"], [])
		self.assertEqual(planner.copy_state(self.source(), date(2026, 11, 2), active=set())["notes"], [])

	def test_the_copy_opens_with_the_gaps_its_first_save_will_show(self):
		state = self.copy()
		found = {(g["check"], g.get("group")) for g in state["gaps"]}
		(out, home), (room,), (rental, drive) = (state["bookings"][t] for t in planner.BOOKING_TABLES)
		shipment = state["freight"][0]["booking_group"]
		for key in (out["group"], home["group"], room["group"], rental["group"]):
			self.assertIn(("confirmation", key), found)
			self.assertIn(("cost", key), found)
		self.assertIn(("confirmation", shipment), found)
		self.assertIn(("cost", shipment), found)
		# Nobody books their own car.
		self.assertNotIn(("confirmation", drive["group"]), found)
		# No number yet, so no paperwork asked for; and everyone still has a bed and a way both
		# ways, the guest on his own two nights.
		self.assertEqual(completeness.paperwork_gaps(state["gaps"]), [])
		self.assertEqual([g for g in state["gaps"] if g["check"] in ("lodging", "travel")], [])
		named = next(g for g in state["gaps"] if g["check"] == "confirmation" and g["group"] == out["group"])
		self.assertEqual(named["employee_names"], ["Ann", "Bo"])

	# ------------------------------------------------------------------ the first save

	def test_the_first_save_creates_new_bookings_with_no_numbers_and_no_costs(self):
		source, state = self.source(), self.copy()
		doc = new_trip()
		notes = planner.apply_plan(doc, page_payload(state))
		self.assertEqual(notes, [])
		self.assertEqual(
			(doc.status, doc.purpose, doc.start_date, doc.end_date, doc.travel_for_name, doc.company),
			("Planning", "Pump rebuild", "2026-11-02", "2026-11-05", "PRJ-00580", "SF"),
		)
		self.assertEqual(
			[(t.employee, t.is_trip_lead, t.from_date, t.to_date) for t in doc.travelers],
			[("EMP-A", 1, "2026-11-02", "2026-11-05"), ("EMP-B", 0, "2026-11-03", "2026-11-05")],
		)
		old = {c["group"] for cards in source["bookings"].values() for c in cards}
		old |= {s["booking_group"] for s in source["freight"]}
		for table, ref in (("flights", "booking_reference"), ("accommodations", "booking_confirmation"),
				("ground_transport", "booking_reference"), ("freight", "tracking_number")):
			for r in getattr(doc, table):
				self.assertRegex(r.booking_group, r"^[0-9a-f]{12}$", table)
				self.assertNotIn(r.booking_group, old, table)
				self.assertIsNone(getattr(r, ref), table)
				self.assertEqual(r.cost, 0.0, table)
				self.assertEqual((r.paid_by, r.paid_by_traveler), (None, None), table)
				self.assertIsNone(getattr(r, "expense_claim", None), table)
		# One booking per card, one row per person on it.
		self.assertEqual(len({r.booking_group for r in doc.flights}), 2)
		self.assertEqual(
			[(r.traveler, r.departure_time) for r in doc.flights],
			[("EMP-A", "2026-11-02 07:05:00"), ("EMP-B", "2026-11-02 07:05:00"),
				("EMP-A", "2026-11-05 00:00:00"), ("EMP-B", "2026-11-05 00:00:00")],
		)
		# The guest is still a guest, pays nothing, and has his own two nights.
		self.assertEqual(
			[(r.traveler, r.guest, r.check_in_date, r.check_out_date) for r in doc.accommodations],
			[("EMP-A", 0, "2026-11-02", "2026-11-05"), ("EMP-B", 1, "2026-11-03", "2026-11-05")],
		)
		# The drive's miles, for the new trip's own claim.
		(miles,) = doc.mileage
		self.assertEqual(
			(miles.traveler, miles.distance, miles.date, miles.booking_group),
			("EMP-A", 42.0, "2026-11-02", doc.ground_transport[2].booking_group),
		)
		self.assertIsNone(getattr(miles, "expense_claim", None))
		(shipment,) = doc.freight
		self.assertEqual(
			(shipment.carrier, shipment.traveler, shipment.pickup_from, shipment.delivery_from),
			("ODFL", "EMP-B", "2026-10-28 08:00:00", "2026-11-02 00:00:00"),
		)
		(stop,) = doc.itinerary
		self.assertEqual((stop.date, stop.location, stop.activity_description), ("2026-11-03", "POI-1", "Pump rebuild"))
		self.assertIsNone(getattr(stop, "outcome_name", None))
		self.assertEqual(doc.documents, [])

	def test_without_the_crew_the_first_save_waits_for_people_on_every_booking(self):
		state = self.copy(keep_crew=False)
		with self.assertRaises(planner.PlanError):
			planner.apply_plan(new_trip(), page_payload(state))
		# The office picks Di and ticks her on everything.
		state["travelers"] = [
			{"name": None, "employee": "EMP-D", "employee_name": "Di", "is_trip_lead": 1, "from_date": None,
				"to_date": None}
		]
		for cards in state["bookings"].values():
			for card in cards:
				card["members"] = [{"name": None, "traveler": "EMP-D", "ref": "", "guest": 0}]
		doc = new_trip()
		self.assertEqual(planner.apply_plan(doc, page_payload(state)), [])
		self.assertEqual({r.traveler for r in doc.flights + doc.accommodations + doc.ground_transport}, {"EMP-D"})
		self.assertIsNone(doc.freight[0].traveler)  # the whole crew
		self.assertEqual(doc.mileage, [], "no driver named yet, so no miles")

	# ------------------------------------------------------------------ the endpoints

	def test_a_copy_needs_create_on_trips_and_read_on_the_trip(self):
		with self.assertRaises(planner.frappe.PermissionError):
			self.call("TRIP-2026-00007", "2026-11-02", create=False)
		self.assertEqual(self.calls, [("has_permission", "Travel Trip", "create")], "refused before it is even loaded")
		with self.assertRaises(planner.frappe.PermissionError):
			self.call("TRIP-2026-00007", "2026-11-02", read=False)
		self.assertEqual(self.calls[-2:], [("get_doc", "Travel Trip", "TRIP-2026-00007"), ("check_permission", "read")])
		for bad in ("", None, "next week"):
			with self.assertRaises(Refused) as refused:
				self.call("TRIP-2026-00007", bad)
			self.assertEqual(str(refused.exception), "Pick the new trip's first day.")

	def test_the_answer_is_the_state_the_lookups_and_the_trip_copied(self):
		answer = self.call("TRIP-2026-00007", "2026-11-02")
		self.assertEqual(set(answer), {"state", "lookups", "copied_from"})
		self.assertEqual(answer["copied_from"], "TRIP-2026-00007")
		self.assertEqual(answer["lookups"]["companies"], ["SF"])
		self.assertEqual(answer["state"]["name"], None)
		self.assertEqual(answer["state"]["trip"]["start_date"], "2026-11-02")
		# Only the lookups' (active) employees come over: Cy has left.
		self.assertEqual([t["employee"] for t in answer["state"]["travelers"]], ["EMP-A", "EMP-B"])
		# "Bring the same crew", however the desk posts the tick box: a JavaScript true arrives as
		# the text "true", which cint reads as 0.
		for flag in (0, "0", "false", "False", False):
			self.assertEqual(self.call("TRIP-2026-00007", "2026-11-02", keep_crew=flag)["state"]["travelers"], [], flag)
		for flag in (1, "1", "true", True, None):
			answer = self.call("TRIP-2026-00007", "2026-11-02", keep_crew=flag)
			self.assertEqual(len(answer["state"]["travelers"]), 2, flag)

	def test_the_list_is_every_trip_this_user_can_see_newest_first(self):
		asked = []

		def get_list(doctype, **kwargs):
			asked.append((doctype, kwargs))
			return []

		with mock.patch.object(planner.frappe, "get_list", get_list, create=True):
			self.assertEqual(planner.get_copyable_trips(), [])
		# Scoped by get_list, any status (the trip worth copying has usually finished), no money.
		self.assertEqual(
			asked,
			[
				(
					"Travel Trip",
					{
						"fields": ["name", "purpose", "status", "start_date", "end_date", "travel_for_doctype",
							"travel_for_name"],
						"order_by": "start_date desc",
						"limit_page_length": 50,
					},
				)
			],
		)

	def test_both_endpoints_are_whitelisted(self):
		source = _read(os.path.join(TRAVEL_DIR, "planner.py"))
		for method in ("get_copyable_trips", "copy_plan"):
			self.assertRegex(source, rf"@frappe\.whitelist\(\)\ndef {method}\(")

	# ------------------------------------------------------------------ where a copy came from
	#
	# v1.550.0 (the operations manager, 2026-09-28): the copy stores the trip it was made from, so the copy screen can
	# still name it after a reload, or when someone else made it. Before, only the page's memory
	# knew, and a reload let a second copy be made without a word.

	def save(self, plan, trip=None, stored=None, existing=("TRIP-2026-00007",), readable=("TRIP-2026-00007",)):
		"""``save_plan`` against a stubbed frappe, with everything but where a copy came from
		stubbed out. ``trip`` names a saved trip (an update), stored with ``copied_from=stored``;
		``existing`` and ``readable`` are the trips frappe says exist and this user may read.
		Returns the doc it saved; what it asked frappe is in ``self.asked``."""
		self.asked = asked = []
		doc = new_trip() if trip is None else repeat_job(name=trip, copied_from=stored)
		doc.is_new = lambda: trip is None
		doc.insert = lambda: asked.append("insert")
		doc.save = lambda: asked.append("save")
		doc.check_permission = lambda ptype: None

		def exists(doctype, name):
			asked.append(("exists", doctype, name))
			return name in existing

		def has_permission(doctype, ptype="read", doc=None, **k):
			asked.append(("has_permission", doctype, ptype, doc))
			return doc in readable

		with mock.patch.multiple(
			planner.frappe,
			create=True,
			parse_json=lambda value: json.loads(value) if isinstance(value, str) else value,
			new_doc=lambda doctype: doc,
			get_doc=lambda doctype, name: doc,
			has_permission=has_permission,
			db=types.SimpleNamespace(exists=exists),
		), mock.patch.multiple(
			planner,
			apply_plan=lambda doc, plan: [],
			get_state=lambda doc: {},
			_viewer=lambda: {},
			_check_not_stale=lambda doc, modified: None,
		):
			planner.save_plan(json.dumps(plan), trip)
		return doc

	def test_a_copys_first_save_stores_the_trip_it_was_copied_from(self):
		doc = self.save({"trip": {}, "copied_from": "TRIP-2026-00007"})
		self.assertEqual(doc.copied_from, "TRIP-2026-00007")
		self.assertEqual(
			self.asked,
			[
				("exists", "Travel Trip", "TRIP-2026-00007"),
				("has_permission", "Travel Trip", "read", "TRIP-2026-00007"),
				"insert",
			],
		)
		# A trip started blank says nothing, and is stored as copied from nothing.
		self.assertIsNone(self.save({"trip": {}}).copied_from)
		self.assertEqual(self.asked, ["insert"])

	def test_a_trip_gone_or_out_of_sight_is_not_stored_and_the_copy_is_saved_anyway(self):
		# Deleted since the copy was made: the copy is a trip of its own, so it is saved, as from
		# nothing, and nobody is asked whether they may read a trip that is not there.
		doc = self.save({"trip": {}, "copied_from": "TRIP-2026-00007"}, existing=())
		self.assertIsNone(doc.copied_from)
		self.assertEqual(self.asked, [("exists", "Travel Trip", "TRIP-2026-00007"), "insert"])
		# One this user may not read is not stored either: the copy screen lists copies by
		# copied_from, and a save must not be a way to plant a trip on someone else's list.
		doc = self.save({"trip": {}, "copied_from": "TRIP-2026-00007"}, readable=())
		self.assertIsNone(doc.copied_from)
		self.assertEqual(self.asked[-1], "insert")
		# Whatever else a JSON body can send.
		for bad in ("", "   ", None, 7, ["TRIP-2026-00007"], {"name": "TRIP-2026-00007"}):
			doc = self.save({"trip": {}, "copied_from": bad})
			self.assertIsNone(doc.copied_from, bad)
			self.assertEqual(self.asked, ["insert"], bad)
		self.assertEqual(self.save({"trip": {}, "copied_from": " TRIP-2026-00007 "}).copied_from, "TRIP-2026-00007")

	def test_a_saved_trip_never_changes_where_it_came_from(self):
		# Set once, on the first save: an update that says otherwise is not read at all.
		doc = self.save({"copied_from": "TRIP-2026-00008"}, trip="TRIP-2026-00010", stored="TRIP-2026-00007",
			existing=("TRIP-2026-00007", "TRIP-2026-00008"), readable=("TRIP-2026-00007", "TRIP-2026-00008"))
		self.assertEqual(doc.copied_from, "TRIP-2026-00007")
		self.assertEqual(self.asked, ["save"])
		doc = self.save({"copied_from": "TRIP-2026-00007"}, trip="TRIP-2026-00010", stored=None)
		self.assertIsNone(doc.copied_from, "a trip not made as a copy does not become one")

	def plan_for_copy_screen(self, *args, **kwargs):
		"""``get_plan`` against a stubbed frappe; the copies it asked ``get_list`` for are in
		``self.listed``."""
		self.listed = listed = []
		source = repeat_job()
		source.check_permission = lambda ptype: None
		source.has_permission = lambda ptype: True
		rows = [{"name": "TRIP-2026-00031", "purpose": "Pump rebuild", "status": "Planning",
			"start_date": "2026-11-02", "end_date": "2026-11-05"}]

		def get_list(doctype, **kw):
			listed.append((doctype, kw))
			return rows

		with mock.patch.multiple(
			planner.frappe, create=True, get_doc=lambda doctype, name: source, get_list=get_list
		), mock.patch.multiple(
			planner, get_state=lambda doc: {"name": doc.name}, _viewer=lambda: {}, _lookups=lambda: {}
		):
			return planner.get_plan(*args, **kwargs)

	def test_the_copy_screen_is_told_the_copies_still_ahead_or_under_way(self):
		for flag in (1, "1", "true", True):
			answer = self.plan_for_copy_screen("TRIP-2026-00007", copies=flag)
			self.assertEqual([row["name"] for row in answer["copies"]], ["TRIP-2026-00031"], flag)
		# Scoped by get_list (only copies this user can see); a finished copy is history, not a
		# duplicate in the making; the soonest first; no money.
		self.assertEqual(
			self.listed,
			[
				(
					"Travel Trip",
					{
						"filters": {
							"copied_from": "TRIP-2026-00007",
							"status": ["in", ["Planning", "Booked", "In Progress"]],
						},
						"fields": ["name", "purpose", "status", "start_date", "end_date"],
						"order_by": "start_date asc",
						"limit_page_length": planner.COPIES_SHOWN,
					},
				)
			],
		)

	def test_nothing_else_that_loads_a_trip_pays_for_the_copies(self):
		for kwargs in ({}, {"copies": 0}, {"copies": "0"}, {"copies": "false"}, {"copies": None}, {"copies": ""}):
			answer = self.plan_for_copy_screen("TRIP-2026-00007", **kwargs)
			self.assertEqual(set(answer), {"state", "lookups"}, kwargs)
			self.assertEqual(self.listed, [], kwargs)

	def test_the_trip_keeps_where_it_was_copied_from_where_nobody_can_type_it(self):
		meta = _load_json(TRAVEL_DIR, "doctype", "travel_trip", "travel_trip.json")
		field = next(f for f in meta["fields"] if f["fieldname"] == "copied_from")
		self.assertEqual((field["fieldtype"], field["options"]), ("Link", "Travel Trip"))
		self.assertEqual(field.get("read_only"), 1, "set by the first save, never typed on the form")
		self.assertEqual(field.get("no_copy"), 1, "the form's Duplicate is not a copy of this trip")
		self.assertEqual(field.get("search_index"), 1, "the copy screen looks trips up by it")
		order = meta["field_order"]
		self.assertEqual(order.index("copied_from"), order.index("closed_on") + 1)


# --------------------------------------------------------------------------- contracts


def _read(path):
	with io.open(path, encoding="utf-8") as fh:
		return fh.read()


def _load_json(*parts):
	return json.loads(_read(os.path.join(*parts)))


class TestContracts(unittest.TestCase):
	def test_page_and_server_share_the_same_fields(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		block = re.search(r"const TP_SHARED = \{(.*?)\n\};", source, re.S).group(1)
		for table, spec in planner.BOOKING_TABLES.items():
			match = re.search(rf"{table}:\s*\[(.*?)\]", block, re.S)
			self.assertIsNotNone(match, table)
			js_fields = re.findall(r'"([a-z_]+)"', match.group(1))
			self.assertEqual(sorted(js_fields), sorted(spec["shared"]), table)

	def test_page_and_server_share_the_freight_fields(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		block = re.search(r"const TP_FREIGHT = \[(.*?)\];", source, re.S).group(1)
		self.assertEqual(re.findall(r'"([a-z_]+)"', block), list(planner.FREIGHT_FIELDS))
		meta = _load_json(TRAVEL_DIR, "doctype", "trip_freight", "trip_freight.json")
		fields = {f["fieldname"] for f in meta["fields"]}
		self.assertTrue(set(planner.FREIGHT_FIELDS) <= fields)
		# A shipment's id (trip files, 2026-09-26), last on both lists: the page sends its key
		# there, as a card sends its group.
		self.assertEqual(planner.FREIGHT_FIELDS[-1], "booking_group")

	def test_page_and_server_share_the_document_fields(self):
		# A file's row, as the page sends it and planner.merge_documents reads it. A field on one
		# list and not the other is dropped with no error.
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		block = re.search(r"const TP_DOCUMENT = \[(.*?)\];", source, re.S).group(1)
		self.assertEqual(re.findall(r'"([a-z_]+)"', block), list(planner.DOCUMENT_FIELDS))
		meta = _load_json(TRAVEL_DIR, "doctype", "trip_document", "trip_document.json")
		self.assertTrue(set(planner.DOCUMENT_FIELDS) <= {f["fieldname"] for f in meta["fields"]})

	def test_the_pages_file_kinds_are_the_trip_document_kinds(self):
		# The page's Kind menu, in the Select's order: a kind the page offers and the server does
		# not know makes the whole save refused.
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		kinds = re.findall(r'"([^"]+)"', re.search(r"const TP_DOC_KINDS = \[(.*?)\];", source, re.S).group(1))
		meta = _load_json(TRAVEL_DIR, "doctype", "trip_document", "trip_document.json")
		field = next(f for f in meta["fields"] if f["fieldname"] == "kind")
		self.assertEqual(kinds, [o for o in field["options"].split("\n") if o])
		icons = re.search(r"const TP_DOC_ICONS = \{(.*?)\n\};", source, re.S).group(1)
		keys = [quoted or bare for quoted, bare in re.findall(r'^\t(?:"([^"]+)"|(\w+)):', icons, re.M)]
		self.assertEqual(sorted(keys), sorted(kinds), "every kind has its icon")
		defaults = re.search(r"const TP_DOC_DEFAULT_KIND = \{(.*?)\n\};", source, re.S).group(1)
		self.assertLessEqual(set(re.findall(r':\s*"([^"]+)"', defaults)), set(kinds))

	def test_freight_is_a_cost_table_everywhere_money_is_counted(self):
		from erpnext_enhancements.travel_management import COST_TABLES

		self.assertEqual(COST_TABLES.get("freight"), "Trip Freight")
		trip_meta = _load_json(TRAVEL_DIR, "doctype", "travel_trip", "travel_trip.json")
		table = next(f for f in trip_meta["fields"] if f["fieldname"] == "freight")
		self.assertEqual((table["fieldtype"], table["options"]), ("Table", "Trip Freight"))
		# A cancelled claim must clear the stamp on freight rows too, or they stay
		# unclaimable forever.
		self.assertIn('"Trip Freight"', _read(os.path.join(TRAVEL_DIR, "integrations.py")))
		self.assertIn('"Trip Freight",', _read(os.path.join(TRAVEL_DIR, "api.py")))
		report = _read(os.path.join(TRAVEL_DIR, "report", "travel_spend_by_category", "travel_spend_by_category.py"))
		self.assertIn('("freight", "Trip Freight", "freight")', report)

	def test_the_time_range_fields_exist(self):
		expected = {
			"trip_ground_transport": {"arrival_datetime": "Datetime", "cargo": "Small Text"},
			"trip_accommodation": {"check_in_time": "Time", "check_out_time": "Time"},
			"trip_agenda": {"end_time": "Time"},
		}
		for doctype, wanted in expected.items():
			meta = _load_json(TRAVEL_DIR, "doctype", doctype, f"{doctype}.json")
			fields = {f["fieldname"]: f["fieldtype"] for f in meta["fields"]}
			for fieldname, fieldtype in wanted.items():
				self.assertEqual(fields.get(fieldname), fieldtype, f"{doctype}.{fieldname}")
				self.assertIn(fieldname, meta["field_order"])

	def test_every_method_the_page_calls_is_whitelisted(self):
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		planner_source = _read(os.path.join(TRAVEL_DIR, "planner.py"))
		called = set(re.findall(r"travel_management\.planner\.(\w+)", source))
		# Changed on purpose in PR 4 (the operations manager, 2026-09-26): "Copy a past trip" lists the trips to copy
		# (get_copyable_trips) and asks for the copy (copy_plan).
		self.assertEqual(
			called,
			{"get_plan", "get_recent_plans", "save_plan", "place_to_poi", "get_copyable_trips", "copy_plan"},
		)
		for method in called:
			self.assertRegex(planner_source, rf"@frappe\.whitelist\([^)]*\)\ndef {method}\(")

	def test_every_travel_endpoint_the_page_calls_is_whitelisted(self):
		# The views (get_trip_views), View as's email preview and the itinerary email live in
		# api/travel.py, not planner.py, so the set above does not see them.
		source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		api_source = _read(os.path.join(APP_DIR, "api", "travel.py"))
		called = set(re.findall(r"erpnext_enhancements\.api\.travel\.(\w+)", source))
		self.assertEqual(called, {"get_trip_views", "preview_itinerary_email", "send_itinerary_email"})
		for method in called:
			self.assertRegex(api_source, rf"@frappe\.whitelist\([^)]*\)\ndef {method}\(")

	def test_the_forms_trip_views_are_views_the_page_has(self):
		# The form opens the page on a view by its key (frappe.set_route with {trip, view}); a
		# key the page does not know would open the step instead, with no error.
		page = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		form = _read(os.path.join(APP_DIR, "public", "js", "travel_trip.js"))
		views = re.findall(r'"(\w+)"', re.search(r"const TP_VIEWS = \[(.*?)\];", page, re.S).group(1))
		# The Map joined the four views in PR 3 of the program (the operations manager, 2026-09-26).
		self.assertEqual(views, ["overview", "grid", "compare", "person", "map"])
		block = re.search(r"const TRIP_VIEWS = \[(.*?)\n\];", form, re.S).group(1)
		offered = re.findall(r"\['(\w+)', __\(", block) + re.findall(r"open_trip_view\(frm, '(\w+)'", form)
		self.assertTrue(offered)
		self.assertLessEqual(set(offered), set(views))
		self.assertEqual(set(offered), set(views), "every view is offered on the form")
		# ...and on the page's own view bar (View as is its person menu), and each one is drawn.
		bar = re.search(r"\n\trender_view_bar\(\) \{(.*?)\n\t\}\n", page, re.S).group(1)
		self.assertEqual(set(re.findall(r'\["(\w+)", __\(', bar)) | {"person"}, set(views))
		draw = re.search(r"\n\trender_view\(view\) \{(.*?)\n\t\}\n", page, re.S).group(1)
		self.assertEqual(set(re.findall(r"\n\t\t\t(\w+): \(\) => this\.view_", draw)), set(views))

	def test_the_map_loads_google_maps_only_through_the_shared_loader(self):
		# One loader per page (google_maps_loader.js): the Map asks it for every library whose
		# symbols it uses, or those symbols are undefined at runtime. tests/test_google_maps_loader
		# walks public/js only, and this page lives in the Travel Management module.
		code = _strip_js_comments(_read(os.path.join(PAGE_DIR, "plan_a_trip.js")))
		self.assertNotIn("maps.googleapis.com/maps/api/js", code)
		self.assertNotIn("(g=>{", code.replace(" ", ""))
		self.assertEqual(code.count("EEGoogleMaps.load("), 1)
		self.assertIn("window.EEGoogleMaps.load({ apiKey: maps.api_key, libraries: TP_MAP_LIBRARIES })", code)
		libraries = set(re.findall(r'"(\w+)"', re.search(r"const TP_MAP_LIBRARIES = \[(.*?)\];", code).group(1)))
		needs = {
			"AdvancedMarkerElement": "marker",
			"maps.Marker(": "marker",
			"Geocoder(": "geocoding",
			"DirectionsService(": "routes",
			"computeRoutes": "routes",
			"PlaceAutocompleteElement": "places",
			"spherical": "geometry",
		}
		for symbol, library in needs.items():
			if symbol in code:
				self.assertIn(library, libraries, f"the page uses {symbol} without loading '{library}'")
		# The map's style comes from the loader too: a Map ID or the dark styles, never both.
		self.assertIn("window.EEGoogleMaps.mapOptions(", code)

	def test_the_trip_sheet_is_spelled_in_one_place_and_asks_for_chrome(self):
		# frappe's download_pdf makes the PDF with wkhtmltopdf unless the request names a
		# generator, whatever the Print Format says; the sheet is laid out for Chrome.
		code = _strip_js_comments(_read(os.path.join(PAGE_DIR, "plan_a_trip.js")))
		self.assertEqual(code.count("frappe.utils.print_format.download_pdf"), 1)
		helper = re.search(r"\nfunction tp_sheet_url\(trip, as\) \{(.*?)\n\}\n", code, re.S)
		self.assertIsNotNone(helper, "tp_sheet_url() is gone")
		for part in ("doctype=Travel%20Trip", "format=Trip%20Sheet", "no_letterhead=1", "pdf_generator=chrome", "&as="):
			self.assertIn(part, helper.group(1))
		local = re.search(r"\nfunction tp_local_url\(url\) \{(.*?)\n\}\n", code, re.S)
		self.assertIsNotNone(local, "tp_local_url() is gone")
		# ...and no backslash anywhere: a browser reads "/\host" as "//host".
		self.assertIn(r"/^\/(?![/\\])[^\s\\]*$/.test(", local.group(1))
		# Review, the Overview and View as each open it. Changed on purpose (2026-09-27): only
		# Review spells the address (its answer carries none), and only when the server says the
		# format exists; the views draw the server's address, one of this site's, or nothing.
		# frappe prints a missing format as Standard, costs included, so a page that spelled its
		# own address whenever the server sent none linked the priced copy.
		self.assertEqual(code.count("this.sheet_link("), 3)
		self.assertEqual(code.count("tp_sheet_url("), 2, "its definition and the Review step")
		self.assertIn(
			"if (s.sheet_available === true) "
			'this.sheet_link($actions, __("Print the trip sheet"), tp_sheet_url(s.name));',
			code,
		)
		self.assertIn("const sheet = tp_local_url(data.sheet_url);", code)
		self.assertIn("const sheet = tp_local_url((data.people_sheet_urls || {})[employee]);", code)

	def test_the_pages_trip_sheet_address_is_the_servers(self):
		# The server spells the Trip Sheet's address in views.trip_sheet_url and sends it
		# (get_trip_views' sheet_url and people_sheet_urls, get_trip_itinerary's sheet_url and
		# my_sheet_url). The page spells it once more, for the Review step, whose answer
		# (get_plan) carries none. Run, not grepped: the two must be the same address, character
		# for character, and so must the two harnesses' fake servers.
		from erpnext_enhancements.travel_management import views

		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		code = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		helpers = "".join(
			re.search(rf"\nfunction {name}\(.*?\n\}}\n", code, re.S).group(0) for name in ("tp_local_url", "tp_sheet_url")
		)
		cases = [["TRIP-2026-00001", ""], ["TRIP-2026-00001", "HR-EMP-00042"], ["TRIP 7/B", "EMP #1&x=2"]]
		script = helpers + f"process.stdout.write(JSON.stringify({json.dumps(cases)}.map(([t, a]) => tp_sheet_url(t, a))));"
		result = subprocess.run(
			[node, "-e", script], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(json.loads(result.stdout), [views.trip_sheet_url(t, a or None) for t, a in cases])
		# The fake servers in both harnesses send what the real one would.
		web = _read(os.path.join(os.path.dirname(APP_DIR), "scripts", "test_web_flow_history.js"))
		self.assertIn(f'const SHEET = "{views.trip_sheet_url("TRIP-A")}";', web)
		wizard = _read(os.path.join(os.path.dirname(APP_DIR), "scripts", "test_wizard_back_forward.mjs"))
		self.assertIn(f'const sheet = "{views.trip_sheet_url("TRIP-5")}";', wizard)

	def test_a_contact_link_is_built_in_one_place_each(self):
		# A phone or an email on the contacts is typed in by people (a Supplier's address, a
		# Contact): tel: is built from digits and a leading + only, mailto: only from an address
		# that is plainly one, and a link the server built is shown only when it is https.
		code = _strip_js_comments(_read(os.path.join(PAGE_DIR, "plan_a_trip.js")))
		for scheme, helper in (("tel:", "tp_tel"), ("mailto:", "tp_mailto")):
			# The scheme as it opens a string (a bare "tel:" is also the end of "hotel:").
			self.assertEqual(len(re.findall(rf"[`\"']{scheme}", code)), 1, scheme)
			body = re.search(rf"\nfunction {helper}\((\w+)\) \{{(.*?)\n\}}\n", code, re.S).group(2)
			self.assertIn(f"`{scheme}", body)
		# Changed on purpose in PR 3's integration: tp_tel follows /itinerary's telHref and the
		# server's views.tel_href (a spelled-out number is not dialed), run below, rather than
		# keeping every digit and plus sign.
		tel = re.search(r"\nfunction tp_tel\(phone\) \{(.*?)\n\}\n", code, re.S).group(1)
		self.assertIn('.replace(/\\D/g, "")', tel)
		contacts = re.search(r"\n\tcontacts_block\(\$parent, contacts, hotels\) \{(.*?)\n\t\}\n", code, re.S).group(1)
		self.assertIn("tp_https(hotel.urgent_care_url)", contacts)
		self.assertIn("tp_https(hotel.directions_url)", contacts)

	#: A phone as people type it, and the tel: link every surface makes of it (None: shown as
	#: typed, never dialed).
	PHONES = (
		("(801) 555-0100", "tel:8015550100"),
		("+1 801.555.0100", "tel:+18015550100"),
		("  +44 20 7946 0958 ", "tel:+442079460958"),
		("801-555-0100 ext. 4", "tel:8015550100"),
		("(801) 555-0100 x12", "tel:8015550100"),
		("801-555-0100#3", "tel:8015550100"),
		("tel:+1 (702) 555-0123;ext=4", "tel:+17025550123"),
		("Front desk: 702-555-0150", "tel:7025550150"),
		("911", "tel:911"),
		("1-800-FLOWERS", None),
		("555-CALL-123", None),
		("702-555-0150 or 702-555-0151", None),
		("12", None),
		("1234567890123456", None),
		("call the front desk", None),
		("", None),
		(None, None),
	)

	def test_every_surface_dials_the_same_number(self):
		# Plan a Trip (tp_tel), /itinerary (telHref) and the server (views.tel_href: the email's
		# Contacts table and the printed Trip Sheet) each make the tel: links for the same
		# contacts card. Before PR 3's integration they had three rules, and the server's and the
		# page's dialed "1-800-FLOWERS" as 1800. Run, not grepped.
		from erpnext_enhancements.travel_management import views

		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		page = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		phone = _read(os.path.join(APP_DIR, "public", "js", "travel", "itinerary.js"))
		tp_tel = re.search(r"\nfunction tp_tel\(phone\) \{.*?\n\}\n", page, re.S).group(0)
		start = phone.index("\n\tfunction telHref(")
		tel_href = phone[start : phone.index("\n\t}\n", start) + 3]
		cases = [value for value, _ in self.PHONES]
		script = (
			tp_tel
			+ tel_href
			+ f"const cases = {json.dumps(cases)};"
			+ "process.stdout.write(JSON.stringify({page: cases.map(tp_tel), phone: cases.map(telHref)}));"
		)
		result = subprocess.run(
			[node, "-e", script], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		got = json.loads(result.stdout)
		expected = [want for _, want in self.PHONES]
		self.assertEqual([views.tel_href(value) for value in cases], expected, "views.tel_href")
		self.assertEqual([value or None for value in got["page"]], expected, "plan_a_trip.js tp_tel")
		self.assertEqual([value or None for value in got["phone"]], expected, "itinerary.js telHref")

	def test_the_harness_knows_every_step(self):
		# scripts/test_wizard_back_forward.mjs records each render by TP_KEYS[this.step], a
		# copy of the page's step order: a step added to one and not the other mislabels every
		# render, and the views, which are not steps, must not be added to either.
		page = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		harness = _read(os.path.join(os.path.dirname(APP_DIR), "scripts", "test_wizard_back_forward.mjs"))
		steps = re.findall(r'key: "(\w+)"', re.search(r"const TP_STEPS = \[(.*?)\n\];", page, re.S).group(1))
		keys = re.findall(r'"(\w+)"', re.search(r"const TP_KEYS = \[(.*?)\];", harness).group(1))
		self.assertEqual(keys, steps)
		self.assertEqual(steps[-1], "review")

	def test_the_page_is_open_to_everyone_who_can_create_a_trip(self):
		page = _load_json(PAGE_DIR, "plan_a_trip.json")
		trip_meta = _load_json(TRAVEL_DIR, "doctype", "travel_trip", "travel_trip.json")
		creators = {p["role"] for p in trip_meta["permissions"] if p.get("create")}
		self.assertEqual({r["role"] for r in page["roles"]}, creators)
		self.assertEqual((page["name"], page["module"]), ("plan-a-trip", "Travel Management"))

	def test_the_child_tables_carry_the_new_fields(self):
		for doctype in ("trip_flight", "trip_ground_transport", "trip_accommodation", "trip_mileage"):
			meta = _load_json(TRAVEL_DIR, "doctype", doctype, f"{doctype}.json")
			fields = {f["fieldname"]: f for f in meta["fields"]}
			self.assertIn("booking_group", fields, doctype)
			self.assertIn("booking_group", meta["field_order"], doctype)
			if doctype in ("trip_flight", "trip_ground_transport"):
				self.assertEqual(fields["leg"]["options"].split("\n"), ["", "Outbound", "Return", "During Trip"])

	def test_ground_transport_offers_every_unbooked_type_and_no_longer_demands_a_vehicle(self):
		meta = _load_json(TRAVEL_DIR, "doctype", "trip_ground_transport", "trip_ground_transport.json")
		fields = {f["fieldname"]: f for f in meta["fields"]}
		options = set(fields["transport_type"]["options"].split("\n"))
		self.assertTrue(completeness.UNBOOKED_TRANSPORT <= options)
		# Neither vehicle master holds a single record on prod; a mandatory Vehicle would make
		# "Company vehicle" impossible to enter.
		self.assertNotIn("mandatory_depends_on", fields["vehicle"])

	def test_the_workspace_tile_opens_the_page(self):
		ws = _load_json(TRAVEL_DIR, "workspace", "travel_management", "travel_management.json")
		shortcut = next(s for s in ws["shortcuts"] if s["label"] == "Plan a Trip")
		self.assertEqual((shortcut["type"], shortcut["link_to"]), ("Page", "plan-a-trip"))
		names = [b["data"].get("shortcut_name") for b in json.loads(ws["content"]) if b["type"] == "shortcut"]
		self.assertIn("Plan a Trip", names)
		self.assertNotIn("New Travel Trip", names)
		# Age-gated on import: an unbumped stamp never reaches an existing site.
		self.assertGreater(ws["modified"], "2026-06-12 14:00:00.000000")

	def test_the_workspace_reload_patch_is_registered(self):
		patches = _read(os.path.join(APP_DIR, "patches.txt"))
		self.assertIn("erpnext_enhancements.patches.reload_travel_workspace_for_plan_a_trip", patches)
		self.assertLess(patches.index("[post_model_sync]"), patches.index("reload_travel_workspace_for_plan_a_trip"))

	def test_the_copy_screens_days_are_counted_in_utc(self):
		# The copy screen's first day (the next weekday after today) and its "The new trip: ..."
		# line are date arithmetic in the browser. Counted from the ISO strings in UTC, a
		# daylight-saving change or a phone in another time zone never moves a day; the same sum
		# on local midnights puts Sun, Mar 8 2026 plus a day at 11 PM on the 8th in Denver. Run,
		# not grepped, in two time zones either side of the date line.
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		code = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		helpers = "".join(
			re.search(rf"\nfunction {name}\(.*?\n\}}\n", code, re.S).group(0)
			for name in ("tp_add_days", "tp_next_weekday")
		)
		adds = [
			["2026-12-31", 1],
			["2026-03-07", 1],
			["2026-03-08", 1],
			["2026-10-31", 2],
			["2028-02-28", 1],
			["2026-10-01", -1],
			["2026-10-01", 0],
			["", 3],
			["not a date", 1],
		]
		days = ["2026-09-24", "2026-09-25", "2026-09-26", "2026-09-27", "2026-12-31", ""]
		script = helpers + (
			f"process.stdout.write(JSON.stringify({{add: {json.dumps(adds)}.map(([d, n]) => tp_add_days(d, n)),"
			f" next: {json.dumps(days)}.map(tp_next_weekday)}}));"
		)
		for tz in ("America/Denver", "Pacific/Auckland"):
			# Set inside the script: node on Windows ignores a TZ in its environment at start-up.
			zoned = f"process.env.TZ = {json.dumps(tz)};" + script
			result = subprocess.run(
				[node, "-e", zoned], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
			)
			self.assertEqual(result.returncode, 0, result.stderr)
			got = json.loads(result.stdout)
			self.assertEqual(
				got["add"],
				["2027-01-01", "2026-03-08", "2026-03-09", "2026-11-02", "2028-02-29", "2026-09-30", "2026-10-01", "", ""],
				tz,
			)
			# Thu -> Fri; Fri, Sat and Sun -> Mon; the last Thursday of the year -> Fri, Jan 1.
			self.assertEqual(
				got["next"], ["2026-09-25", "2026-09-28", "2026-09-28", "2026-09-28", "2027-01-01", ""], tz
			)

	def test_the_forms_copy_trip_opens_the_pages_copy_screen(self):
		# The form's "Copy trip" hands its trip over the way its other buttons do, through
		# frappe.route_options, as `copy`, which the page reads and consumes in route_args. A key
		# the page did not read would open the list instead, with no error.
		form = _strip_js_comments(_read(os.path.join(APP_DIR, "public", "js", "travel_trip.js")))
		self.assertIn("frappe.set_route('plan-a-trip', { copy: frm.doc.name });", form)
		# Under Create since v1.876.0: at most two buttons in a form's page head.
		self.assertIn("frm.add_custom_button(__('Copy trip'), () => copy_trip(frm), __('Create'));", form)
		# ...for a saved trip only: after refresh's return for a new one.
		refresh = re.search(r"\n\trefresh\(frm\) \{(.*?)\n\t\},\n", form, re.S).group(1)
		self.assertLess(refresh.index("if (frm.is_new()) return;"), refresh.index("__('Copy trip')"))
		page = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		body = re.search(r"\n\troute_args\(\) \{(.*?)\n\t\}\n", page, re.S).group(1)
		self.assertIn('copy: pick("copy")', body)

	def test_the_copy_list_and_screen_show_no_money(self):
		# "All but money" (the operations manager, 2026-09-26): the past trips on the list and the copy screen's
		# account of what a trip had name no cost, payer or bill — the copy leaves them behind,
		# and a crew member can open this page. (The words "costs are left behind" are fine.)
		code = _strip_js_comments(_read(os.path.join(PAGE_DIR, "plan_a_trip.js")))
		for signature in (
			r"copy_list\(past\)",
			r"copy_source_card\(\$parent, s, trip\)",
			r"draw_copy\(\)",
			r"copy_made_note\(\$parent\)",
		):
			found = re.search(rf"\n\t{signature} \{{(.*?)\n\t\}}\n", code, re.S)
			self.assertIsNotNone(found, f"{signature} is gone")
			for money in (".cost", "paid_by", "billable", "format_currency", "mileage", "currency"):
				self.assertNotIn(money, found.group(1), f"{signature} reads {money}")

	def test_node_check(self):
		self._node_check()

	def _node_check(self):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		for path in (
			os.path.join(PAGE_DIR, "plan_a_trip.js"),
			os.path.join(APP_DIR, "public", "js", "travel_trip.js"),
			os.path.join(APP_DIR, "public", "js", "travel", "travel_trip_list.js"),
			os.path.join(APP_DIR, "public", "js", "travel", "itinerary.js"),
		):
			result = subprocess.run([node, "--check", path], capture_output=True, text=True, check=False)
			self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")


class TestPageRouting(unittest.TestCase):
	"""v1.520.0 shipped a page whose buttons only redrew the landing ("it just refreshes").

	In frappe v16, ``frappe.set_route("plan-a-trip", {trip: X})`` does not put ``?trip=X``
	in the address bar: ``make_url`` moves the object into ``frappe.route_options`` and
	``push_state`` writes the path alone. The page read only ``location.search``, so every
	route it was sent to looked empty. The browser harness that "passed" had faked
	``set_route`` to write the query string, which is exactly the behaviour frappe lacks.
	"""

	def setUp(self):
		self.source = _read(os.path.join(PAGE_DIR, "plan_a_trip.js"))
		# Absence checks run on code only: the comments explaining each rule quote the very
		# call they forbid.
		self.code = _strip_js_comments(self.source)

	def test_the_page_reads_frappe_route_options(self):
		body = re.search(r"\n\troute_args\(\) \{(.*?)\n\t\}\n", self.source, re.S)
		self.assertIsNotNone(body, "route_args() is gone")
		self.assertIn("frappe.route_options", body.group(1))
		# ...and consumes it, or a later plain visit replays the last trip.
		self.assertIn("delete options[key]", body.group(1))

	def test_the_page_never_routes_to_itself(self):
		self.assertIsNone(re.search(r"frappe\.set_route\(\s*[\"']plan-a-trip", self.code))

	def test_the_route_is_handled_once_per_show(self):
		# frappe fires on_page_show right after on_page_load; handling the route in the
		# constructor too consumed route_options twice and raced two renders.
		self.assertEqual(self.code.count(".handle_route()"), 1)
		self.assertIn("wrapper.trip_planner.handle_route()", self.code)

	def test_step_changes_are_history_entries(self):
		# Every address write used to be replaceState, so Back from any step left the page. A
		# move the user makes pushes; one Back/Forward asked for (go's from_route) never does.
		self.assertIn("window.history.pushState(", self.code)
		self.assertRegex(self.code, r"\n\tgo\(index, from_route\) \{")
		self.assertIn("this.show_step(index, !from_route)", self.code)
		self.assertIn("this.set_address(this.address_args(), push)", self.code)

	def test_back_is_never_held_up(self):
		# Back used to go through the same blocking save as Next: one half-finished card showed
		# "A few things to fill in first" on every press of Back and overwrote each entry it
		# refused. A move back saves quietly and moves whatever the answer.
		body = re.search(r"\n\tgo\(index, from_route\) \{(.*?)\n\t\}\n", self.code, re.S)
		self.assertIsNotNone(body, "go() is gone")
		back = re.search(
			r"if \(index < this\.step \|\| \(from_route && this\.route_delta > 0\)\) \{(.*?)\n\t\t\}",
			body.group(1),
			re.S,
		)
		self.assertIsNotNone(back, "go() no longer lets a move back through before its checks")
		self.assertIn("this.save({ quiet: true })", back.group(1))
		self.assertNotIn("if (!ok) return", back.group(1))

	def test_a_refused_forward_says_why_after_going_back(self):
		# frappe closes any open dialog on every route change, so a refusal shown before the
		# history.go that undoes the move would vanish unread: it is left for handle_route.
		body = re.search(r"\n\trefuse_route\(delta, say\) \{(.*?)\n\t\}\n", self.code, re.S)
		self.assertIsNotNone(body, "refuse_route() is gone")
		code = body.group(1)
		self.assertLess(code.index("this.return_notice ="), code.index("window.history.go(delta)"))
		self.assertNotIn("say();\n\t\t\twindow.history.go", code)

	def test_the_pages_own_entries_are_told_apart(self):
		# Back onto a "?new=1" entry the page wrote must reopen the trip started there (saved
		# since, with a name), not start a blank one: that entry's history.state says which.
		body = re.search(r"\n\thandle_route\(\) \{(.*?)\n\t\}\n", self.source, re.S)
		self.assertIsNotNone(body, "handle_route() is gone")
		self.assertIn("this.history_mark()", body.group(1))

	def test_back_and_forward_executed(self):
		# The behaviour itself: the real page, run against a port of the v16 router, by
		# scripts/test_wizard_back_forward.mjs. Run from here because a node step of its own
		# would need its own line in ci.yml.
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		harness = os.path.join(os.path.dirname(APP_DIR), "scripts", "test_wizard_back_forward.mjs")
		result = subprocess.run(
			[node, harness, "plan-a-trip"],
			capture_output=True,
			text=True,
			encoding="utf-8",
			errors="replace",
			check=False,
			timeout=120,
		)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn(" 0 failed", result.stdout)

	def test_the_views_are_read_from_the_route_and_consumed(self):
		# &view= and &as= reach the page in frappe.route_options like &trip= does (the form's
		# "Trip views" buttons, a reload of a view). Read and deleted there, or a later plain
		# visit to the page replays the last view.
		body = re.search(r"\n\troute_args\(\) \{(.*?)\n\t\}\n", self.source, re.S).group(1)
		self.assertIn('view: pick("view")', body)
		self.assertIn('as: pick("as")', body)

	def test_a_views_address_keeps_one_key_order(self):
		# leave_view and back_one_step compare query strings as written: trip, step, view, as.
		body = re.search(r"\n\taddress_args\(\) \{(.*?)\n\t\}\n", self.code, re.S)
		self.assertIsNotNone(body, "address_args() is gone")
		code = body.group(1)
		self.assertIn("{ trip: this.state.name, step: step }", code)
		self.assertLess(code.index("args.view ="), code.index("args.as ="))
		# A trip with no name yet is {new, step}: a copy of a past trip starts on that address
		# too (test_the_copy_screen_and_its_copy_are_entries_the_page_writes).
		self.assertIn("{ new: 1, step: step }", code)

	def test_the_copy_screen_is_read_from_the_route_and_consumed(self):
		# ?copy= reaches the page in frappe.route_options like &trip= does (the form's "Copy
		# trip", a reload of the copy screen). Read and deleted there, or a later plain visit to
		# the page replays the copy screen instead of showing the list.
		body = re.search(r"\n\troute_args\(\) \{(.*?)\n\t\}\n", self.source, re.S).group(1)
		self.assertIn('copy: pick("copy")', body)

	def test_the_copy_screen_and_its_copy_are_entries_the_page_writes(self):
		# The copy screen is its own entry, ?copy=<trip> and nothing else. The copy it makes
		# starts as a new trip does, on its own "?new=1&step=trip" entry — address_args' key
		# order for a trip with no name, which back_one_step compares as written — pushed once
		# it is drawn, with a draft of its own. All through set_address: never raw pushState,
		# never frappe.set_route to this page.
		def body(signature):
			found = re.search(rf"\n\t{signature} \{{(.*?)\n\t\}}\n", self.code, re.S)
			self.assertIsNotNone(found, f"{signature} is gone")
			return found.group(1)

		open_copy = body(r"open_copy\(trip\)")
		self.assertIn("this.set_address({ copy: trip }, true);", open_copy)
		self.assertLess(open_copy.index("++this.nav_seq"), open_copy.index("this.set_address("))
		# Back/Forward onto it, a reload, the form's button: its entry is named in place.
		self.assertIn("this.set_address({ copy: trip });", body(r"render_copy\(trip\)"))
		start = body(r"start_copy\(data, source\)")
		self.assertIn('this.set_address({ new: 1, step: "trip" }, true);', start)
		self.assertLess(start.index("this.render()"), start.index("this.set_address("))
		self.assertLess(start.index("this.draft_id = frappe.utils.get_random(8);"), start.index("this.set_address("))
		# A copy_plan answer for a screen already left is dropped, and one press makes one copy.
		make = body(r"make_copy\(\)")
		self.assertIn("if (seq !== this.nav_seq || this.away || this.copy !== copy) return false;", make)
		self.assertIn("if (!copy || !copy.source || copy.making) return;", make)
		# Back/Forward onto the copy screen is route()'s: after a trip and a new one, before the list.
		route = body(r"route\(args, mark\)")
		self.assertLess(route.index("if (args.new) {"), route.index("if (args.copy) {"))
		self.assertLess(route.index("this.render_copy(args.copy)"), route.index("this.render_landing()"))
		# A copy is unsaved until its first save, so its first Next saves it as a new trip's does.
		self.assertIn('this.baseline = "";', body(r"adopt_copy\(state\)"))
		for signature in (
			r"open_copy\(trip\)",
			r"render_copy\(trip\)",
			r"draw_copy\(\)",
			r"make_copy\(\)",
			r"start_copy\(data, source\)",
			r"leave_copy\(\)",
			r"copy_made_note\(\$parent\)",
		):
			code = body(signature)
			for forbidden in ("pushState", "replaceState", "set_route("):
				self.assertNotIn(forbidden, code, f"{signature} calls {forbidden}")

	def test_a_view_is_an_entry_the_page_writes_and_redraws(self):
		# Opening a view pushes through set_address once it is drawn (never raw pushState, never
		# frappe.set_route to this page); Back/Forward onto or off a view is handled before
		# jump_to, because go() with the step already on screen draws nothing.
		enter = re.search(r"\n\tenter_view\(view, as, from_route, step\) \{(.*?)\n\t\}\n", self.code, re.S)
		self.assertIsNotNone(enter, "enter_view() is gone")
		self.assertIn("this.set_address(this.address_args(), !from_route)", enter.group(1))
		self.assertNotIn("pushState", enter.group(1))
		self.assertLess(enter.group(1).index("this.render()"), enter.group(1).index("this.set_address("))
		route = re.search(r"\n\troute\(args, mark\) \{(.*?)\n\t\}\n", self.code, re.S).group(1)
		self.assertLess(route.index("this.route_view(args, mark)"), route.index("this.jump_to("))

	def test_the_maps_day_chips_and_the_trip_sheet_write_no_history(self):
		# The Map is a view (its own entry, through enter_view like the others); its day chips are
		# a choice on that screen, and the trip sheet opens in a new tab: neither is a place to go
		# Back to. Nothing in the map's drawing, its Google Maps helper or the sheet's link touches
		# history, routes, or redraws the page (a redraw would rebuild the map from Google).
		for name, signature in (
			("view_map", r"view_map\(\$view, data\)"),
			("map_list", r"map_list\(\$list, places, day_list, day, start\)"),
			("sheet_link", r"sheet_link\(\$parent, label, url\)"),
			("contacts_block", r"contacts_block\(\$parent, contacts, hotels\)"),
		):
			body = re.search(rf"\n\t{signature} \{{(.*?)\n\t\}}\n", self.code, re.S)
			self.assertIsNotNone(body, f"{name}() is gone")
			for forbidden in ("history.", "set_address(", "open_view(", "enter_view(", "set_route(", "this.render()", "window.open("):
				self.assertNotIn(forbidden, body.group(1), f"{name} calls {forbidden}")
		tp_map = re.search(r"\nclass TpTripMap \{(.*?)\n\}\n", self.code, re.S)
		self.assertIsNotNone(tp_map, "TpTripMap is gone")
		for forbidden in ("history.", "set_address(", "set_route(", "innerHTML", ".render("):
			self.assertNotIn(forbidden, tp_map.group(1))
		# A marker's popup is built from elements, never from HTML in the data.
		self.assertIn("document.createElement(", tp_map.group(1))
		self.assertIn(".textContent = ", tp_map.group(1))
		# The one redraw the Map makes is for a flip of the desk theme (a Map ID and a
		# colorScheme are fixed when a map is made): only on a change of data-theme, only while
		# its map is on screen, and still no history entry.
		watch = re.search(r"\n\twatch_map_theme\(theme, alive\) \{(.*?)\n\t\}\n", self.code, re.S)
		self.assertIsNotNone(watch, "watch_map_theme() is gone")
		self.assertIn('attributeFilter: ["data-theme"]', watch.group(1))
		self.assertIn("if (tp_desk_theme() === theme) return;", watch.group(1))
		self.assertIn("if (!alive()) {", watch.group(1))
		for forbidden in (
			"history.",
			"set_address(",
			"open_view(",
			"enter_view(",
			"set_route(",
			"fetch_views(",
		):
			self.assertNotIn(forbidden, watch.group(1), f"watch_map_theme calls {forbidden}")
		self.assertEqual(self.code.count("new MutationObserver("), 1)
		render = re.search(r"\n\trender\(\) \{(.*?)\n\t\}\n", self.code, re.S).group(1)
		self.assertIn("this.stop_map_theme_watch();", render, "a redraw of anything else stops the watch")

	def test_the_maps_roads_come_from_directions_service_only(self):
		# Travel Settings' "Use Routes API" belongs to the Pick Routing Map and never reaches this
		# view (get_maps_config sends only the key and the Map IDs), so the Routes path here could
		# never run, and its comments said that setting switched this map to it.
		for dead in ("use_routes_api", "computeRoutes", "by_routes", "routes_off"):
			self.assertNotIn(dead, self.code, dead)
		self.assertIn("new this.maps.DirectionsService()", self.code)

	def test_the_uploader_is_opened_only_by_attach_a_file_on_a_saved_trip(self):
		# frappe's uploader is a dialog loaded on demand (file_uploader.bundle.js): reached for
		# while a step draws or a route is handled, it is missing on a desk that has not loaded
		# it yet, and in the Back/Forward harness. A File is attached to a trip by its name, so
		# a trip not saved yet cannot have one. attach_files, called only from the button, is
		# the one place that touches it, after its guard.
		body = re.search(r"\n\tattach_files\(target\) \{(.*?)\n\t\}\n", self.code, re.S)
		self.assertIsNotNone(body, "attach_files() is gone")
		code = body.group(1)
		self.assertEqual(self.code.count("frappe.ui.FileUploader"), code.count("frappe.ui.FileUploader"))
		self.assertEqual(self.code.count("new frappe.ui.FileUploader("), 1)
		guard = code.index("if (!s || !s.name || !s.can_write) return;")
		self.assertLess(guard, code.index("new frappe.ui.FileUploader("))
		self.assertIn('doctype: "Travel Trip"', code)
		self.assertIn("make_attachments_public: false", code)
		# ...and the only caller is a click.
		self.assertEqual(
			re.findall(r"[^\n]*this\.attach_files\([^\n]*", self.code),
			['\t\t\t\t.on("click", () => this.attach_files(target));'],
		)

	def test_no_hand_built_app_links(self):
		# The v16 desk is /desk; the router only intercepts /desk links, so an in-desk
		# href="/app/..." costs a full reload and a redirect.
		for path in (
			os.path.join(PAGE_DIR, "plan_a_trip.js"),
			os.path.join(APP_DIR, "public", "js", "travel_trip.js"),
			os.path.join(APP_DIR, "public", "js", "travel", "travel_trip_list.js"),
		):
			self.assertIsNone(re.search(r"[\"'`]/app/", _strip_js_comments(_read(path))), path)

	def test_the_guards_catch_the_version_that_shipped(self):
		# Each check above, run against the v1.520.0 shape of the page, must fire; a guard
		# that cannot fail guards nothing.
		shipped = (
			"class TripPlanner {\n\tconstructor() {\n\t\tthis.handle_route();\n\t}\n"
			"\thandle_route() { this.route(); }\n"
			"\troute() { const name = frappe.utils.get_url_arg(\"trip\"); }\n"
			"\trender_landing() { frappe.set_route(\"plan-a-trip\", { new: 1 }); }\n}\n"
			"frappe.pages[\"plan-a-trip\"].on_page_show = function (wrapper) {\n"
			"\twrapper.trip_planner.handle_route();\n};\n"
		)
		code = _strip_js_comments(shipped)
		self.assertIsNotNone(re.search(r"frappe\.set_route\(\s*[\"']plan-a-trip", code))
		self.assertNotEqual(code.count(".handle_route()"), 1)
		self.assertIsNone(re.search(r"\n\troute_args\(\) \{", code))


def _strip_js_comments(source):
	"""Drop // line comments and /* */ blocks (good enough for these files: none of them
	carries '//' or '/*' inside a string that matters here)."""
	source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
	return re.sub(r"(^|[^:\"'`])//[^\n]*", r"\1", source)


class TestItineraryBackForward(unittest.TestCase):
	"""/itinerary: the trip, person, screen and picture on screen are
	?trip=<name>&as=<employee|crew>&view=docs&file=<Trip Document>. A chip tap, a person pick,
	"Documents" and a picture are each one history entry, and Back / Forward load the entry's
	trip and person, or only redraw its screen and picture. Before, Back after switching trips
	left the page (or the home-screen app), and a reload or Back from /travel_guidelines showed
	the default trip instead of the one being read. A ?trip= outside the person's own list is
	asked for (the server's read permission decides); only a refusal replaces the entry.

	Since PR 3 of the Plan a Trip program the trip also has a Contacts card at the top (shut
	until tapped open, as one line naming what is in it) and a "Print / save as PDF" link to the
	trip sheet. Neither is an entry: opening or shutting the card and opening the sheet write no
	history.

	Since PR 4 the page works offline: every answer is saved on the phone, and when the server
	cannot be reached at all the saved copy is drawn where the answer would have been. That is
	not an entry either, and it changes nothing about which taps are: the saved copy is drawn in
	loadTrip's place and writes no history, and a page drawn for somebody other than this session
	shows nothing saved and writes none. The fake browser drives it
	(scripts/test_web_flow_history.js, "/itinerary offline"); the worker and the page's storage
	rules are pinned in tests/test_itinerary_service_worker.py.

	The controller sets the offline marker (the ``ee_itinerary_key`` cookie, and the boot's
	``offline_key``) for a signed-in person, and never for a guest; the marker itself is
	``TestItineraryOfflineMarker`` below."""

	ITINERARY_JS = os.path.join(APP_DIR, "public", "js", "travel", "itinerary.js")
	CONTROLLER = os.path.join(APP_DIR, "www", "itinerary.py")

	def test_the_saved_copy_is_drawn_in_loadtrips_place_and_writes_no_history(self):
		"""Only an answer that never came (fetch itself failed) draws the saved copy; a refusal still
		falls back through loadFailed, which is the one function that may rewrite the entry. The
		saved copy, and the refusal for another person, write nothing."""
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		body = code[code.index("function loadTrip(") : code.index("function defaultTrip(")]
		self.assertIn("if (err && err.unreachable) showSaved(name, as, err);", body)
		# A refusal settles a page drawn with another marker than the phone's first (answered),
		# then falls back as before.
		self.assertIn("else if (!answered(err)) loadFailed(name, as, err);", body)
		start = code.index("function showSaved(")
		saved = code[start : code.index("\n\tfunction ", start + 1)]
		for forbidden in ("writeTripEntry", "State(", "history."):
			self.assertNotIn(forbidden, saved)
		# Its answer is dropped, like loadTrip's, once another trip or person is asked for.
		self.assertIn("state.currentTrip !== name || state.currentAs !== as", saved)
		# The boot's refusal for a page drawn for somebody else writes no history either.
		boot = code[code.index("var first = addressed();") :]
		refusal = boot[: boot.index("} else if (first.trip)")]
		self.assertIn("state.otherUser = true;", refusal)
		self.assertNotIn("writeTripEntry", refusal)

	def _controller_function(self, name, namespace):
		"""A real function from the controller, extracted with ast: importing the controller
		pulls in api.travel and the kiosk controller, far more than this suite's stub provides."""
		import ast

		tree = ast.parse(_read(self.CONTROLLER))
		wanted = [
			n
			for n in tree.body
			if (isinstance(n, ast.FunctionDef) and n.name == name)
			or (isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "ROUTE" for t in n.targets))
		]
		exec(compile(ast.Module(body=wanted, type_ignores=[]), self.CONTROLLER, "exec"), namespace)
		return namespace[name]

	def _script_json(self, fake_frappe):
		"""The shared ``script_json`` (utils/script_json.py, which itinerary.py imports), extracted
		with ast over a stand-in frappe."""
		import ast

		path = os.path.join(APP_DIR, "utils", "script_json.py")
		tree = ast.parse(_read(path))
		wanted = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "script_json"]
		namespace = {"frappe": fake_frappe}
		exec(compile(ast.Module(body=wanted, type_ignores=[]), path, "exec"), namespace)
		return namespace["script_json"]

	def _login_redirect(self):
		from urllib.parse import quote

		return self._controller_function("login_redirect", {"quote": quote})

	def _get_context(self, user, marker="k" * 64, boot=None):
		"""The real get_context (with script_json and login_redirect), extracted with ast, over a
		stand-in frappe, bootstrap (answering ``boot`` when given) and set_marker. Returns
		(get_context, marked, fake frappe)."""
		import ast
		from urllib.parse import quote

		marked = []
		fake = types.SimpleNamespace(
			session=types.SimpleNamespace(user=user),
			local=types.SimpleNamespace(flags=types.SimpleNamespace()),
			request=types.SimpleNamespace(full_path="/itinerary?trip=TRIP-7"),
			Redirect=type("Redirect", (Exception,), {}),
			as_json=lambda value: json.dumps(value, sort_keys=True),
		)

		def set_marker(who):
			marked.append(who)
			return marker

		namespace = {
			"frappe": fake,
			"quote": quote,
			"script_json": self._script_json(fake),
			"get_itinerary_bootstrap": lambda: dict(boot or {"user": user, "csrf_token": "tok", "trips": []}),
			"get_deploy_version": lambda: "v7",
			"set_marker": set_marker,
		}
		tree = ast.parse(_read(self.CONTROLLER))
		wanted = [
			n
			for n in tree.body
			if (isinstance(n, ast.FunctionDef) and n.name in ("get_context", "login_redirect"))
			or (isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "ROUTE" for t in n.targets))
		]
		exec(compile(ast.Module(body=wanted, type_ignores=[]), self.CONTROLLER, "exec"), namespace)
		return namespace["get_context"], marked, fake

	def test_the_page_sets_the_offline_marker_for_a_signed_in_person(self):
		"""Shared phones: offline, the page shows a saved copy only while the browser still holds
		the marker it was saved under, and every sign-out deletes it. The controller sets it (and
		puts the same value in the boot) on every render for a signed-in person."""
		get_context, marked, _fake = self._get_context("pat@example.com")
		context = get_context(types.SimpleNamespace())
		self.assertEqual(marked, ["pat@example.com"])
		boot = json.loads(context.boot_json)
		self.assertEqual(boot["offline_key"], "k" * 64)
		self.assertEqual(boot["user"], "pat@example.com")
		self.assertEqual(context.no_cache, 1)
		source = _read(self.CONTROLLER)
		self.assertIn(
			"from erpnext_enhancements.travel_management.itinerary_offline import set_marker", source
		)
		self.assertIn("BOOT.offline_key", _read(self.ITINERARY_JS))
		# The cookie only leaves on a response whose Cache-Control is not public: the page stays
		# uncached, at module level and on the context.
		self.assertIn("\nno_cache = 1\n", source)

	def test_the_page_is_told_whether_they_are_staff(self):
		"""get_itinerary_bootstrap's ``is_staff`` reaches the boot the page reads as it was
		answered, next to the marker, so itinerary.js offers the list of all trips to staff only
		(v1.556.2). The bootstrap's own answer is TestBootstrap's, in test_travel_views."""
		for staff in (True, False):
			answer = {"user": "pat@example.com", "csrf_token": "tok", "trips": [], "is_staff": staff}
			get_context, _marked, _fake = self._get_context("pat@example.com", boot=answer)
			boot = json.loads(get_context(types.SimpleNamespace()).boot_json)
			self.assertIs(boot["is_staff"], staff)
			self.assertEqual(boot["offline_key"], "k" * 64)
		self.assertIn("BOOT.is_staff === true", _read(self.ITINERARY_JS))

	def test_a_guest_is_sent_to_log_in_with_no_marker(self):
		get_context, marked, fake = self._get_context("Guest")
		with self.assertRaises(fake.Redirect):
			get_context(types.SimpleNamespace())
		self.assertEqual(marked, [])
		self.assertEqual(fake.local.flags.redirect_location, "/login?redirect-to=/itinerary%3Ftrip%3DTRIP-7")

	def test_a_marker_that_cannot_be_made_leaves_the_page_as_it_was(self):
		"""set_marker answers "" (and sets no cookie) when it cannot make one: the boot says so and
		the page keeps nothing offline."""
		get_context, _marked, _fake = self._get_context("pat@example.com", marker="")
		boot = json.loads(get_context(types.SimpleNamespace()).boot_json)
		self.assertEqual(boot["offline_key"], "")

	def test_the_boot_cannot_end_its_script_block(self):
		"""itinerary.html prints the boot with ``| safe``; a trip purpose is typed by people and
		the boot now carries every trip the person owns."""
		import json
		import types

		fake_frappe = types.SimpleNamespace(as_json=lambda value: json.dumps(value, indent=1, sort_keys=True))
		script_json = self._script_json(fake_frappe)
		boot = {"trips": [{"purpose": "</script><script>alert(1)</script> R&D"}]}
		out = script_json(boot)
		for char in "<>&":
			self.assertNotIn(char, out)
		self.assertEqual(json.loads(out), boot)
		self.assertIn("boot_json | safe", _read(os.path.join(APP_DIR, "www", "itinerary.html")))
		self.assertIn("context.boot_json = script_json(boot)", _read(self.CONTROLLER))
		self.assertIn("from erpnext_enhancements.utils.script_json import script_json", _read(self.CONTROLLER))

	def test_the_login_redirect_keeps_the_trip(self):
		login_redirect = self._login_redirect()
		# A bare visit reads exactly as it always has.
		self.assertEqual(login_redirect("/itinerary?"), "/login?redirect-to=/itinerary")
		self.assertEqual(login_redirect(None), "/login?redirect-to=/itinerary")
		# The trip comes back after login, encoded whole so the login page cannot split it.
		self.assertEqual(
			login_redirect("/itinerary?trip=TRIP-0007&x=1"),
			"/login?redirect-to=/itinerary%3Ftrip%3DTRIP-0007%26x%3D1",
		)
		# ...and so does the person being viewed.
		self.assertEqual(
			login_redirect("/itinerary?trip=TRIP-0007&as=HR-EMP-00002"),
			"/login?redirect-to=/itinerary%3Ftrip%3DTRIP-0007%26as%3DHR-EMP-00002",
		)
		# ...and the Documents screen, with the picture open on it.
		self.assertEqual(
			login_redirect("/itinerary?trip=TRIP-0007&view=docs&file=a1b2c3"),
			"/login?redirect-to=/itinerary%3Ftrip%3DTRIP-0007%26view%3Ddocs%26file%3Da1b2c3",
		)
		# Never anywhere but this page.
		self.assertEqual(login_redirect("//evil.example/x"), "/login?redirect-to=/itinerary")

	def test_history_calls_come_only_from_the_tap_and_the_boot(self):
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		self.assertNotIn("beforeunload", code)
		# One push, in writeTripEntry. It is called with push=true from exactly six taps, pinned
		# as the whole set: a trip chip (the trip only, which drops ?as=, ?view= and ?file=), a
		# person in the picker (trip and person, keeping the screen), a screen tab ("Documents",
		# or "Day by day" when the day list is not the entry behind), a picture (the viewer,
		# &file=, over the screen it was opened from), "All trips" (?view=trips, the list of all
		# trips, from the chip and from "See all trips", both through openAllTrips) and a row on
		# that list (the trip only, like a chip). Deliberately six since the list of all trips
		# (was: four, since the Documents screen and the picture viewer; before that two).
		self.assertEqual(code.count("pushState("), 1)
		self.assertEqual(
			sorted(re.findall(r"writeTripEntry\(true[^;]*\);", code)),
			sorted(
				[
					"writeTripEntry(true, trip.name);",
					"writeTripEntry(true, state.currentTrip, choice.as, state.currentView);",
					"writeTripEntry(true, state.currentTrip, state.currentAs, view);",
					"writeTripEntry(true, state.currentTrip, state.currentAs, state.currentView, doc.name);",
					"writeTripEntry(true, '', '', 'trips');",
					"writeTripEntry(true, row.name);",
				]
			),
		)
		self.assertRegex(
			code,
			r"chip\.addEventListener\('click', function \(\) \{\s*"
			r"if \(trip\.name !== state\.currentTrip\) writeTripEntry\(true, trip\.name\);",
		)
		self.assertRegex(
			code,
			r"chip\.addEventListener\('click', function \(\) \{\s*"
			r"if \(choice\.as !== shown\) writeTripEntry\(true, state\.currentTrip, choice\.as, state\.currentView\);",
		)
		# The screen tab, the picture and "All trips" push only from their own functions, which
		# do nothing while "Report a problem" is open: the panel owns Back and every history
		# write then. So does a row on the list, whose tap checks the same before it pushes.
		for name in ("openScreen", "openPicture", "closePicture", "openAllTrips"):
			start = code.index(f"function {name}(")
			fn = code[start : code.index("\n\tfunction ", start + 1)]
			self.assertIn("captureOpen()", fn, name)
		row = code[code.index("function tripRow(") :]
		row = row[: row.index("\n\tfunction ")]
		self.assertLess(row.index("if (captureOpen()) return;"), row.index("writeTripEntry(true, row.name);"))
		# The list is never pushed from popstate's path: showAllTrips and loadAllTrips write no
		# history, and "All trips" steps Back onto the list when it is the entry behind.
		for name in ("showAllTrips", "loadAllTrips", "showNoTrip", "renderAllTrips"):
			start = code.index(f"function {name}(")
			fn = code[start : code.index("\n\tfunction ", start + 1)]
			for forbidden in ("writeTripEntry", "State(", "history."):
				self.assertNotIn(forbidden, fn, f"{name} calls {forbidden}")
		start = code.index("function openAllTrips(")
		self.assertIn("window.history.back()", code[start : code.index("\n\tfunction ", start + 1)])
		# Close and Escape go Back onto the screen underneath rather than pushing it again.
		start = code.index("function closePicture(")
		close = code[start : code.index("\n\tfunction ", start + 1)]
		self.assertIn("window.history.back()", close)
		self.assertNotIn("writeTripEntry(true", close)
		# loadTrip, which popstate calls, never writes history...
		body = code[code.index("function loadTrip(") : code.index("function defaultTrip(")]
		self.assertNotIn("writeTripEntry", body)
		self.assertNotIn("State(", body)
		# ...and its answer is only shown while the same trip AND person are still asked for.
		self.assertEqual(body.count("state.currentTrip !== name || state.currentAs !== as"), 2)
		# The one history write a failed load makes is a replace: a refused trip or person
		# falls back in place, never as a new entry.
		start = code.index("function loadFailed(")
		failed = code[start : code.index("\n\tfunction ", start + 1)]
		self.assertIn("writeTripEntry(false", failed)
		self.assertNotIn("writeTripEntry(true", failed)
		self.assertNotIn("pushState", failed)

	def test_today_is_the_phones_date_and_data_is_never_markup(self):
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		# toISOString() is the UTC date: after 5 PM in Arizona "Today" moved to tomorrow.
		self.assertNotIn("toISOString", code)
		# The map popup is built from elements, like every other render (a POI name or an
		# activity is typed in by people).
		self.assertNotIn("bindPopup('", code)
		self.assertNotIn(".innerHTML = '<", code)

	def test_no_receipts_and_no_pdf_in_a_frame(self):
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		# A booking row's own `attachment` is its receipt now: money, which this page never
		# shows. Its files come from Trip Document (`documents`) instead.
		self.assertNotIn("attachment", code.lower())
		self.assertIn("item.documents", code)
		# A PDF opens in a new tab (the phone's own viewer): iOS draws only the first page of a
		# PDF in an iframe. And never as a download, which a boarding pass at the gate is not.
		self.assertNotIn("iframe", code.lower())
		self.assertNotIn(".download", code)
		self.assertNotIn("'download'", code)

	def _js_function(self, code, name):
		start = code.index(f"\n\tfunction {name}(")
		return code[start : code.index("\n\t}\n", start) + 3]

	def test_the_contacts_card_and_the_sheet_link_write_no_history(self):
		"""Opening or shutting the Contacts card is how this person likes the page, not a place
		to go Back to; the trip sheet opens in a new tab. Neither touches history, and the
		card's toggle redraws nothing (a redraw would take focus off the button)."""
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		for name in ("appendContacts", "contactsAreOpen", "rememberContacts", "sheetLink", "sheetWhose", "appendPrint"):
			body = self._js_function(code, name)
			for forbidden in ("writeTripEntry", "State(", "history.", "render()", "loadTrip("):
				self.assertNotIn(forbidden, body, f"{name} calls {forbidden}")
		# The sheet is opened as a link in a new tab, never navigated to from script.
		print_link = self._js_function(code, "appendPrint")
		self.assertIn("link.target = '_blank'", print_link)
		self.assertIn("link.rel = 'noopener'", print_link)
		self.assertNotIn("location", print_link)

	def test_a_contact_link_is_built_in_one_place_each(self):
		"""Phones, emails and map links are typed in by people (a Supplier's address, a
		Contact): a tel: link is built from digits and a leading + only, a mailto: only from an
		address that is one, and a web link only from https. One builder each, so no other
		render can put a raw value into an href."""
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		for scheme, builder in (("'tel:'", "telHref"), ("'mailto:'", "mailHref")):
			self.assertEqual(code.count(scheme), 1, scheme)
			self.assertIn(scheme, self._js_function(code, builder))
		self.assertIn(".replace(/\\D/g, '')", self._js_function(code, "telHref"))
		self.assertIn("/^https:\\/\\/[^\\s]+$/i", self._js_function(code, "webHref"))
		# Every value is text: the one innerHTML left is the page clearing itself.
		self.assertEqual(re.findall(r"[^\n]*innerHTML[^\n]*", code), ["\t\troot.innerHTML = '';"])

	def test_the_contacts_toggles_focus_ring_is_not_clipped(self):
		"""The toggle fills the Contacts card edge to edge and draws its focus ring outside itself
		(outline-offset 2px). The card had overflow: hidden, which clipped that ring away: tabbing
		onto the one control that opens the emergency card showed nothing (WCAG 2.4.7). Found in a
		browser; a card that clips must draw the ring inside the toggle instead."""
		path = os.path.join(APP_DIR, "public", "css", "travel", "itinerary.css")
		css = re.sub(r"/\*.*?\*/", "", _read(path), flags=re.S)
		rules = re.findall(r"([^{}]+)\{([^{}]*)\}", css)
		card = [
			body
			for selector, body in rules
			if any(part.strip() in (".ti-contacts", ".ti-contacts.open") for part in selector.split(","))
		]
		self.assertTrue(card, "the .ti-contacts rule is gone")
		ring = [
			body
			for selector, body in rules
			if any(part.strip() == ".ti-contacts-toggle:focus-visible" for part in selector.split(","))
		]
		self.assertTrue(ring, "the toggle has no focus-visible style")
		self.assertTrue(any(re.search(r"outline\s*:\s*2px solid", body) for body in ring))
		clips = any(re.search(r"overflow(-[xy])?\s*:\s*(hidden|clip)", body) for body in card)
		inset = any(re.search(r"outline-offset\s*:\s*-", body) for body in ring)
		self.assertFalse(clips and not inset, "the card clips the toggle's focus ring")

	def test_local_storage_is_only_touched_inside_a_try(self):
		"""The card remembers being open in localStorage, which throws in a private window or
		with site data blocked, and is absent in the Back/Forward harness. Every use sits in a
		try, so the page draws either way."""
		code = _strip_js_comments(_read(self.ITINERARY_JS))
		uses = [m.start() for m in re.finditer(r"localStorage", code)]
		self.assertEqual(len(uses), 3)
		for at in uses:
			before = code[:at]
			self.assertGreater(before.rfind("try {"), before.rfind("} catch"), code[at - 80 : at + 40])

	def test_the_page_in_a_fake_browser(self):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		harness = os.path.join(os.path.dirname(APP_DIR), "scripts", "test_web_flow_history.js")
		result = subprocess.run(
			[node, harness, "itinerary"],
			capture_output=True,
			text=True,
			encoding="utf-8",
			check=False,
			timeout=120,
		)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class _CookieJar:
	"""frappe v16's CookieManager by its signature (frappe/auth.py, origin/version-16): what was set
	and what deleted. A keyword it does not take (``path``, say) raises TypeError here as there."""

	def __init__(self):
		self.cookies = {}
		self.to_delete = []

	def set_cookie(
		self,
		key,
		value,
		expires=None,
		secure=False,
		httponly=False,
		samesite="Lax",
		max_age=None,
		deduplicate=False,
	):
		self.cookies[key] = {
			"value": value,
			"expires": expires,
			"secure": secure,
			"httponly": httponly,
			"samesite": samesite,
			"max_age": max_age,
		}

	def delete_cookie(self, to_delete):
		if not isinstance(to_delete, list | tuple):
			to_delete = [to_delete]
		self.to_delete.extend(to_delete)


class TestItineraryOfflineMarker(unittest.TestCase):
	"""``travel_management/itinerary_offline.py``: the cookie that says whose saved itinerary a
	phone may show with no signal (Plan a Trip PR 4).

	frappe's ``user_id`` cookie cannot say it: it is a session cookie, which a home-screen app
	started again has dropped whether or not anybody signed out, so after a sign-out the next person
	to open the app offline could see the last one's trip. The marker is set with every
	``/itinerary`` render, deleted by every sign-out (``on_logout``) and by a sign-in as anybody else
	(``on_login``), and read by ``itinerary.js``. Here: that it is a keyed hash and never the email,
	that the page can read it (not HttpOnly, Path=/, Lax, Secure on https, 30 days), that a guest
	gets none, which hook deletes it when, and that nothing in it can raise into a login or logout.

	The module is run from its source over a stand-in ``frappe`` (patched into ``sys.modules`` only
	while it is exec'd), so this suite's own stub is untouched."""

	MODULE = os.path.join(APP_DIR, "travel_management", "itinerary_offline.py")
	SECRET = "site-encryption-key"

	def _module(self, scheme="https", url="https://erp.example.com", held=None, cookies=True):
		jar = _CookieJar() if cookies else None
		request = types.SimpleNamespace(scheme=scheme, cookies=dict(held or {}))
		fake = types.SimpleNamespace(
			local=types.SimpleNamespace(cookie_manager=jar, request=request),
			utils=types.SimpleNamespace(get_url=lambda: url),
		)
		namespace = {"__name__": "itinerary_offline_under_test"}
		with mock.patch.dict(sys.modules, {"frappe": fake}):
			exec(compile(_read(self.MODULE), self.MODULE, "exec"), namespace)
		namespace["_secret"] = lambda: self.SECRET
		return namespace, jar

	def test_the_key_is_a_keyed_hash_never_the_email(self):
		import hashlib
		import hmac

		m, _jar = self._module()
		key = m["key_for"]("pat@example.com")
		self.assertRegex(key, r"^[0-9a-f]{64}$")
		self.assertNotIn("pat", key)
		self.assertEqual(key, m["key_for"]("pat@example.com"))
		self.assertNotEqual(key, m["key_for"]("sam@example.com"))
		self.assertEqual(
			key,
			hmac.new(self.SECRET.encode(), m["_CONTEXT"] + b"pat@example.com", hashlib.sha256).hexdigest(),
		)
		# Not the plain hash of the email, which anyone could compute from a list of addresses.
		self.assertNotEqual(key, hashlib.sha256(b"pat@example.com").hexdigest())
		m["_secret"] = lambda: "another-site"
		self.assertNotEqual(key, m["key_for"]("pat@example.com"))
		for nobody in ("Guest", "", None):
			self.assertEqual(m["key_for"](nobody), "")

	def test_the_cookie_is_one_the_page_can_read(self):
		m, jar = self._module()
		key = m["set_marker"]("pat@example.com")
		self.assertEqual(key, m["key_for"]("pat@example.com"))
		self.assertEqual(
			jar.cookies,
			{
				"ee_itinerary_key": {
					"value": key,
					"expires": None,
					"secure": True,
					"httponly": False,
					"samesite": "Lax",
					"max_age": 30 * 24 * 60 * 60,
				}
			},
		)
		self.assertEqual(m["COOKIE"], "ee_itinerary_key")
		# The page reads it by the same name, and never writes it.
		page = _read(os.path.join(APP_DIR, "public", "js", "travel", "itinerary.js"))
		self.assertIn("ee_itinerary_key=([^;]*)", page)

	def test_it_is_set_at_the_site_root(self):
		"""Path=/: frappe v16's set_cookie and delete_cookie take no path and write at werkzeug's
		"/", and the logout and login requests that must see it are not under /itinerary. Every
		keyword the module passes is one v16's set_cookie takes."""
		import ast
		import inspect

		allowed = set(inspect.signature(_CookieJar.set_cookie).parameters) - {"self"}
		calls = [
			node
			for node in ast.walk(ast.parse(_read(self.MODULE)))
			if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "set_cookie"
		]
		self.assertEqual(len(calls), 1)
		keywords = {k.arg for k in calls[0].keywords}
		self.assertNotIn("path", keywords)
		self.assertLessEqual(keywords, allowed)
		self.assertEqual(keywords, {"max_age", "secure", "httponly", "samesite"})

	def test_secure_whenever_the_site_is_https(self):
		for scheme, url, secure in (
			("https", "http://localhost:8000", True),
			("http", "https://erp.example.com", True),  # TLS ends at a proxy: the site's address says
			("http", "http://localhost:8000", False),
		):
			with self.subTest(scheme=scheme, url=url):
				m, jar = self._module(scheme=scheme, url=url)
				m["set_marker"]("pat@example.com")
				self.assertIs(jar.cookies["ee_itinerary_key"]["secure"], secure)

	def test_a_guest_gets_none_and_nothing_raises(self):
		m, jar = self._module()
		self.assertEqual(m["set_marker"]("Guest"), "")
		self.assertEqual(jar.cookies, {})

		def broken():
			raise RuntimeError("no encryption key")

		m["_secret"] = broken
		self.assertEqual(m["set_marker"]("pat@example.com"), "")
		self.assertEqual(jar.cookies, {})
		# Outside a request (no cookie manager): no key for the boot either.
		m, _jar = self._module(cookies=False)
		self.assertEqual(m["set_marker"]("pat@example.com"), "")

	def test_every_sign_out_deletes_it(self):
		m, jar = self._module(held={"ee_itinerary_key": "a" * 64})
		m["forget_on_logout"](login_manager=types.SimpleNamespace(user="pat@example.com"))
		self.assertEqual(jar.to_delete, ["ee_itinerary_key"])
		# frappe calls it with login_manager= (LoginManager.run_trigger), and with nothing held
		# too: deleting a cookie that is not there costs one header.
		m, jar = self._module()
		m["forget_on_logout"]()
		self.assertEqual(jar.to_delete, ["ee_itinerary_key"])

	def test_a_sign_in_as_anybody_else_deletes_it(self):
		"""A session that merely expires runs no hook, so the last person's marker would still be on
		the phone when the next person signs in."""
		m, _jar = self._module()
		pats = m["key_for"]("pat@example.com")
		for user, deleted in (
			("sam@example.com", ["ee_itinerary_key"]),
			("Guest", ["ee_itinerary_key"]),  # login_as_guest, at the end of a sign-out
			("pat@example.com", []),  # their own: kept
		):
			with self.subTest(user=user):
				m, jar = self._module(held={"ee_itinerary_key": pats})
				m["forget_on_login"](login_manager=types.SimpleNamespace(user=user))
				self.assertEqual(jar.to_delete, deleted)
		# Nothing held: no cookie is sent at all.
		m, jar = self._module()
		m["forget_on_login"](login_manager=types.SimpleNamespace(user="sam@example.com"))
		self.assertEqual(jar.to_delete, [])
		# A key that cannot be made is nobody's: the marker goes.
		m, jar = self._module(held={"ee_itinerary_key": pats})

		def broken():
			raise RuntimeError("no encryption key")

		m["_secret"] = broken
		m["forget_on_login"](login_manager=types.SimpleNamespace(user="pat@example.com"))
		self.assertEqual(jar.to_delete, ["ee_itinerary_key"])

	def test_the_hooks_never_raise(self):
		"""frappe runs them inside LoginManager: an exception would fail the login or the logout."""

		class Exploding:
			def delete_cookie(self, *a, **k):
				raise RuntimeError("boom")

			def set_cookie(self, *a, **k):
				raise RuntimeError("boom")

		m, _jar = self._module(held={"ee_itinerary_key": "b" * 64})
		m["frappe"].local.cookie_manager = Exploding()
		m["forget_on_logout"](login_manager=None)
		m["forget_on_login"](login_manager=types.SimpleNamespace(user="sam@example.com"))
		self.assertEqual(m["set_marker"]("pat@example.com"), "")
		m["frappe"].local = types.SimpleNamespace()
		m["forget_on_logout"]()
		m["forget_on_login"]()



class TestTheJobPrefillMarker(unittest.TestCase):
	"""v1.882.0 review: the page fills a new trip from its job as soon as the job is picked, and a
	blank the person then makes must stay blank on save. The page names the job it filled from,
	and apply_plan hands that to the controller's before_insert (trip_prefill.PREFILL_OFFERED)."""

	def test_a_new_trip_the_page_filled_names_its_job(self):
		doc = new_trip()
		planner.apply_plan(
			doc,
			{
				"trip": {
					"company": "SF",
					"travel_for_doctype": "Project",
					"travel_for_name": "PRJ-1",
					"job_prefill": "Project::PRJ-1",
				}
			},
		)
		self.assertEqual(getattr(doc, "__job_prefill"), "Project::PRJ-1")

	def test_a_saved_trip_is_never_marked(self):
		doc = new_trip()
		doc.name = "TRIP-2026-00001"
		planner.apply_plan(doc, {"trip": {"company": "SF", "job_prefill": "Project::PRJ-1"}})
		self.assertFalse(hasattr(doc, "__job_prefill"))

	def test_the_marker_is_not_a_field_the_page_writes(self):
		self.assertNotIn("job_prefill", planner.TRIP_FIELDS)
		self.assertNotIn("__job_prefill", planner.TRIP_FIELDS)


if __name__ == "__main__":
	unittest.main()
