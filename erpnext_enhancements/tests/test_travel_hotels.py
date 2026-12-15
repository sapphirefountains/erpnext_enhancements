"""Bench-free tests for a hotel made on Plan a Trip's room card (``travel_management/hotels.py``).

A room's hotel is a Supplier, and the address every travel surface prints under it is that
Supplier's primary Address. The room card can now make the hotel, give it its address, or correct
that address, without leaving the page. What is guarded here all fails quietly in use:

1. **A hotel with an address nobody sees.** The Address must carry a Dynamic Link to the Supplier
   *and* be named in ``supplier_primary_address``: Trip Accommodation's ``address`` is fetched from
   that field, so an Address that is merely linked prints on no trip.
2. **A second record for a hotel already in the system.** The same name (any case or spacing) is
   refused; a similar name, or another Supplier at the same street, is offered first, and is made
   only once the person says "it's a different hotel".
3. **A way round the permission model.** The endpoints run on the person's own permissions: a
   user without Supplier and Address rights, or who cannot plan trips, is refused before anything
   is written, and ``ignore_permissions`` appears nowhere in the module.
4. **A request that writes more than an address.** Only the address fields reach the record; a
   name too long, a word in the phone box, a country not in the list, or a place id with no point
   is refused or dropped.
5. **A map pin that outlives its address.** A corrected address drops a Google point and place id,
   keeps a hand-placed one, and a correction aimed at an address that is no longer the hotel's is
   refused (a page loaded before someone else changed it).
6. **The page and the server drifting apart.** Every method the page calls exists and is
   whitelisted (the writing ones for POST only), and every class the new markup uses is styled.

unittest, not pytest, with its own CI step: a pytest-style suite in a unittest list is collected as
nothing, and this module's ``frappe`` stub must not share a process with another suite's.

Run: python -m unittest erpnext_enhancements.tests.test_travel_hotels -v
"""

import json
import os
import re
import sys
import types
import unittest

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRAVEL_DIR = os.path.join(APP_DIR, "travel_management")
PAGE_DIR = os.path.join(TRAVEL_DIR, "page", "plan_a_trip")

hotels = None


# --------------------------------------------------------------------------- the stub site


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as error:
			raise AttributeError(key) from error

	def __setattr__(self, key, value):
		self[key] = value


class World:
	"""One in-memory site: its records, the signed-in person's rights, and what was written."""

	def reset(self, perms=None):
		self.records = {"Supplier": {}, "Address": {}, "Country": {}, "Supplier Group": {}, "Project": {}}
		# Project's fields as its meta lists them, Custom Fields included: two Links to Address,
		# a Link to something else and a text field, neither of which names an Address record.
		self.meta_fields = {
			"Project": [
				_field("primary_address", "Link", "Address"),
				_field("custom_customer__lead_address", "Link", "Address"),
				_field("customer", "Link", "Customer"),
				_field("custom_project_address", "Small Text", None),
			]
		}
		for country in ("United States", "Canada"):
			self.records["Country"][country] = {"name": country}
		self.perms = set(perms if perms is not None else FULL_RIGHTS)
		self.trips = []  # (trip, hotel) pairs, one per room
		self.address_fields = {
			"custom_full_address",
			"custom_google_place_id",
			"custom_latitude",
			"custom_longitude",
			"custom_location_source",
		}
		self.writes = []  # (action, doctype, name, kwargs)
		self.reads = []  # (doctype, filters, limit_page_length) of every get_all

	def allowed(self, doctype, ptype):
		return (doctype, ptype) in self.perms

	def add_supplier(self, name, disabled=0):
		self.records["Supplier"][name] = {
			"doctype": "Supplier",
			"name": name,
			"supplier_name": name,
			"supplier_primary_address": None,
			"primary_address": "",
			"disabled": disabled,
		}
		return name

	def add_address(self, supplier, primary=True, also=(), flagged=None, **fields):
		"""An Address linked to ``supplier`` (and to each ``(doctype, name)`` in ``also``); its
		``supplier_primary_address`` when ``primary``; ``is_primary_address`` as ``flagged``, else
		as ``primary``."""
		title = fields.pop("address_title", supplier)
		name = _address_name(title, "Billing")
		row = {
			"doctype": "Address",
			"name": name,
			"address_title": title,
			"address_type": "Billing",
			"is_primary_address": int(primary if flagged is None else flagged),
			"links": [{"link_doctype": "Supplier", "link_name": supplier}]
			+ [{"link_doctype": doctype, "link_name": party} for doctype, party in also],
		}
		for field in hotels.ADDRESS_FIELDS:
			row[field] = fields.get(field, "")
		for field in self.address_fields:
			row[field] = fields.get(field, 0 if field in ("custom_latitude", "custom_longitude") else "")
		row["custom_full_address"] = _full(row)
		self.records["Address"][name] = row
		if primary:
			self.records["Supplier"][supplier]["supplier_primary_address"] = name
		return name


def _field(fieldname, fieldtype, options):
	return types.SimpleNamespace(fieldname=fieldname, fieldtype=fieldtype, options=options)


WORLD = World()

FULL_RIGHTS = {
	("Travel Trip", "create"),
	("Travel Trip", "read"),
	("Supplier", "read"),
	("Supplier", "create"),
	("Supplier", "write"),
	("Address", "read"),
	("Address", "create"),
	("Address", "write"),
}


def _full(row):
	parts = [row.get(f) for f in ("address_line1", "address_line2", "city", "state", "pincode")]
	return ", ".join(part for part in parts if part)


def _address_name(title, address_type):
	base = f"{title}-{address_type}"
	name, n = base, 0
	while name in WORLD.records["Address"]:
		n += 1
		name = f"{base}-{n}"
	return name


def _matches(row, filters):
	for key, want in (filters or {}).items():
		have = row.get(key)
		if isinstance(want, (list, tuple)) and want and want[0] == "in":
			if have not in want[1]:
				return False
		elif isinstance(want, (list, tuple)) and want and want[0] == "like":
			pattern = "^" + ".*".join(re.escape(part) for part in want[1].split("%")) + "$"
			if not re.match(pattern, str(have or ""), re.I):
				return False
		elif have != want:
			return False
	return True


class FakeDoc:
	def __init__(self, data):
		object.__setattr__(self, "_data", dict(data))

	def __getattr__(self, key):
		try:
			return object.__getattribute__(self, "_data")[key]
		except KeyError as error:
			raise AttributeError(key) from error

	def __setattr__(self, key, value):
		self._data[key] = value

	def get(self, key, default=None):
		return self._data.get(key, default)

	def update(self, values):
		self._data.update(values)

	def has_link(self, doctype, name):
		return any(
			link["link_doctype"] == doctype and link["link_name"] == name
			for link in self._data.get("links") or []
		)

	def insert(self, **kwargs):
		doctype = self._data["doctype"]
		WORLD.writes.append(("insert", doctype, None, kwargs))
		if not kwargs.get("ignore_permissions") and not WORLD.allowed(doctype, "create"):
			raise FRAPPE.PermissionError(f"No create on {doctype}")
		table = WORLD.records[doctype]
		if doctype == "Supplier":
			name = self._data["supplier_name"]
			if any(existing.casefold() == name.casefold() for existing in table):
				raise FRAPPE.DuplicateEntryError(name)
			self._data.setdefault("supplier_primary_address", None)
			self._data.setdefault("primary_address", "")
			self._data.setdefault("disabled", 0)
		elif doctype == "Address":
			name = _address_name(self._data["address_title"], self._data["address_type"])
			self._data["custom_full_address"] = _full(self._data)
		else:
			name = self._data.get("name")
		self._data["name"] = name
		table[name] = dict(self._data)
		return self

	def save(self, **kwargs):
		doctype = self._data["doctype"]
		WORLD.writes.append(("save", doctype, self._data["name"], kwargs))
		if not kwargs.get("ignore_permissions") and not WORLD.allowed(doctype, "write"):
			raise FRAPPE.PermissionError(f"No write on {doctype}")
		if doctype == "Address":
			self._data["custom_full_address"] = _full(self._data)
		WORLD.records[doctype][self._data["name"]] = dict(self._data)
		return self

	def db_set(self, values, value=None, **kwargs):
		if not isinstance(values, dict):
			values = {values: value}
		WORLD.writes.append(("db_set", self._data["doctype"], self._data["name"], dict(values)))
		self._data.update(values)
		WORLD.records[self._data["doctype"]][self._data["name"]].update(values)


FRAPPE = None


def _install_frappe_stub():
	global FRAPPE
	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")

	def cint(value):
		try:
			return int(float(value or 0))
		except (TypeError, ValueError):
			return 0

	def whitelist(*args, **kwargs):
		def mark(fn):
			fn._whitelisted = kwargs.get("methods") or ["GET", "POST"]
			return fn

		if args and callable(args[0]) and not kwargs:
			return mark(args[0])
		return mark

	class ValidationError(Exception):
		pass

	def throw(message, exc=None, *args, **kwargs):
		raise (exc or ValidationError)(message)

	def has_permission(doctype, ptype="read", doc=None, throw=False, **kwargs):
		ok = WORLD.allowed(doctype, ptype)
		if not ok and throw:
			raise frappe.PermissionError(f"No {ptype} on {doctype}")
		return ok

	def get_doc(arg, name=None):
		if isinstance(arg, dict):
			return FakeDoc(arg)
		row = WORLD.records.get(arg, {}).get(name)
		if row is None:
			raise frappe.DoesNotExistError(f"{arg} {name}")
		return FakeDoc(json.loads(json.dumps(row)))

	def _rows(doctype, filters):
		if doctype == "Dynamic Link":
			rows = []
			for address in WORLD.records["Address"].values():
				for link in address.get("links") or []:
					rows.append(
						{
							"parenttype": "Address",
							"parent": address["name"],
							"link_doctype": link["link_doctype"],
							"link_name": link["link_name"],
						}
					)
		else:
			rows = list(WORLD.records.get(doctype, {}).values())
		return [row for row in rows if _matches(row, filters)]

	def get_all(doctype, filters=None, fields=None, limit_page_length=None, **kwargs):
		WORLD.reads.append((doctype, dict(filters or {}), limit_page_length))
		fields = fields or ["name"]
		return [_Dict({f: row.get(f) for f in fields}) for row in _rows(doctype, filters)]

	def get_list(doctype, filters=None, fields=None, **kwargs):
		if not WORLD.allowed(doctype, "read"):
			return []
		return get_all(doctype, filters=filters, fields=fields, **kwargs)

	class Meta:
		def __init__(self, doctype):
			self.doctype = doctype
			self.fields = list(WORLD.meta_fields.get(doctype, []))

		def has_field(self, field):
			return self.doctype == "Address" and (
				field in WORLD.address_fields or field in hotels.ADDRESS_FIELDS
			)

	db = types.SimpleNamespace()

	def get_value(doctype, name, fields, as_dict=False, **kwargs):
		row = WORLD.records.get(doctype, {}).get(name) if isinstance(name, str) else None
		if row is None:
			return None
		if isinstance(fields, str):
			return row.get(fields)
		values = _Dict({f: row.get(f) for f in fields})
		return values if as_dict else tuple(values.values())

	def exists(doctype, name=None):
		return name in WORLD.records.get(doctype, {})

	def sql(query, values=None, **kwargs):
		assert "tabTrip Accommodation" in query, query
		hotel = values[0]
		return [(len({trip for trip, room_hotel in WORLD.trips if room_hotel == hotel}),)]

	db.get_value = get_value
	db.exists = exists
	db.sql = sql

	utils.cint = cint
	frappe.utils = utils
	frappe._ = lambda text, *a, **k: text
	frappe.whitelist = whitelist
	frappe.throw = throw
	frappe.ValidationError = ValidationError
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
	frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
	frappe.has_permission = has_permission
	frappe.get_doc = get_doc
	frappe.get_all = get_all
	frappe.get_list = get_list
	frappe.get_meta = Meta
	frappe.parse_json = json.loads
	frappe.db = db
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	FRAPPE = frappe


def setUpModule():
	global hotels
	_install_frappe_stub()
	from erpnext_enhancements.travel_management import hotels as h

	hotels = h
	# The company's country comes from ERPNext's Global Defaults through api.travel, which needs far
	# more of frappe than this stub has. Its answer on production is "United States".
	hotels._home_country = lambda: "United States"


def address(**overrides):
	values = {
		"address_line1": "3000 Paradise Road",
		"address_line2": "",
		"city": "Las Vegas",
		"state": "NV",
		"pincode": "89109",
		"country": "United States",
		"phone": "",
	}
	values.update(overrides)
	return values


def picked(**overrides):
	"""An address as a Google pick sends it: the fields plus the point and the place id."""
	values = address(latitude=36.1365, longitude=-115.1525, place_id="ChIJ-test_place01")
	values.update(overrides)
	return values


# --------------------------------------------------------------------------- the pure rules


class TestCleanName(unittest.TestCase):
	def test_trims_and_collapses(self):
		self.assertEqual(hotels.clean_name("  Hotel \t Nova \n"), "Hotel Nova")

	def test_refuses_blank_short_and_markup(self):
		for bad in ("", "   ", None, "A", "<b>Inn</b>", "Inn > Motel"):
			with self.subTest(bad=bad), self.assertRaises(FRAPPE.ValidationError):
				hotels.clean_name(bad)

	def test_refuses_too_long(self):
		# The name is also the Address's title, and "<title>-Billing-1" must fit a 140 name.
		with self.assertRaises(FRAPPE.ValidationError):
			hotels.clean_name("H" * (hotels.NAME_MAX + 1))
		self.assertEqual(len(hotels.clean_name("H" * hotels.NAME_MAX)), hotels.NAME_MAX)
		self.assertLessEqual(hotels.NAME_MAX + len("-Billing-99"), 140)


class TestCleanAddress(unittest.TestCase):
	def test_keeps_only_address_fields(self):
		raw = address(name="Injected", doctype="User", is_primary_address=0, links=[{"x": 1}])
		values = hotels.clean_address(raw, "United States")
		self.assertEqual(set(values), set(hotels.ADDRESS_FIELDS) | {"point", "place_id"})

	def test_reads_json(self):
		values = hotels.clean_address(json.dumps(address()), "United States")
		self.assertEqual(values["city"], "Las Vegas")

	def test_street_and_city_required(self):
		for field in ("address_line1", "city"):
			with self.subTest(field=field), self.assertRaises(FRAPPE.ValidationError):
				hotels.clean_address(address(**{field: "  "}), "United States")

	def test_not_a_dict_is_refused(self):
		for bad in ("[1, 2]", 7, ["a"]):
			with self.subTest(bad=bad), self.assertRaises(FRAPPE.ValidationError):
				hotels.clean_address(bad, "United States")

	def test_country_defaults_to_home(self):
		self.assertEqual(hotels.clean_address(address(country=""), "Canada")["country"], "Canada")
		self.assertEqual(hotels.clean_address(address(country=""), None)["country"], "United States")

	def test_phone(self):
		for good in ("(702) 555-0142", "+1 702 555 0142", "702.555.0142 ext 12", "7025550142x12"):
			with self.subTest(good=good):
				self.assertEqual(hotels.clean_address(address(phone=good), "United States")["phone"], good)
		for bad in ("front desk", "555-01", "call 702 555 0142"):
			with self.subTest(bad=bad), self.assertRaises(FRAPPE.ValidationError):
				hotels.clean_address(address(phone=bad), "United States")

	def test_point_and_place_id(self):
		values = hotels.clean_address(picked(), "United States")
		self.assertEqual(values["point"], (36.1365, -115.1525))
		self.assertEqual(values["place_id"], "ChIJ-test_place01")

	def test_place_id_without_a_point_is_dropped(self):
		values = hotels.clean_address(address(place_id="ChIJ-test_place01"), "United States")
		self.assertIsNone(values["point"])
		self.assertEqual(values["place_id"], "")

	def test_place_id_that_is_not_one_is_dropped(self):
		values = hotels.clean_address(picked(place_id="x' or 1=1 --"), "United States")
		self.assertEqual(values["place_id"], "")

	def test_field_too_long(self):
		with self.assertRaises(FRAPPE.ValidationError):
			hotels.clean_address(address(address_line2="x" * 141), "United States")


class TestUsablePoint(unittest.TestCase):
	def test_rules(self):
		self.assertEqual(hotels.usable_point("36.1", "-115.1"), (36.1, -115.1))
		for lat, lng in ((0, -115.1), (36.1, 0), (None, 1), ("x", 1), (91, 1), (1, 181), (float("nan"), 1)):
			with self.subTest(lat=lat, lng=lng):
				self.assertIsNone(hotels.usable_point(lat, lng))


class TestPointFields(unittest.TestCase):
	def values(self, **overrides):
		return hotels.clean_address(address(**overrides), "United States")

	def test_a_pick_stores_its_point(self):
		fields = hotels.point_fields(hotels.clean_address(picked(), "United States"))
		self.assertEqual(fields["custom_location_source"], "Google")
		self.assertEqual(fields["custom_google_place_id"], "ChIJ-test_place01")
		self.assertEqual((fields["custom_latitude"], fields["custom_longitude"]), (36.1365, -115.1525))

	def test_a_new_address_typed_by_hand_has_no_point(self):
		self.assertEqual(hotels.point_fields(self.values()), {})

	def test_an_unchanged_correction_keeps_everything(self):
		current = dict(address(), custom_location_source="Google")
		self.assertEqual(hotels.point_fields(self.values(phone="702-555-0142"), current), {})
		# Case and spacing are not a change.
		self.assertEqual(hotels.point_fields(self.values(city="LAS  VEGAS"), current), {})

	def test_a_changed_correction_drops_a_google_point(self):
		current = dict(address(), custom_location_source="Google")
		fields = hotels.point_fields(self.values(address_line1="3001 Paradise Road"), current)
		self.assertEqual(
			fields,
			{
				"custom_google_place_id": "",
				"custom_latitude": 0,
				"custom_longitude": 0,
				"custom_location_source": "",
			},
		)

	def test_a_changed_correction_keeps_a_hand_placed_point(self):
		current = dict(address(), custom_location_source="Manual")
		fields = hotels.point_fields(self.values(pincode="89169"), current)
		self.assertEqual(fields, {"custom_google_place_id": ""})


class TestNamesAlike(unittest.TestCase):
	def test_same(self):
		for a, b in (
			("Hotel Nova", "hotel nova"),
			("Hotel  Nova", "Hotel Nova"),
			("Hôtel Nova", "Hotel Nova"),
		):
			with self.subTest(a=a, b=b):
				self.assertEqual(hotels.names_alike(a, b), "same name")

	def test_similar(self):
		for a, b in (
			("The Nova", "Nova Hotel"),
			("Nova Hotel & Suites", "Nova"),
			("Palm Grove Carmel", "Palm Grove Suites by Brightway Carmel"),
			("Desert Springs Resort", "Desrt Springs Resort"),
		):
			with self.subTest(a=a, b=b):
				self.assertEqual(hotels.names_alike(a, b), "similar name")

	def test_not_alike(self):
		for a, b in (
			("Nova", "Nova Brightway Downtown"),  # one word inside a longer name is too little
			("Palm Grove Carmel", "Palm Grove Fishers"),
			("Hotel", "Motel"),  # nothing but generic words
			("Nova", ""),
		):
			with self.subTest(a=a, b=b):
				self.assertIsNone(hotels.names_alike(a, b))


class TestSamePlace(unittest.TestCase):
	def test_same_place_id(self):
		self.assertTrue(
			hotels.same_place(
				{"custom_google_place_id": "P1", "address_line1": "1 A St"},
				{"place_id": "P1", "address_line1": "9 B St"},
			)
		)

	def test_same_street_written_two_ways(self):
		a = {"address_line1": "3000 Paradise Road", "city": "Las Vegas", "pincode": "89109"}
		b = {"address_line1": "3000 PARADISE RD.", "city": "las vegas", "pincode": "89109-1234"}
		self.assertTrue(hotels.same_place(a, b))
		self.assertTrue(hotels.same_place(a, dict(b, pincode="")))

	def test_different_zip_city_or_street(self):
		a = {"address_line1": "3000 Paradise Road", "city": "Las Vegas", "pincode": "89109"}
		self.assertFalse(hotels.same_place(a, dict(a, pincode="89169")))
		self.assertFalse(hotels.same_place(a, dict(a, city="Henderson")))
		self.assertFalse(hotels.same_place(a, dict(a, address_line1="3001 Paradise Road")))
		self.assertFalse(
			hotels.same_place({"address_line1": "", "city": "X"}, {"address_line1": "", "city": "X"})
		)


class TestRankMatches(unittest.TestCase):
	def test_order_and_one_per_supplier(self):
		found = [
			{"name": "B", "label": "B", "why": "similar name"},
			{"name": "A", "label": "A", "why": "same address"},
			{"name": "B", "label": "B", "why": "same address"},
			{"name": "C", "label": "C", "why": "same name"},
		]
		ranked = hotels.rank_matches(found)
		self.assertEqual(
			[(m["name"], m["why"]) for m in ranked],
			[("C", "same name"), ("A", "same address"), ("B", "same address")],
		)

	def test_capped(self):
		found = [{"name": f"S{i}", "label": f"S{i}", "why": "similar name"} for i in range(20)]
		self.assertEqual(len(hotels.rank_matches(found)), hotels.MAX_MATCHES)


# --------------------------------------------------------------------------- the endpoints


class SiteCase(unittest.TestCase):
	def setUp(self):
		WORLD.reset()

	def supplier(self, name):
		return WORLD.records["Supplier"][name]


class TestCreateHotel(SiteCase):
	def test_makes_supplier_address_and_primary_link(self):
		answer = hotels.create_hotel("Hotel Nova", json.dumps(picked(phone="702-555-0142")))
		self.assertTrue(answer["created"])

		supplier = self.supplier("Hotel Nova")
		self.assertEqual(supplier["supplier_type"], "Company")
		self.assertEqual(supplier["country"], "United States")
		self.assertIsNone(supplier["supplier_group"])  # this site has no Lodging group

		address_name = supplier["supplier_primary_address"]
		self.assertEqual(address_name, "Hotel Nova-Billing")
		row = WORLD.records["Address"][address_name]
		self.assertEqual(row["links"], [{"link_doctype": "Supplier", "link_name": "Hotel Nova"}])
		self.assertEqual(row["address_title"], "Hotel Nova")
		self.assertEqual(row["address_type"], "Billing")
		self.assertEqual(row["is_primary_address"], 1)
		self.assertEqual(row["phone"], "702-555-0142")
		self.assertEqual(row["custom_location_source"], "Google")
		self.assertEqual(row["custom_google_place_id"], "ChIJ-test_place01")
		# The display text the Supplier keeps beside the link, as its validate hook would set it.
		self.assertEqual(supplier["primary_address"], row["custom_full_address"])

		hotel = answer["hotel"]
		self.assertEqual(hotel["name"], "Hotel Nova")
		self.assertEqual(hotel["address_name"], address_name)
		self.assertEqual(hotel["text"], "3000 Paradise Road, Las Vegas, NV 89109")
		self.assertEqual(hotel["phone"], "702-555-0142")

	def test_order_is_supplier_then_address_then_link(self):
		hotels.create_hotel("Hotel Nova", address())
		actions = [(w[0], w[1]) for w in WORLD.writes]
		self.assertEqual(actions, [("insert", "Supplier"), ("insert", "Address"), ("db_set", "Supplier")])
		self.assertEqual(
			WORLD.writes[2][3],
			{
				"supplier_primary_address": "Hotel Nova-Billing",
				"primary_address": _full(WORLD.records["Address"]["Hotel Nova-Billing"]),
			},
		)

	def test_files_it_under_lodging_when_the_site_has_it(self):
		WORLD.records["Supplier Group"]["Lodging"] = {"name": "Lodging"}
		hotels.create_hotel("Hotel Nova", address())
		self.assertEqual(self.supplier("Hotel Nova")["supplier_group"], "Lodging")

	def test_typed_by_hand_has_no_point(self):
		hotels.create_hotel("Hotel Nova", address())
		row = WORLD.records["Address"]["Hotel Nova-Billing"]
		# Nothing is written to the point fields, so they keep their blank: no pin, no source.
		self.assertFalse(row.get("custom_location_source"))
		self.assertFalse(row.get("custom_latitude"))
		self.assertFalse(row.get("custom_google_place_id"))

	def test_a_site_without_the_point_fields(self):
		WORLD.address_fields = set()
		hotels.create_hotel("Hotel Nova", picked())
		row = WORLD.records["Address"]["Hotel Nova-Billing"]
		self.assertNotIn("custom_latitude", row)
		self.assertEqual(self.supplier("Hotel Nova")["supplier_primary_address"], "Hotel Nova-Billing")

	def test_same_name_is_refused_even_when_confirmed(self):
		WORLD.add_supplier("Hotel Nova")
		for confirm in (0, 1, "1"):
			with self.subTest(confirm=confirm):
				WORLD.writes = []
				answer = hotels.create_hotel("hotel  NOVA", address(), confirm_new=confirm)
				self.assertFalse(answer["created"])
				self.assertTrue(answer["exact"])
				self.assertEqual([m["name"] for m in answer["matches"]], ["Hotel Nova"])
				self.assertEqual(WORLD.writes, [])
		self.assertEqual(list(WORLD.records["Supplier"]), ["Hotel Nova"])

	def test_a_switched_off_supplier_still_holds_its_name(self):
		WORLD.add_supplier("Hotel Nova", disabled=1)
		answer = hotels.create_hotel("Hotel Nova", address(), confirm_new=1)
		self.assertTrue(answer["exact"])
		self.assertEqual(answer["matches"][0]["disabled"], 1)

	def test_similar_name_is_offered_then_made_once_confirmed(self):
		WORLD.add_supplier("The Nova")
		WORLD.add_address("The Nova", address_line1="1 Elsewhere Ave", city="Reno", state="NV")
		answer = hotels.create_hotel("Nova Hotel", address())
		self.assertFalse(answer["created"])
		self.assertFalse(answer["exact"])
		self.assertEqual(
			[(m["name"], m["why"], m["has_address"]) for m in answer["matches"]],
			[("The Nova", "similar name", True)],
		)
		self.assertEqual(answer["matches"][0]["address"], "1 Elsewhere Ave, Reno, NV")
		self.assertNotIn("Nova Hotel", WORLD.records["Supplier"])

		answer = hotels.create_hotel("Nova Hotel", address(), confirm_new=1)
		self.assertTrue(answer["created"])
		self.assertIn("Nova Hotel", WORLD.records["Supplier"])

	def test_same_address_is_offered(self):
		WORLD.add_supplier("Palm Court Partners")
		WORLD.add_address("Palm Court Partners", **address(address_line1="3000 PARADISE RD"))
		answer = hotels.create_hotel("Hotel Nova", address())
		self.assertFalse(answer["created"])
		self.assertEqual(
			[(m["name"], m["why"]) for m in answer["matches"]], [("Palm Court Partners", "same address")]
		)

	def test_same_place_id_is_offered(self):
		WORLD.add_supplier("Palm Court Partners")
		WORLD.add_address(
			"Palm Court Partners",
			address_line1="Somewhere else",
			city="Elsewhere",
			custom_google_place_id="ChIJ-test_place01",
		)
		answer = hotels.create_hotel("Hotel Nova", picked())
		self.assertEqual([m["why"] for m in answer["matches"]], ["same address"])

	def test_a_switched_off_supplier_is_not_offered_as_a_maybe(self):
		WORLD.add_supplier("The Nova", disabled=1)
		answer = hotels.create_hotel("Nova Hotel", address())
		self.assertTrue(answer["created"])

	def test_an_unrelated_supplier_is_not_offered(self):
		WORLD.add_supplier("Brightway Pumps")
		WORLD.add_address("Brightway Pumps", **address(address_line1="12 Industrial Way"))
		self.assertTrue(hotels.create_hotel("Hotel Nova", address())["created"])

	def test_a_race_on_the_name_is_a_plain_message(self):
		original = hotels.find_matches
		hotels.find_matches = lambda *a, **k: []
		try:
			WORLD.add_supplier("Hotel Nova")
			with self.assertRaises(FRAPPE.ValidationError) as caught:
				hotels.create_hotel("Hotel Nova", address())
		finally:
			hotels.find_matches = original
		self.assertIn("already exists", str(caught.exception))

	def test_country_must_be_one_on_file(self):
		with self.assertRaises(FRAPPE.ValidationError):
			hotels.create_hotel("Hotel Nova", address(country="Atlantis"))
		self.assertEqual(WORLD.writes, [])


class TestSaveHotelAddress(SiteCase):
	def setUp(self):
		super().setUp()
		WORLD.add_supplier("Hotel Nova")

	def test_adds_the_first_address(self):
		answer = hotels.save_hotel_address("Hotel Nova", json.dumps(address()))
		supplier = self.supplier("Hotel Nova")
		self.assertEqual(supplier["supplier_primary_address"], "Hotel Nova-Billing")
		row = WORLD.records["Address"]["Hotel Nova-Billing"]
		self.assertEqual(row["links"], [{"link_doctype": "Supplier", "link_name": "Hotel Nova"}])
		self.assertEqual(answer["hotel"]["text"], "3000 Paradise Road, Las Vegas, NV 89109")

	def test_refuses_a_second_first_address(self):
		WORLD.add_address("Hotel Nova", **address())
		WORLD.writes = []
		with self.assertRaises(FRAPPE.ValidationError):
			hotels.save_hotel_address("Hotel Nova", address(address_line1="1 Other St"))
		self.assertEqual(WORLD.writes, [])

	def test_corrects_the_address_in_place(self):
		name = WORLD.add_address(
			"Hotel Nova",
			**address(),
			custom_latitude=36.1,
			custom_longitude=-115.1,
			custom_location_source="Google",
			custom_google_place_id="OLD",
		)
		WORLD.writes = []
		answer = hotels.save_hotel_address(
			"Hotel Nova", address(address_line1="3001 Paradise Road"), address_name=name
		)
		self.assertEqual([(w[0], w[1]) for w in WORLD.writes], [("save", "Address")])
		row = WORLD.records["Address"][name]
		self.assertEqual(row["address_line1"], "3001 Paradise Road")
		self.assertEqual(
			(row["custom_latitude"], row["custom_google_place_id"], row["custom_location_source"]),
			(0, "", ""),
		)
		self.assertEqual(answer["hotel"]["address_name"], name)
		self.assertEqual(len(WORLD.records["Address"]), 1)

	def test_a_stale_address_name_is_refused(self):
		WORLD.add_address("Hotel Nova", **address())
		WORLD.writes = []
		for stale in ("Some Other-Billing", ["Hotel Nova-Billing"], {"name": "Hotel Nova-Billing"}):
			with self.subTest(stale=stale), self.assertRaises(FRAPPE.ValidationError):
				hotels.save_hotel_address("Hotel Nova", address(), address_name=stale)
		self.assertEqual(WORLD.writes, [])

	def test_an_address_not_linked_to_the_hotel_is_refused(self):
		name = WORLD.add_address("Hotel Nova", **address())
		WORLD.records["Address"][name]["links"] = [{"link_doctype": "Supplier", "link_name": "Someone Else"}]
		with self.assertRaises(FRAPPE.ValidationError):
			hotels.save_hotel_address("Hotel Nova", address(), address_name=name)

	def test_a_hotel_that_is_gone(self):
		for gone in ("No Such Hotel", "", None, ["Hotel Nova"], {"name": "Hotel Nova"}):
			with self.subTest(gone=gone), self.assertRaises(FRAPPE.ValidationError):
				hotels.save_hotel_address(gone, address())


class TestGetHotel(SiteCase):
	def test_with_and_without_an_address(self):
		WORLD.add_supplier("Hotel Nova")
		info = hotels.get_hotel("Hotel Nova")
		self.assertIsNone(info["address"])
		self.assertTrue(info["can_add_address"])
		self.assertFalse(info["can_edit_address"])

		WORLD.add_address("Hotel Nova", **address(phone="702-555-0142"))
		WORLD.trips = [
			("TRIP-1", "Hotel Nova"),
			("TRIP-1", "Hotel Nova"),
			("TRIP-2", "Hotel Nova"),
			("TRIP-3", "Other"),
		]
		info = hotels.get_hotel("Hotel Nova")
		self.assertEqual(info["text"], "3000 Paradise Road, Las Vegas, NV 89109")
		self.assertEqual(info["phone"], "702-555-0142")
		self.assertEqual(info["trips"], 2)  # two trips, though one of them has two rooms there
		self.assertFalse(info["can_add_address"])
		self.assertTrue(info["can_edit_address"])

	def test_missing_and_unreadable(self):
		self.assertTrue(hotels.get_hotel("No Such Hotel")["missing"])
		WORLD.add_supplier("Hotel Nova")
		WORLD.perms.discard(("Supplier", "read"))
		self.assertEqual(
			hotels.get_hotel("Hotel Nova"), {"name": "Hotel Nova", "label": "Hotel Nova", "readable": False}
		)

	def test_buttons_follow_rights(self):
		WORLD.add_supplier("Hotel Nova")
		WORLD.perms.discard(("Supplier", "write"))
		self.assertFalse(hotels.get_hotel("Hotel Nova")["can_add_address"])
		WORLD.add_address("Hotel Nova", **address())
		WORLD.perms.discard(("Address", "write"))
		self.assertFalse(hotels.get_hotel("Hotel Nova")["can_edit_address"])


class TestPermissions(SiteCase):
	"""Refused before anything is written, and never by writing round the permission model."""

	def refused(self, call):
		WORLD.writes = []
		with self.assertRaises(FRAPPE.PermissionError):
			call()
		self.assertEqual(WORLD.writes, [])

	def test_someone_who_cannot_plan_trips(self):
		WORLD.perms.discard(("Travel Trip", "create"))
		WORLD.add_supplier("Hotel Nova")
		self.refused(lambda: hotels.create_hotel("Hotel Vela", address()))
		self.refused(lambda: hotels.save_hotel_address("Hotel Nova", address()))
		self.refused(lambda: hotels.get_hotel("Hotel Nova"))

	def test_a_planner_without_supplier_or_address_rights(self):
		for missing in (("Supplier", "create"), ("Supplier", "write"), ("Address", "create")):
			with self.subTest(missing=missing):
				WORLD.reset(FULL_RIGHTS - {missing})
				self.refused(lambda: hotels.create_hotel("Hotel Vela", address()))
				self.assertEqual(WORLD.records["Supplier"], {})

	def test_adding_an_address_without_rights(self):
		for missing in (("Address", "create"), ("Supplier", "write")):
			with self.subTest(missing=missing):
				WORLD.reset(FULL_RIGHTS - {missing})
				WORLD.add_supplier("Hotel Nova")
				self.refused(lambda: hotels.save_hotel_address("Hotel Nova", address()))

	def test_reading_the_hotel_is_needed_to_touch_it(self):
		WORLD.reset(FULL_RIGHTS - {("Supplier", "read")})
		WORLD.add_supplier("Hotel Nova")
		self.refused(lambda: hotels.save_hotel_address("Hotel Nova", address()))

	def test_correcting_without_address_write(self):
		WORLD.reset(FULL_RIGHTS - {("Address", "write")})
		WORLD.add_supplier("Hotel Nova")
		name = WORLD.add_address("Hotel Nova", **address())
		with self.assertRaises(FRAPPE.PermissionError):
			hotels.save_hotel_address("Hotel Nova", address(city="Henderson"), address_name=name)
		self.assertEqual(WORLD.records["Address"][name]["city"], "Las Vegas")

	def test_every_write_runs_on_the_persons_own_rights(self):
		hotels.create_hotel("Hotel Nova", address())
		WORLD.add_supplier("Hotel Vela")
		hotels.save_hotel_address("Hotel Vela", address(address_line1="1 Vela Way"))
		hotels.save_hotel_address(
			"Hotel Vela", address(address_line1="2 Vela Way"), address_name="Hotel Vela-Billing"
		)
		self.assertTrue(WORLD.writes)
		for action, doctype, _name, kwargs in WORLD.writes:
			if action in ("insert", "save"):
				self.assertNotIn("ignore_permissions", kwargs, (action, doctype))

	def test_no_ignore_permissions_in_the_module(self):
		# The docstring names the flag to say there is none; no call may pass it or set it.
		with open(os.path.join(TRAVEL_DIR, "hotels.py"), encoding="utf-8") as handle:
			code = handle.read()
		self.assertNotRegex(code, r"ignore_permissions\s*=")
		self.assertNotIn("flags.ignore_permissions", code)

	def test_writing_endpoints_are_post_only(self):
		self.assertEqual(hotels.create_hotel._whitelisted, ["POST"])
		self.assertEqual(hotels.save_hotel_address._whitelisted, ["POST"])
		self.assertEqual(hotels.use_hotel_address._whitelisted, ["POST"])
		self.assertEqual(hotels.get_hotel._whitelisted, ["GET"])


class TestSharedAddress(SiteCase):
	"""An Address that also serves a Customer, a Lead or a job site is never edited from a room
	card: the hotel gets one of its own, and the shared one is left exactly as it was."""

	def setUp(self):
		super().setUp()
		WORLD.add_supplier("Hotel Nova")
		self.shared = WORLD.add_address(
			"Hotel Nova",
			also=[("Customer", "Palm Court Events"), ("Project", "PROJ-0001")],
			**address(),
			custom_latitude=36.1365,
			custom_longitude=-115.1525,
			custom_location_source="Google",
			custom_google_place_id="ChIJ-test_place01",
		)
		self.before = json.loads(json.dumps(WORLD.records["Address"][self.shared]))
		WORLD.writes = []

	def test_get_hotel_says_so(self):
		info = hotels.get_hotel("Hotel Nova")
		self.assertTrue(info["shared"])
		self.assertTrue(info["can_edit_address"])
		WORLD.add_supplier("Hotel Vela")
		WORLD.add_address("Hotel Vela", **address(address_line1="1 Vela Way"))
		self.assertFalse(hotels.get_hotel("Hotel Vela")["shared"])

	def test_correction_gives_the_hotel_its_own_address(self):
		answer = hotels.save_hotel_address(
			"Hotel Nova", address(address_line1="3001 Paradise Road"), address_name=self.shared
		)
		self.assertTrue(answer["separated"])
		# Nothing was saved over the shared Address, and nothing about it changed.
		self.assertNotIn(("save", "Address"), [(w[0], w[1]) for w in WORLD.writes])
		self.assertEqual(WORLD.records["Address"][self.shared], self.before)

		mine = self.supplier("Hotel Nova")["supplier_primary_address"]
		self.assertNotEqual(mine, self.shared)
		row = WORLD.records["Address"][mine]
		self.assertEqual(row["links"], [{"link_doctype": "Supplier", "link_name": "Hotel Nova"}])
		self.assertEqual(row["address_line1"], "3001 Paradise Road")
		# Unflagged: flagging it would make Frappe unflag the shared one for the customer too.
		self.assertEqual(row["is_primary_address"], 0)
		# Changed text: no point carried over from the old place.
		self.assertFalse(row.get("custom_latitude"))
		self.assertEqual(answer["hotel"]["address_name"], mine)
		self.assertFalse(answer["hotel"]["shared"])

	def test_unchanged_text_keeps_its_point(self):
		hotels.save_hotel_address("Hotel Nova", address(phone="702-555-0142"), address_name=self.shared)
		row = WORLD.records["Address"][self.supplier("Hotel Nova")["supplier_primary_address"]]
		self.assertEqual((row["custom_latitude"], row["custom_location_source"]), (36.1365, "Google"))
		self.assertEqual(row["phone"], "702-555-0142")

	def test_needs_address_create_not_address_write(self):
		WORLD.perms.discard(("Address", "write"))
		self.assertTrue(hotels.get_hotel("Hotel Nova")["can_edit_address"])
		hotels.save_hotel_address("Hotel Nova", address(city="Henderson"), address_name=self.shared)
		self.assertEqual(WORLD.records["Address"][self.shared], self.before)

	def test_refused_without_address_create(self):
		WORLD.perms.discard(("Address", "create"))
		self.assertFalse(hotels.get_hotel("Hotel Nova")["can_edit_address"])
		with self.assertRaises(FRAPPE.PermissionError):
			hotels.save_hotel_address("Hotel Nova", address(city="Henderson"), address_name=self.shared)
		self.assertEqual(WORLD.writes, [])
		self.assertEqual(WORLD.records["Address"][self.shared], self.before)

	def test_another_supplier_counts_as_sharing(self):
		self.assertTrue(
			hotels.is_shared([("Supplier", "Hotel Nova"), ("Supplier", "Nova Holdings")], "Hotel Nova")
		)
		self.assertFalse(hotels.is_shared([("Supplier", "Hotel Nova")], "Hotel Nova"))


class TestAddressAProjectNames(SiteCase):
	"""A Project names an Address in a Link field of its own (its Primary Address, its Customer /
	Lead Address), takes its site and its Time Kiosk point from it, and is re-geocoded when it
	changes. Such an Address is shared even when its only Dynamic Link is the hotel's."""

	def setUp(self):
		super().setUp()
		WORLD.add_supplier("Hotel Nova")
		self.address = WORLD.add_address("Hotel Nova", **address())
		self.before = json.loads(json.dumps(WORLD.records["Address"][self.address]))

	def project(self, **fields):
		name = f"PROJ-{len(WORLD.records['Project']) + 1:04d}"
		WORLD.records["Project"][name] = dict(name=name, **fields)
		return name

	def test_a_project_link_field_makes_it_shared(self):
		self.project(custom_customer__lead_address=self.address)
		self.assertTrue(hotels.get_hotel("Hotel Nova")["shared"])
		WORLD.writes = []
		answer = hotels.save_hotel_address("Hotel Nova", address(city="Henderson"), address_name=self.address)
		self.assertTrue(answer["separated"])
		self.assertNotIn(("save", "Address"), [(w[0], w[1]) for w in WORLD.writes])
		self.assertEqual(WORLD.records["Address"][self.address], self.before)
		self.assertNotEqual(self.supplier("Hotel Nova")["supplier_primary_address"], self.address)

	def test_the_fields_come_from_the_meta(self):
		# A Custom Field added later counts with no change to the module.
		WORLD.meta_fields["Project"].append(_field("custom_kiosk_address", "Link", "Address"))
		self.project(custom_kiosk_address=self.address)
		self.assertEqual(
			hotels.address_link_fields("Project"),
			["primary_address", "custom_customer__lead_address", "custom_kiosk_address"],
		)
		self.assertTrue(hotels.get_hotel("Hotel Nova")["shared"])

	def test_other_fields_holding_the_same_text_do_not_count(self):
		self.project(customer=self.address, custom_project_address=self.address)
		self.assertFalse(hotels.get_hotel("Hotel Nova")["shared"])
		hotels.save_hotel_address("Hotel Nova", address(city="Henderson"), address_name=self.address)
		self.assertEqual(WORLD.records["Address"][self.address]["city"], "Henderson")  # edited in place

	def test_a_project_naming_another_address_does_not_count(self):
		self.project(primary_address="Somewhere Else-Billing")
		self.assertFalse(hotels.get_hotel("Hotel Nova")["shared"])

	def test_an_unreadable_meta_is_no_fields(self):
		original = FRAPPE.get_meta

		def broken(doctype):
			raise RuntimeError("no meta")

		FRAPPE.get_meta = broken
		try:
			self.assertEqual(hotels.address_link_fields("Project"), [])
		finally:
			FRAPPE.get_meta = original


class TestAddressesOnFile(SiteCase):
	"""A hotel whose Address is linked but never named as its primary address."""

	def setUp(self):
		super().setUp()
		WORLD.add_supplier("Hotel Nova")
		self.on_file = WORLD.add_address("Hotel Nova", primary=False, **address())
		WORLD.writes = []

	def test_get_hotel_offers_it(self):
		info = hotels.get_hotel("Hotel Nova")
		self.assertIsNone(info["address"])
		self.assertEqual(
			info["linked_addresses"],
			[{"name": self.on_file, "text": "3000 Paradise Road, Las Vegas, NV 89109"}],
		)
		self.assertTrue(info["can_use_address"])

	def test_a_disabled_one_is_not_offered(self):
		WORLD.records["Address"][self.on_file]["disabled"] = 1
		self.assertEqual(hotels.get_hotel("Hotel Nova")["linked_addresses"], [])

	def test_use_it(self):
		answer = hotels.use_hotel_address("Hotel Nova", self.on_file)
		self.assertEqual(self.supplier("Hotel Nova")["supplier_primary_address"], self.on_file)
		self.assertEqual([(w[0], w[1]) for w in WORLD.writes], [("db_set", "Supplier")])
		self.assertEqual(answer["hotel"]["address_name"], self.on_file)
		self.assertEqual(len(WORLD.records["Address"]), 1)

	def test_use_refuses_an_address_not_the_hotels(self):
		WORLD.add_supplier("Hotel Vela")
		other = WORLD.add_address("Hotel Vela", primary=False, **address(address_line1="1 Vela Way"))
		for bad in (other, "No Such-Billing", ["x"], None):
			with self.subTest(bad=bad), self.assertRaises(FRAPPE.ValidationError):
				hotels.use_hotel_address("Hotel Nova", bad)
		self.assertEqual(WORLD.writes, [])

	def test_use_refuses_when_it_already_has_one(self):
		WORLD.records["Supplier"]["Hotel Nova"]["supplier_primary_address"] = self.on_file
		with self.assertRaises(FRAPPE.ValidationError):
			hotels.use_hotel_address("Hotel Nova", self.on_file)

	def test_use_needs_supplier_write(self):
		WORLD.perms.discard(("Supplier", "write"))
		self.assertFalse(hotels.get_hotel("Hotel Nova")["can_use_address"])
		with self.assertRaises(FRAPPE.PermissionError):
			hotels.use_hotel_address("Hotel Nova", self.on_file)
		self.assertIsNone(self.supplier("Hotel Nova")["supplier_primary_address"])

	def test_adding_the_same_place_uses_the_one_on_file(self):
		answer = hotels.save_hotel_address("Hotel Nova", address(address_line1="3000 PARADISE RD"))
		self.assertTrue(answer["adopted"])
		self.assertEqual(self.supplier("Hotel Nova")["supplier_primary_address"], self.on_file)
		self.assertEqual(len(WORLD.records["Address"]), 1)

	def test_adding_a_different_place_makes_a_new_one(self):
		answer = hotels.save_hotel_address("Hotel Nova", address(address_line1="1 Vela Way"))
		self.assertNotIn("adopted", answer)
		mine = self.supplier("Hotel Nova")["supplier_primary_address"]
		self.assertNotEqual(mine, self.on_file)
		self.assertEqual(WORLD.records["Address"][mine]["is_primary_address"], 1)

	def test_a_new_one_is_unflagged_when_a_flagged_one_is_shared(self):
		WORLD.records["Address"][self.on_file]["is_primary_address"] = 1
		WORLD.records["Address"][self.on_file]["links"].append(
			{"link_doctype": "Customer", "link_name": "Palm Court"}
		)
		hotels.save_hotel_address("Hotel Nova", address(address_line1="1 Vela Way"))
		mine = self.supplier("Hotel Nova")["supplier_primary_address"]
		self.assertEqual(WORLD.records["Address"][mine]["is_primary_address"], 0)


class TestSameAddressInABigCity(SiteCase):
	def test_no_cap_and_narrowed_by_house_number(self):
		for i in range(1500):
			WORLD.records["Address"][f"Cust-{i}"] = {
				"name": f"Cust-{i}",
				"address_line1": f"{4000 + i} Flamingo Road",
				"city": "Las Vegas",
				"pincode": "89109",
				"links": [{"link_doctype": "Customer", "link_name": f"C{i}"}],
			}
		WORLD.add_supplier("Palm Court Partners")
		WORLD.add_address("Palm Court Partners", **address(address_line1="3000 Paradise Rd."))
		WORLD.reads = []
		self.assertEqual(
			hotels._suppliers_at(hotels.clean_address(address(), "United States")), ["Palm Court Partners"]
		)
		city_reads = [r for r in WORLD.reads if r[0] == "Address" and "city" in r[1]]
		self.assertEqual(len(city_reads), 1)
		self.assertEqual(city_reads[0][1]["address_line1"], ["like", "3000%"])
		self.assertEqual(city_reads[0][2], 0)  # uncapped
		self.assertTrue(all(r[2] in (0, None) for r in WORLD.reads if r[0] == "Address"))


class TestMessagesAreEscaped(SiteCase):
	def test_country_name_is_escaped(self):
		with self.assertRaises(FRAPPE.ValidationError) as caught:
			hotels.create_hotel("Hotel Nova", address(country="<img src=x onerror=alert(1)>"))
		self.assertNotIn("<img", str(caught.exception))
		self.assertIn("&lt;img", str(caught.exception))

	def test_country_message_says_what_to_do(self):
		with self.assertRaises(FRAPPE.ValidationError) as caught:
			hotels.create_hotel("Hotel Nova", address(country="Türkiye"))
		self.assertIn("Türkiye", str(caught.exception))
		self.assertIn("Country box", str(caught.exception))


# --------------------------------------------------------------------------- the page


class TestThePage(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		with open(os.path.join(PAGE_DIR, "plan_a_trip.js"), encoding="utf-8") as handle:
			cls.js = handle.read()
		with open(os.path.join(PAGE_DIR, "plan_a_trip.css"), encoding="utf-8") as handle:
			cls.css = handle.read()

	def test_methods_the_page_calls_exist(self):
		self.assertIn('const TP_HOTELS = "erpnext_enhancements.travel_management.hotels.";', self.js)
		called = set(re.findall(r"\$\{TP_HOTELS\}(\w+)", self.js))
		called |= set(re.findall(r'"(create_hotel|save_hotel_address|get_hotel|use_hotel_address)"', self.js))
		self.assertEqual(called, {"get_hotel", "create_hotel", "save_hotel_address", "use_hotel_address"})
		for method in called:
			self.assertTrue(getattr(getattr(hotels, method), "_whitelisted", None), method)
		# get_hotel answers GET only, and frappe.call sends POST unless told otherwise: a POST
		# would be refused, silently, and the card would offer nothing under any hotel.
		get_call = re.search(r"\.call\(\{[^}]*\$\{TP_HOTELS\}get_hotel`[^}]*\}", self.js)
		self.assertTrue(get_call)
		self.assertIn('type: "GET"', get_call.group(0))

	def test_every_new_class_is_styled(self):
		used = set(re.findall(r"\btp-hotel[\w-]*", self.js))
		self.assertTrue(used)
		for cls in used:
			with self.subTest(cls=cls):
				self.assertRegex(self.css, r"\." + re.escape(cls) + r"(?![\w-])")

	def test_the_correction_warns_about_other_trips(self):
		self.assertIn("This changes the hotel's own address", self.js)
		# One trip, several, none, and an address shared with another record each say their own.
		self.assertIn("on all {0} trips with a room at this hotel", self.js)
		self.assertIn("on the one trip with a room at this hotel", self.js)
		self.assertIn("every trip that books a room here", self.js)
		self.assertIn("This address is also used by another record", self.js)

	def test_a_pick_with_no_street_keeps_no_point(self):
		self.assertRegex(self.js, r"form\.pick =\s*fill\.address_line1 && tp_usable_point\(")

	def test_alerts_escape_the_hotel_name(self):
		for block in re.findall(r"frappe\.show_alert\(\{.*?\}\);", self.js, re.S):
			if "hotel" in block or "info.label" in block:
				self.assertNotRegex(block, r"\[(?:hotel|info)\.label")
		self.assertIn("const label = tp_esc(hotel.label || hotel.name);", self.js)
		self.assertIn("[tp_esc(info.label || info.name)]", self.js)

	def test_the_buttons_ask_for_the_same_rights_as_the_server(self):
		start = self.js.index("can_add_hotels() {")
		body = self.js[start : self.js.index("}", self.js.index("return", start))]
		for right in ('can_create("Supplier")', 'can_write("Supplier")', 'can_create("Address")'):
			self.assertIn(right, body)


if __name__ == "__main__":
	unittest.main()
