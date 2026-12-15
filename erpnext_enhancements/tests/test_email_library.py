# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free pytest suite for the personal email library (``email_library.py``, v1.923.0).

Pinned here:

* the starter templates survive the place they live. ``response`` is a Text Editor: frappe's
  save-time sanitizer and the Desk editor both rewrite it, and the editor writes ``<``, ``>``
  and ``&`` back as entities and two spaces as ``" &nbsp;"``, so any of those inside a Jinja tag
  breaks the template the first time someone edits it in the Desk;
* the public-repository rules: no price, no phone number, no address, no email address in the
  wording; plain markup only (no styles, tables or images, which Gmail's composer drops);
* every ``ee_*`` helper a template calls is defined in ``email_style`` and registered in
  ``hooks.py``, so a pick never raises an undefined-global error into an empty composer;
* every template renders, against a full sample record and against an empty one;
* the merge helpers: the greeting's search order and its fallbacks (unsaved, unreadable, missing,
  a raise), staff names, the sender's phone, and dates as a person writes them;
* the signature: its lines, the web address, the endpoints' HTTP methods, the own-record-only save,
  and the User form script's wiring;
* the seed patch: insert-only, skips a missing DocType, logs a failure and carries on;
* the personal 1-on-1 templates (v1.926.0): letter-like (greeting first, short paragraphs, the
  sender's own sign-off last, nothing a mailing has), the sign-off's modes and escaping, and their
  seed.

A plain pytest module with its own ``frappe`` stub, so CI runs it in a ``python -m pytest`` step of
its own (``python -m unittest`` cannot collect function tests). Names and records are invented.
"""

import ast
import datetime
import importlib
import re
import sys
import types
from pathlib import Path

import pytest
from jinja2 import nodes
from jinja2.sandbox import SandboxedEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))
APP = REPO_ROOT / "erpnext_enhancements"
HOOKS = (APP / "hooks.py").read_text(encoding="utf-8")
EMAIL_STYLE = (APP / "email_style.py").read_text(encoding="utf-8")
LIBRARY_PY = (APP / "email_library.py").read_text(encoding="utf-8")
USER_JS = (APP / "public" / "js" / "user_email_signature.js").read_text(encoding="utf-8")
PATCHES = (APP / "patches.txt").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------- frappe stub


class FakeDB:
	"""Rows keyed by (doctype, name); ``get_value`` takes a name or a dict of filters."""

	def __init__(self, rows=None):
		self.rows = rows or {}
		self.writes = []

	def _find(self, doctype, filters):
		if isinstance(filters, dict):
			for (dt, _name), row in self.rows.items():
				if dt == doctype and all(row.get(k) == v for k, v in filters.items()):
					return row
			return None
		return self.rows.get((doctype, filters))

	def exists(self, doctype, name=None):
		return (doctype, name) in self.rows

	def get_value(self, doctype, filters, fields=None, as_dict=False, **kwargs):
		row = self._find(doctype, filters)
		if row is None:
			return None
		if isinstance(fields, (list, tuple)):
			picked = {f: row.get(f) for f in fields}
			return picked if as_dict else tuple(picked.values())
		return row.get(fields)

	def set_value(self, doctype, name, field, value, **kwargs):
		self.writes.append((doctype, name, field, value))


class FakeMeta:
	def __init__(self, fields):
		self.fields = set(fields)

	def has_field(self, fieldname):
		return fieldname in self.fields


META = {
	"Opportunity": {"contact_person", "primary_contact", "party_name", "opportunity_from", "project"},
	"Quotation": {"contact_person", "party_name", "quotation_to"},
	"Project": {"customer", "primary_contact"},
	"Sapphire Maintenance Record": {"customer", "project"},
	"Sales Invoice": {"contact_person", "customer", "project"},
}


def install_frappe_stub(rows=None, user="sales@example.test", readable=True):
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe.whitelist = lambda *a, **k: lambda fn: fn
	frappe.db = FakeDB(rows)
	frappe.session = types.SimpleNamespace(user=user)
	frappe.has_permission = (lambda *a, **k: readable) if not callable(readable) else readable
	frappe.get_meta = lambda doctype: FakeMeta(META.get(doctype, ()))
	frappe.defaults = types.SimpleNamespace(get_global_default=lambda key: "Example Fountains")
	frappe.utils = types.SimpleNamespace(getdate=lambda *a: datetime.date(2027, 1, 15))
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.cleared = []
	frappe.clear_cache = lambda **k: frappe.cleared.append(k)
	frappe.logged = []
	frappe.log_error = lambda *a, **k: frappe.logged.append(k or a)
	frappe.get_traceback = lambda *a, **k: "traceback"

	def get_cached_value(doctype, name, field):
		row = frappe.db.rows.get((doctype, name)) or {}
		return row.get(field)

	frappe.get_cached_value = get_cached_value

	def throw(message, exc=Exception, title=None):
		raise exc(message)

	frappe.throw = throw
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = frappe.utils
	return frappe


@pytest.fixture()
def lib():
	def make(rows=None, **kwargs):
		frappe = install_frappe_stub(rows, **kwargs)
		sys.modules.pop("erpnext_enhancements.email_library", None)
		module = importlib.import_module("erpnext_enhancements.email_library")
		module.frappe = frappe
		return module

	return make


def _library():
	install_frappe_stub()
	sys.modules.pop("erpnext_enhancements.email_library", None)
	return importlib.import_module("erpnext_enhancements.email_library")


STARTERS = _library().STARTER_TEMPLATES
IDS = [t["name"] for t in STARTERS]
PERSONAL = _library().PERSONAL_TEMPLATES
PERSONAL_IDS = [t["name"] for t in PERSONAL]
LIBRARY = STARTERS + PERSONAL
LIBRARY_IDS = IDS + PERSONAL_IDS
JINJA_TAG = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.S)


# ------------------------------------------------------------------------------- the library's shape


def test_the_library_is_the_sixteen_starters():
	assert len(STARTERS) == 16, "the starter list changed size without this test"
	assert len(set(IDS)) == len(IDS), "two templates share a name; the second would never be seeded"
	assert len(PERSONAL) == 4 and not set(IDS) & set(PERSONAL_IDS)


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_names_lead_with_the_team_and_are_safe_in_a_desk_address(template):
	name = template["name"]
	assert re.match(r"^(Sales|PM|Service|Rent|Billing|Personal) - [A-Z]", name), name
	# The name is the record's address in the Desk; a quote, slash or hash in it breaks the route.
	assert not re.search(r"[\"'/#?%]", name), name
	assert len(name) <= 60


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_each_template_is_offered_where_it_fits(template):
	assert template["reference_doctype"] in {
		None,
		"Opportunity",
		"Quotation",
		"Project",
		"Sapphire Maintenance Record",
		"Sapphire Maintenance Contract",
		"Rental Booking",
		"Sales Invoice",
	}


# ------------------------------------------------------------------------------- surviving the Desk


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_no_jinja_tag_holds_a_character_the_text_editor_rewrites(template):
	"""``<``, ``>`` and ``&`` come back from the Desk editor as entities, which ends the template
	the first time anyone edits it. Quotes survive (the browser's serializer leaves them in text)."""
	for field in ("subject", "response"):
		for tag in JINJA_TAG.findall(template[field]):
			assert not re.search(r"[<>&]", tag[2:-2]), f"{template['name']} {field}: {tag}"


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_no_run_of_whitespace_the_text_editor_turns_into_nbsp(template):
	"""The Text Editor writes every pair of whitespace characters back as ``" &nbsp;"``
	(``text_editor.js`` get_input_value), so ``{{  name }}`` would become a syntax error."""
	assert not re.search(r"\s\s", template["response"]), template["name"]
	assert "\n" not in template["response"] and "\n" not in template["subject"]


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_plain_markup_only(template):
	"""Gmail's composer and the Desk's both keep paragraphs, lists, bold and line breaks, and drop
	layout. A ``<br>`` appears once, in a personal template, between the closing word and the
	sign-off (``email_library._personal``)."""
	tags = set(re.findall(r"</?([a-zA-Z0-9]+)", template["response"]))
	assert tags <= {"p", "ul", "li", "strong", "br"}, f"{template['name']}: {sorted(tags)}"
	assert template["response"].count("<br>") == (1 if template in PERSONAL else 0), template["name"]
	for banned in ("style=", "class=", "max-width", "<table", "<img", "<div"):
		assert banned not in template["response"], f"{template['name']} carries {banned}"
	assert not re.search(r"[<>]", template["subject"]), "a subject is text, not HTML"


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_free_text_from_the_record_is_escaped(template):
	"""frappe's Jinja environment does not autoescape and the body is HTML."""
	for field in (
		"visit_notes",
		"event_name",
		"site_contact_name",
		"power_source",
		"water_source",
		"custom_project_address",
		"custom_stripe_payment_link",
	):
		for tag in re.findall(r"\{\{[^}]*\b" + field + r"\b[^}]*\}\}", template["response"]):
			assert "|e" in tag.replace(" ", ""), f"{template['name']}: {tag} is not escaped"


@pytest.mark.parametrize("template", LIBRARY, ids=LIBRARY_IDS)
def test_the_public_repository_rules(template):
	"""No price, phone number, email address or street address: this repository is public and the
	wording is a starting point the sender fills in."""
	text = template["subject"] + " " + template["response"]
	assert not re.search(r"\$\s?\d", text), f"{template['name']} carries a price"
	assert not re.search(r"\d{3}[-. )]\d{3,4}", text), f"{template['name']} carries a phone number"
	assert "@" not in text, f"{template['name']} carries an email address"
	assert not re.search(r"\b\d{2,5} [A-Z][a-z]+ (St|Street|Ave|Avenue|Rd|Road|Dr|Drive)\b", text)


def _called_globals(source):
	return set(re.findall(r"\b(ee_\w+)\s*\(", source))


def test_every_helper_a_template_calls_exists_and_is_registered():
	called = set()
	for template in LIBRARY:
		called |= _called_globals(template["subject"]) | _called_globals(template["response"])
	assert {"ee_greeting_name", "ee_sender", "ee_date", "ee_project", "ee_sign_off"} <= called, (
		"the scan found nothing"
	)
	for name in sorted(called):
		assert f'"erpnext_enhancements.email_style.{name}"' in HOOKS, f"{name} is not registered in hooks.py"
		assert re.search(rf"^def {name}\(", EMAIL_STYLE, re.M), f"{name} is not defined in email_style.py"


def test_the_new_globals_are_registered_individually():
	for name in ("ee_greeting_name", "ee_sender", "ee_sender_phone", "ee_person", "ee_date", "ee_sign_off"):
		assert f'"erpnext_enhancements.email_style.{name}"' in HOOKS, name
	assert '"erpnext_enhancements.email_library"' not in HOOKS, "a module entry exports every function"


def test_ee_person_never_falls_back_to_the_sender():
	"""``ee_person(technician)`` on a visit with no technician must say nothing, not the name of
	whoever is writing: person_name(None) means the sender."""
	body = EMAIL_STYLE.split("def ee_person(", 1)[1].split("\ndef ", 1)[0]
	assert "if not person:" in body and 'return ""' in body


# ------------------------------------------------------------------------------- rendering


def _env(lib):
	env = SandboxedEnvironment(autoescape=False)
	env.globals.update(
		ee_greeting_name=lambda doctype, name: "Sam",
		ee_sender=lambda part="first": "Alex" if part == "first" else "Alex Example",
		ee_sender_phone=lambda: "",
		ee_person=lambda person, part="first": "Jordan Example" if person else "",
		ee_project=lambda project, number=None: (
			f"{number + ' · ' if number else ''}{project} · Sample Plaza Fountain"
		),
		ee_date=lambda value, with_time=False: lib.format_date(value, with_time=with_time),
	)
	return env


SAMPLE = {
	"doctype": "Project",
	"name": "PRJ-00001",
	"valid_till": "2027-03-03",
	"transaction_date": "2027-02-01",
	"expected_start_date": "2027-04-12",
	"custom_project_owner": "HR-EMP-00001",
	"custom_project_address": "the site <address> & gate",
	"percent_complete": 42.4,
	"project": "PRJ-00001",
	"scheduled_visit_date": "2027-03-03",
	"visit_date": "2027-03-03",
	"technician": "tech@example.test",
	"visit_notes": "Pump <strainer> cleaned & reset",
	"has_out_of_range_readings": 1,
	"startup_month": "April",
	"winterization_month": "October",
	"end_date": "2027-12-31",
	"auto_renew": 0,
	"event_name": "Spring Gala",
	"event_start_datetime": "2027-05-01 18:00:00",
	"hold_expires_on": "2027-03-20",
	"delivery_datetime": "2027-05-01 14:30:00",
	"site_contact_name": "the venue manager",
	"power_source": "Outlet by the stage",
	"water_source": "Hose bib, north wall",
	"due_date": "2027-01-10",
	"custom_stripe_payment_link": "https://pay.example.test/x?a=1&b=2",
}


@pytest.mark.parametrize("template", STARTERS, ids=IDS)
def test_every_template_renders_against_a_full_record(lib, template):
	env = _env(lib())
	subject = env.from_string(template["subject"]).render(SAMPLE)
	body = env.from_string(template["response"]).render(SAMPLE)
	assert body.startswith("<p>Hi Sam,</p>"), template["name"]
	assert body.endswith("<p>Thanks,</p><p>Alex</p>"), template["name"]
	for leftover in ("{{", "{%", "None", "Undefined"):
		assert leftover not in subject + body, f"{template['name']}: {leftover}"
	assert "<strainer>" not in body and "<address>" not in body, "free text reached the body unescaped"
	assert subject.strip() == subject and "  " not in subject


@pytest.mark.parametrize("template", STARTERS, ids=IDS)
def test_every_template_renders_against_an_empty_record(lib, template):
	"""The composer opened on a record that lacks most of these fields: nothing raises, nothing
	says None."""
	env = _env(lib())
	context = {"doctype": template["reference_doctype"] or "Contact", "name": "X-1"}
	subject = env.from_string(template["subject"]).render(context)
	body = env.from_string(template["response"]).render(context)
	assert subject and "None" not in subject + body
	assert " ," not in body and " ." not in body, f"{template['name']}: a dropped value left a gap"


# ------------------------------------------------------------------------------- personal templates

SIGNED = "Alex Example<br>Sales &amp; Design<br>801-555-0100"


def _personal_env(lib):
	env = _env(lib)
	env.globals["ee_sign_off"] = lambda: SIGNED
	return env


def _paragraphs(response):
	return re.findall(r"<(p|li)>(.*?)</(?:p|li)>", response)


@pytest.mark.parametrize("template", PERSONAL, ids=PERSONAL_IDS)
def test_a_personal_template_reads_as_a_letter(template):
	"""Greeting first, a closing word on its own line, the sender's own sign-off last; short
	paragraphs; nothing a mailing has (no bold heading, no link, no company sign-off)."""
	body = template["response"]
	assert body.startswith("<p>Hi {{ ee_greeting_name(doctype, name) }},</p>"), template["name"]
	assert body.endswith("<br>{{ ee_sign_off() }}</p>"), template["name"]
	closing = _paragraphs(body)[-1][1].split("<br>")[0]
	assert closing in ("Thanks,", "Talk soon,", "All the best,"), closing
	for banned in ("<strong>", "<a ", "http", "Team", "Sapphire Fountains", "ee_sender(", "unsubscribe"):
		assert banned not in body + template["subject"], f"{template['name']} carries {banned}"
	words = [len(JINJA_TAG.sub("x", text).split()) for _tag, text in _paragraphs(body)]
	assert max(words) <= 45, f"{template['name']}: a paragraph of {max(words)} words"
	assert sum(words) <= 130, f"{template['name']}: {sum(words)} words in all"
	assert len(template["subject"]) <= 40 and not template["subject"].isupper()


def test_the_personal_starters_are_the_four_asked_for():
	assert PERSONAL_IDS == [
		"Personal - After our visit or call",
		"Personal - Checking in on your quote",
		"Personal - Thank you",
		"Personal - Finding a time to visit",
	]
	by_name = {t["name"]: t["reference_doctype"] for t in PERSONAL}
	assert by_name["Personal - Checking in on your quote"] == "Quotation"
	assert by_name["Personal - Thank you"] == "Project"
	# Offered on a Contact or an Account in Gmail, and on any record in the Desk.
	assert by_name["Personal - After our visit or call"] is None
	assert by_name["Personal - Finding a time to visit"] is None


@pytest.mark.parametrize("template", PERSONAL, ids=PERSONAL_IDS)
def test_every_personal_template_renders_against_a_full_record(lib, template):
	env = _personal_env(lib())
	sample = dict(SAMPLE, project_name="Plaza <fountain> & pool")
	subject = env.from_string(template["subject"]).render(sample)
	body = env.from_string(template["response"]).render(sample)
	assert body.startswith("<p>Hi Sam,</p>") and body.endswith(f"<br>{SIGNED}</p>"), template["name"]
	for leftover in ("{{", "{%", "None", "Undefined"):
		assert leftover not in subject + body, f"{template['name']}: {leftover}"
	assert "<fountain>" not in body, "free text reached the body unescaped"


@pytest.mark.parametrize("template", PERSONAL, ids=PERSONAL_IDS)
def test_every_personal_template_renders_against_an_empty_record(lib, template):
	"""A blank field drops out without leaving a gap, and a missing signature leaves no stray line."""
	env = _personal_env(lib())
	env.globals["ee_sign_off"] = lambda: ""
	context = {"doctype": template["reference_doctype"] or "Contact", "name": "X-1"}
	subject = env.from_string(template["subject"]).render(context)
	body = env.from_string(template["response"]).render(context)
	assert subject and "None" not in subject + body and "{{" not in body
	assert " ," not in body and " ." not in body and "()" not in body.replace("ee_", ""), template["name"]
	# Administrator, or a user with no name: the closing word stands alone, with no empty paragraph
	# under it (a trailing <br> inside the paragraph draws nothing).
	assert "<p></p>" not in body and re.search(r"<p>[A-Z][a-z ]+,<br></p>$", body), template["name"]


def test_the_quote_and_thank_you_claim_nothing_the_record_may_not_bear_out():
	# Gmail offers draft Quotations (docstatus < 2) and Projects of any status, so neither template may
	# say the quote went out or the job is done.
	by_name = {t["name"]: (t["subject"] + " " + t["response"]).lower() for t in PERSONAL}
	quote = by_name["Personal - Checking in on your quote"]
	assert "i sent" not in quote and "we sent" not in quote
	thanks = by_name["Personal - Thank you"]
	for claim in ("finished", "complete", "is done", "wrapped up"):
		assert claim not in thanks, claim


def test_signs_off_tells_a_personal_template_from_the_rest(lib):
	module = lib()
	assert all(module.signs_off(t) for t in PERSONAL)
	assert not any(module.signs_off(t) for t in STARTERS)
	assert module.signs_off({"use_html": 1, "response_html": "<p>{{ ee_sign_off() }}</p>"})
	assert not module.signs_off({"response": "<p>ee_sign_off is a name, not a call</p>"})
	assert module.signs_off(None) is False and module.signs_off(object()) is False


def test_sign_off_in_full_is_the_senders_own_lines_escaped(lib):
	module = lib(ROWS)
	assert module.sign_off("full") == SIGNED
	# Only what is on record: no title, no phone, no blank line.
	assert lib(ROWS, user="tech@example.test").sign_off("full") == "Jordan Example"
	assert module.sign_off("name") == "Alex"


def test_sign_off_follows_the_add_on_then_the_desk(lib):
	module = lib(ROWS)
	assert module.sign_off_mode() == "full"
	# The Desk composer adds the person's ERPNext signature below the message: first name only.
	rows = dict(ROWS)
	rows[("User", "sales@example.test")] = dict(
		ROWS[("User", "sales@example.test")], email_signature="<p>sig</p>"
	)
	module = lib(rows)
	assert module.sign_off_mode() == "name" and module.sign_off() == "Alex"
	# What the Gmail add-on asked for wins, for the one render it is set for.
	module.frappe.flags = types.SimpleNamespace(ee_sign_off="full")
	assert module.sign_off() == SIGNED
	module.frappe.flags = types.SimpleNamespace(ee_sign_off="something else")
	assert module.sign_off_mode() == "name"


def test_sign_off_never_raises_and_never_names_a_company(lib):
	assert lib(ROWS, user="Administrator").sign_off() == ""
	assert lib(ROWS, user="Guest").sign_off("full") == ""
	module = lib(ROWS)

	def broken(*a, **k):
		raise RuntimeError("database gone")

	module.frappe.db.get_value = broken
	assert module.sign_off() == ""
	assert "Example Fountains" not in lib(ROWS).sign_off("full")


def test_the_templates_parse_as_frappe_validates_them():
	"""``Email Template.validate`` compiles subject and body; a syntax error refuses the seed."""
	env = SandboxedEnvironment()
	for template in STARTERS:
		for field in ("subject", "response"):
			ast_ = env.parse(template[field])
			assert isinstance(ast_, nodes.Template)


# ------------------------------------------------------------------------------- dates


@pytest.mark.parametrize(
	"value,with_time,expected",
	[
		("2027-03-03", False, "Wednesday, March 3"),
		("2028-03-03", False, "Friday, March 3, 2028"),
		(datetime.date(2027, 12, 31), False, "Friday, December 31"),
		("2027-05-01 14:30:00", True, "Saturday, May 1 at 2:30 PM"),
		("2027-05-01 09:05:00", True, "Saturday, May 1 at 9:05 AM"),
		("2027-05-01 00:00:00", True, "Saturday, May 1"),
		("2027-05-01 12:00:00.000000", True, "Saturday, May 1 at 12:00 PM"),
		(datetime.datetime(2027, 5, 1, 18, 0), False, "Saturday, May 1"),
		("", False, ""),
		(None, True, ""),
		("next spring", False, "next spring"),
	],
)
def test_format_date(lib, value, with_time, expected):
	assert lib().format_date(value, with_time=with_time, today=datetime.date(2027, 1, 15)) == expected


# ------------------------------------------------------------------------------- greeting and staff names


ROWS = {
	("Contact", "C-1"): {"first_name": " Sam "},
	("Contact", "C-2"): {"first_name": "Riley"},
	("Contact", "C-blank"): {"first_name": ""},
	("Lead", "L-1"): {"first_name": "", "lead_name": "Casey Example"},
	("Customer", "CUST-1"): {"customer_primary_contact": "C-2"},
	("Opportunity", "OPP-1"): {
		"contact_person": "C-1",
		"party_name": "CUST-1",
		"opportunity_from": "Customer",
	},
	("Opportunity", "OPP-2"): {"contact_person": None, "party_name": "L-1", "opportunity_from": "Lead"},
	("Opportunity", "OPP-3"): {
		"contact_person": "C-blank",
		"party_name": "CUST-1",
		"opportunity_from": "Customer",
	},
	("Quotation", "QTN-1"): {"contact_person": None, "party_name": "CUST-1", "quotation_to": "Customer"},
	("Project", "PRJ-1"): {"customer": "CUST-1", "primary_contact": None},
	("Sapphire Maintenance Record", "V-1"): {"customer": None, "project": "PRJ-1"},
	("Sales Invoice", "SINV-1"): {"contact_person": None, "customer": None, "project": None},
	("User", "sales@example.test"): {
		"first_name": "Alex",
		"full_name": "Alex Example",
		"user_type": "System User",
		"mobile_no": "",
		"phone": "",
		"email_signature": None,
	},
	("User", "tech@example.test"): {
		"first_name": "Jordan",
		"full_name": "Jordan Example",
		"user_type": "System User",
		"mobile_no": "",
		"phone": "",
	},
	("User", "portal@example.test"): {
		"first_name": "Pat",
		"full_name": "Pat Portal",
		"user_type": "Website User",
	},
	("Employee", "HR-EMP-1"): {
		"first_name": "Morgan",
		"employee_name": "Morgan Example",
		"user_id": "pm@example.test",
		"status": "Active",
		"cell_number": "",
		"designation": "Project Manager",
		"company": "Example Fountains",
	},
	("Employee", "HR-EMP-2"): {
		"first_name": "Alex",
		"employee_name": "Alex Example",
		"user_id": "sales@example.test",
		"status": "Active",
		"cell_number": "801-555-0100",
		"designation": "Sales & Design",
		"company": "Example Fountains",
	},
	("Company", "Example Fountains"): {"website": "www.example.test/"},
}


@pytest.mark.parametrize(
	"doctype,name,expected",
	[
		("Opportunity", "OPP-1", "Sam"),  # the deal's own contact first, trimmed
		("Opportunity", "OPP-2", "Casey"),  # a Lead party with no first name: the first word of its name
		("Opportunity", "OPP-3", "Riley"),  # a blank contact falls through to the customer's primary one
		("Quotation", "QTN-1", "Riley"),
		("Project", "PRJ-1", "Riley"),
		("Sapphire Maintenance Record", "V-1", "Riley"),  # through its project, one level deep
		("Contact", "C-2", "Riley"),
		("Sales Invoice", "SINV-1", "there"),  # nobody on it
		("Opportunity", "new-opportunity-1", "there"),  # unsaved
		("Opportunity", "", "there"),
		(None, "OPP-1", "there"),
	],
)
def test_greeting_name(lib, doctype, name, expected):
	assert lib(ROWS).greeting_name(doctype, name) == expected


def test_greeting_name_needs_read_permission(lib):
	assert lib(ROWS, readable=False).greeting_name("Opportunity", "OPP-1") == "there"


def test_greeting_name_never_raises(lib):
	module = lib(ROWS)

	def boom(*a, **k):
		raise RuntimeError("db gone")

	module.frappe.db.get_value = boom
	assert module.greeting_name("Opportunity", "OPP-1") == "there"


def test_person_name(lib):
	module = lib(ROWS)
	assert module.person_name() == "Alex"  # the signed-in person
	assert module.person_name(None, "full") == "Alex Example"
	assert module.person_name("tech@example.test", "full") == "Jordan Example"
	assert module.person_name("HR-EMP-1") == "Morgan"
	assert module.person_name("HR-EMP-1", "full") == "Morgan Example"
	assert module.person_name("nobody@example.test") == ""
	assert lib(ROWS, user="Administrator").person_name() == ""


def test_sender_phone_prefers_the_employee_cell(lib):
	assert lib(ROWS).sender_phone() == "801-555-0100"
	assert lib(ROWS, user="tech@example.test").sender_phone() == ""
	assert lib(ROWS, user="Guest").sender_phone() == ""


# ------------------------------------------------------------------------------- the signature


@pytest.mark.parametrize(
	"website,expected",
	[
		("www.example.test/", ("https://www.example.test/", "example.test")),
		("https://example.test", ("https://example.test", "example.test")),
		("http://shop.example.test/x", ("http://shop.example.test/x", "shop.example.test/x")),
		("javascript:alert(1)", ("", "")),
		("ftp://example.test", ("", "")),
		("", ("", "")),
		(None, ("", "")),
	],
)
def test_website_link(lib, website, expected):
	assert lib().website_link(website) == expected


def test_signature_details_and_lines(lib):
	module = lib(ROWS)
	details = module.signature_details("sales@example.test")
	assert details == {
		"name": "Alex Example",
		"title": "Sales & Design",
		"mobile": "801-555-0100",
		"office": "",
		"company": "Example Fountains",
		"website": "www.example.test/",
	}
	assert module.signature_lines(details) == [
		"Alex Example",
		"Sales & Design · Example Fountains",
		"Mobile 801-555-0100",
		"example.test",
	]
	assert module.signature_lines({}) == []


def test_typed_values_override_and_are_capped(lib):
	module = lib(ROWS)
	out = module._with_typed(
		{"name": "A", "office": "1"}, name="  B  ", title=None, office="", mobile="x" * 500
	)
	assert out == {"name": "B", "office": "", "mobile": "x" * 80}


def _decorators(source):
	tree = ast.parse(source)
	found = {}
	for node in tree.body:
		if isinstance(node, ast.FunctionDef):
			for dec in node.decorator_list:
				if isinstance(dec, ast.Call) and getattr(dec.func, "attr", "") == "whitelist":
					methods = [kw for kw in dec.keywords if kw.arg == "methods"]
					found[node.name] = ast.literal_eval(methods[0].value) if methods else None
	return found


def test_endpoints_declare_their_methods():
	assert _decorators(LIBRARY_PY) == {
		"my_signature": ["GET"],
		"draw_signature": ["POST"],
		"use_signature_in_erpnext": ["POST"],
	}


def test_saving_writes_only_the_callers_own_signature(lib):
	module = lib(ROWS)
	module.signature_html = lambda details: f"<div>{details['name']}</div>"
	out = module.use_signature_in_erpnext(name="Alex E.", mobile="")
	assert module.frappe.db.writes == [
		("User", "sales@example.test", "email_signature", "<div>Alex E.</div>")
	]
	assert out == {"html": "<div>Alex E.</div>"}
	assert module.frappe.cleared == [{"user": "sales@example.test"}]
	params = ast.parse(LIBRARY_PY)
	fn = next(
		n for n in params.body if isinstance(n, ast.FunctionDef) and n.name == "use_signature_in_erpnext"
	)
	assert "user" not in [a.arg for a in fn.args.args], "the save must not take a user to write to"
	assert "html" not in [a.arg for a in fn.args.args], "the HTML is drawn on the server, never accepted"


@pytest.mark.parametrize("user", ["Guest", "portal@example.test"])
def test_only_staff_accounts_have_a_signature(lib, user):
	module = lib(ROWS, user=user)
	module.signature_html = lambda details: "<div>x</div>"
	for call in (module.my_signature, module.draw_signature, module.use_signature_in_erpnext):
		with pytest.raises(module.frappe.PermissionError):
			call()
	assert module.frappe.db.writes == []


def test_the_user_form_script_is_wired_and_self_contained():
	assert '"User": "public/js/user_email_signature.js"' in HOOKS
	code = re.sub(r"/\*.*?\*/", "", USER_JS, flags=re.S)
	code = "\n".join(line for line in code.splitlines() if not line.strip().startswith("//")).strip()
	assert code.startswith("(function () {") and code.endswith("})();"), (
		"doctype_js concatenates every app's User script: keep everything inside the IIFE"
	)
	for name in ("my_signature", "draw_signature", "use_signature_in_erpnext"):
		assert f'METHOD + "{name}"' in USER_JS, name
		assert f"def {name}(" in LIBRARY_PY, name
	assert 'METHOD + "my_signature", {}, "GET"' in USER_JS, "my_signature is GET-only"
	assert "frappe.session.user" in USER_JS, "the button is for the person's own record"


# ------------------------------------------------------------------------------- the seed patch


class FakeTemplate:
	def __init__(self, data, log, fail):
		self.data, self.log, self.fail = data, log, fail

	def insert(self, ignore_permissions=False, set_name=None):
		if set_name in self.fail:
			raise ValueError("refused")
		self.log.append((set_name, self.data))


def _patch(rows, fail=()):
	frappe = install_frappe_stub(rows)
	created = []
	frappe.get_doc = lambda data: FakeTemplate(data, created, set(fail))
	sys.modules.pop("erpnext_enhancements.patches.seed_starter_email_templates", None)
	sys.modules.pop("erpnext_enhancements.email_library", None)
	patch = importlib.import_module("erpnext_enhancements.patches.seed_starter_email_templates")
	patch.frappe = frappe
	return patch, frappe, created


def _doctypes(*names):
	return {("DocType", n): {} for n in names}


ALL_DOCTYPES = _doctypes(
	"Email Template",
	"Opportunity",
	"Quotation",
	"Project",
	"Sapphire Maintenance Record",
	"Sapphire Maintenance Contract",
	"Rental Booking",
	"Sales Invoice",
)


def test_seed_creates_every_template_as_plain_text(capsys):
	patch, _frappe, created = _patch(dict(ALL_DOCTYPES))
	patch.execute()
	assert [name for name, _ in created] == IDS
	for _name, data in created:
		assert data["doctype"] == "Email Template" and data["use_html"] == 0
		assert data["response"] and data["subject"]
	assert "created 16" in capsys.readouterr().out


def test_seed_never_overwrites_and_skips_a_missing_doctype():
	rows = dict(ALL_DOCTYPES)
	rows[("Email Template", "Sales - Your quote")] = {"response": "their own words"}
	del rows[("DocType", "Rental Booking")]
	patch, _frappe, created = _patch(rows)
	patch.execute()
	names = [name for name, _ in created]
	assert "Sales - Your quote" not in names
	assert not [n for n in names if n.startswith("Rent - ")]
	assert len(names) == 16 - 1 - 2


def test_seed_logs_a_failure_and_carries_on():
	patch, frappe, created = _patch(dict(ALL_DOCTYPES), fail={"PM - Progress update"})
	patch.execute()
	assert len(created) == 15
	assert len(frappe.logged) == 1


def test_seed_does_nothing_without_the_doctype():
	patch, _frappe, created = _patch({})
	patch.execute()
	assert created == []


def test_seed_is_registered_in_patches_txt():
	assert "\nerpnext_enhancements.patches.seed_starter_email_templates\n" in PATCHES


def test_the_personal_seed_creates_only_what_is_missing(capsys):
	rows = dict(ALL_DOCTYPES)
	rows[("Email Template", "Personal - Thank you")] = {"response": "their own words"}
	install_frappe_stub(rows)
	created = []
	sys.modules["frappe"].get_doc = lambda data: FakeTemplate(data, created, set())
	sys.modules.pop("erpnext_enhancements.patches.seed_personal_email_templates", None)
	sys.modules.pop("erpnext_enhancements.email_library", None)
	importlib.import_module("erpnext_enhancements.patches.seed_personal_email_templates").execute()
	assert [name for name, _ in created] == [n for n in PERSONAL_IDS if n != "Personal - Thank you"]
	assert all(data["use_html"] == 0 for _, data in created)
	assert "seed_personal_email_templates: created 3, already there 1" in capsys.readouterr().out
	# After the starter seed, never in place of it.
	assert PATCHES.index("seed_starter_email_templates\n") < PATCHES.index("seed_personal_email_templates\n")
