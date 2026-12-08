"""A new Travel Trip filled in from its job: the Project and the Opportunity it came from (v1.884.0).

The operations manager, 2026-12-08: "When creating a new travel trip, I'd also like it to pull as
much information from the Project and Opportunity as it can reasonably fill in."

A trip is tied to its job by **Travel For** (``travel_for_doctype`` / ``travel_for_name``). When that
is a Project or an Opportunity and the trip is new, :func:`build_prefill` works out:

* **What it is for** (``purpose``): the Project Name, or the Opportunity Name.
* **Company**: the job's.
* **First and last day**: the first of these windows that starts today or later. The event
  schedule (Delivery, Setup, Event, Take-down, earliest to latest), then the requested Project
  Start/End Date, then ERPNext's Expected Start/End Date. A window that has already started is
  passed over, and with none left the dates stay blank. A trip dated in the past would be moved
  to In Progress or Completed by the next morning's ``tasks.auto_advance_trip_statuses``.
* **Who's going**: the Project's Technical Lead first (the trip lead), then the crew booked on
  its unfinished Tasks (each Task's crew lead first), active Employees only. The Project Owner
  goes only when nobody else would. An Opportunity has no crew yet, so its trips start with
  nobody.
* **Notes for the crew** (``trip_description``): the job, the site address, the site contact
  (name, phone, email), each scheduled time with its notes, and the scheduling notes. Never a
  price: the crew reads its trips, and the deal's amount is not theirs to read.
* **A job-site stop**: one itinerary row on the first day, at a Travel POI (category Job Site)
  for the site's address and point, tied to the job.

The Project's own value comes first, then its Opportunity's: a field the Project left blank is
read from the deal. The site is the Project's typed PROJECT ADDRESS, then its Primary Address,
then its Customer / Lead Address, then the Opportunity's Primary Address. The point is the
Project's geocoded site (``custom_site_latitude`` / ``custom_site_longitude``), then the Address's.

**Never over a value a person typed.** Each field is filled only while it is blank. The two
dates go together, only when both are blank. Travelers are added only to a trip with nobody on
it, and the job-site stop only to an empty itinerary. A copy of a past trip (``copied_from``) is
left as the copy screen made it.

**Nor over a blank a person made.** The form and the page fill their blanks as soon as the job is
picked, and then the person may empty one on purpose. Each says so on save by sending
``__job_prefill`` (:data:`PREFILL_OFFERED`) set to the job it filled from, and for that job
:func:`apply_to_doc` adds only the job-site stop, which neither screen adds. Changing the job on
either screen replaces what the last answer filled and nobody has touched since, so a trip moved
from one Project to another does not keep the first one's days and crew.

**Only from a job the person may read** (the v1.884.0 review). :func:`get_trip_prefill` refuses a
job its caller cannot read, :func:`apply_to_doc` fills nothing from one, and :func:`job_facts`
reads a Project's Opportunity only for someone who may read that too
(:func:`may_read`). A Projects User reads Projects and not deals.

Three ways in, one rule:

* the Travel Trip form, when Travel For is picked (``public/js/travel_trip.js``, through
  :func:`get_trip_prefill`);
* the Plan a Trip page, when "Which job is it for?" is picked (same endpoint);
* the controller's ``before_insert`` (:func:`apply_to_doc`), for every other insert. A trip
  made from the Project's Connections "+" arrives with ``project`` set and Travel For blank, and
  ``validate`` blanks ``project`` unless Travel For is a Project, so the link was lost on save.
  :func:`apply_to_doc` adopts it as Travel For first.
"""

import html
import re
from datetime import date, datetime

import frappe
from frappe import _

#: The Travel For doctypes a trip is filled from. A Lead or a Customer is not a job.
PREFILL_DOCTYPES = ("Project", "Opportunity")

#: The scheduled on-site times an event or rental job carries (both doctypes), in the order they
#: happen: (datetime field, its notes field, label).
EVENT_TIMES = (
	("custom_delivery_date_time", "custom_delivery_date_time_notes", "Delivery"),
	("custom_setup_date_time", "custom_setup_date_time_notes", "Setup"),
	("custom_event_date_time", "custom_event_date_time_notes", "Event"),
	("custom_take_down_date_time", "custom_take_down_date_time_notes", "Take-down"),
)

#: Read from the Project, else from its Opportunity, under the same name on both.
SHARED_FIELDS = (
	"company",
	"custom_project_start_date",
	"custom_project_end_date",
	"custom_notes_for_scheduling",
	*(field for pair in EVENT_TIMES for field in pair[:2]),
)

#: What each job record is read for. ``api.travel._record`` asks only for the fields this site's
#: doctype has, so a field a migrate has not added yet reads as blank rather than failing.
JOB_FIELDS = {
	"Project": (
		"project_name",
		"customer",
		"custom_opportunity",
		"expected_start_date",
		"expected_end_date",
		"custom_technical_lead",
		"custom_project_owner",
		"custom_project_address",
		"primary_address",
		"custom_customer__lead_address",
		"custom_site_latitude",
		"custom_site_longitude",
		"primary_contact",
		"primary_contact_phone",
		"primary_contact_email",
		"custom_customer_name",
		"custom_contact_phone",
		"custom_customer_phone",
		"custom_customer_email",
		*SHARED_FIELDS,
	),
	"Opportunity": (
		"custom_opportunity_name",
		"title",
		"primary_address",
		"primary_contact",
		"contact_person",
		"primary_contact_phone",
		"primary_contact_email",
		*SHARED_FIELDS,
	),
}

#: The key the form and the page send on a new trip they already filled from its job, holding
#: ``"<doctype>::<name>"``. A key starting ``__`` is not a field: frappe 16.61's ``Document.update``
#: keeps it on the document for the save, as it keeps the form's own ``__newname``, and stores it
#: nowhere.
PREFILL_OFFERED = "__job_prefill"

#: The savepoints a failed fill rolls back to, so the trip saves without half of it.
SAVEPOINT = "trip_prefill"
POI_SAVEPOINT = "trip_prefill_poi"

#: Same tuple as project_enhancements/crew_sync.py: a finished Task's crew is not going.
FINISHED_TASK_STATUSES = ("Completed", "Canceled", "Cancelled", "Invoiced", "Template")

_TAG = re.compile(r"<[^>]+>")


def _blank(value):
	return value in (None, "", 0)


def _day(value):
	"""A ``date`` from a date, a datetime or its text, or ``None``."""
	if _blank(value):
		return None
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	try:
		return date.fromisoformat(str(value).strip()[:10])
	except ValueError:
		return None


def _moment(value):
	"""A ``datetime`` from a datetime or its text, or ``None``."""
	if _blank(value):
		return None
	if isinstance(value, datetime):
		return value
	text = str(value).strip().replace("T", " ")
	for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
		try:
			return datetime.strptime(text, fmt)
		except ValueError:
			continue
	day = _day(text)
	return datetime(day.year, day.month, day.day) if day else None


def _when(value):
	"""A scheduled time the way the crew reads it: "Fri Mar 5, 2027, 6:00 PM", the time left off
	at midnight (a date with no time picked)."""
	moment = _moment(value)
	if moment is None:
		return None
	day = f"{moment:%a %b} {moment.day}, {moment.year}"
	if (moment.hour, moment.minute) == (0, 0):
		return day
	hour = moment.hour % 12 or 12
	return f"{day}, {hour}:{moment:%M} {'AM' if moment.hour < 12 else 'PM'}"


def _text_lines(value):
	"""A Text Editor's HTML as its lines of text, tags off and entities decoded."""
	text = html.unescape(_TAG.sub("\n", str(value or "")))
	return [line.strip() for line in text.splitlines() if line.strip()]


def choose_dates(facts, today):
	"""``(start, end)`` as ISO dates for the first window that starts on ``today`` or later, or
	``(None, None)``. The windows, in order: the event schedule, the requested Project
	Start/End Date, ERPNext's Expected Start/End Date. An end before its start (or none) is the
	start."""
	windows = []
	scheduled = [day for day in (_day(facts.get(field)) for field, _notes, _label in EVENT_TIMES) if day]
	if scheduled:
		windows.append((min(scheduled), max(scheduled)))
	for start_field, end_field in (
		("custom_project_start_date", "custom_project_end_date"),
		("expected_start_date", "expected_end_date"),
	):
		start = _day(facts.get(start_field))
		if start:
			windows.append((start, _day(facts.get(end_field))))
	for start, end in windows:
		if start >= today:
			return start.isoformat(), (end if end and end >= start else start).isoformat()
	return None, None


def order_crew(lead, crew, owner=None):
	"""Employee ids for Who's going: the Technical Lead first, then ``crew`` in the order given
	(the Task crews, their leads first), each once. ``owner`` (the Project Owner) only when the
	list would otherwise be empty."""
	out = []
	for employee in [lead, *crew]:
		if employee and employee not in out:
			out.append(employee)
	if not out and owner:
		out.append(owner)
	return out


def describe(facts):
	"""Notes for the crew, as the Text Editor's HTML, or ``None`` when there is nothing to say.
	Every value is escaped; the scheduling notes are reduced to their text."""
	esc = html.escape
	parts = []

	def line(label, value):
		if value:
			parts.append(f"<p><strong>{esc(label)}:</strong> {esc(str(value))}</p>")

	line(_("Job"), facts.get("title"))
	line(_("Site"), facts.get("site_text"))
	person = [facts.get(key) for key in ("contact_name", "contact_phone", "contact_email")]
	line(_("Site contact"), " · ".join(str(value) for value in person if value))
	for field, notes_field, label in EVENT_TIMES:
		when = _when(facts.get(field))
		notes = " ".join(_text_lines(facts.get(notes_field)))
		if when:
			line(_(label), f"{when} ({notes})" if notes else when)
		elif notes:
			line(_(label), notes)
	notes = _text_lines(facts.get("custom_notes_for_scheduling"))
	if notes:
		parts.append(
			f"<p><strong>{esc(_('Scheduling notes'))}:</strong><br>{'<br>'.join(esc(n) for n in notes)}</p>"
		)
	return "".join(parts) or None


def build_prefill(facts, crew, today):
	"""What a new trip for this job can be filled with: ``{purpose, company, start_date,
	end_date, travelers: [{employee, is_trip_lead}], trip_description, site}``, each ``None`` (or
	empty) when the job does not say. ``site`` is ``{text, address, lat, lng}`` or ``None``."""
	start, end = choose_dates(facts, today)
	site = None
	if facts.get("site_text"):
		site = {
			"text": facts.get("site_text"),
			"address": facts.get("site_address") or None,
			"lat": facts.get("site_lat"),
			"lng": facts.get("site_lng"),
		}
	return {
		"purpose": facts.get("title") or None,
		"company": facts.get("company") or None,
		"start_date": start,
		"end_date": end,
		"travelers": [
			{"employee": employee, "is_trip_lead": 1 if not i else 0} for i, employee in enumerate(crew)
		],
		"trip_description": describe(facts),
		"site": site,
	}


def blank_html(value):
	"""True for a Text Editor holding nothing but markup ("<p><br></p>" is an emptied editor)."""
	return not _text_lines(value)


def offer_key(doctype, name):
	return f"{doctype}::{name}"


def fill_doc(doc, prefill, doctype, name, locate=None, stop_only=False):
	"""Fill the unsaved trip ``doc`` from ``prefill`` (:func:`build_prefill`), blanks only.
	``locate(site)`` returns the Travel POI for the job-site stop, or ``None``. ``stop_only``
	when a screen already filled the rest and showed the person (:data:`PREFILL_OFFERED`): a
	blank left now was left on purpose. Returns the fields and tables it filled."""
	filled = []
	if not stop_only:
		filled = _fill_fields(doc, prefill)
	site = prefill.get("site")
	if site and not doc.get("itinerary") and doc.get("start_date"):
		stop = {
			"date": doc.get("start_date"),
			"activity_description": _("Job site: {0}").format(prefill.get("purpose") or name),
			"related_party_doctype": doctype,
			"related_party_name": name,
		}
		location = locate(site) if locate else None
		if location:
			stop["location"] = location
		_append(doc, "itinerary", stop)
		filled.append("itinerary")
	return filled


def _fill_fields(doc, prefill):
	filled = []
	for field in ("purpose", "company"):
		if _blank(doc.get(field)) and prefill.get(field):
			doc.set(field, prefill[field])
			filled.append(field)
	if _blank(doc.get("start_date")) and _blank(doc.get("end_date")) and prefill.get("start_date"):
		doc.set("start_date", prefill["start_date"])
		doc.set("end_date", prefill.get("end_date") or prefill["start_date"])
		filled += ["start_date", "end_date"]
	if not doc.get("travelers") and prefill.get("travelers"):
		for row in prefill["travelers"]:
			_append(doc, "travelers", {"employee": row["employee"], "is_trip_lead": row["is_trip_lead"]})
		filled.append("travelers")
	if blank_html(doc.get("trip_description")) and prefill.get("trip_description"):
		doc.set("trip_description", prefill["trip_description"])
		filled.append("trip_description")
	return filled


def _append(doc, table, values):
	"""``doc.append`` plus the child's JSON defaults. frappe 16.61 sets a child's defaults in
	``Document._set_defaults``, which ``insert`` runs *before* ``before_insert``, so a row added
	here would be stored without them: a traveler's Per Diem Eligible (default 1) would save as 0."""
	row = doc.append(table, values)
	try:
		row.update_if_missing(frappe.new_doc(row.doctype, parent_doc=doc, parentfield=table, as_dict=True))
	except Exception:
		pass
	return row


# ---------------------------------------------------------------- reading the job


def may_read(doctype, name):
	"""Whether the person asking may read this record: Administrator always, anyone else as
	their own permissions say. A record that cannot be judged (frappe loads it to judge it, and
	raises when there is none) is not readable."""
	if not name:
		return False
	if frappe.session.user == "Administrator":
		return True
	try:
		return bool(frappe.has_permission(doctype, "read", doc=name))
	except Exception:
		return False


def quiet_failure(messages):
	"""Drop what a caught failure left queued for the person (a ``frappe.throw`` queues its
	message before it raises), so they see no error over a trip that saved. ``messages`` is how
	many were queued before the attempt: only the ones it added go."""
	log = getattr(frappe.local, "message_log", None)
	if log is not None and len(log) > messages:
		frappe.local.message_log = log[:messages]


def job_facts(doctype, name):
	"""The facts :func:`build_prefill` reads, from the job and (for a Project) its Opportunity,
	or ``None`` when the job is gone. Checks no permission on the job (``api.travel._record``
	makes none): its callers do. Reads the Opportunity only when the person may (:func:`may_read`):
	a Projects User may read the Project and not the deal behind it."""
	# Imported here: api.travel imports this package at load.
	from erpnext_enhancements.api import travel as trips

	job = trips._record(doctype, name, JOB_FIELDS[doctype])
	if not job:
		return None
	source = {}
	deal = job.get("custom_opportunity") if doctype == "Project" else None
	if deal and may_read("Opportunity", deal):
		source = trips._record("Opportunity", deal, JOB_FIELDS["Opportunity"]) or {}

	def pick(field):
		value = job.get(field)
		return source.get(field) if _blank(value) else value

	facts = {field: pick(field) for field in SHARED_FIELDS}
	facts["expected_start_date"] = job.get("expected_start_date")
	facts["expected_end_date"] = job.get("expected_end_date")
	if doctype == "Project":
		facts["title"] = job.get("project_name") or name
	else:
		facts["title"] = trips._first_text(job, ("custom_opportunity_name", "title")) or name

	address = (
		job.get("primary_address")
		or job.get("custom_customer__lead_address")
		or source.get("primary_address")
	)
	text, lat, lng, _phone = trips._address_facts(address)
	facts["site_address"] = address if text else None
	facts["site_text"] = trips._first_text(job, ("custom_project_address",)) or text
	site_lat, site_lng = job.get("custom_site_latitude"), job.get("custom_site_longitude")
	if not _blank(site_lat) and not _blank(site_lng):
		lat, lng = site_lat, site_lng
	facts["site_lat"], facts["site_lng"] = lat, lng

	contact_name = trips._first_text(job, ("primary_contact", "contact_person")) or trips._first_text(
		source, ("primary_contact", "contact_person")
	)
	fields = trips._CONTACT_NAME + trips._CONTACT_PHONE + trips._CONTACT_EMAIL
	contact = trips._record("Contact", contact_name, fields)
	person = {
		"contact_name": trips._contact_name(contact),
		"contact_phone": trips._first_text(job, ("primary_contact_phone",))
		or trips._first_text(contact, trips._CONTACT_PHONE),
		"contact_email": trips._first_text(job, ("primary_contact_email",))
		or trips._first_text(contact, trips._CONTACT_EMAIL),
	}
	if not any(person.values()):
		# The Project's older typed contact fields (Contacts & Addresses replaced them).
		person = {
			"contact_name": trips._first_text(job, ("custom_customer_name",)),
			"contact_phone": trips._first_text(job, ("custom_contact_phone", "custom_customer_phone")),
			"contact_email": trips._first_text(job, ("custom_customer_email",)),
		}
	person["contact_phone"] = trips._phone(person["contact_phone"])
	facts.update(person)
	facts["_lead"] = job.get("custom_technical_lead")
	facts["_owner"] = job.get("custom_project_owner")
	return facts


def _active(employee):
	try:
		return bool(employee) and frappe.db.get_value("Employee", employee, "status") == "Active"
	except Exception:
		return False


def crew_for(project, lead=None, owner=None):
	"""Who's going on a trip for ``project``: :func:`order_crew` of its Technical Lead, the crew
	on its unfinished Tasks and its Project Owner, active Employees only. A subcontractor (a
	Planner Resource with no Employee) is not a traveler. Never raises."""
	try:
		rows = frappe.db.sql(
			"""
			select pr.employee
			from `tabTask Crew Member` cm
			join `tabTask` t on t.name = cm.parent
			join `tabPlanner Resource` pr on pr.name = cm.resource
			join `tabEmployee` e on e.name = pr.employee
			where cm.parenttype = 'Task' and t.project = %(project)s
				and t.status not in %(finished)s
				and pr.is_active = 1 and e.status = 'Active'
			order by cm.is_lead desc, t.exp_start_date is null, t.exp_start_date, t.name, cm.idx
			""",
			{"project": project, "finished": FINISHED_TASK_STATUSES},
			as_dict=True,
		)
	except Exception:
		rows = []
	crew = [row.get("employee") for row in rows]
	return order_crew(lead if _active(lead) else None, crew, owner if _active(owner) else None)


def prefill_for(doctype, name, today=None):
	""":func:`build_prefill` for the job, or ``None`` when it is not one or is gone."""
	if doctype not in PREFILL_DOCTYPES or not name:
		return None
	facts = job_facts(doctype, name)
	if not facts:
		return None
	crew = crew_for(name, facts.get("_lead"), facts.get("_owner")) if doctype == "Project" else []
	if today is None:
		today = frappe.utils.getdate(frappe.utils.nowdate())
	return build_prefill(facts, crew, today)


def job_site_location(site):
	"""The Travel POI for a job-site stop: one already named for the address, else a new one
	(category Job Site, the Address linked, its point). ``None`` when it cannot be made: a stop
	with no place is still a stop. Named by the full address, as Plan a Trip names a place
	(``planner.find_or_create_poi``), so the two find each other's."""
	label = str(site.get("text") or "").strip()[:140]
	if not label:
		return None
	messages = len(getattr(frappe.local, "message_log", None) or [])
	frappe.db.savepoint(POI_SAVEPOINT)
	try:
		# order_by explicitly: a bare get_value returns the NEWEST match.
		existing = frappe.db.get_value("Travel POI", {"poi_name": label}, "name", order_by="creation asc")
		if existing:
			return existing
		from erpnext_enhancements.travel_management.planner import poi_geolocation

		poi = frappe.get_doc(
			{
				"doctype": "Travel POI",
				"poi_name": label,
				"category": "Job Site",
				"address": site.get("address") or None,
				"geolocation": poi_geolocation(site.get("lat"), site.get("lng")),
			}
		)
		poi.insert()
		return poi.name
	except Exception:
		# A person who may not make a Travel POI, say: the stop is kept without a place, and the
		# refusal neither stays in the transaction nor reaches the screen.
		frappe.db.rollback(save_point=POI_SAVEPOINT)
		quiet_failure(messages)
		return None


def apply_to_doc(doc, method=None):
	"""Travel Trip ``before_insert``: adopt a ``project`` set without Travel For, then fill the
	new trip's blanks from its job. Never raises: a trip is never refused over its prefill.

	Fills nothing from a job the person saving cannot read (:func:`may_read`). For the job a
	screen already filled from (:data:`PREFILL_OFFERED`), adds only the job-site stop. A failure
	rolls back to a savepoint and leaves no message behind."""
	flags = frappe.flags
	if flags.in_install or flags.in_migrate or flags.in_import or flags.in_patch:
		return
	messages = len(getattr(frappe.local, "message_log", None) or [])
	frappe.db.savepoint(SAVEPOINT)
	try:
		if doc.get("project") and not doc.get("travel_for_name"):
			doc.set("travel_for_doctype", "Project")
			doc.set("travel_for_name", doc.get("project"))
		doctype, name = doc.get("travel_for_doctype"), doc.get("travel_for_name")
		if doctype not in PREFILL_DOCTYPES or not name or doc.get("copied_from"):
			return
		if not may_read(doctype, name):
			return
		prefill = prefill_for(doctype, name)
		if prefill:
			offered = str(doc.get(PREFILL_OFFERED) or "") == offer_key(doctype, name)
			fill_doc(doc, prefill, doctype, name, job_site_location, stop_only=offered)
	except Exception:
		frappe.db.rollback(save_point=SAVEPOINT)
		quiet_failure(messages)
		frappe.log_error(
			title="Travel Trip not filled in from its job",
			message=frappe.get_traceback(),
			reference_doctype="Travel Trip",
		)


@frappe.whitelist(methods=["GET"])
def get_trip_prefill(doctype, name):
	"""What a new trip for this Project or Opportunity can be filled with (:func:`build_prefill`),
	for the Travel Trip form and the Plan a Trip page, which fill only their blanks. Each
	traveler carries ``employee_name`` for the page's list. ``None`` for any other Travel For.

	Asks for read permission on the job: the answer holds its site contact."""
	if doctype not in PREFILL_DOCTYPES or not name:
		return None
	frappe.has_permission(doctype, "read", doc=name, throw=True)
	prefill = prefill_for(doctype, name)
	if not prefill:
		return None
	for row in prefill["travelers"]:
		try:
			row["employee_name"] = frappe.db.get_value("Employee", row["employee"], "employee_name")
		except Exception:
			row["employee_name"] = None
	return prefill
