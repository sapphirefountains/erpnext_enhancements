"""Bench-free tests: ``api.comments.add_comment`` keeps one note when the same note is sent twice (v1.874.1).

The Comments App's Submit stayed live until the server answered, so a double-click sent the note twice
and the two requests ran side by side. By 2026-12-02 prod held six such pairs of identical Comment rows
on Customer, five of them since 2026-11-29, each 3 to 106 ms apart, and a triple on a Quotation. comments.js now sends once per
press (``scripts/test_comments_app_submit.mjs``). The server refuses the repeat too, because a Desk tab
open across the deploy keeps the old script until it reloads. These tests pin that refusal: what counts
as the same note, that a failed insert gives the claim back, and that a Redis outage never loses a note.

Installs a minimal ``frappe`` stub in ``setUpModule`` (execution time, not import), with a fake Redis
that honours ``SET NX``.

Run: python -m unittest erpnext_enhancements.tests.test_comments_double_submit -v
"""

import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

comments = None
STATE = {}


class StubValidationError(Exception):
	pass


class StubDuplicateEntryError(StubValidationError):
	pass


# The real class name matters: comments.js reads ``exc_type === "DuplicateEntryError"``.
StubDuplicateEntryError.__name__ = "DuplicateEntryError"


class StubThrow(Exception):
	def __init__(self, message, exc, title):
		super().__init__(message)
		self.exc = exc
		self.title = title


class FakeRedis:
	def __init__(self):
		self.store = {}
		self.set_calls = []
		self.down = False

	def make_key(self, key):
		return f"site1|{key}"

	def set(self, key, value, ex=None, nx=False):
		self.set_calls.append({"key": key, "ex": ex, "nx": nx})
		if self.down:
			raise ConnectionError("redis unreachable")
		if nx and key in self.store:
			return None
		self.store[key] = value
		return True

	def delete(self, key):
		self.store.pop(key, None)


class FakeCallbacks:
	"""frappe.utils.CallbackManager: add, run (runs and empties), reset."""

	def __init__(self):
		self.functions = []

	def add(self, fn):
		self.functions.append(fn)

	def run(self):
		while self.functions:
			self.functions.pop(0)()

	def reset(self):
		self.functions.clear()


class FakeDB(types.SimpleNamespace):
	"""The transaction hooks as v16.61's Database runs them: commit empties after_rollback, a full
	rollback runs it (frappe.app rolls back on any exception in the handler)."""

	def __init__(self, **kwargs):
		super().__init__(**kwargs)
		self.after_rollback = FakeCallbacks()

	def commit(self):
		self.after_rollback.reset()

	def rollback(self):
		self.after_rollback.run()


class FakeComment(types.SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)

	def insert(self, **kwargs):
		if STATE["fail_next_insert"]:
			STATE["fail_next_insert"] = False
			raise RuntimeError("insert failed")
		self.name = f"c{len(STATE['inserted']) + 1}"
		self.owner = STATE["user"]
		self.creation = "2026-12-02 10:00:00"
		STATE["inserted"].append(self)


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")

	def whitelist(*args, **kwargs):
		return lambda fn: fn

	def throw(msg, exc=StubValidationError, title=None, **kwargs):
		raise StubThrow(msg, exc, title)

	frappe.whitelist = whitelist
	frappe.throw = throw
	frappe._ = lambda s: s
	frappe.ValidationError = StubValidationError
	frappe.DuplicateEntryError = StubDuplicateEntryError
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.session = types.SimpleNamespace(user="blake@example.com")
	frappe.has_permission = lambda *a, **k: True
	frappe.new_doc = lambda doctype: FakeComment(doctype=doctype)

	def get_doc(doctype, name):
		if STATE.get("fail_user_read"):
			raise RuntimeError("user read failed")
		return types.SimpleNamespace(full_name="Test User", user_image=None)

	frappe.get_doc = get_doc
	frappe.db = FakeDB(
		get_value=lambda doctype, name, fields, as_dict=False: types.SimpleNamespace(
			name=name,
			comment_type="Comment",
			reference_doctype="Customer",
			reference_name="Polynesian Pools",
			custom_parent_comment=None,
		)
	)
	frappe.cache = FakeRedis()
	sys.modules["frappe"] = frappe
	return frappe


def setUpModule():
	global comments
	_install_frappe_stub()
	sys.modules.pop("erpnext_enhancements.api.comments", None)
	from erpnext_enhancements.api import comments as mod

	comments = mod


NOTE = '<div class="ql-editor read-mode"><p>Phone call--I would be by on Tuesday</p></div>'


class TestOneNotePerSubmission(unittest.TestCase):
	def setUp(self):
		self.frappe = sys.modules["frappe"]
		self.frappe.cache = FakeRedis()
		self.frappe.db.after_rollback.reset()
		self.frappe.session.user = "blake@example.com"
		STATE.clear()
		STATE.update(user="blake@example.com", inserted=[], fail_next_insert=False, fail_user_read=False)

	def _add(self, doctype="Customer", name="Polynesian Pools", text=NOTE, parent=None):
		return comments.add_comment(doctype, name, text, parent_comment=parent)

	def test_the_same_note_twice_keeps_the_first_and_refuses_the_second(self):
		first = self._add()
		with self.assertRaises(StubThrow) as refused:
			self._add()
		self.assertEqual(len(STATE["inserted"]), 1, "the repeat was saved as a second Comment")
		self.assertEqual(first["name"], "c1")
		self.assertIs(refused.exception.exc, self.frappe.DuplicateEntryError)
		self.assertEqual(refused.exception.exc.__name__, "DuplicateEntryError")
		self.assertEqual(refused.exception.title, "Already saved")

	def test_the_claim_is_atomic_and_short(self):
		self._add()
		claim = self.frappe.cache.set_calls[0]
		self.assertTrue(claim["nx"], "the claim is not SET NX, so two requests side by side both win")
		self.assertEqual(claim["ex"], comments.REPEAT_WINDOW_SECONDS)
		self.assertLessEqual(comments.REPEAT_WINDOW_SECONDS, 30)
		self.assertTrue(claim["key"].startswith("site1|ee_comment_submit:"), "the key is not site-scoped")
		self.assertNotIn("Phone call", claim["key"], "the note's text is in the cache key")

	def test_once_the_window_has_passed_the_same_note_saves_again(self):
		self._add()
		self.frappe.cache.store.clear()  # the key expired
		self._add()
		self.assertEqual(len(STATE["inserted"]), 2)

	def test_different_text_is_a_different_note(self):
		self._add()
		self._add(text=NOTE.replace("Tuesday", "Wednesday"))
		self.assertEqual(len(STATE["inserted"]), 2)

	def test_another_person_sending_the_same_text_is_a_different_note(self):
		self._add()
		self.frappe.session.user = STATE["user"] = "noah@example.com"
		self._add()
		self.assertEqual(len(STATE["inserted"]), 2)

	def test_the_same_text_on_another_record_is_a_different_note(self):
		self._add()
		self._add(name="Snow Canyon Construction")
		self._add(doctype="Opportunity", name="Polynesian Pools")
		self.assertEqual(len(STATE["inserted"]), 3)

	def test_the_same_text_as_a_reply_is_a_different_note(self):
		self._add()
		self._add(parent="c1")
		self.assertEqual(len(STATE["inserted"]), 2)
		self.assertEqual(STATE["inserted"][1].custom_parent_comment, "c1")

	def test_a_failed_insert_gives_the_claim_back(self):
		STATE["fail_next_insert"] = True
		with self.assertRaises(RuntimeError):
			self._add()
		self.assertEqual(self.frappe.cache.store, {}, "a failed insert kept its claim")
		self._add()
		self.assertEqual(len(STATE["inserted"]), 1, "the retry after a failure was refused")

	def test_a_failure_after_the_insert_gives_the_claim_back_on_rollback(self):
		"""The row rolls back with the request, so the claim must go with it: a retry inside the window
		would otherwise be refused, and nothing would be saved."""
		STATE["fail_user_read"] = True
		with self.assertRaises(RuntimeError):
			self._add()
		self.assertTrue(self.frappe.cache.store, "the claim was released before the rollback")
		self.frappe.db.rollback()  # what frappe.app does when the handler raises
		self.assertEqual(self.frappe.cache.store, {}, "a rolled-back note kept its claim")
		STATE["fail_user_read"] = False
		self._add()
		self.assertEqual(len(STATE["inserted"]), 2, "the retry after a rolled-back note was refused")

	def test_a_committed_note_keeps_its_claim(self):
		self._add()
		self.frappe.db.commit()  # the request ends and commits
		self.frappe.db.rollback()  # a later rollback on the same connection
		with self.assertRaises(StubThrow):
			self._add()
		self.assertEqual(len(STATE["inserted"]), 1, "a later rollback released a saved note's claim")

	def test_a_redis_outage_never_loses_a_note(self):
		self.frappe.cache.down = True
		self._add()
		self._add()
		self.assertEqual(len(STATE["inserted"]), 2)

	def test_an_empty_note_is_refused_before_any_claim(self):
		with self.assertRaises(StubThrow):
			self._add(text="")
		self.assertEqual(self.frappe.cache.set_calls, [])


class TestClientAndServerAgree(unittest.TestCase):
	"""The browser recognises the refusal by its exception class name. Keep both sides on one name."""

	def test_comments_js_reads_the_refusals_exception_name(self):
		js = (REPO_ROOT / "erpnext_enhancements" / "public" / "js" / "comments.js").read_text(
			encoding="utf-8"
		)
		self.assertIn('exc_type === "DuplicateEntryError"', js)
		self.assertIn("claim_submit(dialog)", js)


if __name__ == "__main__":
	unittest.main()
