"""Hotels on Plan a Trip: a new hotel, or a hotel's address, made right on the room card.

A room's hotel is a **Supplier** (Trip Accommodation ``hotel_lodging``), and the address every
travel surface prints under it (the room card, the itinerary, the trip map, the contacts card,
the Trip Sheet and the trip emails) is that Supplier's **primary Address**: Trip Accommodation's
``address`` is ``fetch_from: hotel_lodging.supplier_primary_address``, refreshed on every save of
the trip, and ``api.travel._hotel_detail`` falls back to the same Address when a room has none.
So a hotel that is not in the system, or is in it with no address, used to mean leaving the page
for the Supplier form and then the Address form, and on 2026-12-15 not one hotel on production
had an address (all 4 used on trips, and the 15 hotel vendors QuickBooks brought over).

The operations manager, 2026-12-15: make the hotel, and its address, from the room card, with the
app's Google address autocomplete. Four endpoints do it:

* :func:`create_hotel` makes the Supplier and its Address, links them, and makes the Address the
  Supplier's primary address. It checks for the hotel first (:func:`find_matches`).
* :func:`save_hotel_address` gives an existing hotel its first address, or corrects the one it
  has. A correction edits that Address in place, so every trip whose room holds it changes with
  it; the page says so before the person saves. An Address that also serves anyone else (a
  Customer, a Lead, a Project's site) is never edited from here: the hotel gets one of its own and
  the shared one is left alone. A first address at the same place as one the hotel already has on
  file uses that one rather than making a second.
* :func:`use_hotel_address` makes an Address the hotel already has on file, linked but never named
  as its primary address, the primary one: the card offers those before a new one is typed.
* :func:`get_hotel` is what the room card shows under a hotel, and what it may offer there.

What this module is careful about
---------------------------------
* **It runs on the person's own permissions, and grants none.** Every insert and save goes
  through the normal permission checks, with no ``ignore_permissions`` anywhere. On production
  (2026-12-15) the staff who book travel already create Suppliers and Addresses through their
  purchasing and accounts roles (Supplier create comes from Manufacturing Manager and Purchase
  Master Manager; Address create from Accounts, Purchase, Sales and Maintenance User), which is
  how the four hotels on trips were made. Someone without those rights is told who can add the
  hotel; the page hides the buttons from them to begin with (``frappe.model.can_create``). The
  explicit checks at the top of each endpoint are for a clear message and for the one write that
  is not a document save (next point); they are not the gate.
* **The primary-address link is written the way ERPNext writes it.** ``Supplier.supplier_primary_
  address`` must name an Address already linked to the Supplier (ERPNext's
  ``validate_primary_contact_and_address``), so the order is Supplier, then Address with its
  Dynamic Link, then the link. ERPNext's own ``Supplier.create_primary_address`` sets it with
  ``db_set``, and so does :func:`_set_primary_address`, after checking write permission on the
  Supplier itself: a full ``save()`` of a vendor QuickBooks imported would re-run every
  validation on it, and an old record that no longer passes one would refuse the address for a
  reason that has nothing to do with it. ``primary_address`` (the read-only display text) is set
  in the same write, as the Supplier ``validate`` hook would have (``Address.custom_full_address``).
* **Only one shape of record is ever made.** Supplier: ``supplier_name`` as given,
  ``supplier_type`` "Company", ``supplier_group`` :data:`HOTEL_SUPPLIER_GROUP` (seeded by
  ``patches/seed_lodging_supplier_group``; left blank if a site lacks it, as every hotel on
  production is today), ``country`` the address's. Address: ``address_title`` the hotel's name
  alone and ``address_type`` "Billing", which is how 199 of production's 227 Supplier Addresses
  read and what the party-naming rules ask (``party_naming_rules``: Frappe appends the type to
  the record's name itself, "Hilton Las Vegas-Billing"), ``is_primary_address`` 1, one Dynamic
  Link to the Supplier. Only the fields in :data:`ADDRESS_FIELDS` reach it from the request.
* **Duplicates are offered before anything is made** (:func:`find_matches`): a Supplier whose name
  is the same (any case and spacing), or alike (the same words once "Hotel", "Inn", "The" and the
  like are set aside, one name's words inside the other's, or a near-miss spelling), or one whose
  Address is the same place (Google's place id, or the same street in the same city). A name that
  is the same is refused outright, because Suppliers are named by their name (Buying Settings
  ``supp_master_name`` "Supplier Name") and a second one cannot exist; a similar one is a
  question the person answers ("No, it's a different hotel"). The search is over every Supplier
  the person can read, not only the hotel group: all 19 hotels on production have no group.
* **QuickBooks.** Nothing in this app pushes a Supplier to QuickBooks (``quickbooks_online/core/
  writeback.py`` is the only write path, and it writes Bills and Payments for Document Intake
  only). A Vendor a later QuickBooks pull brings in with exactly this ``supplier_name`` is linked
  to this Supplier, not duplicated (``mapping._match_supplier``); a differently spelled one
  becomes a second Supplier, which Record Matching then offers to link. So the hotel's real name,
  the one on its bills, is worth typing: the address box's suggestion fills it in.
* **The point and the place id follow the Address form's rules** (``project_enhancements/doctype/
  address/address.js``): a point and place id are stored only from a Google pick the page says
  the text still matches, and source "Google"; a corrected address drops the old ones unless the
  point was typed by hand (``custom_location_source`` "Manual"), which exists because the text
  cannot find the place. ``validate_coordinates`` still checks every pair on save.
* **No Maps key, or no Places API on it**: the page's address box is a plain text box then, and
  the street, city, state, ZIP and country are boxes of their own either way, so an address can
  always be typed by hand. Nothing here needs Google.

The pure rules (:func:`clean_name`, :func:`clean_address`, :func:`names_alike`,
:func:`same_place`, :func:`point_fields`) need no site, so ``tests/test_travel_hotels.py`` runs
them, and the endpoints against a ``frappe`` stub, without a bench.
"""

import re
import unicodedata
from difflib import SequenceMatcher
from html import escape

import frappe
from frappe import _
from frappe.utils import cint

#: The Supplier Group a hotel made here is filed under, when the site has it
#: (``patches/seed_lodging_supplier_group``). Production had no hotel group on 2026-12-15.
HOTEL_SUPPLIER_GROUP = "Lodging"

#: How a hotel's Address is typed: production's Supplier Addresses are "Billing" (224 of 227).
HOTEL_ADDRESS_TYPE = "Billing"

#: The Address fields a request may fill. Nothing else from the request reaches the record.
ADDRESS_FIELDS = ("address_line1", "address_line2", "city", "state", "pincode", "country", "phone")

#: Read back for the room card (``get_hotel``) and for a match's one-line address.
ADDRESS_READ_FIELDS = ("name", *ADDRESS_FIELDS)

#: Doctypes that name an Address in a Link field of their own, outside its Dynamic Links: an
#: Address one of them names is shared (:func:`_address_links`). Their fields come from the meta.
ADDRESS_REFERRERS = ("Project",)

#: Where an Address was placed on the map: Custom Fields, read only where the site has them.
POINT_FIELDS = ("custom_latitude", "custom_longitude", "custom_location_source", "custom_google_place_id")

#: Frappe's default length for a Data field, which every field above is.
MAX_LENGTH = 140

#: The longest hotel name taken. The name is also the Address's title, and Frappe names the
#: Address "<title>-Billing", with "-1", "-2" on a collision, in a 140-character column: 120 leaves
#: room for both.
NAME_MAX = 120

#: How many possible duplicates the page is shown at most.
MAX_MATCHES = 6

LABELS = {
	"hotel_name": "Hotel name",
	"address_line1": "Street address",
	"address_line2": "Address line 2",
	"city": "City",
	"state": "State",
	"pincode": "ZIP code",
	"country": "Country",
	"phone": "Phone",
}

#: Words that say what kind of place it is rather than which place: set aside when two names are
#: compared, so "Hyatt" and "Hyatt Hotel", or "The Guild" and "Guild Hotel", are alike.
GENERIC_WORDS = frozenset(
	{
		"the",
		"a",
		"an",
		"and",
		"of",
		"at",
		"by",
		"in",
		"on",
		"hotel",
		"hotels",
		"inn",
		"suite",
		"suites",
		"resort",
		"motel",
		"lodge",
		"lodging",
	}
)

#: Street words written one way, so "3000 Paradise Road" and "3000 Paradise Rd" are one street.
STREET_WORDS = {
	"street": "st",
	"avenue": "ave",
	"av": "ave",
	"boulevard": "blvd",
	"road": "rd",
	"drive": "dr",
	"lane": "ln",
	"parkway": "pkwy",
	"highway": "hwy",
	"court": "ct",
	"place": "pl",
	"circle": "cir",
	"terrace": "ter",
	"square": "sq",
	"freeway": "fwy",
	"expressway": "expy",
	"suite": "ste",
	"north": "n",
	"south": "s",
	"east": "e",
	"west": "w",
	"northeast": "ne",
	"northwest": "nw",
	"southeast": "se",
	"southwest": "sw",
}

#: Two names this alike, letter for letter once the generic words are gone, are a near miss
#: ("Hiltn Las Vegas"). Only for names of at least :data:`SPELLING_MIN` letters.
SPELLING_RATIO = 0.9
SPELLING_MIN = 6

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PLACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


# --------------------------------------------------------------------------- pure rules


def _text(value):
	"""One line of text: NFC, control characters out, runs of spaces as one, ends trimmed."""
	text = unicodedata.normalize("NFC", str(value if value is not None else ""))
	text = _CONTROL.sub(" ", text)
	return re.sub(r"\s+", " ", text).strip()


def _label(field):
	return _(LABELS.get(field, field))


def _short_enough(field, value, limit=MAX_LENGTH):
	if len(value) > limit:
		frappe.throw(_("{0} is too long: keep it under {1} characters.").format(_label(field), limit))
	return value


def clean_name(value):
	"""The hotel's name as it will be stored (and be the Supplier's record name), or a refusal.

	Suppliers are named by their name on this site, so the name is the record's name: it cannot
	hold ``<`` or ``>`` (frappe refuses them in a name) and must say something."""
	name = _text(value)
	if not name:
		frappe.throw(_("Give the hotel's name."))
	if len(name) < 2:
		frappe.throw(_("The hotel's name is too short."))
	if "<" in name or ">" in name:
		frappe.throw(_("A hotel's name can't contain < or >."))
	return _short_enough("hotel_name", name, NAME_MAX)


def usable_point(lat, lng):
	"""``(lat, lng)`` when both are finite, non-zero and in range, else ``None``.

	The same rule as ``address_autocomplete.usable_point``: 0 is how a blank Float reads, so a
	zero is "no point", never the Gulf of Guinea."""
	try:
		lat = float(lat)
		lng = float(lng)
	except (TypeError, ValueError):
		return None
	if lat != lat or lng != lng or not lat or not lng:  # NaN, or a blank read as 0
		return None
	if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lng <= 180.0):
		return None
	return (lat, lng)


def phone_looks_right(phone):
	"""At least 7 digits, and no letters but an extension's ("ext 12", "x12"): a front desk
	number, typed any way, but not a word in the wrong box."""
	text = re.sub(r"(?<![A-Za-z])(?:extension|ext|x)\.?\s*(?=\d)", " ", _text(phone), flags=re.I)
	return not re.search(r"[A-Za-z]", text) and len(re.sub(r"\D", "", text)) >= 7


def clean_address(raw, home_country=None):
	"""The address a request sent, made safe to store, or a refusal.

	``raw`` is a dict (or its JSON). Only :data:`ADDRESS_FIELDS` are read; anything else in it is
	ignored. Returns those fields as trimmed text (street and city required, the country the home
	country when none was given), plus ``point`` (``(lat, lng)`` or ``None``) and ``place_id``,
	which the page sends only for a Google pick the text still matches. A place id without a
	usable point is dropped with it: the two describe one pick."""
	if isinstance(raw, str):
		raw = frappe.parse_json(raw) if raw.strip() else {}
	if not isinstance(raw, dict):
		frappe.throw(_("The address did not arrive. Reload the page and try again."))

	values = {field: _short_enough(field, _text(raw.get(field))) for field in ADDRESS_FIELDS}
	if not values["address_line1"]:
		frappe.throw(_("Give the hotel's street address."))
	if not values["city"]:
		frappe.throw(_("Give the hotel's city."))
	if not values["country"]:
		values["country"] = _text(home_country) or "United States"
	if values["phone"] and not phone_looks_right(values["phone"]):
		frappe.throw(_("The phone number doesn't look right. Leave it blank if you don't have it."))

	point = usable_point(raw.get("latitude"), raw.get("longitude"))
	place_id = _text(raw.get("place_id"))
	if not point or not _PLACE_ID.match(place_id or ""):
		place_id = ""
	values["point"] = point
	values["place_id"] = place_id
	return values


def point_fields(values, current=None):
	"""The location fields an Address takes from ``values`` (:func:`clean_address`'s answer).

	``current``: the Address as stored, for a correction; ``None`` for a new one. The Address
	form's rules: a pick stores its point and place id with source "Google"; otherwise a new
	Address has none, and a corrected one keeps a hand-typed point ("Manual") but loses a Google
	one, and its place id, once the text has changed — a point that outlives the address it was
	picked for sends every map to the old place with nothing on screen looking wrong."""
	point = values.get("point")
	if point:
		return {
			"custom_latitude": point[0],
			"custom_longitude": point[1],
			"custom_location_source": "Google",
			"custom_google_place_id": values.get("place_id") or "",
		}
	if current is None:
		return {}
	changed = any(
		_text(current.get(field)).casefold() != _text(values.get(field)).casefold()
		for field in ("address_line1", "address_line2", "city", "state", "pincode", "country")
	)
	if not changed:
		return {}
	fields = {"custom_google_place_id": ""}
	if (current.get("custom_location_source") or "") != "Manual":
		fields.update({"custom_latitude": 0, "custom_longitude": 0, "custom_location_source": ""})
	return fields


def _fold(value):
	"""Lower case, accents off, anything not a letter or digit a space."""
	text = unicodedata.normalize("NFKD", _text(value)).casefold()
	text = "".join(ch for ch in text if not unicodedata.combining(ch))
	return re.sub(r"[^0-9a-z]+", " ", text).strip()


def exact_key(name):
	"""A name as the database compares record names: case, accents and spacing aside. Two names
	with one key cannot both be Suppliers."""
	text = unicodedata.normalize("NFKD", _text(name)).casefold()
	return "".join(ch for ch in text if not unicodedata.combining(ch))


def name_words(name):
	"""The words that say which place a name is: :data:`GENERIC_WORDS` set aside."""
	return [word for word in _fold(name).split() if word not in GENERIC_WORDS]


def names_alike(a, b):
	"""``"same name"``, ``"similar name"`` or ``None`` for two hotel names.

	Same: one record name (:func:`exact_key`). Similar: once punctuation and the generic words are
	set aside, the same words; or every word of one inside the other, when that is at least two
	words ("Homewood Carmel" inside "Homewood Suites by Hilton Indianapolis Carmel", but not "Days"
	inside every "Days Inn by Wyndham" in the country); or a near-miss spelling of the same name.
	A name that is nothing but generic words ("Hotel") is only ever the same as itself."""
	if not _text(a) or not _text(b):
		return None
	if exact_key(a) == exact_key(b):
		return "same name"
	words_a, words_b = name_words(a), name_words(b)
	if not words_a or not words_b:
		return None
	set_a, set_b = set(words_a), set(words_b)
	if set_a == set_b:
		return "similar name"
	small, large = (set_a, set_b) if len(set_a) <= len(set_b) else (set_b, set_a)
	if len(small) >= 2 and small <= large:
		return "similar name"
	joined_a, joined_b = " ".join(words_a), " ".join(words_b)
	if min(len(joined_a), len(joined_b)) >= SPELLING_MIN:
		if SequenceMatcher(None, joined_a, joined_b).ratio() >= SPELLING_RATIO:
			return "similar name"
	return None


def street_key(line):
	"""A street line written one way: case and punctuation aside, "Road" as "Rd"."""
	return " ".join(STREET_WORDS.get(word, word) for word in _fold(line).split())


def same_place(a, b):
	"""Whether two addresses (dicts of Address fields) are the same place.

	The same Google place id; or the same street (:func:`street_key`) in the same city, unless
	both have a ZIP and the ZIPs differ."""
	place_a = _text(a.get("custom_google_place_id") or a.get("place_id"))
	place_b = _text(b.get("custom_google_place_id") or b.get("place_id"))
	if place_a and place_a == place_b:
		return True
	street_a, street_b = street_key(a.get("address_line1")), street_key(b.get("address_line1"))
	if not street_a or street_a != street_b:
		return False
	city_a, city_b = _fold(a.get("city")), _fold(b.get("city"))
	if not city_a or city_a != city_b:
		return False
	zip_a, zip_b = _text(a.get("pincode"))[:5], _text(b.get("pincode"))[:5]
	return not (zip_a and zip_b and zip_a != zip_b)


def rank_matches(matches):
	"""Same name first, then the same address, then a similar name; one entry per Supplier."""
	order = {"same name": 0, "same address": 1, "similar name": 2}
	best = {}
	for match in matches:
		known = best.get(match["name"])
		if known is None or order[match["why"]] < order[known["why"]]:
			best[match["name"]] = match
	return sorted(best.values(), key=lambda m: (order[m["why"]], m["label"].casefold()))[:MAX_MATCHES]


# --------------------------------------------------------------------------- site helpers


def _can(doctype, ptype, doc=None):
	try:
		return bool(frappe.has_permission(doctype, ptype, doc=doc))
	except Exception:
		return False


def _require_planner():
	"""Only someone who can plan a trip reaches these: the same test as Plan a Trip's own
	(``planner.get_plan``). The documents' own permissions are checked on top of it."""
	if not _can("Travel Trip", "create"):
		frappe.throw(_("You are not allowed to plan trips."), frappe.PermissionError)


def _require_hotel_rights():
	"""Create on Supplier and Address, and write on Supplier for the primary-address link: asked
	up front, so nobody gets as far as a hotel with no address. On production every role that
	creates a Supplier also writes one."""
	if not (_can("Supplier", "create") and _can("Supplier", "write") and _can("Address", "create")):
		frappe.throw(
			_(
				"Adding a hotel needs permission to create suppliers and addresses, which your account"
				" doesn't have. Ask someone in purchasing or accounts to add it, then pick it here."
			),
			frappe.PermissionError,
		)


def _home_country():
	"""This company's country (``api.travel._home_country``), or ``None``. Imported late, as
	``planner`` imports from ``api.travel``: that module needs far more of frappe."""
	try:
		from erpnext_enhancements.api.travel import _home_country as home
	except Exception:
		return None
	try:
		return home()
	except Exception:
		return None


def _one_line(row):
	"""An Address row as the travel surfaces print it (``views.one_line_address``)."""
	if not row:
		return ""
	from erpnext_enhancements.travel_management.views import one_line_address

	return (
		one_line_address(
			row.get("address_line1"),
			row.get("address_line2"),
			row.get("city"),
			row.get("state"),
			row.get("pincode"),
			row.get("country"),
			home_country=_home_country() if row.get("country") else None,
		)
		or ""
	)


def _address_has(field):
	"""Whether this site's Address has ``field``: the point fields are Custom Fields, and a
	value for a column that is not there is a SQL error, not a no-op."""
	try:
		return bool(frappe.get_meta("Address").has_field(field))
	except Exception:
		return False


def _supplier(value):
	"""The Supplier ``value`` names, as ``{name, supplier_name, supplier_primary_address,
	disabled}``, or ``None``. Text only: a dict or a list in a name is read as filters."""
	if not isinstance(value, str) or not value.strip():
		return None
	return frappe.db.get_value(
		"Supplier",
		value.strip(),
		["name", "supplier_name", "supplier_primary_address", "disabled"],
		as_dict=True,
	)


def _primary_address(supplier_row):
	"""The Supplier's primary Address row (:data:`ADDRESS_READ_FIELDS`, plus whichever of
	:data:`POINT_FIELDS` the site has), or ``None`` when it has none, or names one that no longer
	exists."""
	address_name = (supplier_row or {}).get("supplier_primary_address")
	if not address_name:
		return None
	fields = list(ADDRESS_READ_FIELDS) + [field for field in POINT_FIELDS if _address_has(field)]
	return frappe.db.get_value("Address", address_name, fields, as_dict=True)


def address_link_fields(doctype):
	"""The fields of ``doctype`` that are a Link to Address, read from its meta, so a Custom Field
	added later counts without a change here. ``[]`` when the meta cannot be read."""
	try:
		fields = frappe.get_meta(doctype).fields
	except Exception:
		return []
	return [df.fieldname for df in fields if df.fieldtype == "Link" and df.options == "Address"]


def _address_links(address_names):
	"""``{address: [(doctype, name), ...]}``: every record each Address serves.

	Its Dynamic Links (the parties it belongs to), and every record of :data:`ADDRESS_REFERRERS`
	that names it in a Link field: a Project's Primary Address, its Customer / Lead Address, its
	billing address. A Project takes its site, and its Time Kiosk point, from those, and
	``workforce.sites.on_address_update`` re-geocodes it when the Address changes, so an Address a
	Project names is someone else's as much as one a Customer is linked to."""
	links = {name: [] for name in address_names}
	if not links:
		return links
	for link in frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "parent": ["in", list(links)]},
		fields=["parent", "link_doctype", "link_name"],
	):
		links.setdefault(link.parent, []).append((link.link_doctype, link.link_name))
	for doctype in ADDRESS_REFERRERS:
		for field in address_link_fields(doctype):
			for row in frappe.get_all(
				doctype, filters={field: ["in", list(links)]}, fields=["name", field], limit_page_length=0
			):
				if (doctype, row.name) not in links.setdefault(row.get(field), []):
					links[row.get(field)].append((doctype, row.name))
	return links


def is_shared(links, supplier):
	"""Whether an Address with these links (:func:`_address_links`) serves anyone but this hotel:
	a Customer, a Lead, a Project, another Supplier. Such an Address is never edited from a room
	card, which can speak only for the hotel."""
	return any(tuple(link) != ("Supplier", supplier) for link in links)


def _linked_addresses(supplier):
	"""The enabled Addresses linked to the Supplier, each row with its ``links``: the addresses it
	has on file whether or not one is its primary address. QuickBooks and hand entry both make
	Suppliers whose Address is linked but never named in ``supplier_primary_address``."""
	names = list(
		dict.fromkeys(
			link.parent
			for link in frappe.get_all(
				"Dynamic Link",
				filters={"parenttype": "Address", "link_doctype": "Supplier", "link_name": supplier},
				fields=["parent"],
			)
		)
	)
	if not names:
		return []
	fields = [*ADDRESS_READ_FIELDS, "disabled", "is_primary_address"]
	fields += [field for field in POINT_FIELDS if _address_has(field)]
	rows = frappe.get_all("Address", filters={"name": ["in", names]}, fields=fields, limit_page_length=0)
	links = _address_links([row.name for row in rows])
	found = []
	for row in rows:
		if cint(row.get("disabled")):
			continue
		row["links"] = links.get(row.name, [])
		found.append(row)
	return sorted(found, key=lambda row: row.name)


def _primary_flag_ok(linked, supplier):
	"""Whether a new Address for this hotel may be flagged ``is_primary_address``.

	Frappe's ``Address.validate_preferred_address`` clears the flag, by ``db.set_value``, on every
	Address flagged primary for any party the new one is linked to. When one of the hotel's
	flagged Addresses also serves someone else, that would unflag it for them too, so the new one
	goes unflagged: ``supplier_primary_address`` is what every travel surface reads either way."""
	return not any(
		cint(row.get("is_primary_address")) and is_shared(row["links"], supplier) for row in linked
	)


def _trip_count(supplier):
	"""How many saved trips have a room at this hotel. A count, no names: the page says it before
	a correction ("this changes it on 3 trips"). Every trip counts: a Travel Trip has no cancelled
	state (Planning, Booked, In Progress, Completed, Closed), and a past trip prints its rooms'
	addresses too."""
	rows = frappe.db.sql(
		"""select count(distinct parent) from `tabTrip Accommodation`
		where parenttype = 'Travel Trip' and hotel_lodging = %s""",
		(supplier,),
	)
	return cint(rows[0][0]) if rows else 0


def hotel_info(supplier):
	"""What the room card shows under a hotel, and what it may do there (:func:`get_hotel`)."""
	row = _supplier(supplier)
	if not row:
		return {"name": supplier, "missing": True}
	if not _can("Supplier", "read", row.name):
		return {"name": row.name, "label": row.name, "readable": False}
	address = _primary_address(row)
	shared = bool(address and is_shared(_address_links([address.name]).get(address.name, []), row.name))
	linked = [] if address else _linked_addresses(row.name)
	write_supplier = _can("Supplier", "write", row.name)
	create_address = _can("Address", "create")
	return {
		"name": row.name,
		"label": row.supplier_name or row.name,
		"disabled": cint(row.disabled),
		"address_name": address.name if address else None,
		"address": {field: address.get(field) or "" for field in ADDRESS_FIELDS} if address else None,
		"text": _one_line(address),
		"phone": (address.get("phone") or "") if address else "",
		"trips": _trip_count(row.name),
		"shared": shared,
		"linked_addresses": [{"name": r.name, "text": _one_line(r)} for r in linked[:MAX_MATCHES]],
		"can_add_address": bool(not address and create_address and write_supplier),
		"can_use_address": bool(linked and write_supplier),
		# A shared address is corrected by giving the hotel one of its own (save_hotel_address).
		"can_edit_address": bool(
			address
			and ((create_address and write_supplier) if shared else _can("Address", "write", address.name))
		),
	}


def find_matches(hotel_name, address=None):
	"""Suppliers the hotel may already be: ``[{name, label, why, exact, disabled, address,
	has_address}]``, at most :data:`MAX_MATCHES`, ranked by :func:`rank_matches`.

	Over every Supplier the person can read (``get_list``), not only the hotel group: no hotel
	on production had a group on 2026-12-15. A disabled Supplier is named only when its name is
	the same, since that name is taken whatever its state; as a "maybe" it would only invite
	picking a supplier somebody switched off."""
	suppliers = frappe.get_list(
		"Supplier",
		fields=["name", "supplier_name", "disabled", "supplier_primary_address"],
		limit_page_length=0,
	)
	readable = {row.name: row for row in suppliers}
	found = []
	for row in suppliers:
		why = names_alike(hotel_name, row.supplier_name or row.name) or (
			names_alike(hotel_name, row.name) if row.name != row.supplier_name else None
		)
		if not why or (cint(row.disabled) and why != "same name"):
			continue
		found.append(_match(row, why))

	if address:
		for supplier_name in _suppliers_at(address):
			row = readable.get(supplier_name)
			if row and not cint(row.disabled):
				found.append(_match(row, "same address"))

	matches = rank_matches(found)
	_fill_match_addresses(matches, readable)
	return matches


def _match(row, why):
	return {
		"name": row.name,
		"label": row.supplier_name or row.name,
		"why": why,
		"exact": why == "same name",
		"disabled": cint(row.disabled),
	}


def _suppliers_at(address):
	"""Names of Suppliers with an Address at the same place (:func:`same_place`).

	Two reads, neither capped, so a match cannot fall off the end of a list in a big city: the
	Addresses with this Google place id, and the ones in this city whose street starts with the
	same house number. The street itself is compared here, not in SQL, where "Road" and "Rd" are
	two streets; with no house number to go on, every Address in the city is compared."""
	fields = ["name", "address_line1", "city", "pincode"]
	if _address_has("custom_google_place_id"):
		fields.append("custom_google_place_id")
	candidates = {}
	if address.get("place_id") and "custom_google_place_id" in fields:
		for row in frappe.get_all(
			"Address",
			filters={"custom_google_place_id": address["place_id"]},
			fields=fields,
			limit_page_length=0,
		):
			candidates[row.name] = row
	if address.get("city"):
		filters = {"city": address["city"]}
		number = re.match(r"\d+", _text(address.get("address_line1")))
		if number:
			filters["address_line1"] = ["like", number.group(0) + "%"]
		for row in frappe.get_all("Address", filters=filters, fields=fields, limit_page_length=0):
			candidates[row.name] = row
	same = [name for name, row in candidates.items() if same_place(row, address)]
	if not same:
		return []
	links = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Supplier", "parent": ["in", same]},
		fields=["link_name"],
	)
	return list(dict.fromkeys(link.link_name for link in links))


def _fill_match_addresses(matches, readable):
	"""Each match's primary address as one line, so the person can tell two Hyatts apart."""
	names = [readable[m["name"]].supplier_primary_address for m in matches if m["name"] in readable]
	names = [name for name in names if name]
	rows = {}
	if names:
		for row in frappe.get_all(
			"Address", filters={"name": ["in", names]}, fields=list(ADDRESS_READ_FIELDS)
		):
			rows[row.name] = row
	for match in matches:
		supplier = readable.get(match["name"])
		row = rows.get(supplier.supplier_primary_address) if supplier else None
		match["address"] = _one_line(row)
		match["has_address"] = bool(row)


def _check_country(values):
	"""A country ERPNext has. Google spells some differently ("Türkiye", "Czechia"), so the message
	names the one it was given: the person picks ERPNext's spelling in the Country box."""
	if not frappe.db.exists("Country", values["country"]):
		frappe.throw(
			_("ERPNext has no country called {0}. Pick the country from the list in the Country box.").format(
				escape(values["country"])
			)
		)


def _require_address_rights(supplier):
	"""Address create and write on this Supplier: what giving a hotel an Address of its own takes."""
	if not (_can("Address", "create") and _can("Supplier", "write", supplier)):
		frappe.throw(
			_(
				"Adding a hotel's address needs permission to create addresses and change suppliers,"
				" which your account doesn't have. Ask someone in purchasing or accounts to add it."
			),
			frappe.PermissionError,
		)


def _new_address(supplier, title, values, primary=True, point=None):
	"""Insert the hotel's Address, linked to ``supplier`` alone.

	``primary``: flag it ``is_primary_address`` (see :func:`_primary_flag_ok`). ``point``: the
	location fields to store, when not :func:`point_fields` of ``values``."""
	doc = {
		"doctype": "Address",
		"address_title": title,
		"address_type": HOTEL_ADDRESS_TYPE,
		"is_primary_address": 1 if primary else 0,
		"links": [{"link_doctype": "Supplier", "link_name": supplier}],
	}
	doc.update({field: values.get(field) or "" for field in ADDRESS_FIELDS})
	location = point_fields(values) if point is None else point
	doc.update({k: v for k, v in location.items() if _address_has(k)})
	return frappe.get_doc(doc).insert()


def _set_primary_address(supplier, address_name):
	"""Make ``address_name`` the Supplier's primary address, as ERPNext's own
	``Supplier.create_primary_address`` does (``db_set``), after checking write on the Supplier.
	The Address is already linked to it, which is what ERPNext's check on that field asks."""
	frappe.has_permission("Supplier", "write", doc=supplier, throw=True)
	display = (
		frappe.db.get_value("Address", address_name, "custom_full_address")
		if _address_has("custom_full_address")
		else None
	)
	if not display:
		try:
			from frappe.contacts.doctype.address.address import get_address_display

			display = get_address_display(address_name)
		except Exception:
			display = None
	supplier_doc = frappe.get_doc("Supplier", supplier)
	supplier_doc.db_set({"supplier_primary_address": address_name, "primary_address": display or ""})


def _hotel_row(supplier):
	"""The Supplier for a request about an existing hotel, readable by the person, or a refusal."""
	row = _supplier(supplier)
	if not row:
		frappe.throw(_("That hotel isn't in the system any more. Pick it again in the Hotel box."))
	frappe.has_permission("Supplier", "read", doc=row.name, throw=True)
	return row


# --------------------------------------------------------------------------- endpoints


@frappe.whitelist(methods=["GET"])
def get_hotel(supplier):
	"""The room card's line under a hotel: ``{name, label, address_name, address, text, phone,
	trips, shared, linked_addresses, can_add_address, can_use_address, can_edit_address}``;
	``missing`` for a name no Supplier has, ``readable: false`` for one this person cannot read.
	Never raises for either: the card asks for every hotel it draws, and a dialog per room would be
	worse than a blank line."""
	_require_planner()
	return hotel_info(supplier)


@frappe.whitelist(methods=["POST"])
def create_hotel(hotel_name, address, confirm_new=0):
	"""Make a hotel: a Supplier, its Address, and the link between them. Or say what it may be.

	Args:
		hotel_name: the hotel's name, which becomes the Supplier's name.
		address: JSON ``{address_line1, address_line2, city, state, pincode, country, phone,
			latitude, longitude, place_id}``; the last three only for a Google pick.
		confirm_new: "1" once the person has seen the similar hotels and said this is another one.

	Returns:
		``{created: false, matches, exact}`` when the hotel may already exist (``exact``: one has
		this very name, so it cannot be made at all), else ``{created: true, hotel}`` with
		``hotel`` in :func:`get_hotel`'s shape.
	"""
	_require_planner()
	_require_hotel_rights()
	name = clean_name(hotel_name)
	values = clean_address(address, _home_country())
	_check_country(values)

	matches = find_matches(name, values)
	if any(match["exact"] for match in matches):
		return {"created": False, "exact": True, "matches": matches}
	if matches and not cint(confirm_new):
		return {"created": False, "exact": False, "matches": matches}

	group = HOTEL_SUPPLIER_GROUP if frappe.db.exists("Supplier Group", HOTEL_SUPPLIER_GROUP) else None
	try:
		supplier = frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": name,
				"supplier_type": "Company",
				"supplier_group": group,
				"country": values["country"],
			}
		).insert()
	except frappe.DuplicateEntryError:
		frappe.throw(
			_("A supplier named {0} already exists. Pick it in the Hotel box instead.").format(escape(name))
		)
	address_doc = _new_address(supplier.name, name, values)
	_set_primary_address(supplier.name, address_doc.name)
	return {"created": True, "hotel": hotel_info(supplier.name)}


@frappe.whitelist(methods=["POST"])
def save_hotel_address(supplier, address, address_name=None):
	"""Give an existing hotel its address, or correct the one it has.

	Args:
		supplier: the hotel (Supplier) the room names.
		address: as :func:`create_hotel`'s.
		address_name: the hotel's primary Address, to correct it; omitted to add the first one.
			It must still be the hotel's primary address, so a page loaded before someone else
			changed it cannot edit the wrong record.

	A correction edits that Address in place, so every trip whose room holds it shows the change,
	which the page says before the person saves. Not when the Address also serves anyone else (a
	Customer, a Lead, a Project's site): the room card speaks only for the hotel, so the hotel gets
	an Address of its own instead and the shared one is left as it is (``separated``). Adding the
	first address uses one the hotel already has on file at the same place rather than making a
	second (``adopted``). Returns ``{hotel}`` in :func:`get_hotel`'s shape, plus that flag.
	"""
	_require_planner()
	row = _hotel_row(supplier)
	values = clean_address(address, _home_country())
	_check_country(values)
	current = _primary_address(row)
	label = row.supplier_name or row.name

	if address_name:
		if not current or not isinstance(address_name, str) or address_name != current.name:
			frappe.throw(
				_(
					"This hotel's address was changed by someone else. Reload the page to see it, then try again."
				)
			)
		links = _address_links([current.name]).get(current.name, [])
		if ("Supplier", row.name) not in links:
			frappe.throw(_("That address isn't linked to this hotel. Reload the page and try again."))
		if is_shared(links, row.name):
			_require_address_rights(row.name)
			# Unchanged text keeps the point it was placed with; a pick or changed text, as always.
			point = point_fields(values)
			if not point and not point_fields(values, current):
				point = {field: current.get(field) for field in POINT_FIELDS if current.get(field)}
			address_doc = _new_address(row.name, label, values, primary=False, point=point)
			_set_primary_address(row.name, address_doc.name)
			return {"hotel": hotel_info(row.name), "separated": True}
		doc = frappe.get_doc("Address", current.name)
		doc.update({field: values.get(field) or "" for field in ADDRESS_FIELDS})
		doc.update({k: v for k, v in point_fields(values, current).items() if _address_has(k)})
		doc.save()
		return {"hotel": hotel_info(row.name)}

	if current:
		frappe.throw(
			_("This hotel already has an address: {0}. Reload the page to see it.").format(
				escape(_one_line(current))
			)
		)
	_require_address_rights(row.name)
	linked = _linked_addresses(row.name)
	same = [found for found in linked if same_place(found, values)]
	if same:
		_set_primary_address(row.name, same[0].name)
		return {"hotel": hotel_info(row.name), "adopted": True}
	address_doc = _new_address(row.name, label, values, primary=_primary_flag_ok(linked, row.name))
	_set_primary_address(row.name, address_doc.name)
	return {"hotel": hotel_info(row.name)}


@frappe.whitelist(methods=["POST"])
def use_hotel_address(supplier, address_name):
	"""Make an Address the hotel already has on file its primary address.

	For a hotel whose Address is linked to it but was never named in ``supplier_primary_address``
	(a QuickBooks import, or one typed on the Address form): the room card offers those before a
	new one is typed, so the hotel does not end up with two. Nothing on the Address changes.
	Returns ``{hotel}`` in :func:`get_hotel`'s shape.
	"""
	_require_planner()
	row = _hotel_row(supplier)
	if _primary_address(row):
		frappe.throw(_("This hotel already has an address. Reload the page to see it."))
	if not isinstance(address_name, str) or address_name not in {
		found.name for found in _linked_addresses(row.name)
	}:
		frappe.throw(_("That address isn't one of this hotel's. Reload the page and try again."))
	_set_primary_address(row.name, address_name)
	return {"hotel": hotel_info(row.name)}
