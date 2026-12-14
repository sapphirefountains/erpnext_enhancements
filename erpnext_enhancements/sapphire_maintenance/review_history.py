# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Visit Review history (v1.849.0): the visits a reviewer has decided, and what happened to each.

The operations manager, 2026-11-30: "have the Visit Review have a history view to see previous entries and approvals
and what not". The queue (``api/maintenance_review.py``) lists only what is waiting. This module
answers ``/desk/visit-review/history`` and the Review history block on each visit's screen.

**Where the history comes from.** The visit does not track changes (prod had no Version rows for
it on 2026-11-30), so a review's record is the timeline its decisions already write:

* ``apply_workflow`` adds a ``Workflow`` Comment whose content is the state the visit moved to
  (``frappe/model/workflow.py`` at v16.61.0). Its owner is who acted and its creation is when.
  Pending Review means "sent for review", a submitted state means "approved", and the workflow's
  first state means "sent back" (its only way in is Send Back). The queue's ``_waiting_since``
  reads the same comments.
* ``send_back_visit`` adds "Sent back for changes: <note>" just after its workflow comment. The
  note joins the send-back by the same person within :data:`NOTE_WINDOW_SECONDS`.
* ``approve_visit`` adds "Chemicals billed as: …" (``chemical_billing.describe_choices``).
* The visit's own fields say who signed it and when (technician, client), and each Visit Sign-Off
  Request says when a sign-off link was emailed.
* **Apply to all fountains** (v1.917.0) leaves an ``Info`` note starting "Applied to all
  fountains:" (``apply_to_all.TRAIL_PREFIX``): which feature's work was copied to which, and every
  line filled. Shown as a ``copied`` event, so a reviewer can tell copied answers from ones typed
  on each fountain. Only an ``Info`` note counts (the comment box makes a ``Comment``), and
  ``apply_to_all_note.guard_comment`` refuses adding, editing or deleting one by any other way
  than the endpoint, the owner included: frappe would let the technician who pressed Apply
  rewrite it.

**Which visits.** One row per visit with at least one decision (approved or sent back), newest
decision first. The filters choose *decisions*: "sent back by the operations manager in November" lists every visit
the operations manager sent back in November, whatever happened to it later. The date range goes into SQL; the other
filters are applied here, over at most :data:`SCAN_LIMIT` decisions (the answer says when it hit
that, and a narrower range reaches further back).

**Who sees what.** ``api/maintenance_review`` decides the scope; this module applies it. A
reviewer, supervisor or System Manager sees every visit. A Maintenance User sees only the visits
they did, as technician or crew (the operations manager, 2026-11-30), the same test ``did_the_visit`` uses to
withhold Approve. **That narrowing is what this screen shows, not a security boundary**:
Maintenance User is in ``permissions.VIEW_ALL_ROLES`` and holds read on the doctype, so a
technician can already open every visit in the Desk. The visits themselves are read with
``get_list`` (:func:`_visits`), so whatever the Desk would refuse, the history leaves out.

**Which notes count.** A note is a plain Comment, and frappe's ``add_comment`` needs only read
on the visit, so anyone who can read it can post text that looks like a decision's note. A note
joins a decision only when the same person made that decision within
:data:`NOTE_WINDOW_SECONDS`; any other is shown as a comment that person wrote.
"""

import html
import re

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, getdate

# Imports nothing from frappe.
from erpnext_enhancements.sapphire_maintenance.apply_to_all import TRAIL_PREFIX as COPIED_PREFIX

DOCTYPE = "Sapphire Maintenance Record"
CREW = "Sapphire Visit Crew Member"
REQUEST = "Visit Sign-Off Request"
#: The workflow's state for a visit waiting for review (``maintenance_review.REVIEW_STATE``).
REVIEW_STATE = "Pending Review"
#: Used when the workflow cannot be read: the states in ``fixtures/workflow.json``.
DEFAULT_STATES = {"first": "Draft", "review": REVIEW_STATE, "submitted": ("Final/Submitted",)}
PAGE_SIZE = 50
#: A screen scrolled further than one page asks for that many again after Back, up to this.
MAX_PAGE = 500
#: Decisions read for one answer. Years of visits at the 2026 pace; a date range narrows it.
SCAN_LIMIT = 5000
#: The notes the two decisions leave (api/maintenance_review.send_back_visit and
#: chemical_billing.describe_choices). Matched on the text with tags removed.
SENT_BACK_PREFIX = "Sent back for changes:"
CHEMICALS_PREFIX = "Chemicals billed as:"
#: A send-back's note is written in the same request as its workflow comment.
NOTE_WINDOW_SECONDS = 600
OUTCOMES = ("approved", "sent_back")
DECISIONS = frozenset(OUTCOMES)
_TAG = re.compile(r"<[^>]*>")


# ---------------------------------------------------------------------- the rules (no database)


def plain(content):
	"""A Comment's content as the words a person reads: tags removed, entities decoded."""
	return html.unescape(_TAG.sub("", str(content or ""))).strip()


def classify(content, states):
	"""What a ``Workflow`` comment records: submitted, approved, sent_back, or None."""
	text = plain(content)
	if text == states["review"]:
		return "submitted"
	if text in states["submitted"]:
		return "approved"
	if text == states["first"]:
		return "sent_back"
	return None


def timeline(comments, visit=None, requests=(), states=None, names=None):
	"""Every event of one visit, oldest first.

	``comments`` are the visit's Comment rows (``comment_type``, ``content``, ``owner``,
	``creation``), ``visit`` its record (signatures), ``requests`` its Visit Sign-Off Requests,
	``names`` ``{user: full name}``. Each event carries ``_at`` (a datetime) and ``by`` (a user)
	for :func:`summarize`; :func:`public` drops both before the event leaves the server.
	"""
	states = states or DEFAULT_STATES
	names = names or {}
	events, notes, chemicals = [], [], []
	sent = False
	for comment in sorted(comments or [], key=lambda c: _dt(c.get("creation"))):
		text = plain(comment.get("content"))
		if comment.get("comment_type") == "Workflow":
			kind = classify(text, states)
			if not kind:
				continue
			event = _event(kind, comment.get("creation"), comment.get("owner"), names)
			if kind == "submitted":
				event["again"] = sent
				sent = True
			events.append(event)
		elif comment.get("comment_type") == "Comment":
			if text.startswith(SENT_BACK_PREFIX):
				notes.append((comment, text[len(SENT_BACK_PREFIX) :].strip()))
			elif text.startswith(CHEMICALS_PREFIX):
				chemicals.append((comment, text[len(CHEMICALS_PREFIX) :].strip().rstrip(".")))
		elif comment.get("comment_type") == "Info" and text.startswith(COPIED_PREFIX):
			# Apply to all fountains (v1.917.0). Written by api/maintenance_visit.apply_to_all, and
			# kept as written by apply_to_all_note.guard_comment, so it is shown as what it says, by
			# whoever did it.
			event = _event("copied", comment.get("creation"), comment.get("owner"), names)
			event["text"] = text[len(COPIED_PREFIX) :].strip()
			events.append(event)

	# Both notes are plain Comments, and frappe's add_comment needs only read on the visit, so
	# anyone who can read it can write one. A note counts as part of a decision only when the
	# same person made that decision in the same moment; any other is shown as what it is, a
	# comment that person wrote.
	for comment, note in notes:
		at = _dt(comment.get("creation"))
		match = next(
			(
				event
				for event in events
				if event["kind"] == "sent_back"
				and "note" not in event
				and event["by"] == comment.get("owner")
				and 0 <= (at - event["_at"]).total_seconds() <= NOTE_WINDOW_SECONDS
			),
			None,
		)
		if match:
			match["note"] = note
		else:
			events.append(_note(comment, note, names))
	billed = set()
	for comment, text in chemicals:
		at = _dt(comment.get("creation"))
		# approve_visit writes the note just before apply_workflow writes the approval.
		match = next(
			(
				index
				for index, event in enumerate(events)
				if event["kind"] == "approved"
				and index not in billed
				and event["by"] == comment.get("owner")
				and abs((event["_at"] - at).total_seconds()) <= NOTE_WINDOW_SECONDS
			),
			None,
		)
		if match is None:
			events.append(_note(comment, f"{CHEMICALS_PREFIX} {text}", names))
			continue
		billed.add(match)
		event = _event("chemicals", comment.get("creation"), comment.get("owner"), names)
		event["text"] = text
		events.append(event)

	if visit:
		if visit.get("technician_signed_on"):
			events.append(
				_event(
					"technician_signed",
					visit.get("technician_signed_on"),
					visit.get("technician_signed_by") or visit.get("technician"),
					names,
				)
			)
		if visit.get("client_signed_on"):
			event = _event("client_signed", visit.get("client_signed_on"), None, names)
			# The name the client typed (a Data field), not a user.
			event["by_name"] = visit.get("client_signed_by") or ""
			event["method"] = visit.get("client_sign_off_method") or ""
			events.append(event)
	for request in requests or []:
		if request.get("sent_on"):
			event = _event("sign_off_sent", request.get("sent_on"), request.get("sent_by"), names)
			event["status"] = request_status(request)
			events.append(event)

	# Stable: events at the same moment keep the order written above.
	events.sort(key=lambda event: event["_at"])
	return events


def summarize(events):
	"""The newest decision, the submission it answered, the days between, and the send-backs."""
	decisions = [event for event in events if event["kind"] in DECISIONS]
	latest = decisions[-1] if decisions else None
	submitted = None
	if latest:
		submitted = next(
			(e for e in reversed(events) if e["kind"] == "submitted" and e["_at"] <= latest["_at"]), None
		)
	days = (latest["_at"].date() - submitted["_at"].date()).days if latest and submitted else None
	return {
		"decision": _brief(latest),
		"submitted": _brief(submitted),
		"days_in_review": days,
		"send_backs": sum(1 for event in decisions if event["kind"] == "sent_back"),
	}


def latest_matching(decisions, reviewer=None, outcome=None):
	"""``{visit: its newest decision the filters match}`` from decision comment rows.

	Each row is ``{reference_name, owner, creation, kind}``. ``reviewer`` is a user, ``outcome``
	``approved`` or ``sent_back``; either may be empty for any.
	"""
	picked = {}
	for row in decisions:
		if row.get("kind") not in DECISIONS:
			continue
		if reviewer and row.get("owner") != reviewer:
			continue
		if outcome and row.get("kind") != outcome:
			continue
		name = row.get("reference_name")
		if name not in picked or _dt(row.get("creation")) > _dt(picked[name].get("creation")):
			picked[name] = row
	return picked


def visit_matches(visit, own=None, technician=None, site=None):
	"""Is ``visit`` in the scope and the filters? ``visit`` carries ``crew`` (users) and labels.

	``own``: a technician's scope, the visits they did as technician or crew. ``technician``: the
	same test for the filter. ``site``: a case-blind piece of the site, account or visit name.
	"""
	people = {visit.get("technician")} | set(visit.get("crew_users") or [])
	people.discard(None)
	people.discard("")
	if own and own not in people:
		return False
	if technician and technician not in people:
		return False
	needle = (site or "").strip().casefold()
	if needle:
		haystack = (
			visit.get("name"),
			visit.get("project"),
			visit.get("customer"),
			visit.get("site"),
			visit.get("customer_name"),
		)
		if not any(needle in str(value or "").casefold() for value in haystack):
			return False
	return True


def request_status(request):
	"""A sign-off link's status, with an unsigned link past its expiry read as Expired."""
	try:
		from erpnext_enhancements.sapphire_maintenance.sign_off import effective_status

		return effective_status(request)
	except Exception:
		return request.get("status") or ""


def visit_state(visit, states=None):
	"""``approved``, ``waiting``, ``draft`` (sent back, being fixed) or ``canceled``."""
	docstatus = cint(visit.get("docstatus"))
	if docstatus == 1:
		return "approved"
	if docstatus == 2:
		return "canceled"
	if (visit.get("workflow_state") or "") == (states or DEFAULT_STATES)["review"]:
		return "waiting"
	return "draft"


def public(events):
	"""The events as the page receives them: no user ids, times to the second."""
	return [{key: value for key, value in event.items() if key not in ("_at", "by")} for event in events]


def _event(kind, at, by, names):
	when = _dt(at)
	return {
		"kind": kind,
		"at": _stamp(when),
		"_at": when,
		"by": by,
		"by_name": names.get(by) or by or "",
	}


def _note(comment, text, names):
	"""A comment shown as written, by whoever wrote it, never counted as a decision."""
	event = _event("note", comment.get("creation"), comment.get("owner"), names)
	event["note"] = text
	return event


def _brief(event):
	return {key: event[key] for key in ("kind", "at", "by_name")} if event else None


def _dt(value):
	return get_datetime(value) if value else get_datetime("1970-01-01 00:00:00")


def _stamp(value):
	return str(value.replace(microsecond=0)) if value else ""


# ---------------------------------------------------------------------- reading the database


def workflow_states():
	"""The workflow's first, review and submitted states; the fixture's when it cannot be read."""
	try:
		from frappe.model.workflow import get_workflow, get_workflow_name

		if get_workflow_name(DOCTYPE):
			workflow = get_workflow(DOCTYPE)
			order = [row.state for row in workflow.states]
			submitted = tuple(row.state for row in workflow.states if cint(row.doc_status) == 1)
			if order and submitted:
				return {"first": order[0], "review": REVIEW_STATE, "submitted": submitted}
	except Exception:
		frappe.log_error(title="Visit Review history: workflow not read", message=frappe.get_traceback())
	return dict(DEFAULT_STATES)


def history(
	from_date=None,
	to_date=None,
	technician=None,
	reviewer=None,
	outcome=None,
	site=None,
	own=None,
	start=0,
	page_length=None,
):
	"""One page of the review history, newest decision first, with the filters' choices."""
	states = workflow_states()
	start = max(cint(start), 0)
	page_length = min(max(cint(page_length) or PAGE_SIZE, 1), MAX_PAGE)
	outcome = outcome if outcome in DECISIONS else None
	if own:
		technician = None  # a technician's history is always their own

	decisions = _decision_rows(states, _day(from_date, _("From")), _day(to_date, _("To")))
	# Judged on every decision read, before the scope narrows them: past the cap a technician's
	# older visits fall off as surely as anyone's, and the list must say so.
	truncated = len(decisions) >= SCAN_LIMIT
	visits = _visits(sorted({row.get("reference_name") for row in decisions}))
	# Scope first: the choices offered are only what this person may see.
	decisions = [
		row
		for row in decisions
		if row.get("reference_name") in visits and visit_matches(visits[row.get("reference_name")], own=own)
	]
	names = _user_names(
		{row.get("owner") for row in decisions}
		| {person for visit in visits.values() for person in _people(visit)}
	)
	picked = latest_matching(decisions, reviewer=reviewer, outcome=outcome)
	picked = {
		name: row
		for name, row in picked.items()
		if visit_matches(visits[name], technician=technician, site=site)
	}
	order = sorted(picked, key=lambda name: (_dt(picked[name].get("creation")), name), reverse=True)
	page = order[start : start + page_length]
	return {
		"rows": _rows(page, visits, states, names, own),
		"total": len(order),
		"start": start,
		"more": start + len(page) < len(order),
		"scope": "own" if own else "all",
		"truncated": truncated,
		"options": _options(decisions, visits, names, own),
	}


def visit_history(doc):
	"""The Review history block of one visit's screen: its events, oldest first."""
	states = workflow_states()
	comments = _comments([doc.name])
	requests = _requests([doc.name])
	users = {row.get("owner") for row in comments.get(doc.name, [])}
	users |= {row.get("sent_by") for row in requests.get(doc.name, [])}
	users |= {doc.get("technician_signed_by"), doc.get("technician")}
	names = _user_names(users)
	return public(timeline(comments.get(doc.name, []), doc, requests.get(doc.name, []), states, names))


def _day(value, label):
	if not value:
		return None
	try:
		return getdate(value)
	except Exception:
		frappe.throw(_("{0} is not a date: {1}").format(label, value))


def _decision_rows(states, from_day, to_day):
	filters = [
		["reference_doctype", "=", DOCTYPE],
		["comment_type", "=", "Workflow"],
		["content", "in", [states["first"], *states["submitted"]]],
	]
	if from_day:
		filters.append(["creation", ">=", f"{from_day} 00:00:00"])
	if to_day:
		filters.append(["creation", "<=", f"{to_day} 23:59:59.999999"])
	rows = frappe.get_all(
		"Comment",
		filters=filters,
		fields=["reference_name", "content", "owner", "creation"],
		order_by="creation desc",
		limit=SCAN_LIMIT,
	)
	for row in rows:
		row["kind"] = classify(row.get("content"), states)
	return rows


def _visits(names):
	"""``{name: visit}`` with the crew's users and the site's display name on each.

	Read with ``get_list``, so the reader's DocPerm and the record's permission query
	(``sapphire_maintenance/permissions.py``) apply: a visit they cannot read is not in the
	history. ``limit_page_length=0`` because ``get_list`` otherwise stops at 20. The Comment
	reads stay ``get_all``: only System and Website Managers may read Comments, and the visits
	they belong to are checked here.
	"""
	if not names:
		return {}
	rows = frappe.get_list(
		DOCTYPE,
		limit_page_length=0,
		filters={"name": ["in", names]},
		fields=[
			"name",
			"project",
			"customer",
			"technician",
			"visit_date",
			"scheduled_visit_date",
			"visit_label",
			"docstatus",
			"workflow_state",
			"completion_percent",
			"has_out_of_range_readings",
			"sales_invoice",
			"client_sign_off_method",
			"client_signed_on",
			"client_signed_by",
			"technician_signed_on",
			"technician_signed_by",
		],
	)
	visits = {row.get("name"): row for row in rows}
	for row in visits.values():
		row["crew_users"] = []
	for crew in frappe.get_all(
		CREW,
		filters={"parenttype": DOCTYPE, "parent": ["in", list(visits)]},
		fields=["parent", "user"],
		order_by="parent asc, idx asc",
	):
		if crew.get("user") and crew.get("parent") in visits:
			visits[crew.get("parent")]["crew_users"].append(crew.get("user"))
	projects = _labels("Project", "project_name", {row.get("project") for row in visits.values()})
	customers = _labels("Customer", "customer_name", {row.get("customer") for row in visits.values()})
	for row in visits.values():
		row["customer_name"] = customers.get(row.get("customer")) or row.get("customer") or ""
		# review_digest._site: the project's name, else the account's, else the visit's own.
		if row.get("project"):
			row["site"] = projects.get(row.get("project")) or row.get("project")
		else:
			row["site"] = row["customer_name"] or row.get("name")
	return visits


def _labels(doctype, field, keys):
	keys = sorted(key for key in keys if key)
	if not keys:
		return {}
	return {
		row.get("name"): row.get(field)
		for row in frappe.get_all(doctype, filters={"name": ["in", keys]}, fields=["name", field])
	}


def _user_names(users):
	users = sorted(user for user in users if user)
	if not users:
		return {}
	return {
		row.get("name"): row.get("full_name") or row.get("name")
		for row in frappe.get_all("User", filters={"name": ["in", users]}, fields=["name", "full_name"])
	}


def _people(visit):
	return [visit.get("technician"), *(visit.get("crew_users") or [])]


def _comments(names):
	"""``{visit: [Comment]}``: its workflow comments, the notes the decisions leave, and the
	``Info`` notes, of which :func:`timeline` reads only Apply to all fountains'."""
	out = {}
	if not names:
		return out
	for row in frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": DOCTYPE,
			"reference_name": ["in", list(names)],
			"comment_type": ["in", ["Workflow", "Comment", "Info"]],
		},
		fields=["reference_name", "comment_type", "content", "owner", "creation"],
		order_by="creation asc",
	):
		out.setdefault(row.get("reference_name"), []).append(row)
	return out


def _requests(names):
	"""``{visit: [Visit Sign-Off Request]}``, oldest first. Never the token's hash."""
	out = {}
	if not names:
		return out
	for row in frappe.get_all(
		REQUEST,
		filters={"visit": ["in", list(names)]},
		fields=["visit", "status", "sent_on", "sent_by", "expires_on", "signed_on"],
		order_by="creation asc",
	):
		out.setdefault(row.get("visit"), []).append(row)
	return out


def _rows(page, visits, states, names, own):
	if not page:
		return []
	comments = _comments(page)
	requests = _requests(page)
	extra = {row.get("owner") for rows in comments.values() for row in rows}
	extra |= {row.get("sent_by") for rows in requests.values() for row in rows}
	extra |= {visits[name].get("technician_signed_by") for name in page}
	names = {**names, **_user_names(set(extra) - set(names))}
	# Signed before v1.614.0 stamped a time: the signature is there, the time is not. Asked for by
	# name, so the signature image itself is never read.
	signed = set(
		frappe.get_all(
			DOCTYPE, filters={"name": ["in", page], "client_sign_off": ["is", "set"]}, pluck="name"
		)
	)
	rows = []
	for name in page:
		visit = visits[name]
		events = timeline(comments.get(name, []), visit, requests.get(name, []), states, names)
		summary = summarize(events)
		row = {
			"name": name,
			"site": visit.get("site") or name,
			"visit_label": visit.get("visit_label") or "",
			"visit_date": str(visit.get("visit_date") or visit.get("scheduled_visit_date") or ""),
			"technician_name": names.get(visit.get("technician")) or visit.get("technician") or "",
			"crew": [names.get(user) or user for user in visit.get("crew_users") or []],
			"state": visit_state(visit, states),
			"completion": cint(visit.get("completion_percent")),
			"out_of_range": bool(cint(visit.get("has_out_of_range_readings"))),
			"client_sign_off": _sign_off(visit, name in signed, requests.get(name, [])),
			"events": public(events),
			**summary,
		}
		if not own:
			# The invoice is the office's, not the technician's.
			row["sales_invoice"] = visit.get("sales_invoice") or ""
		rows.append(row)
	return rows


def _sign_off(visit, signed, requests):
	"""``on_site``, ``by_email``, ``signed`` (no method recorded), ``emailed`` or ``""``."""
	method = visit.get("client_sign_off_method") or ""
	if signed or visit.get("client_signed_on"):
		return {"On site": "on_site", "By email": "by_email"}.get(method, "signed")
	if requests and request_status(requests[-1]) in ("Sent", "Viewed"):
		return "emailed"
	return ""


def _options(decisions, visits, names, own):
	"""The reviewers and technicians the filters offer, by name."""

	def labelled(users):
		return sorted(
			({"value": user, "label": names.get(user) or user} for user in users if user),
			key=lambda option: option["label"].casefold(),
		)

	reviewers = {row.get("owner") for row in decisions}
	technicians = set()
	if not own:
		for name in {row.get("reference_name") for row in decisions}:
			technicians.update(_people(visits[name]))
	return {
		"reviewers": labelled(reviewers),
		"technicians": labelled(technicians),
		"outcomes": list(OUTCOMES),
	}
