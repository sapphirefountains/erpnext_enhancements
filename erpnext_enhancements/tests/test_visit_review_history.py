# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free tests for the Visit Review history (``sapphire_maintenance/review_history.py``).

v1.849.0, TASK-2026-03314. Pinned here:

* **the timeline** is read from what the decisions already write: the workflow's own comments
  (sent for review, approved, sent back, by whom and when), the send-back note joined to its
  send-back, the chemical billing note, the signatures and the emailed sign-off links;
* **the row** carries the newest decision, the submission it answered, the days between and
  how often the visit was sent back;
* **the filters choose decisions**: a visit sent back by one reviewer and approved by another is
  found under either; the date range goes into SQL; the technician filter matches the crew too;
  the site filter matches the project's name, the account's name and the visit's own;
* **the scope**: a technician sees only the visits they did, is offered no technician filter and
  never sees the invoice; a deleted visit's comments are ignored;
* **paging**: newest decision first, 50 at a time, ``more`` while there are more;
* **nothing secret is read**: the sign-off request's token hash and the signature image are
  never selected.

Run: python -m unittest erpnext_enhancements.tests.test_visit_review_history
"""

import datetime
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

MODULE = "erpnext_enhancements.sapphire_maintenance.review_history"
SIGN_OFF = "erpnext_enhancements.sapphire_maintenance.sign_off"
RECORD = "Sapphire Maintenance Record"
STUBBED = ("frappe", "frappe.utils", "frappe.model", "frappe.model.workflow", SIGN_OFF, MODULE)

history = None
STATE = {}
_saved = {}
_saved_attr = {}


class _Dict(dict):
	def __getattr__(self, key):
		return self.get(key)


class Thrown(Exception):
	pass


WORKFLOW = _Dict(
	states=[
		_Dict(state="Draft", doc_status="0"),
		_Dict(state="Pending Review", doc_status="0"),
		_Dict(state="Final/Submitted", doc_status="1"),
	]
)


def _at(text):
	return datetime.datetime.fromisoformat(text)


def _reset():
	STATE.clear()
	STATE.update(
		{
			"calls": [],
			"errors": [],
			"workflow": True,
			"visits": [],
			"crew": [],
			"comments": [],
			"requests": [],
			"signed": set(),
			"hidden": set(),
			"projects": {"P1": "North Plaza", "P2": "South Court"},
			"customers": {"CUST-3": "Example Account"},
			"users": {
				"austin@example.com": "Austin Tech",
				"korben@example.com": "Korben Tech",
				"lisa@example.com": "Lisa Reviewer",
				"nik@example.com": "Nik Reviewer",
			},
		}
	)


def _visit(name, **fields):
	row = _Dict(
		name=name,
		project=None,
		customer=None,
		technician="austin@example.com",
		visit_date=None,
		scheduled_visit_date=None,
		visit_label=None,
		docstatus=0,
		workflow_state="Draft",
		completion_percent=100,
		has_out_of_range_readings=0,
		sales_invoice=None,
		client_sign_off_method=None,
		client_signed_on=None,
		client_signed_by=None,
		technician_signed_on=None,
		technician_signed_by=None,
	)
	row.update(fields)
	STATE["visits"].append(row)
	return row


def _comment(visit, kind, content, owner, when):
	STATE["comments"].append(
		_Dict(
			reference_doctype=RECORD,
			reference_name=visit,
			comment_type=kind,
			content=content,
			owner=owner,
			creation=_at(when),
		)
	)


def _workflow(visit, state, owner, when):
	_comment(visit, "Workflow", state, owner, when)


def _seed():
	"""Three decided visits, one waiting and never decided, and a deleted visit's comment.

	V1 approved by Lisa; V2 sent back by Nik (with a note), resubmitted, approved by Lisa;
	V3 sent back by Nik and still a draft; V4 only sent for review.
	"""
	_visit(
		"V1",
		project="P1",
		visit_date=datetime.date(2026, 11, 2),
		docstatus=1,
		workflow_state="Final/Submitted",
		has_out_of_range_readings=1,
		sales_invoice="SINV-1",
		technician_signed_on=_at("2026-11-02 14:00:00"),
		technician_signed_by="austin@example.com",
	)
	_workflow("V1", "Pending Review", "austin@example.com", "2026-11-02 14:04:34.111313")
	_comment(
		"V1",
		"Comment",
		"Chemicals billed as: ACID, GALLON: per dose (2 Gallon).",
		"lisa@example.com",
		"2026-11-26 13:37:54",
	)
	_workflow("V1", "Final/Submitted", "lisa@example.com", "2026-11-26 13:37:55.324412")
	_comment(
		"V1",
		"Comment",
		"Out-of-range water chemistry readings: pH",
		"lisa@example.com",
		"2026-11-26 13:38:00",
	)

	_visit(
		"V2",
		project="P2",
		visit_label="Winterization",
		visit_date=datetime.date(2026, 11, 3),
		docstatus=1,
		workflow_state="Final/Submitted",
		client_sign_off_method="On site",
		client_signed_on=_at("2026-11-03 07:55:00"),
		client_signed_by="A. Client",
	)
	STATE["crew"].append(_Dict(parenttype=RECORD, parent="V2", user="korben@example.com", idx=1))
	_workflow("V2", "Pending Review", "austin@example.com", "2026-11-03 08:00:00")
	_workflow("V2", "Draft", "nik@example.com", "2026-11-03 08:10:00")
	_comment(
		"V2",
		"Comment",
		"Sent back for changes: Add the &lt;b&gt;pump&lt;/b&gt; photo",
		"nik@example.com",
		"2026-11-03 08:10:01",
	)
	_workflow("V2", "Pending Review", "austin@example.com", "2026-11-03 09:30:00")
	_workflow("V2", "Final/Submitted", "lisa@example.com", "2026-11-05 07:00:00")

	_visit("V3", customer="CUST-3", technician="korben@example.com", visit_date=datetime.date(2026, 11, 19))
	_workflow("V3", "Pending Review", "korben@example.com", "2026-11-19 16:00:00")
	_workflow("V3", "Draft", "nik@example.com", "2026-11-20 09:00:00")

	_visit("V4", project="P1", workflow_state="Pending Review")
	_workflow("V4", "Pending Review", "austin@example.com", "2026-11-28 10:00:00")

	# A visit since deleted: its comments outlive it.
	_workflow("GONE", "Final/Submitted", "lisa@example.com", "2026-11-29 10:00:00")


# ------------------------------------------------------------------ stubs


def _matches(row, filters):
	items = filters.items() if isinstance(filters, dict) else [(f[0], f[1:]) for f in filters or []]
	for field, condition in items:
		if isinstance(filters, dict):
			op, value = (condition[0], condition[1]) if isinstance(condition, list) else ("=", condition)
		else:
			op, value = condition
		have = row.get(field)
		if op == "=" and have != value:
			return False
		if op == "in" and have not in value:
			return False
		if op == "is" and value == "set" and not have:
			return False
		if op in (">=", "<=") and isinstance(have, datetime.datetime):
			other = datetime.datetime.fromisoformat(value)
			if (op == ">=" and have < other) or (op == "<=" and have > other):
				return False
	return True


def _get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None, **kwargs):
	STATE["calls"].append(_Dict(doctype=doctype, filters=filters, fields=fields, limit=limit, pluck=pluck))
	if doctype == "Comment":
		rows = [c for c in STATE["comments"] if _matches(c, filters)]
	elif doctype == RECORD:
		visits = [
			_Dict(v, client_sign_off="data:image/png;base64,AAAA" if v.name in STATE["signed"] else None)
			for v in STATE["visits"]
		]
		rows = [v for v in visits if _matches(v, filters)]
	elif doctype == "Sapphire Visit Crew Member":
		rows = [c for c in STATE["crew"] if _matches(c, filters)]
	elif doctype == "Visit Sign-Off Request":
		rows = [r for r in STATE["requests"] if _matches(r, filters)]
	elif doctype in ("Project", "Customer", "User"):
		source = {"Project": STATE["projects"], "Customer": STATE["customers"], "User": STATE["users"]}[
			doctype
		]
		rows = [_Dict(name=n, **{fields[1]: source[n]}) for n in filters["name"][1] if n in source]
	else:
		raise AssertionError(doctype)
	if order_by and order_by.startswith("creation"):
		rows = sorted(rows, key=lambda r: r.get("creation"), reverse=order_by.endswith("desc"))
	if limit:
		rows = rows[:limit]
	if pluck:
		return [r.get(pluck) for r in rows]
	return [_Dict({f: r.get(f) for f in fields}) for r in rows]


def _get_list(doctype, filters=None, fields=None, limit_page_length=None, **kwargs):
	"""frappe.get_list: the reader's permissions apply (``hidden`` is what they cannot read), and
	it stops at 20 rows unless told otherwise, as frappe's does."""
	STATE["calls"].append(
		_Dict(
			doctype=doctype,
			filters=filters,
			fields=fields,
			via="get_list",
			limit_page_length=limit_page_length,
		)
	)
	assert doctype == RECORD, doctype
	rows = [_Dict(v) for v in STATE["visits"] if _matches(v, filters) and v.name not in STATE["hidden"]]
	if limit_page_length is None:
		rows = rows[:20]
	elif limit_page_length:
		rows = rows[:limit_page_length]
	return [_Dict({f: r.get(f) for f in fields}) for r in rows]


def _getdate(value=None):
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	return datetime.date.fromisoformat(str(value))


def _get_datetime(value):
	if isinstance(value, datetime.datetime):
		return value
	return datetime.datetime.fromisoformat(str(value))


def _throw(message, exc=None):
	raise (exc or Thrown)(message)


def setUpModule():
	global history
	for name in STUBBED:
		_saved[name] = sys.modules.pop(name, None)
	frappe = types.ModuleType("frappe")
	frappe.__dict__["_"] = lambda text, *a, **k: text
	frappe.get_all = _get_all
	frappe.get_list = _get_list
	frappe.throw = _throw
	frappe.get_traceback = lambda: "traceback"
	frappe.log_error = lambda *a, **k: STATE["errors"].append(k.get("title"))
	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v: int(float(v or 0))
	utils.get_datetime = _get_datetime
	utils.getdate = _getdate
	frappe.utils = utils
	model = types.ModuleType("frappe.model")
	workflow = types.ModuleType("frappe.model.workflow")
	workflow.get_workflow_name = (
		lambda doctype: "Sapphire Maintenance Workflow" if STATE["workflow"] else None
	)
	workflow.get_workflow = lambda doctype: WORKFLOW
	model.workflow = workflow
	frappe.model = model
	# sign_off.effective_status: its own suite covers expiry; here a link is what its row says.
	sign_off = types.ModuleType(SIGN_OFF)
	sign_off.effective_status = lambda request, now=None: request.get("status")
	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils,
			"frappe.model": model,
			"frappe.model.workflow": workflow,
			SIGN_OFF: sign_off,
		}
	)
	import erpnext_enhancements.sapphire_maintenance as package

	for attr in ("review_history", "sign_off"):
		_saved_attr[attr] = vars(package).get(attr)
		if attr in vars(package):
			delattr(package, attr)
	package.sign_off = sign_off
	import importlib

	history = importlib.import_module(MODULE)


def tearDownModule():
	import erpnext_enhancements.sapphire_maintenance as package

	for attr, value in _saved_attr.items():
		if value is None:
			vars(package).pop(attr, None)
		else:
			setattr(package, attr, value)
	for name in STUBBED:
		sys.modules.pop(name, None)
		if _saved.get(name) is not None:
			sys.modules[name] = _saved[name]


class _Base(unittest.TestCase):
	def setUp(self):
		_reset()
		_seed()

	def rows(self, **kwargs):
		return history.history(**kwargs)["rows"]

	def by_name(self, rows):
		return {row["name"]: row for row in rows}


class TestTheRules(_Base):
	def test_a_workflow_comment_says_what_happened(self):
		states = history.DEFAULT_STATES
		self.assertEqual(history.classify("Pending Review", states), "submitted")
		self.assertEqual(history.classify("Final/Submitted", states), "approved")
		self.assertEqual(history.classify("Draft", states), "sent_back")
		self.assertEqual(history.classify("<p>Final/Submitted</p>", states), "approved")
		self.assertIsNone(history.classify("Cancelled", states))

	def test_plain_text_drops_tags_and_decodes_entities(self):
		self.assertEqual(
			history.plain("<p>Add the &lt;b&gt;pump&lt;/b&gt; photo</p>"), "Add the <b>pump</b> photo"
		)
		self.assertEqual(history.plain(None), "")

	def test_the_timeline_of_a_visit_sent_back_and_approved(self):
		comments = [c for c in STATE["comments"] if c.reference_name == "V2"]
		visit = next(v for v in STATE["visits"] if v.name == "V2")
		events = history.timeline(comments, visit, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual(
			[(e["kind"], e["by_name"]) for e in events],
			[
				("client_signed", "A. Client"),
				("submitted", "Austin Tech"),
				("sent_back", "Nik Reviewer"),
				("submitted", "Austin Tech"),
				("approved", "Lisa Reviewer"),
			],
		)
		self.assertEqual([e.get("again") for e in events if e["kind"] == "submitted"], [False, True])
		sent_back = next(e for e in events if e["kind"] == "sent_back")
		# Decoded here, escaped by the page: a note is what a reviewer typed.
		self.assertEqual(sent_back["note"], "Add the <b>pump</b> photo")
		self.assertEqual(events[0]["method"], "On site")

	def test_the_timeline_carries_the_chemicals_and_the_technicians_signature(self):
		comments = [c for c in STATE["comments"] if c.reference_name == "V1"]
		visit = next(v for v in STATE["visits"] if v.name == "V1")
		events = history.timeline(comments, visit, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual(
			[e["kind"] for e in events], ["technician_signed", "submitted", "chemicals", "approved"]
		)
		self.assertEqual(events[2]["text"], "ACID, GALLON: per dose (2 Gallon)")
		# Other comments (the out-of-range note) are not review events.
		self.assertNotIn("Out-of-range", str(events))
		# Times to the second; no user ids leave the server.
		public = history.public(events)
		self.assertEqual(public[1]["at"], "2026-11-02 14:04:34")
		self.assertTrue(all("by" not in e and "_at" not in e for e in public))

	def test_a_note_far_from_any_send_back_is_shown_but_not_counted(self):
		comments = [
			_Dict(
				comment_type="Comment",
				content="Sent back for changes: late note",
				owner="nik@example.com",
				creation=_at("2026-11-03 10:00:00"),
			),
			_Dict(
				comment_type="Workflow",
				content="Draft",
				owner="nik@example.com",
				creation=_at("2026-11-03 08:00:00"),
			),
		]
		events = history.timeline(comments, None, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual([e["kind"] for e in events], ["sent_back", "note"])
		self.assertNotIn("note", events[0])
		self.assertEqual(history.summarize(events)["send_backs"], 1)

	def test_a_chemicals_note_counts_only_beside_its_own_approval(self):
		"""add_comment needs only read on the visit, so anyone who can read it can post the text."""
		approval = _Dict(
			comment_type="Workflow",
			content="Final/Submitted",
			owner="lisa@example.com",
			creation=_at("2026-11-26 13:37:55"),
		)
		forged = [
			# The right person, long after the approval.
			_Dict(
				comment_type="Comment",
				content="Chemicals billed as: ACID: not billed.",
				owner="lisa@example.com",
				creation=_at("2026-11-27 09:00:00"),
			),
			# Someone else, in the same second.
			_Dict(
				comment_type="Comment",
				content="Chemicals billed as: ACID: not billed.",
				owner="austin@example.com",
				creation=_at("2026-11-26 13:37:54"),
			),
		]
		events = history.timeline([approval, *forged], None, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual(sorted(e["kind"] for e in events), ["approved", "note", "note"])
		self.assertTrue(
			all(e["note"].startswith("Chemicals billed as:") for e in events if e["kind"] == "note")
		)
		# With no approval at all, never a billing event.
		events = history.timeline(forged[1:], None, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual([e["kind"] for e in events], ["note"])
		# The real one, written a second before the approval it belongs to.
		real = _Dict(
			comment_type="Comment",
			content="Chemicals billed as: ACID: per dose (1 Gallon).",
			owner="lisa@example.com",
			creation=_at("2026-11-26 13:37:54"),
		)
		events = history.timeline([approval, real], None, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual([e["kind"] for e in events], ["chemicals", "approved"])
		# One approval bills once: a second note in the same moment is only a comment.
		events = history.timeline(
			[approval, real, _Dict(real)], None, [], history.DEFAULT_STATES, STATE["users"]
		)
		self.assertEqual(sorted(e["kind"] for e in events), ["approved", "chemicals", "note"])

	def test_a_note_joins_only_the_same_reviewers_send_back(self):
		comments = [
			_Dict(
				comment_type="Workflow",
				content="Draft",
				owner="lisa@example.com",
				creation=_at("2026-11-03 08:00:00"),
			),
			_Dict(
				comment_type="Comment",
				content="Sent back for changes: mine",
				owner="nik@example.com",
				creation=_at("2026-11-03 08:00:01"),
			),
		]
		events = history.timeline(comments, None, [], history.DEFAULT_STATES, STATE["users"])
		self.assertEqual([e["kind"] for e in events], ["sent_back", "note"])

	def test_an_emailed_sign_off_link_is_an_event(self):
		requests = [
			_Dict(
				visit="V3", status="Viewed", sent_on=_at("2026-11-19 16:05:00"), sent_by="korben@example.com"
			)
		]
		events = history.timeline([], None, requests, history.DEFAULT_STATES, STATE["users"])
		self.assertEqual(
			[(e["kind"], e["by_name"], e["status"]) for e in events],
			[("sign_off_sent", "Korben Tech", "Viewed")],
		)

	def test_the_summary_is_the_newest_decision_and_the_submission_it_answered(self):
		comments = [c for c in STATE["comments"] if c.reference_name == "V2"]
		summary = history.summarize(
			history.timeline(comments, None, [], history.DEFAULT_STATES, STATE["users"])
		)
		self.assertEqual(
			summary["decision"], {"kind": "approved", "at": "2026-11-05 07:00:00", "by_name": "Lisa Reviewer"}
		)
		self.assertEqual(summary["submitted"]["at"], "2026-11-03 09:30:00")
		self.assertEqual(summary["days_in_review"], 2)
		self.assertEqual(summary["send_backs"], 1)

	def test_a_visit_never_decided_has_no_summary(self):
		summary = history.summarize([])
		self.assertEqual(
			(summary["decision"], summary["days_in_review"], summary["send_backs"]), (None, None, 0)
		)

	def test_the_state_of_a_visit(self):
		self.assertEqual(history.visit_state({"docstatus": 1}), "approved")
		self.assertEqual(history.visit_state({"docstatus": 2}), "canceled")
		self.assertEqual(history.visit_state({"docstatus": 0, "workflow_state": "Pending Review"}), "waiting")
		self.assertEqual(history.visit_state({"docstatus": 0, "workflow_state": "Draft"}), "draft")


class TestTheList(_Base):
	def test_newest_decision_first_and_only_decided_visits(self):
		data = history.history()
		self.assertEqual([row["name"] for row in data["rows"]], ["V1", "V3", "V2"])
		self.assertEqual(
			(data["total"], data["more"], data["scope"], data["truncated"]), (3, False, "all", False)
		)

	def test_a_row_carries_what_happened(self):
		rows = self.by_name(self.rows())
		self.assertEqual(rows["V1"]["site"], "North Plaza")
		self.assertEqual(rows["V1"]["decision"]["by_name"], "Lisa Reviewer")
		self.assertEqual(rows["V1"]["days_in_review"], 24)
		self.assertEqual(rows["V1"]["state"], "approved")
		self.assertTrue(rows["V1"]["out_of_range"])
		self.assertEqual(rows["V1"]["sales_invoice"], "SINV-1")
		self.assertEqual(rows["V1"]["client_sign_off"], "")
		self.assertEqual(rows["V2"]["crew"], ["Korben Tech"])
		self.assertEqual(rows["V2"]["send_backs"], 1)
		self.assertEqual(rows["V2"]["client_sign_off"], "on_site")
		self.assertEqual(rows["V2"]["visit_label"], "Winterization")
		self.assertEqual(rows["V3"]["site"], "Example Account")
		self.assertEqual(rows["V3"]["state"], "draft")
		self.assertEqual(rows["V3"]["decision"]["kind"], "sent_back")
		self.assertEqual(rows["V3"]["visit_date"], "2026-11-19")

	def test_a_signature_without_a_time_still_reads_as_signed(self):
		STATE["signed"].add("V1")
		self.assertEqual(self.by_name(self.rows())["V1"]["client_sign_off"], "signed")

	def test_an_open_sign_off_link_reads_as_emailed(self):
		STATE["requests"].append(
			_Dict(
				visit="V3",
				status="Sent",
				sent_on=_at("2026-11-19 16:05:00"),
				sent_by="korben@example.com",
				creation=_at("2026-11-19 16:05:00"),
			)
		)
		self.assertEqual(self.by_name(self.rows())["V3"]["client_sign_off"], "emailed")

	def test_the_filters_choose_decisions(self):
		# V2 was sent back by Nik and later approved by Lisa: found under both.
		self.assertEqual({r["name"] for r in self.rows(reviewer="nik@example.com")}, {"V2", "V3"})
		self.assertEqual({r["name"] for r in self.rows(reviewer="lisa@example.com")}, {"V1", "V2"})
		self.assertEqual({r["name"] for r in self.rows(outcome="sent_back")}, {"V2", "V3"})
		self.assertEqual(
			{r["name"] for r in self.rows(outcome="approved", reviewer="nik@example.com")}, set()
		)
		# Sorted by the decision the filter matched: V2's send-back was before V3's.
		self.assertEqual([r["name"] for r in self.rows(outcome="sent_back")], ["V3", "V2"])

	def test_an_unknown_outcome_is_ignored(self):
		self.assertEqual(len(self.rows(outcome="whatever")), 3)

	def test_the_date_range_is_the_decisions_and_goes_into_sql(self):
		self.assertEqual(
			{r["name"] for r in self.rows(from_date="2026-11-04", to_date="2026-11-20")}, {"V2", "V3"}
		)
		# The to-date is the whole day.
		self.assertEqual({r["name"] for r in self.rows(from_date="2026-11-20", to_date="2026-11-20")}, {"V3"})
		decision_query = [
			c for c in STATE["calls"] if c.doctype == "Comment" and isinstance(c.filters, list)
		][-1]
		self.assertIn(["creation", ">=", "2026-11-20 00:00:00"], decision_query.filters)
		self.assertIn(["creation", "<=", "2026-11-20 23:59:59.999999"], decision_query.filters)
		self.assertEqual(decision_query.limit, history.SCAN_LIMIT)

	def test_a_date_that_is_not_a_date_is_refused(self):
		with self.assertRaises(Thrown):
			history.history(from_date="last tuesday")

	def test_the_technician_filter_matches_the_crew(self):
		self.assertEqual({r["name"] for r in self.rows(technician="korben@example.com")}, {"V2", "V3"})
		self.assertEqual({r["name"] for r in self.rows(technician="austin@example.com")}, {"V1", "V2"})

	def test_the_site_filter_matches_names_case_blind(self):
		self.assertEqual({r["name"] for r in self.rows(site="north")}, {"V1"})
		self.assertEqual({r["name"] for r in self.rows(site="EXAMPLE acc")}, {"V3"})
		self.assertEqual({r["name"] for r in self.rows(site="v2")}, {"V2"})
		self.assertEqual({r["name"] for r in self.rows(site="  ")}, {"V1", "V2", "V3"})

	def test_paging(self):
		first = history.history(page_length=2)
		self.assertEqual(([r["name"] for r in first["rows"]], first["more"]), (["V1", "V3"], True))
		second = history.history(start=2, page_length=2)
		self.assertEqual(
			([r["name"] for r in second["rows"]], second["more"], second["start"]), (["V2"], False, 2)
		)
		self.assertEqual(history.history(page_length=100000)["total"], 3)
		self.assertLessEqual(history.MAX_PAGE, 500)

	def test_the_filters_offer_who_decided_and_who_did_the_work(self):
		options = history.history()["options"]
		self.assertEqual([o["label"] for o in options["reviewers"]], ["Lisa Reviewer", "Nik Reviewer"])
		self.assertEqual(
			[o["value"] for o in options["technicians"]], ["austin@example.com", "korben@example.com"]
		)
		self.assertEqual(options["outcomes"], ["approved", "sent_back"])

	def test_visits_are_read_with_the_readers_permissions_and_no_row_cap(self):
		STATE["hidden"].add("V3")
		self.assertEqual({r["name"] for r in self.rows()}, {"V1", "V2"})
		record_reads = [
			c for c in STATE["calls"] if c.doctype == RECORD and c.fields and "technician" in c.fields
		]
		self.assertTrue(record_reads)
		self.assertTrue(all(c.via == "get_list" and c.limit_page_length == 0 for c in record_reads))
		# The decisions and notes are Comments, which only System and Website Managers may read.
		self.assertTrue(all(c.get("via") is None for c in STATE["calls"] if c.doctype == "Comment"))

	def test_the_cap_is_judged_before_the_scope_narrows_it(self):
		saved = history.SCAN_LIMIT
		history.SCAN_LIMIT = 3
		try:
			data = history.history(own="korben@example.com")
		finally:
			history.SCAN_LIMIT = saved
		# The three newest decisions are read, all the cap allows; Korben's scope keeps one (V3).
		self.assertTrue(data["truncated"])
		self.assertFalse(history.history(own="korben@example.com")["truncated"])

	def test_a_deleted_visits_comments_are_ignored(self):
		self.assertNotIn("GONE", {r["name"] for r in self.rows()})

	def test_the_workflow_states_fall_back_to_the_fixtures(self):
		STATE["workflow"] = False
		self.assertEqual(history.workflow_states(), history.DEFAULT_STATES)
		self.assertEqual([r["name"] for r in self.rows()], ["V1", "V3", "V2"])


class TestTheTechniciansScope(_Base):
	def test_a_technician_sees_only_the_visits_they_did(self):
		data = history.history(own="korben@example.com")
		# V2 as crew, V3 as technician; never V1.
		self.assertEqual({r["name"] for r in data["rows"]}, {"V2", "V3"})
		self.assertEqual(data["scope"], "own")

	def test_a_technician_gets_no_technician_filter_and_no_invoice(self):
		data = history.history(own="austin@example.com", technician="korben@example.com")
		self.assertEqual({r["name"] for r in data["rows"]}, {"V1", "V2"})
		self.assertEqual(data["options"]["technicians"], [])
		self.assertTrue(all("sales_invoice" not in row for row in data["rows"]))
		# Only the reviewers of their own visits are offered.
		self.assertEqual(
			[o["label"] for o in data["options"]["reviewers"]], ["Lisa Reviewer", "Nik Reviewer"]
		)
		self.assertEqual(
			[o["label"] for o in history.history(own="korben@example.com")["options"]["reviewers"]],
			["Lisa Reviewer", "Nik Reviewer"],
		)

	def test_someone_who_did_no_visit_sees_none(self):
		data = history.history(own="lisa@example.com")
		self.assertEqual((data["rows"], data["total"]), ([], 0))


class TestOneVisit(_Base):
	def test_the_visit_screens_history(self):
		visit = next(v for v in STATE["visits"] if v.name == "V2")
		events = history.visit_history(visit)
		self.assertEqual(
			[e["kind"] for e in events], ["client_signed", "submitted", "sent_back", "submitted", "approved"]
		)
		self.assertTrue(all("by" not in e for e in events))


class TestNothingSecretIsRead(_Base):
	def test_never_the_token_hash_nor_the_signature_image(self):
		STATE["requests"].append(
			_Dict(
				visit="V3",
				status="Sent",
				sent_on=_at("2026-11-19 16:05:00"),
				sent_by="korben@example.com",
				creation=_at("2026-11-19 16:05:00"),
			)
		)
		history.history()
		history.visit_history(next(v for v in STATE["visits"] if v.name == "V3"))
		for call in STATE["calls"]:
			with self.subTest(doctype=call.doctype):
				fields = call.fields or [call.pluck]
				self.assertNotIn("token_hash", fields)
				self.assertNotIn("client_sign_off", fields)
				self.assertNotIn("signature_image", fields)


if __name__ == "__main__":
	unittest.main()
