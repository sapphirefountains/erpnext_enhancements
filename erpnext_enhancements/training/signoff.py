# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Supervisor sign-off — routing the request, and recording the verdict.

Some things are not knowledge. "Can drain and refill a basin unsupervised" is not
a question with four options; somebody has to watch it happen. A course with
``require_supervisor_signoff`` therefore does not complete on a passing score
alone — it completes when a named supervisor has submitted a ``Training Signoff``
saying they saw the learner do the thing.

This module is the *routing and endpoint* half of that. The attestation's own
rules — supervisor_user re-derived from the Employee record, no self-sign-off, no
"Needs More Practice" without a note, no learner submitting — live on
``TrainingSignoff`` where they hold whoever writes the document, Desk included.
Nothing here re-implements them.

What is decided here:

**Routing always resolves to somebody.** ``Reports To`` is the usual source and is
empty far more often than anyone expects — new starters, people whose manager has
left, anybody whose Employee record was created in a hurry. An unroutable request
is worse than an imprecise one: it sits there, the assignment stays in Awaiting
Sign-off, and nobody finds out until the course is overdue. So every source falls
back to a Training Manager who has an Employee record, and the resolved supervisor
is *stored on the draft* rather than recomputed at sign time — otherwise a
reporting-line change between the request and the sign-off would silently move who
is allowed to sign.

**:func:`record_signoff` refuses the learner outright, whatever roles they hold.**
The controller is deliberately more permissive: it lets a Training Manager submit
a sign-off naming somebody else as supervisor, because sign-offs really do get
relayed over the radio and typed up afterwards. That path stays available in the
Desk, where the document plainly names who attested and the version history shows
who pressed submit. It is not available through a one-call endpoint, because
"Training Manager signs off own training" is exactly the line an auditor reads out.

**The completion gate is decided here and enforced on the controller.**
:func:`signoff_outstanding` is the one implementation of "this course wants a
sign-off and does not have one". ``Training Completion`` calls it from
``validate`` and ``before_submit``; ``api.training.finish_attempt`` calls it too,
to *report* the requirement to the learner rather than throw. One predicate, two
readings of it, so the gate and the screen explaining the gate cannot disagree.

That arrangement is younger than this module. Until v1.333.0 the docstring here
claimed the gate lived on ``Training Completion.validate`` and that
:func:`has_competent_signoff` was its one implementation. Neither was true:
``training_completion.py`` contained no sign-off logic at all, the only
enforcement was a second, independent copy inside ``api/training.py``, and
:func:`has_competent_signoff` was dead code. So a completion created by hand in
the Desk -- on a course requiring hands-on attestation -- was issued without one.
"""

import frappe
from frappe import _
from frappe.utils import add_months, cint, get_datetime, get_url, now_datetime

from erpnext_enhancements.training import authority, notifications
from erpnext_enhancements.training.doctype.training_settings.training_settings import is_enabled
from erpnext_enhancements.training.doctype.training_signoff.training_signoff import (
	COMPETENT,
	NEEDS_PRACTICE,
	SUPERVISED_ONLY,
)

SIGNOFF_DOCTYPE = "Training Signoff"
SIGNOFF_ROUTE = "training-signoff"

# Blanket authority: may record any sign-off without being the named supervisor.
# HR Manager joined in v1.386.0 (WI-072 decision 10). It had been absent from every
# authority set in this module, from DELEGATE_ROLES on the controller, and from a
# DocPerm row on any of the 32 Training doctypes — which meant the one person on
# this site holding HR Manager without System Manager could not see a single
# training record, let alone sign one. Frappe hides a workspace whose module is not
# in `allow_modules`, and `allow_modules` is built from DocPerms, so the Training
# area was not merely hard for her to find: it was absent, and the desk tile routed
# into a PermissionError.
#
# Known and accepted (the operations manager, 2026-09-10): `triton@`, the assistant's service account,
# holds HR Manager, so widening this set widens it to the AI identity too. He
# declined trimming those roles. If that is ever revisited, this is the line that
# makes it matter.
MANAGER_ROLES = {"Training Manager", "System Manager", "HR Manager"}

# Order matters: it is the order the phone surface draws the buttons in, and
# `Competent` is deliberately not first-and-largest there. A supervisor tapping the
# obvious button should not be attesting that somebody can work alone.
OUTCOMES = (COMPETENT, SUPERVISED_ONLY, NEEDS_PRACTICE)

# Assignment status while a request is outstanding. The option exists on Training
# Assignment already; naming it here keeps the two files from drifting silently.
AWAITING = "Awaiting Sign-off"

# Assignment states a sign-off request should not disturb.
CLOSED_ASSIGNMENT_STATUSES = ("Completed", "Cancelled", "Waived")

#: Columns the supervisor queue reads. Named once because it is now fetched from
#: two branches, and a field present in one and not the other is the kind of
#: difference that only shows up for whoever hits the second branch.
#:
#: `signed_on` is the age the queue reports, NOT `creation`. `_stamp_signed_on`
#: documents it as when the REQUEST was raised and only ever sets it when blank, so a
#: historical import can carry an honest date; `creation` is the row insert, and would
#: report an imported backlog as brand new.
QUEUE_FIELDS = [
	"name",
	"course",
	"course_version",
	"user",
	"supervisor_user",
	"creation",
	"signed_on",
]


def _in_maintenance_context():
	flags = frappe.flags
	return bool(flags.in_migrate or flags.in_install or flags.in_patch or flags.in_import)


def _session_user():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Please sign in."), frappe.PermissionError)
	return user


def _is_manager(user=None):
	return bool(MANAGER_ROLES & set(frappe.get_roles(user or frappe.session.user)))


# ------------------------------------------------------------------- routing


def _employee_of_user(user):
	return frappe.db.get_value("Employee", {"user_id": user}, "name") if user else None


def _enabled_user_of_employee(employee):
	user = frappe.db.get_value("Employee", employee, "user_id") if employee else None
	return user if user and frappe.db.get_value("User", user, "enabled") else None


def _fallback_supervisor(learner):
	"""A Training Manager who has an Employee record, excluding the learner.

	The Employee record is not optional: ``Training Signoff.supervisor`` is a Link
	to Employee and the controller re-derives ``supervisor_user`` from it, so a
	Training Manager who is only a login cannot be named as one.
	"""
	for user in frappe.get_all(
		"Has Role",
		filters={"role": "Training Manager", "parenttype": "User"},
		pluck="parent",
		distinct=True,
	):
		if user == learner or not frappe.db.get_value("User", user, "enabled"):
			continue
		employee = _employee_of_user(user)
		if employee:
			return employee
	return None


def resolve_supervisor(course, learner):
	"""``(employee, source)`` — who should sign this off, and why them.

	Returns ``(None, source)`` only when the site has no Training Manager with an
	Employee record at all, which is a configuration problem the caller should
	report rather than route around.

	The learner is excluded from every branch. Somebody who reports to themselves
	on paper — it happens, an owner-operator's Employee record — must not become
	their own supervisor by accident, and finding that out from the controller's
	self-sign-off refusal would be finding it out at the wrong moment.
	"""
	course_row = frappe.db.get_value(
		"Training Course",
		course,
		["signoff_supervisor_source", "signoff_supervisor"],
		as_dict=True,
	) or frappe._dict()
	source = course_row.get("signoff_supervisor_source") or "Reports To"
	learner_employee = _employee_of_user(learner)

	candidate = None
	if source == "Named Supervisor":
		candidate = course_row.get("signoff_supervisor")
	elif source == "Reports To":
		candidate = frappe.db.get_value("Employee", learner_employee, "reports_to") if learner_employee else None

	if candidate and candidate != learner_employee and _enabled_user_of_employee(candidate):
		return candidate, source

	# Fallback, and it is not a nicety — see the module docstring. An unroutable
	# request is the failure mode this function exists to avoid.
	return _fallback_supervisor(learner), "Any Training Manager"


# ------------------------------------------------------------------- request


@frappe.whitelist(methods=["POST"])
def request_signoff(course, user=None, assignment=None, attempt=None):
	"""Open a draft sign-off for a learner and tell the supervisor.

	A draft, not a submission: raising the request is the learner's action ("I'm
	ready"), and ``TrainingSignoff.before_submit`` is scoped precisely so that
	stays legal while the attestation itself does not.

	``user`` is honoured only for a Training Manager raising a request on somebody
	else's behalf; a learner asking for their own gets their session identity
	whatever they send.

	A learner may ask only about a course they can open (``api.training._visible_course_names``);
	any other course reads as "No such course.", the same as one that does not exist. An
	``attempt``, when given, must be the learner's own attempt at this course. An ``assignment``
	is used only when it is the learner's, for this course, and still open
	(:func:`_mark_assignment_awaiting`).
	"""
	caller = _session_user()
	if _in_maintenance_context():
		return None
	if not is_enabled("training_enabled"):
		frappe.throw(_("Training is not available yet."))

	manager = _is_manager(caller)
	learner = user if (user and manager) else caller

	if not manager:
		from erpnext_enhancements.api.training import _visible_course_names

		if course not in _visible_course_names(caller):
			frappe.throw(_("No such course."))

	course_row = frappe.db.get_value(
		"Training Course",
		course,
		["name", "course_title", "require_supervisor_signoff", "signoff_instructions", "current_version"],
		as_dict=True,
	)
	if not course_row:
		frappe.throw(_("No such course."))
	if not cint(course_row.require_supervisor_signoff):
		frappe.throw(_("{0} does not require a supervisor sign-off.").format(course_row.course_title))
	if attempt and not _is_learners_attempt(attempt, course, learner):
		frappe.throw(_("That attempt is not this learner's attempt at this course."))

	existing = frappe.db.exists(
		SIGNOFF_DOCTYPE, {"course": course, "user": learner, "docstatus": 0}
	)
	if existing:
		# Not an error. A learner pressing the button twice should be told the
		# request is already with somebody, not shown a failure -- and told *who*,
		# which this row knows. Returning None for the supervisor here made a repeat
		# request indistinguishable from an unroutable one to every caller.
		_mark_assignment_awaiting(assignment, course, learner)
		return {
			"signoff": existing,
			"created": False,
			"supervisor": frappe.db.get_value(SIGNOFF_DOCTYPE, existing, "supervisor_user"),
			"notified": False,
		}

	supervisor, source = resolve_supervisor(course, learner)
	if not supervisor:
		frappe.throw(
			_("There is nobody who can sign this off: {0} has no supervisor, and no Training Manager on "
			  "this site has an Employee record to name as one.").format(learner)
		)

	doc = frappe.get_doc(
		{
			"doctype": SIGNOFF_DOCTYPE,
			"course": course,
			"course_version": course_row.current_version,
			"attempt": attempt,
			"user": learner,
			# supervisor_user is deliberately not set — the controller re-derives it
			# from this Employee, and that derivation is what the submit-time
			# identity check is worth anything against.
			"supervisor": supervisor,
		}
	)
	doc.insert(ignore_permissions=True)

	_mark_assignment_awaiting(assignment, course, learner)
	notified = _notify(
		doc.supervisor_user,
		_("Training sign-off needed: {0}").format(course_row.course_title or course),
		f"""
			<p>{frappe.utils.escape_html(frappe.db.get_value("User", learner, "full_name") or learner)}
			has finished <b>{frappe.utils.escape_html(course_row.course_title or course)}</b> and needs
			your sign-off before it counts as complete.</p>
			<p><b>What to verify:</b>
			{frappe.utils.escape_html(course_row.signoff_instructions or "—")}</p>
			<p><a href="{get_url(f'/app/{SIGNOFF_ROUTE}/{doc.name}')}">Record the sign-off</a></p>
		""",
	)

	return {
		"signoff": doc.name,
		"created": True,
		"supervisor": doc.supervisor_user,
		"supervisor_source": source,
		"notified": notified,
	}


def _mark_assignment_awaiting(assignment, course, learner):
	"""Park the assignment in Awaiting Sign-off so it stops reading as unstarted.

	Resolved from the course when the caller did not name one, because the player
	knows the course and the desk knows the assignment, and both reach this. A named
	assignment is used only when it is the learner's, for this course, and not in a
	closed status; otherwise it is ignored and the course lookup decides.
	"""
	name = _learners_open_assignment(assignment, course, learner) or frappe.db.get_value(
		"Training Assignment",
		{"course": course, "user": learner, "status": ["not in", CLOSED_ASSIGNMENT_STATUSES]},
		"name",
		order_by="creation desc",
	)
	if not name:
		return
	frappe.db.set_value("Training Assignment", name, "status", AWAITING, update_modified=False)


def _learners_open_assignment(assignment, course, learner):
	"""``assignment`` when it is ``learner``'s, for ``course``, and still open; else None."""
	if not assignment or not isinstance(assignment, str):
		return None
	row = frappe.db.get_value("Training Assignment", assignment, ["user", "course", "status"], as_dict=True)
	if not row or row.user != learner or row.course != course or row.status in CLOSED_ASSIGNMENT_STATUSES:
		return None
	return assignment


def _is_learners_attempt(attempt, course, learner):
	"""True when ``attempt`` is ``learner``'s Training Attempt at ``course``."""
	if not isinstance(attempt, str):
		return False
	row = frappe.db.get_value("Training Attempt", attempt, ["user", "course"], as_dict=True)
	return bool(row) and row.user == learner and row.course == course


# -------------------------------------------------------------------- record


@frappe.whitelist(methods=["POST"])
def record_signoff(signoff, outcome, competency_notes=None, signature_image=None):
	"""Record a supervisor's verdict and submit it.

	Submitted because it is an attestation: once made it is evidence, and editing
	evidence is a cancel-and-reissue, not a save.
	"""
	caller = _session_user()
	if outcome not in OUTCOMES:
		# Built from OUTCOMES rather than naming two -- the list grew from two to
		# three in v1.387.0 and a hand-written sentence is how the message ends up
		# describing a version of the feature that no longer exists.
		frappe.throw(
			_("A sign-off must be one of: {0}.").format(", ".join(OUTCOMES))
		)

	doc = frappe.get_doc(SIGNOFF_DOCTYPE, signoff)
	if cint(doc.docstatus) != 0:
		frappe.throw(_("That sign-off has already been recorded."))

	_assert_may_sign(doc, caller)

	doc.outcome = outcome
	if competency_notes is not None:
		doc.competency_notes = (competency_notes or "").strip() or None
	if signature_image:
		doc.signature_image = signature_image

	# submit() writes as part of the transition, so there is no save() above it —
	# two writes would fire the controller's validate twice on one change.
	doc.flags.ignore_permissions = True
	doc.submit()

	notified = _notify(
		doc.user,
		_("Your training sign-off: {0}").format(outcome),
		f"""
			<p>{frappe.utils.escape_html(frappe.db.get_value("User", caller, "full_name") or caller)}
			has recorded your sign-off for
			<b>{frappe.utils.escape_html(frappe.db.get_value("Training Course", doc.course, "course_title") or doc.course or "")}</b>
			as <b>{frappe.utils.escape_html(outcome)}</b>.</p>
			<p>{frappe.utils.escape_html((doc.competency_notes or "").strip())}</p>
			<p><a href="{get_url('/app/learn')}">Open your training</a></p>
		""",
	)

	return {"signoff": doc.name, "outcome": outcome, "notified": notified}


def after_signoff_submitted(doc):
	"""Move whatever the attestation was blocking. Never raises.

	Called from ``TrainingSignoff.on_submit``. The two outcomes go opposite ways
	and both matter:

	* **Competent** — re-drive the learner's attempt through
	  ``api.training.resume_after_signoff``, which re-evaluates *every* gate. The
	  sign-off unblocks one of them; it does not grant a pass, so a learner with a
	  lesson still outstanding stays outstanding and the assignment stays open.
	* **Supervised Only** and **Needs More Practice** — take the assignment back out
	  of ``Awaiting Sign-off``. Left there it reads as "waiting on somebody else"
	  for ever, when in fact the ball is back with the learner.

	  The two share a branch on purpose, and it is the right side for `Supervised
	  Only` to be on. It is real progress and the learner's record says so, but it
	  is **not** an attestation that they can work alone: no completion, no badge,
	  no feed entry, no recertification clock, and it does not satisfy a rung
	  requirement in `hr_enhancements/progression.py`. Everything that means "this
	  person may go out on their own" is gated on `COMPETENT` alone, which is the
	  whole reason the third outcome could be added without auditing each of those
	  gates for a two-outcome assumption.

	Wrapped because it runs inside a submit: an attestation must not fail to
	record because the bookkeeping behind it hit a problem. The sign-off is the
	evidence; everything here can be re-driven.
	"""
	try:
		if doc.outcome == COMPETENT:
			from erpnext_enhancements.api import training as training_api
			from erpnext_enhancements.training import social

			# A hands-on sign-off is the achievement people are proudest of, and the
			# one the old system had no way to show anybody. Minted before the
			# re-drive, so it lands even if the completion path has a problem.
			social.on_signoff(doc)

			training_api.resume_after_signoff(
				attempt=doc.get("attempt"), course=doc.get("course"), user=doc.get("user")
			)
			return
		_set_assignment_status(doc, "In Progress")
	except Exception:
		frappe.log_error(
			title="Training sign-off",
			message=f"Sign-off {doc.name} was recorded but the assignment behind it could not be advanced.",
		)


def after_signoff_cancelled(doc):
	"""A withdrawn attestation re-opens the gate it satisfied. Never raises.

	Only the completion is *not* touched here. A submitted ``Training Completion``
	is an audit artefact and un-issuing one is ``certificates.revoke``'s job, with
	a reason attached — quietly deleting the evidence because somebody cancelled
	the sign-off behind it is exactly the silent history rewrite the submittable
	model exists to prevent. What this does is put the assignment back into
	``Awaiting Sign-off`` so the outstanding work is visible again.
	"""
	try:
		_set_assignment_status(doc, AWAITING)
	except Exception:
		frappe.log_error(
			title="Training sign-off",
			message=f"Sign-off {doc.name} was cancelled but its assignment could not be re-opened.",
		)


def _set_assignment_status(doc, status):
	"""Write *status* onto the learner's open assignment for this course.

	Silent when there is no open assignment: a sign-off can be recorded for an
	Optional course nobody was ever assigned, and that is not an error.
	"""
	name = frappe.db.get_value(
		"Training Assignment",
		{
			"course": doc.get("course"),
			"user": doc.get("user"),
			"status": ["not in", CLOSED_ASSIGNMENT_STATUSES],
		},
		"name",
		order_by="creation desc",
	)
	if not name:
		return
	frappe.db.set_value("Training Assignment", name, "status", status, update_modified=False)


def _assert_may_sign(doc, caller):
	"""Never the learner. Then whichever authority basis applies.

	The decision itself lives in ``training/authority.py`` and is read from five
	places, this being one — see that module for why one of the other four is the
	load-bearing one. What stays here is the *message*, because a refusal has to
	tell somebody what to do next and the predicate has no idea.

	The learner check is repeated rather than delegated even though
	``authority_basis`` also refuses them: it is first, it is unconditional, and it
	earns its own sentence. "You cannot sign off your own training" is a different
	thing to be told than "you are not senior enough".
	"""
	if doc.user == caller:
		frappe.throw(
			_("You cannot sign off your own training. Ask your supervisor or a Training Manager."),
			frappe.PermissionError,
		)
	if authority.may_sign(doc, caller):
		return
	frappe.throw(
		_("You cannot record this sign-off. It needs {0}, somebody senior to them on the same "
		  "ladder, or a Training Manager.").format(
			doc.supervisor_user or _("the named supervisor")
		),
		frappe.PermissionError,
	)


# -------------------------------------------------------------------- queries


def competent_signoff_name(course, learner_user):
	"""The submitted ``Competent`` sign-off currently backing this learner, if any.

	The single expression of what "signed off" means, because every caller wants
	the same filter and previously three of them wrote it out separately.
	``docstatus 1`` rather than "not 2": a draft sign-off is a request, not an
	attestation, and a cancelled one is a withdrawal.

	**"Currently" is the word that was missing until v1.386.0.** The filter had no
	date clause, so an attestation was good for ever — while the course it backed
	recertified on a schedule. ``TRN-CRS-00001`` ("Draining a Fountain Basin
	Safely") recertifies every 24 months: at month 25 the completion expired, the
	assignment was raised again, the learner re-watched the video, and the sign-off
	gate re-opened against the *original two-year-old signature*. Nobody watched
	them do it the second time. A compliance check that passes when it should fail
	is worse than not having one, because nobody goes looking.

	So an attestation is valid for the course's own ``recertify_months`` window.
	No window on the course means no expiry, which is the honest reading of a
	course that never recertifies.

	The window is compared **in Python, not in the filter**. A datetime comparison
	pushed into ``frappe.db.get_value`` filters is coalesced, so a row with a NULL
	``signed_on`` — every sign-off written before ``_stamp_signed_on`` existed —
	silently lands on whichever side of the comparison the sentinel falls, and it
	is not the side you assumed. Here a NULL is treated as "cannot prove it is
	current", which fails closed.
	"""
	if not frappe.db.exists("DocType", SIGNOFF_DOCTYPE):
		return None

	row = frappe.db.get_value(
		SIGNOFF_DOCTYPE,
		{
			"course": course,
			"user": learner_user,
			"outcome": COMPETENT,
			"docstatus": 1,
		},
		["name", "signed_on"],
		order_by="signed_on desc, creation desc",
		as_dict=True,
	)
	if not row:
		return None

	months = cint(frappe.db.get_value("Training Course", course, "recertify_months"))
	if months <= 0:
		return row.name
	if not row.signed_on:
		return None
	return row.name if get_datetime(row.signed_on) >= add_months(now_datetime(), -months) else None


def has_competent_signoff(course, learner_user):
	"""Whether a submitted ``Competent`` sign-off exists."""
	return bool(competent_signoff_name(course, learner_user))


def signoff_outstanding(course, learner_user):
	"""Whether *course* demands a supervisor sign-off that *learner_user* lacks.

	The one place that rule is written. Both the completion gate and the player's
	"here is what is left" list read it, because two implementations of a
	compliance check drift, and the way this one drifted was that only one of them
	existed on the path an auditor would care about.

	Matched on the course rather than the course version on purpose: somebody who
	was watched draining a basin last month has been watched draining a basin. A
	material content change supersedes their completion and sends them back through
	the material, which is the right lever -- re-observing them physically because a
	paragraph was rewritten is not.

	Returns False when Training Signoff is not migrated, so a site part-way through
	Phase 4 can still finish courses rather than being unable to complete anything
	at all. That is logged rather than silent: a requirement that cannot be enforced
	must not also be invisible.
	"""
	if not cint(frappe.db.get_value("Training Course", course, "require_supervisor_signoff")):
		return False
	if not frappe.db.exists("DocType", SIGNOFF_DOCTYPE):
		frappe.log_error(
			title="Training sign-off",
			message=f"{course} requires a supervisor sign-off but {SIGNOFF_DOCTYPE} is not migrated "
			"on this site; the requirement cannot be enforced.",
		)
		return False
	return not has_competent_signoff(course, learner_user)


@frappe.whitelist()
def get_signoff_queue():
	"""Outstanding requests this person may act on, for a supervisor's dashboard."""
	caller = _session_user()
	if _is_manager(caller):
		rows = frappe.get_all(
			SIGNOFF_DOCTYPE,
			filters={"docstatus": 0},
			fields=QUEUE_FIELDS,
			order_by="creation asc",
		)
	else:
		# Two arms, not one, and the second is why the tier rule is worth having.
		# Filtering on `supervisor_user` alone showed a Senior Technician nothing:
		# on this site none of the four Junior Technicians reports to him — they
		# all report to the Project Manager, and so does he — so every request he
		# is now allowed to sign was routed to somebody else. Authority you cannot
		# see a queue for is authority nobody exercises.
		#
		# `or_filters` rather than two queries: `filters` AND together, and a row
		# has to satisfy either arm. Deduplicated by construction because a single
		# row is returned once however many arms it matches.
		signable = authority.signable_learner_users(caller)
		or_filters = {"supervisor_user": caller}
		if signable:
			or_filters["user"] = ["in", signable]
		rows = frappe.get_all(
			SIGNOFF_DOCTYPE,
			filters={"docstatus": 0},
			or_filters=or_filters,
			fields=QUEUE_FIELDS,
			order_by="creation asc",
		)
	courses = {}
	# Read once, not per row.
	escalate_after = cint(
		frappe.db.get_single_value("Training Settings", "default_escalate_after_days")
	) or 7

	for row in rows:
		detail = courses.get(row.course)
		if detail is None:
			detail = frappe.db.get_value(
				"Training Course", row.course, ["course_title", "signoff_instructions"], as_dict=True
			) or frappe._dict()
			courses[row.course] = detail
		row["course_title"] = detail.get("course_title") or row.course
		row["instructions"] = detail.get("signoff_instructions")
		# The site's OWN escalation threshold, carried per row rather than hardcoded in
		# the client. `overdue_escalation_enabled` / `default_escalate_after_days` already
		# decide when this module chases somebody; a second number in JavaScript would be
		# a second answer to 'how long is too long'.
		row["escalate_after_days"] = escalate_after
	# A manager's own requests are dropped here rather than in SQL, so the
	# manager/supervisor branches above stay readable.
	return [row for row in rows if row.get("user") != caller]


def _notify(user, subject, body_html):
	"""Best-effort email + Notification Log; returns whether anything went out.

	Gated on ``Training Settings → Send Notifications`` like the rest of the
	module's mail. The boolean comes back so a caller can say "recorded, but
	notifications are off" instead of implying somebody was told.
	"""
	if not user or _in_maintenance_context() or not notifications._enabled():
		return False
	recipient = notifications._recipient(user)
	return bool(recipient) and notifications._send(recipient, subject, body_html)
