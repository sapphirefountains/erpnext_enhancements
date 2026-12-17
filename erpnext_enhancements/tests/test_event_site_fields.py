"""Bench-free tests for Water Source and Electricity Source on event deals (v1.916.0).

The operations manager asked on 2026-12-14 for both on every event Opportunity, copied to the
Project the crew works from. ``crm_enhancements/event_site.py`` holds the rule; read its docstring
first. What can go wrong, and what each class here pins:

*A plain ``reqd`` breaks system writes.* ERPNext's Declare Lost saves the whole document, the
Project-creation job saves the deal to link it back, and old event deals hold neither field. So the
fields carry ``mandatory_depends_on`` (checked in the browser only: Frappe 16.63's
``_get_missing_mandatory_fields`` reads ``reqd`` alone) and the server refuses only a save that opens
the gap. :class:`TheRule` and :class:`TheHook` hold both halves of that.

*The halves drift apart.* The browser reads a JavaScript string, the server a Python function. If
they disagree, the form asks for what the server lets through, or the server refuses what the form
let a person send. :class:`TheBrowserTwin` runs the fixture's own string under node against the same
cases as the Python rule.

*Frappe puts a new section in the wrong tab.* On Opportunity the Events Schedule is the last section
before the Budget tab, and v16's ``Meta.sort_fields`` walks a new Section Break past a Tab Break to
the next Section Break. :class:`TheFixtures` holds the four new fields in the ``field_order``
Property Setters, which places them exactly.

Bench-free: its own ``frappe`` stub, its own CI step.

Run: python -m unittest erpnext_enhancements.tests.test_event_site_fields -v
"""

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
EVENT_SITE_PY = APP / "crm_enhancements" / "event_site.py"
CUSTOM_FIELDS = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
SETTERS = json.loads((APP / "fixtures" / "property_setter.json").read_text(encoding="utf-8"))
HOOKS_PY = APP / "hooks.py"

#: frappe/core/doctype/doctype/doctype.py at v16.63.2: a depends_on that matches it is refused
#: as an assignment when the Custom Field is saved, which would abort the fixture sync.
DEPENDS_ON_PATTERN = re.compile(r'[\w\.:_]+\s*={1}\s*[\w\.@\'"]+')

STATE = {"flags": {}, "meta_fields": set()}

event_site = None


class Flags(dict):
	"""``frappe.flags`` / ``doc.flags``: a missing key reads as falsy."""

	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


class FakeDoc(dict):
	"""An Opportunity as the hook uses one."""

	doctype = "Opportunity"

	def __init__(self, values=None, new=True, before=None, **flags):
		super().__init__(values or {})
		self.flags = Flags(flags)
		self._new = new
		self._before = before

	def is_new(self):
		return self._new

	def get_doc_before_save(self):
		return self._before


class Thrown(Exception):
	pass


def _install_stub():
	fake = types.ModuleType("frappe")
	fake.flags = Flags()
	fake._ = lambda text: text
	fake.bold = lambda text: f"<b>{text}</b>"

	def throw(message, exc=None, title=None):
		raise Thrown(message, title)

	def get_meta(doctype):
		return types.SimpleNamespace(has_field=lambda fieldname: fieldname in STATE["meta_fields"])

	fake.throw = throw
	fake.get_meta = get_meta
	sys.modules["frappe"] = fake
	return fake


FRAPPE = None


def setUpModule():
	global event_site, FRAPPE
	FRAPPE = _install_stub()
	spec = importlib.util.spec_from_file_location("ee_event_site_under_test", EVENT_SITE_PY)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	event_site = module


def _streams(*names):
	return [{"value_stream": name} for name in names]


def _deal(*streams, **fields):
	values = {"custom_value_stream": _streams(*streams), "status": "Qualification"}
	values.update(fields)
	return values


WATER = "Hose bib behind the north stage"
POWER = "20A outlet on the loading dock; bring 100 ft of cord"

#: (label, deal) pairs that both halves must judge the same way: is the pair required?
REQUIRED_CASES = [
	("no stream", ({"custom_value_stream": [], "status": "Qualification"}, False)),
	("no stream field at all", ({"status": "Qualification"}, False)),
	("build only", (_deal("Build"), False)),
	("events", (_deal("Events"), True)),
	("events among others", (_deal("Design", "Events"), True)),
	("events, closed won without a project", (_deal("Events", status="Closed Won"), True)),
	("events, lost", (_deal("Events", status="Lost"), False)),
	("events, with a project", (_deal("Events", status="Closed Won", custom_created_project="PROJ-0001"), False)),
	("events, on hold", (_deal("Events", status="On Hold"), True)),
	("an empty row", ({"custom_value_stream": [{}], "status": "Open"}, False)),
]


class TheFixtures(unittest.TestCase):
	def field(self, doctype, fieldname):
		row = next((r for r in CUSTOM_FIELDS if r["dt"] == doctype and r["fieldname"] == fieldname), None)
		self.assertIsNotNone(row, f"{doctype}.{fieldname} is not in fixtures/custom_field.json")
		return row

	def order(self, doctype):
		row = next(r for r in SETTERS if r["doc_type"] == doctype and r["property"] == "field_order")
		return json.loads(row["value"])

	def test_both_doctypes_have_both_fields_as_small_text(self):
		for doctype in ("Opportunity", "Project"):
			for fieldname in event_site.FIELDS:
				with self.subTest(doctype=doctype, fieldname=fieldname):
					row = self.field(doctype, fieldname)
					self.assertEqual(row["fieldtype"], "Small Text")
					self.assertEqual(row["label"], event_site.LABELS[fieldname])
					self.assertFalse(row["hidden"])
					self.assertFalse(row["read_only"])

	def test_no_field_is_plainly_required(self):
		"""``reqd`` is enforced on every save, the system's included: Declare Lost, the
		Project-creation job's link back and every old event deal would fail."""
		for doctype in ("Opportunity", "Project"):
			for fieldname in event_site.FIELDS:
				with self.subTest(doctype=doctype, fieldname=fieldname):
					self.assertEqual(self.field(doctype, fieldname)["reqd"], 0)
		for fieldname in event_site.FIELDS:
			self.assertIsNone(self.field("Project", fieldname)["mandatory_depends_on"])

	def test_the_opportunity_conditions_are_the_modules(self):
		section = self.field("Opportunity", event_site.SECTION)
		self.assertEqual(section["fieldtype"], "Section Break")
		self.assertEqual(section["depends_on"], event_site.SHOWN_WHEN)
		for fieldname in event_site.FIELDS:
			with self.subTest(fieldname=fieldname):
				row = self.field("Opportunity", fieldname)
				# The field's own depends_on too: the guided page moves both into step 1, out of
				# the section whose condition would otherwise hide them.
				self.assertEqual(row["depends_on"], event_site.SHOWN_WHEN)
				self.assertEqual(row["mandatory_depends_on"], event_site.REQUIRED_WHEN)

	def test_the_project_section_shows_for_an_events_job(self):
		section = self.field("Project", event_site.SECTION)
		self.assertEqual(section["fieldtype"], "Section Break")
		self.assertEqual(section["depends_on"], event_site.PROJECT_SHOWN_WHEN)

	def test_no_condition_reads_as_an_assignment(self):
		for row in CUSTOM_FIELDS:
			if row["fieldname"] not in {event_site.SECTION, *event_site.FIELDS}:
				continue
			for key in ("depends_on", "mandatory_depends_on"):
				value = row.get(key)
				if value:
					with self.subTest(name=row["name"], key=key):
						self.assertIsNone(DEPENDS_ON_PATTERN.match(value))

	def test_they_sit_right_after_the_events_scope_in_its_tab(self):
		"""Placed by ``field_order``, not by a Section Break's ``insert_after``, which v16 walks past
		the Schedule Tab Break that follows the Events Scope."""
		expected = [event_site.SECTION, event_site.FIELDS[0], event_site.COLUMN, event_site.FIELDS[1]]
		for doctype in ("Opportunity", "Project"):
			with self.subTest(doctype=doctype):
				order = self.order(doctype)
				start = order.index(event_site.AFTER) + 1
				self.assertEqual(order[start : start + 4], expected)
				self.assertEqual(self.field(doctype, event_site.SECTION)["insert_after"], event_site.AFTER)
				self.assertEqual(self.field(doctype, event_site.COLUMN)["fieldtype"], "Column Break")
				# the last section of the Scope tab: the Schedule tab starts right after it
				self.assertEqual(order[order.index(event_site.FIELDS[1]) + 1], "custom_schedule")

	def test_the_section_is_on_the_scope_tab_after_the_events_scope(self):
		"""Moved from the Schedule tab at the operations review of 2026-12-17: where the crew fills up
		and plugs in is part of the scope sold, and the Scope tab is where the event is described."""
		for doctype in ("Opportunity", "Project"):
			with self.subTest(doctype=doctype):
				order = self.order(doctype)
				self.assertLess(order.index("custom_scope"), order.index("custom_rent_scope"))
				self.assertLess(order.index("custom_rent_scope"), order.index(event_site.SECTION))
				self.assertLess(order.index(event_site.SECTION), order.index("custom_schedule"))


class TheRule(unittest.TestCase):
	def test_required_cases(self):
		for label, (deal, expected) in REQUIRED_CASES:
			with self.subTest(label):
				self.assertEqual(event_site.required(deal), expected)

	def test_missing_lists_only_blank_fields(self):
		self.assertEqual(event_site.missing(_deal("Events")), list(event_site.FIELDS))
		self.assertEqual(
			event_site.missing(_deal("Events", custom_water_source=WATER)), ["custom_electricity_source"]
		)
		self.assertEqual(event_site.missing(_deal("Events", custom_water_source=WATER, custom_electricity_source=POWER)), [])
		self.assertEqual(event_site.missing(_deal("Events", custom_water_source="   ")), list(event_site.FIELDS))
		self.assertEqual(event_site.missing(_deal("Build")), [])

	def test_a_new_event_deal_needs_both(self):
		self.assertEqual(event_site.opened_gaps(_deal("Events"), None, True), list(event_site.FIELDS))
		full = _deal("Events", custom_water_source=WATER, custom_electricity_source=POWER)
		self.assertEqual(event_site.opened_gaps(full, None, True), [])
		self.assertEqual(event_site.opened_gaps(_deal("Service"), None, True), [], "the follow-up and service-call deals")

	def test_a_status_change_on_an_old_deal_that_lacks_them_goes_through(self):
		"""The six open or won-without-project event deals on prod (2026-12-14) had neither field.
		Their next status write (a board move, Declare Lost, the Project-creation job) must not fail."""
		before = _deal("Events", status="Needs Analysis")
		for status in ("Negotiation/Review", "Closed Won", "On Hold", "Lost"):
			with self.subTest(status=status):
				self.assertEqual(event_site.opened_gaps(_deal("Events", status=status), before, False), [])
		linked = _deal("Events", status="Closed Won", custom_created_project="PROJ-0001")
		self.assertEqual(event_site.opened_gaps(linked, _deal("Events", status="Closed Won"), False), [])

	def test_becoming_an_event_deal_needs_both(self):
		self.assertEqual(
			event_site.opened_gaps(_deal("Build", "Events"), _deal("Build"), False), list(event_site.FIELDS)
		)

	def test_clearing_a_value_is_refused_and_only_that_value(self):
		before = _deal("Events", custom_water_source=WATER)
		self.assertEqual(event_site.opened_gaps(_deal("Events"), before, False), ["custom_water_source"])

	def test_an_existing_record_with_nothing_to_compare_is_let_through(self):
		self.assertEqual(event_site.opened_gaps(_deal("Events"), None, False), [])

	def test_lost_and_converted_deals_are_never_refused(self):
		self.assertEqual(event_site.opened_gaps(_deal("Events", status="Lost"), None, True), [])
		self.assertEqual(
			event_site.opened_gaps(
				_deal("Events", status="Closed Won", custom_created_project="PROJ-0001"),
				_deal("Events", status="Closed Won", custom_water_source=WATER),
				False,
			),
			[],
		)


class TheHook(unittest.TestCase):
	def setUp(self):
		STATE["meta_fields"] = set(event_site.FIELDS)
		FRAPPE.flags = Flags()

	def test_refuses_a_new_event_deal_without_them_and_names_what_is_missing(self):
		with self.assertRaises(Thrown) as caught:
			event_site.require_on_save(FakeDoc(_deal("Events", custom_water_source=WATER)))
		message, title = caught.exception.args
		self.assertIn("Electricity Source", message)
		self.assertNotIn("Water Source", message)
		self.assertTrue(title)

	def test_lets_a_complete_new_event_deal_through(self):
		event_site.require_on_save(
			FakeDoc(_deal("Events", custom_water_source=WATER, custom_electricity_source=POWER))
		)

	def test_lets_an_old_deal_change_stage(self):
		before = _deal("Events", status="Needs Analysis")
		event_site.require_on_save(FakeDoc(_deal("Events", status="Lost"), new=False, before=before))
		event_site.require_on_save(FakeDoc(_deal("Events", status="Closed Won"), new=False, before=before))

	def test_system_code_and_bulk_contexts_are_exempt(self):
		for flag in ("ignore_permissions", "ignore_mandatory"):
			with self.subTest(flag=flag):
				event_site.require_on_save(FakeDoc(_deal("Events"), **{flag: True}))
		for flag in ("in_import", "in_migrate", "in_patch", "in_install", "in_setup_wizard"):
			with self.subTest(flag=flag):
				FRAPPE.flags = Flags({flag: True})
				event_site.require_on_save(FakeDoc(_deal("Events")))
		FRAPPE.flags = Flags()

	def test_a_restored_deal_comes_back_as_it_was(self):
		"""Deleted Document > Restore inserts the old deal, so it is new to the hook, and frappe sets
		flags.from_restore before that insert (v16.63.2). Refusing it would leave no way back."""
		event_site.require_on_save(FakeDoc(_deal("Events", status="Needs Analysis"), from_restore=True))
		source = EVENT_SITE_PY.read_text(encoding="utf-8")
		self.assertIn("flags.from_restore", source)

	def test_does_nothing_before_the_fields_exist(self):
		"""doc_events fire in ERPNext's test bootstrap, before fixtures sync."""
		STATE["meta_fields"] = set()
		event_site.require_on_save(FakeDoc(_deal("Events")))


RUNNER = r"""
const cases = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const out = {};
for (const [name, expression] of Object.entries(cases.expressions)) {
	const body = expression.startsWith("eval:") ? expression.slice(5) : expression;
	const test = new Function("doc", "return " + body + ";");
	out[name] = cases.docs.map((doc) => Boolean(test(doc)));
}
process.stdout.write(JSON.stringify(out));
"""


class TheBrowserTwin(unittest.TestCase):
	"""The fixture's own condition strings, run the way the Desk runs an ``eval:``."""

	@classmethod
	def setUpClass(cls):
		cls.node = shutil.which("node")
		if not cls.node:
			if os.environ.get("CI"):
				raise AssertionError("node is not on PATH in CI, so the browser half went unchecked")
			raise unittest.SkipTest("node is not on PATH")

	def run_js(self, expressions, docs):
		payload = json.dumps({"expressions": expressions, "docs": docs})
		result = subprocess.run(
			[self.node, "-e", RUNNER], input=payload, capture_output=True, text=True, encoding="utf-8"
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		return json.loads(result.stdout)

	def test_required_when_is_the_python_rule(self):
		docs = [deal for _label, (deal, _expected) in REQUIRED_CASES]
		out = self.run_js({"required": event_site.REQUIRED_WHEN, "shown": event_site.SHOWN_WHEN}, docs)
		for (label, (deal, expected)), required, shown in zip(REQUIRED_CASES, out["required"], out["shown"], strict=True):
			with self.subTest(label):
				self.assertEqual(required, event_site.required(deal))
				self.assertEqual(required, expected)
				self.assertEqual(shown, event_site.is_event(deal))

	def test_the_project_section_shows_for_events_by_stage_stream_or_value(self):
		docs = [
			{"project_type": "Events"},
			{"project_type": "Build", "custom_value_stream": _streams("Build", "Events")},
			{"project_type": "Build", "custom_water_source": WATER},
			{"project_type": "Build", "custom_value_stream": _streams("Build")},
			{"project_type": "Design"},
		]
		out = self.run_js({"project": event_site.PROJECT_SHOWN_WHEN}, docs)
		self.assertEqual(out["project"], [True, True, True, False, False])

	def test_the_brief_keeps_a_two_line_value_on_two_lines_and_escaped(self):
		"""project_brief.js ``slot`` draws every text row, these two included. Its own source runs
		here beside a stand-in for frappe.utils.escape_html that escapes as frappe's does."""
		source = (APP / "public" / "js" / "project_enhancements" / "project_brief.js").read_text(encoding="utf-8")
		match = re.search(r"^function slot\(value\) \{.*?^\}", source, re.S | re.M)
		self.assertIsNotNone(match, "project_brief.js has no top-level slot(value)")
		runner = (
			"const frappe = { utils: { escape_html: (s) => String(s).replace(/&/g, '&amp;')"
			".replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\"/g, '&quot;') } };\n"
			+ match.group(0)
			+ "\nconst values = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));\n"
			"process.stdout.write(JSON.stringify(values.map(slot)));\n"
		)
		values = ["Hose bib, north stage\r\n50 ft from the fountain", "<b>panel</b>\nbring 100 ft", "One line", ""]
		result = subprocess.run(
			[self.node, "-e", runner], input=json.dumps(values), capture_output=True, text=True, encoding="utf-8"
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(
			json.loads(result.stdout),
			[
				"Hose bib, north stage<br>50 ft from the fountain",
				"&lt;b&gt;panel&lt;/b&gt;<br>bring 100 ft",
				"One line",
				'<span class="sf-blank"></span>',
			],
		)


class TheWiring(unittest.TestCase):
	def test_the_hook_runs_on_opportunity_validate(self):
		tree = ast.parse(HOOKS_PY.read_text(encoding="utf-8"))
		doc_events = next(
			node.value
			for node in tree.body
			if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "doc_events" for t in node.targets)
		)
		events = ast.literal_eval(doc_events)
		validate = events["Opportunity"]["validate"]
		self.assertIn("erpnext_enhancements.crm_enhancements.event_site.require_on_save", validate)

	def test_the_project_copy_carries_both(self):
		spec = importlib.util.spec_from_file_location(
			"ee_project_copy_under_test", APP / "crm_enhancements" / "project_copy.py"
		)
		project_copy = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(project_copy)
		for fieldname in event_site.FIELDS:
			with self.subTest(fieldname=fieldname):
				self.assertEqual(project_copy.DIRECT[fieldname], fieldname)
				self.assertEqual(project_copy.INVENTORY[fieldname], (project_copy.COPIED, fieldname))

		class Project(dict):
			def set(self, key, value):
				self[key] = value

			def append(self, key, value):
				self.setdefault(key, []).append(value)
				return value

		project = Project()
		project_copy.copy_opportunity(_deal("Events", custom_water_source=WATER, custom_electricity_source=POWER), project)
		self.assertEqual(project["custom_water_source"], WATER)
		self.assertEqual(project["custom_electricity_source"], POWER)

	def test_the_guided_flow_asks_for_both_on_create_and_quick_add(self):
		source = (APP / "form_kit" / "config" / "opportunity.py").read_text(encoding="utf-8")
		tree = ast.parse(source)
		config = next(
			node.value
			for node in tree.body
			if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "CONFIG" for t in node.targets)
		)
		keys = [k.value for k in config.keys]
		create = config.values[keys.index("create")]
		quick = config.values[keys.index("quick")]

		def strings(node, key):
			inner = node.values[[k.value for k in node.keys].index(key)]
			return [e.value for e in inner.elts if isinstance(e, ast.Constant)]

		for fieldname in event_site.FIELDS:
			with self.subTest(fieldname=fieldname):
				self.assertIn(fieldname, strings(create, "fields"))
				self.assertIn(fieldname, strings(quick, "fields"))


if __name__ == "__main__":
	unittest.main()
