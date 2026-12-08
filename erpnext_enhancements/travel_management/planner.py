"""Plan a Trip — the read and write side of the step-by-step trip page.

The page (``travel_management/page/plan_a_trip``) walks the office through a trip one step
at a time — the trip, the crew, getting there, getting back, where everyone sleeps, getting
around, the schedule — and ends on a checklist of what is still missing
(``completeness.py``). It reads and writes the same Travel Trip the desk form does, and
every save goes through the Travel Trip controller, so nothing here bypasses its rules.

Bookings on the page, one row per person in the database
--------------------------------------------------------
The office books for the crew, so the page thinks in *bookings*: one flight with four people
on it, one room shared by two. The tables store **one row per person**, because each
traveler must see their own booking and nobody else's — their own confirmation number on
their own itinerary, email and calendar invite. ``shape_itinerary`` and the ICS builder
already hide a row pinned to somebody else; per-person rows are what lets them do it.

So reading groups rows into cards by ``booking_group`` (:func:`get_state`), and writing fans
each card back out to one row per person (:func:`merge_bookings`). A row typed on the form
has no ``booking_group`` and becomes a one-person card keyed ``row:<name>``; saving it from
the page gives it a real group id.

What a card write will and will not touch
-----------------------------------------
* **Shared fields** (airline, times, hotel, dates ...) are written in full to a *new* row,
  but to an *existing* row only when the page says it changed them (``changed``). Two rows
  of one booking can disagree after an edit on the form, and the page shows the first row's
  value; writing that back to every row unasked would overwrite the other one silently.
* **The confirmation number is per person** and always written — the page shows each
  person's own value, so there is nothing to guess.
* **The total cost is split evenly** across the booking's rows, and only when the total,
  the set of people or who is a guest changed, so an uneven split typed on the form
  survives an unrelated edit.
* **A room can have guests** (Trip Accommodation ``guest``): someone sharing another
  person's room at no cost — an upgraded room, a spare bed. A guest's row gets no share of
  the cost, sorts after the people paying for the room (so "the first row" everything reads
  a booking's dates from is the room's own), and has its check-in and check-out fitted to
  the guest's own nights by :func:`fit_guest_stays`, so their itinerary and calendar invite
  show the nights they are actually there.
* **A row on an Expense Claim, or with a Vehicle Log, is never deleted**, and its traveler
  and money fields are never rewritten: the claim was built from them. The page is told.

Files
-----
A boarding pass, a hotel confirmation, a rental agreement, a bill of lading, or a file for
the whole trip (a site map, a safety plan) is a **Trip Document** row: which booking it is
on (the booking's ``booking_group``; a shipment has one too, :func:`merge_freight`), and
who it is for. The page uploads the File itself, attached to the trip, and the row travels
in the next save (:func:`merge_documents`). Uploading does not change the trip's
``modified``: in frappe v16 ``handler.upload_file`` only inserts the File, and
``File.after_insert`` only adds an "Attachment" Comment to the trip, which neither saves it
nor touches its timestamp (``Comment.on_update`` returns early for anything but a
"Comment", and writes ``_comments`` with raw SQL when it does run). So an upload never makes
the page's next save "out of date". A receipt is not a Trip Document: it is money, and stays
on its cost row's Receipt — the per-row ``attachment`` field, relabeled from "Attachment"
(and freight's "BOL / Paperwork") when files arrived. Prod held no attachment on any travel
row when that was done (checked 2026-09-26), so no patch moves anything.

Copying a past trip
-------------------
"Plan another trip like this one" (:func:`copy_plan`): a repeat job at the same site brings
over the crew, the rooms, the rental, the schedule and the freight, every date moved to the new
first day (:func:`copy_state`). What belonged to the old trip's bookings stays behind: the
confirmation and tracking numbers, the costs and who paid, the files, a stop's Lead. Nothing is
saved until the page's first save, which creates the copy through :func:`save_plan` with every
row new, so every booking gets an id of its own. That first save also stores the trip it was
copied from (``copied_from``, set once and never changed), and the copy screen lists the copies
still ahead or under way (:func:`copies_of`), so a reload, or a colleague's copy, does not let a
second one be made without a word. Deleting a trip clears ``copied_from`` on its copies first
(``TravelTrip.on_trash``): it is provenance, not something to refuse a delete over.

A save based on a version somebody else has since replaced is refused, not merged — the
same optimistic lock as ``api/quality_wizard.py``.

The merge functions take plain rows and return plain lists, so ``tests/test_travel_planner.py``
runs them without a site.
"""

import json
import re
import secrets
from datetime import date, datetime, timedelta

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext_enhancements.travel_management import RELATED_PARTY_DOCTYPES, TRAVEL_FOR_DOCTYPES
from erpnext_enhancements.travel_management.completeness import (
	DOCUMENT_KINDS,
	UNBOOKED_TRANSPORT,
	booking_index,
	booking_label,
	document_group,
	file_name_of,
	find_gaps,
	group_key,
	is_image_file,
	receipt_urls,
	stay_window,
	to_date,
)

#: Travel Trip header fields the page may write.
TRIP_FIELDS = (
	"purpose",
	"travel_type",
	"company",
	"start_date",
	"end_date",
	"travel_for_doctype",
	"travel_for_name",
	"billable",
	"trip_description",
)

#: Statuses the page may set. The rest are the daily job's (In Progress, Completed) or a
#: deliberate close on the form.
PAGE_STATUSES = ("Planning", "Booked")

#: The per-person booking tables: the fields one card shares across its rows, the
#: per-person confirmation field, and whether a member can be a guest (rooms only).
BOOKING_TABLES = {
	"flights": {
		"shared": (
			"leg",
			"airline",
			"flight_number",
			"departure_airport",
			"departure_time",
			"arrival_airport",
			"arrival_time",
			"billable",
			"paid_by",
			"paid_by_traveler",
		),
		"ref": "booking_reference",
	},
	"accommodations": {
		"shared": (
			"hotel_lodging",
			"check_in_date",
			"check_in_time",
			"check_out_date",
			"check_out_time",
			"billable",
			"paid_by",
			"paid_by_traveler",
		),
		"ref": "booking_confirmation",
		"guests": True,
	},
	"ground_transport": {
		"shared": (
			"leg",
			"transport_type",
			"supplier",
			"vehicle",
			"pickup_location",
			"dropoff_location",
			"pickup_datetime",
			"arrival_datetime",
			"return_datetime",
			"cargo",
			"billable",
			"paid_by",
			"paid_by_traveler",
		),
		"ref": "booking_reference",
	},
}

#: Never rewritten on a row that is already on an Expense Claim or has a Vehicle Log.
MONEY_FIELDS = frozenset({"cost", "paid_by", "paid_by_traveler", "billable"})

#: Trip Freight fields the page may write. A shipment is ONE row, not one per person —
#: nobody has their own seat on a crate — so freight skips the booking fan-out and is
#: merged like the schedule. ``traveler`` is who receives it (blank = the whole crew).
#: ``booking_group`` is the shipment's id, so a file (its bill of lading) can belong to it;
#: it is last because the page's ``TP_FREIGHT`` must list these in this order.
FREIGHT_FIELDS = (
	"carrier",
	"tracking_number",
	"contents",
	"traveler",
	"ship_from",
	"deliver_to",
	"pickup_from",
	"pickup_to",
	"delivery_from",
	"delivery_to",
	"cost",
	"billable",
	"paid_by",
	"paid_by_traveler",
	"booking_group",
)

#: Trip Document fields the page may write: one row per file. ``traveler`` is who it is for
#: (blank = everyone on the booking, or the whole crew for a file for the whole trip) and
#: ``booking_group`` the booking it belongs to (blank = the whole trip), sent as the page's
#: own key for that booking card and stored as the booking's id (:func:`merge_documents`).
#: ``booking_label`` is the server's to set. The page's ``TP_DOCUMENT`` lists these in this
#: order.
DOCUMENT_FIELDS = ("title", "kind", "file", "traveler", "booking_group")

STOP_FIELDS = (
	"date",
	"time",
	"end_time",
	"activity_description",
	"related_party_doctype",
	"related_party_name",
	"location",
)

_GROUP_ID = re.compile(r"^[A-Za-z0-9_-]{6,40}$")


class PlanError(Exception):
	"""A payload the page should never send. Raised by the pure helpers; the endpoint turns
	it into a ``frappe.throw`` with the same message."""


# --------------------------------------------------------------------------- helpers


def _get(row, field):
	if isinstance(row, dict):
		return row.get(field)
	return getattr(row, field, None)


def _set(row, field, value):
	if isinstance(row, dict):
		row[field] = value
	else:
		setattr(row, field, value)


def plain(value):
	"""A JSON-safe string for dates, datetimes and Time values (``timedelta`` from the DB)."""
	if value is None or value == "":
		return None
	if isinstance(value, datetime):
		return value.strftime("%Y-%m-%d %H:%M:%S")
	if isinstance(value, date):
		return value.isoformat()
	if isinstance(value, timedelta):
		seconds = int(value.total_seconds()) % 86400
		return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
	return value


def new_group_id():
	return secrets.token_hex(6)


def normalize_group(value):
	"""The group id to store: the page's own id if it is a safe one, a fresh one otherwise.

	``row:<name>`` (a lone row from the form) and ``new:<n>`` (a card not yet saved) are page
	keys, not ids, and get a fresh id here.
	"""
	value = (value or "").strip()
	if _GROUP_ID.match(value):
		return value
	return new_group_id()


def split_even(total, count):
	"""``total`` in ``count`` two-decimal parts that add back up to it exactly.

	The odd cents go to the first rows, so 100.00 / 3 is 33.34, 33.33, 33.33.
	"""
	if count <= 0:
		return []
	cents = round(flt(total) * 100)
	base, extra = divmod(cents, count)
	return [(base + (1 if i < extra else 0)) / 100 for i in range(count)]


def is_protected(row):
	"""True for a row whose money has left the trip: on an Expense Claim, or logged."""
	return bool(_get(row, "expense_claim") or _get(row, "vehicle_log"))


# --------------------------------------------------------------------------- merging


def merge_bookings(existing_rows, cards, table):
	"""Fan the page's booking cards for ``table`` out to one row per person.

	Args:
		existing_rows: the table's current rows (Documents, dicts or namespaces).
		cards: the page's cards — ``{group, origin, values, changed, members}``; ``group`` has
			already been through :func:`normalize_group` and ``origin`` is the key the page
			loaded the card under (see :func:`prepare_cards`).
		table: a key of :data:`BOOKING_TABLES`.

	Returns:
		(rows, notes): the table's new contents in card order — existing row objects,
		updated in place, and plain dicts for new rows — and messages for the page.
	"""
	spec = BOOKING_TABLES[table]
	guests = bool(spec.get("guests"))
	by_name = {_get(row, "name"): row for row in existing_rows if _get(row, "name")}
	used = set()
	rows = []
	notes = []

	for card in cards:
		values = card.get("values") or {}
		changed = set(card.get("changed") or [])
		members = [m for m in card.get("members") or [] if m.get("traveler") or m.get("name")]
		if not members:
			raise PlanError(_("Every booking needs at least one person on it."))

		before = {
			_get(row, "name") for row in existing_rows if group_key(row) == card.get("origin")
		}
		card_rows = []
		seen_travelers = set()
		guests_changed = False
		for member in members:
			traveler = member.get("traveler") or None
			if traveler and traveler in seen_travelers:
				continue
			seen_travelers.add(traveler)

			row = by_name.get(member.get("name")) if member.get("name") else None
			if row is not None and _get(row, "name") in used:
				row = None
			is_new = row is None
			if is_new:
				row = {}
			else:
				used.add(_get(row, "name"))
			protected = not is_new and is_protected(row)

			for field in spec["shared"]:
				if field not in values or not (is_new or field in changed):
					continue
				if protected and field in MONEY_FIELDS:
					continue
				_set(row, field, values[field] if values[field] != "" else None)
			if not protected:
				_set(row, "traveler", traveler)
				if guests:
					guest = 1 if cint(member.get("guest")) else 0
					if not is_new and cint(_get(row, "guest")) != guest:
						guests_changed = True
					_set(row, "guest", guest)
			_set(row, spec["ref"], (member.get("ref") or "").strip() or None)
			_set(row, "booking_group", card["group"])
			card_rows.append((row, is_new, protected))

		if guests:
			# The people paying for the room first: the page, the checklist and the crew
			# itinerary all read a booking's dates off its first row, and a guest's are
			# fitted to their own nights (fit_guest_stays).
			card_rows.sort(key=lambda item: cint(_get(item[0], "guest")))

		after = {_get(row, "name") for row, is_new, _p in card_rows if not is_new}
		membership_changed = any(is_new for _r, is_new, _p in card_rows) or after != before
		if "cost" in values and ("cost" in changed or membership_changed or guests_changed):
			fixed = sum(flt(_get(row, "cost")) for row, _n, protected in card_rows if protected)
			open_rows = [row for row, _n, protected in card_rows if not protected]
			# A guest pays no share. A room where everyone is a guest splits as usual.
			payers = [row for row in open_rows if not cint(_get(row, "guest"))] or open_rows
			remaining = flt(values.get("cost")) - fixed
			if remaining < 0:
				notes.append(
					_("{0}: the total is less than what is already on an Expense Claim, so nothing more was split.").format(
						card.get("label") or _("A booking")
					)
				)
				remaining = 0
			for row in open_rows:
				_set(row, "cost", 0.0)
			for row, amount in zip(payers, split_even(remaining, len(payers)), strict=False):
				_set(row, "cost", amount)

		rows.extend(row for row, _n, _p in card_rows)

	for row in existing_rows:
		name = _get(row, "name")
		if name in used:
			continue
		if is_protected(row):
			rows.append(row)
			notes.append(
				_("Kept a {0} row for {1}: it is already on an Expense Claim or Vehicle Log.").format(
					table.replace("_", " "), _get(row, "traveler") or _("the crew")
				)
			)
	return rows, notes


def fit_guest_stays(trip):
	"""Give each room guest's row their own nights: the room's dates, cut to the guest's
	:func:`~erpnext_enhancements.travel_management.completeness.stay_window`.

	A guest usually joins for part of a stay — one night in a colleague's room booked for the
	week — and their row is what their itinerary and calendar invite read, so it must not
	say they check in before they have even flown out. Run after every table is merged: the
	window depends on the flights and drives as well as the traveler's dates.

	The room's dates come from its first non-guest row. A room of guests only, a guest with
	no traveler, or a guest whose nights fall outside the room keeps the room's dates.
	"""
	travelers = {_get(t, "employee"): t for t in _get(trip, "travelers") or []}
	rooms = {}
	for row in _get(trip, "accommodations") or []:
		rooms.setdefault(group_key(row), []).append(row)
	for rows in rooms.values():
		host = next((row for row in rows if not cint(_get(row, "guest"))), None)
		if host is None:
			continue
		room_in = to_date(_get(host, "check_in_date"))
		room_out = to_date(_get(host, "check_out_date"))
		if not (room_in and room_out):
			continue
		for row in rows:
			traveler = travelers.get(_get(row, "traveler"))
			if not cint(_get(row, "guest")) or traveler is None:
				continue
			start, end = stay_window(trip, traveler)
			fit_in = max(room_in, start) if start else room_in
			fit_out = min(room_out, end) if end else room_out
			if fit_in >= fit_out:
				fit_in, fit_out = room_in, room_out
			_set(row, "check_in_date", plain(fit_in))
			_set(row, "check_out_date", plain(fit_out))


def merge_mileage(existing_rows, ground_cards, ground_groups_before, trip_start=None):
	"""Keep one Trip Mileage row per Personal Vehicle card: the driver's reimbursable miles.

	Only mileage rows that belong to a Personal Vehicle booking are managed here — rows added
	on the form (no ``booking_group``, or a group that was never a Personal Vehicle card) are
	left exactly as they are.

	Args:
		existing_rows: the trip's current Trip Mileage rows.
		ground_cards: the page's ground-transport cards (already normalized).
		ground_groups_before: group ids of the Personal Vehicle cards before this save, so a
			card deleted on the page takes its mileage row with it.
		trip_start: fallback date for the mileage row when the drive has no pickup time.
	"""
	notes = []
	current = {}
	for card in ground_cards:
		values = card.get("values") or {}
		if values.get("transport_type") != "Personal Vehicle":
			continue
		mileage = card.get("mileage") or {}
		if mileage.get("driver") and flt(mileage.get("distance")) > 0:
			current[card["group"]] = (card, mileage)

	managed = set(ground_groups_before) | set(current)
	rows = []
	done = set()
	for row in existing_rows:
		group = _get(row, "booking_group")
		if not group or group not in managed:
			rows.append(row)
			continue
		if group in done or group not in current:
			if _get(row, "expense_claim"):
				rows.append(row)
				notes.append(_("Kept a mileage row that is already on an Expense Claim."))
			continue
		card, mileage = current[group]
		if not _get(row, "expense_claim"):
			_fill_mileage(row, card, mileage, trip_start)
		rows.append(row)
		done.add(group)

	for group, (card, mileage) in current.items():
		if group in done:
			continue
		row = {"booking_group": group}
		_fill_mileage(row, card, mileage, trip_start)
		rows.append(row)
	return rows, notes


def _fill_mileage(row, card, mileage, trip_start):
	values = card.get("values") or {}
	_set(row, "traveler", mileage.get("driver"))
	_set(row, "date", plain(to_date(values.get("pickup_datetime")) or to_date(trip_start)))
	_set(row, "from_location", values.get("pickup_location") or None)
	_set(row, "to_location", values.get("dropoff_location") or None)
	_set(row, "distance", flt(mileage.get("distance")))


def merge_travelers(existing_rows, travelers):
	"""The crew, in the page's order. Per diem, claim links and reminder stamps are left
	alone: an existing traveler keeps their row, and the page only writes who, when, and
	who leads."""
	by_employee = {_get(row, "employee"): row for row in existing_rows}
	rows = []
	seen = set()
	for traveler in travelers:
		employee = traveler.get("employee")
		if not employee or employee in seen:
			continue
		seen.add(employee)
		row = by_employee.get(employee)
		if row is None:
			row = {"employee": employee}
		_set(row, "is_trip_lead", 1 if cint(traveler.get("is_trip_lead")) else 0)
		_set(row, "from_date", traveler.get("from_date") or None)
		_set(row, "to_date", traveler.get("to_date") or None)
		rows.append(row)
	return rows


def merge_stops(existing_rows, stops):
	"""The schedule. A stop that already produced a Lead or Opportunity is kept even when the
	page drops it — it is that record's provenance."""
	by_name = {_get(row, "name"): row for row in existing_rows if _get(row, "name")}
	used = set()
	rows = []
	notes = []
	for stop in stops:
		row = by_name.get(stop.get("name")) if stop.get("name") else None
		if row is not None and _get(row, "name") in used:
			row = None
		if row is None:
			row = {}
		else:
			used.add(_get(row, "name"))
		for field in STOP_FIELDS:
			if field in stop:
				_set(row, field, stop[field] if stop[field] != "" else None)
		rows.append(row)
	for row in existing_rows:
		if _get(row, "name") not in used and _get(row, "outcome_name"):
			rows.append(row)
			notes.append(
				_("Kept the stop on {0}: a {1} was created from it.").format(
					plain(_get(row, "date")), _get(row, "outcome_doctype") or _("record")
				)
			)
	return rows, notes


def merge_freight(existing_rows, shipments, group_map=None):
	"""The trip's shipments, one row each. A shipment already on an Expense Claim keeps its
	money fields and is kept even when the page drops it — same rule as a booking.

	Every shipment gets a ``booking_group`` of its own, the way a booking card does, so a
	file can belong to it: a shipment that has one keeps it, whatever the page sends, and one
	without — new, or typed on the form — gets the page's id if it is a safe one
	(:func:`normalize_group`) and a fresh one otherwise. Two shipments never share one.
	``group_map`` (optional) is filled with the page's key for each shipment -> the id it was
	stored under: its ``booking_group`` as sent (``new:<n>`` for one not saved yet), or
	``row:<name>`` for a saved row that had none — the key the checklist gave it
	(``completeness.group_key``).
	"""
	by_name = {_get(row, "name"): row for row in existing_rows if _get(row, "name")}
	# A saved shipment's id is its own: a new one may not take it, whatever order they come in.
	taken = {_get(row, "booking_group") for row in existing_rows if _get(row, "booking_group")}
	used = set()
	groups = set()
	rows = []
	notes = []
	for shipment in shipments:
		row = by_name.get(shipment.get("name")) if shipment.get("name") else None
		if row is not None and _get(row, "name") in used:
			row = None
		if row is None:
			row = {}
		else:
			used.add(_get(row, "name"))
		protected = is_protected(row)
		for field in FREIGHT_FIELDS:
			if field == "booking_group" or field not in shipment or (protected and field in MONEY_FIELDS):
				continue
			value = shipment[field]
			_set(row, field, flt(value) if field == "cost" else (value if value != "" else None))

		sent = (shipment.get("booking_group") or "").strip()
		stored = _get(row, "booking_group")
		group = stored or normalize_group(sent)
		while group in groups or (not stored and group in taken):
			group = new_group_id()
		groups.add(group)
		_set(row, "booking_group", group)
		if group_map is not None:
			origin = sent or (f"row:{shipment['name']}" if shipment.get("name") else "")
			# A key two shipments send stays with the one that kept it as its id. A shipment
			# duplicated on the form arrives with its original's id; it is given a new one above,
			# and must not take the original's files with it (the last write used to win, and the
			# original's bill of lading moved to the copy).
			if origin and (origin not in group_map or group == origin):
				group_map[origin] = group
		rows.append(row)
	for row in existing_rows:
		if _get(row, "name") not in used and is_protected(row):
			rows.append(row)
			notes.append(_("Kept a freight shipment that is already on an Expense Claim."))
	return rows, notes


def _file_on_trip(trip):
	"""The real check behind :func:`merge_documents`: a File attached to this trip, and
	whether it is private. Plan a Trip uploads with ``doctype=Travel Trip, docname=<trip>``, so
	its uploads always are attached; a URL typed or pasted from somewhere else is not.

	Returns ``url -> None | bool``: None when no File with that URL is attached to this trip,
	else True only when every such File is private. A public file is served at
	``/files/<its name>`` to anyone, logged in or not, and frappe keeps the uploaded name, so a
	boarding pass there — a name and a PNR, enough to change the booking on the airline's
	site — is one guess away. The page's uploader offers no way to make one public
	(``allow_toggle_private: false``), but frappe's own offers "Set all public" by default."""

	def check(url):
		flags = frappe.get_all(
			"File",
			filters={"file_url": url, "attached_to_doctype": "Travel Trip", "attached_to_name": trip},
			pluck="is_private",
		)
		if not flags:
			return None
		return all(cint(flag) for flag in flags)

	return check


def merge_documents(doc, documents, group_map, crew, file_check=None):
	"""The trip's files, one Trip Document row each: updated by ``name``, added, and dropped
	when the page no longer sends them. Dropping a row leaves its File alone: it is still
	attached to the trip, in the form's sidebar.

	Run after the bookings and the freight are merged, so ``booking_index`` sees their stored
	ids. The page names a file's booking by its own key for the card — the saved id,
	``row:<name>`` for a booking typed on the form, ``new:<n>`` for one not saved yet — and
	``group_map`` (page key -> stored id, from :func:`prepare_cards` and
	:func:`merge_freight`) turns that into the id the booking was stored under in this save.

	Refused (:class:`PlanError`): a file for someone not on the crew, a kind that is not one
	of the options, a row with no file, a file not attached to this trip, a public file, a
	file that is one of the trip's receipts, a booking that is not on the trip, and any file
	at all on a trip that has not been saved (its uploads have nothing to attach to). A file
	is checked when it is new or changed; one already on the row was checked when it got
	there, and a File deleted since must not make the whole trip unsaveable.

	What changed elsewhere since is never a refusal, because the page sends every file on
	every save and a refusal would stop every later save of the trip, not only this file's:
	a file whose booking was removed — on the form, or on the page in this same save —
	becomes a file for the whole trip; a file still pinned to someone taken off the crew on
	the form, and a file that has since become one of the trip's receipts, come off the
	trip's files. The page is told each time, and the File stays attached to the trip.

	Args:
		doc: the Travel Trip, its bookings and freight already merged.
		documents: the page's files — ``{name, title, kind, file, traveler, booking_group}``.
		group_map: page key -> stored group id.
		crew: the employees on the trip.
		file_check: ``url -> None | bool``: None when no File with that URL is attached to
			this trip, else whether it is private; defaults to a database check
			(:func:`_file_on_trip`). The tests pass their own.

	Returns:
		(rows, notes)
	"""
	documents = documents or []
	is_new = doc.is_new() if hasattr(doc, "is_new") else False
	trip = None if is_new else _get(doc, "name")
	if documents and not trip:
		raise PlanError(_("Save the trip before adding files to it."))
	if file_check is None:
		file_check = _file_on_trip(trip)

	index = booking_index(doc)
	receipts = receipt_urls(doc)
	existing = _get(doc, "documents") or []
	by_name = {_get(row, "name"): row for row in existing if _get(row, "name")}
	used = set()
	rows = []
	notes = []

	def receipt_note(title):
		return _(
			"{0} is a receipt on one of this trip's costs, so it is off the trip's files. A receipt stays with its cost, where the trip views never show it."
		).format(title)

	for item in documents:
		row = by_name.get(item.get("name")) if item.get("name") else None
		if row is not None and _get(row, "name") in used:
			row = None
		new_row = row is None
		if new_row:
			row = {}
		else:
			used.add(_get(row, "name"))

		url = str(item.get("file") or "").strip()
		if not url:
			raise PlanError(_("A trip file has no file. Upload it again, or remove it."))
		title = (str(item.get("title") or "").strip() or file_name_of(url))[:140]
		changed_file = new_row or url != str(_get(row, "file") or "").strip()

		kind = str(item.get("kind") or "").strip() or "Other"
		if kind not in DOCUMENT_KINDS:
			raise PlanError(_("{0}: {1} is not a kind of trip file.").format(title, kind))

		traveler = str(item.get("traveler") or "").strip() or None
		if traveler and traveler not in crew:
			if not new_row and traveler == (_get(row, "traveler") or None):
				# Pinned to them before they were taken off the crew on the form, which checks
				# nothing on this tab: dropped, as the page's own crew removal drops it.
				notes.append(
					_(
						"{0} was only for {1}, who is no longer on the trip, so it is off the trip's files. It is still attached to the trip on the full form."
					).format(title, _get(row, "traveler_name") or traveler)
				)
				continue
			raise PlanError(_("{0}: {1} is not on this trip.").format(title, traveler))

		if url in receipts:
			if not changed_file:
				# Became a receipt since (the same content uploaded to a cost, one URL).
				notes.append(receipt_note(title))
				continue
			raise PlanError(
				_(
					"{0} is a receipt on one of this trip's costs. A receipt stays with its cost, where the trip views never show it."
				).format(title)
			)
		if changed_file:
			private = file_check(url)
			if private is None:
				raise PlanError(_("That file is not attached to this trip."))
			if not private:
				raise PlanError(
					_(
						"{0} is public: anyone with the link can open it, without signing in. Upload it again as private."
					).format(title)
				)

		asked = str(item.get("booking_group") or "").strip()
		group = group_map.get(asked, asked) if asked else None
		if group and group not in index:
			stored = None if new_row else _get(row, "booking_group")
			if asked != stored:
				raise PlanError(
					_(
						"{0}: the booking it is on is not on this trip. Put it on another booking, or on the whole trip."
					).format(title)
				)
			notes.append(_("{0} is now a file for the whole trip: its booking was removed.").format(title))
			group = None

		_set(row, "title", title)
		_set(row, "kind", kind)
		_set(row, "file", url)
		_set(row, "traveler", traveler)
		_set(row, "booking_group", group)
		_set(row, "booking_label", _booking_label(index, group) or None)
		rows.append(row)
	# A receipt is never sent to the page (_documents_state), so the page never sends it back:
	# the row it was comes off here, and the page is told why.
	for row in existing:
		if _get(row, "name") not in used and str(_get(row, "file") or "").strip() in receipts:
			notes.append(receipt_note(_get(row, "title") or file_name_of(_get(row, "file"))))
	return rows, notes


def _booking_label(index, group):
	"""What a file's booking is called — "Southwest WN 1422", the hotel, the rental supplier,
	"Carrier TRACKING" — read from the booking as it is now."""
	if not group or group not in index:
		return ""
	table, rows = index[group]
	return booking_label(table, rows[0])


def poi_geolocation(lat, lng):
	"""The GeoJSON a Travel POI stores, in the shape travel_poi.js writes and
	``api/travel.py _poi_latlng`` reads. ``None`` without a usable point."""
	try:
		lat, lng = float(lat), float(lng)
	except (TypeError, ValueError):
		return None
	if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
		return None
	return json.dumps(
		{
			"type": "FeatureCollection",
			"features": [
				{"type": "Feature", "properties": {}, "geometry": {"type": "Point", "coordinates": [lng, lat]}}
			],
		}
	)


def prepare_cards(cards):
	"""Give every card a storable group id, remembering the key it was loaded under."""
	prepared = []
	for card in cards or []:
		card = dict(card)
		card["origin"] = card.get("group")
		card["group"] = normalize_group(card.get("group"))
		prepared.append(card)
	return prepared


# --------------------------------------------------------------------------- reading


def _room_address(value, cache):
	"""A room card's address line: the street address, never the Address record's name the row
	holds (``address`` is fetched from the hotel's primary address, a Link, so the card showed
	"Harborview Suites-Billing" under the hotel from v1.520.0 to 2026-09-27). Resolved by
	``api.travel._address_text``, which returns a value no Address is named as it is. Imported
	late, as :func:`_viewer` does; if that import fails the value is shown as stored."""
	raw = str(value or "").strip()
	if not raw:
		return ""
	try:
		from erpnext_enhancements.api.travel import _address_text
	except Exception:
		return raw
	return _address_text(raw, cache) or ""


def _cards(doc, table, mileage_by_group, addresses=None):
	spec = BOOKING_TABLES[table]
	groups = {}
	for row in doc.get(table) or []:
		groups.setdefault(group_key(row), []).append(row)

	cards = []
	for key, rows in groups.items():
		# A guest's dates are their own nights, not the room's (fit_guest_stays).
		first = next((row for row in rows if not cint(_get(row, "guest"))), rows[0])
		card = {
			"group": key,
			"values": {field: plain(_get(first, field)) for field in spec["shared"]},
			"members": [
				dict(
					{
						"name": row.name,
						"traveler": row.traveler or "",
						"ref": _get(row, spec["ref"]) or "",
						"protected": is_protected(row),
					},
					**({"guest": cint(_get(row, "guest"))} if spec.get("guests") else {}),
				)
				for row in rows
			],
			"protected": any(is_protected(row) for row in rows),
		}
		card["values"]["cost"] = sum(flt(row.cost) for row in rows)
		card["values"]["billable"] = cint(_get(first, "billable"))
		if table == "accommodations":
			# Read-only: fetched from the hotel Supplier's primary address on save, as that
			# Address's name; shown as its street address. The page never sends it back.
			card["address"] = _room_address(_get(first, "address"), addresses)
		if table == "ground_transport" and first.transport_type == "Personal Vehicle":
			mileage = mileage_by_group.get(key)
			card["mileage"] = (
				{
					"driver": mileage.traveler,
					"distance": flt(mileage.distance),
					"claimed": bool(mileage.expense_claim),
				}
				if mileage
				else {"driver": "", "distance": 0}
			)
		cards.append(card)
	return cards


def get_state(doc):
	"""The whole trip in the page's shape, plus its checklist."""
	# Each room's Address read once, however many rooms name it (``_room_address``).
	addresses = {}
	mileage_by_group = {}
	for row in doc.get("mileage") or []:
		if row.booking_group and row.booking_group not in mileage_by_group:
			mileage_by_group[row.booking_group] = row

	# A stop's Place is a Travel POI, named by hash; the page shows its title.
	poi_ids = sorted({row.location for row in doc.get("itinerary") or [] if row.location})
	poi_titles = (
		{
			p.name: p.poi_name
			for p in frappe.get_all(
				"Travel POI", filters={"name": ["in", poi_ids]}, fields=["name", "poi_name"]
			)
		}
		if poi_ids
		else {}
	)

	return {
		"name": doc.name if not doc.is_new() else None,
		"modified": str(doc.modified) if doc.modified else None,
		"status": doc.status,
		"trip": {field: plain(doc.get(field)) for field in TRIP_FIELDS},
		"travelers": [
			{
				"name": row.name,
				"employee": row.employee,
				"employee_name": row.employee_name or row.employee,
				"is_trip_lead": cint(row.is_trip_lead),
				"from_date": plain(row.from_date),
				"to_date": plain(row.to_date),
			}
			for row in doc.get("travelers") or []
		],
		"bookings": {table: _cards(doc, table, mileage_by_group, addresses) for table in BOOKING_TABLES},
		"freight": [
			dict(
				{field: plain(_get(row, field)) for field in FREIGHT_FIELDS},
				name=row.name,
				cost=flt(row.cost),
				billable=cint(row.billable),
				traveler=row.traveler or "",
				protected=is_protected(row),
			)
			for row in doc.get("freight") or []
		],
		"stops": [
			{
				"name": row.name,
				"date": plain(row.date),
				"time": plain(row.time),
				"end_time": plain(_get(row, "end_time")),
				"activity_description": row.activity_description,
				"related_party_doctype": row.related_party_doctype,
				"related_party_name": row.related_party_name,
				"location": row.location,
				"location_title": poi_titles.get(row.location) or row.location or "",
				"outcome_name": row.outcome_name,
			}
			for row in doc.get("itinerary") or []
		],
		"documents": _documents_state(doc),
		# Paperwork included, as data (check "documents"); the page counts it apart from the
		# rest (completeness.counted_gaps / files_not_attached), never in a badge or a total.
		"gaps": find_gaps(doc),
	}


def _documents_state(doc):
	"""The trip's files for the page. ``traveler`` "" is everyone (on the booking, or the whole
	crew); ``booking_group`` "" is the whole trip — including a file whose booking has been
	removed since, so the page shows it where the next save will put it. ``booking_label`` is
	read from the booking as it is now. Not money: a row naming one of the trip's receipts
	(``completeness.receipt_urls``) is left out, and the next save takes it off the trip's
	files with a note (:func:`merge_documents`)."""
	index = booking_index(doc)
	receipts = receipt_urls(doc)
	out = []
	for row in doc.get("documents") or []:
		url = str(_get(row, "file") or "")
		if url.strip() in receipts:
			continue
		group = document_group(row, index)
		out.append(
			{
				"name": _get(row, "name"),
				"title": _get(row, "title") or file_name_of(url),
				"kind": _get(row, "kind") or "Other",
				"file": url,
				"traveler": _get(row, "traveler") or "",
				"booking_group": group or "",
				"booking_label": (_booking_label(index, group) or _get(row, "booking_label") or "")
				if group
				else "",
				"file_name": file_name_of(url),
				"is_image": is_image_file(url),
			}
		)
	return out


def _default_company(companies=None):
	if companies is None:
		companies = frappe.get_all("Company", pluck="name", order_by="name asc")
	return (
		frappe.defaults.get_user_default("Company")
		or frappe.defaults.get_global_default("company")
		or (companies[0] if companies else None)
	)


def _lookups():
	meta = frappe.get_meta("Travel Trip")
	companies = frappe.get_all("Company", pluck="name", order_by="name asc")
	default_company = _default_company(companies)
	settings = frappe.get_cached_doc("Travel Settings")
	return {
		# get_all, not get_list: a crew member's Employee user permission would otherwise
		# show them only themselves. Names and titles only, and only to someone allowed to
		# plan a trip — the same names the form's Traveler link already offers them.
		"employees": frappe.get_all(
			"Employee",
			filters={"status": "Active"},
			fields=["name", "employee_name", "designation"],
			order_by="employee_name asc",
		),
		"companies": companies,
		"default_company": default_company,
		"currency": frappe.db.get_value("Company", default_company, "default_currency")
		if default_company
		else None,
		"travel_types": [o for o in (meta.get_field("travel_type").options or "").split("\n") if o],
		"travel_for_doctypes": list(TRAVEL_FOR_DOCTYPES),
		"related_party_doctypes": list(RELATED_PARTY_DOCTYPES),
		"mileage_rate": flt(settings.mileage_rate),
		"unbooked_transport": sorted(UNBOOKED_TRANSPORT),
	}


def _check_not_stale(doc, modified):
	if modified and str(doc.modified) != str(modified):
		frappe.throw(
			_("This trip was changed somewhere else since you opened it. Reload to see the latest, then carry on."),
			title=_("Trip out of date"),
		)


def _copied_from(trip):
	"""The trip a first save says it was copied from, when it is still there and this user may
	read it; otherwise None. A trip deleted since the copy was made, or one this user may not
	see, is simply not recorded: the copy is a trip of its own either way, and a first save is
	never refused over where it came from."""
	trip = trip.strip() if isinstance(trip, str) else ""
	if not trip or not frappe.db.exists("Travel Trip", trip):
		return None
	return trip if frappe.has_permission("Travel Trip", "read", doc=trip) else None


# --------------------------------------------------------------------------- copying a trip

#: Every Date and Datetime the page writes: the trip's days, each person's own days, a
#: booking's times and dates, a shipment's windows, a stop's day. A copy moves them all by the
#: days between the two trips' first days (:func:`shift_date`). A time of day on its own (a
#: room's check-in time, when a stop starts and ends) is the same on the new day, so no Time
#: field is here. ``tests/test_travel_planner.py`` checks this list against the doctypes.
DATED_FIELDS = frozenset(
	{
		"start_date",
		"end_date",
		"from_date",
		"to_date",
		"departure_time",
		"arrival_time",
		"check_in_date",
		"check_out_date",
		"pickup_datetime",
		"arrival_datetime",
		"return_datetime",
		"pickup_from",
		"pickup_to",
		"delivery_from",
		"delivery_to",
		"date",
	}
)

#: How many trips "Copy a past trip" lists.
COPYABLE_TRIPS = 50

#: How many of a trip's copies its copy screen names (:func:`copies_of`). Copies still ahead or
#: under way only, so more than a couple at once would be unusual.
COPIES_SHOWN = 10


def shift_date(value, days):
	"""``value``, a date or a datetime (as text or not), moved by ``days`` whole days, with its
	time of day left exactly as it was.

	Only the date part moves, and the rest of the text is kept character for character. A flight
	at 7:05 AM is still at 7:05 AM on its new day, whatever the clocks did between the two trips:
	frappe stores the site's local wall time, which is what the office typed and what the crew
	reads. A datetime at midnight, which is how the page stores a flight or drive with a day and
	no time yet, is still at midnight rather than 11 PM the day before. A value that is blank or
	not a date comes back unchanged."""
	if value is None or value == "":
		return value
	text = plain(value) if isinstance(value, date) else str(value)
	try:
		day = date.fromisoformat(text[:10])
	except ValueError:
		return value
	return (day + timedelta(days=days)).isoformat() + text[10:]


def _moved(values, fields, days):
	"""``values`` for ``fields``, each date and datetime among them moved by ``days``."""
	return {
		field: shift_date(values.get(field), days) if field in DATED_FIELDS else values.get(field)
		for field in fields
	}


def _flag(value, default=True):
	"""A yes/no argument as the desk sends it: 1/0, "1"/"0", true/false or "true"/"false".
	``frappe.call`` posts a JavaScript ``true`` as the text "true", which ``cint`` reads as 0."""
	if value is None or value == "":
		return default
	if isinstance(value, str):
		return value.strip().lower() not in ("0", "false", "no", "off", "null", "none")
	return bool(cint(value))


def _copy_card(card, table, key, days, crew):
	"""One booking card of a copy: the booking's shared details on the new dates, and the same
	people, those still on the crew.

	Nothing the old booking was comes over: no row names (every row is new, so
	:func:`merge_bookings` writes it in full and gives the booking an id of its own), no
	confirmation numbers, no cost and nobody who paid. A row pinned to nobody (typed on the
	form) was everyone's, so it seats the whole crew: the page cannot write a row for nobody.
	Every shared field and the cost are marked changed, as the page's own ``new_card`` marks
	them."""
	spec = BOOKING_TABLES[table]
	old = card.get("values") or {}
	values = _moved(old, spec["shared"], days)
	values.update(cost=0, billable=cint(old.get("billable")), paid_by="", paid_by_traveler="")
	members = []
	seated = set()
	for member in card.get("members") or []:
		named = member.get("traveler") or ""
		for person in [named] if named else crew:
			if person not in crew or person in seated:
				continue
			seated.add(person)
			seat = {"name": None, "traveler": person, "ref": "", "protected": False}
			if spec.get("guests"):
				seat["guest"] = cint(member.get("guest")) if named else 0
			members.append(seat)
	copy = {
		"group": key,
		"values": values,
		"members": members,
		"protected": False,
		"changed": [*spec["shared"], "cost"],
	}
	if "address" in card:
		copy["address"] = card["address"]
	if "mileage" in card:
		# The same drive is the same distance. The claim was the old trip's.
		mileage = card.get("mileage") or {}
		copy["mileage"] = {
			"driver": mileage.get("driver") if mileage.get("driver") in crew else "",
			"distance": flt(mileage.get("distance")),
			"claimed": False,
		}
	return copy


def _as_rows(state):
	"""A page state as the rows the checklist reads: one per person on each card, as
	:func:`merge_bookings` will store them. ``completeness`` reads plain dicts, so a copy opens
	with the gaps its first save will show. A guest's row keeps the room's dates here, which the
	save narrows to the guest's own nights (:func:`fit_guest_stays`); that changes no gap, because
	a bed is only asked for on the nights inside that same window."""
	trip = dict(state["trip"])
	trip["travelers"] = [dict(person) for person in state["travelers"]]
	for table, spec in BOOKING_TABLES.items():
		trip[table] = [
			dict(
				card["values"],
				name=None,
				booking_group=card["group"],
				traveler=member.get("traveler") or None,
				guest=cint(member.get("guest")),
				**{spec["ref"]: member.get("ref") or None},
			)
			for card in state["bookings"][table]
			for member in card["members"]
		]
	trip["freight"] = [dict(item) for item in state["freight"]]
	trip["documents"] = []
	return trip


def copy_state(state, start_date, keep_crew=True, active=None):
	"""A new trip, not saved yet, in :func:`get_state`'s shape: ``state`` (a saved trip's) with
	every date moved so the trip begins on ``start_date``. What :func:`copy_plan` returns. Pure,
	so the tests run it without a site.

	What comes over is the job's pattern: the trip's purpose, type, company, what it is for, its
	description and billable flag; the crew and each person's own days; every flight, room and
	drive with its details, the same people on it and a guest still a guest; a personal drive's
	driver and distance; every shipment with its carrier, contents, addresses and windows; and
	the schedule. Every date and datetime moves by the same number of days, with its time of
	day unchanged (:func:`shift_date`).

	What stays behind is what belonged to the old trip: each person's confirmation number, a
	shipment's tracking number, every cost, who paid, whether a drive's mileage was claimed,
	every row's name, the booking and shipment ids (each card and shipment is keyed
	``new:<n>`` until the first save gives it one), the Lead or Opportunity a stop produced,
	and the trip's files. Receipts, claims and per diem are not in a page state at all.

	Args:
		state: :func:`get_state` of the trip being copied.
		start_date: the new trip's first day, a ``date``.
		keep_crew: bring the same people. Without them, every booking has nobody on it until the
			office ticks someone (the page will not save a booking with nobody on it), a
			shipment goes to the whole crew and a personal drive has no driver.
		active: the employees who can still travel (the active ones). Anyone else on the old
			crew is left off, and off every booking: the page's crew step lists only active
			employees, so it could not take them off. None keeps everyone. While anyone is
			left on the crew, a booking that was only for people left off is dropped, and a
			personal drive whose driver was left off is driven by the first person still on
			it: the page refuses either on its first step, where neither can be reached, so the
			copy could never be saved. Both are said in ``notes``. With nobody left on the crew
			the bookings wait for the people ticked, as without ``keep_crew``.
	"""
	source = state.get("trip") or {}
	first = to_date(source.get("start_date"))
	days = (start_date - first).days if first else 0

	trip = _moved(source, TRIP_FIELDS, days)
	trip["start_date"] = start_date.isoformat()
	trip["billable"] = cint(source.get("billable"))

	travelers = []
	if keep_crew:
		for person in state.get("travelers") or []:
			employee = person.get("employee")
			if not employee or (active is not None and employee not in active):
				continue
			if any(t["employee"] == employee for t in travelers):
				continue
			travelers.append(
				{
					"name": None,
					"employee": employee,
					"employee_name": person.get("employee_name") or employee,
					"is_trip_lead": 1 if cint(person.get("is_trip_lead")) else 0,
					"from_date": shift_date(person.get("from_date"), days),
					"to_date": shift_date(person.get("to_date"), days),
				}
			)
		if travelers and not any(t["is_trip_lead"] for t in travelers):
			travelers[0]["is_trip_lead"] = 1
	crew = [t["employee"] for t in travelers]

	count = 0

	def new_key():
		nonlocal count
		count += 1
		return f"new:{count}"

	names = {
		person.get("employee"): person.get("employee_name") or person.get("employee")
		for person in state.get("travelers") or []
	}
	notes = []
	bookings = {}
	for table in BOOKING_TABLES:
		bookings[table] = []
		for card in (state.get("bookings") or {}).get(table) or []:
			copied = _copy_card(card, table, None, days, crew)
			if crew:
				if not copied["members"]:
					# Booked only for people who have left. The page would refuse it ("Every booking
					# needs at least one person ticked") on its first step, where no booking can be
					# reached to fix it — the copy could never be saved — and seating the rest of
					# the crew on it would give each of them a second room or a second seat.
					left = [
						names.get(m.get("traveler")) or m.get("traveler") for m in card.get("members") or []
					]
					notes.append(
						_("{0} was only for {1}, who can no longer travel, so it is not on the copy.").format(
							_copy_label(table, copied["values"]), ", ".join(x for x in left if x)
						)
					)
					continue
				mileage = copied.get("mileage")
				if mileage and not mileage["driver"] and mileage["distance"] > 0:
					# A personal drive whose driver has left: the page refuses a distance with no
					# driver ("Say who is driving the personal vehicle"), and the drive is on a step
					# behind that refusal. The first person still on it drives, and the office is
					# told so.
					mileage["driver"] = copied["members"][0]["traveler"]
					notes.append(
						_("{0} now drives on {1}: whoever drove it before can no longer travel.").format(
							names.get(mileage["driver"]) or mileage["driver"],
							_copy_label(table, copied["values"], lower=True),
						)
					)
			copied["group"] = new_key()
			bookings[table].append(copied)

	freight = []
	for shipment in state.get("freight") or []:
		item = _moved(shipment, FREIGHT_FIELDS, days)
		receiver = shipment.get("traveler") or ""
		item.update(
			name=None,
			booking_group=new_key(),
			tracking_number="",
			cost=0,
			billable=cint(shipment.get("billable")),
			paid_by="",
			paid_by_traveler="",
			traveler=receiver if receiver in crew else "",
			protected=False,
		)
		freight.append(item)

	stops = []
	for stop in state.get("stops") or []:
		copied = _moved(stop, STOP_FIELDS, days)
		copied.update(
			name=None,
			location_title=stop.get("location_title") or "",
			outcome_name=None,
		)
		stops.append(copied)

	copy = {
		"name": None,
		"modified": None,
		"status": "Planning",
		"can_write": True,
		"trip": trip,
		"travelers": travelers,
		"bookings": bookings,
		"freight": freight,
		"stops": stops,
		"documents": [],
		# What the copy left off or changed because someone on the old crew has left, for the
		# page's "Copied" message. Not part of the trip: it is never sent back.
		"notes": notes,
	}
	copy["gaps"] = find_gaps(_as_rows(copy))
	return copy


def _copy_label(table, values, lower=False):
	"""A booking of a copy in words: "The flight Delta DL 9", "The room at Hilton", "The Personal
	Vehicle drive" (``lower``: "the …", inside a sentence)."""
	name = booking_label(table, values)
	if table == "flights":
		text = _("The flight {0}").format(name) if name else _("A flight")
	elif table == "accommodations":
		text = _("The room at {0}").format(name) if name else _("A room")
	else:
		text = _("The {0} drive").format(name) if name else _("A drive")
	return text[:1].lower() + text[1:] if lower else text


# --------------------------------------------------------------------------- endpoints


def _viewer():
	"""Who is looking: ``is_coordinator`` and ``viewer_employee`` (the session user's
	Employee, or None). The Review step offers "Email everyone their itinerary" to a
	coordinator and "Email me my itinerary" to anyone else on the crew — the send endpoint
	lets a non-coordinator email only themselves, so the everyone button always failed for
	them. The page shows neither button until it has been told, so ``get_plan`` and
	``save_plan`` must both keep reporting this. Imported late: ``api.travel`` needs far more
	of frappe than this module's bench-free test stub provides.

	Also ``sheet_available``, for the Review step's "Print the trip sheet", reported here so both
	answers carry it: whether the Trip Sheet print format exists (``api.travel._sheet_available``).
	Until it does, a link to it prints frappe's Standard format, costs included."""
	from erpnext_enhancements.api.travel import _is_coordinator, _session_employee, _sheet_available

	return {
		"is_coordinator": _is_coordinator(),
		"viewer_employee": _session_employee() or None,
		"sheet_available": _sheet_available(),
	}


@frappe.whitelist()
def get_plan(trip=None, copies=0):
	"""Bootstrap the page: the trip (if one is named) and the pick-lists it needs.

	``copies``: the copy screen also asks for the trip's copies still ahead or under way
	(:func:`copies_of`), answered as ``copies``. Nothing else asks, so no other load pays for
	the query.
	"""
	if trip:
		doc = frappe.get_doc("Travel Trip", trip)
		doc.check_permission("read")
		state = get_state(doc)
		state["can_write"] = bool(doc.has_permission("write"))
		state.update(_viewer())
	else:
		if not frappe.has_permission("Travel Trip", "create"):
			frappe.throw(_("You are not allowed to plan trips."), frappe.PermissionError)
		state = None
	answer = {"state": state, "lookups": _lookups()}
	if trip and _flag(copies, default=False):
		answer["copies"] = copies_of(doc.name)
	return answer


def copies_of(trip):
	"""The trips copied from ``trip`` (their ``copied_from``) that are still ahead or under way,
	the soonest first: what the copy screen names before a second copy is made, so a reload or a
	colleague's copy is not forgotten. A finished copy is history, not a duplicate in the making,
	so it is left off. ``get_list``, so only the copies this user can see. No money."""
	return frappe.get_list(
		"Travel Trip",
		filters={"copied_from": trip, "status": ["in", ["Planning", "Booked", "In Progress"]]},
		fields=["name", "purpose", "status", "start_date", "end_date"],
		order_by="start_date asc",
		limit_page_length=COPIES_SHOWN,
	)


@frappe.whitelist()
def get_recent_plans():
	"""The landing list: trips this user can see that are still ahead or under way."""
	return frappe.get_list(
		"Travel Trip",
		filters={"status": ["in", ["Planning", "Booked", "In Progress"]]},
		fields=["name", "purpose", "status", "travel_type", "start_date", "end_date"],
		order_by="start_date asc",
		limit_page_length=30,
	)


@frappe.whitelist()
def get_copyable_trips():
	"""The landing's "Copy a past trip" list: the trips this user can see, newest first, whatever
	their status (the trip worth copying has usually finished). ``get_list``, so it is scoped
	the way every other list of trips is. No money: names, dates and what each trip was for."""
	return frappe.get_list(
		"Travel Trip",
		fields=[
			"name",
			"purpose",
			"status",
			"start_date",
			"end_date",
			"travel_for_doctype",
			"travel_for_name",
		],
		order_by="start_date desc",
		limit_page_length=COPYABLE_TRIPS,
	)


@frappe.whitelist()
def copy_plan(trip, start_date, keep_crew=1):
	"""A new trip like ``trip`` that starts on ``start_date``: "Plan another trip like this one".

	Nothing is saved here. The page opens the answer as a new trip not saved yet, the way it
	opens a blank one, and its first save creates the trip through :func:`save_plan`, where
	every row is new and the Travel Trip controller checks the whole trip. What comes over and
	what stays behind is :func:`copy_state`'s.

	Needs read permission on ``trip`` and create permission on Travel Trip.

	Args:
		trip: the Travel Trip to copy, in any status.
		start_date: the new trip's first day. Every date moves by the days between the two trips'
			first days.
		keep_crew: bring the same people (the default). "0" or "false" leaves them behind.

	Returns:
		``{state, lookups, copied_from}``: ``state`` in :func:`get_state`'s shape, with no name.
	"""
	if not frappe.has_permission("Travel Trip", "create"):
		frappe.throw(_("You are not allowed to plan trips."), frappe.PermissionError)
	source = frappe.get_doc("Travel Trip", trip)
	source.check_permission("read")
	try:
		start = to_date(start_date)
	except (TypeError, ValueError):
		start = None
	if not start:
		frappe.throw(_("Pick the new trip's first day."))
	lookups = _lookups()
	active = {_get(employee, "name") for employee in lookups.get("employees") or []}
	state = copy_state(get_state(source), start, keep_crew=_flag(keep_crew), active=active)
	return {"state": state, "lookups": lookups, "copied_from": source.name}


@frappe.whitelist(methods=["POST"])
def place_to_poi(label, address=None, latitude=None, longitude=None):
	"""The Travel POI for a place chosen on the page's Schedule step — found, or made.

	A stop's Place links to a Travel POI, and the page's Place box searches Google (places
	and addresses, through the same component the Address form uses). A pick becomes a
	POI: one with exactly this name is reused, so picking "The Home Depot, South Power
	Road, Mesa" on two trips does not make two, and a new one is created with the point
	Google returned, which the trip map and ``/itinerary`` plot without a geocode. A name
	typed without picking anything arrives here too, with no point.

	The name is Google's full suggestion text, not the bare business name: there are
	dozens of "The Home Depot"s, and a lookup by that alone would reuse the wrong one.
	"""
	if not (label or "").strip():
		frappe.throw(_("Give the place a name."))
	return find_or_create_poi(label, address, latitude, longitude)


def find_or_create_poi(label, address=None, latitude=None, longitude=None):
	label = (label or "").strip()[:140]
	# order_by explicitly: a bare get_value returns the NEWEST match.
	existing = frappe.db.get_value("Travel POI", {"poi_name": label}, "name", order_by="creation asc")
	if existing:
		return {"name": existing, "poi_name": label}
	poi = frappe.get_doc(
		{
			"doctype": "Travel POI",
			"poi_name": label,
			"notes": (address or "").strip() or None,
			"geolocation": poi_geolocation(latitude, longitude),
		}
	)
	poi.insert()
	return {"name": poi.name, "poi_name": poi.poi_name}


@frappe.whitelist(methods=["POST"])
def save_plan(plan, trip=None, modified=None):
	"""Create or update a Travel Trip from the page's state and return the fresh state.

	Args:
		plan: JSON — ``{trip, status, travelers, bookings: {table: [card]}, freight, stops,
			documents, copied_from}``. Every key is optional except on a first save, which needs
			the trip and the crew; a first save can carry no files (:func:`merge_documents`).
			``copied_from`` is read on a first save only (:func:`_copied_from`).
		trip: the Travel Trip to update; omitted on the first save.
		modified: the ``modified`` the page loaded. A mismatch is refused.
	"""
	plan = frappe.parse_json(plan) or {}
	if trip:
		doc = frappe.get_doc("Travel Trip", trip)
		doc.check_permission("write")
		_check_not_stale(doc, modified)
	else:
		doc = frappe.new_doc("Travel Trip")
		# A copy of a past trip (copy_plan) says which trip, on its first save and never again:
		# what the copy screen lists (copies_of), so a reload still knows a copy was made.
		doc.copied_from = _copied_from(plan.get("copied_from"))

	try:
		notes = apply_plan(doc, plan)
	except PlanError as exc:
		frappe.throw(str(exc))

	if doc.is_new():
		doc.insert()
	else:
		doc.save()

	state = get_state(doc)
	state["can_write"] = True
	state["notes"] = notes
	# The page adopts this state in place of the one get_plan gave it; without these the
	# Review step would forget who is looking after the first save.
	state.update(_viewer())
	return state


def apply_plan(doc, plan):
	"""Write the page's state onto ``doc`` (unsaved). Returns notes for the page."""
	notes = []
	trip = plan.get("trip") or {}
	for field in TRIP_FIELDS:
		if field not in trip:
			continue
		value = trip[field]
		if field == "billable":
			value = 1 if cint(value) else 0
		elif value == "":
			value = None
		doc.set(field, value)
	# A new trip the page already filled from its job names that job ("<doctype>::<name>"), so the
	# controller's before_insert adds only the job-site stop and a blank the person made here stays
	# blank (trip_prefill.PREFILL_OFFERED, v1.884.0). Not a field: it is stored nowhere.
	offered = trip.get("job_prefill")
	if offered and (doc.is_new() if hasattr(doc, "is_new") else False):
		doc.set("__job_prefill", str(offered))
	if not doc.company:
		doc.company = _default_company()

	status = plan.get("status")
	if status in PAGE_STATUSES:
		doc.status = status

	if "travelers" in plan:
		_replace_table(doc, "travelers", merge_travelers(doc.get("travelers") or [], plan["travelers"]))

	crew = {row.employee for row in doc.get("travelers") or []}
	bookings = plan.get("bookings") or {}
	ground_before = {
		group_key(row)
		for row in doc.get("ground_transport") or []
		if row.transport_type == "Personal Vehicle"
	}
	# The page's key for each booking card and shipment -> the id it is stored under after
	# this save: what a file's booking_group arrives as, and what it must be stored as.
	group_map = {}
	for table in BOOKING_TABLES:
		if table not in bookings:
			continue
		cards = prepare_cards(bookings[table])
		group_map.update((card["origin"], card["group"]) for card in cards if card.get("origin"))
		for card in cards:
			for member in card.get("members") or []:
				if member.get("traveler") and member["traveler"] not in crew:
					frappe.throw(
						_("{0} is on a booking but is not in the crew. Add them on the Crew step first.").format(
							member["traveler"]
						)
					)
		rows, table_notes = merge_bookings(doc.get(table) or [], cards, table)
		_replace_table(doc, table, rows)
		notes.extend(table_notes)
		if table == "ground_transport":
			mileage, mileage_notes = merge_mileage(
				doc.get("mileage") or [], cards, ground_before, doc.start_date
			)
			_replace_table(doc, "mileage", mileage)
			notes.extend(mileage_notes)
	# After every table: a guest's nights depend on the flights and drives too.
	fit_guest_stays(doc)

	if "freight" in plan:
		for shipment in plan["freight"]:
			if shipment.get("traveler") and shipment["traveler"] not in crew:
				frappe.throw(
					_("{0} receives a shipment but is not in the crew. Add them on the Crew step first.").format(
						shipment["traveler"]
					)
				)
		rows, freight_notes = merge_freight(doc.get("freight") or [], plan["freight"], group_map)
		_replace_table(doc, "freight", rows)
		notes.extend(freight_notes)

	if "stops" in plan:
		# A place typed on the Schedule step without picking a Google suggestion still
		# has to become a Travel POI: the stop's Place is a Link.
		for stop in plan["stops"]:
			text = (stop.get("location_text") or "").strip()
			if text and not stop.get("location"):
				stop["location"] = find_or_create_poi(text)["name"]
		rows, stop_notes = merge_stops(doc.get("itinerary") or [], plan["stops"])
		_replace_table(doc, "itinerary", rows)
		notes.extend(stop_notes)

	if "documents" in plan:
		# Last: a file names its booking by the page's key, which only means something once
		# the bookings and the freight have their stored ids.
		rows, document_notes = merge_documents(doc, plan["documents"], group_map, crew)
		_replace_table(doc, "documents", rows)
		notes.extend(document_notes)
	return notes


def _replace_table(doc, fieldname, rows):
	doc.set(fieldname, [])
	for row in rows:
		doc.append(fieldname, row)
	for idx, row in enumerate(doc.get(fieldname), 1):
		row.idx = idx
