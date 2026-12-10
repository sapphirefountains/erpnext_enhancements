"""A field set in ``on_cancel`` is never stored. Bench-free; reads source, imports nothing.

Frappe 16 cancels by setting ``docstatus = 2`` and saving. ``Document._save`` runs
``before_cancel``, writes the row (``db_update``), and only then calls ``on_cancel`` from
``run_post_save_methods``; ``validate`` does not run on a cancel at all. So ``self.status =
"Void"`` in ``on_cancel`` changes the object in memory, reaches the Version row that is written
afterwards, and never reaches the table. Read at frappe v16.63.2, ``frappe/model/document.py``.

Four controllers did exactly that. The first contract ever canceled on production,
SF-WAR-2026-0002 on 2026-12-10, still read "Signed" afterwards (v1.898.2). The status now goes in
``before_cancel``, and this suite fails the build on a controller that sets a field in
``on_cancel`` again, directly or through a helper method of its own class that it calls.
"""

import ast
import json
import pathlib
import unittest

APP = pathlib.Path(__file__).resolve().parents[1]

# Attributes that are read in memory after on_cancel rather than stored: ERPNext's own
# ``ignore_linked_doctypes`` is read by ``check_no_back_links_exist``, which runs after on_cancel.
IN_MEMORY = {"flags", "ignore_linked_doctypes"}

FIXED = {
    "project_contract": ("Project Contract", "Void"),
    "project_scope_of_work": ("Project Scope of Work", "Superseded"),
    "budget_reallocation": ("Budget Reallocation", "Canceled"),
    "change_order": ("Change Order", "Canceled"),
}


def _self_assignments(func):
    found = []
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            # self.set(...) / self.update({...}) / setattr(self, ...) store nothing either.
            fn = node.func
            if (
                isinstance(fn, ast.Attribute)
                and fn.attr in ("set", "update")
                and isinstance(fn.value, ast.Name)
                and fn.value.id == "self"
            ):
                found.append(f"{fn.attr}(...)")
            elif (
                isinstance(fn, ast.Name)
                and fn.id == "setattr"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "self"
            ):
                found.append("setattr(...)")
            continue
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                if target.attr not in IN_MEMORY and not target.attr.startswith("_"):
                    found.append(target.attr)
    return found


def _own_calls(func):
    calls = []
    for node in ast.walk(func):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        ):
            calls.append(node.func.attr)
    return calls


def fields_set_in_on_cancel(source):
    """``{class name: [field, ...]}`` for every class whose on_cancel sets a field."""
    problems = {}
    for cls in ast.walk(ast.parse(source)):
        if not isinstance(cls, ast.ClassDef):
            continue
        methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
        on_cancel = methods.get("on_cancel")
        if on_cancel is None:
            continue
        fields = _self_assignments(on_cancel)
        for name in _own_calls(on_cancel):
            if name in methods and name != "on_cancel":
                fields += [f"{f} (via {name})" for f in _self_assignments(methods[name])]
        if fields:
            problems[cls.name] = fields
    return problems


def _sources():
    for path in sorted(APP.rglob("*.py")):
        if "tests" in path.relative_to(APP).parts:
            continue
        yield path, path.read_text(encoding="utf-8")


class TestCancelHooksStoreStatus(unittest.TestCase):
    def test_no_controller_sets_a_field_in_on_cancel(self):
        offenders = {}
        for path, source in _sources():
            if "def on_cancel" not in source:
                continue
            for cls, fields in fields_set_in_on_cancel(source).items():
                offenders[f"{path.relative_to(APP)}::{cls}"] = fields
        self.assertEqual(
            offenders,
            {},
            "A field set in on_cancel is never stored: Frappe writes the row before on_cancel runs "
            "and skips validate on a cancel. Set it in before_cancel instead.",
        )

    def test_the_sweep_catches_the_shape_that_broke(self):
        broke = (
            "class C:\n"
            "    def on_cancel(self):\n"
            "        self.status = 'Void'\n"
            "class D:\n"
            "    def on_cancel(self):\n"
            "        self.set_status()\n"
            "    def set_status(self):\n"
            "        self.status = 'Canceled'\n"
            "class E:\n"
            "    def on_cancel(self):\n"
            "        self.ignore_linked_doctypes = ('GL Entry',)\n"
            "        self.flags.x = 1\n"
            "        self.db_set('status', 'Void')\n"
            "class F:\n"
            "    def on_cancel(self):\n"
            "        self.set('status', 'Void')\n"
            "        setattr(self, 'status', 'Void')\n"
        )
        self.assertEqual(
            fields_set_in_on_cancel(broke),
            {"C": ["status"], "D": ["status (via set_status)"], "F": ["set(...)", "setattr(...)"]},
        )

    def test_each_fixed_controller_sets_its_status_before_the_write(self):
        for folder in FIXED:
            path = APP / "project_enhancements" / "doctype" / folder / f"{folder}.py"
            tree = ast.parse(path.read_text(encoding="utf-8"))
            cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
            methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
            self.assertIn("before_cancel", methods, folder)
            before = methods["before_cancel"]
            sets = _self_assignments(before)
            for name in _own_calls(before):
                if name in methods:
                    sets += _self_assignments(methods[name])
            self.assertIn("status", sets, folder)

    def test_the_patch_writes_a_status_each_doctype_allows(self):
        patch = APP / "patches" / "fix_status_of_canceled_documents.py"
        tree = ast.parse(patch.read_text(encoding="utf-8"))
        targets = next(
            ast.literal_eval(n.value)
            for n in tree.body
            if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "TARGETS" for t in n.targets)
        )
        self.assertEqual(set(targets), set(FIXED.values()))
        for folder, (doctype, status) in FIXED.items():
            meta = json.loads(
                (APP / "project_enhancements" / "doctype" / folder / f"{folder}.json").read_text(encoding="utf-8")
            )
            self.assertEqual(meta["name"], doctype)
            field = next(f for f in meta["fields"] if f["fieldname"] == "status")
            self.assertIn(status, field["options"].split("\n"), doctype)

    def test_the_patch_is_registered_after_model_sync(self):
        text = (APP / "patches.txt").read_text(encoding="utf-8")
        post = text.index("[post_model_sync]")
        self.assertGreater(text.index("erpnext_enhancements.patches.fix_status_of_canceled_documents"), post)


if __name__ == "__main__":
    unittest.main()
