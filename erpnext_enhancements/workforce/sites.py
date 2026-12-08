# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Where a project's site is — the coordinates the off-site check and the map use.

Three places on this site can hold a project's coordinates, and on 2026-09-17 almost none
of them did: 16 Sapphire Maintenance Profiles with **0** carrying coordinates, 0 open
Projects linking an Address, and 11 of 1,024 Addresses geocoded. So this module does two
things: it resolves coordinates from whichever source has them, in a fixed order, and it
fills the gap by geocoding the project's own address text into new Project fields.

Resolution order (``site_coordinates``): the project's **Sapphire Maintenance Profile**
(a maintenance tech has stood on the site and pinned it) → the linked **Address**'s
``custom_latitude/longitude`` (the Primary Address, else the Customer / Lead Address: the first
of the two the Project names) → the Project's **own** ``custom_site_latitude/longitude``
(``Geocoded`` by this module, or ``Manual``) → nothing. ``radius_m`` is the site-wide
``ERPNext Enhancements Settings.geofence_radius_m``; 0 means the geofence is off and
nothing is ever flagged off-site.

Geocoding goes through the Google Geocoding REST API with ``requests`` — no SDK, per ADR
0004 and the same reason the QuickBooks and Stripe clients hand-roll theirs: the host
cannot pip-install.

**This call needs its own key.** It uses ``Travel Settings.google_geocoding_api_key`` and
falls back to ``google_maps_api_key`` only when that is blank. The two cannot be one key:
the maps key is handed to browsers and so is restricted by HTTP referrer, and Google
refuses a referrer-restricted key on every server-side web-service call — ``REQUEST_DENIED``,
"API keys with referer restrictions cannot be used with this API". Loosening the browser
key's restriction to make this work would publish an unrestricted key to every device that
loads a map, so the answer is a second, IP-restricted key rather than a weaker first one.
Confirmed on production 2026-09-18: restricting the browser key correctly — which is the
right thing to do — stopped every geocode with exactly that status. Either way this module
logs and walks away — it never raises, because it runs in a background job and on the
Project save path.

Three things queue a geocode: a Project save that moved its site (``on_project_update``), an
Address save that changed the Address's text (``on_address_update``, v1.886.0), and the daily
``backfill_missing_site_coordinates``, which re-drives both, because a deploy ``FLUSHDB``s the
queue redis and destroys every queued job: it enqueues whatever still has no point, and every
Geocoded point whose site text has moved since. ``geocode_project`` is idempotent (it returns
at once when the point already answers the site's text), so the overlap is harmless. An
address Google cannot place is recorded in ``custom_site_geocoded_from`` and not sent again
until the text changes (v1.886.0).
"""

import frappe
from frappe.utils import cint, flt

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
GEOCODE_TIMEOUT_S = 10
# The Fountain Designer's site elevation (phase J): Google's Elevation API at a geocoded point, with
# the same server key. It lives here because this is the one module that calls Google from the server
# (tests/test_geocoding_key.py).
ELEVATION_URL = "https://maps.googleapis.com/maps/api/elevation/json"
FT_PER_M = 1 / 0.3048

#: Where a Project's job site is written, in the order every reader takes them: the typed
#: PROJECT ADDRESS, then the **Primary Address** link, then the older Customer / Lead Address
#: link. ``primary_address`` is ERPNext's own field and the one a Project made from an
#: Opportunity holds (crm_enhancements/project_copy.py); the other two are this app's and no
#: such Project made since 2026-06-01 holds either (0 of 52 on production, 2026-12-08). Until
#: v1.883.0 this module read only those two, so none of those Projects was ever geocoded.
#: ``api/travel._project_contact`` and ``travel_management/trip_prefill.job_facts`` read the
#: site in the same order.
PROJECT_ADDRESS_TEXT = "custom_project_address"
PROJECT_ADDRESS_LINKS = ("primary_address", "custom_customer__lead_address")
PROJECT_ADDRESS_FIELDS = (PROJECT_ADDRESS_TEXT, *PROJECT_ADDRESS_LINKS)

#: Project custom fields this module reads and writes (fixture custom_field.json).
PROJECT_COORD_FIELDS = (
	"custom_site_latitude",
	"custom_site_longitude",
	"custom_site_location_source",
	"custom_site_geocoded_from",
)

SOURCE_PROFILE = "Maintenance Profile"
SOURCE_ADDRESS = "Address"
SOURCE_GEOCODED = "Geocoded"
SOURCE_MANUAL = "Manual"

#: Per-run bound on the backfill, so a site with a thousand un-geocoded projects
#: cannot fire a thousand Google calls in one deploy.
BACKFILL_LIMIT = 200

#: Per-save bound on the Projects one edited Address re-geocodes (``on_address_update``). The
#: rest are not lost: the daily backfill finds every Geocoded point whose text has moved.
ADDRESS_REGEOCODE_LIMIT = 50

#: The Address fields an address reads as, when it has no ``custom_full_address``.
ADDRESS_LINE_FIELDS = ("address_line1", "address_line2", "city", "state", "pincode", "country")

#: ``custom_site_geocoded_from`` is a Data field: 140 characters.
GEOCODED_FROM_LENGTH = 140


# ------------------------------------------------------------------ guards


def _has_columns(doctype, columns):
	"""Which of ``columns`` exist on ``doctype``. ``has_column`` takes a DOCTYPE and
	raises on an unknown table, hence the try/except per column."""
	present = []
	for column in columns:
		try:
			if frappe.db.has_column(doctype, column):
				present.append(column)
		except Exception:
			pass
	return present


def geofence_radius_m():
	try:
		return cint(frappe.db.get_single_value("ERPNext Enhancements Settings", "geofence_radius_m"))
	except Exception:
		return 0


# ------------------------------------------------------------------ resolution


def site_coordinates(project):
	"""``{"lat", "lng", "source", "radius_m"}`` for one project, or None."""
	if not project:
		return None
	return site_coordinates_bulk([project]).get(project)


def site_coordinates_bulk(project_names):
	"""Coordinates for many projects in three queries (profiles, projects, addresses).

	Returns ``{project: {"lat", "lng", "source", "radius_m"}}`` with only the projects
	that resolved. Used by ``get_kiosk_options`` for every active project at once.
	"""
	names = [n for n in (project_names or []) if n]
	if not names:
		return {}
	radius = geofence_radius_m()
	result = {}

	# 1. Sapphire Maintenance Profile — the tech pinned it.
	try:
		if frappe.db.table_exists("Sapphire Maintenance Profile"):
			for row in frappe.get_all(
				"Sapphire Maintenance Profile",
				filters={"project": ["in", names], "latitude": ["!=", 0], "longitude": ["!=", 0]},
				fields=["project", "latitude", "longitude"],
			):
				if row.project not in result and _valid(row.latitude, row.longitude):
					result[row.project] = _site(row.latitude, row.longitude, SOURCE_PROFILE, radius)
	except Exception:
		frappe.log_error(title="workforce.sites: maintenance profile lookup failed")

	remaining = [n for n in names if n not in result]
	if not remaining:
		return result

	# 2. The Project rows: linked Address + own coordinates, in one read.
	columns = _has_columns("Project", (*PROJECT_ADDRESS_LINKS, *PROJECT_COORD_FIELDS))
	projects = []
	if columns:
		projects = frappe.get_all("Project", filters={"name": ["in", remaining]}, fields=["name", *columns])

	address_names = sorted({_linked_address(p) for p in projects if _linked_address(p)})
	addresses = {}
	if address_names and _has_columns("Address", ("custom_latitude", "custom_longitude")):
		for row in frappe.get_all(
			"Address",
			filters={"name": ["in", address_names]},
			fields=["name", "custom_latitude", "custom_longitude"],
		):
			if _valid(row.custom_latitude, row.custom_longitude):
				addresses[row.name] = row

	for project in projects:
		address = addresses.get(_linked_address(project))
		if address:
			result[project.name] = _site(address.custom_latitude, address.custom_longitude, SOURCE_ADDRESS, radius)
			continue
		lat, lng = project.get("custom_site_latitude"), project.get("custom_site_longitude")
		if _valid(lat, lng):
			source = project.get("custom_site_location_source") or SOURCE_MANUAL
			result[project.name] = _site(lat, lng, source, radius)

	return result


def _linked_address(project_row):
	"""The Address record a Project's site is: its Primary Address, else its Customer / Lead
	Address, or None. The first one the Project names, not the first one with a pin: when the
	Primary Address has no point, the Project's own geocoded point (taken from that same address)
	is the site, and the other link may be the customer's billing office in another city."""
	for field in PROJECT_ADDRESS_LINKS:
		value = (project_row.get(field) or "").strip()
		if value:
			return value
	return None


def _valid(lat, lng):
	lat, lng = flt(lat), flt(lng)
	return bool(lat or lng) and -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0


def _site(lat, lng, source, radius):
	return {"lat": flt(lat), "lng": flt(lng), "source": source, "radius_m": radius}


# ------------------------------------------------------------------ geocoding


def project_address_text(project_row):
	"""The address string to geocode, from the first of the Project's job-site fields that gives
	one (``PROJECT_ADDRESS_FIELDS``): its own typed ``custom_project_address``, else its **Primary
	Address**, else its Customer / Lead Address. A linked Address reads as its
	``custom_full_address``, else its address lines joined (``_address_record_text``); one with
	nothing written on it gives way to the next link.

	``project_row`` is anything with ``get``; a field it lacks reads as blank, so a caller that
	builds the row must ask for ``primary_address`` too (the calendar-sync readers do, v1.883.0).
	"""
	text = (project_row.get(PROJECT_ADDRESS_TEXT) or "").strip()
	if text:
		return text
	for field in PROJECT_ADDRESS_LINKS:
		text = _address_record_text(project_row.get(field))
		if text:
			return text
	return ""


def _address_record_text(address_name):
	"""One Address record as the geocoder's query: its ``custom_full_address``, else its address
	lines, city, state, ZIP and country joined by commas. "" for a blank name or no such record."""
	if not address_name:
		return ""
	fields = [*ADDRESS_LINE_FIELDS, *_has_columns("Address", ("custom_full_address",))]
	row = frappe.db.get_value("Address", address_name, fields, as_dict=True)
	if not row:
		return ""
	return _address_text(row)


def _address_text(values):
	"""An Address's fields (a dict) as one line: its ``custom_full_address``, else its lines, city,
	state, ZIP and country joined by commas. The one formatting both the geocoder's query and the
	Address save hook's change test use, so "the text changed" means "the query changed"."""
	full = (values.get("custom_full_address") or "").strip()
	if full:
		return full
	parts = [values.get(f) for f in ADDRESS_LINE_FIELDS]
	return ", ".join(str(p).strip() for p in parts if p and str(p).strip())


def _geocoded_from(address):
	"""``address`` as ``custom_site_geocoded_from`` stores it. Every comparison with the stored value
	goes through this: an address longer than the field never equalled its own stored copy, so a
	forced geocode of one sent the same text to Google again every time (until v1.886.0)."""
	return (address or "")[:GEOCODED_FROM_LENGTH]


def _failed_before(row, address):
	"""True when Google already found no place for exactly this text and the Project still has no
	point: ``_geocode_project`` records such an attempt as a blank source and the text in
	``custom_site_geocoded_from``. Until the site's text changes, asking again costs a Google call
	and an Error Log and gets the same answer. A point cleared by hand under a ``Geocoded`` source is
	not a recorded failure: that is somebody asking for a fresh geocode."""
	if _valid(row.get("custom_site_latitude"), row.get("custom_site_longitude")):
		return False
	tried = row.get("custom_site_geocoded_from") or ""
	if not tried or (row.get("custom_site_location_source") or "") == SOURCE_GEOCODED:
		return False
	return _geocoded_from(address) == tried


def _is_address_failure(problem):
	"""Whether a ``geocode_text`` problem is a fact about the address text, and so worth recording:
	``ZERO_RESULTS`` (Google knows no such place) or a result with no usable point. A refused key, a
	quota or a timeout is not: those are retried, so a key fixed in the console takes effect at the
	next run with no deploy."""
	head = (problem or "").split(" ", 1)[0]
	return head == "ZERO_RESULTS" or problem == "no point"


def _geocoding_api_key():
	"""The key for THIS SERVER's own calls, falling back to the browser key.

	Two keys, because one cannot do both jobs. ``google_maps_api_key`` is handed to
	browsers and is therefore restricted by HTTP referrer — and Google refuses a
	referrer-restricted key on every server-side web-service call, answering
	``REQUEST_DENIED`` with "API keys with referer restrictions cannot be used with this
	API". That is not a misconfiguration to fix on the browser key: loosening its
	restriction so this call worked would publish an unrestricted key to every device
	that loads a map.

	So ``google_geocoding_api_key`` is a separate, IP-restricted key. The fallback to
	the browser key is deliberate: on a site that has not set the new key up, behaviour
	is exactly what it was before this field existed — geocoding fails with
	REQUEST_DENIED, logs once and walks away — rather than silently becoming a no-op
	that looks like "no address to geocode".
	"""
	try:
		# The server key is a PASSWORD field, so it lives in `__Auth` and NOT in
		# `tabSingles` -- `get_single_value` returns None for it, always, and would
		# silently fall through to the browser key and the REQUEST_DENIED this whole
		# mechanism exists to stop. It has to be read with get_password(). This app
		# has been bitten by that exact shape before: `Triton Settings.maps_api_key`
		# was stranded the same way (patches/rescue_renamed_doctype_auth_rows.py).
		#
		# raise_exception=False because a missing value is an ordinary state here --
		# the fallback below is the documented behaviour on a site that has not set
		# this up yet.
		settings = frappe.get_cached_doc("Travel Settings")
		server_key = (settings.get_password("google_geocoding_api_key", raise_exception=False) or "").strip()
		if server_key:
			return server_key
		# The browser key stays a plain Data field: it is handed to browsers by
		# design, so there is nothing to protect by encrypting it at rest.
		return (frappe.db.get_single_value("Travel Settings", "google_maps_api_key") or "").strip()
	except Exception:
		return ""


#: Back-compat alias. Kept because the name described where the key came from rather than
#: what it is for, and something may still import it.
_maps_api_key = _geocoding_api_key


def geocode_project(project, force=False):
	"""Geocode one Project's address into its site coordinate fields.

	No-op when coordinates exist (unless ``force``, which re-geocodes a ``Geocoded`` or
	blank-source project after its address changed — never a ``Manual`` one), when
	there is no address text, when Google already found no place for this exact text
	(``_failed_before``), or when no API key is set. Logs and returns ``None`` on any
	failure, and records one that is a fact about the address (``_record_failure``);
	returns ``{"lat", "lng"}`` on success. **Never raises.**
	"""
	try:
		return _geocode_project(project, force=force)
	except Exception:
		# A message, so log_error does not fall back to its own traceback of every frame's
		# locals (developer mode). The Google call itself cannot land here: geocode_text
		# catches everything and reports only a status or an exception class name.
		frappe.log_error(title=f"workforce.sites: geocode_project {project}", message=frappe.get_traceback())
		return None


def address_region(components):
	"""``{"state", "country"}`` from a Geocoding result's ``address_components``: the
	``administrative_area_level_1`` short name ("UT") and the ISO country code ("US"), each "" when
	Google gave none. The Fountain Designer puts a design in a state from it (v1.774.0)."""
	out = {"state": "", "country": ""}
	for component in components if isinstance(components, list) else []:
		types = component.get("types") if isinstance(component, dict) else None
		if not isinstance(types, list):
			continue
		short = str(component.get("short_name") or "").strip().upper()
		if "administrative_area_level_1" in types and not out["state"]:
			out["state"] = short
		elif "country" in types and not out["country"]:
			out["country"] = short
	return out


def geocode_text(address, timeout=GEOCODE_TIMEOUT_S):
	"""``({"lat", "lng", "state", "country"}, None)`` for one address, or ``(None, problem)``. Never
	raises or logs. ``state`` and ``country`` are the result's short codes (``address_region``), ""
	when Google gave none. ``timeout`` is for a caller that waits on a person (the Fountain Designer's
	save waits 5 s).

	The single place the server key meets Google's Geocoding API; the Project Planner's
	routing (``project_enhancements/routing.py``) geocodes the shop and job addresses through
	it too, so there is still one server-side geocoder (``tests/test_geocoding_key.py``).

	``problem`` is Google's status (with its ``error_message``) or an exception's **class
	name**, never the exception's text: a ``requests`` connection error spells out the whole
	request URL, query string and ``key=`` included, and logging that would publish the key in
	the Error Log. For the same reason nothing here is logged; the caller decides.
	"""
	try:
		key = _geocoding_api_key()
		if not key:
			return None, "no key"
		import requests

		response = requests.get(GEOCODE_URL, params={"address": address, "key": key}, timeout=timeout)
		try:
			payload = response.json() if response.content else {}
		except ValueError:
			payload = {}
		status = payload.get("status") if isinstance(payload, dict) else None
		if status != "OK" or not payload.get("results"):
			detail = (payload.get("error_message") or "") if isinstance(payload, dict) else ""
			return None, f"{status or response.status_code} {detail}".strip()
		result = payload["results"][0]
		location = (result.get("geometry") or {}).get("location") or {}
		lat, lng = flt(location.get("lat")), flt(location.get("lng"))
		if not _valid(lat, lng):
			return None, "no point"
		return dict({"lat": lat, "lng": lng}, **address_region(result.get("address_components"))), None
	except Exception as exc:
		return None, type(exc).__name__


def elevation_at(lat, lng, timeout=GEOCODE_TIMEOUT_S):
	"""``(feet, None)`` for the ground elevation at one point, or ``(None, problem)``. Never raises or logs.

	Google's Elevation API answers in metres above mean sea level. Same rules as
	``geocode_text``: the server key through ``_geocoding_api_key``, and a failure reported as
	Google's status or an exception's class name, never its text (it would carry the key).
	"""
	try:
		if not _valid(lat, lng):
			return None, "no point"
		key = _geocoding_api_key()
		if not key:
			return None, "no key"
		import requests

		response = requests.get(
			ELEVATION_URL, params={"locations": f"{flt(lat)},{flt(lng)}", "key": key}, timeout=timeout
		)
		try:
			payload = response.json() if response.content else {}
		except ValueError:
			payload = {}
		status = payload.get("status") if isinstance(payload, dict) else None
		results = payload.get("results") if isinstance(payload, dict) else None
		if status != "OK" or not results or results[0].get("elevation") is None:
			detail = (payload.get("error_message") or "") if isinstance(payload, dict) else ""
			return None, f"{status or response.status_code} {detail}".strip()
		return round(flt(results[0]["elevation"]) * FT_PER_M, 1), None
	except Exception as exc:
		return None, type(exc).__name__


def _geocode_project(project, force=False):
	columns = _has_columns("Project", (*PROJECT_ADDRESS_FIELDS, *PROJECT_COORD_FIELDS))
	if "custom_site_latitude" not in columns:
		return None
	row = frappe.db.get_value("Project", project, ["name", *columns], as_dict=True)
	if not row:
		return None

	has_point = _valid(row.get("custom_site_latitude"), row.get("custom_site_longitude"))
	point_now = {"lat": flt(row.get("custom_site_latitude")), "lng": flt(row.get("custom_site_longitude"))}
	if has_point:
		if not force or (row.get("custom_site_location_source") or SOURCE_GEOCODED) == SOURCE_MANUAL:
			return point_now

	address = project_address_text(row)
	if not address:
		return None
	if has_point and _geocoded_from(address) == (row.get("custom_site_geocoded_from") or ""):
		# Forced, but this point already answers this exact text.
		return point_now
	if _failed_before(row, address):
		return None

	if not _geocoding_api_key():
		return None

	point, problem = geocode_text(address)
	if not point:
		# ZERO_RESULTS is a fact about the address; REQUEST_DENIED is almost always the
		# referrer-restricted browser key. Either way, say so once and stop.
		recorded = _is_address_failure(problem) and _record_failure(project, address, columns)
		frappe.log_error(
			title=f"workforce.sites: geocode {project} -> {problem}",
			message=f"{address}\n{problem}"
			+ (
				"\nGoogle found no place for this text, so it is not sent again until the site's address"
				" changes. A Project whose site Google cannot place needs a Manual point."
				if recorded
				else ""
			),
		)
		return None
	lat, lng = point["lat"], point["lng"]

	frappe.db.set_value(
		"Project",
		project,
		{
			"custom_site_latitude": lat,
			"custom_site_longitude": lng,
			"custom_site_location_source": SOURCE_GEOCODED,
			"custom_site_geocoded_from": _geocoded_from(address),
		},
		update_modified=False,
	)
	return {"lat": lat, "lng": lng}


def _record_failure(project, address, columns):
	"""Write down that Google found no place for ``address``, so nothing asks again until it changes
	(``_failed_before``): the text in ``custom_site_geocoded_from`` and a blank source.

	The point goes too. Only a Geocoded point (or none) gets this far, never a Manual one, and a
	Geocoded point answers one question: where is the text it was geocoded from. Once the site's text
	is something else, that answer is a place that is no longer the site, and the Time Kiosk would go
	on flagging clock-ins at the real site off-site against it. With no point the kiosk judges
	nothing, and the Error Log says so once. Returns whether it wrote."""
	if "custom_site_geocoded_from" not in columns:
		return False
	values = {
		"custom_site_latitude": 0,
		"custom_site_longitude": 0,
		"custom_site_location_source": "",
		"custom_site_geocoded_from": _geocoded_from(address),
	}
	frappe.db.set_value(
		"Project",
		project,
		{field: value for field, value in values.items() if field in columns},
		update_modified=False,
	)
	return True


# ------------------------------------------------------------------ hooks


def on_project_update(doc, method=None):
	"""Project ``on_update`` doc_event: enqueue a geocode when the address text changed
	or the project has no coordinates yet. Enqueued, never inline — Google is a
	third-party call and a Project save must not wait on it — and after commit, so
	the worker reads the saved address rather than the previous one.
	"""
	if frappe.flags.in_migrate or frappe.flags.in_install or frappe.flags.in_patch:
		return
	try:
		address_now = _doc_address_text(doc)
		if not address_now:
			return
		before = doc.get_doc_before_save()
		changed = before is None or _doc_address_text(before) != address_now
		has_coords = _valid(getattr(doc, "custom_site_latitude", None), getattr(doc, "custom_site_longitude", None))
		if not changed and has_coords:
			return
		frappe.enqueue(
			"erpnext_enhancements.workforce.sites.geocode_project",
			queue="short",
			project=doc.name,
			force=bool(changed and has_coords),
			enqueue_after_commit=True,
		)
	except Exception:
		frappe.log_error(title=f"workforce.sites: on_project_update {getattr(doc, 'name', '')}")


def _doc_address_text(doc):
	"""What a geocode of this Project would start from, as a key that changes when its site does:
	the typed address, else the name of the first Address it links (``PROJECT_ADDRESS_FIELDS``
	order, the order ``project_address_text`` reads). Without ``primary_address`` here a Project
	made from an Opportunity read "" and its save never enqueued a geocode. ``getattr`` with a
	default, because doc_events fire during ERPNext's own test bootstrap before the custom fields
	exist (CLAUDE.md)."""
	for field in PROJECT_ADDRESS_FIELDS:
		value = (getattr(doc, field, None) or "").strip()
		if value:
			return value
	return ""


def on_address_update(doc, method=None):
	"""Address ``on_update`` doc_event: when an Address's text changed, re-geocode the active
	Projects that may take their site from it.

	The Project save hook keys a linked site on the Address's **name**, so editing the Address
	record itself (a wrong street put right) never reached it, and the backfill took only Projects
	with no point at all. The Project kept the point of the old text. On production on 2026-12-08,
	30 of the 35 Projects with a Primary Address had one with no pin of its own, so that geocoded
	point is the site the Time Kiosk judges a clock-in against, inside a 250 m geofence.

	Asks only Projects that link it (either link) and have no typed address, which wins over any
	link, and leaves a Manual point alone. Each job is ``geocode_project(force=True)``, which works
	out the Project's site text itself and calls Google only when that text differs from the one its
	point came from, so a Project whose site is its other link costs a job and no call. Enqueued after
	commit, so the worker reads the saved Address. Bounded to ``ADDRESS_REGEOCODE_LIMIT`` per save;
	the daily backfill re-drives the rest, and any job a deploy's queue flush destroys. ``getattr``
	reads, because doc_events fire during ERPNext's own test bootstrap before the custom fields exist
	(CLAUDE.md). Never raises."""
	if frappe.flags.in_migrate or frappe.flags.in_install or frappe.flags.in_patch:
		return
	try:
		before = doc.get_doc_before_save()
		if before is None or _address_doc_text(doc) == _address_doc_text(before):
			return
		for project in _projects_sited_at(doc.name):
			frappe.enqueue(
				"erpnext_enhancements.workforce.sites.geocode_project",
				queue="short",
				project=project,
				force=True,
				enqueue_after_commit=True,
			)
	except Exception:
		frappe.log_error(title=f"workforce.sites: on_address_update {getattr(doc, 'name', '')}")


def _address_doc_text(doc):
	"""An Address document as the geocoder reads it (``_address_text``). ``custom_full_address`` is
	written by the Address's own ``before_save`` (``script_migrations/address.set_full_address``), so
	in ``on_update`` it already holds the saved text, and in the copy from before the save the old."""
	return _address_text({f: getattr(doc, f, None) for f in (*ADDRESS_LINE_FIELDS, "custom_full_address")})


def _projects_sited_at(address_name):
	"""The active Projects an edit of ``address_name`` may move: those linking it by either job-site
	link, with no typed address and no Manual point. At most ``ADDRESS_REGEOCODE_LIMIT``."""
	links = _has_columns("Project", PROJECT_ADDRESS_LINKS)
	if not address_name or not links:
		return []
	columns = _has_columns(
		"Project",
		(
			PROJECT_ADDRESS_TEXT,
			"custom_site_latitude",
			"custom_site_longitude",
			"custom_site_location_source",
		),
	)
	rows = frappe.get_all(
		"Project",
		filters={"is_active": "Yes"},
		or_filters=[[field, "=", address_name] for field in links],
		fields=["name", *columns],
		order_by="modified desc",
		limit=ADDRESS_REGEOCODE_LIMIT * 2,
	)
	names = []
	for row in rows:
		if (row.get(PROJECT_ADDRESS_TEXT) or "").strip():
			continue
		if row.get("custom_site_location_source") == SOURCE_MANUAL and _valid(
			row.get("custom_site_latitude"), row.get("custom_site_longitude")
		):
			continue
		names.append(row.name)
		if len(names) >= ADDRESS_REGEOCODE_LIMIT:
			break
	return names


def backfill_missing_site_coordinates(limit=BACKFILL_LIMIT):
	"""Daily scheduler job (and the patch's body): enqueue ``geocode_project`` for active
	projects whose point is missing or out of date, at most ``limit`` per run, on the ``long``
	queue. Two passes, the missing ones first:

	1. **No point** and some site text. A project that geocodes drops out of the next run; one
	   Google could not place (``_failed_before``) is skipped until its text changes. Any other
	   failure, a refused key or a timeout, is retried tomorrow, so a key fixed in the console
	   needs no deploy to take effect.
	2. **A Geocoded point whose site text has moved** since it was geocoded, re-geocoded with
	   ``force``. This is what re-drives ``on_address_update`` when a deploy's queue flush
	   destroyed its jobs, and catches what its per-save bound left (v1.886.0). A Manual point
	   is never in it.

	Returns the number enqueued.
	"""
	try:
		columns = _has_columns("Project", (*PROJECT_ADDRESS_FIELDS, *PROJECT_COORD_FIELDS))
		if "custom_site_latitude" not in columns:
			return 0
		if not _geocoding_api_key():
			return 0
		limit = max(cint(limit), 1)
		queued = []

		for row in frappe.get_all(
			"Project",
			filters={"is_active": "Yes"},
			or_filters=[["custom_site_latitude", "is", "not set"], ["custom_site_latitude", "=", 0]],
			fields=["name", *columns],
			order_by="modified desc",
			limit=limit * 5,
		):
			if len(queued) >= limit:
				break
			if _valid(row.get("custom_site_latitude"), row.get("custom_site_longitude")):
				continue
			if not any(row.get(field) for field in PROJECT_ADDRESS_FIELDS):
				continue
			if row.get("custom_site_geocoded_from") and _failed_before(row, project_address_text(row)):
				continue
			queued.append((row.name, False))

		has_record = {"custom_site_location_source", "custom_site_geocoded_from"} <= set(columns)
		if len(queued) < limit and has_record:
			for row in frappe.get_all(
				"Project",
				filters={"is_active": "Yes", "custom_site_location_source": SOURCE_GEOCODED},
				fields=["name", *columns],
				order_by="modified desc",
				limit=limit * 5,
			):
				if len(queued) >= limit:
					break
				if not _valid(row.get("custom_site_latitude"), row.get("custom_site_longitude")):
					continue
				address = project_address_text(row)
				if address and _geocoded_from(address) != (row.get("custom_site_geocoded_from") or ""):
					queued.append((row.name, True))

		for project, force in queued:
			frappe.enqueue(
				"erpnext_enhancements.workforce.sites.geocode_project",
				queue="long",
				project=project,
				force=force,
				enqueue_after_commit=True,
			)
		return len(queued)
	except Exception:
		frappe.log_error(title="workforce.sites: backfill_missing_site_coordinates")
		return 0
