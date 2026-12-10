"""Bench-free tests for the Quotes overview (estimating/quotes_overview_math.py and quotes_overview.py).

Two halves, in invented names and 555-01xx numbers, no customer data:

* **The rules** (``TestMath``, no frappe): the one word a quotation reads as, "sent" worked out from
  the emails and the queue (a failure followed by a good resend reads sent; a printed quote is "no email
  on record", never "not sent"), the customer's answer worked out from what exists today (Ordered,
  Lost, the estimate's Accepted, a schedule built from it) in a fixed strength order, a recorded
  customer response beating every inference (the extension point the later Accept / Reject design
  uses), grouping by estimate revision, and the warnings that matter (two quotations that look
  accepted; submitted but never emailed).
* **The glue** (``TestEndpoints``, a small ``frappe`` stand-in installed for this half only): which
  quotations belong to a deal or a project, that only what the viewer may read is listed, that amounts
  are hidden from a viewer whose field-level read lacks them, that the endpoints are GET, that no
  query carries a SQL function string, that Bcc is never read, and that an optional lookup that fails
  leaves the screen up.

Its own CI step: the glue half installs a frappe stand-in in ``sys.modules`` and restores it.

Run: python -m unittest erpnext_enhancements.tests.test_quotes_overview -v
"""

import datetime
import importlib
import sys
import types
import unittest

from erpnext_enhancements.estimating import quotes_overview_math as qm

TODAY = datetime.date(2026, 12, 8)


def Q(name, **kw):
	base = {
		"name": name,
		"docstatus": 1,
		"status": "Open",
		"owner": "estimator@example.test",
		"creation": "2026-12-01 09:00:00",
		"modified": "2026-12-01 09:00:00",
		"grand_total": 1000.0,
		"currency": "USD",
		"valid_till": "2027-01-01",
		"customer_name": "Test Customer",
	}
	base.update(kw)
	return base


def email(name, to, when="2026-12-02 10:00:00", cc="", status="Sent"):
	return {
		"name": name,
		"creation": when,
		"recipients": to,
		"cc": cc,
		"delivery_status": status,
		"sender": "a@b.test",
	}


class TestDisplayStatus(unittest.TestCase):
	def test_words(self):
		cases = [
			(Q("a", docstatus=0, status="Draft"), "draft"),
			(Q("a", docstatus=2, status="Cancelled"), "canceled"),
			(Q("a", status="Open"), "open"),
			(Q("a", status="Ordered"), "ordered"),
			(Q("a", status="Partially Ordered"), "partially_ordered"),
			(Q("a", status="Lost"), "lost"),
			(Q("a", status="Expired"), "expired"),
			(Q("a", status="Open", valid_till="2026-12-07"), "expired"),
			(Q("a", status="Open", valid_till="2026-12-08"), "open"),
		]
		for q, key in cases:
			with self.subTest(q["status"], valid=q["valid_till"]):
				self.assertEqual(qm.display_status(q, TODAY)["key"], key)

	def test_lost_carries_reason(self):
		out = qm.display_status(Q("a", status="Lost"), TODAY, ["Price", "Went with another firm"])
		self.assertEqual(out["detail"], "Price, Went with another firm")
		self.assertEqual(out["tone"], "danger")

	def test_cancelled_document_is_canceled_whatever_the_status(self):
		self.assertEqual(qm.display_status(Q("a", docstatus=2, status="Open"), TODAY)["key"], "canceled")


class TestSent(unittest.TestCase):
	def test_draft_with_no_email(self):
		out = qm.sent_summary(Q("a", docstatus=0), [], {})
		self.assertEqual((out["state"], out["label"]), ("none", "Draft, not sent"))

	def test_submitted_with_no_email_says_no_email_on_record(self):
		out = qm.sent_summary(Q("a"), [], {})
		self.assertEqual((out["state"], out["label"]), ("none", "No email on record"))
		self.assertNotIn("not sent", out["label"].lower().replace("draft, not sent", ""))
		self.assertIn("printed or hand-delivered", out["note"])

	def test_sent_to_whom_and_when(self):
		out = qm.sent_summary(
			Q("a"), [email("C1", "buyer@example.test, ap@example.test", cc="boss@example.test")], {}
		)
		self.assertEqual(out["state"], "sent")
		self.assertEqual(out["to"], ["buyer@example.test", "ap@example.test", "boss@example.test"])
		self.assertEqual(out["last_on"], "2026-12-02 10:00:00")

	def test_addresses_are_distinct_without_case(self):
		out = qm.sent_summary(Q("a"), [email("C1", "Buyer@Example.test; buyer@example.test,")], {})
		self.assertEqual(out["to"], ["Buyer@Example.test"])

	def test_queue_failure_wins_over_the_communication(self):
		out = qm.sent_summary(Q("a"), [email("C1", "buyer@example.test", status="Sent")], {"C1": "Error"})
		self.assertEqual((out["state"], out["label"]), ("failed", "Email failed"))

	def test_failed_then_resent_reads_sent(self):
		comms = [
			email("C1", "buyer@example.test", "2026-12-02 10:00:00", status="Error"),
			email("C2", "buyer@example.test", "2026-12-03 10:00:00"),
		]
		out = qm.sent_summary(Q("a"), comms, {})
		self.assertEqual(out["state"], "sent")
		self.assertEqual(out["last_on"], "2026-12-03 10:00:00")
		self.assertEqual(out["count"], 2)

	def test_a_later_failure_after_a_good_send_is_said(self):
		comms = [
			email("C1", "buyer@example.test", "2026-12-02 10:00:00"),
			email("C2", "other@example.test", "2026-12-03 10:00:00", status="Error"),
		]
		out = qm.sent_summary(Q("a"), comms, {})
		self.assertEqual(out["state"], "sent")
		self.assertEqual(out["label"], "Emailed, a later email failed")
		self.assertEqual(out["to"], ["buyer@example.test"])

	def test_pending(self):
		out = qm.sent_summary(Q("a"), [email("C1", "buyer@example.test", status="Sending")], {})
		self.assertEqual(out["state"], "pending")

	def one(self, comm_status="", queue_status=None):
		comm = email("C1", "buyer@example.test", status=comm_status)
		return qm.sent_summary(Q("a"), [comm], {"C1": queue_status} if queue_status else {})

	def test_every_email_state_frappe_writes_has_a_reading(self):
		# Email Queue.status and Communication.delivery_status at v16.61
		cases = {
			"Not Sent": "pending",
			"Sending": "pending",
			"Sent": "sent",
			"Partially Sent": "partial",
			"Error": "failed",
			"Opened": "sent",
			"Clicked": "sent",
			"Read": "sent",
			"Bounced": "failed",
			"Soft-Bounced": "failed",
			"Rejected": "failed",
			"Delayed": "pending",
			"Marked As Spam": "blocked",
			"Recipient Unsubscribed": "blocked",
		}
		self.assertEqual(
			set(cases), set(qm.EMAIL_STATES) - {"Delivered", "Queued", "Scheduled", "Failed", "Expired"}
		)
		for word, state in cases.items():
			for where in ("queue", "communication"):
				with self.subTest(word, where=where):
					out = self.one(queue_status=word) if where == "queue" else self.one(word)
					self.assertEqual(out["entries"][0]["state"], state)
					self.assertEqual(out["state"], state)

	def test_partially_sent_is_not_on_its_way(self):
		out = self.one(queue_status="Partially Sent")
		self.assertEqual((out["state"], out["label"]), ("partial", "Email partly sent"))
		self.assertNotIn("on its way", out["label"])

	def test_spam_and_unsubscribed_do_not_read_plain_emailed(self):
		spam = self.one("Marked As Spam")
		self.assertEqual((spam["state"], spam["label"]), ("blocked", "Emailed, marked as spam"))
		unsub = self.one("Recipient Unsubscribed")
		self.assertEqual((unsub["state"], unsub["label"]), ("blocked", "Emailed, recipient unsubscribed"))
		self.assertTrue(unsub["entries"][0]["detail"])

	def test_a_blank_or_unfamiliar_word_is_not_called_sent(self):
		for word in ("", "Teleported"):
			with self.subTest(word):
				out = self.one(word)
				self.assertEqual(out["state"], "unknown")
				self.assertIn("unconfirmed", out["label"])
				self.assertNotEqual(out["label"], "Emailed")

	def test_the_worse_of_queue_and_communication_wins(self):
		self.assertEqual(self.one("Bounced", "Sent")["state"], "failed")
		self.assertEqual(self.one("Sent", "Not Sent")["state"], "pending")
		self.assertEqual(self.one("", "Sent")["state"], "sent")
		self.assertEqual(self.one("Teleported", "Sent")["state"], "sent")

	def test_an_unconfirmed_resend_does_not_unsend_a_good_one(self):
		comms = [
			email("C1", "buyer@example.test", "2026-12-02 10:00:00"),
			email("C2", "buyer@example.test", "2026-12-03 10:00:00", status=""),
		]
		out = qm.sent_summary(Q("a"), comms, {})
		self.assertEqual((out["state"], out["label"]), ("sent", "Emailed"))
		self.assertEqual(out["last_on"], "2026-12-02 10:00:00")

	def test_times_go_out_with_a_space_so_desk_keeps_the_time(self):
		# frappe.datetime.str_to_user reads a string with no space as a bare date (v16.61)
		when = datetime.datetime(2026, 12, 2, 10, 5, 7)
		comm = email("C1", "buyer@example.test", when)
		out = qm.build(
			[Q("A1", creation=datetime.datetime(2026, 12, 1, 9, 0, 0), modified=datetime.date(2026, 12, 1))],
			TODAY,
			communications={"A1": [comm]},
		)
		row = out["rows"][0]
		self.assertEqual(row["issued_on"], "2026-12-01 09:00:00")
		self.assertEqual(row["sent"]["last_on"], "2026-12-02 10:05:07")
		self.assertEqual(row["sent"]["entries"][0]["on"], "2026-12-02 10:05:07")
		self.assertEqual(row["updated_on"], "2026-12-01")
		for stamp in (row["issued_on"], row["sent"]["last_on"]):
			self.assertIn(" ", stamp)
			self.assertNotIn("T", stamp)

	def test_a_recorded_answers_time_goes_out_with_a_space_too(self):
		out = qm.response_for(
			{
				"quotation": Q("a"),
				"responses": [{"state": "accepted", "on": datetime.datetime(2026, 12, 6, 8, 0, 0)}],
			}
		)
		self.assertEqual(out["on"], "2026-12-06 08:00:00")


class TestResponse(unittest.TestCase):
	def ctx(self, q, **kw):
		return dict({"quotation": q}, **kw)

	def test_nothing_on_record(self):
		out = qm.response_for(self.ctx(Q("a")))
		self.assertEqual((out["state"], out["recorded"]), ("none", False))

	def test_ordered_is_accepted_with_the_order(self):
		out = qm.response_for(
			self.ctx(Q("a", status="Ordered"), orders=[{"name": "SO-1", "transaction_date": "2026-12-05"}])
		)
		self.assertEqual((out["state"], out["kind"], out["on"]), ("accepted", "sales_order", "2026-12-05"))
		self.assertIn("SO-1", out["note"])

	def test_lost_is_rejected_with_reasons(self):
		out = qm.response_for(self.ctx(Q("a", status="Lost"), reasons=["Price"]))
		self.assertEqual((out["state"], out["kind"], out["note"]), ("rejected", "lost", "Price"))

	def test_estimate_accepted_counts_only_for_the_quotation_it_issued_last(self):
		est = {"name": "EST-1", "status": "Accepted", "quotation": "A2"}
		self.assertEqual(qm.response_for(self.ctx(Q("A2"), estimate=est))["state"], "accepted")
		self.assertEqual(qm.response_for(self.ctx(Q("A1"), estimate=est))["state"], "none")

	def test_a_change_order_requests_decision_answers_its_last_quotation(self):
		# The 2026-12-10 meeting: an estimate on a project is a change order request, Approved or Not Approved.
		for status, state, label in (
			("Approved", "accepted", "Change order request approved"),
			("Not Approved", "rejected", "Change order request not approved"),
		):
			with self.subTest(status):
				est = {"name": "EST-1", "status": status, "quotation": "A2"}
				out = qm.response_for(self.ctx(Q("A2"), estimate=est))
				self.assertEqual((out["state"], out["kind"], out["label"]), (state, "estimate", label))
				self.assertEqual(qm.response_for(self.ctx(Q("A1"), estimate=est))["state"], "none")
				self.assertEqual(
					qm.response_for(self.ctx(Q("A2", docstatus=0), estimate=est))["state"], "none"
				)

	def test_schedule_is_inferred_not_recorded(self):
		est = {"name": "EST-1", "status": "Issued", "quotation": "A2"}
		locked = [{"name": "SOV-1", "status": "Locked"}]
		out = qm.response_for(self.ctx(Q("A2"), estimate=est, schedules=locked))
		self.assertEqual(
			(out["state"], out["kind"], out["recorded"]), ("accepted", "contract_schedule", False)
		)
		# an older revision's quotation does not pick up the later one's schedule
		self.assertEqual(qm.response_for(self.ctx(Q("A1"), estimate=est, schedules=locked))["state"], "none")

	def test_only_a_locked_or_closed_schedule_counts(self):
		est = {"name": "EST-1", "status": "Issued", "quotation": "A2"}
		for status, state in (
			("Draft", "none"),
			("Locked", "accepted"),
			("Closed", "accepted"),
			(None, "none"),
		):
			with self.subTest(status):
				out = qm.response_for(
					self.ctx(Q("A2"), estimate=est, schedules=[{"name": "SOV-1", "status": status}])
				)
				self.assertEqual(out["state"], state)

	def test_a_draft_quotation_is_never_credited_with_the_estimates_answer(self):
		est = {"name": "EST-1", "status": "Accepted", "quotation": "A2"}
		draft = Q("A2", docstatus=0, status="Draft")
		self.assertEqual(qm.response_for(self.ctx(draft, estimate=est))["state"], "none")
		self.assertEqual(qm.response_for(self.ctx(Q("A2", docstatus=2), estimate=est))["state"], "none")
		self.assertEqual(qm.response_for(self.ctx(Q("A2"), estimate=est))["state"], "accepted")
		# and the summary agrees with the row: nothing accepted, no "accepted" warning
		out = qm.build([draft], TODAY, estimates={"EST-1": dict(est, can_open=True)})
		self.assertEqual(out["rows"][0]["response"]["state"], "none")
		self.assertEqual(out["summary"]["accepted"], [])

	def test_a_recorded_customer_answer_beats_every_inference(self):
		est = {"name": "EST-1", "status": "Issued", "quotation": "A2"}
		out = qm.response_for(
			self.ctx(
				Q("A2", status="Lost"),
				estimate=est,
				reasons=["Price"],
				responses=[
					{
						"state": "accepted",
						"kind": "customer",
						"on": "2026-12-06 08:00:00",
						"by": "Pat Buyer",
						"note": "By link",
					}
				],
			)
		)
		self.assertEqual(
			(out["state"], out["kind"], out["recorded"], out["by"]),
			("accepted", "customer", True, "Pat Buyer"),
		)
		self.assertEqual(out["label"], "Accepted by the customer")

	def test_the_newest_recorded_answer_wins(self):
		out = qm.response_for(
			self.ctx(
				Q("a"),
				responses=[
					{"state": "rejected", "on": "2026-12-04 08:00:00"},
					{"state": "accepted", "kind": "salesperson", "on": "2026-12-06 08:00:00"},
				],
			)
		)
		self.assertEqual((out["state"], out["kind"]), ("accepted", "salesperson"))
		self.assertIn("for the customer", out["label"])

	def test_expired_without_an_answer(self):
		out = qm.response_for(self.ctx(Q("a", status="Expired")))
		self.assertEqual(out["label"], "Expired with no answer")

	def test_providers_run_strongest_first(self):
		self.assertEqual(qm.RESPONSE_PROVIDERS[0], qm.explicit_response)


class TestBuild(unittest.TestCase):
	def build(self, quotes, **kw):
		return qm.build(quotes, TODAY, **kw)

	def test_newest_first_grouped_by_estimate_newest_revision_first(self):
		quotes = [
			Q("A1", custom_estimate="EST-1", creation="2026-11-01 09:00:00"),
			Q("A2", custom_estimate="EST-2", creation="2026-12-01 09:00:00"),
			Q("A3", custom_estimate="EST-2", creation="2026-12-03 09:00:00"),
			Q("A0", creation="2026-12-05 09:00:00"),
		]
		estimates = {
			"EST-1": {
				"name": "EST-1",
				"revision": 1,
				"status": "Superseded",
				"quotation": "A1",
				"can_open": True,
			},
			"EST-2": {
				"name": "EST-2",
				"revision": 2,
				"status": "Issued",
				"quotation": "A3",
				"can_open": False,
			},
		}
		out = self.build(quotes, estimates=estimates)
		self.assertEqual([g["estimate"] for g in out["groups"]], ["EST-2", "EST-1", None])
		self.assertEqual([r["name"] for r in out["groups"][0]["rows"]], ["A3", "A2"])
		self.assertEqual([r["name"] for r in out["rows"]], ["A0", "A3", "A2", "A1"])
		self.assertIn("A newer revision replaced this estimate.", out["groups"][1]["rows"][0]["flags"])

	def test_amounts_hidden_when_the_viewer_may_not_see_them(self):
		out = self.build([Q("A1")], show_amounts=False)
		self.assertIsNone(out["rows"][0]["grand_total"])
		self.assertFalse(out["show_amounts"])

	def test_two_accepted_quotations_warn(self):
		quotes = [Q("A1", status="Ordered"), Q("A2", status="Ordered")]
		out = self.build(quotes)
		self.assertEqual(out["summary"]["accepted"], ["A2", "A1"])
		self.assertTrue(any("2 quotations show as accepted" in w for w in out["summary"]["warnings"]))

	def test_emailed_but_unanswered_says_so(self):
		out = self.build([Q("A1")], communications={"A1": [email("C1", "buyer@example.test")]})
		self.assertEqual(out["summary"]["emailed"], 1)
		self.assertTrue(out["summary"]["warnings"])

	def test_submitted_never_emailed_is_flagged(self):
		out = self.build([Q("A1")])
		self.assertIn("Submitted but never emailed from here.", out["rows"][0]["flags"])
		self.assertEqual(out["summary"]["warnings"], [])

	def test_issued_by_uses_the_full_name(self):
		out = self.build([Q("A1")], users={"estimator@example.test": "Sam Estimator"})
		self.assertEqual(out["rows"][0]["issued_by"], "Sam Estimator")

	def test_an_estimate_the_viewer_cannot_open_keeps_its_name(self):
		out = self.build([Q("A1", custom_estimate="EST-9")])
		self.assertEqual(out["rows"][0]["estimate"]["name"], "EST-9")
		self.assertFalse(out["rows"][0]["estimate"]["can_open"])

	def test_empty(self):
		out = self.build([])
		self.assertEqual((out["rows"], out["groups"], out["summary"]["total"]), ([], [], 0))


# ----------------------------------------------------------------------------- the glue, over a stand-in


class PermissionError_(Exception):
	pass


class DoesNotExist_(Exception):
	pass


class Row(dict):
	def __getattr__(self, key):
		return self.get(key)


class World:
	"""The stand-in's data and the record of every query made against it."""

	def __init__(self):
		self.tables = {}
		self.calls = []
		self.orders = []  # (doctype, order_by) of every query
		self.errors = []
		self.denied = set()  # (doctype, name) the viewer may not read
		self.denied_doctypes = set()
		self.hidden_fields = set()  # Quotation fields the viewer's field-level read lacks
		self.broken = set()  # doctypes whose reads raise
		self.meta_fields = {
			"Quotation": {"custom_source_opportunity", "custom_estimate", "opportunity", "grand_total"},
			"Project": {"custom_opportunity"},
			"Opportunity": {"custom_project", "custom_created_project"},
		}

	def add(self, doctype, **row):
		self.tables.setdefault(doctype, []).append(Row(row))

	def match(self, row, filters):
		for key, want in (filters or {}).items():
			have = row.get(key)
			if isinstance(want, list) and want and want[0] == "in":
				if have not in want[1]:
					return False
			elif isinstance(want, list) and want and want[0] == "!=":
				if have == want[1]:
					return False
			elif have != want:
				return False
		return True

	def query(self, doctype, filters=None, fields=None, pluck=None, limit_page_length=None, order_by=None):
		self.calls.append((doctype, filters, fields, pluck))
		self.orders.append((doctype, order_by))
		if doctype in self.broken:
			raise RuntimeError(f"{doctype} is broken")
		rows = [r for r in self.tables.get(doctype, []) if self.match(r, filters)]
		if order_by in ("creation desc", "creation asc"):
			rows = sorted(rows, key=lambda r: str(r.get("creation") or ""), reverse=order_by.endswith("desc"))
		if limit_page_length:
			rows = rows[:limit_page_length]
		if pluck:
			return [r[pluck] for r in rows]
		if fields:
			return [Row({f: r.get(f) for f in fields}) for r in rows]
		return [Row(r) for r in rows]


def install(world):
	frappe = types.ModuleType("frappe")
	frappe.PermissionError = PermissionError_
	frappe.DoesNotExistError = DoesNotExist_
	frappe._ = lambda s: s
	frappe.WHITELISTED = {}

	def whitelist(**kw):
		def deco(fn):
			frappe.WHITELISTED[fn.__name__] = kw
			return fn

		return deco

	frappe.whitelist = whitelist

	def throw(msg, exc=None):
		raise (exc or Exception)(msg)

	frappe.throw = throw
	frappe.get_traceback = lambda: "traceback"
	frappe.log_error = lambda title=None, message=None: world.errors.append(title)
	frappe.get_all = world.query

	def get_list(doctype, **kw):
		if doctype in world.denied_doctypes:
			raise PermissionError_(doctype)
		rows = world.query(doctype, **kw)
		return [r for r in rows if (doctype, r.get("name")) not in world.denied]

	frappe.get_list = get_list

	def has_permission(doctype, ptype="read", doc=None, throw=False, **kw):
		ok = doctype not in world.denied_doctypes and (doctype, doc) not in world.denied
		if not ok and throw:
			raise PermissionError_(doctype)
		return ok

	frappe.has_permission = has_permission

	class Meta:
		def __init__(self, doctype):
			self.doctype = doctype

		def has_field(self, field):
			return field in world.meta_fields.get(self.doctype, set())

	frappe.get_meta = Meta

	class Db:
		def exists(self, doctype, name):
			return any(r.get("name") == name for r in world.tables.get(doctype, []))

		def table_exists(self, doctype):
			return True

		def get_value(self, doctype, name, fields, as_dict=False):
			row = next((r for r in world.tables.get(doctype, []) if r["name"] == name), None)
			if row is None:
				return None
			if isinstance(fields, list):
				return Row({f: row.get(f) for f in fields})
			return row.get(fields)

	frappe.db = Db()
	utils = types.ModuleType("frappe.utils")
	utils.getdate = lambda v: v
	utils.nowdate = lambda: TODAY
	model = types.ModuleType("frappe.model")
	all_fields = {
		"grand_total",
		"status",
		"transaction_date",
		"valid_till",
		"currency",
		"customer_name",
		"party_name",
		"order_lost_reason",
		"custom_estimate",
	}
	model.get_permitted_fields = lambda doctype, permission_type=None: sorted(
		all_fields - world.hidden_fields
	)
	frappe.utils = utils
	frappe.model = model
	return {"frappe": frappe, "frappe.utils": utils, "frappe.model": model}


class TestEndpoints(unittest.TestCase):
	def setUp(self):
		self.world = World()
		self.saved = {k: sys.modules.get(k) for k in ("frappe", "frappe.utils", "frappe.model")}
		self.saved_mod = sys.modules.pop("erpnext_enhancements.estimating.quotes_overview", None)
		sys.modules.update(install(self.world))
		self.qo = importlib.import_module("erpnext_enhancements.estimating.quotes_overview")
		self.frappe = sys.modules["frappe"]
		w = self.world
		w.add("Opportunity", name="OPP-1")
		w.add("Opportunity", name="OPP-2")
		w.add("Project", name="PRJ-1", custom_opportunity="OPP-1")
		w.add(
			"Estimate",
			name="EST-1",
			revision=1,
			status="Superseded",
			quotation="QTN-1",
			opportunity="OPP-1",
			project="PRJ-1",
		)
		w.add(
			"Estimate",
			name="EST-2",
			revision=2,
			status="Issued",
			quotation="QTN-2",
			opportunity="OPP-1",
			project="PRJ-1",
		)
		w.add("Quotation", **Q("QTN-1", custom_estimate="EST-1", custom_source_opportunity="OPP-1"))
		w.add(
			"Quotation",
			**Q(
				"QTN-2",
				custom_estimate="EST-2",
				custom_source_opportunity="OPP-1",
				creation="2026-12-03 09:00:00",
			),
		)
		# ERPNext's own opportunity field, no estimate
		w.add("Quotation", **Q("QTN-3", opportunity="OPP-1", creation="2026-12-04 09:00:00"))
		w.add("Quotation", **Q("QTN-X", custom_source_opportunity="OPP-2"))
		w.add("User", name="estimator@example.test", full_name="Sam Estimator")
		w.add(
			"Communication",
			name="COM-1",
			reference_doctype="Quotation",
			reference_name="QTN-2",
			communication_type="Communication",
			communication_medium="Email",
			sent_or_received="Sent",
			creation="2026-12-03 10:00:00",
			recipients="buyer@example.test",
			cc="",
			sender="a@b.test",
			delivery_status="Sent",
			bcc="secret@example.test",
		)

	def tearDown(self):
		for key, mod in self.saved.items():
			if mod is None:
				sys.modules.pop(key, None)
			else:
				sys.modules[key] = mod
		sys.modules.pop("erpnext_enhancements.estimating.quotes_overview", None)
		if self.saved_mod is not None:
			sys.modules["erpnext_enhancements.estimating.quotes_overview"] = self.saved_mod

	def names(self, out):
		return [r["name"] for r in out["rows"]]

	def test_opportunity_lists_every_route_to_its_quotations_and_nobody_else_s(self):
		out = self.qo.for_opportunity("OPP-1")
		self.assertEqual(self.names(out), ["QTN-3", "QTN-2", "QTN-1"])
		self.assertEqual(out["scope"], {"doctype": "Opportunity", "name": "OPP-1"})
		self.assertEqual([g["estimate"] for g in out["groups"]], ["EST-2", "EST-1", None])

	def test_a_quotation_found_only_through_an_estimate_is_listed(self):
		self.world.tables["Quotation"] = [
			q for q in self.world.tables["Quotation"] if q["name"] != "QTN-1"
		] + [Row(Q("QTN-1", custom_estimate=None))]
		out = self.qo.for_opportunity("OPP-1")
		self.assertIn("QTN-1", self.names(out))

	def test_project_lists_its_deals_quotations(self):
		out = self.qo.for_project("PRJ-1")
		self.assertEqual(self.names(out), ["QTN-3", "QTN-2", "QTN-1"])

	def test_estimate_lists_its_deals_quotations(self):
		out = self.qo.for_estimate("EST-2")
		self.assertEqual(self.names(out), ["QTN-3", "QTN-2", "QTN-1"])

	def test_only_readable_quotations_are_listed(self):
		self.world.denied.add(("Quotation", "QTN-2"))
		out = self.qo.for_opportunity("OPP-1")
		self.assertEqual(self.names(out), ["QTN-3", "QTN-1"])

	def test_a_quotation_the_list_allows_but_the_document_refuses_is_dropped(self):
		orig = self.frappe.has_permission

		def doc_level(doctype, ptype="read", doc=None, throw=False, **kw):
			if (doctype, doc) == ("Quotation", "QTN-1"):
				return False
			return orig(doctype, ptype, doc, throw)

		self.frappe.has_permission = doc_level
		self.assertEqual(self.names(self.qo.for_opportunity("OPP-1")), ["QTN-3", "QTN-2"])

	def test_an_unreadable_deal_is_refused(self):
		self.world.denied.add(("Opportunity", "OPP-1"))
		with self.assertRaises(PermissionError_):
			self.qo.for_opportunity("OPP-1")

	def test_amounts_are_hidden_without_field_level_read(self):
		self.world.hidden_fields.add("grand_total")
		out = self.qo.for_opportunity("OPP-1")
		self.assertFalse(out["show_amounts"])
		self.assertTrue(all(r["grand_total"] is None for r in out["rows"]))
		fetched = [c for c in self.world.calls if c[0] == "Quotation" and c[2]]
		self.assertTrue(fetched)
		self.assertTrue(all("grand_total" not in c[2] for c in fetched))

	def test_amounts_shown_with_field_level_read(self):
		out = self.qo.for_opportunity("OPP-1")
		self.assertTrue(out["show_amounts"])
		self.assertEqual(out["rows"][0]["grand_total"], 1000.0)

	def test_estimate_link_only_when_the_viewer_may_open_it(self):
		self.world.denied.add(("Estimate", "EST-1"))
		out = self.qo.for_opportunity("OPP-1")
		groups = {g["estimate"]: g for g in out["groups"]}
		self.assertTrue(groups["EST-2"]["can_open"])
		self.assertFalse(groups["EST-1"]["can_open"])

	def test_email_shows_to_and_never_reads_bcc(self):
		out = self.qo.for_opportunity("OPP-1")
		row = next(r for r in out["rows"] if r["name"] == "QTN-2")
		self.assertEqual(row["sent"]["to"], ["buyer@example.test"])
		for _doctype, _filters, fields, _pluck in self.world.calls:
			self.assertNotIn("bcc", fields or [])

	def test_issued_by_is_the_users_name(self):
		out = self.qo.for_opportunity("OPP-1")
		self.assertEqual(out["rows"][0]["issued_by"], "Sam Estimator")

	def test_no_sql_function_strings_in_any_query(self):
		self.qo.for_opportunity("OPP-1")
		for doctype, _filters, fields, pluck in self.world.calls:
			for field in (fields or []) + ([pluck] if pluck else []):
				self.assertNotIn("(", str(field), f"{doctype}: {field}")

	def test_every_endpoint_declares_get(self):
		for name in ("for_opportunity", "for_project", "for_estimate"):
			self.assertEqual(self.frappe.WHITELISTED[name], {"methods": ["GET"]})

	def test_a_failing_optional_lookup_logs_once_and_keeps_the_screen(self):
		self.world.broken.add("Communication")
		out = self.qo.for_opportunity("OPP-1")
		self.assertEqual(len(out["rows"]), 3)
		self.assertEqual(self.world.errors, ["Quotes overview: emails"])

	def test_a_refusal_in_an_optional_lookup_logs_nothing(self):
		orig = self.qo.frappe.get_all

		def boom(doctype, **kw):
			if doctype == "Communication":
				raise PermissionError_("no")
			return orig(doctype, **kw)

		self.qo.frappe.get_all = boom
		out = self.qo.for_opportunity("OPP-1")
		self.assertEqual(len(out["rows"]), 3)
		self.assertEqual(self.world.errors, [])

	def test_responses_loader_is_the_one_extension_point(self):
		self.qo.fetch_responses = lambda names: {
			"QTN-1": [
				{"state": "accepted", "kind": "customer", "on": "2026-12-06 08:00:00", "by": "Pat Buyer"}
			]
		}
		out = self.qo.for_opportunity("OPP-1")
		row = next(r for r in out["rows"] if r["name"] == "QTN-1")
		self.assertEqual((row["response"]["state"], row["response"]["recorded"]), ("accepted", True))
		self.assertEqual(out["summary"]["accepted"], ["QTN-1"])

	def test_more_than_the_cap_is_cut_and_said(self):
		self.qo.MAX_QUOTATIONS = 2
		out = self.qo.for_opportunity("OPP-1")
		self.assertTrue(out["truncated"])
		self.assertEqual(len(out["rows"]), 2)
		# the newest two survive the cut
		self.assertEqual(self.names(out), ["QTN-3", "QTN-2"])

	def test_truncation_is_decided_before_the_per_document_filter(self):
		# three listed, the cap is two, and the document check drops one: two shown, still "more exist"
		self.qo.MAX_QUOTATIONS = 2
		orig = self.frappe.has_permission

		def doc_level(doctype, ptype="read", doc=None, throw=False, **kw):
			if (doctype, doc) == ("Quotation", "QTN-1"):
				return False
			return orig(doctype, ptype, doc, throw)

		self.frappe.has_permission = doc_level
		out = self.qo.for_opportunity("OPP-1")
		self.assertEqual(self.names(out), ["QTN-3", "QTN-2"])
		self.assertTrue(out["truncated"])

	def test_not_truncated_when_everything_fits(self):
		self.assertFalse(self.qo.for_opportunity("OPP-1")["truncated"])

	def test_candidate_and_queue_lookups_are_ordered(self):
		self.world.add(
			"Email Queue", name="EQ-1", communication="COM-1", status="Error", creation="2026-12-03 10:01:00"
		)
		self.world.add(
			"Email Queue", name="EQ-2", communication="COM-1", status="Sent", creation="2026-12-03 10:05:00"
		)
		self.qo.for_opportunity("OPP-1")
		quotation_lookups = [o for d, o in self.world.orders if d == "Quotation"]
		self.assertTrue(quotation_lookups)
		self.assertTrue(all(o == "creation desc" for o in quotation_lookups))
		self.assertEqual([o for d, o in self.world.orders if d == "Email Queue"], ["creation asc"])

	def test_the_newest_queue_row_decides_the_email_state(self):
		# the newest row last in the list, oldest first in the table: a stale Error must not win
		self.world.add(
			"Email Queue", name="EQ-2", communication="COM-1", status="Sent", creation="2026-12-03 10:05:00"
		)
		self.world.add(
			"Email Queue", name="EQ-1", communication="COM-1", status="Error", creation="2026-12-03 10:01:00"
		)
		out = self.qo.for_opportunity("OPP-1")
		row = next(r for r in out["rows"] if r["name"] == "QTN-2")
		self.assertEqual(row["sent"]["state"], "sent")
		self.world.tables["Email Queue"] = []
		self.world.add(
			"Email Queue", name="EQ-3", communication="COM-1", status="Error", creation="2026-12-03 10:09:00"
		)
		self.world.add(
			"Email Queue", name="EQ-4", communication="COM-1", status="Sent", creation="2026-12-03 10:02:00"
		)
		row = next(r for r in self.qo.for_opportunity("OPP-1")["rows"] if r["name"] == "QTN-2")
		self.assertEqual(row["sent"]["state"], "failed")

	def test_a_viewer_who_cannot_read_the_estimate_gets_no_estimate_facts(self):
		w = self.world
		w.tables["Estimate"] = [
			Row(e, status="Accepted") if e.name == "EST-2" else e for e in w.tables["Estimate"]
		]
		w.add("Schedule of Values", name="SOV-1", estimate="EST-2", status="Locked")
		w.denied.add(("Estimate", "EST-2"))
		out = self.qo.for_opportunity("OPP-1")
		group = next(g for g in out["groups"] if g["estimate"] == "EST-2")
		self.assertEqual(
			(group["can_open"], group["revision"], group["estimate_status"]), (False, None, None)
		)
		row = next(r for r in out["rows"] if r["name"] == "QTN-2")
		self.assertEqual(
			row["estimate"], {"name": "EST-2", "revision": None, "status": None, "can_open": False}
		)
		self.assertEqual(row["response"]["state"], "none")
		self.assertEqual(out["summary"]["accepted"], [])
		# the quotation rows they can open are all still there
		self.assertEqual(self.names(out), ["QTN-3", "QTN-2", "QTN-1"])
		# and nothing was read from the estimate's schedules for them
		for doctype, filters, _fields, _pluck in w.calls:
			if doctype == "Schedule of Values":
				self.assertNotIn("EST-2", filters["estimate"][1])

	def test_a_viewer_who_can_read_the_estimate_gets_its_answer(self):
		w = self.world
		w.tables["Estimate"] = [
			Row(e, status="Accepted") if e.name == "EST-2" else e for e in w.tables["Estimate"]
		]
		row = next(r for r in self.qo.for_opportunity("OPP-1")["rows"] if r["name"] == "QTN-2")
		self.assertEqual(row["response"]["kind"], "estimate")
		self.assertEqual(row["estimate"]["revision"], 2)

	def test_only_a_locked_or_closed_schedule_is_asked_for_and_counted(self):
		w = self.world
		w.add("Schedule of Values", name="SOV-1", estimate="EST-2", status="Draft")
		row = next(r for r in self.qo.for_opportunity("OPP-1")["rows"] if r["name"] == "QTN-2")
		self.assertEqual(row["response"]["state"], "none")
		w.tables["Schedule of Values"][0]["status"] = "Locked"
		row = next(r for r in self.qo.for_opportunity("OPP-1")["rows"] if r["name"] == "QTN-2")
		self.assertEqual((row["response"]["kind"], row["response"]["recorded"]), ("contract_schedule", False))
		for doctype, filters, fields, _pluck in w.calls:
			if doctype == "Schedule of Values":
				self.assertEqual(filters["status"], ["in", ["Locked", "Closed"]])
				self.assertIn("status", fields)

	def test_the_project_a_deal_created_is_followed(self):
		# the hand-off engine stamps Opportunity.custom_created_project; Project.custom_opportunity is blank
		w = self.world
		w.add("Opportunity", name="OPP-3", custom_created_project="PRJ-3")
		w.add("Project", name="PRJ-3")
		w.add("Estimate", name="EST-3", revision=1, status="Issued", quotation="QTN-9", project="PRJ-3")
		w.add("Quotation", **Q("QTN-9", custom_estimate="EST-3"))
		self.assertEqual(self.names(self.qo.for_opportunity("OPP-3")), ["QTN-9"])
		# and the other way: the project finds the deal that names it
		w.add("Quotation", **Q("QTN-8", custom_source_opportunity="OPP-3", creation="2026-12-06 09:00:00"))
		self.assertEqual(self.names(self.qo.for_project("PRJ-3")), ["QTN-8", "QTN-9"])

	def test_a_created_project_that_is_gone_is_ignored(self):
		self.world.add("Opportunity", name="OPP-4", custom_created_project="PRJ-GONE")
		self.assertEqual(self.names(self.qo.for_opportunity("OPP-4")), [])


if __name__ == "__main__":
	unittest.main()
