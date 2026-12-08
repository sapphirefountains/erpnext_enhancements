"""Bench-free tests for the Opportunity's comments and CRM notes reaching its Project (v1.887.0).

The operations manager, 2026-12-08: "I need to verify all information from the Opportunity
(including comments) comes over to the newly Created Project." ``crm_enhancements/comment_copy.py``
copies each user Comment and each CRM Note onto the Project's timeline. What these guard, most
expensive first:

* **Never twice.** The creator, a retry after a deploy flushed the queue, the adoption of a
  back-linked Project and the Project's own ``after_insert`` can all ask. A second run writes
  nothing.
* **The author and the time survive.** ``Document.insert`` would stamp every copy
  "Administrator, just now" and re-send every old @mention, so the copy is written with
  ``db_insert`` after the original's owner and creation are set.
* **Only what a person wrote.** Frappe's own Attachment / Assigned / Info rows stay behind.
* **A Project is never refused over its comments.** The hook rolls back to its savepoint, drops
  any message the failure queued, logs and returns.
* **Only for someone who may read the deal** (the v1.887.0 review). Projects User, HR User, HR
  Manager and Website Manager can make a Project but not read an Opportunity; naming a deal on a
  Project must not hand them its timeline. Nor may they plant the link for someone else's save:
  ``guard_opportunity_link`` (Project ``validate``) refuses a new or changed link to a deal the
  person saving cannot read, and passes one already stored.

Every name here is invented. Run: python -m unittest erpnext_enhancements.tests.test_comment_copy -v
"""

import sys
import types
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

OPP = "CRM-OPP-2099-00001"
PROJECT = "PRJ-09999"

#: Mutable state the frappe stub reads at call time; reset per test.
STATE = {}

comment_copy = None


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key)

	def __setattr__(self, key, value):
		self[key] = value


class FakeOpportunity(_Dict):
	def get(self, key, default=None):
		return dict.get(self, key, default)


class FakeComment:
	def __init__(self, values):
		self.__dict__.update(values)
		self.name = None
		self.owner = None
		self.creation = None

	def set_new_name(self):
		self.name = f"c{len(STATE['written']) + 1:04d}"

	def db_insert(self):
		fail = STATE.get("fail_insert")
		# True fails every insert; a number fails that insert (1-based), after the earlier ones landed.
		if fail is True or (fail and len(STATE["written"]) + 1 == fail):
			raise RuntimeError("database went away")
		row = {
			"name": self.name,
			"comment_type": self.comment_type,
			"reference_doctype": self.reference_doctype,
			"reference_name": self.reference_name,
			"content": self.content,
			"owner": self.owner,
			"creation": self.creation,
			"modified": self.modified,
			"modified_by": self.modified_by,
			"comment_email": self.comment_email,
			"comment_by": self.comment_by,
		}
		STATE["written"].append(row)
		STATE["comments"].append(row)


def _get_all(doctype, filters=None, fields=None, order_by=None, **kwargs):
	assert doctype == "Comment", doctype
	filters = filters or {}
	out = []
	for row in STATE["comments"]:
		if all(row.get(key) == value for key, value in filters.items()):
			out.append(_Dict({field: row.get(field) for field in fields}))
	return out


def _get_doc(*args):
	if isinstance(args[0], dict):
		STATE["get_doc_dicts"].append(args[0])
		return FakeComment(args[0])
	doctype, name = args
	assert doctype == "Opportunity" and name == OPP, args
	return STATE["opp"]


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")
	frappe.flags = _Dict(in_install=False)
	frappe.get_all = _get_all
	frappe.get_doc = _get_doc
	frappe.get_traceback = lambda: "Traceback: stub"
	frappe.log_error = lambda **kwargs: STATE["errors"].append(kwargs)

	def exists(doctype, name):
		return doctype == "Opportunity" and name == OPP and STATE.get("opp_exists", True)

	def savepoint(save_point):
		STATE["savepoints"][save_point] = (len(STATE["written"]), len(STATE["comments"]))

	def rollback(save_point=None):
		# Only a rollback to a savepoint is expected here: the hook must never undo the Project.
		assert save_point, "a whole-transaction rollback would take the Project with it"
		written, comments = STATE["savepoints"][save_point]
		del STATE["written"][written:]
		del STATE["comments"][comments:]
		STATE["rolled_back_to"].append(save_point)

	def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
		STATE["perm_checks"].append((doctype, ptype, doc, frappe.session.user))
		return frappe.session.user not in STATE["cannot_read"]

	frappe.db = types.SimpleNamespace(exists=exists, savepoint=savepoint, rollback=rollback)
	frappe.has_permission = has_permission
	frappe.session = types.SimpleNamespace(user="Administrator")
	frappe._ = lambda text: text

	class StubPermissionError(Exception):
		pass

	def throw(message, exc=None, title=None):
		STATE["thrown"].append((message, title))
		raise (exc or RuntimeError)(message)

	frappe.PermissionError = StubPermissionError
	frappe.throw = throw
	frappe.local = types.SimpleNamespace(message_log=[])
	utils = types.ModuleType("frappe.utils")
	utils.get_fullname = lambda user: STATE["fullnames"].get(user, user)
	frappe.utils = utils

	core = types.ModuleType("frappe.core")
	doctype_pkg = types.ModuleType("frappe.core.doctype")
	comment_pkg = types.ModuleType("frappe.core.doctype.comment")
	comment_mod = types.ModuleType("frappe.core.doctype.comment.comment")
	comment_mod.update_comment_in_doc = lambda doc: STATE["counted"].append(doc.name)
	frappe.core = core
	core.doctype = doctype_pkg
	doctype_pkg.comment = comment_pkg
	comment_pkg.comment = comment_mod

	for name, module in {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.core": core,
		"frappe.core.doctype": doctype_pkg,
		"frappe.core.doctype.comment": comment_pkg,
		"frappe.core.doctype.comment.comment": comment_mod,
	}.items():
		sys.modules[name] = module
	return frappe


_saved_modules = {}


def setUpModule():
	global comment_copy
	for name in (
		"frappe",
		"frappe.utils",
		"frappe.core",
		"frappe.core.doctype",
		"frappe.core.doctype.comment",
		"frappe.core.doctype.comment.comment",
	):
		_saved_modules[name] = sys.modules.get(name)
	_install_frappe_stub()
	sys.modules.pop("erpnext_enhancements.crm_enhancements.comment_copy", None)
	from erpnext_enhancements.crm_enhancements import comment_copy as module

	comment_copy = module


def tearDownModule():
	for name, module in _saved_modules.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module
	sys.modules.pop("erpnext_enhancements.crm_enhancements.comment_copy", None)


def _opp_comment(owner, creation, content, comment_type="Comment", **extra):
	row = {
		"comment_type": comment_type,
		"reference_doctype": "Opportunity",
		"reference_name": OPP,
		"content": content,
		"owner": owner,
		"creation": creation,
		"comment_email": owner,
		"comment_by": None,
	}
	row.update(extra)
	return row


def _reset(**overrides):
	STATE.clear()
	STATE.update(
		comments=[],
		written=[],
		counted=[],
		errors=[],
		get_doc_dicts=[],
		fullnames={"sam.example@example.com": "Sam Example"},
		opp=FakeOpportunity(name=OPP, notes=[]),
		savepoints={},
		rolled_back_to=[],
		perm_checks=[],
		cannot_read=set(),
		thrown=[],
	)
	STATE.update(overrides)
	frappe = sys.modules["frappe"]
	frappe.session.user = "Administrator"
	frappe.local.message_log = []


class TestStamp(unittest.TestCase):
	def test_a_datetime_and_its_text_compare_equal(self):
		when = datetime(2026, 3, 4, 5, 6, 7, 890)
		self.assertEqual(comment_copy.stamp(when), "2026-03-04 05:06:07.000890")
		self.assertEqual(comment_copy.stamp("2026-03-04 05:06:07.00089"), "2026-03-04 05:06:07.000890")
		self.assertEqual(comment_copy.stamp("2026-03-04T05:06:07.000890"), "2026-03-04 05:06:07.000890")

	def test_a_time_without_microseconds_is_padded(self):
		self.assertEqual(comment_copy.stamp("2026-03-04 05:06:07"), "2026-03-04 05:06:07.000000")

	def test_nothing_is_none(self):
		for value in (None, "", "   "):
			with self.subTest(value=value):
				self.assertIsNone(comment_copy.stamp(value))

	def test_the_key_ignores_case_in_the_author(self):
		self.assertEqual(
			comment_copy.comment_key("Sam.Example@Example.com", "2026-03-04 05:06:07", "Hi "),
			comment_copy.comment_key("sam.example@example.com", datetime(2026, 3, 4, 5, 6, 7), "Hi"),
		)

	def test_the_key_holds_the_words(self):
		# The v1.887.0 review: author and time alone would take a different comment written in the
		# same microsecond for the copy and drop it.
		self.assertNotEqual(
			comment_copy.comment_key("a@example.com", "2026-03-04 05:06:07", "Site walk"),
			comment_copy.comment_key("a@example.com", "2026-03-04 05:06:07", "Pump arrived"),
		)


class TestWhatIsCopied(unittest.TestCase):
	def test_only_comments_a_person_wrote(self):
		rows = [
			_opp_comment("a@example.com", "2026-01-01 10:00:00", "Site walk on Tuesday"),
			_opp_comment("a@example.com", "2026-01-01 10:01:00", "plan.pdf", comment_type="Attachment"),
			_opp_comment("a@example.com", "2026-01-01 10:02:00", "assigned", comment_type="Assigned"),
			_opp_comment("a@example.com", "2026-01-01 10:03:00", "   "),
			_opp_comment("a@example.com", None, "No time, cannot be keyed"),
		]
		copies = comment_copy.from_comments(rows)
		self.assertEqual([row["content"] for row in copies], ["Site walk on Tuesday"])

	def test_a_note_keeps_its_author_and_time(self):
		notes = [
			{
				"note": "<p>Customer wants it lit</p>",
				"added_by": "sam.example@example.com",
				"added_on": "2026-02-02 09:00:00",
			},
			{"note": "<p>Fallback stamps</p>", "owner": "b@example.com", "creation": "2026-02-03 09:00:00"},
			{"note": "", "added_by": "b@example.com", "added_on": "2026-02-04 09:00:00"},
		]
		copies = comment_copy.from_notes(
			notes, lambda user: {"sam.example@example.com": "Sam Example"}.get(user)
		)
		self.assertEqual(len(copies), 2)
		self.assertEqual(copies[0]["owner"], "sam.example@example.com")
		self.assertEqual(copies[0]["creation"], "2026-02-02 09:00:00")
		self.assertEqual(copies[0]["comment_by"], "Sam Example")
		self.assertEqual(copies[1]["owner"], "b@example.com")
		self.assertEqual(copies[1]["creation"], "2026-02-03 09:00:00")
		self.assertIsNone(copies[1]["comment_by"])

	def test_what_the_project_holds_is_skipped_and_so_is_a_repeat(self):
		wanted = [
			{"owner": "a@example.com", "creation": "2026-01-02 00:00:00", "content": "second"},
			{"owner": "a@example.com", "creation": "2026-01-01 00:00:00", "content": "first"},
			{"owner": "A@example.com", "creation": "2026-01-02 00:00:00.000000", "content": "second"},
		]
		held = [{"owner": "a@example.com", "creation": datetime(2026, 1, 1), "content": "first"}]
		self.assertEqual([row["content"] for row in comment_copy.to_copy(wanted, held)], ["second"])

	def test_a_different_comment_at_the_same_moment_is_still_copied(self):
		wanted = [
			{"owner": "a@example.com", "creation": "2026-01-01 00:00:00", "content": "first"},
			{"owner": "a@example.com", "creation": "2026-01-01 00:00:00", "content": "also first"},
		]
		held = [{"owner": "a@example.com", "creation": datetime(2026, 1, 1), "content": "first"}]
		self.assertEqual([row["content"] for row in comment_copy.to_copy(wanted, held)], ["also first"])


class TestCopyOpportunityComments(unittest.TestCase):
	def setUp(self):
		_reset()
		STATE["comments"] += [
			_opp_comment("a@example.com", "2026-01-01 10:00:00.123456", "Site walk on Tuesday"),
			_opp_comment("a@example.com", "2026-01-01 10:05:00", "plan.pdf", comment_type="Attachment"),
		]
		STATE["opp"]["notes"] = [
			{
				"note": "<p>Customer wants it lit</p>",
				"added_by": "sam.example@example.com",
				"added_on": "2026-02-02 09:00:00",
			},
		]

	def test_each_comment_and_note_lands_by_its_author_at_its_time(self):
		written = comment_copy.copy_opportunity_comments(OPP, PROJECT)
		self.assertEqual(written, 2)
		first, second = STATE["written"]
		self.assertEqual(
			(first["reference_doctype"], first["reference_name"], first["comment_type"]),
			("Project", PROJECT, "Comment"),
		)
		self.assertEqual((first["owner"], first["creation"]), ("a@example.com", "2026-01-01 10:00:00.123456"))
		self.assertEqual(
			(first["modified_by"], first["modified"]), ("a@example.com", "2026-01-01 10:00:00.123456")
		)
		self.assertEqual(first["content"], "Site walk on Tuesday")
		self.assertEqual((second["owner"], second["comment_by"]), ("sam.example@example.com", "Sam Example"))
		self.assertEqual(second["content"], "<p>Customer wants it lit</p>")
		# Counted into the Project's _comments the way Comment.on_update would.
		self.assertEqual(STATE["counted"], [first["name"], second["name"]])

	def test_a_second_run_writes_nothing(self):
		comment_copy.copy_opportunity_comments(OPP, PROJECT)
		self.assertEqual(comment_copy.copy_opportunity_comments(OPP, PROJECT), 0)
		self.assertEqual(len(STATE["written"]), 2)

	def test_a_loaded_opportunity_is_used_as_it_is(self):
		self.assertEqual(comment_copy.copy_opportunity_comments(STATE["opp"], PROJECT), 2)

	def test_nothing_to_copy_reads_nothing_more(self):
		_reset()
		self.assertEqual(comment_copy.copy_opportunity_comments(OPP, PROJECT), 0)
		self.assertEqual(STATE["get_doc_dicts"], [])

	def test_the_copy_is_never_written_through_insert(self):
		# insert() would stamp it "Administrator, just now" and re-send every old @mention.
		# (FakeComment has no insert(), so the runs above would raise too.)
		source = (REPO_ROOT / "erpnext_enhancements" / "crm_enhancements" / "comment_copy.py").read_text(
			encoding="utf-8"
		)
		body = source[source.index("def _write") : source.index("def copy_on_project_insert")]
		self.assertIn("comment.db_insert()", body)
		self.assertNotIn(".insert(", body)


class TestTheProjectHook(unittest.TestCase):
	def setUp(self):
		_reset()
		STATE["comments"].append(_opp_comment("a@example.com", "2026-01-01 10:00:00", "Site walk on Tuesday"))

	def doc(self, **values):
		return types.SimpleNamespace(name=PROJECT, **values)

	def test_a_project_from_an_opportunity_gets_its_comments(self):
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual(len(STATE["written"]), 1)

	def test_a_project_without_the_field_is_left_alone(self):
		# doc_events fire during ERPNext's test bootstrap, before the Custom Field exists.
		comment_copy.copy_on_project_insert(self.doc())
		self.assertEqual(STATE["written"], [])

	def test_a_missing_opportunity_is_left_alone(self):
		STATE["opp_exists"] = False
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual((STATE["written"], STATE["errors"]), ([], []))

	def test_a_failure_is_logged_and_never_raised(self):
		STATE["fail_insert"] = True
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual(len(STATE["errors"]), 1)
		self.assertEqual(STATE["errors"][0]["reference_name"], PROJECT)

	def test_a_failure_part_way_keeps_nothing_it_wrote(self):
		# The second copy fails after the first landed: the savepoint takes the first back too, so
		# the Project is saved with none rather than some.
		STATE["comments"].append(_opp_comment("a@example.com", "2026-01-01 11:00:00", "Pump arrived"))
		STATE["fail_insert"] = 2
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual(STATE["rolled_back_to"], ["opportunity_comment_copy"])
		self.assertEqual(STATE["written"], [])
		self.assertEqual(len(STATE["errors"]), 1)

	def test_a_failure_leaves_no_message_for_the_person(self):
		frappe = sys.modules["frappe"]
		frappe.local.message_log = [{"message": "earlier, not ours"}]
		real_get_all = frappe.get_all

		def throwing_get_all(*args, **kwargs):
			frappe.local.message_log.append({"message": "queued by a throw"})
			raise RuntimeError("refused")

		frappe.get_all = throwing_get_all
		try:
			comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		finally:
			frappe.get_all = real_get_all
		self.assertEqual(frappe.local.message_log, [{"message": "earlier, not ours"}])
		self.assertEqual(len(STATE["errors"]), 1)

	def test_someone_who_cannot_read_the_opportunity_gets_nothing(self):
		# A Projects User can make a Project and type any deal into its Opportunity link.
		sys.modules["frappe"].session.user = "pat.example@example.com"
		STATE["cannot_read"].add("pat.example@example.com")
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual(STATE["written"], [])
		self.assertEqual(STATE["errors"], [])
		self.assertEqual(STATE["perm_checks"], [("Opportunity", "read", OPP, "pat.example@example.com")])

	def test_someone_who_can_read_the_opportunity_gets_its_comments(self):
		sys.modules["frappe"].session.user = "pat.example@example.com"
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual(len(STATE["written"]), 1)
		self.assertEqual(STATE["perm_checks"], [("Opportunity", "read", OPP, "pat.example@example.com")])

	def test_administrator_is_not_asked(self):
		# The creator's job runs as Administrator; its endpoint already required write on the deal.
		comment_copy.copy_on_project_insert(self.doc(custom_opportunity=OPP))
		self.assertEqual(STATE["perm_checks"], [])
		self.assertEqual(len(STATE["written"]), 1)

	def test_the_link_guard_is_wired_as_a_project_validate(self):
		hooks = (REPO_ROOT / "erpnext_enhancements" / "hooks.py").read_text(encoding="utf-8")
		validate = hooks.split('"Project": {', 1)[1].split('"validate": [', 1)[1].split("]", 1)[0]
		self.assertIn('"erpnext_enhancements.crm_enhancements.comment_copy.guard_opportunity_link"', validate)

	def test_it_is_wired_as_a_project_after_insert(self):
		hooks = (REPO_ROOT / "erpnext_enhancements" / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"erpnext_enhancements.crm_enhancements.comment_copy.copy_on_project_insert"', hooks)

	def test_the_adoption_branch_copies_too(self):
		source = (REPO_ROOT / "erpnext_enhancements" / "crm_enhancements" / "api.py").read_text(
			encoding="utf-8"
		)
		self.assertIn("comment_copy.copy_opportunity_comments(opp, back_linked)", source)


class FakeProject:
	"""A Project being saved: what it carries now, and what was stored before (None: new)."""

	def __init__(self, opportunity, stored=None, new=False, flags=None):
		self.values = {"custom_opportunity": opportunity}
		self.stored = stored
		self.new = new
		# Document.flags is a frappe._dict; insert/save(ignore_permissions=True) sets the key.
		self.flags = dict(flags or {})

	def get(self, key, default=None):
		return self.values.get(key, default)

	def is_new(self):
		return self.new

	def get_doc_before_save(self):
		return None if self.new else {"custom_opportunity": self.stored}


class TestTheOpportunityLinkGuard(unittest.TestCase):
	"""The second fix round of the v1.887.0 review: ``custom_opportunity`` is an editable Link, and
	the copies run as whoever saves. Someone who cannot read a deal must not be able to point a
	Project at it and wait for a save by someone who can."""

	def setUp(self):
		_reset()
		sys.modules["frappe"].session.user = "pat.example@example.com"
		STATE["cannot_read"].add("pat.example@example.com")

	def guard(self, doc):
		comment_copy.guard_opportunity_link(doc)

	def test_a_new_project_naming_an_unreadable_deal_is_refused(self):
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			self.guard(FakeProject(OPP, new=True))
		((message, title),) = STATE["thrown"]
		self.assertIn(OPP, message)
		self.assertEqual(title, "Opportunity link")

	def test_a_changed_link_to_an_unreadable_deal_is_refused(self):
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			self.guard(FakeProject(OPP, stored="CRM-OPP-2099-00002"))
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			self.guard(FakeProject(OPP, stored=None))

	def test_an_unchanged_link_passes_on_a_later_save(self):
		# Someone who cannot read the deal still edits the Project's other fields.
		self.guard(FakeProject(OPP, stored=OPP))
		self.assertEqual((STATE["thrown"], STATE["perm_checks"]), ([], []))

	def test_clearing_the_link_passes(self):
		self.guard(FakeProject("", stored=OPP))
		self.assertEqual(STATE["thrown"], [])

	def test_someone_who_can_read_the_deal_may_link_it(self):
		STATE["cannot_read"].clear()
		self.guard(FakeProject(OPP, new=True))
		self.guard(FakeProject(OPP, stored="CRM-OPP-2099-00002"))
		self.assertEqual(STATE["thrown"], [])
		self.assertEqual(len(STATE["perm_checks"]), 2)

	def test_administrator_is_not_asked(self):
		sys.modules["frappe"].session.user = "Administrator"
		self.guard(FakeProject(OPP, new=True))
		self.assertEqual((STATE["thrown"], STATE["perm_checks"]), ([], []))

	def test_a_deal_that_cannot_be_judged_is_refused(self):
		real = sys.modules["frappe"].has_permission

		def raising(*args, **kwargs):
			raise LookupError("Opportunity not found")

		sys.modules["frappe"].has_permission = raising
		try:
			with self.assertRaises(sys.modules["frappe"].PermissionError):
				self.guard(FakeProject(OPP, new=True))
		finally:
			sys.modules["frappe"].has_permission = real

	def test_a_migrate_is_left_alone(self):
		sys.modules["frappe"].flags["in_migrate"] = True
		try:
			self.guard(FakeProject(OPP, new=True))
		finally:
			sys.modules["frappe"].flags["in_migrate"] = False
		self.assertEqual(STATE["thrown"], [])

	def test_server_code_that_skips_permissions_may_link_it(self):
		# Service-call intake inserts the deal and its Project as whoever takes the call, and
		# Service Call create is open to roles that cannot read an Opportunity.
		self.guard(FakeProject(OPP, new=True, flags={"ignore_permissions": True}))
		self.guard(FakeProject(OPP, stored="CRM-OPP-2099-00002", flags={"ignore_permissions": True}))
		self.assertEqual((STATE["thrown"], STATE["perm_checks"]), ([], []))

	def test_a_normal_save_without_the_flag_is_still_refused(self):
		# A Desk save, frappe.client and Data Import leave the flag unset; other flags change nothing.
		for flags in ({}, {"ignore_permissions": False}, {"ignore_mandatory": True, "ignore_links": True}):
			with self.subTest(flags=flags):
				with self.assertRaises(sys.modules["frappe"].PermissionError):
					self.guard(FakeProject(OPP, new=True, flags=flags))

	def test_service_call_intake_is_the_flagged_path(self):
		# The skip above exists for this caller. If _make_project ever stops inserting with
		# ignore_permissions, intake by a supervisor who cannot read deals would be refused.
		source = (REPO_ROOT / "erpnext_enhancements" / "sapphire_maintenance" / "service_calls.py").read_text(
			encoding="utf-8"
		)
		body = source[source.index("def _make_project(") :]
		body = body[: body.index("\ndef ")]
		self.assertIn('values["custom_opportunity"] = opportunity', body)
		self.assertIn("doc.insert(ignore_permissions=True)", body)

	def test_a_duplicated_project_does_not_carry_the_link(self):
		# Project "Duplicate" copies every field without no_copy. A copy that kept the link would
		# claim a second Project for the same deal, and the guard would refuse it, confusingly, to
		# anyone who cannot read the deal.
		import json

		rows = json.loads(
			(REPO_ROOT / "erpnext_enhancements" / "fixtures" / "custom_field.json").read_text(
				encoding="utf-8"
			)
		)
		(field,) = [r for r in rows if r["name"] == "Project-custom_opportunity"]
		self.assertEqual(field["no_copy"], 1)


if __name__ == "__main__":
	unittest.main()
