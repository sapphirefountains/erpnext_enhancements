# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Email campaigns (v1.931.0): consent, one-click unsubscribe, paced sending and approval.

Bench-free pytest, with its own frappe stub, so CI runs it in a ``python -m pytest`` step of its own
(``python -m unittest`` would collect none of it).

What it holds the code to:

* the pure rules (``marketing/email_campaigns/rules.py``) in full;
* consent read from every address field a Contact or Lead has, an unsubscribe that sets them all
  and never writes frappe's global Email Unsubscribe, and the field kept in step with the box;
* the signed links, and the two guest endpoints refusing an altered one before any write;
* the one-click headers written unfolded, on the flagged single-recipient email only;
* the sending job: consent checked at send time, the hourly pace, the window, the automatic stop,
  one email per person with no frappe unsubscribe footer and no test counted as part of a campaign;
* the Newsletter actions reading the saved document, never the form's copy;
* the wiring: hooks, fixtures, the settings page, the www page and the form script;
* from v1.932.0, audiences, the list check, opens and clicks: the recipe's bound conditions, the
  screening order, the DNS MX query parsed from raw bytes, the website's links tagged and nothing
  else, the signed open pixel, the Campaigns panel, and an audience's group filled to exactly its
  list when the campaign starts.
"""

import ast
import datetime
import email.policy
import hashlib
import hmac
import html
import importlib
import json
import re
import sqlite3
import sys
import types
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
PKG = "erpnext_enhancements.marketing.email_campaigns"
SECRET = "site-secret-for-tests"
NOW = datetime.datetime(2026, 12, 15, 10, 30)


# --- the pure rules ------------------------------------------------------------------------------


@pytest.fixture()
def rules():
	return importlib.import_module(f"{PKG}.rules")


def test_reconcile_a_field_change_wins_and_sets_the_box(rules):
	assert rules.reconcile("Not asked", 0, "Unsubscribed", 0) == ("Unsubscribed", 1)
	assert rules.reconcile("Unsubscribed", 1, "Subscribed", 1) == ("Subscribed", 0)
	assert rules.reconcile("Unsubscribed", 1, "Not asked", 1) == ("Not asked", 0)


def test_reconcile_a_box_change_alone_moves_the_field(rules):
	assert rules.reconcile("Subscribed", 0, "Subscribed", 1) == ("Unsubscribed", 1)
	assert rules.reconcile("Not asked", 0, "Not asked", 1) == ("Unsubscribed", 1)
	# Unticking records no consent: it goes back to Not asked, never to Subscribed.
	assert rules.reconcile("Unsubscribed", 1, "Unsubscribed", 0) == ("Not asked", 0)


def test_reconcile_lets_a_refusal_win_when_the_two_disagree(rules):
	# A box ticked before the field existed: the new column reads Not asked on that row.
	assert rules.reconcile("Not asked", 1, "Not asked", 1) == ("Unsubscribed", 1)
	assert rules.reconcile("Unsubscribed", 0, "Unsubscribed", 0) == ("Unsubscribed", 1)
	assert rules.reconcile("Not asked", 0, "Not asked", 0) == ("Not asked", 0)
	assert rules.reconcile(None, None, "nonsense", 0) == ("Not asked", 0)


def test_one_refusal_refuses_the_address_for_every_record(rules):
	assert rules.may_receive([])
	assert rules.may_receive([{"value": "Not asked", "box": 0}, {"value": "Subscribed", "box": 0}])
	assert not rules.may_receive([{"value": "Subscribed", "box": 0}, {"value": "Unsubscribed", "box": 0}])
	assert not rules.may_receive([{"value": "Not asked", "box": 1}])
	assert not rules.may_receive([], group_unsubscribed=True)
	assert not rules.may_receive([], globally_unsubscribed=True)


def test_consent_of_and_the_advertisement_line(rules):
	assert rules.consent_of([]) == "Not asked"
	assert rules.consent_of([{"value": "Subscribed"}]) == "Subscribed"
	assert rules.consent_of([{"value": "Subscribed"}, {"value": "Not asked", "box": 1}]) == "Unsubscribed"
	assert rules.ad_notice("  An advert.  ", "Not asked") == "An advert."
	assert rules.ad_notice("An advert.", "Subscribed") == ""


def test_only_the_person_can_take_back_their_own_unsubscribe(rules):
	for source in ("Unsubscribe page", "One-click unsubscribe"):
		mine = {"value": "Unsubscribed", "box": 1, "source": source}
		for value, box, importing in (
			("Unsubscribed", 0, False),  # the box unticked
			("Not asked", 1, False),  # the field moved
			("Not asked", 0, True),  # an import with an old column
			("Subscribed", 0, False),
		):
			problem = rules.consent_edit(mine, value, box, importing=importing)[3]
			assert problem and "only they can take that back" in problem, (source, value, box)
		# Saving the record with the refusal as it stands is not a change.
		assert rules.consent_edit(mine, "Unsubscribed", 1) == ("Unsubscribed", 1, None, None)
	# Staff can undo a refusal staff made: it records nobody's request but their own.
	staff = {"value": "Unsubscribed", "box": 1, "source": "Staff edit"}
	assert rules.consent_edit(staff, "Unsubscribed", 0) == ("Not asked", 0, "Unsubscribed box", None)
	assert rules.consent_edit(staff, "Not asked", 0, importing=True) == ("Not asked", 0, "Data Import", None)


def test_nobody_but_the_person_can_subscribe_them(rules):
	for before in (None, {"value": "Not asked", "box": 0, "source": ""}):
		for importing in (False, True):
			problem = rules.consent_edit(before, "Subscribed", 0, importing=importing)[3]
			assert problem and "Only the person can subscribe" in problem
	# A Subscribed already on record (from before this rule) stays, and can be taken away.
	legacy = {"value": "Subscribed", "box": 0, "source": "Staff edit"}
	assert rules.consent_edit(legacy, "Subscribed", 0) == ("Subscribed", 0, None, None)
	assert rules.consent_edit(legacy, "Unsubscribed", 0)[3] is None
	assert rules.consent_edit(None, None, 1) == ("Unsubscribed", 1, "Unsubscribed box", None)
	assert rules.consent_edit(None, "Unsubscribed", 0, importing=True)[2] == "Data Import"


def test_the_creator_of_a_campaign_cannot_change(rules):
	assert rules.owner_change_problem("author@example.com", "author@example.com") is None
	assert rules.owner_change_problem("author@example.com", " Author@Example.com ") is None
	problem = rules.owner_change_problem("author@example.com", "someone-else@example.com")
	assert problem and "cannot be changed" in problem
	assert rules.owner_change_problem("author@example.com", None)
	assert rules.owner_change_problem("author@example.com", "")


def test_a_campaign_whose_content_moved_is_unapproved(rules):
	doc = _campaign(custom_campaign_status="Sending")
	assert rules.content_unapproved(doc), "no fingerprint at all"
	doc["custom_approval_hash"] = rules.approval_hash(doc)
	assert not rules.content_unapproved(doc)
	assert rules.content_unapproved(dict(doc, message="<p>Edited</p>"))
	assert rules.content_unapproved(dict(doc, email_group=[{"email_group": "Everyone"}]))


@pytest.mark.parametrize(
	"value,expected",
	[
		(" Someone@Example.COM ", "someone@example.com"),
		("", ""),
		(None, ""),
		("no-at-sign", ""),
		("two words@example.com", ""),
		("a@" + "b" * 260, ""),
		(42, ""),
	],
)
def test_normalize_email(rules, value, expected):
	assert rules.normalize_email(value) == expected


def _campaign(**extra):
	doc = {
		"name": "NEWS-1",
		"owner": "author@example.com",
		"modified_by": "author@example.com",
		"subject": "Spring service",
		"content_type": "Rich Text",
		"message": "<p>Hi {{ first_name }}</p>",
		"message_md": "",
		"message_html": "",
		"sender_name": "The team",
		"sender_email": "team@example.com",
		"send_from": "The team <team@example.com>",
		"custom_reply_to": "replies@example.com",
		"custom_pillar": "Service",
		"email_group": [{"email_group": "Customers"}, {"email_group": "Past customers"}],
		"attachments": [],
		"custom_campaign_status": "Draft",
		"email_sent": 0,
	}
	doc.update(extra)
	return doc


def test_the_approval_fingerprint_covers_what_an_approver_reviews(rules):
	base = rules.approval_hash(_campaign())
	for field in rules.REVIEWED_FIELDS:
		assert rules.approval_hash(_campaign(**{field: "changed"})) != base, field
	assert rules.approval_hash(_campaign(email_group=[{"email_group": "Customers"}])) != base
	assert rules.approval_hash(_campaign(attachments=[{"attachment": "/files/a.pdf"}])) != base
	# The order of the rows is not something an approver reviews.
	swapped = _campaign(email_group=[{"email_group": "Past customers"}, {"email_group": "Customers"}])
	assert rules.approval_hash(swapped) == base
	assert rules.approval_hash(_campaign(total_views=12, modified="later")) == base


def test_approval_follows_the_social_post_rule(rules):
	doc = _campaign(modified_by="editor@example.com")
	ok = rules.approval_problems(doc, "approver@example.com", ["Marketing Manager"], True, True)
	assert ok == []
	assert rules.approval_problems(doc, "approver@example.com", ["Newsletter Manager"], True, True)
	assert rules.approval_problems(doc, "approver@example.com", ["Marketing Manager"], False, True)
	assert rules.approval_problems(doc, "approver@example.com", ["Marketing Manager"], True, False)
	assert rules.approval_problems(doc, "author@example.com", ["Marketing Manager"], True, True)
	assert rules.approval_problems(doc, "editor@example.com", ["Marketing Manager"], True, True)
	# The owner rule lets a save store the owner re-spelled; the approver check reads it the same way.
	for owner in (" Author@Example.com", "AUTHOR@EXAMPLE.COM "):
		problems = rules.approval_problems(
			dict(doc, owner=owner), "author@example.com", ["Marketing Manager"], True, True
		)
		assert any("you wrote it" in p for p in problems), owner
	edited = dict(doc, modified_by=" Editor@Example.com")
	problems = rules.approval_problems(edited, "editor@example.com", ["Marketing Manager"], True, True)
	assert any("you made the latest change" in p for p in problems)
	sent = _campaign(email_sent=1, modified_by="editor@example.com")
	assert rules.approval_problems(sent, "approver@example.com", ["Marketing Manager"], True, True)
	approved = _campaign(custom_campaign_status="Approved", modified_by="editor@example.com")
	assert rules.approval_problems(approved, "approver@example.com", ["Marketing Manager"], True, True)


def test_a_campaign_sends_only_when_approved_unchanged_and_switched_on(rules):
	doc = _campaign(custom_campaign_status="Approved")
	doc["custom_approval_hash"] = rules.approval_hash(doc)
	assert rules.send_problems(doc, True) == []
	assert rules.send_problems(doc, False)
	assert rules.send_problems(_campaign(), True) == ["it needs a Marketing Manager's approval first"]
	changed = dict(doc, subject="Something else")
	assert rules.send_problems(changed, True)
	assert rules.approval_stale(changed)
	assert not rules.approval_stale(doc)
	assert rules.send_problems(dict(doc, email_sent=1, custom_campaign_status="Draft"), True)
	assert rules.send_problems(dict(doc, custom_campaign_status="Sending"), True)
	# Approved once it has started is a paused campaign approved again: Start sending resumes it.
	assert rules.send_problems(dict(doc, email_sent=1), True) == []


def test_ordinary_saves_cannot_touch_the_campaign_fields(rules):
	before = _campaign(custom_approved_on=datetime.datetime(2026, 12, 15, 9, 0, 0, 120000))
	# The form posts the stored datetime back as text: the same moment, not a change.
	same = dict(before, custom_approved_on="2026-12-15 09:00:00.120000")
	assert rules.edit_problem(before, same) is None
	assert rules.edit_problem(before, dict(before, custom_campaign_status="Approved"))
	assert rules.edit_problem(before, dict(before, custom_approval_hash="x"))
	assert rules.edit_problem(None, _campaign(custom_campaign_status="Sent")) is None


def test_content_is_fixed_once_a_campaign_is_sending(rules):
	for status in ("Sending", "Sent", "Stopped"):
		before = _campaign(custom_campaign_status=status)
		assert rules.edit_problem(before, dict(before, subject="Edited")), status
		assert rules.edit_problem(before, dict(before, total_views=3)) is None, status
	draft = _campaign()
	assert rules.edit_problem(draft, dict(draft, subject="Edited")) is None


@pytest.mark.parametrize("rate,expected", [(200, 34), (60, 10), (1, 1), (0, 0), (None, 0), ("x", 0), (-5, 0)])
def test_each_run_queues_an_even_share_of_the_hourly_rate(rules, rate, expected):
	assert rules.batch_size(rate) == expected


def test_the_sending_window(rules):
	assert rules.in_window(8, 8, 18)
	assert rules.in_window(17, 8, 18)
	assert not rules.in_window(18, 8, 18)
	assert not rules.in_window(7, 8, 18)
	assert not rules.in_window("x", 8, 18)


def test_the_automatic_stop(rules):
	assert rules.stop_reason({"Sent": 40, "Error": 9}, 5, 50) is None  # too few to judge
	assert rules.stop_reason({"Sent": 95, "Error": 5}, 5, 50) is None  # exactly at the limit
	reason = rules.stop_reason({"Sent": 90, "Error": 10, "Not Sent": 500}, 5, 50)
	assert "10 of the first 100" in reason and "5%" in reason
	assert rules.stop_reason({"Partially Sent": 60, "Error": 4}, 5, 50) is not None
	assert rules.stop_reason({"Sent": 1, "Error": 1}, "bad", 0) is not None  # a bad limit reads as 5%


def test_merge_fields_and_pillars(rules):
	assert rules.person_context(None, "a@example.com")["first_name"] == ""
	ctx = rules.person_context(
		{"first_name": " Pat ", "last_name": "Lee", "account_name": "Acme"}, "a@example.com"
	)
	assert ctx == {
		"first_name": "Pat",
		"last_name": "Lee",
		"full_name": "Pat Lee",
		"account_name": "Acme",
		"email": "a@example.com",
	}
	assert rules.pillar_key("Service") == "service"
	assert rules.pillar_key("") is None
	assert rules.test_subject("News") == "[Test] News"
	assert rules.test_subject("[Test] News") == "[Test] News"


def test_the_link_signature(rules):
	sig = rules.sign(SECRET, "A@Example.com", "NEWS-1")
	assert rules.signature_ok(SECRET, "a@example.com", "NEWS-1", sig)
	assert rules.signature_ok(SECRET, "a@example.com", "NEWS-1", sig.upper())
	assert not rules.signature_ok(SECRET, "b@example.com", "NEWS-1", sig)
	assert not rules.signature_ok(SECRET, "a@example.com", "NEWS-2", sig)
	assert not rules.signature_ok("other", "a@example.com", "NEWS-1", sig)
	assert not rules.signature_ok("", "a@example.com", "NEWS-1", sig)
	assert not rules.signature_ok(SECRET, "a@example.com", "NEWS-1", "")
	assert not rules.signature_ok(SECRET, "a@example.com", "NEWS-1", None)
	# A signature over the same text without the purpose (frappe's own signing, say) never passes.
	bare = hmac.new(SECRET.encode(), b"a@example.com\nNEWS-1", hashlib.sha256).hexdigest()
	assert not rules.signature_ok(SECRET, "a@example.com", "NEWS-1", bare)


def test_header_values(rules):
	assert rules.header_value_ok("<https://x.test/a?b=c>")
	assert not rules.header_value_ok("<https://x.test/a>\r\nBcc: someone@example.com")
	assert not rules.header_value_ok("<https://x.test/é>")
	assert not rules.header_value_ok(None)


def test_settings_values_hold_blanks_and_strays_to_the_defaults(rules):
	values = rules.settings_values(None)
	assert values["enabled"] == 0
	assert values["hourly_rate"] == 200
	assert (values["send_window_start"], values["send_window_end"]) == (8, 18)
	assert values["advertisement_notice"] == rules.DEFAULT_NOTICE
	values = rules.settings_values(
		{
			"enabled": 1,
			"hourly_rate": 99999,
			"send_window_start": 0,
			"send_window_end": 24,
			"advertisement_notice": " ",
		}
	)
	assert values["enabled"] == 1
	assert values["hourly_rate"] == 2000
	assert (values["send_window_start"], values["send_window_end"]) == (0, 24)
	assert values["advertisement_notice"] == rules.DEFAULT_NOTICE
	swapped = rules.settings_values({"send_window_start": 20, "send_window_end": 6})
	assert (swapped["send_window_start"], swapped["send_window_end"]) == (8, 18)


def test_settings_problems(rules):
	assert rules.settings_problems({"hourly_rate": 200, "send_window_start": 8, "send_window_end": 18}) == []
	assert rules.settings_problems({"hourly_rate": 0})
	assert rules.settings_problems({"max_failure_percent": 80})
	assert rules.settings_problems({"send_window_start": 18, "send_window_end": 8})


def test_pending_and_finished(rules):
	todo = rules.pending(
		["B@example.com", "a@example.com", "a@example.com ", "c@example.com", "bad", "d@example.com"],
		queued=["c@example.com"],
		refused=["D@example.com"],
	)
	assert todo == ["a@example.com", "b@example.com"]
	assert rules.finished(0, {"Sent": 3})
	assert not rules.finished(1, {"Sent": 3})
	assert not rules.finished(0, {"Not Sent": 1})
	assert not rules.finished(0, {"Sending": 1})


# --- the frappe stub -----------------------------------------------------------------------------


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			return None

	def __setattr__(self, key, value):
		self[key] = value


class ValidationError(Exception):
	pass


class PermissionError_(Exception):
	pass


def _ci(value):
	"""MariaDB's default collation: case ignored, trailing spaces ignored. Leading spaces count."""
	return str(value or "").lower().rstrip()


def _matches(where, column, row_value, wanted):
	"""One address column against ``wanted`` (already normalised), as MariaDB compares it: through
	``lower(trim(column))`` when the query asks for that, the raw column otherwise."""
	if f"lower(trim(`{column}`))" in where:
		return str(row_value or "").strip().lower() in wanted
	return _ci(row_value) in wanted


class FakeDB:
	"""In-memory tables, answering the queries the email campaign modules send."""

	def __init__(self):
		self.tables = {
			"Contact": [],
			"Lead": [],
			"Contact Email": [],
			"Dynamic Link": [],
			"Customer": [],
			"Email Group Member": [],
			"Email Queue": [],
			"Email Queue Recipient": [],
			"Email Unsubscribe": [],
			"Campaign Recipient": [],
			"Email Group": [],
			"Campaign Audience": [],
		}
		self.columns = {
			"Contact": {
				"name",
				"email_id",
				"custom_email",
				"custom_secondary_email_address",
				"unsubscribed",
				"first_name",
				"last_name",
				"full_name",
				"custom_marketing_email",
				"custom_marketing_email_source",
			},
			"Lead": {
				"name",
				"email_id",
				"custom_contact_email",
				"custom_account_email",
				"unsubscribed",
				"first_name",
				"last_name",
				"lead_name",
				"company_name",
				"custom_marketing_email",
				"custom_marketing_email_source",
			},
			"Email Group Member": {"name", "email_group", "email", "unsubscribed"},
			"Email Unsubscribe": {
				"name",
				"email",
				"reference_doctype",
				"reference_name",
				"global_unsubscribe",
			},
			"Newsletter": {"name", "custom_campaign_status"},
			"Campaign Recipient": {
				"name",
				"campaign",
				"email",
				"status",
				"email_queue",
				"opened_on",
				"open_count",
				"unsubscribed_on",
			},
			"Campaign Audience": {"name", "email_group"},
		}
		self.docs = {}
		self.locks = []
		self.set_values = []
		self.deleted = []
		self.commits = 0
		self.rollbacks = 0
		self.defaults = {}

	def has_column(self, doctype, column):
		if doctype not in self.columns:
			raise Exception(f"table tab{doctype} does not exist")
		return column in self.columns[doctype]

	def _select(self, query):
		head = query.split(" from ", 1)[0][len("select ") :]
		return [c.strip().strip("`").split(".")[-1] for c in head.split(",")]

	def sql(self, query, values=None, as_dict=False, pluck=False):
		q = " ".join(query.split())
		if q.startswith("select custom_campaign_status from `tabNewsletter` where name = %s for update"):
			(name,) = values
			self.locks.append((name, self.commits))
			doc = self.docs.get(name)
			return [(doc.get("custom_campaign_status"),)] if doc else []
		if q.startswith("select name from `tabEmail Queue` where") and q.endswith("for update"):
			doctype, name = values
			return [
				r["name"]
				for r in self.tables["Email Queue"]
				if r["reference_doctype"] == doctype
				and r["reference_name"] == name
				and r["status"] == "Not Sent"
			]
		if "from `tabCampaign Recipient` cr join `tabEmail Queue` q" in q:
			doctype, campaign, status = values
			queue = {r["name"]: r for r in self.tables["Email Queue"]}
			return [
				_Dict(
					name=r["name"],
					status=queue[r["email_queue"]]["status"],
					modified=queue[r["email_queue"]].get("modified", "2026-12-15 10:40:00"),
				)
				for r in self.tables["Campaign Recipient"]
				if (r["reference_doctype"], r["campaign"], r["status"]) == (doctype, campaign, status)
				and r.get("email_queue") in queue
			]
		if "from `tabCampaign Recipient` cr left join `tabEmail Queue` q" in q:
			doctype, campaign = values
			queue = {r["name"]: r for r in self.tables["Email Queue"]}
			groups = {}
			for r in self.tables["Campaign Recipient"]:
				if (r["reference_doctype"], r["campaign"]) == (doctype, campaign):
					key = (r["status"], queue.get(r.get("email_queue"), {}).get("status"))
					groups.setdefault(key, []).append(r)
			return [
				_Dict(
					status=s,
					queue_status=qs,
					n=len(rows),
					opened=sum(1 for r in rows if r.get("opened_on")),
					unsubscribed=sum(1 for r in rows if r.get("unsubscribed_on")),
				)
				for (s, qs), rows in groups.items()
			]
		if q.startswith("update `tabCampaign Recipient` set open_count"):
			now, name = values
			for r in self.tables["Campaign Recipient"]:
				if r["name"] == name:
					r["open_count"] = (r.get("open_count") or 0) + 1
					r["opened_on"] = r.get("opened_on") or now
			return []
		if q.startswith(
			"select campaign, subject, email, status, queued_on, sent_on, opened_on, unsubscribed_on"
		):
			field = re.search(r"`(contact|lead|customer)` = %\(name\)s", q).group(1)
			addresses = set(values.get("addresses") or ())
			return [
				_Dict(r)
				for r in self.tables["Campaign Recipient"]
				if r["reference_doctype"] == values["campaign_doctype"]
				and (r.get(field) == values["name"] or ("email in" in q and r["email"] in addresses))
			]
		if "from `tabEmail Queue Recipient` r join `tabEmail Queue` q" in q:
			doctype, name = values
			parents = {
				row["name"]
				for row in self.tables["Email Queue"]
				if row["reference_doctype"] == doctype and row["reference_name"] == name
			}
			return [
				row["recipient"] for row in self.tables["Email Queue Recipient"] if row["parent"] in parents
			]
		if "from `tabEmail Queue` where reference_doctype" in q:
			doctype, name = values
			counts = {}
			for row in self.tables["Email Queue"]:
				if row["reference_doctype"] == doctype and row["reference_name"] == name:
					counts[row["status"]] = counts.get(row["status"], 0) + 1
			return [_Dict(status=s, n=n) for s, n in counts.items()]
		if "from `tabContact Email`" in q and not isinstance(values, dict):
			(parent,) = values
			return [r["email_id"] for r in self.tables["Contact Email"] if r["parent"] == parent]
		if "from `tabContact Email`" in q and "names" in values:
			parents = set(values["names"])
			return [
				_Dict(parent=r["parent"], email_id=r["email_id"])
				for r in self.tables["Contact Email"]
				if r["parent"] in parents
			]
		if "from `tabContact Email`" in q:
			wanted = {_ci(e) for e in values["emails"]}
			return [
				_Dict(parent=r["parent"], email_id=r["email_id"])
				for r in self.tables["Contact Email"]
				if _matches(q, "email_id", r["email_id"], wanted)
			]
		if q.startswith("select distinct email from `tabCampaign Recipient` where status = %(failed)s and"):
			wanted = set(values["emails"])
			return [
				r["email"]
				for r in self.tables["Campaign Recipient"]
				if r.get("status") == values["failed"] and _matches(q, "email", r["email"], wanted)
			]
		if q.startswith("select name from `tabEmail Group Member` where unsubscribed = 0 and"):
			wanted = {_ci(values["email"])}
			return [
				r["name"]
				for r in self.tables["Email Group Member"]
				if r["unsubscribed"] == 0 and _matches(q, "email", r["email"], wanted)
			]
		if q.startswith("select email from `tabEmail Group Member` where unsubscribed = 1 and"):
			wanted = {_ci(e) for e in values["emails"]}
			return [
				r["email"]
				for r in self.tables["Email Group Member"]
				if r["unsubscribed"] == 1 and _matches(q, "email", r["email"], wanted)
			]
		if q.startswith(
			"select email from `tabEmail Unsubscribe` where (global_unsubscribe = 1 or reference_doctype in"
		):
			wanted = {_ci(e) for e in values["emails"]}
			return [
				r["email"]
				for r in self.tables["Email Unsubscribe"]
				if (r.get("global_unsubscribe") or r.get("reference_doctype") in values["references"])
				and _matches(q, "email", r["email"], wanted)
			]
		if q.startswith("select distinct email_group, owner, modified_by from `tabEmail Group Member`"):
			assert "and ifnull(unsubscribed, 0) = 0" in q, "only members who would receive it count"
			seen = {
				(r["email_group"], r.get("owner"), r.get("modified_by"))
				for r in self.tables["Email Group Member"]
				if r.get("email_group") in values["groups"] and not r.get("unsubscribed")
			}
			return [_Dict(email_group=g, owner=o, modified_by=m) for g, o, m in sorted(seen, key=str)]
		if q.startswith("select distinct n.name from `tabNewsletter` n join `tabNewsletter Email Group` g"):
			return self._campaign_sql(q, values)
		if "from `tabDynamic Link` dl" in q:
			names = set(values["names"])
			customers = {c["name"]: c for c in self.tables["Customer"]}
			return [
				_Dict(
					parent=r["parent"],
					link_name=r["link_name"],
					customer_name=customers[r["link_name"]]["customer_name"],
				)
				for r in self.tables["Dynamic Link"]
				if r["parent"] in names and r["link_doctype"] == "Customer" and r["link_name"] in customers
			]
		match = re.search(r"from `tab(Contact|Lead)` where (.*)$", q)
		if match:
			doctype, where = match.groups()
			columns = self._select(q)
			if where.startswith("name in"):
				keep = lambda row: row["name"] in set(values["names"])  # noqa: E731
			elif where.startswith("name = %s"):
				keep = lambda row: row["name"] == values[0]  # noqa: E731
			else:
				fields = re.findall(r"`(\w+)`\)*\s*in %\(emails\)s", where)
				assert fields, where
				wanted = {_ci(e) for e in values["emails"]}
				keep = lambda row: any(_matches(where, f, row.get(f), wanted) for f in fields)  # noqa: E731
			return [_Dict({c: row.get(c) for c in columns}) for row in self.tables[doctype] if keep(row)]
		raise AssertionError(f"unexpected query: {q}")

	def _campaign_sql(self, q, values):
		"""A query over campaigns and their Email Groups, run for real in SQLite over the Newsletters in
		``docs``. Its grouping, ``ifnull`` and ``coalesce`` then mean what they say; a hand-written copy of
		the condition passed whatever the SQL said, parentheses dropped included."""
		db = sqlite3.connect(":memory:")
		db.execute("create table `tabNewsletter` (name text, email_sent int, custom_campaign_status text)")
		db.execute(
			"create table `tabNewsletter Email Group` (parent text, parenttype text, email_group text)"
		)
		for name, doc in self.docs.items():
			if doc.doctype != "Newsletter":
				continue
			db.execute(
				"insert into `tabNewsletter` values (?, ?, ?)",
				(name, doc.get("email_sent"), doc.get("custom_campaign_status")),
			)
			for row in doc.get("email_group") or []:
				db.execute(
					"insert into `tabNewsletter Email Group` values (?, 'Newsletter', ?)",
					(name, row.get("email_group")),
				)
		return [row[0] for row in db.execute(re.sub(r"%\((\w+)\)s", r":\1", q), values)]

	def set_value(self, doctype, name, field, value=None, *a, **k):
		values = field if isinstance(field, dict) else {field: value}
		self.set_values.append((doctype, name, dict(values)))
		for row in self.tables.get(doctype, []):
			if row["name"] == name:
				row.update(values)

	def get_value(self, doctype, name, field, *a, as_dict=False, **k):
		if doctype == "User":
			return name if "@" in str(name) else None
		if doctype == "Newsletter":
			row = self.docs[name].as_dict() if name in self.docs else None
		else:
			row = next((r for r in self.tables.get(doctype, []) if r.get("name") == name), None)
		if row is None:
			return None
		if isinstance(field, (list, tuple)):
			found = {f: row.get(f) for f in field}
			return _Dict(found) if as_dict else tuple(found.values())
		return row.get(field)

	def delete(self, doctype, filters):
		self.deleted.append((doctype, filters))
		names = set(filters.get("name", ("in", []))[1]) if "name" in filters else None
		parents = set(filters.get("parent", ("in", []))[1]) if "parent" in filters else None
		rows = self.tables[doctype]
		self.tables[doctype] = [
			r
			for r in rows
			if not (
				(
					names is not None
					and r["name"] in names
					and ("status" not in filters or r.get("status") == filters["status"])
				)
				or (parents is not None and r["parent"] in parents)
			)
		]

	def exists(self, doctype, name):
		return any(r["name"] == name for r in self.tables.get(doctype, []))

	def get_default(self, key):
		return self.defaults.get(key)

	def bulk_insert(self, doctype, fields, values, ignore_duplicates=False, **k):
		self.tables[doctype] += [dict(zip(fields, row, strict=True)) for row in values]

	def commit(self):
		self.commits += 1

	def rollback(self):
		self.rollbacks += 1


class FakeDoc:
	"""Enough of a frappe Document for the campaign code."""

	doctype = "Newsletter"

	def __init__(self, **values):
		self.__dict__.update(values)
		self.flags = _Dict()
		self.comments = []
		self.db_sets = []

	def get(self, key, default=None):
		return self.__dict__.get(key, default)

	def set(self, key, value):
		setattr(self, key, value)

	def as_dict(self):
		return {k: v for k, v in self.__dict__.items() if k not in ("flags", "comments", "db_sets")}

	def is_new(self):
		return bool(self.__dict__.get("__islocal"))

	def check_permission(self, ptype="read"):
		if ptype not in self.__dict__.get("allowed", ("read", "write")):
			raise PermissionError_(ptype)

	def db_set(self, field, value=None, *a, **k):
		values = field if isinstance(field, dict) else {field: value}
		self.db_sets.append(dict(values))
		self.__dict__.update(values)

	def add_comment(self, comment_type, text):
		self.comments.append(text)

	def get_recipients(self):
		"""A ``recipients`` list when the test gives one; else, as the newsletter app reads them, the
		subscribed members of the campaign's Email Groups."""
		if "recipients" in self.__dict__:
			return list(self.__dict__["recipients"] or [])
		import frappe

		groups = {row.get("email_group") for row in self.__dict__.get("email_group") or []}
		return sorted(
			{
				r["email"]
				for r in frappe.db.tables["Email Group Member"]
				if r.get("email_group") in groups and not r.get("unsubscribed")
			}
		)

	def get_newsletter_attachments(self):
		return [{"file_url": row["attachment"]} for row in self.__dict__.get("attachments", [])]

	def add_source(self, body, medium=None):
		return body


def install_frappe_stub():
	import jinja2

	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	verified = types.ModuleType("frappe.utils.verified_command")
	limiter = types.ModuleType("frappe.rate_limiter")
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	database = types.ModuleType("frappe.database")
	database_utils = types.ModuleType("frappe.database.utils")

	class Document(FakeDoc):
		pass

	jenv = jinja2.Environment()
	utils.now_datetime = lambda: NOW
	utils.now = lambda: NOW.isoformat(sep=" ")
	utils.escape_html = lambda value: html.escape(str(value or ""), quote=True)
	utils.get_url = lambda path="": "https://erp.example.com" + (path or "")
	utils.md_to_html = lambda text: f"<p>{text}</p>"
	utils.get_datetime = lambda value: (
		value if isinstance(value, datetime.datetime) else datetime.datetime.fromisoformat(str(value))
	)
	utils.verified_command = verified
	utils.get_imaginary_pixel_response = lambda: {
		"type": "binary",
		"filename": "imaginary_pixel.png",
		"filecontent": b"\x89PNG",
	}
	utils.getdate = lambda value=None: NOW.date()
	utils.cint = lambda value: int(float(value or 0))
	# Outside a request frappe runs the callback at once, which is what a test wants.
	database_utils.commit_after_response = lambda fn: fn()
	database.utils = database_utils
	verified.get_secret = lambda: SECRET
	limiter.rate_limit = lambda *a, **k: lambda fn: fn
	document.Document = Document
	model.document = document

	frappe.utils = utils
	frappe.rate_limiter = limiter
	frappe.model = model
	frappe.database = database
	frappe._ = lambda message=None, *a, **k: message
	frappe._dict = _Dict
	frappe.whitelist = lambda *a, **k: lambda fn: fn
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError_
	frappe.db = FakeDB()
	frappe.flags = _Dict()
	frappe.session = types.SimpleNamespace(user="sender@example.com", data={})
	frappe.local = types.SimpleNamespace(
		request_ip="203.0.113.9", response=_Dict(), form_dict=_Dict(), request=None
	)
	frappe.sent = []
	frappe.errors = []
	frappe.messages = []
	frappe.inserted = []
	frappe.docs = frappe.db.docs
	frappe.settings = {}
	frappe.not_queued = set()
	frappe.response = frappe.local.response
	frappe.cache = types.SimpleNamespace()
	frappe.groups = {}
	hashes = iter(range(1, 10_000))
	frappe.generate_hash = lambda length=10: f"h{next(hashes):0{length - 1}d}"

	class Group(FakeDoc):
		doctype = "Email Group"

		def update_total_subscribers(self):
			self.totals = sum(
				1
				for r in frappe.db.tables["Email Group Member"]
				if r.get("email_group") == self.name and not r["unsubscribed"]
			)

	def render_template(template, context=None, is_path=None, safe_render=True, **k):
		assert is_path is False, "user-written content must never be taken for a template path"
		# frappe 16.63.2 reads a file whenever guess_is_path says so, whatever is_path is.
		text = template or ""
		assert not (
			"\n" not in text
			and "." in text
			and text.rsplit(".")[-1] in ("html", "css", "scss", "py", "md", "json", "js", "xml", "txt")
		), f"frappe would read this as a file name: {text!r}"
		return jenv.from_string(text).render(**(context or {}))

	def throw(message, exc=ValidationError, title=None):
		raise exc(message)

	def sendmail(**kwargs):
		frappe.sent.append(dict(kwargs, flag=frappe.flags.get("ee_list_unsubscribe")))
		# What frappe 16.63.2 returns: the Email Queue document, or [] when it queues nothing (an
		# address on the global unsubscribe list, one ending in .invalid, one it cannot parse).
		if kwargs["recipients"][0] in frappe.not_queued:
			return []
		return types.SimpleNamespace(name=f"EQ-{len(frappe.sent)}")

	def get_doc(arg, name=None, *a, **k):
		if isinstance(arg, dict):
			record = types.SimpleNamespace(**arg)

			def insert(**kw):
				if arg.get("doctype") == "Campaign Recipient":
					record.name = f"CR-{len(frappe.db.tables['Campaign Recipient']) + 1}"
					frappe.db.tables["Campaign Recipient"].append(dict(arg, name=record.name))
				elif arg.get("doctype") == "Email Group":
					record.name = arg["title"]  # autoname field:title
					frappe.db.tables["Email Group"].append({"name": record.name})
				else:
					frappe.inserted.append(arg)
				return record

			record.insert = insert
			return record
		if arg == "Email Group":
			return frappe.groups.setdefault(name, Group(name=name))
		return frappe.docs[name]

	def get_all(doctype, filters=None, pluck=None, order_by=None, **k):
		filters = filters or {}
		if doctype == "Email Group Member":
			rows = [
				_Dict(r)
				for r in frappe.db.tables[doctype]
				if all(_ci(r.get(f)) == _ci(v) if f == "email" else r.get(f) == v for f, v in filters.items())
			]
		elif doctype == "Email Queue":
			rows = [r for r in frappe.db.tables[doctype] if all(r.get(f) == v for f, v in filters.items())]
		elif doctype in ("Campaign Recipient", "Campaign Audience"):

			def matches(row, field, value):
				if isinstance(value, tuple) and value[0] == "in":
					return row.get(field) in value[1]
				if isinstance(value, tuple) and value == ("is", "not set"):
					return not row.get(field)
				return row.get(field) == value

			rows = [r for r in frappe.db.tables[doctype] if all(matches(r, f, v) for f, v in filters.items())]
		elif doctype == "Newsletter":
			rows = [
				{"name": n}
				for n, d in frappe.docs.items()
				if d.get("custom_campaign_status") == filters.get("custom_campaign_status")
			]
		else:
			rows = []
		return [r[pluck] for r in rows] if pluck else rows

	def get_cached_doc(doctype, *a, **k):
		if doctype != "Marketing Email Settings":
			raise AssertionError(doctype)
		return FakeDoc(**frappe.settings)

	frappe.render_template = render_template
	frappe.throw = throw
	frappe.sendmail = sendmail
	frappe.get_doc = get_doc
	frappe.get_all = get_all
	frappe.get_cached_doc = get_cached_doc
	frappe.get_roles = lambda user=None: list(frappe.__dict__.get("roles", []))
	frappe.has_permission = lambda *a, **k: True
	frappe.log_error = lambda *a, **k: frappe.errors.append(k.get("title") or (a[0] if a else ""))
	frappe.msgprint = lambda *a, **k: frappe.messages.append(a[0] if a else "")

	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.utils.verified_command"] = verified
	sys.modules["frappe.rate_limiter"] = limiter
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	sys.modules["frappe.database"] = database
	sys.modules["frappe.database.utils"] = database_utils
	return frappe


def install_email_style_stub():
	"""``email_style.wrap`` as far as the campaign needs it: the body and the campaign footer."""
	style = types.ModuleType("erpnext_enhancements.email_style")
	style.calls = []
	style.broken = False
	# The shell's own words, and the deploy token the real logo URL carries (it changes on every deploy).
	style.shell = "<html>"
	style.deploy = "deploy-1"

	def logo_url():
		return f"https://erp.example.com/assets/logo.png?v={style.deploy}"

	def wrap(body_html, **kwargs):
		style.calls.append(kwargs)
		if style.broken:
			return body_html  # what the real wrap returns when rendering fails
		campaign = kwargs.get("campaign") or {}
		footer = f'<p>{html.escape(campaign.get("notice") or "")}</p><a href="{html.escape(campaign.get("unsubscribe_url") or "")}">Unsubscribe</a>'
		return f'{style.shell}<img src="{logo_url()}">{body_html}{footer}</html>'

	style.wrap = wrap
	style.logo_url = logo_url
	sys.modules["erpnext_enhancements.email_style"] = style
	import erpnext_enhancements

	erpnext_enhancements.email_style = style
	return style


FRESH = (
	PKG,
	"erpnext_enhancements.email_style",
	"erpnext_enhancements.marketing.doctype.marketing_email_settings",
	"erpnext_enhancements.marketing.doctype.campaign_audience",
)


@pytest.fixture()
def env():
	saved = {
		name: module for name, module in sys.modules.items() if name == "frappe" or name.startswith("frappe.")
	}
	frappe = install_frappe_stub()
	for name in list(sys.modules):
		if name.startswith(FRESH):
			del sys.modules[name]
	style = install_email_style_stub()
	modules = {
		name: importlib.import_module(f"{PKG}.{name}")
		for name in (
			"rules",
			"links",
			"consent",
			"recipients",
			"unsubscribe",
			"audience_rules",
			"mx",
			"tracking",
			"audiences",
			"sending",
			"newsletter",
			"headers",
			"newsletter_guard",
		)
	}
	yield types.SimpleNamespace(frappe=frappe, db=frappe.db, style=style, **modules)
	for name in list(sys.modules):
		if name.startswith(FRESH) or name == "frappe" or name.startswith("frappe."):
			del sys.modules[name]
	sys.modules.update(saved)


def _people(db):
	db.tables["Contact"] += [
		{
			"name": "C-1",
			"email_id": "",
			"custom_email": "Pat@Example.com",
			"custom_secondary_email_address": "",
			"unsubscribed": 0,
			"first_name": "Pat",
			"last_name": "Lee",
			"full_name": "Pat Lee",
			"custom_marketing_email": "Not asked",
		},
		{
			"name": "C-2",
			"email_id": "",
			"custom_email": "",
			"custom_secondary_email_address": "",
			"unsubscribed": 0,
			"first_name": "",
			"last_name": "",
			"full_name": "",
			"custom_marketing_email": "Subscribed",
		},
		{
			"name": "C-3",
			"email_id": "sam@example.com",
			"custom_email": "",
			"custom_secondary_email_address": "pat@example.com ",
			"unsubscribed": 0,
			"first_name": "Sam",
			"last_name": "Ray",
			"full_name": "Sam Ray",
			"custom_marketing_email": "Not asked",
		},
	]
	db.tables["Contact Email"] += [{"parent": "C-2", "email_id": "PAT@example.com"}]
	db.tables["Lead"] += [
		{
			"name": "L-1",
			"email_id": "lee@example.com",
			"custom_contact_email": "",
			"custom_account_email": "",
			"unsubscribed": 0,
			"first_name": "Lee",
			"last_name": "Kim",
			"lead_name": "Lee Kim",
			"company_name": "Kim Pools",
			"custom_marketing_email": "Not asked",
		},
		{
			"name": "L-2",
			"email_id": "",
			"custom_contact_email": "pat@example.com",
			"custom_account_email": "",
			"unsubscribed": 0,
			"first_name": "Pat",
			"last_name": "",
			"lead_name": "Pat",
			"company_name": "",
			"custom_marketing_email": "Not asked",
		},
	]
	db.tables["Customer"] += [{"name": "CUST-1", "customer_name": "Acme Water Gardens"}]
	db.tables["Dynamic Link"] += [{"parent": "C-1", "link_doctype": "Customer", "link_name": "CUST-1"}]
	db.tables["Email Group Member"] += [
		{"name": "EGM-1", "email": "pat@example.com", "unsubscribed": 0},
		{"name": "EGM-2", "email": "PAT@EXAMPLE.COM", "unsubscribed": 0},
		{"name": "EGM-3", "email": "lee@example.com", "unsubscribed": 0},
	]


# --- consent -------------------------------------------------------------------------------------


def test_records_come_from_every_address_field(env):
	_people(env.db)
	found = env.consent.records_for(["pat@example.com", "Lee@Example.com", "nobody@example.com", "bad"])
	pat = {(r["doctype"], r["name"]) for r in found["pat@example.com"]}
	# custom_email, the secondary address (with a trailing space), the Contact Email table, a Lead's
	# custom_contact_email: every record that holds the address.
	assert pat == {("Contact", "C-1"), ("Contact", "C-2"), ("Contact", "C-3"), ("Lead", "L-2")}
	assert {r["name"] for r in found["lee@example.com"]} == {"L-1"}
	assert found["nobody@example.com"] == []
	assert "bad" not in found


def test_a_missing_column_or_table_is_skipped_not_assumed(env):
	_people(env.db)
	env.db.columns["Contact"].discard("custom_marketing_email")
	env.db.columns["Lead"].discard("custom_contact_email")
	found = env.consent.records_for(["pat@example.com"])
	assert {r["name"] for r in found["pat@example.com"]} == {"C-1", "C-2", "C-3"}
	assert all(r["value"] == "Not asked" for r in found["pat@example.com"])
	del env.db.columns["Lead"]  # has_column raises on a missing table
	assert {r["doctype"] for r in env.consent.records_for(["lee@example.com"])["lee@example.com"]} == set()


def test_one_unsubscribed_record_refuses_the_address(env):
	_people(env.db)
	assert env.consent.refused(["pat@example.com", "lee@example.com"]) == set()
	env.db.tables["Lead"][1]["unsubscribed"] = 1
	assert env.consent.refused(["pat@example.com", "lee@example.com"]) == {"pat@example.com"}
	assert env.consent.consent_by_address(["lee@example.com"]) == {"lee@example.com": "Not asked"}


def test_an_unsubscribe_marks_a_member_row_stored_with_spaces(env):
	_people(env.db)
	env.db.tables["Email Group Member"].append(
		{"name": "EGM-4", "email": " Pat@Example.com ", "unsubscribed": 0}
	)
	changed = env.consent.unsubscribe("pat@example.com", "One-click unsubscribe", campaign="NEWS-1")
	assert changed["members"] == 3
	assert [m["unsubscribed"] for m in env.db.tables["Email Group Member"]] == [1, 1, 0, 1]


def test_an_unsubscribe_sets_every_record_and_never_the_global_list(env):
	_people(env.db)
	changed = env.consent.unsubscribe(
		"PAT@example.com", "One-click unsubscribe", ip="198.51.100.7", campaign="NEWS-1"
	)
	assert changed == {"records": 4, "members": 2}
	for doctype, name in (("Contact", "C-1"), ("Contact", "C-2"), ("Contact", "C-3"), ("Lead", "L-2")):
		row = next(r for r in env.db.tables[doctype] if r["name"] == name)
		assert row["unsubscribed"] == 1
		assert row["custom_marketing_email"] == "Unsubscribed"
		assert row["custom_marketing_email_source"] == "One-click unsubscribe"
		assert row["custom_marketing_email_ip"] == "198.51.100.7"
		assert row["custom_marketing_email_on"] == NOW
	assert [m["unsubscribed"] for m in env.db.tables["Email Group Member"]] == [1, 1, 0]
	assert env.db.tables["Email Unsubscribe"] == []
	assert env.db.tables["Email Group Member"][0]["email"] == "pat@example.com"
	assert not any(i.get("doctype") == "Email Unsubscribe" for i in env.frappe.inserted)
	notes = [i for i in env.frappe.inserted if i["doctype"] == "Comment"]
	assert len(notes) == 4 and "NEWS-1" in notes[0]["content"]
	# Again: nothing left to change, and the first date stands.
	assert env.consent.unsubscribe("pat@example.com", "Unsubscribe page") == {"records": 0, "members": 0}
	assert env.consent.unsubscribe("not an address", "Unsubscribe page") == {"records": 0, "members": 0}


def _validated(env, before, **after):
	doc = FakeDoc(doctype="Contact", **after)
	doc.meta = types.SimpleNamespace(has_field=lambda f: f in ("custom_marketing_email", "unsubscribed"))
	doc.get_doc_before_save = lambda: FakeDoc(**before) if before is not None else None
	if before is None:
		doc.__dict__["__islocal"] = 1
	env.consent.on_validate(doc)
	return doc


SELF_UNSUBSCRIBED = {
	"custom_marketing_email": "Unsubscribed",
	"unsubscribed": 1,
	"custom_marketing_email_on": datetime.datetime(2026, 12, 1, 8, 0),
	"custom_marketing_email_source": "One-click unsubscribe",
	"custom_marketing_email_ip": "198.51.100.7",
}


def test_a_persons_own_unsubscribe_survives_staff_and_imports(env):
	for after in (
		{"custom_marketing_email": "Unsubscribed", "unsubscribed": 0},
		{"custom_marketing_email": "Not asked", "unsubscribed": 0},
		{"custom_marketing_email": "Subscribed", "unsubscribed": 0},
	):
		with pytest.raises(ValidationError, match="only they can take that back"):
			_validated(env, SELF_UNSUBSCRIBED, **after)
	env.frappe.flags.in_import = True
	with pytest.raises(ValidationError, match="only they can take that back"):
		_validated(env, SELF_UNSUBSCRIBED, custom_marketing_email="Not asked", unsubscribed=0)


def test_staff_and_imports_cannot_subscribe_anyone(env):
	with pytest.raises(ValidationError, match="Only the person can subscribe"):
		_validated(
			env,
			{"custom_marketing_email": "Not asked", "unsubscribed": 0},
			custom_marketing_email="Subscribed",
		)
	env.frappe.flags.in_import = True
	with pytest.raises(ValidationError, match="Only the person can subscribe"):
		_validated(env, None, custom_marketing_email="Subscribed", unsubscribed=0)


def test_the_consent_stamp_is_written_by_a_change_and_never_by_the_request(env):
	# Nothing changed: the date, source and IP stay as stored, whatever the form posted. Without this,
	# one save could relabel a person's own unsubscribe "Staff edit" and the next could clear it.
	doc = _validated(
		env,
		SELF_UNSUBSCRIBED,
		custom_marketing_email="Unsubscribed",
		unsubscribed=1,
		custom_marketing_email_on="2020-01-01 00:00:00",
		custom_marketing_email_source="Staff edit",
		custom_marketing_email_ip="",
	)
	assert doc.custom_marketing_email_source == "One-click unsubscribe"
	assert doc.custom_marketing_email_ip == "198.51.100.7"
	assert doc.custom_marketing_email_on == SELF_UNSUBSCRIBED["custom_marketing_email_on"]
	# A new record cannot arrive already wearing a person's own unsubscribe.
	doc = _validated(
		env,
		None,
		custom_marketing_email="Not asked",
		unsubscribed=0,
		custom_marketing_email_source="One-click unsubscribe",
		custom_marketing_email_ip="203.0.113.1",
	)
	assert doc.get("custom_marketing_email_source") is None and doc.get("custom_marketing_email_ip") is None
	doc = _validated(
		env,
		None,
		custom_marketing_email="Unsubscribed",
		custom_marketing_email_source="One-click unsubscribe",
	)
	assert doc.custom_marketing_email_source == "Staff edit"
	# An import is stamped as one.
	env.frappe.flags.in_import = True
	doc = _validated(
		env, {"custom_marketing_email": "Not asked", "unsubscribed": 0}, custom_marketing_email="Unsubscribed"
	)
	assert (doc.unsubscribed, doc.custom_marketing_email_source) == (1, "Data Import")


def test_without_a_before_copy_the_stored_row_decides(env):
	env.db.tables["Contact"].append(dict(SELF_UNSUBSCRIBED, name="C-9"))
	doc = FakeDoc(doctype="Contact", name="C-9", custom_marketing_email="Not asked", unsubscribed=0)
	doc.meta = types.SimpleNamespace(has_field=lambda f: True)
	doc.get_doc_before_save = lambda: None
	with pytest.raises(ValidationError, match="only they can take that back"):
		env.consent.on_validate(doc)


def test_a_persons_own_unsubscribe_replaces_a_staff_one(env):
	_people(env.db)
	for row in env.db.tables["Contact"]:
		row.update(
			custom_marketing_email="Unsubscribed", unsubscribed=1, custom_marketing_email_source="Staff edit"
		)
	changed = env.consent.unsubscribe("pat@example.com", "Unsubscribe page", ip="198.51.100.7")
	assert changed["records"] == 4, "three Contacts relabelled as the person's own, and the Lead"
	assert {r["custom_marketing_email_source"] for r in env.db.tables["Contact"] if r["name"] != "C-3"} == {
		"Unsubscribe page"
	}
	assert env.consent.unsubscribe("pat@example.com", "One-click unsubscribe")["records"] == 0


def test_an_address_with_no_contact_keeps_its_refusal_in_every_other_list(env):
	_people(env.db)
	env.db.tables["Email Group Member"] += [
		{"name": "EGM-9", "email_group": "Old list", "email": " Ann@Example.com", "unsubscribed": 1},
	]
	env.db.tables["Email Unsubscribe"] += [
		{"name": "EU-1", "email": "bo@example.com", "global_unsubscribe": 1},
		{
			"name": "EU-2",
			"email": "cy@example.com",
			"reference_doctype": "Newsletter",
			"reference_name": "N-0",
		},
		{
			"name": "EU-3",
			"email": "di@example.com",
			"reference_doctype": "Sales Invoice",
			"reference_name": "S",
		},
	]
	asked = ["ann@example.com", "bo@example.com", "cy@example.com", "di@example.com", "lee@example.com"]
	assert env.consent.refusals_elsewhere(asked) == {
		"ann@example.com": "Email Group Member",
		"bo@example.com": "Email Unsubscribe",
		"cy@example.com": "Email Unsubscribe",
	}
	assert env.consent.refused(asked) == {"ann@example.com", "bo@example.com", "cy@example.com"}
	# Tables a site does not have yet are skipped, never assumed.
	del env.db.columns["Email Unsubscribe"]
	assert set(env.consent.refusals_elsewhere(asked)) == {"ann@example.com"}


def test_an_address_stored_with_a_leading_space_is_still_found(env):
	# MariaDB ignores case and trailing spaces in a comparison, never leading ones.
	_people(env.db)
	env.db.tables["Contact"][0]["custom_email"] = "  Pat@Example.com"
	env.db.tables["Contact Email"][0]["email_id"] = " PAT@example.com"
	env.db.tables["Lead"][0]["email_id"] = " lee@example.com"
	found = env.consent.records_for(["pat@example.com", "lee@example.com"])
	assert {r["name"] for r in found["pat@example.com"]} == {"C-1", "C-2", "C-3", "L-2"}
	assert {r["name"] for r in found["lee@example.com"]} == {"L-1"}


def test_a_staff_edit_is_stamped_and_kept_in_step_with_the_box(env):
	doc = _validated(
		env,
		{"custom_marketing_email": "Not asked", "unsubscribed": 0},
		custom_marketing_email="Unsubscribed",
		unsubscribed=0,
	)
	assert (doc.custom_marketing_email, doc.unsubscribed) == ("Unsubscribed", 1)
	assert doc.custom_marketing_email_source == "Staff edit"
	assert doc.custom_marketing_email_on == NOW
	assert doc.custom_marketing_email_ip == ""

	doc = _validated(
		env,
		{"custom_marketing_email": "Subscribed", "unsubscribed": 0},
		custom_marketing_email="Subscribed",
		unsubscribed=1,
	)
	assert (doc.custom_marketing_email, doc.custom_marketing_email_source) == (
		"Unsubscribed",
		"Unsubscribed box",
	)

	doc = _validated(
		env,
		{"custom_marketing_email": "Subscribed", "unsubscribed": 0},
		custom_marketing_email="Subscribed",
		unsubscribed=0,
	)
	assert doc.get("custom_marketing_email_source") is None, "nothing changed, nothing stamped"

	doc = _validated(env, None, custom_marketing_email=None, unsubscribed=1)
	assert (doc.custom_marketing_email, doc.custom_marketing_email_source) == (
		"Unsubscribed",
		"Unsubscribed box",
	)


def test_the_hook_does_nothing_before_the_field_exists(env):
	doc = FakeDoc(doctype="Contact", unsubscribed=1)
	doc.meta = types.SimpleNamespace(has_field=lambda f: False)
	doc.get_doc_before_save = lambda: pytest.fail("must not even look")
	env.consent.on_validate(doc)
	assert doc.get("custom_marketing_email") is None


def test_merge_fields_prefer_a_named_contact_then_a_lead(env):
	_people(env.db)
	found = env.consent.people(
		["pat@example.com", "lee@example.com", "sam@example.com", "nobody@example.com"]
	)
	assert found["pat@example.com"]["first_name"] == "Pat"
	assert found["pat@example.com"]["account_name"] == "Acme Water Gardens"
	assert found["sam@example.com"]["first_name"] == "Sam"
	assert found["lee@example.com"] == {
		"first_name": "Lee",
		"last_name": "Kim",
		"full_name": "Lee Kim",
		"account_name": "Kim Pools",
		"contact": None,
		"lead": "L-1",
		"customer": None,
	}
	assert (found["pat@example.com"]["contact"], found["pat@example.com"]["customer"]) == ("C-1", "CUST-1")
	assert "nobody@example.com" not in found


# --- links and the guest endpoints ---------------------------------------------------------------


def _query(url):
	return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def test_both_links_are_signed_for_one_address_and_one_campaign(env):
	page = env.links.page_url("Pat@Example.com", "NEWS-1")
	one_click = env.links.one_click_url("pat@example.com", "NEWS-1")
	assert page.startswith("https://erp.example.com/email-preferences?")
	assert one_click.startswith(
		"https://erp.example.com/api/method/erpnext_enhancements.marketing.email_campaigns.unsubscribe.one_click?"
	)
	q = _query(page)
	assert q["email"] == "pat@example.com" and q["campaign"] == "NEWS-1"
	assert q == _query(one_click)
	assert env.links.verify(q["email"], q["campaign"], q["sig"])
	assert not env.links.verify("sam@example.com", q["campaign"], q["sig"])
	assert not env.links.verify(q["email"], "NEWS-2", q["sig"])


def test_one_click_unsubscribes_and_an_altered_link_writes_nothing(env):
	_people(env.db)
	q = _query(env.links.one_click_url("pat@example.com", "NEWS-1"))
	assert env.unsubscribe.one_click(q["email"], "NEWS-1", "0" * 64) == {"ok": False}
	assert env.frappe.local.response.http_status_code == 403
	assert env.db.set_values == []
	assert env.unsubscribe.one_click(**q) == {"ok": True}
	row = env.db.tables["Contact"][0]
	assert (row["custom_marketing_email_source"], row["custom_marketing_email_ip"]) == (
		"One-click unsubscribe",
		"203.0.113.9",
	)


def test_the_page_button_records_its_own_source(env):
	_people(env.db)
	q = _query(env.links.page_url("lee@example.com", "NEWS-1"))
	assert env.unsubscribe.confirm(**q) == {"ok": True}
	assert env.db.tables["Lead"][0]["custom_marketing_email_source"] == "Unsubscribe page"


def test_the_guest_endpoints_are_post_only_and_rate_limited():
	tree = ast.parse((APP / "marketing" / "email_campaigns" / "unsubscribe.py").read_text(encoding="utf-8"))
	found = {}
	for node in tree.body:
		if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
			found[node.name] = [ast.unparse(d) for d in node.decorator_list]
	assert set(found) == {"one_click", "confirm"}
	for name, decorators in found.items():
		assert decorators[0] == "frappe.whitelist(allow_guest=True, methods=['POST'])", name
		assert decorators[1].startswith("rate_limit("), name
	register = json.loads((APP / "tests" / "data" / "guest_endpoints.json").read_text(encoding="utf-8"))
	for name in found:
		assert f"{PKG}.unsubscribe.{name}" in register


# --- the one-click headers -----------------------------------------------------------------------


def _email_object(recipients, cc=None, bcc=None):
	msg = MIMEMultipart("alternative", policy=email.policy.SMTP)
	msg["Subject"] = "Spring service"
	msg.attach(MIMEText("<p>Hi</p>", "html"))
	return types.SimpleNamespace(recipients=recipients, cc=cc or [], bcc=bcc or [], msg_root=msg)


def test_the_headers_go_on_the_flagged_email_and_stay_on_one_line(env):
	url = env.links.one_click_url("pat@example.com", "NEWS-1")
	assert len(url) > 150
	env.frappe.flags.ee_list_unsubscribe = {"recipient": "pat@example.com", "url": url}
	mail = _email_object(["Pat@Example.com"])
	env.headers.add_list_unsubscribe(mail)
	env.headers.add_list_unsubscribe(mail)  # twice: still one of each
	text = mail.msg_root.as_string(policy=email.policy.SMTP)
	assert text.count("List-Unsubscribe:") == 1
	assert f"List-Unsubscribe: <{url}>\r\n" in text
	assert "List-Unsubscribe-Post: List-Unsubscribe=One-Click\r\n" in text
	assert "=?" not in text.split("\r\n\r\n")[0], "no encoded words in the headers"


@pytest.mark.parametrize(
	"flag,recipients,cc",
	[
		(None, ["pat@example.com"], None),
		(
			{"recipient": "pat@example.com", "url": "https://x.test/u"},
			["pat@example.com", "sam@example.com"],
			None,
		),
		({"recipient": "pat@example.com", "url": "https://x.test/u"}, ["sam@example.com"], None),
		(
			{"recipient": "pat@example.com", "url": "https://x.test/u"},
			["pat@example.com"],
			["sam@example.com"],
		),
		(
			{"recipient": "pat@example.com", "url": "https://x.test/u\r\nBcc: x@example.com"},
			["pat@example.com"],
			None,
		),
	],
)
def test_every_other_email_passes_untouched(env, flag, recipients, cc):
	env.frappe.flags.ee_list_unsubscribe = flag
	mail = _email_object(recipients, cc)
	env.headers.add_list_unsubscribe(mail)
	assert "List-Unsubscribe" not in mail.msg_root


# --- sending -------------------------------------------------------------------------------------


def _approved(env, **extra):
	values = _campaign(
		name="NEWS-1",
		custom_campaign_status="Approved",
		custom_approved_by="approver@example.com",
		recipients=["pat@example.com", "lee@example.com", "sam@example.com", "PAT@example.com"],
		message="<p>Hi {{ first_name or 'there' }} at {{ account_name }}</p>",
		subject="News for {{ first_name or 'you' }}",
	)
	values.update(extra)
	if values.get("recipients") is None:
		values.pop("recipients", None)  # read from its Email Groups' members
	# Stamped as the approve action stamps it: with the recipe of each audience it sends to, how its
	# email is put together, and the people it would go to then.
	values["custom_approval_hash"] = env.rules.approval_hash(env.audiences.reviewed(values))
	doc = FakeDoc(**values)
	env.frappe.docs["NEWS-1"] = doc
	if "custom_approved_people" not in extra:
		doc.custom_approved_people = env.rules.people_text(env.sending.outstanding(doc)[0])
	return doc


def _settings(env, **values):
	env.frappe.settings.update(
		{"enabled": 1, "hourly_rate": 60, "send_window_start": 0, "send_window_end": 24}
	)
	env.frappe.settings.update(values)


def test_a_campaign_email_is_built_for_its_one_recipient(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env)
	env.db.tables["Contact"][0]["first_name"] = "<b>Pat</b>"
	person = env.consent.people(["pat@example.com"])["pat@example.com"]
	subject, body = env.sending.render_for(
		doc, "pat@example.com", person, "Not asked", env.sending.settings()
	)
	assert subject == "News for <b>Pat</b>"  # plain text in a header
	assert "Hi &lt;b&gt;Pat&lt;/b&gt; at Acme Water Gardens" in body  # escaped in HTML
	call = env.style.calls[-1]
	assert call["pillar"] == "service" and call["tagline"] is True
	assert call["campaign"]["notice"] == env.rules.DEFAULT_NOTICE
	assert _query(call["campaign"]["unsubscribe_url"])["email"] == "pat@example.com"
	_, _ = env.sending.render_for(doc, "pat@example.com", person, "Subscribed", env.sending.settings())
	assert env.style.calls[-1]["campaign"]["notice"] == ""


def test_no_email_goes_without_its_unsubscribe_link(env):
	_settings(env)
	doc = _approved(env)
	env.style.broken = True
	with pytest.raises(ValidationError):
		env.sending.render_for(doc, "pat@example.com", None, "Not asked", env.sending.settings())


def test_start_needs_an_approval_and_someone_to_send_to(env):
	_people(env.db)
	_settings(env)
	draft = FakeDoc(**_campaign(recipients=["pat@example.com"]))
	env.frappe.docs["NEWS-1"] = draft
	with pytest.raises(ValidationError):
		env.sending.start(draft)
	doc = _approved(env)
	doc.subject = "Changed after approval"
	# Not refused with the approval left standing: it is taken back, and says why.
	assert env.sending.start(doc) is doc
	assert doc.custom_campaign_status == "Draft" and doc.custom_approval_hash is None
	assert doc.custom_reapproval_reason == env.rules.APPROVAL_PARTS["content"]
	_settings(env, enabled=0)
	with pytest.raises(ValidationError):
		env.sending.start(_approved(env))
	_settings(env, enabled=1)
	empty = _approved(env, recipients=[])
	with pytest.raises(ValidationError):
		env.sending.start(empty)
	doc = _approved(env)
	env.sending.start(doc)
	assert doc.custom_campaign_status == "Sending"
	assert (doc.email_sent, doc.total_recipients, doc.schedule_sending) == (1, 3, 0)
	assert env.frappe.sent == [], "starting queues nothing; the job does"


def test_start_checks_the_campaign_as_stored_under_its_lock_not_the_callers_copy(env):
	_people(env.db)
	_settings(env)
	callers_copy = _approved(env)
	# A save lands after the caller read it: the content is edited, which takes the approval back.
	edited = dict(callers_copy.as_dict(), message="<p>Not what was approved</p>")
	edited.update(custom_campaign_status="Draft", custom_approval_hash=None, custom_approved_by=None)
	env.frappe.docs["NEWS-1"] = FakeDoc(**edited)
	reads = []
	get_doc = env.frappe.get_doc
	env.frappe.get_doc = lambda *a, **k: reads.append(len(env.db.locks)) or get_doc(*a, **k)
	commits = env.db.commits
	with pytest.raises(ValidationError, match="approval"):
		env.sending.start(callers_copy)
	assert env.db.locks == [("NEWS-1", commits + 1)], "committed, then locked"
	assert reads == [1], "read only once the lock is held"
	assert env.frappe.docs["NEWS-1"].custom_campaign_status == "Draft", "nothing written over the edit"
	assert callers_copy.db_sets == [] and env.frappe.docs["NEWS-1"].db_sets == []
	# Unchanged, it starts, and the copy it wrote to is the one it read under the lock.
	stored = _approved(env)
	assert env.sending.start(FakeDoc(**stored.as_dict())) is stored
	assert stored.custom_campaign_status == "Sending"


def test_a_sending_campaign_whose_content_moved_is_paused_before_anything_goes(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending", email_sent=1)
	doc.message = "<p>Changed by a path that skipped validate</p>"
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert env.frappe.sent == [] and env.db.tables["Campaign Recipient"] == []
	assert doc.custom_campaign_status == "Paused", "for a new approval, not stopped for good"
	assert doc.custom_reapproval_reason == env.rules.APPROVAL_PARTS["content"]
	assert (doc.custom_approved_by, doc.custom_approval_hash, doc.custom_approved_people) == (None,) * 3


def test_a_run_skips_an_address_refused_in_another_list(env):
	_people(env.db)
	_settings(env)
	_approved(env, custom_campaign_status="Sending", recipients=["pat@example.com", "lee@example.com"])
	env.db.tables["Email Group Member"].append(
		{"name": "EGM-8", "email_group": "Another list", "email": "lee@example.com", "unsubscribed": 1}
	)
	todo, _consents = env.sending.outstanding(env.frappe.docs["NEWS-1"])
	assert todo == ["pat@example.com"]


def _queue(env, name, recipient, status):
	row = {
		"name": f"Q-{len(env.db.tables['Email Queue']) + 1}",
		"reference_doctype": "Newsletter",
		"reference_name": name,
		"status": status,
	}
	env.db.tables["Email Queue"].append(row)
	env.db.tables["Email Queue Recipient"].append(
		{"name": row["name"] + "-r", "parent": row["name"], "recipient": recipient}
	)


def _logged(env, email, status="Queued", queue=None, campaign="NEWS-1"):
	row = {
		"name": f"CR-{len(env.db.tables['Campaign Recipient']) + 1}",
		"reference_doctype": "Newsletter",
		"campaign": campaign,
		"email": email,
		"status": status,
		"email_queue": queue,
	}
	env.db.tables["Campaign Recipient"].append(row)
	return row


def test_a_run_queues_one_email_per_person_and_checks_consent_again(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending")
	_queue(env, "NEWS-1", "sam@example.com", "Sent")
	env.db.tables["Lead"][0]["custom_marketing_email"] = "Unsubscribed"  # lee unsubscribed after the start
	queued = env.sending.run_one("NEWS-1", env.sending.settings(), budget=10)
	assert queued == 1
	(mail,) = env.frappe.sent
	assert mail["recipients"] == ["pat@example.com"]
	assert mail["subject"] == "News for Pat"
	assert mail["reference_doctype"] == "Newsletter" and mail["reference_name"] == "NEWS-1"
	assert mail["add_unsubscribe_link"] == 0
	assert mail["queue_separately"] is False and mail["delayed"] is True and not mail["now"]
	assert mail["reply_to"] == "replies@example.com"
	assert mail["sender"] == "The team <team@example.com>"
	assert mail["flag"]["recipient"] == "pat@example.com"
	assert _query(mail["flag"]["url"])["campaign"] == "NEWS-1"
	assert env.frappe.flags.ee_list_unsubscribe is None, "the flag never outlives its own email"
	assert doc.custom_campaign_status == "Sending"


def test_the_budget_caps_a_run(env):
	_people(env.db)
	_settings(env)
	_approved(env, custom_campaign_status="Sending")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=2) == 2
	assert [m["recipients"][0] for m in env.frappe.sent] == ["lee@example.com", "pat@example.com"]
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=0) == 0


def test_a_campaign_with_nothing_left_is_marked_sent(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending", recipients=["sam@example.com"])
	_queue(env, "NEWS-1", "sam@example.com", "Not Sent")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert doc.custom_campaign_status == "Sending", "one still waits in the queue"
	env.db.tables["Email Queue"][0]["status"] = "Sent"
	env.sending.run_one("NEWS-1", env.sending.settings(), budget=10)
	assert doc.custom_campaign_status == "Sent"


def test_too_many_refusals_stop_the_campaign_and_delete_what_is_unsent(env):
	_people(env.db)
	_settings(env, failure_check_after=10, max_failure_percent=5)
	doc = _approved(env, custom_campaign_status="Sending")
	for i in range(8):
		_queue(env, "NEWS-1", f"ok{i}@example.com", "Sent")
	for i in range(2):
		_queue(env, "NEWS-1", f"bad{i}@example.com", "Error")
	_queue(env, "NEWS-1", "waiting@example.com", "Not Sent")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert doc.custom_campaign_status == "Stopped"
	assert "2 of the first 10" in doc.custom_stopped_reason
	assert [r["status"] for r in env.db.tables["Email Queue"]].count("Not Sent") == 0
	assert len(env.db.tables["Email Queue"]) == 10
	assert "1 queued emails were deleted" in doc.comments[-1]
	assert env.frappe.sent == []


def test_the_job_queues_only_inside_the_window_and_while_switched_on(env, monkeypatch):
	_people(env.db)
	_approved(env, custom_campaign_status="Sending")
	_settings(env, send_window_start=11, send_window_end=18)  # NOW is 10:30
	env.sending.queue_due_batches()
	assert env.frappe.sent == []
	_settings(env, send_window_start=8, enabled=0)
	env.sending.queue_due_batches()
	assert env.frappe.sent == []
	_settings(env, enabled=1, hourly_rate=12)  # two a run
	env.sending.queue_due_batches()
	assert len(env.frappe.sent) == 2
	assert env.db.commits >= 1


def test_one_failing_campaign_does_not_stop_the_others(env, monkeypatch):
	_people(env.db)
	_settings(env)
	_approved(env, custom_campaign_status="Sending")
	env.frappe.docs["NEWS-2"] = FakeDoc(name="NEWS-2", custom_campaign_status="Sending")
	calls = []

	def run_one(name, values, budget):
		calls.append(name)
		if name == "NEWS-2":
			raise RuntimeError("boom")
		return 1

	monkeypatch.setattr(env.sending, "run_one", run_one)
	env.sending.queue_due_batches()
	assert sorted(calls) == ["NEWS-1", "NEWS-2"]
	assert env.db.rollbacks == 1 and env.frappe.errors


def test_every_email_is_logged_and_nobody_is_tried_twice_after_the_queue_is_cleared(env):
	# frappe deletes Email Queue rows after 30 days; the campaign must not send to everyone again.
	_people(env.db)
	_settings(env)
	_approved(env, custom_campaign_status="Sending")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 3
	rows = env.db.tables["Campaign Recipient"]
	assert sorted(r["email"] for r in rows) == ["lee@example.com", "pat@example.com", "sam@example.com"]
	pat = next(r for r in rows if r["email"] == "pat@example.com")
	assert (pat["status"], pat["contact"], pat["customer"], pat["subject"]) == (
		"Queued",
		"C-1",
		"CUST-1",
		"News for {{ first_name or 'you' }}",
	)
	assert pat["email_queue"].startswith("EQ-")
	assert next(r for r in rows if r["email"] == "lee@example.com")["lead"] == "L-1"
	env.db.tables["Email Queue"].clear()
	env.db.tables["Email Queue Recipient"].clear()
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert len(env.frappe.sent) == 3


def test_an_address_frappe_will_not_queue_is_failed_and_the_campaign_still_finishes(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending", recipients=["pat@example.com"])
	env.frappe.not_queued.add("pat@example.com")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 1
	(row,) = env.db.tables["Campaign Recipient"]
	assert row["status"] == "Failed" and not row.get("email_queue")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert doc.custom_campaign_status == "Sent"
	assert len(env.frappe.sent) == 1, "never tried again"


def test_rows_follow_their_email_queue_rows(env):
	_queue(env, "NEWS-1", "pat@example.com", "Sent")
	_queue(env, "NEWS-1", "lee@example.com", "Error")
	_queue(env, "NEWS-1", "sam@example.com", "Not Sent")
	_logged(env, "pat@example.com", queue="Q-1")
	_logged(env, "lee@example.com", queue="Q-2")
	_logged(env, "sam@example.com", queue="Q-3")
	assert env.recipients.sync("NEWS-1") == 2
	assert [r["status"] for r in env.db.tables["Campaign Recipient"]] == ["Sent", "Failed", "Queued"]
	assert env.db.tables["Campaign Recipient"][0]["sent_on"] == "2026-12-15 10:40:00"


def test_a_run_and_a_stop_take_the_campaigns_row_lock_on_a_fresh_snapshot(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending")
	commits = env.db.commits
	env.sending.run_one("NEWS-1", env.sending.settings(), budget=1)
	# Committed first, then the lock: a plain read before the wait would keep an old snapshot.
	assert env.db.locks[0] == ("NEWS-1", commits + 1)
	_queue(env, "NEWS-1", "lee@example.com", "Not Sent")
	env.db.tables["Campaign Recipient"][0]["email_queue"] = "Q-1"
	assert env.sending.stop(doc, "by hand") == 1
	assert len(env.db.locks) == 2
	assert env.db.tables["Campaign Recipient"][0]["status"] == "Stopped"
	# A stop that finds the campaign no longer sending, once it holds the lock, changes nothing.
	with pytest.raises(ValidationError):
		env.sending.stop(doc, "again")


def test_a_run_that_finds_the_campaign_stopped_under_the_lock_sends_nothing(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending")
	env.frappe.docs["NEWS-1"] = FakeDoc(**dict(doc.as_dict(), custom_campaign_status="Stopped"))
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert env.frappe.sent == [] and env.db.tables["Campaign Recipient"] == []


def test_a_test_send_copied_to_an_always_bcc_mailbox_goes_without_the_one_click_headers(env):
	# frappe adds the account's Always BCC address before the hook runs, and that mailbox's copy is the
	# same message: a one-click header there would let anyone reading it unsubscribe the tester, for
	# good. A campaign never sends through such an account (copied_to), so only a test arrives here.
	env.frappe.flags.ee_list_unsubscribe = {"recipient": "pat@example.com", "url": "https://x.test/u"}
	mail = _email_object(["pat@example.com"], bcc=["archive@example.com"])
	env.headers.add_list_unsubscribe(mail)
	assert "List-Unsubscribe" not in mail.msg_root
	assert "List-Unsubscribe-Post" not in mail.msg_root
	# Without the Bcc the same email still gets them.
	mail = _email_object(["pat@example.com"])
	env.headers.add_list_unsubscribe(mail)
	assert mail.msg_root["List-Unsubscribe"] == "<https://x.test/u>"


def _email_account(monkeypatch, always_bcc):
	"""frappe's EmailAccount.find_outgoing, answering with an account whose Always BCC is given."""
	asked = []

	class EmailAccount:
		@classmethod
		def find_outgoing(cls, match_by_email=None, match_by_doctype=None, _raise_error=False):
			asked.append((match_by_email, match_by_doctype))
			return {"name": "Campaigns", "always_bcc": always_bcc}

	leaf = types.ModuleType("frappe.email.doctype.email_account.email_account")
	leaf.EmailAccount = EmailAccount
	for name in ("frappe.email", "frappe.email.doctype", "frappe.email.doctype.email_account"):
		monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
	monkeypatch.setitem(sys.modules, leaf.__name__, leaf)
	return asked


def test_a_campaign_does_not_start_from_an_account_that_copies_every_email(env, monkeypatch):
	_people(env.db)
	_settings(env)
	asked = _email_account(monkeypatch, "archive@example.com")
	doc = _approved(env)
	with pytest.raises(ValidationError, match="Always BCC"):
		env.sending.start(doc)
	assert set(asked) == {("The team <team@example.com>", "Newsletter")}, "the account frappe would pick"
	assert doc.custom_campaign_status == "Approved" and doc.db_sets == []
	_email_account(monkeypatch, "  ")
	env.sending.start(doc)
	assert doc.custom_campaign_status == "Sending"


def test_a_sending_campaign_stops_once_its_account_copies_every_email(env, monkeypatch):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending")
	_email_account(monkeypatch, "archive@example.com")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert env.frappe.sent == [] and env.db.tables["Campaign Recipient"] == []
	assert doc.custom_campaign_status == "Stopped"
	assert "Always BCC" in doc.custom_stopped_reason


def test_no_email_account_lookup_reads_as_no_copy(env):
	# The stub has no frappe.email: the import fails, and frappe's own send would fail the same way.
	assert env.sending.copied_to(_approved(env)) == ""


def test_the_form_replaces_the_newsletter_apps_endless_poller():
	script = (APP / "public" / "js" / "email_campaigns" / "newsletter_campaign.js").read_text(
		encoding="utf-8"
	)
	assert "update_sending_status(frm)" in script and "update_sending_progress(" in script
	assert 'frm.remove_custom_button(__("Schedule sending"), __("Send"));' in script
	assert "frm.sending_status = setInterval" in script, "the app's on_hide clears it by that name"
	assert 'status !== "Sending"' in script


def test_no_newsletter_table_means_no_work(env):
	del env.db.columns["Newsletter"]
	env.sending.queue_due_batches()
	assert env.frappe.sent == []


def test_a_test_goes_to_the_person_pressing_it_and_is_not_part_of_the_campaign(env):
	_people(env.db)
	_settings(env, enabled=0)  # a test needs no switch
	doc = _approved(env)
	address = env.sending.send_test(doc, "Sam@Example.com")
	assert address == "sam@example.com"
	(mail,) = env.frappe.sent
	assert mail["recipients"] == ["sam@example.com"]
	assert mail["subject"] == "[Test] News for Sam"
	assert mail["reference_doctype"] is None and mail["reference_name"] is None
	assert mail["now"] is True and mail["delayed"] is False
	with pytest.raises(ValidationError):
		env.sending.send_test(doc, "Guest")


# --- the Newsletter form's actions ---------------------------------------------------------------


class _Base(FakeDoc):
	def validate(self):
		self.base_validated = True

	def before_insert(self):
		self.base_inserted = True


def _newsletter(env, **values):
	cls = type("ExtendedNewsletter", (env.newsletter.CampaignNewsletter, _Base), {})
	return cls(**values)


def _browser(env, monkeypatch, value=True):
	approval = types.ModuleType("erpnext_enhancements.marketing.publish.approval")
	approval.browser_request = lambda: value
	monkeypatch.setitem(sys.modules, "erpnext_enhancements.marketing.publish.approval", approval)
	import erpnext_enhancements.marketing.publish as publish

	monkeypatch.setattr(publish, "approval", approval, raising=False)


def test_approval_reads_the_saved_campaign_not_the_forms_copy(env, monkeypatch):
	_browser(env, monkeypatch)
	saved = _campaign(
		modified="2026-12-15 09:00:00", modified_by="editor@example.com", recipients=["pat@example.com"]
	)
	env.frappe.docs["NEWS-1"] = FakeDoc(**saved)
	env.frappe.session.user = "approver@example.com"
	env.frappe.roles = ["Marketing Manager"]
	# The request carries different content than what was saved.
	posted = _newsletter(env, **dict(saved, subject="Something nobody reviewed"))
	posted.approve_campaign(modified="2026-12-15 09:00:00", fingerprint=_shown(env))
	stored = env.frappe.docs["NEWS-1"]
	assert stored.custom_campaign_status == "Approved"
	assert stored.custom_approved_by == "approver@example.com"
	assert stored.custom_approval_hash == env.rules.approval_hash(env.audiences.reviewed(saved))
	assert stored.custom_approved_people == "pat@example.com"
	assert posted.get("custom_campaign_status") == "Draft", "the posted copy is never what gets written"


def test_approval_refuses_a_stale_view_and_the_author(env, monkeypatch):
	_browser(env, monkeypatch)
	env.frappe.docs["NEWS-1"] = FakeDoc(
		**_campaign(modified="2026-12-15 09:00:00", modified_by="editor@example.com")
	)
	env.frappe.roles = ["Marketing Manager"]
	env.frappe.session.user = "approver@example.com"
	shown = _shown(env)
	with pytest.raises(ValidationError, match="changed after you opened it"):
		_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 08:59:59", fingerprint=shown)
	env.frappe.session.user = "author@example.com"
	with pytest.raises(ValidationError, match="you wrote it"):
		_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 09:00:00", fingerprint=shown)
	_browser(env, monkeypatch, value=False)
	env.frappe.session.user = "approver@example.com"
	with pytest.raises(ValidationError, match="signed-in browser"):
		_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 09:00:00", fingerprint=shown)


def _shown(env, name="NEWS-1"):
	"""The fingerprint the form was given when it drew the campaign."""
	return env.newsletter.campaign_status(name)["fingerprint"]


def test_approval_refuses_what_the_form_did_not_show(env, monkeypatch):
	_browser(env, monkeypatch)
	env.frappe.docs["NEWS-1"] = FakeDoc(
		**_campaign(modified="2026-12-15 09:00:00", modified_by="editor@example.com")
	)
	env.frappe.roles = ["Marketing Manager"]
	env.frappe.session.user = "approver@example.com"
	# A form open from before this rule sends no fingerprint, and another one is not this one.
	for fingerprint in (None, "", "0" * 64):
		with pytest.raises(ValidationError, match="changed after you opened it"):
			_newsletter(env, name="NEWS-1").approve_campaign(
				modified="2026-12-15 09:00:00", fingerprint=fingerprint
			)
	assert env.frappe.docs["NEWS-1"].get("custom_campaign_status") in (None, "", "Draft")


def test_send_now_and_the_test_read_the_saved_campaign(env, monkeypatch):
	_people(env.db)
	_settings(env)
	saved = _approved(env)
	started = []
	monkeypatch.setattr(env.sending, "start", lambda doc: started.append(doc))
	posted = _newsletter(env, name="NEWS-1", subject="posted")
	posted.send_emails()
	assert started == [saved]
	env.frappe.session.user = "sam@example.com"
	posted.send_test_email(email="somebody-else@example.com")
	assert env.frappe.sent[-1]["recipients"] == ["sam@example.com"]
	with pytest.raises(ValidationError, match="Save the Newsletter first"):
		_newsletter(env, **{"name": "new", "__islocal": 1}).send_emails()


def test_the_hourly_run_never_starts_a_campaign_and_clears_its_schedule(env, monkeypatch):
	# An approved, scheduled campaign would otherwise start itself with nobody there to press Send.
	# Nor may it raise: the newsletter app answers that by resetting email_sent and logging an error,
	# every hour.
	_people(env.db)
	_settings(env)
	monkeypatch.setattr(env.sending, "start", lambda doc: pytest.fail("the scheduler never starts one"))
	env.frappe.flags.is_scheduler_running = True
	for status in ("Draft", "Approved"):
		values = _campaign(
			custom_campaign_status=status,
			recipients=["pat@example.com"],
			schedule_sending=1,
			schedule_send="2026-12-15 10:00:00",
		)
		values["custom_approval_hash"] = env.rules.approval_hash(values)
		doc = _newsletter(env, **values)
		doc.queue_all()
		assert (doc.schedule_sending, doc.schedule_send) == (0, None), status
		assert "campaigns are not scheduled" in doc.comments[-1]


@pytest.mark.parametrize(
	"text,looks",
	[
		("menu.txt", True),
		("Our spring menu.html", True),
		("See you at the show. Bring a friend.md", True),
		("Version 2.json", True),
		("Spring news", False),
		("Spring news.", False),
		("Prices in 2026.5 are in", False),
		("menu.txt\nmore", False),
		("menu.pdf", False),
		("", False),
		(None, False),
	],
)
def test_text_that_frappe_would_take_for_a_file_name(rules, text, looks):
	# frappe 16.63.2 guess_is_path: one line, a dot, and a template ending after the last dot.
	assert rules.looks_like_a_file_name(text) is looks


def test_a_save_refuses_a_subject_or_content_that_looks_like_a_file_name(env):
	for field, value in (("subject", "Our spring menu.txt"), ("message", "templates/emails/x.html")):
		doc = _newsletter(env, **_campaign(**{field: value}))
		doc.get_doc_before_save = lambda: FakeDoc(**_campaign())
		with pytest.raises(ValidationError, match="looks like a file name"):
			doc.validate()
	doc = _newsletter(env, **_campaign(subject="Our spring menu.txt is here"))
	doc.get_doc_before_save = lambda: FakeDoc(**_campaign())
	doc.validate()
	# Only the field the content type sends as written: Markdown becomes HTML first.
	assert env.rules.file_name_problems({"content_type": "HTML", "message_html": "x.html"})
	assert not env.rules.file_name_problems({"content_type": "HTML", "message": "x.html"})
	assert not env.rules.file_name_problems({"content_type": "Markdown", "message_md": "menu.md"})


def test_a_stored_file_name_subject_is_sent_as_written(env):
	# One saved before the rule, or by a path that skipped validate: rendered as text, never as a file.
	_people(env.db)
	_settings(env)
	doc = _approved(env)
	doc.subject = "News for {{ first_name }} in menu.txt"
	doc.message = "<p>Hi {{ first_name }}, the menu is in menu.html"
	person = env.consent.people(["pat@example.com"])["pat@example.com"]
	subject, body = env.sending.render_for(
		doc, "pat@example.com", person, "Not asked", env.sending.settings()
	)
	assert subject == "News for Pat in menu.txt"
	assert "Hi Pat, the menu is in menu.html" in body


def test_a_save_cannot_schedule_a_campaign(env):
	doc = _newsletter(env, **_campaign(schedule_sending=1, schedule_send="2026-12-16 09:00:00"))
	doc.get_doc_before_save = lambda: FakeDoc(**_campaign())
	with pytest.raises(ValidationError, match="Campaigns are not scheduled"):
		doc.validate()


def test_a_save_cannot_change_who_created_the_campaign(env):
	# frappe sets owner on insert only; an API save writes whatever the request carried.
	doc = _newsletter(env, **_campaign(owner="approver@example.com"))
	doc.get_doc_before_save = lambda: FakeDoc(**_campaign())
	with pytest.raises(ValidationError, match="cannot be changed"):
		doc.validate()
	# With no before-copy, the stored row decides, never the request.
	env.frappe.docs["NEWS-1"] = FakeDoc(**_campaign())
	doc = _newsletter(env, **_campaign(owner="approver@example.com"))
	doc.get_doc_before_save = lambda: None
	with pytest.raises(ValidationError, match="cannot be changed"):
		doc.validate()
	doc = _newsletter(env, **_campaign(owner=" Author@Example.com"))
	doc.get_doc_before_save = lambda: FakeDoc(**_campaign())
	doc.validate()
	new = _newsletter(env, **{**_campaign(owner="anyone@example.com"), "__islocal": 1})
	new.get_doc_before_save = lambda: None
	new.validate()


def test_an_ordinary_save_cannot_set_the_status_and_an_edit_voids_the_approval(env):
	before = _campaign(custom_campaign_status="Approved")
	before["custom_approval_hash"] = env.rules.approval_hash(before)
	doc = _newsletter(env, **dict(before, custom_campaign_status="Sending"))
	doc.get_doc_before_save = lambda: FakeDoc(**before)
	with pytest.raises(ValidationError):
		doc.validate()
	doc = _newsletter(env, **dict(before, message="<p>Edited</p>"))
	doc.get_doc_before_save = lambda: FakeDoc(**before)
	doc.validate()
	assert doc.base_validated
	assert doc.custom_campaign_status == "Draft"
	assert doc.custom_approval_hash is None and doc.custom_approved_by is None


def test_a_copy_starts_again_as_a_draft(env):
	doc = _newsletter(
		env,
		**_campaign(
			custom_campaign_status="Sent",
			custom_approved_by="approver@example.com",
			custom_stopped_reason="x",
		),
	)
	doc.before_insert()
	assert doc.base_inserted
	assert doc.custom_campaign_status == "Draft"
	assert doc.custom_approved_by is None and doc.custom_stopped_reason is None


def test_stop_needs_a_sending_campaign(env):
	env.frappe.docs["NEWS-1"] = FakeDoc(**_campaign())
	with pytest.raises(ValidationError):
		_newsletter(env, name="NEWS-1").stop_campaign(reason="wrong list")
	env.frappe.docs["NEWS-1"] = FakeDoc(**_campaign(custom_campaign_status="Sending"))
	_queue(env, "NEWS-1", "pat@example.com", "Not Sent")
	result = _newsletter(env, name="NEWS-1").stop_campaign(reason="  wrong \n list ")
	assert result == {"status": "Stopped", "deleted": 1}
	assert env.frappe.docs["NEWS-1"].custom_stopped_reason == "wrong list (sender@example.com)"


def test_the_status_read_is_a_module_function(env):
	_settings(env)
	_approved(env)
	_queue(env, "NEWS-1", "pat@example.com", "Sent")
	_queue(env, "NEWS-1", "lee@example.com", "Error")
	_logged(env, "pat@example.com", queue="Q-1")
	_logged(env, "lee@example.com", queue="Q-2")
	_logged(env, "sam@example.com", status="Failed")  # frappe queued nothing for it
	status = env.newsletter.campaign_status("NEWS-1")
	# Counted from the log, read through to the queue, so it is right between two syncs.
	assert (status["status"], status["sent"], status["failed"], status["queued"]) == ("Approved", 1, 2, 0)
	assert not hasattr(env.newsletter.CampaignNewsletter, "get_campaign_status")


def test_the_settings_page_refuses_out_of_range_values(env):
	module = importlib.import_module(
		"erpnext_enhancements.marketing.doctype.marketing_email_settings.marketing_email_settings"
	)
	settings = module.MarketingEmailSettings(
		hourly_rate=200,
		send_window_start=8,
		send_window_end=18,
		max_failure_percent=5,
		failure_check_after=50,
	)
	settings.validate()
	settings.hourly_rate = 0
	with pytest.raises(ValidationError):
		settings.validate()


# --- the wiring ----------------------------------------------------------------------------------


def _hooks():
	tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
	values = {}
	for node in tree.body:
		if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
			try:
				values[node.targets[0].id] = ast.literal_eval(node.value)
			except ValueError:
				pass
	return values


def test_the_hooks_wire_every_piece():
	hooks = _hooks()
	assert hooks["extend_doctype_class"]["Newsletter"] == [f"{PKG}.newsletter.CampaignNewsletter"]
	assert "Newsletter" not in hooks["override_doctype_class"]
	assert hooks["make_email_body_message"] == [f"{PKG}.headers.add_list_unsubscribe"]
	assert f"{PKG}.sending.queue_due_batches" in hooks["scheduler_events"]["cron"]["*/10 * * * *"]
	for doctype in ("Contact", "Lead"):
		assert f"{PKG}.consent.on_validate" in hooks["doc_events"][doctype]["validate"]
	assert hooks["doc_events"]["Email Group Member"]["validate"] == f"{PKG}.audiences.keep_member_owner"
	assert hooks["doc_events"]["Email Group"]["before_rename"] == f"{PKG}.audiences.keep_campaign_groups"
	# The campaign form's own script, and (v1.933.0) the email editor's "Edit in the email editor" button.
	scripts = hooks["doctype_js"]["Newsletter"]
	assert scripts == ["public/js/email_campaigns/newsletter_campaign.js", "public/js/email_editor_link.js"]
	for script in scripts:
		assert (APP / script).is_file()
	custom_field = next(f for f in hooks["fixtures"] if isinstance(f, dict) and f["dt"] == "Custom Field")
	excluded = next(flt[2] for flt in custom_field["filters"] if flt[0] == "dt" and flt[1] == "not in")
	assert "Newsletter" in excluded


def test_the_campaign_rule_classes_resolve():
	source = (APP / "marketing" / "email_campaigns" / "newsletter.py").read_text(encoding="utf-8")
	assert "class CampaignNewsletter:" in source
	assert "import newsletter" not in source and "from newsletter" not in source


def _fields(path, doctype):
	return {r["fieldname"]: r for r in json.loads(path.read_text(encoding="utf-8")) if r["dt"] == doctype}


def test_the_consent_fields_are_declared_on_contact_and_lead(rules):
	for doctype in ("Contact", "Lead"):
		fields = _fields(APP / "fixtures" / "custom_field.json", doctype)
		consent = fields["custom_marketing_email"]
		assert consent["fieldtype"] == "Select"
		assert tuple(consent["options"].split("\n")) == rules.CONSENT_VALUES
		assert consent["default"] == rules.NOT_ASKED
		for name in (
			"custom_marketing_email_on",
			"custom_marketing_email_source",
			"custom_marketing_email_ip",
		):
			assert fields[name]["read_only"] == 1, name
		for record in fields.values():
			if "marketing_email" in record["fieldname"]:
				assert record["module"] == "Marketing" and record["no_copy"] == 1


def test_the_newsletter_fields_live_in_their_own_file(rules):
	path = APP / "fixtures" / "custom_field_newsletter.json"
	records = json.loads(path.read_text(encoding="utf-8"))
	assert {r["dt"] for r in records} == {"Newsletter"}
	fields = {r["fieldname"]: r for r in records}
	for field in (*rules.CAMPAIGN_FIELDS, "custom_reply_to", "custom_pillar"):
		assert field in fields, field
	status = fields["custom_campaign_status"]
	assert tuple(status["options"].split("\n")) == rules.CAMPAIGN_STATUSES
	assert status["default"] == rules.DRAFT and status["read_only"] == 1
	for field in rules.CAMPAIGN_FIELDS:
		assert fields[field]["no_copy"] == 1 and fields[field]["read_only"] == 1, field
	assert [o for o in fields["custom_pillar"]["options"].split("\n") if o] == list(rules.PILLARS)
	main = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
	assert not [r for r in main if r["dt"] == "Newsletter"]
	# Fixture sync erases a field a record leaves out, so every record has the full shape.
	shape = set(main[0])
	for record in records:
		assert shape <= set(record), record["name"]


def test_the_settings_doctype_matches_the_rules(rules):
	spec = json.loads(
		(
			APP / "marketing" / "doctype" / "marketing_email_settings" / "marketing_email_settings.json"
		).read_text(encoding="utf-8")
	)
	assert spec["issingle"] == 1 and spec["module"] == "Marketing"
	fields = {f["fieldname"]: f for f in spec["fields"]}
	assert fields["enabled"]["default"] == "0"
	for field, (default, _low, _high) in rules.SETTINGS_RANGES.items():
		assert float(fields[field]["default"]) == default, field
	assert fields["advertisement_notice"]["default"] == rules.DEFAULT_NOTICE
	roles = {p["role"]: p for p in spec["permissions"]}
	assert roles["System Manager"]["write"] == 1
	assert roles["Marketing Manager"].get("write", 0) == 0


def test_nothing_writes_a_global_unsubscribe_or_a_single_value():
	# Email Unsubscribe is read (one constant in consent.py, one select in audiences.py) and written
	# nowhere: a row there stops every email frappe sends to the address, contracts and payment links
	# included.
	for path in (APP / "marketing" / "email_campaigns").glob("*.py"):
		source = path.read_text(encoding="utf-8")
		code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
		code = re.sub(r'"""[\s\S]*?"""', "", code)
		# Reading it is allowed: an audience leaves those addresses out (audiences.py, v1.932.0).
		code = re.sub(r'"select [^"]*from `tabEmail Unsubscribe` [^"]*"', "", code)
		assert "set_single_value" not in code, path.name
		if path.name != "consent.py":
			assert "Email Unsubscribe" not in code, path.name
			continue
		assert code.count('"Email Unsubscribe"') == 1 and 'LIST_REFUSAL = "Email Unsubscribe"' in code
		writes = re.findall(r"(?:get_doc|new_doc|set_value|delete|insert)\([^)]*LIST_REFUSAL", code)
		assert writes == []
		assert code.count("LIST_REFUSAL") == 2, "the constant, and the select in refusals_elsewhere"


def test_the_preferences_page_escapes_and_hides_itself():
	page = (APP / "www" / "email-preferences.html").read_text(encoding="utf-8")
	assert (APP / "www" / "email_preferences.py").is_file()
	assert '<meta name="robots" content="noindex, nofollow">' in page
	assert '<meta name="referrer" content="no-referrer">' in page
	# Its data travels as ``ep``: frappe's own ``boot`` feeds base.html's lang, frappe.boot and sysdefaults.
	assert "{{ ep | tojson }}" in page
	assert "context.boot" not in (APP / "www" / "email_preferences.py").read_text(encoding="utf-8")
	for expression in re.findall(r"\{\{(.*?)\}\}", page):
		if "email" in expression and "format" in expression:
			assert "email | e" in expression, expression
	assert "unsubscribe.confirm" in page and 'method: "POST"' in page


def test_the_form_script_is_wrapped_and_calls_by_name():
	script = (APP / "public" / "js" / "email_campaigns" / "newsletter_campaign.js").read_text(
		encoding="utf-8"
	)
	body = "\n".join(line for line in script.splitlines() if not line.startswith("//")).strip()
	assert body.startswith("(function () {") and body.endswith("})();")
	assert 'method: "run_doc_method"' in script and "dt: frm.doctype, dn: frm.docname" in script
	assert "frm.call(" not in script


# --- audiences, the list check and tracking (v1.932.0) -------------------------------------------


@pytest.fixture()
def ar():
	return importlib.import_module(f"{PKG}.audience_rules")


@pytest.fixture()
def mx():
	return importlib.import_module(f"{PKG}.mx")


TODAY = datetime.date(2026, 12, 15)


def test_every_account_type_ticked_means_no_type_condition(ar):
	conditions, params = ar.account_conditions({}, TODAY)
	assert conditions == ["c.disabled = 0"] and params == {}
	conditions, params = ar.account_conditions({"residential": 0, "partnership": 0}, TODAY)
	assert "c.customer_type in %(account_types)s" in conditions
	assert params["account_types"] == ("Commercial",)
	assert ar.account_conditions({"commercial": 0, "residential": 0, "partnership": 0}, TODAY) is None
	assert ar.account_conditions({"include_accounts": 0}, TODAY) is None


def test_relationships_and_size_become_bound_conditions(ar):
	conditions, params = ar.account_conditions(
		{
			"relationship": "Active contract or finished Project",
			"finished_within_years": 3,
			"business_size": "Medium or larger",
		},
		TODAY,
	)
	text = " ".join(conditions)
	assert "`tabSapphire Maintenance Contract`" in text and "m.status = 'Active'" in text
	assert "p.status in %(finished_statuses)s" in text and "%(finished_since)s" in text
	assert params["finished_since"] == datetime.date(2023, 12, 15)
	assert params["sizes"] == ("Medium", "Large")
	assert params["finished_statuses"] == ("Completed", "Invoiced", "Paid")
	conditions, params = ar.account_conditions({"relationship": "Finished Project"}, TODAY)
	assert "finished_since" not in params and "%(finished_since)s" not in " ".join(conditions)
	conditions, params = ar.account_conditions({"relationship": "Open Opportunity"}, TODAY)
	assert "o.status not in %(closed_opportunities)s" in " ".join(conditions)
	assert params["closed_opportunities"] == ("Lost", "Closed Won", "Converted", "Closed")
	# No field value ever reaches the SQL text.
	assert ar.account_conditions({"relationship": "x' or 1=1 --"}, TODAY) is None
	assert ar.account_conditions({"business_size": "Large"}, TODAY, size_column=False) is None


def test_lead_conditions(ar):
	assert ar.lead_conditions({}) is None, "Leads are opt-in"
	_, params = ar.lead_conditions({"include_leads": 1})
	assert params["closed_leads"] == ("Converted", "Lost Quotation", "Do Not Contact")
	_, params = ar.lead_conditions({"include_leads": 1, "lead_scope": "All Leads but Do Not Contact"})
	assert params["closed_leads"] == ("Do Not Contact",)
	assert ar.lead_conditions({"include_leads": 1, "commercial": 0}, type_column=False) is None
	assert ar.recipe_problems({"include_accounts": 0}) == ["Include Accounts, Leads or both."]
	assert ar.recipe_problems({"commercial": 0, "residential": 0, "partnership": 0})


def test_project_finished_within_has_a_limit_and_never_raises(ar):
	today = datetime.date(2026, 12, 15)
	for years in (0, None, "", 1, 100):
		assert ar.recipe_problems({"finished_within_years": years}) == [], years
	for years in (101, 2026, 5000, -1, "soon"):
		(problem,) = ar.recipe_problems({"finished_within_years": years})
		assert "from 0 (any time) to 100" in problem, years
	# A value saved before the limit (or past it any other way) is read as the limit, not raised on:
	# 2026 years back would be the year 0, which datetime.date refuses.
	assert ar.finished_since(5000, today) == datetime.date(1926, 12, 15)
	assert ar.finished_since(2, today) == datetime.date(2024, 12, 15)
	assert ar.finished_since(-3, today) is None and ar.finished_since("soon", today) is None
	_conditions, params = ar.account_conditions(
		{"relationship": "Finished Project", "finished_within_years": 5000}, today
	)
	assert params["finished_since"] == datetime.date(1926, 12, 15)


@pytest.mark.parametrize(
	"address,ok",
	[
		("pat@example.com", True),
		("pat.lee+news@sub.example.co", True),
		("pat@example", False),
		("pat@@example.com", False),
		("pat@exa_mple.com", False),
		("pat @example.com", False),
		(".pat@example.com", False),
		("pat@-example.com", False),
		("pat@example.c0m", False),
		("", False),
	],
)
def test_address_syntax(ar, address, ok):
	assert ar.syntax_ok(address) is ok


def test_screening_leaves_each_address_out_for_its_first_reason(ar):
	keep, left = ar.screen(
		[
			"pat@example.com",
			"Ops@Sapphire.test",
			"boss@payroll.example.net",
			"vendor@example.com",
			"gone@example.com",
			"no@example.com",
			"broken@",
			"x@dead.example",
			"accounts@example.com",
			"kim@unknown.example",
			"bounced@example.com",
			"both@example.com",
		],
		staff={"someone@gmail.com"},
		internal_domains=["sapphire.test"],
		blocked_domains=["example.net"],
		supplier={"vendor@example.com"},
		disabled={"gone@example.com", "ops@sapphire.test"},
		refused={"no@example.com", "both@example.com"},
		failed={"bounced@example.com", "both@example.com"},
		mail={"example.com": True, "dead.example": False, "unknown.example": None},
	)
	assert keep == ["kim@unknown.example", "pat@example.com"], "an unchecked domain stays in"
	assert left["staff address"] == ["ops@sapphire.test"], "staff wins over disabled"
	assert left["blocked domain"] == ["boss@payroll.example.net"]
	assert left["supplier contact"] == ["vendor@example.com"]
	assert left["disabled contact"] == ["gone@example.com"]
	assert left["refused campaigns"] == ["both@example.com", "no@example.com"], "a refusal is named first"
	assert left["an earlier campaign email failed"] == ["bounced@example.com"]
	assert left["broken address"] == ["broken@"]
	assert left["no mail server"] == ["x@dead.example"]
	assert left["role address"] == ["accounts@example.com"]
	keep, _ = ar.screen(["accounts@example.com"], leave_out_roles=False)
	assert keep == ["accounts@example.com"]
	assert ar.summary(["a@b.co"], {"role address": ["x"]}, not_checked=2) == [
		"1 will receive it.",
		"1 left out: role address.",
		"2 domains could not be checked for a mail server this time; they stay in.",
	]


def test_the_campaign_tag(ar):
	assert ar.campaign_slug("Spring Startup 2027", "ignored") == "spring-startup-2027"
	assert ar.campaign_slug("", "{{ first_name }}, spring is here!") == "spring-is-here"
	assert ar.campaign_slug(None, "{{ first_name }}", "a1b2c3") == "a1b2c3"


def test_link_tagging_rewrites_only_the_tags_it_changes(ar):
	body = (
		'<p>Hi</p>\n<a href="https://www.sapphirefountains.com/service/?x=1" class="btn">Book</a>\n'
		"<a href='https://other.example/'>Other</a> <A HREF=\"https://www.sapphirefountains.com/\">Up</A>\n"
		"<!--[if mso]><p>keep me</p><![endif]-->"
	)

	def tag(url):
		return (
			url + ("&" if "?" in url else "?") + "utm_source=newsletter"
			if "sapphirefountains" in url
			else None
		)

	out = ar.tag_links(body, tag)
	assert 'href="https://www.sapphirefountains.com/service/?x=1&amp;utm_source=newsletter"' in out
	assert 'class="btn"' in out
	assert "<a href='https://other.example/'>Other</a>" in out, "an untouched tag keeps its bytes"
	assert 'href="https://www.sapphirefountains.com/?utm_source=newsletter"' in out
	assert out.endswith("<!--[if mso]><p>keep me</p><![endif]-->")
	assert ar.tag_links("<p>no links</p>", tag) == "<p>no links</p>"


def test_link_tagging_cannot_be_talked_into_live_markup(ar):
	# A quoted ">" in another attribute: a regex over the tag would split it into a live <img>.
	body = '<a title="x><img src=x onerror=alert(1)>" href="https://www.sapphirefountains.com/">Go</a>'
	out = ar.tag_links(body, lambda url: url + "?utm_source=newsletter")
	assert "<img" not in out
	assert 'title="x&gt;&lt;img src=x onerror=alert(1)&gt;"' in out


def test_the_open_signature(ar):
	sig = ar.sign_open("secret", "CR-1")
	assert ar.open_ok("secret", "CR-1", sig) and ar.open_ok("secret", "CR-1", sig.upper())
	assert not ar.open_ok("secret", "CR-2", sig)
	assert not ar.open_ok("other", "CR-1", sig)
	assert not ar.open_ok("secret", "", sig) and not ar.open_ok("", "CR-1", sig)
	# A different purpose from the unsubscribe links: one never passes for the other.
	rules = importlib.import_module(f"{PKG}.rules")
	assert sig != rules.sign("secret", "CR-1", "")


def _dns_reply(ident, rcode=0, answers=(), flags=0x8180):
	import struct

	question = b"\x07example\x03com\x00" + struct.pack(">HH", 15, 1)
	body = b""
	for rtype, rdata in answers:
		body += b"\xc0\x0c" + struct.pack(">HHIH", rtype, 1, 300, len(rdata)) + rdata
	header = struct.pack(">HHHHHH", ident, flags | rcode, 1, len(answers), 0, 0)
	return header + question + body


def test_the_mx_question_and_its_answers(mx):
	query = mx.build_query("Example.com.", 0x1234)
	assert query[:2] == b"\x12\x34" and query[12:] == b"\x07example\x03com\x00\x00\x0f\x00\x01"
	assert mx.build_query("bad..example", 1) is None
	mail = (15, b"\x00\x0a\x04mail\xc0\x0c")
	assert mx.parse_answer(_dns_reply(7, answers=[(5, b"\xc0\x0c"), mail]), 7) == mx.MX_FOUND
	assert mx.parse_answer(_dns_reply(7, answers=[(15, b"\x00\x00\x00")]), 7) == mx.NULL_MX
	assert mx.parse_answer(_dns_reply(7, rcode=3), 7) == mx.NO_DOMAIN
	assert mx.parse_answer(_dns_reply(7), 7) == mx.NO_MX
	assert mx.parse_answer(_dns_reply(7, rcode=2), 7) == mx.FAILED
	assert mx.parse_answer(_dns_reply(8, answers=[mail]), 7) == mx.FAILED, "someone else's reply"
	assert mx.parse_answer(_dns_reply(7, answers=[mail])[:-3], 7) == mx.FAILED
	assert mx.parse_answer(_dns_reply(7, flags=0x8380), 7) == mx.FAILED, "a truncated 'no MX' proves nothing"
	assert mx.parse_answer(b"\x00", 7) == mx.FAILED
	assert mx.verdict(mx.MX_FOUND) is True and mx.verdict(mx.NULL_MX) is False
	assert mx.verdict(mx.NO_MX, lambda: True) is True, "mail falls back to the domain itself"
	assert mx.verdict(mx.NO_MX, lambda: False) is False and mx.verdict(mx.FAILED) is None


def test_mail_lookups_use_the_cache_and_never_block_past_the_deadline(mx, monkeypatch, tmp_path):
	resolv = tmp_path / "resolv.conf"
	resolv.write_text("# x\nnameserver 169.254.169.254\nnameserver 10.0.0.2\nsearch x\n", encoding="utf-8")
	assert mx.nameservers(str(resolv)) == ["169.254.169.254", "10.0.0.2"]
	assert mx.nameservers(str(tmp_path / "missing")) == []

	class Cache(dict):
		def get_value(self, key):
			return self.get(key)

		def set_value(self, key, value, expires_in_sec=None):
			self[key] = (value, expires_in_sec)

	cache = Cache({mx.CACHE_PREFIX + "cached.example": "0"})
	answers = {"good.example": True, "dead.example": False, "slow.example": None}
	monkeypatch.setattr(mx, "check_domain", lambda domain, servers, timeout=2.0: answers[domain])
	got = mx.has_mail(
		["Good.example", "dead.example", "slow.example", "cached.example", ""], cache=cache, servers=["x"]
	)
	assert got == {"cached.example": False, "dead.example": False, "good.example": True, "slow.example": None}
	assert cache[mx.CACHE_PREFIX + "good.example"] == ("1", mx.KEEP_YES)
	assert cache[mx.CACHE_PREFIX + "dead.example"] == ("0", mx.KEEP_NO)
	assert mx.CACHE_PREFIX + "slow.example" not in cache, "an unanswered domain is asked again next time"
	assert mx.has_mail(["x.example"], servers=[]) == {"x.example": None}

	# No time left in a shared budget: the cache answers, nothing is looked up.
	monkeypatch.setattr(mx, "check_domain", lambda *a, **k: pytest.fail("looked up with no time left"))
	got = mx.has_mail(["cached.example", "new.example"], deadline=0, cache=cache, servers=["x"])
	assert got == {"cached.example": False, "new.example": None}


# --- opens, clicks, the Campaigns panel and audiences, wired (v1.932.0) ---------------------------


def test_the_open_pixel_counts_a_signed_open_and_always_answers_with_the_image(env):
	row = _logged(env, "pat@example.com", "Sent", "EQ-1")["name"]
	sig = env.audience_rules.sign_open(SECRET, row)
	env.tracking.opened(r=row, sig=sig)
	env.tracking.opened(r=row, sig=sig)
	logged = env.db.tables["Campaign Recipient"][0]
	assert logged["open_count"] == 2
	assert logged["opened_on"] == NOW.isoformat(sep=" "), "the first open is kept"
	for bad in ({"r": row, "sig": "0" * len(sig)}, {"r": row}, {"r": "CR-2", "sig": sig}, {}):
		env.frappe.local.response.clear()
		env.tracking.opened(**bad)
		assert env.frappe.local.response["type"] == "binary", "an unsigned fetch still gets the image"
	assert logged["open_count"] == 2, "only a signed open counts"


def test_the_pixel_url_names_the_row_and_is_signed(env):
	query = _query(env.tracking.open_url("CR-7"))
	assert query["r"] == "CR-7"
	assert env.audience_rules.open_ok(SECRET, "CR-7", query["sig"])
	assert not env.audience_rules.open_ok(SECRET, "CR-8", query["sig"])


def test_a_run_writes_the_row_first_and_gives_each_email_its_own_pixel(env):
	_people(env.db)
	_settings(env)
	_approved(env, custom_campaign_status="Sending")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=2) == 2
	rows = env.db.tables["Campaign Recipient"]
	# Not the sample the approval check renders, which has no pixel and no real unsubscribe link.
	emails = [
		c for c in env.style.calls if c["campaign"]["unsubscribe_url"] != env.sending.SAMPLE_UNSUBSCRIBE
	]
	assert all("open_url" not in c["campaign"] for c in env.style.calls if c not in emails)
	pixels = [call["campaign"]["open_url"] for call in emails]
	assert [_query(url)["r"] for url in pixels] == [row["name"] for row in rows]
	assert len(set(pixels)) == 2


def test_a_test_send_carries_no_pixel(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env)
	env.sending.send_test(doc, "pat@example.com")
	assert "open_url" not in env.style.calls[-1]["campaign"]
	assert env.db.tables["Campaign Recipient"] == [], "a test is not part of the campaign"


def test_links_to_the_website_are_tagged_and_the_rest_left_alone(env):
	doc = _approved(
		env,
		campaign="Spring Launch",
		message=(
			'<p><a href="https://www.sapphirefountains.com/fountains/">ours</a> '
			'<a href="https://erp.example.com/email-preferences">the ERP</a> '
			'<a href="https://example.org/">theirs</a> '
			'<a href="https://sapphirefountains.com/?utm_source=flyer">tagged already</a> '
			'<a href="mailto:hello@sapphirefountains.com">mail</a></p>'
		),
	)
	_people(env.db)
	_settings(env)
	_, body = env.sending.render_for(doc, "pat@example.com", None, "Not asked", env.sending.settings())
	assert (
		'href="https://www.sapphirefountains.com/fountains/?utm_source=newsletter&amp;utm_medium=email'
		'&amp;utm_campaign=spring-launch"' in body
	)
	assert 'href="https://erp.example.com/email-preferences"' in body, "GA4 never sees the ERP site"
	assert 'href="https://example.org/"' in body
	assert 'href="https://sapphirefountains.com/?utm_source=flyer"' in body, "an author's tags stand"
	assert 'href="mailto:hello@sapphirefountains.com"' in body


def test_the_campaign_tag_falls_back_to_the_subject_without_merge_fields(env):
	assert env.tracking.campaign_tag({"campaign": "Fall Promo", "subject": "x"}) == "fall-promo"
	assert (
		env.tracking.campaign_tag({"subject": "Hi {{ first_name }}, spring is here", "name": "NEWS-9"})
		== "hi-spring-is-here"
	)
	assert env.tracking.campaign_tag({"subject": "{{ first_name }}", "name": "NEWS-9"}) == "news-9"


def test_an_unsubscribe_from_a_campaign_marks_its_row(env):
	_people(env.db)
	_logged(env, "pat@example.com", "Sent", "EQ-1")
	_logged(env, "pat@example.com", "Sent", "EQ-2", campaign="NEWS-2")
	env.consent.unsubscribe("Pat@Example.com", "one-click", campaign="NEWS-1")
	rows = env.db.tables["Campaign Recipient"]
	assert rows[0]["unsubscribed_on"] == NOW.isoformat(sep=" ")
	assert not rows[1].get("unsubscribed_on"), "only the campaign it came from"


def test_the_status_counts_opens_and_unsubscribes(env):
	_logged(env, "a@example.com", "Sent", "EQ-1").update(opened_on="2026-12-15 11:00:00")
	_logged(env, "b@example.com", "Sent", "EQ-2").update(unsubscribed_on="2026-12-15 11:00:00")
	_logged(env, "c@example.com", "Failed")
	counts = env.recipients.counts("NEWS-1")
	assert counts == {"queued": 0, "sent": 2, "failed": 1, "stopped": 0, "opened": 1, "unsubscribed": 1}


def test_the_campaigns_panel_shows_a_records_own_rows_and_its_addresses(env):
	_people(env.db)
	_logged(env, "pat@example.com", "Sent", "EQ-1").update(contact="C-1", customer="CUST-1")
	_logged(env, "pat@example.com", "Sent", "EQ-2", campaign="NEWS-2")  # before C-3 existed
	_logged(env, "lee@example.com", "Sent", "EQ-3").update(lead="L-1")
	_logged(env, "sam@example.com", "Sent", "EQ-4")

	def panel(doctype, name):
		return sorted(r["email"] + "/" + r["campaign"] for r in env.recipients.history(doctype, name)["rows"])

	assert panel("Contact", "C-1") == ["pat@example.com/NEWS-1", "pat@example.com/NEWS-2"]
	assert panel("Contact", "C-3") == [
		"pat@example.com/NEWS-1",
		"pat@example.com/NEWS-2",
		"sam@example.com/NEWS-1",
	], "the secondary address and email_id both count"
	assert panel("Lead", "L-1") == ["lee@example.com/NEWS-1"]
	assert panel("Customer", "CUST-1") == ["pat@example.com/NEWS-1"], "an Account by its own rows"


def test_the_campaigns_panel_refuses_other_doctypes_and_unreadable_records(env):
	_people(env.db)
	with pytest.raises(ValidationError):
		env.recipients.history("Supplier", "SUP-1")
	with pytest.raises(PermissionError_):
		env.recipients.history("Contact", "C-404")
	env.frappe.has_permission = lambda doctype, ptype="read", doc=None, **k: doc is None
	with pytest.raises(PermissionError_):
		env.recipients.history("Contact", "C-1")


def test_the_campaigns_panel_shows_nothing_to_someone_who_cannot_read_the_log(env):
	# Reading a Customer is not reason enough to see every campaign's subject and recipients.
	_people(env.db)
	_logged(env, "pat@example.com", "Sent", "EQ-1").update(contact="C-1", customer="CUST-1")
	assert env.recipients.history("Contact", "C-1")["rows"]
	env.frappe.has_permission = lambda doctype, ptype="read", doc=None, **k: doctype != "Campaign Recipient"
	for doctype, name in (("Contact", "C-1"), ("Customer", "CUST-1")):
		assert env.recipients.history(doctype, name) == {"rows": []}, doctype


def test_addresses_of_reads_every_field_and_the_contact_email_table(env):
	_people(env.db)
	assert env.consent.addresses_of("Contact", "C-2") == {"pat@example.com"}
	assert env.consent.addresses_of("Contact", "C-3") == {"sam@example.com", "pat@example.com"}
	assert env.consent.addresses_of("Lead", "L-2") == {"pat@example.com"}
	assert env.consent.addresses_of("Customer", "CUST-1") == set()


def _audience(env, **values):
	doc = FakeDoc(
		doctype="Campaign Audience",
		name=values.pop("name", "Maintenance customers"),
		email_group=values.pop("email_group", None),
		**values,
	)
	env.db.tables["Campaign Audience"].append({"name": doc.name, "email_group": doc.email_group})
	env.frappe.docs[doc.name] = doc
	return doc


def _recipe_finds(env, monkeypatch, found, mail=None, staff=frozenset()):
	monkeypatch.setattr(env.audiences, "_contacts_of_accounts", lambda recipe, today: {"C-1"})
	monkeypatch.setattr(env.audiences, "contact_addresses", lambda names: {a: {"C-1"} for a in found})
	monkeypatch.setattr(env.audiences, "_lead_addresses", lambda recipe: {})
	monkeypatch.setattr(env.audiences, "_staff", lambda: (set(staff), ["example.net"], ["spam.example"]))
	monkeypatch.setattr(env.audiences, "_supplier_addresses", lambda: set())
	monkeypatch.setattr(env.audiences, "_disabled_addresses", lambda: set())
	monkeypatch.setattr(env.mx, "has_mail", lambda domains, **k: dict.fromkeys(domains, True) | (mail or {}))


def test_an_audience_is_screened_in_order(env, monkeypatch):
	_recipe_finds(
		env,
		monkeypatch,
		[
			"pat@example.com",
			"me@example.net",
			"x@spam.example",
			"accounts@example.com",
			"bad@@example.com",
			"gone@dead.example",
			"boss@example.com",
		],
		mail={"dead.example": False},
		staff={"boss@example.com"},
	)
	result = env.audiences.build({"leave_out_role_addresses": 1})
	assert result["keep"] == ["pat@example.com"]
	reasons = {address: reason for reason, addresses in result["left_out"].items() for address in addresses}
	assert reasons == {
		"me@example.net": "staff address",
		"boss@example.com": "staff address",
		"x@spam.example": "blocked domain",
		"accounts@example.com": "role address",
		"bad@@example.com": "broken address",
		"gone@dead.example": "no mail server",
	}


def test_fill_makes_the_group_hold_exactly_the_list(env, monkeypatch):
	_recipe_finds(env, monkeypatch, ["pat@example.com", "new@example.com"])
	doc = _audience(env)
	env.db.tables["Email Group"].append({"name": "Maintenance customers"})
	doc.email_group = "Maintenance customers"
	env.db.tables["Email Group Member"] += [
		{
			"name": "EGM-1",
			"email_group": "Maintenance customers",
			"email": "PAT@example.com",
			"unsubscribed": 0,
		},
		{
			"name": "EGM-2",
			"email_group": "Maintenance customers",
			"email": "old@example.com",
			"unsubscribed": 0,
		},
		{"name": "EGM-3", "email_group": "Someone else", "email": "old@example.com", "unsubscribed": 0},
	]
	answer = env.audiences.fill(doc.name)
	members = sorted((r["email_group"], r["email"]) for r in env.db.tables["Email Group Member"])
	assert members == [
		("Maintenance customers", "PAT@example.com"),
		("Maintenance customers", "new@example.com"),
		("Someone else", "old@example.com"),
	]
	assert (answer["added"], answer["removed"], answer["count"]) == (1, 1, 2)
	assert doc.last_count == 2 and doc.last_filled_on
	assert env.frappe.groups["Maintenance customers"].totals == 2


def test_fill_makes_the_group_once_and_never_takes_someone_elses(env, monkeypatch):
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _audience(env)
	env.audiences.fill(doc.name)
	assert doc.email_group == "Maintenance customers"
	assert [r["name"] for r in env.db.tables["Email Group"]] == ["Maintenance customers"]
	other = _audience(env, name="Builders")
	env.db.tables["Email Group"].append({"name": "Builders"})
	with pytest.raises(ValidationError):
		env.audiences.fill(other.name)


def test_an_unsubscribed_member_stays_out_and_keeps_its_row(env, monkeypatch):
	# Unsubscribed in the Desk (or any route that skips consent.unsubscribe): the row is what remembers
	# it, so a fill never deletes it and never adds the address back.
	_recipe_finds(env, monkeypatch, ["pat@example.com", "new@example.com"])
	doc = _audience(env, email_group="Maintenance customers")
	env.db.tables["Email Group"].append({"name": "Maintenance customers"})
	env.db.tables["Email Group Member"].append(
		{
			"name": "EGM-1",
			"email_group": "Maintenance customers",
			"email": "Pat@example.com",
			"unsubscribed": 1,
		}
	)
	answer = env.audiences.fill(doc.name)
	members = sorted((r["email"], r["unsubscribed"]) for r in env.db.tables["Email Group Member"])
	assert members == [("Pat@example.com", 1), ("new@example.com", 0)]
	assert (answer["count"], answer["added"], answer["removed"]) == (1, 1, 0)
	assert doc.last_count == 1, "an unsubscribed member is not counted"
	# And again with the recipe no longer finding them: the row still stays.
	_recipe_finds(env, monkeypatch, ["new@example.com"])
	env.audiences.fill(doc.name)
	assert ("Pat@example.com", 1) in [
		(r["email"], r["unsubscribed"]) for r in env.db.tables["Email Group Member"]
	]


def test_an_audience_never_fills_a_group_that_is_not_its_own(env, monkeypatch):
	# The field is read-only, but an API update or a Data Import can still point it elsewhere.
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _audience(env, email_group="Website sign-ups")
	env.db.tables["Email Group"].append({"name": "Website sign-ups"})
	env.db.tables["Email Group Member"].append(
		{"name": "EGM-9", "email_group": "Website sign-ups", "email": "fan@example.com", "unsubscribed": 0}
	)
	with pytest.raises(ValidationError):
		env.audiences.fill(doc.name)
	assert [r["email"] for r in env.db.tables["Email Group Member"]] == ["fan@example.com"]


def test_an_address_a_campaign_email_failed_to_is_left_out(env, monkeypatch):
	_recipe_finds(env, monkeypatch, ["pat@example.com", "gone@example.com", "sam@example.com"])
	_logged(env, " Gone@Example.com", "Failed", campaign="NEWS-0")
	_logged(env, "sam@example.com", "Sent", campaign="NEWS-0")
	result = env.audiences.build({})
	assert result["keep"] == ["pat@example.com", "sam@example.com"]
	assert result["left_out"]["an earlier campaign email failed"] == ["gone@example.com"]
	assert "1 left out: an earlier campaign email failed." in env.audience_rules.summary(
		result["keep"], result["left_out"]
	)


def test_an_audience_saved_before_the_limit_is_refused_with_its_reason(env, monkeypatch):
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _audience(env, relationship="Finished Project", finished_within_years=5000)
	for action in (env.audiences.check, env.audiences.fill):
		with pytest.raises(ValidationError, match="from 0 \\(any time\\) to 100"):
			action(doc.name)
	assert not doc.get("last_checked_on")


def test_check_changes_no_group(env, monkeypatch):
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _audience(env)
	answer = env.audiences.check(doc.name)
	assert answer["count"] == 1 and env.db.tables["Email Group"] == []
	assert doc.last_count == 1 and not doc.get("last_filled_on")


def test_only_a_writer_can_check_or_fill(env, monkeypatch):
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _audience(env, allowed=("read",))
	for action in (env.audiences.check, env.audiences.fill):
		with pytest.raises(PermissionError_):
			action(doc.name)


def test_a_campaign_refills_its_audiences_when_it_starts(env, monkeypatch):
	_people(env.db)
	_settings(env)
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	audience = _audience(env, email_group="Maintenance customers")
	env.db.tables["Email Group"].append({"name": "Maintenance customers"})
	_audience(env, name="Unused", email_group="Unused")
	doc = _approved(env, email_group=[{"email_group": "Maintenance customers"}])
	order = []
	real_refill = env.audiences.refill_for
	monkeypatch.setattr(
		env.audiences, "refill_for", lambda d, **k: order.append("refill") or real_refill(d, **k)
	)
	real_outstanding = env.sending.outstanding
	monkeypatch.setattr(env.sending, "outstanding", lambda d: order.append("count") or real_outstanding(d))
	env.sending.start(doc)
	assert order[:2] == ["refill", "count"]
	assert audience.last_filled_on and not env.frappe.docs["Unused"].get("last_filled_on")


_NARROW = {
	"include_accounts": 1,
	"relationship": "Active maintenance contract",
	"finished_within_years": 0,
	"business_size": "Any",
	"commercial": 1,
	"residential": 1,
	"partnership": 1,
	"include_leads": 0,
	"lead_scope": "Open Leads",
	"leave_out_role_addresses": 1,
}


def _audience_campaign(env, monkeypatch, status="Approved"):
	_people(env.db)
	_settings(env)
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	audience = _audience(env, email_group="Maintenance customers", **_NARROW)
	env.db.tables["Email Group"].append({"name": "Maintenance customers"})
	doc = _approved(
		env, custom_campaign_status=status, email_group=[{"email_group": "Maintenance customers"}]
	)
	return audience, doc


def test_the_approval_covers_the_recipe_of_each_audience_it_sends_to(env, monkeypatch):
	audience, doc = _audience_campaign(env, monkeypatch)
	# Widened after the approval: every Account, Leads too, role addresses back in.
	audience.relationship = "Any Account"
	audience.include_leads = 1
	audience.leave_out_role_addresses = 0
	assert env.rules.approval_stale(env.audiences.reviewed(doc))
	assert env.sending.start(doc) is doc
	assert doc.custom_campaign_status == "Draft", "the approval is taken back"
	assert doc.custom_reapproval_reason == env.rules.APPROVAL_PARTS["audiences"]
	assert not audience.get("last_filled_on"), "taken back before the refill"
	# Approved as it stands, it starts.
	audience.__dict__.update(_NARROW)
	doc = _approved(env, email_group=[{"email_group": "Maintenance customers"}])
	assert not env.rules.approval_stale(env.audiences.reviewed(doc))
	env.sending.start(doc)
	assert doc.custom_campaign_status == "Sending"


def test_an_audience_added_or_deleted_after_the_approval_needs_a_new_one(env, monkeypatch):
	_people(env.db)
	_settings(env)
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _approved(env, email_group=[{"email_group": "Maintenance customers"}])
	_audience(env, email_group="Maintenance customers", **_NARROW)
	env.sending.start(doc)
	assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == (
		"Draft",
		env.rules.APPROVAL_PARTS["audiences"],
	)
	_unused, doc = _audience_campaign(env, monkeypatch)
	env.db.tables["Campaign Audience"].clear()
	env.sending.start(doc)
	assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == (
		"Draft",
		env.rules.APPROVAL_PARTS["audiences"],
	)


def test_a_sending_campaign_pauses_when_an_audience_recipe_changes(env, monkeypatch):
	# A fill by hand after the change would send the rest of the campaign to people nobody approved.
	audience, doc = _audience_campaign(env, monkeypatch, status="Sending")
	audience.include_leads = 1
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert env.frappe.sent == [] and doc.custom_campaign_status == "Paused"
	assert doc.custom_reapproval_reason == env.rules.APPROVAL_PARTS["audiences"]


def test_a_save_after_an_audience_recipe_changed_takes_the_approval_back(env, monkeypatch):
	audience, doc = _audience_campaign(env, monkeypatch)
	before = doc.as_dict()
	saved = _newsletter(env, **before)
	saved.get_doc_before_save = lambda: FakeDoc(**before)
	saved.validate()
	assert saved.custom_campaign_status == "Approved", "nothing changed"
	audience.relationship = "Any Account"
	saved = _newsletter(env, **before)
	saved.get_doc_before_save = lambda: FakeDoc(**before)
	saved.validate()
	assert saved.custom_campaign_status == "Draft" and saved.custom_approval_hash is None


def test_a_campaign_without_an_audience_keeps_its_fingerprint(rules):
	doc = _campaign()
	assert rules.approval_hash(doc) == rules.approval_hash({**doc, rules.AUDIENCE_RECIPES: {}})
	widened = {**doc, rules.AUDIENCE_RECIPES: {"A": {"include_leads": 1}}}
	assert rules.approval_hash(widened) != rules.approval_hash(
		{**doc, rules.AUDIENCE_RECIPES: {"A": {"include_leads": 0}}}
	)


def test_an_audience_widened_while_the_approver_reads_is_not_approved(env, monkeypatch):
	_browser(env, monkeypatch)
	audience, doc = _audience_campaign(env, monkeypatch, status="Draft")
	doc.custom_approved_by = doc.custom_approval_hash = None
	doc.modified, doc.modified_by = "2026-12-15 09:00:00", "editor@example.com"
	env.frappe.roles = ["Marketing Manager"]
	env.frappe.session.user = "approver@example.com"
	status = env.newsletter.campaign_status("NEWS-1")
	assert status["audiences"] == ["Maintenance customers"]
	# The author widens the audience while the approver reads; the Newsletter itself is untouched.
	audience.relationship = "Any Account"
	with pytest.raises(ValidationError, match="changed after you opened it"):
		_newsletter(env, name="NEWS-1").approve_campaign(
			modified="2026-12-15 09:00:00", fingerprint=status["fingerprint"]
		)
	assert doc.custom_campaign_status == "Draft" and doc.db_sets == []
	# Reloaded, the form shows the audience as it now stands, and that can be approved.
	_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 09:00:00", fingerprint=_shown(env))
	assert doc.custom_campaign_status == "Approved"
	assert not env.rules.approval_stale(env.audiences.reviewed(doc))


def test_the_author_or_last_editor_of_an_audience_cannot_approve_its_campaign(rules):
	doc = _campaign(modified_by="editor@example.com")
	editors = [{"audience": "Commercial", "owner": "maker@example.com", "modified_by": "widener@example.com"}]
	for user, says in (
		("maker@example.com", "you wrote its audience Commercial"),
		(" Maker@Example.com", "you wrote its audience Commercial"),
		("widener@example.com", "you made the latest change to its audience Commercial"),
		("WIDENER@example.com ", "you made the latest change to its audience Commercial"),
	):
		problems = rules.approval_problems(doc, user, ["Marketing Manager"], True, True, editors)
		assert any(says in p for p in problems), (user, problems)
	ok = rules.approval_problems(doc, "approver@example.com", ["Marketing Manager"], True, True, editors)
	assert ok == []


def test_whoever_put_people_in_a_campaigns_group_cannot_approve_it(rules):
	doc = _campaign(modified_by="editor@example.com")
	members = [{"email_group": "Commercial", "people": ["filler@example.com", "Guest"]}]
	for user in ("filler@example.com", " FILLER@example.com"):
		problems = rules.approval_problems(doc, user, ["Marketing Manager"], True, True, (), members)
		assert any("you added or changed people in its Email Group Commercial" in p for p in problems), user
	assert (
		rules.approval_problems(doc, "approver@example.com", ["Marketing Manager"], True, True, (), members)
		== []
	)


def test_the_approver_is_asked_again_about_who_receives_it(rules):
	members = [{"email_group": "Commercial", "people": ["filler@example.com"]}]
	editors = [
		{
			"audience": "Maintenance customers",
			"owner": "author@example.com",
			"modified_by": " FILLER@example.com",
		}
	]
	assert rules.approver_problems("filler@example.com", editors, members) == [
		"its approver, filler@example.com, made the latest change to its audience Maintenance customers",
		"its approver, filler@example.com, added or changed people in its Email Group Commercial",
	]
	assert rules.approver_problems("approver@example.com", editors, members) == []
	# No approver recorded is nobody, and matches no blank owner.
	blank = [{"audience": "Old", "owner": None, "modified_by": ""}]
	assert rules.approver_problems(None, blank, members) == []


def _member(env, email, owner, modified_by=None, group="Commercial", unsubscribed=0):
	row = {
		"name": f"M-{len(env.db.tables['Email Group Member']) + 1}",
		"email_group": group,
		"email": email,
		"unsubscribed": unsubscribed,
		"owner": owner,
		"modified_by": modified_by or owner,
	}
	env.db.tables["Email Group Member"].append(row)
	return row


def test_an_approver_who_adds_people_after_approving_cannot_start_it(env):
	# The group has no audience, so nothing refills it at the start: whoever the approver adds stays.
	_people(env.db)
	_settings(env)
	doc = _approved(env, email_group=[{"email_group": "Commercial"}])
	_member(env, "pat@example.com", "author@example.com")
	_member(env, "new@example.com", "approver@example.com")
	env.frappe.session.user = "approver@example.com"
	calls = []
	write = doc.db_set
	doc.db_set = lambda field, value=None, *a, **k: calls.append(k) or write(field, value, *a, **k)
	assert env.sending.start(doc) is doc
	# Pressing Start is not a change: a third Marketing Manager who pressed it may still approve.
	assert calls == [{"update_modified": False}]
	assert doc.custom_campaign_status == "Draft", "back for someone else to approve"
	assert (doc.custom_approved_by, doc.custom_approval_hash) == (None, None) and not doc.get("email_sent")
	reason = "its approver, approver@example.com, added or changed people in its Email Group Commercial"
	assert reason in doc.comments[-1] and reason in env.frappe.messages[-1]
	assert env.frappe.sent == [] and env.db.tables["Campaign Recipient"] == []
	# Someone the approver marked unsubscribed by hand is off the list, and does not count.
	added = next(r for r in env.db.tables["Email Group Member"] if r.get("email") == "new@example.com")
	added["unsubscribed"] = 1
	doc = _approved(env, email_group=[{"email_group": "Commercial"}])
	env.sending.start(doc)
	assert doc.custom_campaign_status == "Sending"


def test_a_sending_campaign_pauses_when_its_approver_adds_people(env):
	_people(env.db)
	_settings(env)
	doc = _approved(env, custom_campaign_status="Sending", email_group=[{"email_group": "Commercial"}])
	row = _member(env, "pat@example.com", "author@example.com")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=1) == 1
	# After the start: the approver changes a member (or adds one) in the campaign's group.
	row["modified_by"] = " Approver@Example.com"
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert len(env.frappe.sent) == 1, "nothing more went out"
	assert doc.custom_campaign_status == "Paused", "for someone else to approve again"
	assert doc.custom_reapproval_reason == (
		"its approver, approver@example.com, added or changed people in its Email Group Commercial"
	)


def test_the_refill_at_start_names_the_recipe_not_whoever_pressed_start(env, monkeypatch):
	# The approver is usually the one who presses Start sending. Stamped with them, the people the
	# refill adds would stop the campaign at its first run, and keep them from approving the next one.
	audience, doc = _audience_campaign(env, monkeypatch)
	audience.owner, audience.modified_by = "author@example.com", "editor@example.com"
	# Added by hand before the start; the refill makes the group hold the recipe's list again.
	_member(env, "extra@example.com", "approver@example.com", group="Maintenance customers")
	env.frappe.session.user = "approver@example.com"
	env.sending.start(doc)
	assert doc.custom_campaign_status == "Sending"
	assert "Refilled from its audiences: 1 added and 1 removed since their last fill." in doc.comments[-1]
	group = [
		r for r in env.db.tables["Email Group Member"] if r.get("email_group") == "Maintenance customers"
	]
	assert [(r["email"], r["owner"], r["modified_by"]) for r in group] == [
		("pat@example.com", "author@example.com", "editor@example.com")
	]
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) > 0
	assert doc.custom_campaign_status == "Sending"
	# A fill by hand still names the person who pressed it (once nothing is sending to the group).
	doc.custom_campaign_status = "Sent"
	audience.relationship = "Any Account"
	_recipe_finds(env, monkeypatch, ["pat@example.com", "lee@example.com"])
	env.audiences.fill(audience.name)
	added = [
		r
		for r in env.db.tables["Email Group Member"]
		if r.get("email_group") == "Maintenance customers" and r["email"] == "lee@example.com"
	]
	assert [(r["owner"], r["modified_by"]) for r in added] == [("approver@example.com",) * 2]


def test_a_group_in_use_is_never_renamed_or_merged(env, monkeypatch):
	# A merge moves every member into the other group with no validate, keeping who added each: a sign-up
	# list merged into a sending campaign's group would go out with the next run, seen by nobody.
	_audience_campaign(env, monkeypatch, status="Sending")
	env.frappe.docs["NEWS-1"].email_sent = 1
	signups = FakeDoc(doctype="Email Group", name="Website sign-ups")
	with pytest.raises(ValidationError) as refused:
		env.audiences.keep_campaign_groups(
			signups, "before_rename", "Website sign-ups", "Maintenance customers", True
		)
	assert "NEWS-1 has not finished sending to it" in str(refused.value)
	assert "The audience Maintenance customers fills it" in str(refused.value)
	# Renamed away: the same.
	group = FakeDoc(doctype="Email Group", name="Maintenance customers")
	with pytest.raises(ValidationError, match="cannot be renamed or merged"):
		env.audiences.keep_campaign_groups(
			group, "before_rename", "Maintenance customers", "Customers", False
		)
	# A group only a campaign uses is free once that campaign has gone out.
	env.frappe.docs["NEWS-2"] = FakeDoc(
		name="NEWS-2", custom_campaign_status="Draft", email_group=[{"email_group": "Commercial"}]
	)
	commercial = FakeDoc(doctype="Email Group", name="Commercial")
	with pytest.raises(ValidationError, match="NEWS-2 has not finished sending") as refused:
		env.audiences.keep_campaign_groups(commercial, "before_rename", "Commercial", "Trade", False)
	assert "audience" not in str(refused.value)
	env.frappe.docs["NEWS-2"].__dict__.update(custom_campaign_status="Sent", email_sent=1)
	env.audiences.keep_campaign_groups(commercial, "before_rename", "Commercial", "Trade", False)
	env.audiences.keep_campaign_groups(signups, "before_rename", "Website sign-ups", "Commercial", True)


def test_the_campaign_queries_read_only_the_group_asked_about(env, monkeypatch):
	# Run in SQLite (FakeDB._campaign_sql): a Draft or a Sending campaign on another group is never
	# counted, which the query's parentheses decide.
	_audience_campaign(env, monkeypatch, status="Sent")
	env.frappe.docs["NEWS-1"].email_sent = 1
	for name, status, sent in (
		("NEWS-2", "Sending", 1),
		("NEWS-3", "Draft", 0),
		("NEWS-4", None, 0),
		# v1.932.0: paused for a new approval, and approved again to resume, are unfinished too.
		("NEWS-5", "Paused", 1),
		("NEWS-6", "Approved", 1),
		# Sent by the newsletter app before campaigns existed: finished.
		("NEWS-7", "Draft", 1),
	):
		env.frappe.docs[name] = FakeDoc(
			name=name,
			custom_campaign_status=status,
			email_sent=sent,
			email_group=[{"email_group": "Commercial"}],
		)
	assert env.audiences.unsent_campaigns("Maintenance customers") == []
	assert env.audiences.sending_campaigns("Maintenance customers") == []
	assert env.audiences.unsent_campaigns("Commercial") == ["NEWS-2", "NEWS-3", "NEWS-4", "NEWS-5", "NEWS-6"]
	assert env.audiences.sending_campaigns("Commercial") == ["NEWS-2"]


def test_a_hand_fill_waits_while_a_campaign_sends_to_the_group(env, monkeypatch):
	# The people a fill adds carry whoever pressed it, and go out with the next run: a fill by the
	# approver mid-send would stop the campaign for good.
	audience, doc = _audience_campaign(env, monkeypatch, status="Sending")
	with pytest.raises(ValidationError, match="NEWS-1 is sending to this audience's Email Group now"):
		env.audiences.fill(audience.name)
	assert not audience.get("last_filled_on")
	assert env.audiences.check(audience.name)["count"] == 1, "Check list still answers"
	doc.custom_campaign_status = "Stopped"
	env.audiences.fill(audience.name)
	assert audience.last_filled_on


def test_who_added_a_member_or_created_an_audience_cannot_change(env):
	_member(env, "pat@example.com", "adder@example.com")
	member = FakeDoc(doctype="Email Group Member", name="M-1", owner="colleague@example.com")
	member.get_doc_before_save = lambda: None  # the stored row decides, never the request
	with pytest.raises(ValidationError, match=r"added by adder@example\.com"):
		env.audiences.keep_member_owner(member)
	member.get_doc_before_save = lambda: FakeDoc(owner="adder@example.com")
	with pytest.raises(ValidationError, match="who added a member cannot be changed"):
		env.audiences.keep_member_owner(member)
	member.owner = " ADDER@example.com"
	env.audiences.keep_member_owner(member)
	env.audiences.keep_member_owner(FakeDoc(doctype="Email Group Member", owner="x@example.com", __islocal=1))
	# The same for an audience: who created it keeps them from approving a campaign that sends to it.
	audience = _audience_controller(owner="colleague@example.com")
	audience.get_doc_before_save = lambda: FakeDoc(owner="author@example.com")
	with pytest.raises(ValidationError, match="who created an audience cannot be changed"):
		audience.validate()
	audience.owner = "Author@example.com "
	audience.validate()


def test_an_approver_who_widened_the_audience_cannot_approve(env, monkeypatch):
	# The author writes a campaign for an audience; an approver, who may edit audiences as a Newsletter
	# Manager, widens it, reloads, and approves: the fingerprint matches their own recipe, so the wider
	# list would be seen by nobody else.
	_browser(env, monkeypatch)
	audience, doc = _audience_campaign(env, monkeypatch, status="Draft")
	doc.custom_approved_by = doc.custom_approval_hash = None
	doc.modified, doc.modified_by = "2026-12-15 09:00:00", "author@example.com"
	audience.owner, audience.modified_by = "author@example.com", "approver@example.com"
	audience.relationship = "Any Account"
	env.frappe.roles = ["Marketing Manager"]
	env.frappe.session.user = "approver@example.com"
	with pytest.raises(ValidationError, match="latest change to its audience Maintenance customers"):
		_newsletter(env, name="NEWS-1").approve_campaign(
			modified="2026-12-15 09:00:00", fingerprint=_shown(env)
		)
	assert doc.custom_campaign_status == "Draft" and doc.db_sets == []
	# Nor may the person who created the audience.
	audience.owner, audience.modified_by = "approver@example.com", "author@example.com"
	with pytest.raises(ValidationError, match="you wrote its audience Maintenance customers"):
		_newsletter(env, name="NEWS-1").approve_campaign(
			modified="2026-12-15 09:00:00", fingerprint=_shown(env)
		)
	# Someone who touched neither approves it.
	audience.owner = "author@example.com"
	env.frappe.session.user = "second@example.com"
	_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 09:00:00", fingerprint=_shown(env))
	assert doc.custom_campaign_status == "Approved"


def test_an_approver_who_filled_a_group_then_deleted_its_audience_cannot_approve(env, monkeypatch):
	# An approver who is also a Newsletter Manager widens an audience, fills its group and deletes the
	# audience: the recipe drops out of the fingerprint and the audience's editors with it, but the group
	# and the people the fill put in it stay, and each run sends to them.
	_browser(env, monkeypatch)
	audience, doc = _audience_campaign(env, monkeypatch, status="Draft")
	doc.custom_approved_by = doc.custom_approval_hash = None
	doc.modified, doc.modified_by = "2026-12-15 09:00:00", "author@example.com"
	audience.owner = audience.modified_by = "author@example.com"
	env.frappe.roles = ["Marketing Manager", "Newsletter Manager"]
	env.frappe.session.user = "approver@example.com"
	audience.relationship = "Any Account"
	env.audiences.fill(audience.name)
	group = [r for r in env.db.tables["Email Group Member"] if r.get("email_group") == audience.email_group]
	assert "approver@example.com" in {r.get("owner") for r in group}
	# Deleting it is refused while the campaign is unsent ...
	with pytest.raises(ValidationError, match="still sends to"):
		_audience_controller(name=audience.name, email_group=audience.email_group).on_trash()
	# ... and if it is gone anyway, the group's members still name who filled it.
	env.db.tables["Campaign Audience"].clear()
	del env.frappe.docs[audience.name]
	assert env.audiences.editors_of(doc) == []
	with pytest.raises(ValidationError, match="you added or changed people in its Email Group"):
		_newsletter(env, name="NEWS-1").approve_campaign(
			modified="2026-12-15 09:00:00", fingerprint=_shown(env)
		)
	assert doc.custom_campaign_status == "Draft" and doc.db_sets == []
	env.frappe.session.user = "second@example.com"
	_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 09:00:00", fingerprint=_shown(env))
	assert doc.custom_campaign_status == "Approved"


def test_an_audience_is_deleted_only_when_no_unsent_campaign_uses_its_group(env, monkeypatch):
	_audience_campaign(env, monkeypatch, status="Draft")
	controller = _audience_controller(name="Maintenance customers", email_group="Maintenance customers")
	# A sending campaign is marked sent as it starts; it still sends to the group.
	for status, sent in (("Draft", 0), ("Approved", 0), ("Sending", 0), ("Sending", 1), (None, 0)):
		env.frappe.docs["NEWS-1"].custom_campaign_status = status
		env.frappe.docs["NEWS-1"].email_sent = sent
		with pytest.raises(ValidationError, match="NEWS-1 still sends to"):
			controller.on_trash()
	for status in ("Sent", "Stopped"):
		env.frappe.docs["NEWS-1"].custom_campaign_status = status
		env.frappe.docs["NEWS-1"].email_sent = 1
		controller.on_trash()
	env.frappe.docs["NEWS-1"].custom_campaign_status = "Draft"
	env.frappe.docs["NEWS-1"].email_sent = 1
	controller.on_trash()
	_audience_controller(email_group=None).on_trash()


def test_check_and_fill_leave_the_audiences_last_editor_alone(env, monkeypatch):
	# Pressing Check to see an audience's size is not a change to it; were it one, an approver who
	# looked would be refused as its last editor.
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	doc = _audience(env)
	calls = []
	write = doc.db_set

	def db_set(field, value=None, *a, **k):
		calls.append(k)
		return write(field, value, *a, **k)

	doc.db_set = db_set
	env.audiences.check(doc.name)
	env.audiences.fill(doc.name)
	assert len(calls) == 3, "the check's counts, the first fill's group, the fill's counts"
	assert all(k.get("update_modified") is False for k in calls), calls


def _audience_controller(**values):
	module = importlib.import_module(
		"erpnext_enhancements.marketing.doctype.campaign_audience.campaign_audience"
	)
	return module.CampaignAudience(
		**{
			"doctype": "Campaign Audience",
			"name": "Newsletter",
			"audience_name": "Newsletter",
			**_NARROW,
			**values,
		}
	)


def test_a_save_never_points_an_audience_at_a_group(env):
	# A sign-up list called "Newsletter" exists before an audience of that name does; a fill deletes
	# every member its recipe does not find, so naming it on insert would empty that list.
	with pytest.raises(ValidationError, match="cannot set, change or clear"):
		_audience_controller(email_group="Newsletter", __islocal=1).validate()
	_audience_controller(__islocal=1).validate()
	# Saved, its group is the one its first fill made: a save keeps it as it is.
	for before, after in ((None, "Newsletter"), ("Newsletter", None), ("Newsletter", "Other")):
		doc = _audience_controller(email_group=after)
		doc.get_doc_before_save = lambda before=before: FakeDoc(email_group=before)
		with pytest.raises(ValidationError, match="cannot set, change or clear"):
			doc.validate()
	doc = _audience_controller(email_group="Newsletter")
	doc.get_doc_before_save = lambda: FakeDoc(email_group="Newsletter")
	doc.validate()
	# With no before-copy, the stored row decides, never the request.
	env.db.tables["Campaign Audience"].append({"name": "Newsletter", "email_group": None})
	doc = _audience_controller(email_group="Newsletter")
	doc.get_doc_before_save = lambda: None
	with pytest.raises(ValidationError, match="cannot set, change or clear"):
		doc.validate()


def test_the_recipe_fields_are_the_audiences_choices(env):
	meta = json.loads(
		(APP / "marketing/doctype/campaign_audience/campaign_audience.json").read_text(encoding="utf-8")
	)
	kept = {"audience_name", "description", "email_group", "last_count", "last_checked_on"}
	kept |= {"last_filled_on", "check_summary"}
	choices = {
		f["fieldname"]
		for f in meta["fields"]
		if f["fieldtype"] not in ("Section Break", "Column Break", "Tab Break", "HTML")
	}
	assert set(env.audiences.RECIPE_FIELDS) == choices - kept, "a new choice must be in the approval"


def test_a_campaigns_audiences_share_one_mail_check_budget(env, monkeypatch):
	# Starting a campaign runs inside a web request: two audiences must not get 20 seconds each.
	_recipe_finds(env, monkeypatch, ["pat@example.com"])
	for name in ("Maintenance customers", "Builders"):
		_audience(env, name=name, email_group=name)
		env.db.tables["Email Group"].append({"name": name})
	deadlines = []
	real_build = env.audiences.build
	monkeypatch.setattr(
		env.audiences, "build", lambda recipe, **k: deadlines.append(k["deadline"]) or real_build(recipe, **k)
	)
	doc = FakeDoc(email_group=[{"email_group": "Maintenance customers"}, {"email_group": "Builders"}])
	assert sorted(env.audiences.refill_for(doc)) == ["Builders", "Maintenance customers"]
	assert len(deadlines) == 2 and all(d <= env.audiences.REFILL_MX_DEADLINE for d in deadlines)
	assert deadlines[1] <= deadlines[0]


def test_the_audience_form_offers_only_the_rules_choices(ar):
	meta = json.loads(
		(APP / "marketing/doctype/campaign_audience/campaign_audience.json").read_text(encoding="utf-8")
	)
	fields = {f["fieldname"]: f for f in meta["fields"]}
	assert tuple(fields["relationship"]["options"].split("\n")) == ar.RELATIONSHIPS
	assert tuple(fields["lead_scope"]["options"].split("\n")) == ar.LEAD_SCOPES
	assert tuple(fields["business_size"]["options"].split("\n")) == tuple(ar.SIZE_CHOICES)
	for field in ("relationship", "lead_scope", "business_size"):
		assert fields[field]["default"] in fields[field]["options"].split("\n")
	assert meta["autoname"] == "field:audience_name"
	recipient = json.loads(
		(APP / "marketing/doctype/campaign_recipient/campaign_recipient.json").read_text(encoding="utf-8")
	)
	names = {f["fieldname"] for f in recipient["fields"]}
	assert {"opened_on", "open_count", "unsubscribed_on"} <= names


def test_the_shell_carries_the_pixel_only_for_a_campaign():
	shell = (APP / "templates/emails/_shell.html").read_text(encoding="utf-8")
	assert "campaign.open_url|e" in shell
	start = shell.index("campaign.open_url %}")
	assert 'width="1" height="1" alt=""' in shell[start : start + 300]


def test_the_panel_and_pixel_are_wired(env):
	hooks = _hooks()
	script = "public/js/email_campaigns/campaign_history.js"
	for doctype in ("Contact", "Lead", "Customer"):
		listed = hooks["doctype_js"][doctype]
		assert script in (listed if isinstance(listed, list) else [listed]), doctype
	register = json.loads((APP / "tests" / "data" / "guest_endpoints.json").read_text(encoding="utf-8"))
	assert env.tracking.PIXEL_METHOD in register
	js = (APP / script).read_text(encoding="utf-8")
	assert js.lstrip().startswith("//") and "(function () {" in js
	assert "recipients.history" in js and 'type: "GET"' in js
	assert "frappe.__ee_campaign_history_bound" in js, "registered once, whichever form loads it first"
	assert '!frappe.model.can_read("Campaign Recipient")' in js, "no call for those who cannot read the log"


# --- re-approval (v1.932.0) ----------------------------------------------------------------------
# The operations manager's decision on the campaign PRs: any change the approver did not see takes the
# approval back, and the campaign needs a fresh one before it can start or keep sending.


def test_reapproval_reasons_name_what_changed_and_who_joined(rules):
	doc = _campaign(custom_campaign_status="Approved")
	doc[rules.AUDIENCE_RECIPES] = {"A": {"include_leads": 0}}
	doc[rules.RENDERED] = "1" * 20
	doc["custom_approval_hash"] = rules.approval_hash(doc)
	assert rules.reapproval_reasons(doc) == []
	assert rules.reapproval_reasons({**doc, rules.RENDERED: "2" * 20}) == [rules.APPROVAL_PARTS["render"]]
	assert rules.reapproval_reasons({**doc, rules.AUDIENCE_RECIPES: {}}) == [
		rules.APPROVAL_PARTS["audiences"]
	]
	# An edit to the content moves the sample email too: the edit is the one reason given.
	edited = {**doc, "subject": "Other", rules.RENDERED: "2" * 20}
	assert rules.reapproval_reasons(edited) == [rules.APPROVAL_PARTS["content"]]
	assert rules.reapproval_reasons(dict(doc, custom_approval_hash=None)) == ["it has no approval on record"]
	joined = [f"p{n:02d}@example.com" for n in range(12)]
	conflict = "its approver, a@example.com, wrote its audience A"
	assert rules.reapproval_reasons(doc, joined, [conflict]) == [
		"12 people would now receive it whom the approval did not cover: "
		+ ", ".join(joined[:10])
		+ " and 2 more",
		conflict,
	]
	assert rules.joined_reason(["x@example.com"]) == (
		"1 person would now receive it whom the approval did not cover: x@example.com"
	)
	# Each part fits the fingerprint's Data field, 140 characters.
	assert len(rules.approval_hash(doc)) <= 140


def test_an_approval_records_exactly_who_it_covers(rules):
	text = rules.people_text([" Pat@Example.com", "pat@example.com", "lee@example.com", "", "not an address"])
	assert text == "lee@example.com\npat@example.com"
	assert rules.people_of(text) == {"lee@example.com", "pat@example.com"}
	# Leaving, unsubscribing and refusing only take people off: never a reason to approve again.
	assert rules.joined_since_approval(["pat@example.com"], text) == []
	assert rules.joined_since_approval(["PAT@example.com", "new@example.com"], text) == ["new@example.com"]
	assert rules.joined_since_approval(["pat@example.com"], None) == ["pat@example.com"], "none recorded"
	# The form's fingerprint holds the people, so a list that moves while the approver reads is refused.
	one, two = ["pat@example.com"], ["pat@example.com", "new@example.com"]
	assert rules.view_fingerprint("content=1", one) != rules.view_fingerprint("content=1", two)
	assert rules.view_fingerprint("content=1", ["PAT@example.com"]) == rules.view_fingerprint(
		"content=1", one
	)


def test_a_paused_campaign_is_approved_again_and_its_content_stays_fixed(rules):
	manager = ["Marketing Manager"]
	paused = _campaign(custom_campaign_status="Paused", email_sent=1, modified_by="editor@example.com")
	assert rules.approval_problems(paused, "approver@example.com", manager, True, True, people=0) == []
	draft = _campaign(modified_by="editor@example.com")
	assert rules.approval_problems(draft, "approver@example.com", manager, True, True, people=0) == [
		"nobody on its Email Groups can receive it yet: fill its audience, or add people to its Email "
		"Groups, then approve it"
	]
	assert rules.approval_problems(draft, "approver@example.com", manager, True, True, people=1) == []
	resume = _campaign(custom_campaign_status="Approved", email_sent=1)
	for doc in (paused, resume):
		assert rules.started(doc) and rules.stoppable(doc), doc["custom_campaign_status"]
		assert rules.taken_back_status(doc) == "Paused", doc["custom_campaign_status"]
		assert rules.edit_problem(doc, dict(doc, subject="Edited")), doc["custom_campaign_status"]
	assert rules.edit_problem(resume, dict(resume, subject="Edited")).startswith(
		"This campaign has started sending"
	)
	approved = _campaign(custom_campaign_status="Approved")
	assert rules.taken_back_status(approved) == "Draft"
	assert not rules.started(approved) and not rules.stoppable(approved)
	assert not rules.stoppable(_campaign(custom_campaign_status="Sent", email_sent=1))


def _filled_campaign(env, monkeypatch, found):
	"""A campaign whose Email Group an audience filled, approved for the people in it then."""
	_people(env.db)
	_settings(env)
	_recipe_finds(env, monkeypatch, found)
	audience = _audience(
		env,
		email_group="Maintenance customers",
		owner="author@example.com",
		modified_by="author@example.com",
		**_NARROW,
	)
	env.db.tables["Email Group"].append({"name": "Maintenance customers"})
	env.audiences.fill(audience.name)
	doc = _approved(
		env,
		recipients=None,
		email_group=[{"email_group": "Maintenance customers"}],
		modified="2026-12-15 09:00:00",
		modified_by="editor@example.com",
	)
	return audience, doc


def test_a_refill_that_finds_someone_new_takes_the_approval_back_and_says_who(env, monkeypatch):
	_audience, doc = _filled_campaign(env, monkeypatch, ["pat@example.com"])
	assert doc.custom_approved_people == "pat@example.com"
	# After the approval, a CRM edit brings someone new into the recipe's reach.
	_recipe_finds(env, monkeypatch, ["pat@example.com", "new@example.com"])
	env.frappe.session.user = "approver@example.com"
	assert env.sending.start(doc) is doc
	reason = "1 person would now receive it whom the approval did not cover: new@example.com"
	assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == ("Draft", reason)
	assert (doc.custom_approved_by, doc.custom_approval_hash, doc.custom_approved_people) == (None,) * 3
	assert not doc.get("email_sent") and env.frappe.sent == []
	assert doc.comments[-1].startswith(f"Not started, and the approval was taken back: {reason}.")
	assert "Refilled from its audiences: 1 added and 0 removed since their last fill." in doc.comments[-1]
	assert reason in env.frappe.messages[-1]
	# The refill stays: the next approver sees the list as the recipe finds it now, and covers it.
	status = env.newsletter.campaign_status("NEWS-1")
	assert (status["status"], status["would_send"], status["reapproval_reason"]) == ("Draft", 2, reason)
	_browser(env, monkeypatch)
	env.frappe.roles = ["Marketing Manager"]
	_newsletter(env, name="NEWS-1").approve_campaign(modified=doc.modified, fingerprint=status["fingerprint"])
	assert doc.custom_approved_people == "new@example.com\npat@example.com"
	assert doc.custom_reapproval_reason is None
	assert (
		doc.comments[-1]
		== "Approved for sending by approver@example.com, to the 2 people it would go to now."
	)
	env.sending.start(doc)
	assert (doc.custom_campaign_status, doc.total_recipients) == ("Sending", 2)
	assert doc.comments[-1].endswith(
		"Refilled from its audiences: 0 added and 0 removed since their last fill."
	)


def test_someone_added_mid_send_pauses_it_until_it_is_approved_again(env, monkeypatch):
	_people(env.db)
	_settings(env)
	_member(env, "pat@example.com", "author@example.com")
	_member(env, "lee@example.com", "author@example.com")
	doc = _approved(
		env,
		recipients=None,
		custom_campaign_status="Sending",
		email_sent=1,
		total_recipients=2,
		email_group=[{"email_group": "Commercial"}],
		modified="2026-12-15 09:00:00",
		modified_by="editor@example.com",
	)
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=1) == 1
	# A colleague adds someone to the group by hand: nobody approved sending to them.
	_member(env, "new@example.com", "colleague@example.com")
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert [m["recipients"] for m in env.frappe.sent] == [["lee@example.com"]]
	reason = "1 person would now receive it whom the approval did not cover: new@example.com"
	assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == ("Paused", reason)
	assert doc.comments[-1].startswith(f"Paused, and the approval was taken back: {reason}.")
	# A paused campaign is not run, and does not start again without an approval.
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	with pytest.raises(ValidationError, match="it is Paused"):
		env.sending.start(doc)
	# Whoever added them cannot approve it; someone else can, for the people still to get it.
	_browser(env, monkeypatch)
	env.frappe.roles = ["Marketing Manager"]
	status = env.newsletter.campaign_status("NEWS-1")
	assert (status["status"], status["would_send"], status["reapproval_reason"]) == ("Paused", 2, reason)
	env.frappe.session.user = "colleague@example.com"
	with pytest.raises(ValidationError, match="added or changed people in its Email Group Commercial"):
		_newsletter(env, name="NEWS-1").approve_campaign(
			modified=doc.modified, fingerprint=status["fingerprint"]
		)
	env.frappe.session.user = "approver@example.com"
	_newsletter(env, name="NEWS-1").approve_campaign(modified=doc.modified, fingerprint=status["fingerprint"])
	assert doc.custom_approved_people == "new@example.com\npat@example.com"
	assert doc.comments[-1] == (
		"Approved again by approver@example.com, for the 2 people still to get it. Resume sending carries on."
	)
	# Resume sending: no refill, and the count kept whole.
	monkeypatch.setattr(env.audiences, "refill_for", lambda *a, **k: pytest.fail("a resume never refills"))
	env.sending.start(doc)
	assert (doc.custom_campaign_status, doc.total_recipients) == ("Sending", 3)
	assert (
		doc.comments[-1] == "Sending resumed for the 2 recipients still to get it, by approver@example.com."
	)
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 2
	assert sorted(m["recipients"][0] for m in env.frappe.sent) == [
		"lee@example.com",
		"new@example.com",
		"pat@example.com",
	]


def test_someone_who_agrees_after_refusing_needs_a_new_approval(env):
	_people(env.db)
	_settings(env)
	lead = env.db.tables["Lead"][0]
	lead["custom_marketing_email"] = "Unsubscribed"
	_member(env, "pat@example.com", "author@example.com")
	_member(env, lead["email_id"], "author@example.com")
	doc = _approved(env, recipients=None, email_group=[{"email_group": "Commercial"}])
	assert doc.custom_approved_people == "pat@example.com", "the approval covers who may receive it"
	lead["custom_marketing_email"] = "Subscribed"
	env.sending.start(doc)
	assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == (
		"Draft",
		"1 person would now receive it whom the approval did not cover: lee@example.com",
	)


def test_approval_refuses_a_list_that_moved_while_the_approver_read(env, monkeypatch):
	_people(env.db)
	_settings(env)
	_browser(env, monkeypatch)
	_member(env, "pat@example.com", "author@example.com")
	doc = FakeDoc(
		**_campaign(
			modified="2026-12-15 09:00:00",
			modified_by="editor@example.com",
			email_group=[{"email_group": "Commercial"}],
		)
	)
	env.frappe.docs["NEWS-1"] = doc
	env.frappe.roles = ["Marketing Manager"]
	env.frappe.session.user = "approver@example.com"
	shown = env.newsletter.campaign_status("NEWS-1")
	assert shown["would_send"] == 1
	# Someone joins the group while the approver reads; the Newsletter itself is untouched.
	_member(env, "new@example.com", "colleague@example.com")
	with pytest.raises(ValidationError, match="changed after you opened it"):
		_newsletter(env, name="NEWS-1").approve_campaign(
			modified="2026-12-15 09:00:00", fingerprint=shown["fingerprint"]
		)
	assert doc.get("custom_campaign_status") == "Draft" and doc.db_sets == []
	_newsletter(env, name="NEWS-1").approve_campaign(modified="2026-12-15 09:00:00", fingerprint=_shown(env))
	assert doc.custom_approved_people == "new@example.com\npat@example.com"


def _account(monkeypatch, **fields):
	"""frappe's EmailAccount.find_outgoing, answering with one account the test can change."""
	account = {
		"name": "Campaigns",
		"email_id": "team@example.com",
		"footer": "<p>Our address</p>",
		"reply_to_addresses": [],
		**fields,
	}

	class EmailAccount:
		@classmethod
		def find_outgoing(cls, match_by_email=None, match_by_doctype=None, _raise_error=False):
			return account

	leaf = types.ModuleType("frappe.email.doctype.email_account.email_account")
	leaf.EmailAccount = EmailAccount
	for name in ("frappe.email", "frappe.email.doctype", "frappe.email.doctype.email_account"):
		monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
	monkeypatch.setitem(sys.modules, leaf.__name__, leaf)
	return account


def test_a_change_to_the_email_around_the_content_takes_the_approval_back(env, monkeypatch):
	_people(env.db)
	account = _account(monkeypatch)
	render = env.rules.APPROVAL_PARTS["render"]

	def as_approved():
		_settings(env, advertisement_notice="This email is an advertisement.")
		account.update(footer="<p>Our address</p>", always_use_account_name_as_sender_name=0)
		account["reply_to_addresses"] = []
		env.db.defaults.clear()
		env.style.shell = "<html>"
		return _approved(env)

	for change in (
		lambda: _settings(env, advertisement_notice="Something nobody approved."),
		lambda: account.update(footer="<p>A new footer</p>"),
		lambda: account.update(always_use_account_name_as_sender_name=1),
		lambda: account["reply_to_addresses"].append({"_name": "Sales", "email": "sales@example.com"}),
		lambda: env.db.defaults.update(email_footer_address="Another street"),
		lambda: setattr(env.style, "shell", "<html><p>A redesigned letterhead</p>"),
	):
		doc = as_approved()
		change()
		env.sending.start(doc)
		assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == ("Draft", render)
	# A deploy changes only the logo's cache-busting token: no new approval for that.
	doc = as_approved()
	env.style.deploy = "deploy-2"
	env.sending.start(doc)
	assert doc.custom_campaign_status == "Sending"
	# Once it sends, the same kind of change pauses it before anything goes.
	env.style.shell = "<html><p>A redesigned letterhead</p>"
	assert env.sending.run_one("NEWS-1", env.sending.settings(), budget=10) == 0
	assert (doc.custom_campaign_status, doc.custom_reapproval_reason) == ("Paused", render)
	assert env.frappe.sent == []


def test_the_sample_email_is_stable_and_never_breaks_a_save(env):
	_settings(env)
	env.frappe.local.message_log = []
	real = env.frappe.render_template

	def render(template, context=None, **k):
		try:
			return real(template, context, **k)
		except Exception:
			env.frappe.local.message_log.append("Jinja Template Error")  # what frappe.throw queues
			raise

	env.frappe.render_template = render
	broken = _campaign(message="<p>{{ unclosed </p>")
	first = env.sending.render_fingerprint(broken)
	assert first == env.sending.render_fingerprint(broken)
	assert env.frappe.local.message_log == [], "no red dialog over a save or a status read"
	assert first != env.sending.render_fingerprint(_campaign())
	# What the campaign's actions write is no part of it: printed, it would never match its approval.
	quoting = _campaign(message="<p>{{ doc.custom_approved_by }} {{ doc.modified }}</p>")
	assert env.sending.render_fingerprint(quoting) == env.sending.render_fingerprint(
		dict(quoting, custom_approved_by="approver@example.com", modified="later")
	)


def test_a_paused_campaign_can_be_stopped_for_good(env):
	_settings(env)
	env.frappe.docs["NEWS-1"] = FakeDoc(**_campaign(custom_campaign_status="Paused", email_sent=1))
	_queue(env, "NEWS-1", "pat@example.com", "Not Sent")
	result = _newsletter(env, name="NEWS-1").stop_campaign(reason="the list was wrong")
	assert result == {"status": "Stopped", "deleted": 1}
	env.frappe.docs["NEWS-1"] = FakeDoc(**_campaign(custom_campaign_status="Approved", email_sent=1))
	assert _newsletter(env, name="NEWS-1").stop_campaign(reason="not resuming")["status"] == "Stopped"
	env.frappe.docs["NEWS-1"] = FakeDoc(**_campaign(custom_campaign_status="Approved"))
	with pytest.raises(ValidationError, match="paused for a new approval"):
		_newsletter(env, name="NEWS-1").stop_campaign(reason="never started")


def test_an_edit_that_voids_an_approval_to_resume_leaves_it_paused(env, monkeypatch):
	audience, doc = _audience_campaign(env, monkeypatch)
	doc.email_sent = 1  # paused, then approved again, and not resumed yet
	before = doc.as_dict()
	audience.relationship = "Any Account"
	saved = _newsletter(env, **before)
	saved.get_doc_before_save = lambda: FakeDoc(**before)
	saved.validate()
	assert saved.custom_campaign_status == "Paused", "some people already have it: not back to Draft"
	assert saved.custom_reapproval_reason == env.rules.APPROVAL_PARTS["audiences"]
	assert saved.custom_approved_people is None


def test_the_form_approves_a_paused_campaign_and_resumes_it():
	script = (APP / "public" / "js" / "email_campaigns" / "newsletter_campaign.js").read_text(
		encoding="utf-8"
	)
	assert (
		'(status === "Draft" || status === "Paused") && frappe.user.has_role("Marketing Manager")' in script
	)
	assert 'frm.add_custom_button(__("Resume sending"), () => resume(frm), __("Send"));' in script
	# Approve is a paused campaign's one loose button; Stop sending goes under Send there.
	assert 'frm.add_custom_button(__("Stop sending"), () => stop(frm), __("Send"));' in script
	for shown in (
		"s.reapproval_reason",
		"s.would_send",
		"s.approved_for",
		"Paused, and its approval taken back",
	):
		assert shown in script, shown


# --- the newsletter app's own sign-up and unsubscribe, and the email hook's imports (v1.932.0) -----


def _imports(path):
	"""Every module ``path`` imports as it loads, as dotted names (``from a import b`` gives ``a.b``).
	An import inside a function runs only when it is called, so it is not counted."""
	tree = ast.parse(path.read_text(encoding="utf-8"))
	found = set()
	for node in tree.body:
		if isinstance(node, ast.Import):
			found.update(alias.name for alias in node.names)
		elif isinstance(node, ast.ImportFrom):
			found.update(f"{node.module}.{alias.name}" for alias in node.names)
	return found


def test_the_email_hook_imports_nothing_from_the_campaign_package_but_the_rules(env):
	# frappe runs make_email_body_message for every email the site sends; an import error in the hook's
	# module would make every invoice and password reset fail, so it stays this small.
	folder = APP / "marketing" / "email_campaigns"
	assert _imports(folder / "headers.py") == {"frappe", f"{PKG}.rules"}
	assert all(name.split(".")[0] in sys.stdlib_module_names for name in _imports(folder / "rules.py"))
	for name in list(sys.modules):
		if name.startswith(PKG):
			del sys.modules[name]
	importlib.import_module(f"{PKG}.headers")
	loaded = {name for name in sys.modules if name.startswith(PKG)}
	assert loaded == {PKG, f"{PKG}.rules", f"{PKG}.headers"}


def test_the_newsletter_apps_sign_up_is_refused_under_every_name(env):
	hooks = _hooks()
	overrides = hooks["override_whitelisted_methods"]
	for original, name in (
		(env.newsletter_guard.SUBSCRIBE, "subscribe"),
		(env.newsletter_guard.CONFIRM, "confirm_subscription"),
	):
		assert overrides[original] == f"{PKG}.newsletter_guard.{name}"
		with pytest.raises(PermissionError_, match="turned off"):
			getattr(env.newsletter_guard, name)(email="anyone@example.com", email_group="Spring")
	assert set(env.newsletter_guard.ORIGINALS) == {
		"newsletter.newsletter.doctype.newsletter.newsletter.subscribe",
		"newsletter.newsletter.doctype.newsletter.newsletter.confirm_subscription",
	}
	assert f"{PKG}.newsletter_guard.seal_originals" in hooks["before_request"]
	# Neither stand-in is guest-callable: a guest is refused by frappe's whitelist before it runs.
	tree = ast.parse(
		(APP / "marketing" / "email_campaigns" / "newsletter_guard.py").read_text(encoding="utf-8")
	)
	decorated = {
		node.name: [ast.unparse(d) for d in node.decorator_list]
		for node in tree.body
		if isinstance(node, ast.FunctionDef) and node.decorator_list
	}
	assert decorated == {
		"subscribe": ["frappe.whitelist(methods=['POST'])"],
		"confirm_subscription": ["frappe.whitelist(methods=['POST'])"],
	}


def test_the_seal_takes_the_newsletter_apps_originals_off_the_whitelist_and_back(env, monkeypatch):
	guard = env.newsletter_guard
	originals = {name: (lambda *a, **k: None) for name in guard.ORIGINALS}
	overridden = dict.fromkeys(guard.ORIGINALS, True)
	monkeypatch.setattr(env.frappe, "get_attr", lambda name: originals[name], raising=False)
	monkeypatch.setattr(
		env.frappe,
		"override_whitelisted_method",
		lambda name: f"{PKG}.newsletter_guard.x" if overridden[name] else name,
		raising=False,
	)
	monkeypatch.setattr(env.frappe, "whitelisted", set(originals.values()), raising=False)
	guard.seal_originals()
	assert env.frappe.whitelisted == set()
	guard.seal_originals()  # again: still off, nothing re-added
	assert env.frappe.whitelisted == set()
	overridden[guard.SUBSCRIBE] = False
	guard.seal_originals()
	assert env.frappe.whitelisted == {originals[guard.SUBSCRIBE]}
	assert env.frappe.errors == []


def test_the_seal_is_quiet_without_the_newsletter_app_and_never_raises(env, monkeypatch):
	guard = env.newsletter_guard

	def missing(name):
		raise ModuleNotFoundError(name)

	monkeypatch.setattr(env.frappe, "get_attr", missing, raising=False)
	monkeypatch.setattr(env.frappe, "whitelisted", set(), raising=False)
	guard.seal_originals()
	assert env.frappe.errors == []

	def broken(name):
		raise RuntimeError("no database")

	monkeypatch.setattr(env.frappe, "get_attr", broken, raising=False)
	monkeypatch.setattr(env.frappe, "get_traceback", lambda: "trace", raising=False)
	guard.seal_originals()
	guard.seal_originals()
	assert env.frappe.errors == ["Email campaigns: sealing the newsletter app's sign-up failed"]


def _website_stubs(monkeypatch, pages):
	"""frappe's TemplatePage and ErrorPage, resolving ``pages`` ({path: (app, name)}) as frappe would."""
	template_page = types.ModuleType("frappe.website.page_renderers.template_page")
	error_page = types.ModuleType("frappe.website.page_renderers.error_page")

	class TemplatePage:
		def __init__(self, path, http_status_code=None):
			if path in pages:
				self.app, self.name = pages[path]

	class ErrorPage:
		def __init__(self, path=None, http_status_code=None, exception=None, title=None, message=None):
			self.http_status_code, self.message = http_status_code, message

		def render(self):
			return (self.http_status_code, self.message)

	template_page.TemplatePage = TemplatePage
	error_page.ErrorPage = ErrorPage
	for name in ("frappe.website", "frappe.website.page_renderers"):
		monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
	monkeypatch.setitem(sys.modules, template_page.__name__, template_page)
	monkeypatch.setitem(sys.modules, error_page.__name__, error_page)


def test_a_post_to_the_newsletter_apps_unsubscribe_page_is_refused(env, monkeypatch):
	_website_stubs(
		monkeypatch,
		{
			"unsubscribe": ("newsletter", "unsubscribe"),
			"unsubscribe.html": ("newsletter", "unsubscribe"),
			"email-preferences": ("erpnext_enhancements", "email-preferences"),
		},
	)
	page = env.newsletter_guard.NewsletterUnsubscribePost

	def asked(method, path):
		monkeypatch.setattr(env.frappe.local, "request", types.SimpleNamespace(method=method), raising=False)
		return page(path, 200).can_render()

	for path in ("unsubscribe", "/unsubscribe/", "unsubscribe.html"):
		assert asked("POST", path), path
		assert not asked("GET", path), path
	assert not asked("POST", "email-preferences")
	assert not asked("POST", "unsubscribe-me"), "an address that renders no unsubscribe page passes"
	status, message = page("unsubscribe", 200).render()
	assert status == 403 and "Unsubscribe link" in message
	assert f"{PKG}.newsletter_guard.NewsletterUnsubscribePost" in _hooks()["page_renderer"]


def test_the_unsubscribe_guard_refuses_when_it_cannot_tell(env, monkeypatch):
	template_page = types.ModuleType("frappe.website.page_renderers.template_page")

	class Broken:
		def __init__(self, *a, **k):
			raise RuntimeError("no site")

	template_page.TemplatePage = Broken
	monkeypatch.setitem(sys.modules, template_page.__name__, template_page)
	monkeypatch.setattr(env.frappe.local, "request", types.SimpleNamespace(method="POST"), raising=False)
	assert env.newsletter_guard.NewsletterUnsubscribePost("unsubscribe", 200).can_render()
	monkeypatch.setattr(env.frappe.local, "request", None, raising=False)
	assert not env.newsletter_guard.NewsletterUnsubscribePost("unsubscribe", 200).can_render()
