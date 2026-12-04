"""Bench-free tests for the patch that empties the Customer form's snapshot tables (v1.876.7).

``patches/clear_customer_related_snapshot_rows`` deletes the rows the Customer form script used
to store in ``custom_projects`` (Accounts Project) and ``custom_opportunities`` (Accounts
Opportunity) until v1.876.5. These tests run it against an in-memory ``tabAccounts Project`` and
``tabAccounts Opportunity``. They check that it removes only rows matching **both** filters
(``parenttype`` Customer and the right ``parentfield``), that it is a no-op on a site without
the tables, that one table's failure leaves the other alone, and that it never loads or saves a
document. The stub's ``has_column`` raises on an unknown table, as frappe's does, so a patch that
asked it before ``table_exists`` would fail here rather than on the deploy.

A minimal ``frappe`` stub is installed in ``setUpModule`` and removed afterwards.

Run: python -m unittest erpnext_enhancements.tests.test_customer_snapshot_rows_cleanup -v
"""

import ast
import contextlib
import importlib
import io
import json
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
PATCH_NAME = "clear_customer_related_snapshot_rows"
PATCH_MODULE = f"erpnext_enhancements.patches.{PATCH_NAME}"
PATCH_FILE = APP / "patches" / f"{PATCH_NAME}.py"

PROJECTS = "Accounts Project"
OPPORTUNITIES = "Accounts Opportunity"
COLUMNS = {"name", "parent", "parenttype", "parentfield", "idx"}

_saved = {}
patch = None


class TableMissingError(Exception):
    pass


class FakeDB:
    """In-memory child tables with the five ``frappe.db`` calls the patch may make."""

    def __init__(self, tables=None, columns=None):
        self.tables = tables if tables is not None else {}
        self.columns = columns or {}
        self.deletes = []
        self.fail_delete_on = set()
        self.fail_table_exists = False

    def _rows(self, doctype):
        if doctype not in self.tables:
            raise TableMissingError(f"tab{doctype}")
        return self.tables[doctype]

    @staticmethod
    def _matches(row, filters):
        return all(row.get(key) == value for key, value in filters.items())

    def table_exists(self, doctype, cached=True):
        if self.fail_table_exists:
            raise RuntimeError("database went away")
        return doctype in self.tables

    def has_column(self, doctype, column):
        # frappe's has_column prefixes "tab" itself and raises on an unknown table.
        self._rows(doctype)
        return column in self.columns.get(doctype, COLUMNS)

    def count(self, doctype, filters=None, **kwargs):
        return sum(1 for row in self._rows(doctype) if self._matches(row, filters or {}))

    def delete(self, doctype, filters=None, **kwargs):
        rows = self._rows(doctype)
        if doctype in self.fail_delete_on:
            raise RuntimeError(f"lock wait timeout on tab{doctype}")
        if not filters:
            raise AssertionError("delete without filters would empty the whole table")
        self.deletes.append((doctype, dict(filters)))
        self.tables[doctype] = [row for row in rows if not self._matches(row, filters)]


def _row(name, parenttype, parentfield, parent="ACC-1"):
    return {"name": name, "parent": parent, "parenttype": parenttype, "parentfield": parentfield}


def _forbidden(*args, **kwargs):
    raise AssertionError("the patch must not load, list or delete documents")


def _install_frappe():
    frappe = types.ModuleType("frappe")
    frappe.db = FakeDB()
    frappe.logged = []
    frappe.log_error = lambda title=None, message=None, **kw: frappe.logged.append(title)
    frappe.get_traceback = lambda *a, **kw: "Traceback (stub)"
    for name in ("get_doc", "get_all", "get_list", "get_cached_doc", "delete_doc", "new_doc"):
        setattr(frappe, name, _forbidden)
    sys.modules["frappe"] = frappe
    return frappe


def setUpModule():
    global patch
    for name in ("frappe", PATCH_MODULE):
        _saved[name] = sys.modules.get(name)
        sys.modules.pop(name, None)
    _install_frappe()
    patch = importlib.import_module(PATCH_MODULE)


def tearDownModule():
    for name, module in _saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def _frappe():
    return sys.modules["frappe"]


def _run(fn):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = fn()
    return result, out.getvalue()


class PatchTestCase(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB(
            tables={
                PROJECTS: [
                    _row("p1", "Customer", "custom_projects", "ACC-1"),
                    _row("p2", "Customer", "custom_projects", "ACC-2"),
                    _row("p3", "Customer", "custom_projects", "ACC-2"),
                    # Same child DocType, same field name, another parent: must stay.
                    _row("p4", "Supplier", "custom_projects", "SUP-1"),
                    # A Customer row in some other table field: must stay.
                    _row("p5", "Customer", "custom_other_projects", "ACC-1"),
                ],
                OPPORTUNITIES: [
                    _row("o1", "Customer", "custom_opportunities", "ACC-1"),
                    _row("o2", "Customer", "custom_opportunities", "ACC-3"),
                    _row("o3", "Lead", "custom_opportunities", "LEAD-1"),
                    # The projects field name on the opportunities table: must stay.
                    _row("o4", "Customer", "custom_projects", "ACC-1"),
                ],
            }
        )
        _frappe().db = self.db
        _frappe().logged = []

    def names(self, doctype):
        return sorted(row["name"] for row in self.db.tables[doctype])


class DeletesOnlyMatchingRows(PatchTestCase):
    def test_removes_only_rows_matching_both_filters(self):
        removed, out = _run(patch.clear_customer_related_snapshot_rows)
        self.assertEqual(removed, {PROJECTS: 3, OPPORTUNITIES: 2})
        self.assertEqual(self.names(PROJECTS), ["p4", "p5"])
        self.assertEqual(self.names(OPPORTUNITIES), ["o3", "o4"])
        self.assertIn("removed 3 Accounts Project rows from Customer.custom_projects", out)
        self.assertIn("removed 2 Accounts Opportunity rows from Customer.custom_opportunities", out)
        self.assertEqual(_frappe().logged, [])

    def test_each_delete_carries_both_filters(self):
        _run(patch.clear_customer_related_snapshot_rows)
        self.assertEqual(
            self.db.deletes,
            [
                (PROJECTS, {"parenttype": "Customer", "parentfield": "custom_projects"}),
                (OPPORTUNITIES, {"parenttype": "Customer", "parentfield": "custom_opportunities"}),
            ],
        )

    def test_second_run_deletes_nothing(self):
        _run(patch.clear_customer_related_snapshot_rows)
        self.db.deletes.clear()
        removed, _ = _run(patch.clear_customer_related_snapshot_rows)
        self.assertEqual(removed, {PROJECTS: 0, OPPORTUNITIES: 0})
        self.assertEqual(self.db.deletes, [])
        self.assertEqual(self.names(PROJECTS), ["p4", "p5"])
        self.assertEqual(self.names(OPPORTUNITIES), ["o3", "o4"])


class NoOpWithoutTables(PatchTestCase):
    def test_fresh_install_without_either_table(self):
        self.db.tables.clear()
        removed, out = _run(patch.execute)
        self.assertIsNone(removed)
        self.assertEqual(self.db.deletes, [])
        self.assertEqual(_frappe().logged, [])
        self.assertIn("no table for Accounts Project; skipped", out)
        self.assertIn("no table for Accounts Opportunity; skipped", out)
        result, _ = _run(patch.clear_customer_related_snapshot_rows)
        self.assertEqual(result, {PROJECTS: None, OPPORTUNITIES: None})

    def test_one_table_missing_still_clears_the_other(self):
        del self.db.tables[PROJECTS]
        removed, _ = _run(patch.clear_customer_related_snapshot_rows)
        self.assertEqual(removed, {PROJECTS: None, OPPORTUNITIES: 2})
        self.assertEqual(self.names(OPPORTUNITIES), ["o3", "o4"])
        self.assertEqual(_frappe().logged, [])

    def test_table_without_parent_columns_is_skipped(self):
        self.db.columns[PROJECTS] = {"name", "parent", "idx"}
        removed, out = _run(patch.clear_customer_related_snapshot_rows)
        self.assertEqual(removed[PROJECTS], None)
        self.assertEqual(self.names(PROJECTS), ["p1", "p2", "p3", "p4", "p5"])
        self.assertIn("Accounts Project has no parenttype/parentfield column; skipped", out)
        self.assertEqual(removed[OPPORTUNITIES], 2)


class NeverRaises(PatchTestCase):
    def test_failure_on_one_table_is_logged_and_the_other_still_runs(self):
        self.db.fail_delete_on.add(PROJECTS)
        removed, out = _run(patch.execute)
        self.assertIsNone(removed)
        self.assertEqual(self.names(PROJECTS), ["p1", "p2", "p3", "p4", "p5"])
        self.assertEqual(self.names(OPPORTUNITIES), ["o3", "o4"])
        self.assertEqual(_frappe().logged, ["Customer snapshot rows cleanup failed on Accounts Project"])
        self.assertIn("Accounts Project failed; see the Error Log", out)

    def test_database_failure_everywhere_does_not_abort_the_migrate(self):
        self.db.fail_table_exists = True
        _, out = _run(patch.execute)
        self.assertEqual(self.db.deletes, [])
        self.assertEqual(len(_frappe().logged), 2)
        self.assertNotIn("aborted early", out)

    def test_even_the_logger_failing_does_not_raise(self):
        self.db.fail_table_exists = True

        def broken_log(*args, **kwargs):
            raise RuntimeError("Error Log insert failed too")

        original = _frappe().log_error
        _frappe().log_error = broken_log
        try:
            _run(patch.execute)
        finally:
            _frappe().log_error = original


class Wiring(unittest.TestCase):
    def test_tables_match_the_customer_custom_fields(self):
        fields = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
        options = {
            row["fieldname"]: row.get("options")
            for row in fields
            if row.get("dt") == "Customer" and row.get("fieldname") in ("custom_projects", "custom_opportunities")
        }
        self.assertEqual(
            {parentfield: doctype for doctype, parentfield in patch.TABLES},
            options,
        )

    def test_child_doctypes_are_still_shipped(self):
        # The patch empties the tables; it must not be paired with deleting the DocTypes.
        for folder in ("accounts_project", "accounts_opportunity"):
            path = APP / "crm_enhancements" / "doctype" / folder / f"{folder}.json"
            self.assertTrue(path.is_file(), path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")).get("istable"), 1)

    def test_registered_post_model_sync_with_a_readme_row(self):
        text = (APP / "patches.txt").read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()]
        entry = f"erpnext_enhancements.patches.{PATCH_NAME}"
        self.assertEqual(lines.count(entry), 1)
        self.assertGreater(lines.index(entry), lines.index("[post_model_sync]"))
        readme = (APP / "patches" / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"| `{PATCH_NAME}` | post |", readme)

    def test_source_never_loads_or_saves_a_document(self):
        tree = ast.parse(PATCH_FILE.read_text(encoding="utf-8"))
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        for name in ("get_doc", "get_all", "get_list", "save", "delete_doc", "sql", "commit"):
            self.assertNotIn(name, called)


if __name__ == "__main__":
    unittest.main()
