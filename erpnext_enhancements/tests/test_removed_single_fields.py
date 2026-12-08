# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""No code reads a Single field that ERPNext 16 removed. Bench-free, AST only.

ERPNext 16 moved ``default_wip_warehouse``, ``default_fg_warehouse`` and
``default_scrap_warehouse`` off the Manufacturing Settings Single onto each Company
(``erpnext/patches/v16_0/set_company_wise_warehouses.py``), and the Default Warehouse off Stock
Settings onto the Company too. Checked against ``company.json``, ``manufacturing_settings.json``
and ``stock_settings.json`` at tag v16.61.0 (what prod ran on 2026-12-08).

``frappe.db.get_single_value("Manufacturing Settings", "default_wip_warehouse")`` then does not
return None: it calls ``frappe.throw("Field {0} does not exist on {1}")``. A throw queues its message
for the browser *before* it raises, so the person sees a modal even when the caller wraps the read in
``try/except`` -- which is how the Project dashboard's stock section and the Product Build plan
shipped the popup to the operations manager. No bench-free suite sees it: a stubbed
``get_single_value`` returns whatever the stub says. Only a source rule does.

The rule: no ``get_single_value`` / ``set_single_value`` / ``get_cached_value`` / ``get_value``
aimed at one of these Singles may name a field in ``REMOVED``. Read the Company instead, behind
``frappe.db.has_column("Company", field)``. Out of scope: a Single name held in a variable (the rule
needs the literal first argument).
When a later ERPNext upgrade removes another field this app reads, add it to ``REMOVED`` with the
tag it was checked at.

Run: python -m unittest erpnext_enhancements.tests.test_removed_single_fields
"""

import ast
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]

#: ``{Single: fields it no longer has at v16.61.0}``.
REMOVED = {
	"Manufacturing Settings": frozenset(
		{"default_wip_warehouse", "default_fg_warehouse", "default_scrap_warehouse"}
	),
	"Stock Settings": frozenset({"default_warehouse"}),
}

READERS = frozenset({"get_single_value", "set_single_value", "get_cached_value", "get_value"})
SKIP_PARTS = frozenset({"tests", "node_modules", "__pycache__", ".git"})


def _sources():
	for path in sorted(APP.rglob("*.py")):
		if not SKIP_PARTS.intersection(path.parts):
			yield path


def _constants(node):
	"""Every string literal in a node (a field name, or a list of them)."""
	return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _offenders(tree):
	enclosing = {}
	for fn in ast.walk(tree):
		if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
			for child in ast.walk(fn):
				enclosing[child] = fn
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in READERS:
			if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in REMOVED:
				single = node.args[0].value
				named = set().union(*(_constants(arg) for arg in node.args[1:]), set())
				# ``get_single_value("Manufacturing Settings", field)`` in a loop: the names are
				# somewhere else in the function, so judge by everything that function spells out.
				if len(node.args) > 1 and isinstance(node.args[1], ast.Name) and node in enclosing:
					named |= _constants(enclosing[node])
				for field in sorted(named & REMOVED[single]):
					yield node.lineno, single, field
		# The tuple-of-pairs idiom: ``for doctype, field in (("Manufacturing Settings", "default_fg_warehouse"), ...)``
		if isinstance(node, ast.Tuple) and len(node.elts) == 2:
			first, second = node.elts
			if (
				isinstance(first, ast.Constant)
				and isinstance(second, ast.Constant)
				and first.value in REMOVED
				and second.value in REMOVED[first.value]
			):
				yield node.lineno, first.value, second.value


class TestNoRemovedSingleFieldIsRead(unittest.TestCase):
	def test_no_reader_names_a_field_the_single_no_longer_has(self):
		found = []
		for path in _sources():
			try:
				tree = ast.parse(path.read_text(encoding="utf-8"))
			except (SyntaxError, UnicodeDecodeError):
				continue
			for lineno, single, field in _offenders(tree):
				found.append(f"{path.relative_to(APP)}:{lineno} {single}.{field}")
		self.assertEqual(
			found,
			[],
			"ERPNext 16 moved these fields to the Company; get_single_value on the old Single throws "
			"'Field ... does not exist' and the browser shows it even when the call is caught. Read "
			"the Company behind frappe.db.has_column(...):\n  " + "\n  ".join(found),
		)

	def test_the_rule_sees_the_pattern_it_guards(self):
		"""An absence assertion over an empty or blind scan passes forever."""
		bad = ast.parse('frappe.db.get_single_value("Manufacturing Settings", "default_wip_warehouse")')
		self.assertEqual(len(list(_offenders(bad))), 1)
		pair = ast.parse('for d, f in (("Stock Settings", "default_warehouse"),): pass')
		self.assertEqual(len(list(_offenders(pair))), 1)
		loop = ast.parse(
			"def f():\n"
			"    for field in ('default_wip_warehouse',):\n"
			"        frappe.db.get_single_value('Manufacturing Settings', field)\n"
		)
		self.assertEqual(len(list(_offenders(loop))), 1)
		fine = ast.parse('frappe.db.get_single_value("Stock Settings", "auto_indent")')
		self.assertEqual(list(_offenders(fine)), [])
		self.assertGreater(len(list(_sources())), 200, "source walk collapsed -- rule proves nothing")


if __name__ == "__main__":
	unittest.main()
