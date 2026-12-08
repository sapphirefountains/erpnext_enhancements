# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Where the site geocoder finds a Project's job site: ``workforce/sites.py`` (v1.883.0).

A Project made from an Opportunity holds its job site in ERPNext's own **Primary Address** link
(``crm_enhancements/project_copy.py`` copies the deal's) and none of the two fields this module
used to read, the typed ``custom_project_address`` and the ``custom_customer__lead_address`` link.
On production on 2026-12-08, 0 of the 52 Projects made from a deal since 2026-06-01 held either,
and 0 of them had a site point. Pins:

* **The order** ``project_address_text`` reads: the typed address, then the Primary Address, then
  the Customer / Lead Address; a linked Address as its ``custom_full_address``, else its lines;
  one with nothing written on it gives way to the next link.
* **Every path that leads to a geocode** sees the Primary Address: the Project save hook (a new
  Project, an unchanged one without a point, a moved site), the geocode itself (it asks for the
  column and sends that text to Google), and the daily backfill's candidate filter.
* **The bulk resolver** reads a pinned Primary Address, and takes its Address from the first link
  the Project names, never the billing office's pin over the job site's own geocoded point.
* **The calendar-sync readers** build their project rows with ``primary_address`` in them; without
  it the reader above would read blank for them.

And from v1.886.0, the two gaps the review of v1.883.0 found:

* **An edited Address moves its Projects.** The Project save hook keys a linked site on the
  Address's name, so putting a wrong street right on the Address record itself left the Project on
  the old point. The Address save hook queues a forced geocode for each active Project that links
  it, unless a typed address or a Manual point decides that Project's site, and only when the text
  the geocoder would send changed. The daily backfill re-drives it: a Geocoded point whose site text
  has moved is re-geocoded, after the Projects with no point.
* **An address Google cannot place is asked once.** It used to cost a Google call and an Error Log
  on every save. ``ZERO_RESULTS`` is recorded (the text, a blank source, and the point, which
  belonged to the old text, cleared) and the text is not sent again until it changes. A refused key
  is not recorded: it is retried, so a key fixed in the console takes effect.

Bench-free: it installs its own ``frappe`` stub, runs the real module, and puts ``sys.modules``
back afterwards.

Run: python -m unittest erpnext_enhancements.tests.test_project_site_geocode
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"

STUBBED = (
	"frappe",
	"frappe.utils",
	"erpnext_enhancements.workforce",
	"erpnext_enhancements.workforce.sites",
)
_saved_modules = {}
_modules_before = set()
frappe = None
sites = None

#: The columns the fake site has, per doctype (a fresh site lacks some; see test_missing_columns).
SCHEMA = {
	"Project": {
		"name",
		"is_active",
		"modified",
		"custom_project_address",
		"primary_address",
		"custom_customer__lead_address",
		"custom_site_latitude",
		"custom_site_longitude",
		"custom_site_location_source",
		"custom_site_geocoded_from",
	},
	"Address": {
		"name",
		"address_line1",
		"address_line2",
		"city",
		"state",
		"pincode",
		"country",
		"custom_full_address",
		"custom_latitude",
		"custom_longitude",
	},
}


class _Row(dict):
	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError:
			raise AttributeError(name) from None


def _matches(row, filters):
	for field, condition in (filters or {}).items():
		value = row.get(field)
		if isinstance(condition, list):
			operator, operand = condition
			if operator == "in" and value not in operand:
				return False
			if operator == "!=" and value == operand:
				return False
		elif value != condition:
			return False
	return True


def _matches_any(row, or_filters):
	if not or_filters:
		return True
	for field, operator, operand in or_filters:
		value = row.get(field)
		if operator == "is" and operand == "not set" and value in (None, ""):
			return True
		if operator == "=" and (value or 0) == operand:
			return True
	return False


class _Db:
	def has_column(self, doctype, column):
		if doctype not in frappe.schema:
			raise Exception(f"no table {doctype}")
		return column in frappe.schema[doctype]

	def table_exists(self, doctype):
		return False

	def get_value(self, doctype, name, fields, as_dict=False, **kwargs):
		frappe.reads.append((doctype, name, tuple(fields)))
		row = frappe.records.get(doctype, {}).get(name)
		if row is None:
			return None
		return _Row({field: row.get(field) for field in fields})

	def set_value(self, doctype, name, values, update_modified=True):
		frappe.writes.append((doctype, name, dict(values)))
		# Written through, so a second geocode sees what the first one recorded.
		frappe.records.setdefault(doctype, {}).setdefault(name, {}).update(values)

	def get_single_value(self, doctype, field):
		return 0


def _get_all(doctype, filters=None, or_filters=None, fields=None, order_by=None, limit=None, **kwargs):
	frappe.listed.append((doctype, tuple(fields or ())))
	out = []
	for name, row in frappe.records.get(doctype, {}).items():
		row = dict(row, name=name)
		if _matches(row, filters) and _matches_any(row, or_filters):
			out.append(_Row({field: row.get(field) for field in fields or ["name"]}))
	return out


class _TravelSettings:
	def get_password(self, field, raise_exception=True):
		return "SERVER-KEY" if field == "google_geocoding_api_key" else None


def setUpModule():
	global frappe, sites
	_modules_before.update(sys.modules)
	for name in STUBBED:
		_saved_modules[name] = sys.modules.pop(name, None)

	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda value, precision=None: float(value or 0)
	utils.cint = lambda value: int(float(value or 0))
	frappe.utils = utils
	frappe._ = lambda text, *a, **k: text
	frappe.db = _Db()
	frappe.get_all = _get_all
	frappe.get_cached_doc = lambda doctype, *a, **k: _TravelSettings()
	frappe.get_traceback = lambda *a, **k: "traceback"
	frappe.log_error = lambda *a, **k: frappe.logged.append((a, k))
	frappe.enqueue = lambda method, **kwargs: frappe.enqueued.append((method, kwargs))
	frappe.flags = types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
	sys.modules.update({"frappe": frappe, "frappe.utils": utils})
	_reset()

	sites = importlib.import_module("erpnext_enhancements.workforce.sites")


def tearDownModule():
	for name in set(sys.modules) - _modules_before:
		if name == "frappe" or name.startswith(("frappe.", "erpnext_enhancements")):
			sys.modules.pop(name, None)
	for name, module in _saved_modules.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _reset(**records):
	frappe.schema = {doctype: set(columns) for doctype, columns in SCHEMA.items()}
	frappe.records = {"Project": {}, "Address": dict(_ADDRESSES)}
	for doctype, rows in records.items():
		frappe.records.setdefault(doctype, {}).update(rows)
	frappe.reads = []
	frappe.writes = []
	frappe.listed = []
	frappe.logged = []
	frappe.enqueued = []


#: The job site (written as one line by the Places picker), the customer's billing office in
#: another city, a site with only its lines, and one with nothing written on it.
_ADDRESSES = {
	"SITE-Plaza": {
		"address_line1": "12 Example Way",
		"city": "Springfield",
		"state": "UT",
		"pincode": "84000",
		"country": "United States",
		"custom_full_address": "12 Example Way, Springfield, UT 84000, USA",
	},
	"BILL-Office": {
		"address_line1": "400 Ledger Ave",
		"city": "Capital City",
		"state": "NV",
		"pincode": "89000",
		"custom_full_address": "400 Ledger Ave, Capital City, NV 89000, USA",
		"custom_latitude": 36.1,
		"custom_longitude": -115.1,
	},
	"SITE-Lines": {
		"address_line1": "7 Fountain Ct",
		"address_line2": "Unit B",
		"city": "Riverton",
		"state": "UT",
		"pincode": "84065",
		"country": "United States",
	},
	"SITE-Blank": {},
}


class _ProjectDoc:
	"""A Project in an ``on_update`` hook: attributes for the fields it has, ``name``, and what it
	held before this save (``None`` for a new one)."""

	def __init__(self, name="PRJ-0001", before=None, **fields):
		self.name = name
		self._before = before
		for field, value in fields.items():
			setattr(self, field, value)

	def get_doc_before_save(self):
		return self._before


# --------------------------------------------------------------------------- the reader


class TestProjectAddressText(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_order_is_typed_then_primary_then_customer_or_lead(self):
		self.assertEqual(
			sites.PROJECT_ADDRESS_FIELDS,
			("custom_project_address", "primary_address", "custom_customer__lead_address"),
		)

	def test_a_typed_address_wins(self):
		row = {
			"custom_project_address": "  1 Typed St, Springfield, UT  ",
			"primary_address": "SITE-Plaza",
			"custom_customer__lead_address": "BILL-Office",
		}
		self.assertEqual(sites.project_address_text(row), "1 Typed St, Springfield, UT")

	def test_the_primary_address_comes_before_the_customer_or_lead_address(self):
		row = {"primary_address": "SITE-Plaza", "custom_customer__lead_address": "BILL-Office"}
		self.assertEqual(sites.project_address_text(row), "12 Example Way, Springfield, UT 84000, USA")

	def test_a_project_made_from_an_opportunity_holds_only_the_primary_address(self):
		row = {
			"custom_project_address": None,
			"primary_address": "SITE-Plaza",
			"custom_customer__lead_address": None,
		}
		self.assertEqual(sites.project_address_text(row), "12 Example Way, Springfield, UT 84000, USA")

	def test_an_address_without_a_full_line_reads_as_its_lines_joined(self):
		self.assertEqual(
			sites.project_address_text({"primary_address": "SITE-Lines"}),
			"7 Fountain Ct, Unit B, Riverton, UT, 84065, United States",
		)

	def test_an_empty_or_missing_primary_address_gives_way_to_the_next_link(self):
		for name in ("SITE-Blank", "SITE-Gone"):
			with self.subTest(primary=name):
				row = {"primary_address": name, "custom_customer__lead_address": "BILL-Office"}
				self.assertEqual(
					sites.project_address_text(row), "400 Ledger Ave, Capital City, NV 89000, USA"
				)

	def test_a_row_built_without_the_primary_address_still_reads_the_older_link(self):
		self.assertEqual(
			sites.project_address_text({"custom_customer__lead_address": "SITE-Plaza"}),
			"12 Example Way, Springfield, UT 84000, USA",
		)

	def test_nothing_reads_as_blank(self):
		self.assertEqual(sites.project_address_text({}), "")
		self.assertEqual(
			sites.project_address_text({"primary_address": "", "custom_project_address": "  "}), ""
		)

	def test_a_site_without_the_full_address_column_reads_the_lines(self):
		frappe.schema["Address"].discard("custom_full_address")
		self.assertEqual(
			sites.project_address_text({"primary_address": "SITE-Plaza"}),
			"12 Example Way, Springfield, UT, 84000, United States",
		)


# --------------------------------------------------------------------------- the save hook


class TestProjectSaveHook(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_change_key_follows_the_same_order(self):
		doc = _ProjectDoc(
			custom_project_address="",
			primary_address="SITE-Plaza",
			custom_customer__lead_address="BILL-Office",
		)
		self.assertEqual(sites._doc_address_text(doc), "SITE-Plaza")
		doc.custom_project_address = "1 Typed St"
		self.assertEqual(sites._doc_address_text(doc), "1 Typed St")
		self.assertEqual(
			sites._doc_address_text(_ProjectDoc(custom_customer__lead_address="BILL-Office")), "BILL-Office"
		)

	def test_a_doc_without_the_fields_reads_blank_instead_of_raising(self):
		# doc_events fire during ERPNext's own test bootstrap, before the custom fields exist.
		self.assertEqual(sites._doc_address_text(_ProjectDoc()), "")

	def test_a_new_project_with_only_a_primary_address_is_geocoded(self):
		sites.on_project_update(_ProjectDoc(primary_address="SITE-Plaza"))
		self.assertEqual(len(frappe.enqueued), 1)
		method, kwargs = frappe.enqueued[0]
		self.assertEqual(method, "erpnext_enhancements.workforce.sites.geocode_project")
		self.assertEqual(kwargs["project"], "PRJ-0001")
		self.assertFalse(kwargs["force"])
		self.assertTrue(kwargs["enqueue_after_commit"])

	def test_a_saved_project_still_without_a_point_is_geocoded(self):
		before = _ProjectDoc(primary_address="SITE-Plaza")
		sites.on_project_update(_ProjectDoc(before=before, primary_address="SITE-Plaza"))
		self.assertEqual(len(frappe.enqueued), 1)
		self.assertFalse(frappe.enqueued[0][1]["force"])

	def test_an_unchanged_project_with_a_point_is_left_alone(self):
		before = _ProjectDoc(primary_address="SITE-Plaza")
		doc = _ProjectDoc(
			before=before,
			primary_address="SITE-Plaza",
			custom_site_latitude=40.5,
			custom_site_longitude=-111.9,
		)
		sites.on_project_update(doc)
		self.assertEqual(frappe.enqueued, [])

	def test_a_moved_primary_address_re_geocodes(self):
		before = _ProjectDoc(primary_address="SITE-Plaza")
		doc = _ProjectDoc(
			before=before,
			primary_address="SITE-Lines",
			custom_site_latitude=40.5,
			custom_site_longitude=-111.9,
		)
		sites.on_project_update(doc)
		self.assertEqual(len(frappe.enqueued), 1)
		self.assertTrue(frappe.enqueued[0][1]["force"])

	def test_a_project_with_no_site_at_all_is_not_geocoded(self):
		sites.on_project_update(_ProjectDoc())
		self.assertEqual(frappe.enqueued, [])


# --------------------------------------------------------------------------- the geocode itself


class TestGeocodeProject(unittest.TestCase):
	def setUp(self):
		_reset(Project={"PRJ-0001": {"is_active": "Yes", "primary_address": "SITE-Plaza"}})

	def test_it_asks_for_the_primary_address_and_sends_its_text_to_google(self):
		calls = []

		def geocode_text(address, timeout=None):
			calls.append(address)
			return {"lat": 40.5, "lng": -111.9, "state": "UT", "country": "US"}, None

		with mock.patch.object(sites, "geocode_text", geocode_text):
			point = sites.geocode_project("PRJ-0001")

		self.assertEqual(point, {"lat": 40.5, "lng": -111.9})
		project_read = next(r for r in frappe.reads if r[0] == "Project")
		self.assertIn("primary_address", project_read[2])
		self.assertEqual(calls, ["12 Example Way, Springfield, UT 84000, USA"])
		self.assertEqual(len(frappe.writes), 1)
		doctype, name, values = frappe.writes[0]
		self.assertEqual((doctype, name), ("Project", "PRJ-0001"))
		self.assertEqual(values["custom_site_location_source"], "Geocoded")
		self.assertEqual(values["custom_site_geocoded_from"], "12 Example Way, Springfield, UT 84000, USA")
		self.assertEqual(frappe.logged, [])

	def test_a_project_with_no_site_makes_no_call(self):
		frappe.records["Project"]["PRJ-0001"]["primary_address"] = None
		with mock.patch.object(sites, "geocode_text", side_effect=AssertionError("no call expected")):
			self.assertIsNone(sites.geocode_project("PRJ-0001"))
		self.assertEqual(frappe.writes, [])

	def test_a_site_whose_project_lacks_the_primary_address_column_still_works(self):
		frappe.schema["Project"].discard("primary_address")
		frappe.records["Project"]["PRJ-0001"]["custom_customer__lead_address"] = "SITE-Lines"
		with mock.patch.object(
			sites, "geocode_text", return_value=({"lat": 40.5, "lng": -111.9}, None)
		) as call:
			sites.geocode_project("PRJ-0001")
		call.assert_called_once_with("7 Fountain Ct, Unit B, Riverton, UT, 84065, United States")


# --------------------------------------------------------------------------- the daily backfill


class TestBackfill(unittest.TestCase):
	def setUp(self):
		_reset(
			Project={
				"PRJ-PRIMARY": {"is_active": "Yes", "primary_address": "SITE-Plaza"},
				"PRJ-LEGACY": {"is_active": "Yes", "custom_customer__lead_address": "SITE-Lines"},
				"PRJ-NOTHING": {"is_active": "Yes"},
				"PRJ-PINNED": {
					"is_active": "Yes",
					"primary_address": "SITE-Plaza",
					"custom_site_latitude": 40.5,
					"custom_site_longitude": -111.9,
				},
				"PRJ-CLOSED": {"is_active": "No", "primary_address": "SITE-Plaza"},
			}
		)

	def test_a_project_with_only_a_primary_address_is_a_candidate(self):
		self.assertEqual(sites.backfill_missing_site_coordinates(), 2)
		enqueued = sorted(kwargs["project"] for _method, kwargs in frappe.enqueued)
		self.assertEqual(enqueued, ["PRJ-LEGACY", "PRJ-PRIMARY"])
		listed = next(fields for doctype, fields in frappe.listed if doctype == "Project")
		self.assertIn("primary_address", listed)

	def test_the_limit_still_holds(self):
		self.assertEqual(sites.backfill_missing_site_coordinates(limit=1), 1)


# --------------------------------------------------------------------------- an edited Address (v1.886.0)

PLAZA_TEXT = "12 Example Way, Springfield, UT 84000, USA"
LINES_TEXT = "7 Fountain Ct, Unit B, Riverton, UT, 84065, United States"
OLD_TEXT = "99 Wrong Street, Springfield, UT 84000, USA"


class _AddressDoc:
	"""An Address in an ``on_update`` hook: attributes for the fields it has, and what it held
	before this save (``None`` for a new one)."""

	def __init__(self, name="SITE-Plaza", before=None, **fields):
		self.name = name
		self._before = before
		for field, value in fields.items():
			setattr(self, field, value)

	def get_doc_before_save(self):
		return self._before


def _plaza(**changes):
	return dict(_ADDRESSES["SITE-Plaza"], **changes)


def _point(source="Geocoded", geocoded_from=OLD_TEXT, lat=40.5, lng=-111.9):
	return {
		"custom_site_latitude": lat,
		"custom_site_longitude": lng,
		"custom_site_location_source": source,
		"custom_site_geocoded_from": geocoded_from,
	}


class TestAddressSaveHook(unittest.TestCase):
	def setUp(self):
		_reset(
			Project={
				"PRJ-PRIMARY": dict(_point(), is_active="Yes", primary_address="SITE-Plaza"),
				"PRJ-LEAD": {"is_active": "Yes", "custom_customer__lead_address": "SITE-Plaza"},
				"PRJ-TYPED": dict(
					_point(geocoded_from="1 Typed St"),
					is_active="Yes",
					custom_project_address="1 Typed St",
					primary_address="SITE-Plaza",
				),
				"PRJ-MANUAL": dict(_point(source="Manual"), is_active="Yes", primary_address="SITE-Plaza"),
				"PRJ-CLOSED": dict(_point(), is_active="No", primary_address="SITE-Plaza"),
				"PRJ-ELSEWHERE": dict(_point(), is_active="Yes", primary_address="SITE-Lines"),
			}
		)

	def _save(self, before, after, name="SITE-Plaza"):
		sites.on_address_update(_AddressDoc(name, before=_AddressDoc(name, **before), **after))
		return {kwargs["project"]: kwargs for _method, kwargs in frappe.enqueued}

	def test_a_street_put_right_re_geocodes_the_projects_sited_at_it(self):
		queued = self._save(
			_plaza(address_line1="99 Wrong Street", custom_full_address=OLD_TEXT),
			_plaza(),
		)
		self.assertEqual(sorted(queued), ["PRJ-LEAD", "PRJ-PRIMARY"])
		for kwargs in queued.values():
			self.assertTrue(kwargs["force"])
			self.assertTrue(kwargs["enqueue_after_commit"])
		self.assertEqual(
			{method for method, _kwargs in frappe.enqueued},
			{"erpnext_enhancements.workforce.sites.geocode_project"},
		)
		self.assertEqual(frappe.logged, [])

	def test_a_typed_address_a_manual_point_and_a_closed_project_are_left_alone(self):
		queued = self._save(_plaza(custom_full_address=OLD_TEXT), _plaza())
		for name in ("PRJ-TYPED", "PRJ-MANUAL", "PRJ-CLOSED", "PRJ-ELSEWHERE"):
			self.assertNotIn(name, queued)

	def test_a_manual_project_without_a_point_is_still_asked(self):
		frappe.records["Project"]["PRJ-MANUAL"].update(custom_site_latitude=0, custom_site_longitude=0)
		self.assertIn("PRJ-MANUAL", self._save(_plaza(custom_full_address=OLD_TEXT), _plaza()))

	def test_a_save_that_leaves_the_text_alone_queues_nothing(self):
		self.assertEqual(self._save(_plaza(phone="555-0100"), _plaza(phone="555-0199")), {})

	def test_the_comparison_is_the_text_the_geocoder_would_send(self):
		# The full line is the query when it is set, so a change to a field it does not
		# show moves nothing, and a change to the line alone moves the site.
		self.assertEqual(self._save(_plaza(country="US"), _plaza()), {})
		self.assertIn("PRJ-PRIMARY", self._save(_plaza(custom_full_address=OLD_TEXT), _plaza()))

	def test_a_new_address_queues_nothing(self):
		sites.on_address_update(_AddressDoc(before=None, **_plaza()))
		self.assertEqual(frappe.enqueued, [])

	def test_an_address_without_the_full_line_field_reads_its_lines(self):
		# doc_events fire during ERPNext's own test bootstrap, before the custom fields exist.
		before = {
			k: v for k, v in _plaza(address_line1="99 Wrong Street").items() if k != "custom_full_address"
		}
		after = {k: v for k, v in _plaza().items() if k != "custom_full_address"}
		self.assertIn("PRJ-PRIMARY", self._save(before, after))
		self.assertEqual(frappe.logged, [])

	def test_the_per_save_bound_holds(self):
		with mock.patch.object(sites, "ADDRESS_REGEOCODE_LIMIT", 1):
			self.assertEqual(len(self._save(_plaza(custom_full_address=OLD_TEXT), _plaza())), 1)

	def test_a_site_without_the_primary_address_column_still_follows_the_older_link(self):
		frappe.schema["Project"].discard("primary_address")
		self.assertEqual(sorted(self._save(_plaza(custom_full_address=OLD_TEXT), _plaza())), ["PRJ-LEAD"])

	def test_a_site_without_either_link_queues_nothing_and_does_not_raise(self):
		frappe.schema["Project"] -= {"primary_address", "custom_customer__lead_address"}
		self.assertEqual(self._save(_plaza(custom_full_address=OLD_TEXT), _plaza()), {})
		self.assertEqual(frappe.logged, [])

	def test_nothing_is_queued_during_migrate_install_or_a_patch(self):
		for flag in ("in_migrate", "in_install", "in_patch"):
			with self.subTest(flag=flag), mock.patch.object(frappe.flags, flag, True):
				self.assertEqual(self._save(_plaza(custom_full_address=OLD_TEXT), _plaza()), {})

	def test_the_hook_is_registered_on_address_on_update(self):
		tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		events = next(
			node.value
			for node in tree.body
			if isinstance(node, ast.Assign)
			and any(isinstance(t, ast.Name) and t.id == "doc_events" for t in node.targets)
		)
		address = next(
			value
			for key, value in zip(events.keys, events.values, strict=True)
			if isinstance(key, ast.Constant) and key.value == "Address"
		)
		hooks = {
			key.value: value
			for key, value in zip(address.keys, address.values, strict=True)
			if isinstance(key, ast.Constant)
		}
		self.assertIn("on_update", hooks)
		registered = hooks["on_update"]
		names = (
			[registered.value]
			if isinstance(registered, ast.Constant)
			else [e.value for e in registered.elts if isinstance(e, ast.Constant)]
		)
		self.assertIn("erpnext_enhancements.workforce.sites.on_address_update", names)


# --------------------------------------------------------------------------- a moved site, a failed one (v1.886.0)


class TestGeocodeMovesAndFailures(unittest.TestCase):
	def setUp(self):
		_reset(Project={"PRJ-0001": {"is_active": "Yes", "primary_address": "SITE-Plaza"}})

	def _project(self):
		return frappe.records["Project"]["PRJ-0001"]

	def test_the_job_an_address_edit_queues_re_geocodes_from_the_new_text(self):
		self._project().update(_point(geocoded_from=OLD_TEXT))
		with mock.patch.object(
			sites, "geocode_text", return_value=({"lat": 40.6, "lng": -111.8}, None)
		) as call:
			self.assertEqual(sites.geocode_project("PRJ-0001", force=True), {"lat": 40.6, "lng": -111.8})
		call.assert_called_once_with(PLAZA_TEXT)
		self.assertEqual(self._project()["custom_site_geocoded_from"], PLAZA_TEXT)
		self.assertEqual(self._project()["custom_site_location_source"], "Geocoded")

	def test_a_forced_geocode_of_the_text_the_point_came_from_makes_no_call(self):
		self._project().update(_point(geocoded_from=PLAZA_TEXT))
		with mock.patch.object(sites, "geocode_text") as call:
			self.assertEqual(sites.geocode_project("PRJ-0001", force=True), {"lat": 40.5, "lng": -111.9})
		call.assert_not_called()
		self.assertEqual(frappe.writes, [])

	def test_an_address_longer_than_the_field_matches_its_stored_copy(self):
		long_text = "Lot 14, " * 30 + "Springfield, UT"
		self.assertGreater(len(long_text), 140)
		self._project().update(_point(geocoded_from=long_text[:140]), custom_project_address=long_text)
		with mock.patch.object(sites, "geocode_text") as call:
			sites.geocode_project("PRJ-0001", force=True)
		call.assert_not_called()
		self.assertEqual(frappe.logged, [])
		self.assertEqual(frappe.writes, [])

	def test_a_manual_point_is_never_re_geocoded_or_cleared(self):
		self._project().update(_point(source="Manual"))
		with mock.patch.object(sites, "geocode_text") as call:
			self.assertEqual(sites.geocode_project("PRJ-0001", force=True), {"lat": 40.5, "lng": -111.9})
		call.assert_not_called()
		self.assertEqual(frappe.writes, [])

	def test_an_address_google_cannot_place_is_recorded_and_asked_once(self):
		with mock.patch.object(sites, "geocode_text", return_value=(None, "ZERO_RESULTS")) as call:
			self.assertIsNone(sites.geocode_project("PRJ-0001"))
			self.assertIsNone(sites.geocode_project("PRJ-0001"))
			self.assertIsNone(sites.geocode_project("PRJ-0001", force=True))
		self.assertEqual(call.call_count, 1)
		self.assertEqual(len(frappe.logged), 1)
		self.assertIn("Manual point", frappe.logged[0][1]["message"])
		self.assertEqual(
			frappe.writes,
			[
				(
					"Project",
					"PRJ-0001",
					{
						"custom_site_latitude": 0,
						"custom_site_longitude": 0,
						"custom_site_location_source": "",
						"custom_site_geocoded_from": PLAZA_TEXT,
					},
				)
			],
		)

	def test_a_result_with_no_usable_point_is_recorded_too(self):
		with mock.patch.object(sites, "geocode_text", return_value=(None, "no point")) as call:
			sites.geocode_project("PRJ-0001")
			sites.geocode_project("PRJ-0001")
		self.assertEqual(call.call_count, 1)

	def test_once_the_text_changes_google_is_asked_again(self):
		with mock.patch.object(sites, "geocode_text", return_value=(None, "ZERO_RESULTS")):
			sites.geocode_project("PRJ-0001")
		self._project()["primary_address"] = "SITE-Lines"
		with mock.patch.object(
			sites, "geocode_text", return_value=({"lat": 40.5, "lng": -111.9}, None)
		) as call:
			self.assertEqual(sites.geocode_project("PRJ-0001"), {"lat": 40.5, "lng": -111.9})
		call.assert_called_once_with(LINES_TEXT)

	def test_a_refused_key_is_not_recorded_so_it_is_retried(self):
		denied = "REQUEST_DENIED API keys with referer restrictions cannot be used with this API."
		with mock.patch.object(sites, "geocode_text", return_value=(None, denied)) as call:
			sites.geocode_project("PRJ-0001")
			sites.geocode_project("PRJ-0001")
		self.assertEqual(call.call_count, 2)
		self.assertEqual(frappe.writes, [])
		self.assertNotIn("Manual point", frappe.logged[0][1]["message"])

	def test_a_failed_re_geocode_drops_the_point_of_the_old_text(self):
		self._project().update(_point(geocoded_from=OLD_TEXT))
		with mock.patch.object(sites, "geocode_text", return_value=(None, "ZERO_RESULTS")):
			self.assertIsNone(sites.geocode_project("PRJ-0001", force=True))
		self.assertEqual(self._project()["custom_site_latitude"], 0)
		self.assertEqual(self._project()["custom_site_location_source"], "")
		self.assertEqual(self._project()["custom_site_geocoded_from"], PLAZA_TEXT)
		self.assertIsNone(sites.site_coordinates("PRJ-0001"))

	def test_a_failed_re_geocode_on_a_refused_key_keeps_the_point(self):
		self._project().update(_point(geocoded_from=OLD_TEXT))
		with mock.patch.object(sites, "geocode_text", return_value=(None, "REQUEST_DENIED")):
			sites.geocode_project("PRJ-0001", force=True)
		self.assertEqual(frappe.writes, [])
		self.assertEqual(self._project()["custom_site_latitude"], 40.5)

	def test_a_point_cleared_by_hand_is_geocoded_again(self):
		# Source still Geocoded, text unchanged, no point: somebody asking for a fresh geocode,
		# not a recorded failure.
		self._project().update(_point(geocoded_from=PLAZA_TEXT, lat=0, lng=0))
		with mock.patch.object(
			sites, "geocode_text", return_value=({"lat": 40.5, "lng": -111.9}, None)
		) as call:
			sites.geocode_project("PRJ-0001")
		call.assert_called_once_with(PLAZA_TEXT)

	def test_a_site_without_the_geocoded_from_column_logs_and_records_nothing(self):
		frappe.schema["Project"].discard("custom_site_geocoded_from")
		with mock.patch.object(sites, "geocode_text", return_value=(None, "ZERO_RESULTS")):
			sites.geocode_project("PRJ-0001")
		self.assertEqual(frappe.writes, [])
		self.assertEqual(len(frappe.logged), 1)


class TestBackfillMovesAndFailures(unittest.TestCase):
	def setUp(self):
		_reset(
			Project={
				"PRJ-FAILED": dict(
					_point(source="", geocoded_from=PLAZA_TEXT, lat=0, lng=0),
					is_active="Yes",
					primary_address="SITE-Plaza",
				),
				"PRJ-FAILED-THEN-EDITED": dict(
					_point(source="", geocoded_from=OLD_TEXT, lat=0, lng=0),
					is_active="Yes",
					primary_address="SITE-Plaza",
				),
				"PRJ-MISSING": {"is_active": "Yes", "primary_address": "SITE-Lines"},
				"PRJ-MOVED": dict(
					_point(geocoded_from=OLD_TEXT), is_active="Yes", primary_address="SITE-Plaza"
				),
				"PRJ-CURRENT": dict(
					_point(geocoded_from=LINES_TEXT), is_active="Yes", primary_address="SITE-Lines"
				),
				"PRJ-MANUAL": dict(
					_point(source="Manual"), is_active="Yes", custom_project_address="1 Typed St"
				),
				"PRJ-CLOSED-MOVED": dict(_point(), is_active="No", primary_address="SITE-Plaza"),
			}
		)

	def _queued(self, **kwargs):
		count = sites.backfill_missing_site_coordinates(**kwargs)
		queued = {kw["project"]: kw["force"] for _method, kw in frappe.enqueued}
		self.assertEqual(count, len(queued))
		return queued

	def test_missing_points_first_then_geocoded_points_whose_text_moved(self):
		self.assertEqual(
			self._queued(),
			{"PRJ-FAILED-THEN-EDITED": False, "PRJ-MISSING": False, "PRJ-MOVED": True},
		)
		self.assertEqual(
			[kw["project"] for _method, kw in frappe.enqueued][-1], "PRJ-MOVED", "the moved point comes last"
		)

	def test_the_limit_covers_both_passes_and_the_missing_points_win(self):
		self.assertEqual(sorted(self._queued(limit=2)), ["PRJ-FAILED-THEN-EDITED", "PRJ-MISSING"])

	def test_a_site_without_the_source_columns_still_backfills_missing_points(self):
		frappe.schema["Project"] -= {"custom_site_location_source", "custom_site_geocoded_from"}
		queued = self._queued()
		self.assertEqual(set(queued.values()), {False})
		self.assertIn("PRJ-MISSING", queued)
		self.assertEqual(frappe.logged, [])


# --------------------------------------------------------------------------- the bulk resolver


class TestSiteCoordinatesBulk(unittest.TestCase):
	def setUp(self):
		addresses = dict(_ADDRESSES)
		addresses["SITE-Pinned"] = dict(
			_ADDRESSES["SITE-Plaza"], custom_latitude=40.6, custom_longitude=-111.8
		)
		_reset(
			Address=addresses,
			Project={
				# A Project made from an Opportunity whose Primary Address carries a pin.
				"PRJ-A": {"primary_address": "SITE-Pinned"},
				# A job site with no pin, the billing office with one, and the job site's own point.
				"PRJ-B": {
					"primary_address": "SITE-Plaza",
					"custom_customer__lead_address": "BILL-Office",
					"custom_site_latitude": 40.5,
					"custom_site_longitude": -111.9,
					"custom_site_location_source": "Geocoded",
				},
				# The older link alone, as before.
				"PRJ-C": {"custom_customer__lead_address": "BILL-Office"},
			},
		)

	def test_a_pinned_primary_address_is_the_site(self):
		found = sites.site_coordinates_bulk(["PRJ-A"])
		self.assertEqual(found["PRJ-A"]["source"], "Address")
		self.assertEqual((found["PRJ-A"]["lat"], found["PRJ-A"]["lng"]), (40.6, -111.8))

	def test_the_billing_office_pin_never_beats_the_job_site(self):
		found = sites.site_coordinates_bulk(["PRJ-B"])
		self.assertEqual(found["PRJ-B"]["source"], "Geocoded")
		self.assertEqual((found["PRJ-B"]["lat"], found["PRJ-B"]["lng"]), (40.5, -111.9))

	def test_the_older_link_alone_still_resolves(self):
		found = sites.site_coordinates_bulk(["PRJ-C"])
		self.assertEqual(found["PRJ-C"]["source"], "Address")
		self.assertEqual((found["PRJ-C"]["lat"], found["PRJ-C"]["lng"]), (36.1, -115.1))


# --------------------------------------------------------------------------- the other readers


def _function_source(path, name):
	text = path.read_text(encoding="utf-8")
	for node in ast.walk(ast.parse(text)):
		if isinstance(node, ast.FunctionDef) and node.name == name:
			return ast.get_source_segment(text, node)
	raise AssertionError(f"{name} not found in {path}")


class TestCalendarSyncRows(unittest.TestCase):
	"""``project_address_text`` reads only what the row it is given holds, so each caller that
	builds a row must ask for ``primary_address``, between the typed address and the older link."""

	def _assert_in_order(self, source):
		positions = [
			source.find(f'"{field}"') for field in ("primary_address", "custom_customer__lead_address")
		]
		self.assertNotIn(-1, positions, source)
		self.assertLess(positions[0], positions[1], source)

	def test_the_calendar_sources_project_row(self):
		self._assert_in_order(
			_function_source(APP / "project_enhancements" / "calendar_sync" / "sources.py", "_project_row")
		)

	def test_the_cutover_profile_candidates(self):
		self._assert_in_order(
			_function_source(
				APP / "project_enhancements" / "calendar_sync" / "cutover.py", "profile_candidates"
			)
		)


if __name__ == "__main__":
	unittest.main()
