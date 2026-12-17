"""The Finance Team may open the Bank Reconciliation Tool (v1.934.0).

ERPNext 16 ships ``Bank Reconciliation Tool`` for System Manager only, so the Finance Hub's
shortcut to it failed for every finance user but the System Managers.
``patches/grant_bank_reconciliation_to_finance_team`` grants the Finance Team read and write.
These tests run it against a stand-in ``frappe`` and check four things:

* it copies the standard rows first (``setup_custom_perms``), or the System Manager row is lost;
* it inserts or widens, never narrows;
* it is skipped without the role;
* it can never raise.

They also check that it runs on migrate and on a fresh install.

Bench-free: ``python -m unittest erpnext_enhancements.tests.test_bank_reconciliation_access -v``.
"""

import json
import sys
import types
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
PATCH_MODULE = "erpnext_enhancements.patches.grant_bank_reconciliation_to_finance_team"

_SAVED = {}
modules = {}


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key) from None


class State:
	def __init__(self):
		self.doctypes = {"Bank Reconciliation Tool"}
		self.roles = {"Finance Team", "System Manager"}
		self.rows = []  # Custom DocPerm rows
		self.calls = []
		self.errors = []
		self.raise_on_setup = False


STATE = State()


def _install():
	frappe = types.ModuleType("frappe")

	def exists(doctype, name=None, *args, **kwargs):
		if doctype == "DocType":
			return name in STATE.doctypes
		if doctype == "Role":
			return name in STATE.roles
		raise AssertionError(f"unexpected exists({doctype!r})")

	def _matches(row, filters):
		return all(row.get(key) == value for key, value in filters.items())

	def get_value(doctype, filters, fields, as_dict=False):
		assert doctype == "Custom DocPerm"
		for row in STATE.rows:
			if _matches(row, filters):
				return _Dict({field: row.get(field, 0) for field in fields})
		return None

	def set_value(doctype, name, values):
		assert doctype == "Custom DocPerm"
		STATE.calls.append(("set_value", name, dict(values)))
		for row in STATE.rows:
			if row["name"] == name:
				row.update(values)

	frappe.db = types.SimpleNamespace(exists=exists, get_value=get_value, set_value=set_value)

	class _Doc(dict):
		def insert(self, ignore_permissions=False):
			STATE.calls.append(("insert", self["role"]))
			row = {key: value for key, value in self.items() if key != "doctype"}
			row["name"] = f"row{len(STATE.rows)}"
			row.setdefault("if_owner", 0)
			STATE.rows.append(row)
			return self

	frappe.get_doc = lambda data: _Doc(data)
	frappe.clear_cache = lambda doctype=None: STATE.calls.append(("clear_cache", doctype))
	frappe.log_error = lambda title=None, message=None: STATE.errors.append(title)
	frappe.get_traceback = lambda: "traceback"

	permissions = types.ModuleType("frappe.permissions")

	def setup_custom_perms(doctype):
		if STATE.raise_on_setup:
			raise RuntimeError("boom")
		STATE.calls.append(("setup_custom_perms", doctype))
		if not any(row["parent"] == doctype for row in STATE.rows):
			# what frappe does: copy the standard rows across, here ERPNext's one System Manager row
			STATE.rows.append(
				{"name": "std0", "parent": doctype, "role": "System Manager", "permlevel": 0, "if_owner": 0,
				 "read": 1, "write": 1, "create": 1, "delete": 1}
			)

	permissions.setup_custom_perms = setup_custom_perms
	frappe.permissions = permissions
	sys.modules.update({"frappe": frappe, "frappe.permissions": permissions})


def setUpModule():
	for name in list(sys.modules):
		if name.startswith(("erpnext_enhancements", "frappe")):
			_SAVED[name] = sys.modules.pop(name)
	_install()
	import importlib

	modules["patch"] = importlib.import_module(PATCH_MODULE)


def tearDownModule():
	for name in list(sys.modules):
		if name.startswith(("erpnext_enhancements", "frappe")):
			sys.modules.pop(name, None)
	sys.modules.update(_SAVED)
	_SAVED.clear()
	modules.clear()


class ThePatch(unittest.TestCase):
	def setUp(self):
		STATE.__init__()
		self.patch = modules["patch"]

	def finance_rows(self):
		return [row for row in STATE.rows if row["role"] == "Finance Team"]

	def test_copies_the_standard_rows_before_inserting(self):
		self.assertTrue(self.patch.grant_bank_reconciliation_to_finance_team())
		kinds = [call[0] for call in STATE.calls]
		self.assertLess(kinds.index("setup_custom_perms"), kinds.index("insert"))
		roles = {row["role"] for row in STATE.rows}
		self.assertEqual(roles, {"System Manager", "Finance Team"}, "the System Manager row must survive")

	def test_grants_read_and_write_at_level_zero_only(self):
		self.patch.grant_bank_reconciliation_to_finance_team()
		(row,) = self.finance_rows()
		self.assertEqual(row["permlevel"], 0)
		self.assertEqual((row["read"], row["write"]), (1, 1))
		for right in ("create", "delete", "submit", "cancel", "amend"):
			self.assertFalse(row.get(right), right)
		self.assertIn(("clear_cache", "Bank Reconciliation Tool"), STATE.calls)

	def test_safe_twice(self):
		self.assertTrue(self.patch.grant_bank_reconciliation_to_finance_team())
		self.assertFalse(self.patch.grant_bank_reconciliation_to_finance_team())
		self.assertEqual(len(self.finance_rows()), 1)

	def test_widens_a_read_only_row_and_never_narrows(self):
		STATE.rows.append(
			{"name": "fin", "parent": "Bank Reconciliation Tool", "role": "Finance Team", "permlevel": 0,
			 "if_owner": 0, "read": 1, "write": 0, "delete": 1}
		)
		self.assertTrue(self.patch.grant_bank_reconciliation_to_finance_team())
		self.assertIn(("set_value", "fin", {"write": 1}), STATE.calls)
		(row,) = self.finance_rows()
		self.assertEqual((row["read"], row["write"], row["delete"]), (1, 1, 1))

	def test_skipped_without_the_role_or_the_doctype(self):
		STATE.roles.discard("Finance Team")
		self.assertFalse(self.patch.grant_bank_reconciliation_to_finance_team())
		STATE.__init__()
		STATE.doctypes.clear()
		self.assertFalse(self.patch.grant_bank_reconciliation_to_finance_team())
		self.assertEqual(STATE.calls, [], "nothing touched, not even setup_custom_perms")

	def test_execute_never_raises(self):
		STATE.raise_on_setup = True
		self.patch.execute()
		self.assertEqual(STATE.errors, ["grant_bank_reconciliation_to_finance_team"])


class TheWiring(unittest.TestCase):
	def test_runs_on_migrate_and_on_a_fresh_install(self):
		patches = (APP / "patches.txt").read_text(encoding="utf-8").split()
		self.assertIn(PATCH_MODULE, patches)
		hooks = (APP / "hooks.py").read_text(encoding="utf-8")
		self.assertIn(f'"{PATCH_MODULE}.execute"', hooks)

	def test_not_also_a_fixture(self):
		"""Custom DocPerm fixtures replace a doctype's rows wholesale; this doctype is the patch's."""
		rows = json.loads((APP / "fixtures" / "custom_docperm.json").read_text(encoding="utf-8"))
		self.assertNotIn("Bank Reconciliation Tool", {row["parent"] for row in rows})

	def test_the_finance_hub_offers_the_tool_to_the_same_role(self):
		hub = json.loads(
			(APP / "accounting_intake" / "workspace" / "finance_hub" / "finance_hub.json").read_text(encoding="utf-8")
		)
		self.assertIn("Bank Reconciliation Tool", {row.get("link_to") for row in hub.get("shortcuts", [])} | {
			row.get("link_to") for row in hub.get("links", [])
		})
		self.assertIn(modules["patch"].ROLE, {row["role"] for row in hub.get("roles", [])})


if __name__ == "__main__":
	unittest.main()
