# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Blank ``_assign`` values (v1.909.1): the patch that lets those records be merged again.

RUNS ``patches.clear_blank_assign_json`` against an in-memory frappe stub. It checks that the
patch updates only ``tab*`` tables, only rows whose ``_assign`` is the empty string, and sets them
to NULL. It skips a table with nothing to change, and one failing table logs and lets the rest run.
A failed table list returns quietly, and a second run changes nothing. Static guards: the patch is
registered in ``patches.txt`` and listed in the patches README, and it never calls ``save``,
``set_value`` or ``delete_doc``.

Bench-free, unittest-style:
``python -m unittest erpnext_enhancements.tests.test_clear_blank_assign_json``.
It installs its own ``frappe`` stub in ``setUpModule``, so it has its own CI step.
"""

import importlib
import io
import re
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
PATCH_FILE = APP / "patches" / "clear_blank_assign_json.py"
MODULE = "erpnext_enhancements.patches.clear_blank_assign_json"

STATE = {}


def _reset(tables, fail_list=False, fail_tables=()):
	STATE.clear()
	STATE.update(
		# table -> list of _assign values
		tables={name: list(values) for name, values in tables.items()},
		fail_list=fail_list,
		fail_tables=set(fail_tables),
		updates=[],
		errors=[],
	)


def _table_of(query):
	match = re.search(r"FROM `((?:[^`]|``)+)`|UPDATE `((?:[^`]|``)+)`", query)
	name = match.group(1) or match.group(2)
	return name.replace("``", "`")


def _sql(query, values=None, as_list=False, **kwargs):
	text = " ".join(query.split())
	if "information_schema.columns" in text:
		if STATE["fail_list"]:
			raise RuntimeError("information_schema unavailable")
		# A non-DocType table with the column, to prove it is ignored.
		names = [*STATE["tables"].keys(), "__global_search_assign"]
		return [[name] for name in names]
	table = _table_of(text)
	if table in STATE["fail_tables"]:
		raise RuntimeError(f"cannot touch {table}")
	assert values == ("",), f"the blank must be a bound parameter, got {values!r}"
	rows = STATE["tables"][table]
	if text.startswith("SELECT COUNT(*)"):
		return [[sum(1 for value in rows if value == "")]]
	if text.startswith("UPDATE"):
		assert "SET `_assign` = NULL WHERE `_assign` = %s" in text, text
		assert "modified" not in text, "the patch must not move modified"
		STATE["updates"].append(table)
		STATE["tables"][table] = [None if value == "" else value for value in rows]
		return []
	raise AssertionError(f"unexpected query: {text}")


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")
	frappe.db = types.SimpleNamespace(sql=_sql)
	frappe.get_traceback = lambda *a, **k: "traceback"

	def log_error(title=None, message=None, **kwargs):
		STATE["errors"].append(title)

	frappe.log_error = log_error
	sys.modules["frappe"] = frappe


_SAVED = {}


def setUpModule():
	for name in ("frappe", MODULE):
		_SAVED[name] = sys.modules.get(name)
	_install_frappe_stub()


def tearDownModule():
	for name, module in _SAVED.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _run():
	sys.modules.pop(MODULE, None)
	patch = importlib.import_module(MODULE)
	out = io.StringIO()
	with redirect_stdout(out):
		patch.execute()
	return out.getvalue()


class TestClearBlankAssign(unittest.TestCase):
	def test_blank_becomes_null_and_everything_else_stays(self):
		_reset(
			{
				"tabCustomer": ["", None, "[]", '["a@example.com"]', ""],
				"tabTask": [""],
				"tabItem": [None, "[]"],
			}
		)
		log = _run()
		self.assertEqual(STATE["tables"]["tabCustomer"], [None, None, "[]", '["a@example.com"]', None])
		self.assertEqual(STATE["tables"]["tabTask"], [None])
		self.assertEqual(STATE["tables"]["tabItem"], [None, "[]"])
		# A table with nothing blank is counted but never updated.
		self.assertEqual(sorted(STATE["updates"]), ["tabCustomer", "tabTask"])
		self.assertNotIn("__global_search_assign", STATE["updates"])
		self.assertIn("tabCustomer: 2", log)
		self.assertIn("3 row(s) set to NULL across 3 table(s)", log)
		self.assertEqual(STATE["errors"], [])

	def test_second_run_changes_nothing(self):
		_reset({"tabCustomer": ["", "[]"]})
		_run()
		STATE["updates"].clear()
		log = _run()
		self.assertEqual(STATE["updates"], [])
		self.assertIn("0 row(s)", log)

	def test_one_failing_table_logs_and_the_rest_run(self):
		_reset({"tabContact": [""], "tabLead": [""], "tabTask": [""]}, fail_tables={"tabLead"})
		_run()
		self.assertEqual(STATE["tables"]["tabContact"], [None])
		self.assertEqual(STATE["tables"]["tabTask"], [None])
		self.assertEqual(STATE["tables"]["tabLead"], [""])
		self.assertEqual(STATE["errors"], ["clear_blank_assign_json: could not update tabLead"])

	def test_failed_table_list_returns_quietly(self):
		_reset({"tabCustomer": [""]}, fail_list=True)
		_run()
		self.assertEqual(STATE["tables"]["tabCustomer"], [""])
		self.assertEqual(STATE["errors"], ["clear_blank_assign_json: could not list tables"])


class TestStaticGuards(unittest.TestCase):
	def test_registered_in_patches_txt(self):
		entries = (APP / "patches.txt").read_text(encoding="utf-8").split()
		self.assertIn(MODULE, entries)

	def test_listed_in_patches_readme(self):
		readme = (APP / "patches" / "README.md").read_text(encoding="utf-8")
		self.assertIn("`clear_blank_assign_json`", readme)

	def test_no_document_writes(self):
		source = PATCH_FILE.read_text(encoding="utf-8")
		code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
		body = code.split('"""', 2)[2]  # drop the module docstring
		for call in (".save(", "set_value(", "delete_doc(", "db.commit("):
			self.assertNotIn(call, body)


if __name__ == "__main__":
	unittest.main()
