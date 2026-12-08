"""Bench-free tests for a new Travel Trip filled in from its job (v1.882.0).

The operations manager, 2026-12-08: "When creating a new travel trip, I'd also like it to pull as
much information from the Project and Opportunity as it can reasonably fill in."
``travel_management/trip_prefill.py`` works out what a new trip for a Project or an Opportunity
can hold. What these guard, most expensive first:

* **Never over a value a person typed.** Every field is filled only while blank; the two dates
  only together; travelers only on a trip with nobody; the job-site stop only on an empty
  itinerary; a copy of a past trip not at all.
* **Never a past date.** The next morning's auto-advance would move a fresh trip dated in the
  past to In Progress or Completed.
* **Never a price in the crew's notes.**
* **The Project's Connections "+" keeps its Project**, which validate used to blank on save.
* **Rows added in before_insert get their defaults**, or a traveler's Per Diem Eligible saves 0.
* **A trip is never refused over its prefill.**

Every name here is invented. Run: python -m unittest erpnext_enhancements.tests.test_trip_prefill -v
"""

import sys
import types
import unittest
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
TODAY = date(2027, 3, 1)

#: Mutable state the stubs read at call time; reset per test.
STATE = {}

prefill = None

_STUBBED = (
	"frappe",
	"frappe.utils",
	"erpnext_enhancements.api.travel",
	"erpnext_enhancements.travel_management.planner",
	"erpnext_enhancements.travel_management.trip_prefill",
)
_saved = {}


class StubPermissionError(Exception):
	pass


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key)

	def __setattr__(self, key, value):
		self[key] = value


class FakeRow(_Dict):
	def update_if_missing(self, values):
		for key, value in values.items():
			if self.get(key) is None:
				self[key] = value


class FakeTrip(_Dict):
	def get(self, key, default=None):
		return dict.get(self, key, default)

	def set(self, key, value):
		self[key] = value

	def append(self, table, values):
		row = FakeRow(values)
		row["doctype"] = {"travelers": "Trip Traveler", "itinerary": "Trip Agenda"}[table]
		self.setdefault(table, []).append(row)
		return row


DEFAULTS = {
	"Trip Traveler": {"doctype": "Trip Traveler", "per_diem_eligible": 1, "is_trip_lead": 0},
	"Trip Agenda": {"doctype": "Trip Agenda"},
}


def _install_stubs():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe.flags = _Dict(in_install=False, in_migrate=False, in_import=False, in_patch=False)
	frappe.PermissionError = StubPermissionError
	frappe.get_traceback = lambda: "Traceback: stub"
	frappe.log_error = lambda **kwargs: STATE["errors"].append(kwargs)
	frappe.whitelist = lambda **kwargs: (lambda fn: fn)

	frappe.session = types.SimpleNamespace(user="Administrator")
	frappe.local = types.SimpleNamespace(message_log=[])

	def has_permission(doctype, ptype="read", doc=None, throw=False, **kwargs):
		STATE["perm_checks"].append((doctype, ptype, doc))
		allowed = (doctype, doc) not in STATE.get("denied", set())
		if not allowed and throw:
			raise StubPermissionError(doctype)
		return allowed

	frappe.has_permission = has_permission

	def new_doc(doctype, parent_doc=None, parentfield=None, as_dict=False):
		STATE["new_docs"].append((doctype, parentfield))
		return dict(DEFAULTS[doctype])

	frappe.new_doc = new_doc

	def get_value(doctype, name, fieldname, **kwargs):
		if doctype == "Employee":
			return STATE["employees"].get(name, {}).get(fieldname)
		if doctype == "Travel POI":
			return STATE["pois"].get(name["poi_name"])
		raise AssertionError((doctype, name, fieldname))

	def sql(query, values=None, as_dict=False):
		STATE["sql"].append((query, values))
		if STATE.get("sql_raises"):
			raise RuntimeError("Table 'tabTask Crew Member' doesn't exist")
		return [_Dict(employee=e) for e in STATE["task_crew"]]

	def rollback(save_point=None):
		# Only a rollback to a savepoint is expected: before_insert must never undo the request.
		assert save_point, "a whole-transaction rollback would take the trip's request with it"
		STATE["rolled_back_to"].append(save_point)

	frappe.db = types.SimpleNamespace(
		get_value=get_value,
		sql=sql,
		savepoint=lambda save_point: STATE["savepoints"].append(save_point),
		rollback=rollback,
	)

	class FakePOI(_Dict):
		def insert(self):
			if STATE.get("poi_refused"):
				sys.modules["frappe"].local.message_log.append({"message": "No permission for Travel POI"})
				raise StubPermissionError("Travel POI")
			self.name = f"POI-{len(STATE['pois']) + 1}"
			STATE["pois"][self.poi_name] = self.name
			STATE["poi_inserts"].append(dict(self))

	frappe.get_doc = lambda values: FakePOI(values)

	utils = types.ModuleType("frappe.utils")
	utils.nowdate = lambda: TODAY.isoformat()
	utils.getdate = lambda value: date.fromisoformat(value) if isinstance(value, str) else value
	frappe.utils = utils

	# api.travel's readers, reduced to what job_facts asks of them.
	travel = types.ModuleType("erpnext_enhancements.api.travel")
	travel._CONTACT_PHONE = ("custom_mobile_number", "mobile_no")
	travel._CONTACT_EMAIL = ("custom_email", "email_id")
	travel._CONTACT_NAME = ("full_name", "first_name", "last_name")

	def _record(doctype, name, fields):
		row = STATE["records"].get((doctype, name)) or {}
		return {field: row.get(field) for field in fields if field in row}

	def _first_text(record, fields):
		for field in fields:
			value = str((record or {}).get(field) or "").strip()
			if value:
				return value
		return None

	travel._record = _record
	travel._first_text = _first_text
	travel._contact_name = lambda contact: _first_text(contact, ("full_name",))
	travel._phone = lambda value: f"tel:{value}" if value else value

	def _address_facts(name):
		row = STATE["records"].get(("Address", name))
		if not row:
			return None, None, None, None
		return row["text"], row.get("lat"), row.get("lng"), None

	travel._address_facts = _address_facts

	planner = types.ModuleType("erpnext_enhancements.travel_management.planner")
	planner.poi_geolocation = (
		lambda lat, lng: f"POINT({lng} {lat})" if lat is not None and lng is not None else None
	)

	for name, module in {
		"frappe": frappe,
		"frappe.utils": utils,
		"erpnext_enhancements.api.travel": travel,
		"erpnext_enhancements.travel_management.planner": planner,
	}.items():
		sys.modules[name] = module


def setUpModule():
	global prefill
	for name in _STUBBED:
		_saved[name] = sys.modules.get(name)
	_install_stubs()
	sys.modules.pop("erpnext_enhancements.travel_management.trip_prefill", None)
	from erpnext_enhancements.travel_management import trip_prefill as module

	prefill = module


def tearDownModule():
	for name, module in _saved.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _reset(**overrides):
	STATE.clear()
	STATE.update(
		errors=[],
		perm_checks=[],
		savepoints=[],
		rolled_back_to=[],
		new_docs=[],
		sql=[],
		pois={},
		poi_inserts=[],
		task_crew=[],
		employees={
			"EMP-LEAD": {"status": "Active", "employee_name": "Lee Lead"},
			"EMP-A": {"status": "Active", "employee_name": "Avery Crew"},
			"EMP-B": {"status": "Active", "employee_name": "Blair Crew"},
			"EMP-OWNER": {"status": "Active", "employee_name": "Olive Owner"},
			"EMP-GONE": {"status": "Left", "employee_name": "Gale Gone"},
		},
		records={
			("Project", "PRJ-1"): {
				"project_name": "Harbor Fountain",
				"company": "Sapphire Example",
				"custom_opportunity": "CRM-OPP-1",
				"primary_address": "ADDR-SITE",
				"custom_technical_lead": "EMP-LEAD",
				"custom_project_owner": "EMP-OWNER",
				"custom_event_date_time": "2027-03-10 18:00:00",
				"custom_event_date_time_notes": "Ribbon cutting",
				"primary_contact": "CON-1",
				"custom_project_dollar_amount": 98000,
			},
			("Opportunity", "CRM-OPP-1"): {
				"custom_opportunity_name": "Harbor Fountain deal",
				"company": "Sapphire Example",
				"custom_setup_date_time": "2027-03-09 08:00:00",
				"custom_notes_for_scheduling": "<p>Gate code &amp; parking</p><p>Call ahead</p>",
				"primary_address": "ADDR-OTHER",
				"opportunity_amount": 98000,
			},
			("Address", "ADDR-SITE"): {
				"text": "500 Harbor Way, Las Vegas, NV 89101",
				"lat": 36.1,
				"lng": -115.1,
			},
			("Address", "ADDR-OTHER"): {"text": "1 Office Park, Boise, ID"},
			("Contact", "CON-1"): {
				"full_name": "Sam Site",
				"mobile_no": "7025550199",
				"email_id": "sam@harbor.example",
			},
		},
	)
	STATE.update(overrides)
	frappe = sys.modules["frappe"]
	frappe.session.user = "Administrator"
	frappe.local.message_log = []


def _as(user):
	sys.modules["frappe"].session.user = user


class TestChooseDates(unittest.TestCase):
	def test_the_event_schedule_comes_first(self):
		facts = {
			"custom_delivery_date_time": "2027-03-08 07:00:00",
			"custom_take_down_date_time": "2027-03-12 22:00:00",
			"custom_event_date_time": "2027-03-10 18:00:00",
			"custom_project_start_date": "2027-04-01",
		}
		self.assertEqual(prefill.choose_dates(facts, TODAY), ("2027-03-08", "2027-03-12"))

	def test_a_window_already_started_is_passed_over(self):
		facts = {
			"custom_event_date_time": "2027-02-20 18:00:00",
			"custom_project_start_date": "2027-02-25",
			"custom_project_end_date": "2027-03-05",
			"expected_start_date": "2027-03-15",
			"expected_end_date": "2027-03-20",
		}
		self.assertEqual(prefill.choose_dates(facts, TODAY), ("2027-03-15", "2027-03-20"))

	def test_nothing_ahead_leaves_the_dates_blank(self):
		facts = {"custom_project_start_date": "2027-01-01", "expected_start_date": "2026-12-01"}
		self.assertEqual(prefill.choose_dates(facts, TODAY), (None, None))

	def test_today_counts_as_ahead(self):
		self.assertEqual(
			prefill.choose_dates({"custom_project_start_date": "2027-03-01"}, TODAY),
			("2027-03-01", "2027-03-01"),
		)

	def test_an_end_before_its_start_is_the_start(self):
		facts = {"custom_project_start_date": "2027-03-10", "custom_project_end_date": "2027-03-02"}
		self.assertEqual(prefill.choose_dates(facts, TODAY), ("2027-03-10", "2027-03-10"))


class TestOrderCrew(unittest.TestCase):
	def test_the_lead_first_then_the_crew_each_once(self):
		self.assertEqual(prefill.order_crew("L", ["A", "L", "B", "A", None]), ["L", "A", "B"])

	def test_the_owner_only_when_nobody_else(self):
		self.assertEqual(prefill.order_crew(None, [], "O"), ["O"])
		self.assertEqual(prefill.order_crew(None, ["A"], "O"), ["A"])


class TestDescribe(unittest.TestCase):
	def test_what_the_crew_needs_and_never_a_price(self):
		text = prefill.describe(
			{
				"title": "Harbor <Fountain>",
				"site_text": "500 Harbor Way",
				"contact_name": "Sam Site",
				"contact_phone": "(702) 555-0199",
				"custom_event_date_time": "2027-03-10 18:00:00",
				"custom_event_date_time_notes": "<p>Ribbon cutting</p>",
				"custom_take_down_date_time": "2027-03-12 00:00:00",
				"custom_notes_for_scheduling": "<p>Gate code &amp; parking</p><p><script>x</script>Call ahead</p>",
				"custom_project_dollar_amount": 98000,
				"opportunity_amount": 98000,
			}
		)
		self.assertIn("Harbor &lt;Fountain&gt;", text)
		self.assertIn("Sam Site · (702) 555-0199", text)
		self.assertIn("<strong>Event:</strong> Wed Mar 10, 2027, 6:00 PM (Ribbon cutting)", text)
		# Midnight is a date with no time picked.
		self.assertIn("<strong>Take-down:</strong> Fri Mar 12, 2027</p>", text)
		self.assertIn("Gate code &amp; parking<br>", text)
		self.assertNotIn("<script>", text)
		self.assertNotIn("98000", text)
		self.assertNotIn("98,000", text)

	def test_nothing_to_say_is_none(self):
		self.assertIsNone(prefill.describe({}))


class TestFillDoc(unittest.TestCase):
	def setUp(self):
		_reset()
		self.prefill = {
			"purpose": "Harbor Fountain",
			"company": "Sapphire Example",
			"start_date": "2027-03-09",
			"end_date": "2027-03-10",
			"travelers": [
				{"employee": "EMP-LEAD", "is_trip_lead": 1},
				{"employee": "EMP-A", "is_trip_lead": 0},
			],
			"trip_description": "<p><strong>Job:</strong> Harbor Fountain</p>",
			"site": {"text": "500 Harbor Way", "address": "ADDR-SITE", "lat": 36.1, "lng": -115.1},
		}

	def test_a_blank_trip_is_filled(self):
		doc = FakeTrip()
		filled = prefill.fill_doc(doc, self.prefill, "Project", "PRJ-1", lambda site: "POI-9")
		self.assertEqual(
			filled,
			["purpose", "company", "start_date", "end_date", "travelers", "trip_description", "itinerary"],
		)
		self.assertEqual(
			[(t.employee, t.is_trip_lead) for t in doc.travelers], [("EMP-LEAD", 1), ("EMP-A", 0)]
		)
		(stop,) = doc.itinerary
		self.assertEqual(
			(stop.date, stop.related_party_doctype, stop.related_party_name, stop.location),
			("2027-03-09", "Project", "PRJ-1", "POI-9"),
		)
		self.assertEqual(stop.activity_description, "Job site: Harbor Fountain")

	def test_rows_added_here_get_their_defaults(self):
		doc = FakeTrip()
		prefill.fill_doc(doc, self.prefill, "Project", "PRJ-1")
		self.assertTrue(all(t.per_diem_eligible == 1 for t in doc.travelers))
		# ...without overwriting what the row was given.
		self.assertEqual(doc.travelers[0].is_trip_lead, 1)

	def test_never_over_a_typed_value(self):
		doc = FakeTrip(
			purpose="Install day",
			company="Other Co",
			start_date="2027-05-01",
			travelers=[FakeRow(employee="EMP-B")],
			trip_description="<p>Bring the long ladder</p>",
			itinerary=[FakeRow(date="2027-05-01", activity_description="Pick up parts")],
		)
		self.assertEqual(prefill.fill_doc(doc, self.prefill, "Project", "PRJ-1", lambda site: "POI-9"), [])
		self.assertEqual(
			(doc.purpose, doc.company, doc.start_date), ("Install day", "Other Co", "2027-05-01")
		)
		self.assertNotIn("end_date", doc)
		self.assertEqual([t.employee for t in doc.travelers], ["EMP-B"])
		self.assertEqual(len(doc.itinerary), 1)

	def test_an_emptied_editor_is_blank(self):
		doc = FakeTrip(trip_description="<p><br></p>")
		prefill.fill_doc(doc, self.prefill, "Project", "PRJ-1")
		self.assertEqual(doc.trip_description, self.prefill["trip_description"])

	def test_no_stop_without_a_first_day_or_a_site(self):
		doc = FakeTrip()
		prefill.fill_doc(doc, dict(self.prefill, start_date=None, end_date=None), "Project", "PRJ-1")
		self.assertNotIn("itinerary", doc)
		doc = FakeTrip()
		prefill.fill_doc(doc, dict(self.prefill, site=None), "Project", "PRJ-1")
		self.assertNotIn("itinerary", doc)

	def test_a_stop_without_a_place_is_still_a_stop(self):
		doc = FakeTrip()
		prefill.fill_doc(doc, self.prefill, "Project", "PRJ-1", lambda site: None)
		self.assertNotIn("location", doc.itinerary[0])


class TestJobFacts(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_a_project_reads_its_own_values_then_its_opportunitys(self):
		facts = prefill.job_facts("Project", "PRJ-1")
		self.assertEqual(facts["title"], "Harbor Fountain")
		self.assertEqual(facts["custom_event_date_time"], "2027-03-10 18:00:00")
		# Blank on the Project, so read from the deal.
		self.assertEqual(facts["custom_setup_date_time"], "2027-03-09 08:00:00")
		self.assertIn("Gate code", facts["custom_notes_for_scheduling"])
		# The Project's Primary Address, not the deal's.
		self.assertEqual(facts["site_text"], "500 Harbor Way, Las Vegas, NV 89101")
		self.assertEqual((facts["site_lat"], facts["site_lng"]), (36.1, -115.1))
		self.assertEqual(
			(facts["contact_name"], facts["contact_phone"], facts["contact_email"]),
			("Sam Site", "tel:7025550199", "sam@harbor.example"),
		)

	def test_the_typed_project_address_and_geocoded_point_come_first(self):
		STATE["records"][("Project", "PRJ-1")].update(
			custom_project_address="4500 Fountain Blvd, Las Vegas, NV",
			custom_site_latitude=36.2,
			custom_site_longitude=-115.2,
		)
		facts = prefill.job_facts("Project", "PRJ-1")
		self.assertEqual(facts["site_text"], "4500 Fountain Blvd, Las Vegas, NV")
		self.assertEqual((facts["site_lat"], facts["site_lng"]), (36.2, -115.2))

	def test_no_site_of_its_own_reads_the_deals(self):
		del STATE["records"][("Project", "PRJ-1")]["primary_address"]
		self.assertEqual(prefill.job_facts("Project", "PRJ-1")["site_text"], "1 Office Park, Boise, ID")

	def test_the_older_typed_contact_when_there_is_no_primary_contact(self):
		project = STATE["records"][("Project", "PRJ-1")]
		del project["primary_contact"]
		project.update(custom_customer_name="Jo Super", custom_customer_phone="7025550177")
		facts = prefill.job_facts("Project", "PRJ-1")
		self.assertEqual((facts["contact_name"], facts["contact_phone"]), ("Jo Super", "tel:7025550177"))

	def test_an_opportunity_reads_its_own_contact_person(self):
		STATE["records"][("Opportunity", "CRM-OPP-1")]["contact_person"] = "CON-1"
		facts = prefill.job_facts("Opportunity", "CRM-OPP-1")
		self.assertEqual(facts["title"], "Harbor Fountain deal")
		self.assertEqual(facts["contact_name"], "Sam Site")
		self.assertEqual(facts["site_text"], "1 Office Park, Boise, ID")

	def test_a_missing_job_is_none(self):
		self.assertIsNone(prefill.job_facts("Project", "PRJ-GONE"))

	def test_the_deal_is_read_only_by_someone_who_may_read_it(self):
		# The v1.882.0 review: a Projects User reads the Project and not the deal behind it.
		_as("pat.example@example.com")
		STATE["denied"] = {("Opportunity", "CRM-OPP-1")}
		facts = prefill.job_facts("Project", "PRJ-1")
		self.assertIn(("Opportunity", "read", "CRM-OPP-1"), STATE["perm_checks"])
		self.assertIsNone(facts["custom_setup_date_time"], "the deal's setup time stays behind")
		self.assertIsNone(facts["custom_notes_for_scheduling"])
		# The Project's own facts still come through.
		self.assertEqual(facts["custom_event_date_time"], "2027-03-10 18:00:00")
		self.assertEqual(facts["site_text"], "500 Harbor Way, Las Vegas, NV 89101")

	def test_someone_who_may_read_the_deal_gets_its_facts(self):
		_as("pat.example@example.com")
		facts = prefill.job_facts("Project", "PRJ-1")
		self.assertIn(("Opportunity", "read", "CRM-OPP-1"), STATE["perm_checks"])
		self.assertEqual(facts["custom_setup_date_time"], "2027-03-09 08:00:00")

	def test_a_deal_that_cannot_be_judged_is_not_read(self):
		_as("pat.example@example.com")
		real = sys.modules["frappe"].has_permission

		def raising(*args, **kwargs):
			raise LookupError("Opportunity CRM-OPP-1 not found")

		sys.modules["frappe"].has_permission = raising
		try:
			facts = prefill.job_facts("Project", "PRJ-1")
		finally:
			sys.modules["frappe"].has_permission = real
		self.assertIsNone(facts["custom_setup_date_time"])


class TestCrewFor(unittest.TestCase):
	def setUp(self):
		_reset(task_crew=["EMP-A", "EMP-LEAD", "EMP-B"])

	def test_the_lead_then_the_task_crew(self):
		self.assertEqual(prefill.crew_for("PRJ-1", "EMP-LEAD", "EMP-OWNER"), ["EMP-LEAD", "EMP-A", "EMP-B"])
		query, values = STATE["sql"][0]
		self.assertEqual(values["project"], "PRJ-1")
		self.assertIn("Completed", values["finished"])
		for clause in ("pr.is_active = 1", "e.status = 'Active'", "order by cm.is_lead desc"):
			with self.subTest(clause=clause):
				self.assertIn(clause, query)

	def test_an_inactive_lead_or_owner_stays_home(self):
		STATE["task_crew"] = []
		self.assertEqual(prefill.crew_for("PRJ-1", "EMP-GONE", "EMP-GONE"), [])
		self.assertEqual(prefill.crew_for("PRJ-1", "EMP-GONE", "EMP-OWNER"), ["EMP-OWNER"])

	def test_a_failed_read_is_no_crew(self):
		STATE["sql_raises"] = True
		self.assertEqual(prefill.crew_for("PRJ-1", "EMP-LEAD"), ["EMP-LEAD"])


class TestPrefillFor(unittest.TestCase):
	def setUp(self):
		_reset(task_crew=["EMP-A"])

	def test_a_project(self):
		result = prefill.prefill_for("Project", "PRJ-1", TODAY)
		self.assertEqual(result["purpose"], "Harbor Fountain")
		self.assertEqual((result["start_date"], result["end_date"]), ("2027-03-09", "2027-03-10"))
		self.assertEqual([t["employee"] for t in result["travelers"]], ["EMP-LEAD", "EMP-A"])
		self.assertEqual(result["site"]["address"], "ADDR-SITE")
		self.assertNotIn("98000", result["trip_description"])

	def test_an_opportunity_has_no_crew_yet(self):
		result = prefill.prefill_for("Opportunity", "CRM-OPP-1", TODAY)
		self.assertEqual(result["travelers"], [])
		self.assertEqual(STATE["sql"], [])

	def test_a_lead_or_customer_is_not_a_job(self):
		for doctype in ("Lead", "Customer"):
			with self.subTest(doctype=doctype):
				self.assertIsNone(prefill.prefill_for(doctype, "X", TODAY))

	def test_today_is_the_sites(self):
		self.assertEqual(prefill.prefill_for("Project", "PRJ-1")["start_date"], "2027-03-09")


class TestApplyToDoc(unittest.TestCase):
	def setUp(self):
		_reset(task_crew=["EMP-A"])

	def test_the_project_from_connections_is_adopted_and_the_trip_filled(self):
		doc = FakeTrip(project="PRJ-1")
		prefill.apply_to_doc(doc)
		self.assertEqual((doc.travel_for_doctype, doc.travel_for_name), ("Project", "PRJ-1"))
		self.assertEqual(doc.purpose, "Harbor Fountain")
		self.assertEqual(doc.itinerary[0].location, "POI-1")
		(poi,) = STATE["poi_inserts"]
		self.assertEqual(
			(poi["poi_name"], poi["category"], poi["address"], poi["geolocation"]),
			("500 Harbor Way, Las Vegas, NV 89101", "Job Site", "ADDR-SITE", "POINT(-115.1 36.1)"),
		)

	def test_a_poi_of_the_same_name_is_reused(self):
		STATE["pois"]["500 Harbor Way, Las Vegas, NV 89101"] = "POI-OLD"
		doc = FakeTrip(travel_for_doctype="Project", travel_for_name="PRJ-1")
		prefill.apply_to_doc(doc)
		self.assertEqual(doc.itinerary[0].location, "POI-OLD")
		self.assertEqual(STATE["poi_inserts"], [])

	def test_a_poi_it_may_not_make_leaves_the_stop_without_a_place(self):
		STATE["poi_refused"] = True
		sys.modules["frappe"].local.message_log = [{"message": "earlier, not ours"}]
		doc = FakeTrip(travel_for_doctype="Project", travel_for_name="PRJ-1")
		prefill.apply_to_doc(doc)
		self.assertNotIn("location", doc.itinerary[0])
		self.assertEqual(STATE["errors"], [])
		# The refusal is rolled back to its own savepoint and its message dropped.
		self.assertEqual(STATE["rolled_back_to"], ["trip_prefill_poi"])
		self.assertEqual(sys.modules["frappe"].local.message_log, [{"message": "earlier, not ours"}])

	def test_a_job_the_person_cannot_read_fills_nothing(self):
		_as("pat.example@example.com")
		STATE["denied"] = {("Project", "PRJ-1")}
		doc = FakeTrip(travel_for_doctype="Project", travel_for_name="PRJ-1")
		prefill.apply_to_doc(doc)
		self.assertNotIn("purpose", doc)
		self.assertNotIn("itinerary", doc)
		self.assertIn(("Project", "read", "PRJ-1"), STATE["perm_checks"])

	def test_a_job_the_screen_already_filled_from_gets_only_its_stop(self):
		# The person emptied the notes the form filled in; saving must not put them back.
		doc = FakeTrip(
			travel_for_doctype="Project",
			travel_for_name="PRJ-1",
			start_date="2027-03-10",
			end_date="2027-03-10",
			__job_prefill="Project::PRJ-1",
		)
		prefill.apply_to_doc(doc)
		self.assertNotIn("purpose", doc)
		self.assertNotIn("trip_description", doc)
		self.assertNotIn("travelers", doc)
		self.assertEqual(len(doc.itinerary), 1, "neither screen adds the job-site stop")

	def test_a_marker_for_another_job_fills_as_usual(self):
		doc = FakeTrip(travel_for_doctype="Project", travel_for_name="PRJ-1", __job_prefill="Project::PRJ-0")
		prefill.apply_to_doc(doc)
		self.assertEqual(doc.purpose, "Harbor Fountain")

	def test_the_marker_is_the_screens_key(self):
		self.assertEqual(prefill.PREFILL_OFFERED, "__job_prefill")
		self.assertEqual(prefill.offer_key("Project", "PRJ-1"), "Project::PRJ-1")

	def test_a_travel_for_already_set_is_kept(self):
		doc = FakeTrip(project="PRJ-1", travel_for_doctype="Customer", travel_for_name="CUST-1")
		prefill.apply_to_doc(doc)
		self.assertEqual((doc.travel_for_doctype, doc.travel_for_name), ("Customer", "CUST-1"))
		self.assertNotIn("purpose", doc)

	def test_a_copy_is_left_as_the_copy_screen_made_it(self):
		doc = FakeTrip(travel_for_doctype="Project", travel_for_name="PRJ-1", copied_from="TRIP-2027-00001")
		prefill.apply_to_doc(doc)
		self.assertNotIn("purpose", doc)

	def test_an_import_or_migrate_is_left_alone(self):
		for flag in ("in_import", "in_migrate", "in_install", "in_patch"):
			with self.subTest(flag=flag):
				sys.modules["frappe"].flags[flag] = True
				try:
					doc = FakeTrip(project="PRJ-1")
					prefill.apply_to_doc(doc)
					self.assertNotIn("travel_for_name", doc)
				finally:
					sys.modules["frappe"].flags[flag] = False

	def test_a_failure_is_logged_and_never_raised(self):
		STATE["records"] = None  # every read now raises
		sys.modules["frappe"].local.message_log = [{"message": "earlier, not ours"}]
		doc = FakeTrip(travel_for_doctype="Project", travel_for_name="PRJ-1")
		prefill.apply_to_doc(doc)
		self.assertEqual(len(STATE["errors"]), 1)
		self.assertEqual(STATE["errors"][0]["title"], "Travel Trip not filled in from its job")
		self.assertEqual(STATE["rolled_back_to"], ["trip_prefill"])
		self.assertEqual(sys.modules["frappe"].local.message_log, [{"message": "earlier, not ours"}])


class TestTheEndpoint(unittest.TestCase):
	def setUp(self):
		_reset(task_crew=["EMP-A"])

	def test_it_asks_for_read_on_the_job_and_names_the_crew(self):
		result = prefill.get_trip_prefill("Project", "PRJ-1")
		self.assertEqual(STATE["perm_checks"], [("Project", "read", "PRJ-1")])
		self.assertEqual(
			[(t["employee"], t["employee_name"]) for t in result["travelers"]],
			[("EMP-LEAD", "Lee Lead"), ("EMP-A", "Avery Crew")],
		)

	def test_a_job_the_user_cannot_read_is_refused(self):
		STATE["denied"] = {("Project", "PRJ-1")}
		with self.assertRaises(StubPermissionError):
			prefill.get_trip_prefill("Project", "PRJ-1")

	def test_a_project_reader_who_cannot_read_the_deal_gets_the_project_only(self):
		_as("pat.example@example.com")
		STATE["denied"] = {("Opportunity", "CRM-OPP-1")}
		result = prefill.get_trip_prefill("Project", "PRJ-1")
		self.assertEqual(
			STATE["perm_checks"][:2], [("Project", "read", "PRJ-1"), ("Opportunity", "read", "CRM-OPP-1")]
		)
		self.assertNotIn("Gate code", result["trip_description"] or "")
		self.assertNotIn("Setup", result["trip_description"] or "")

	def test_any_other_travel_for_is_none(self):
		self.assertIsNone(prefill.get_trip_prefill("Lead", "CRM-LEAD-1"))
		self.assertEqual(STATE["perm_checks"], [])

	def test_it_is_a_get_with_methods_declared(self):
		source = (APP / "travel_management" / "trip_prefill.py").read_text(encoding="utf-8")
		self.assertIn('@frappe.whitelist(methods=["GET"])\ndef get_trip_prefill(', source)


class TestTheWiring(unittest.TestCase):
	ENDPOINT = "erpnext_enhancements.travel_management.trip_prefill.get_trip_prefill"

	def test_the_controller_fills_a_new_trip(self):
		source = (APP / "travel_management" / "doctype" / "travel_trip" / "travel_trip.py").read_text(
			encoding="utf-8"
		)
		body = source[source.index("def before_insert(self):") :]
		self.assertIn("trip_prefill.apply_to_doc(self)", body[: body.index("def validate")])

	def test_the_form_asks_when_travel_for_is_picked(self):
		source = (APP / "public" / "js" / "travel_trip.js").read_text(encoding="utf-8")
		self.assertIn(self.ENDPOINT, source)
		self.assertIn("travel_for_name(frm) {\n\t\tprefill_from_job(frm);", source)
		self.assertIn("adopt_project_link(frm);", source)
		self.assertIn("if (frm.is_new()) start_new_trip(frm);", source)

	def test_plan_a_trip_asks_when_the_job_is_picked(self):
		source = (APP / "travel_management" / "page" / "plan_a_trip" / "plan_a_trip.js").read_text(
			encoding="utf-8"
		)
		self.assertIn(self.ENDPOINT, source)
		self.assertIn("t.travel_for_name = v;\n\t\t\t\tthis.prefill_from_job();", source)


if __name__ == "__main__":
	unittest.main()
