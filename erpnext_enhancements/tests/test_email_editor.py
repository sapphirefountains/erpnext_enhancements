"""Bench-free pytest suite for the email editor (v1.933.0): ``email_markup.py``, ``api/email_editor.py``
and the ``email-editor`` Desk page.

The editor is for the person who maintains the email templates, who is not expected to read HTML. What
it must never do is change a template behind their back, so most of this file is about that:

* **the round trip.** Every starter and personal template in ``email_library.py`` goes into the editor's
  markup and comes back byte for byte: through a real browser (``tests/data/
  email_editor_browser_round_trip.json`` holds what Chromium's contenteditable wrote back for each, in
  the page's own sandboxed frame) and through a stand-in written the way a browser writes HTML, which
  also covers templates added after the browser run;
* **the refusals.** A placeholder where the browser would move it (between table rows, inside a tag's
  name or attribute list, inside a style block) opens the template read-only; a chip that lost its code,
  a damaged code, words typed with ``{{``, and a placeholder the editor did not offer (a chip pasted from
  another page) are never saved;
* **what is saved.** The record's own save, as the person, after a permission check that reveals
  nothing; refused when the template changed since it opened or a campaign is going out; rolled back if
  the save itself changed a placeholder; ``javascript:`` links and pictures written into the email
  refused. Preview saves nothing and sends nothing;
* **pictures.** Uploaded pictures are public (an email client fetches them signed out), so they are
  re-encoded: the photo's location, comment and XMP are dropped, it is turned upright and shrunk to
  1600 pixels; a personal template takes none;
* **the wiring.** The page, its roles and icon, the form buttons, the CI step and the node harness
  (``scripts/test_email_editor.mjs``) for the page's own helpers.

A plain pytest module with its own ``frappe`` stub, so CI runs it in a ``python -m pytest`` step of its
own (``python -m unittest`` cannot collect function tests). Needs ``jinja2`` and ``Pillow``; the
sanitizer check also uses ``nh3``. Names and addresses are invented.
"""

import ast
import base64
import html
import importlib
import importlib.util
import io
import json
import re
import shutil
import struct
import subprocess
import sys
import types
from html.parser import HTMLParser
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))
APP = REPO_ROOT / "erpnext_enhancements"
DATA = APP / "tests" / "data"
PAGE = APP / "marketing" / "page" / "email_editor"
LINK_JS = APP / "public" / "js" / "email_editor_link.js"
HARNESS = REPO_ROOT / "scripts" / "test_email_editor.mjs"
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"

USER = "editor@example.com"
OPENED = "2026-12-15 10:00:00.000000"
SAVED = "2026-12-15 10:05:00.000000"


# ------------------------------------------------------------------------------- frappe stub


class _Dict(dict):
	def __getattr__(self, key):
		return self.get(key)


class ValidationError(Exception):
	pass


class PermissionError_(Exception):
	pass


class DoesNotExistError(ValidationError):
	pass


class FakeMeta:
	def __init__(self, fields, state):
		self.fields = [_Dict(f) for f in fields]
		self.state = state

	def get_field(self, fieldname):
		return next((f for f in self.fields if f.fieldname == fieldname), None)

	def has_field(self, fieldname):
		return self.get_field(fieldname) is not None

	def get_permlevel_access(self, ptype="read"):
		return list(self.state.levels)


class FakeDoc:
	"""Enough of a Document: values, its permissions from the state, and a save that is recorded."""

	def __init__(self, state, doctype, name, **values):
		self.__dict__.update(state=state, doctype=doctype, name=name, modified=OPENED, values=dict(values))

	def __getattr__(self, key):
		return self.values.get(key)

	def __setattr__(self, key, value):
		if key in ("modified", "doctype", "name"):
			self.__dict__[key] = value
		else:
			self.values[key] = value

	@property
	def meta(self):
		return FakeMeta(self.state.meta.get(self.doctype, []), self.state)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def set(self, key, value):
		self.values[key] = value

	def update(self, values):
		self.values.update(values)

	def has_permission(self, ptype="read"):
		return ptype in self.state.doc_perms

	def check_permission(self, ptype="read"):
		self.state.calls.append(("check_permission", ptype))
		if ptype not in self.state.doc_perms:
			raise PermissionError_(ptype)

	def save(self):
		self.state.calls.append(("save", self.doctype, dict(self.values)))
		if self.state.on_save:
			self.state.on_save(self)
		self.modified = SAVED


class FakeFile:
	def __init__(self, state, values):
		self.state = state
		self.values = values

	def insert(self):
		self.state.calls.append(("insert", dict(self.values)))
		self.file_url = "/files/" + self.values["file_name"]
		return self


TEMPLATE_FIELDS = [
	{"fieldname": "subject", "fieldtype": "Data"},
	{"fieldname": "use_html", "fieldtype": "Check"},
	{"fieldname": "response", "fieldtype": "Text Editor"},
	{"fieldname": "response_html", "fieldtype": "Code"},
	{"fieldname": "reference_doctype", "fieldtype": "Link"},
]
NEWSLETTER_FIELDS = [
	{"fieldname": "subject", "fieldtype": "Small Text"},
	{"fieldname": "content_type", "fieldtype": "Select"},
	{"fieldname": "message", "fieldtype": "Text Editor"},
	{"fieldname": "message_md", "fieldtype": "Markdown Editor"},
	{"fieldname": "message_html", "fieldtype": "HTML Editor"},
	{"fieldname": "custom_campaign_status", "fieldtype": "Select"},
]
QUOTATION_FIELDS = [
	{"fieldname": "valid_till", "fieldtype": "Date", "label": "Valid Till"},
	{"fieldname": "customer_name", "fieldtype": "Data", "label": "Customer Name"},
	{"fieldname": "grand_total", "fieldtype": "Currency", "label": "Grand Total"},
	{"fieldname": "margin_note", "fieldtype": "Data", "label": "Margin Note", "permlevel": 1},
	{"fieldname": "hidden_code", "fieldtype": "Data", "label": "Hidden Code", "hidden": 1},
]


def install_frappe_stub(state):
	from jinja2 import Environment

	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda value: html.escape(str(value or ""))
	frappe.utils = utils
	frappe._ = lambda message=None, *a, **k: message
	frappe.whitelist = lambda *a, **k: lambda fn: fn
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError_
	frappe.DoesNotExistError = DoesNotExistError

	def throw(message, exc=ValidationError, title=None):
		raise exc(message)

	def has_permission(doctype, ptype="read", *a, **k):
		state.calls.append(("has_permission", doctype, ptype))
		return (doctype, ptype) in state.doctype_perms

	def exists(doctype, name=None, *a, **k):
		state.calls.append(("exists", doctype, name))
		return name in state.docs

	def get_doc(*args, **kwargs):
		if isinstance(args[0], dict):
			return FakeFile(state, args[0])
		state.calls.append(("get_doc", args[0], args[1]))
		return state.docs[args[1]]

	frappe.throw = throw
	frappe.has_permission = has_permission
	frappe.get_doc = get_doc
	frappe.get_meta = lambda doctype: FakeMeta(state.meta.get(doctype, []), state)
	frappe.get_jenv = lambda: Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
	frappe.render_template = lambda source, context=None, is_path=False: '<div class="drawn"></div>'
	frappe.get_list = lambda *a, **k: []
	frappe.generate_hash = lambda length=10, *a, **k: "0123456789abcdef"[:length]
	frappe.request = types.SimpleNamespace(files={})
	frappe.session = types.SimpleNamespace(user=USER)
	frappe.db = types.SimpleNamespace(
		exists=exists,
		rollback=lambda: state.calls.append(("rollback",)),
		get_value=lambda *a, **k: USER,
	)
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	return frappe


def _real_campaign_rules():
	"""The campaign rules module itself (standard library only), loaded under a name of its own so the
	stand-in below can lend its file-name rule without replacing the stand-in."""
	spec = importlib.util.spec_from_file_location(
		"_real_campaign_rules", APP / "marketing" / "email_campaigns" / "rules.py"
	)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def fake_campaign_modules(state):
	real = _real_campaign_rules()
	rules = types.ModuleType("erpnext_enhancements.marketing.email_campaigns.rules")
	rules.looks_like_a_file_name = real.looks_like_a_file_name
	rules.FILE_NAME_PROBLEM = real.FILE_NAME_PROBLEM
	# Whether a campaign has started sending, and so has fixed content, is the real rule too (v1.932.0:
	# Paused, and Approved again to resume, count as started).
	rules.APPROVED = real.APPROVED
	rules.status_of = real.status_of
	rules.started = real.started
	rules.pillar_key = lambda pillar: (pillar or "").lower() or None
	rules.ad_notice = lambda notice, consent: notice or "You are getting this because you work with us."
	rules.normalize_email = lambda email: (email or "").strip().lower()
	rules.consent_of = lambda records: "Subscribed" if records else None
	sending = types.ModuleType("erpnext_enhancements.marketing.email_campaigns.sending")
	sending.settings = lambda: {"advertisement_notice": ""}

	def render_for(doc, email, person, consent_value, values, row=None):
		state.calls.append(("render_for", doc.get("message"), email))
		return doc.get("subject"), "<shell>" + (doc.get("message") or "") + "</shell>"

	sending.render_for = render_for
	consent = types.ModuleType("erpnext_enhancements.marketing.email_campaigns.consent")
	consent.people = lambda emails: {e: {"first_name": "Pat"} for e in emails}
	consent.records_for = lambda emails: {e: [] for e in emails}
	return {"rules": rules, "sending": sending, "consent": consent}


def fake_letter_modules(state):
	capture = types.ModuleType("erpnext_enhancements.crm_enhancements.email_capture")

	class CaptureRefused(Exception):
		def __init__(self, message):
			super().__init__(message)
			self.message = message

	capture.CaptureRefused = CaptureRefused
	addon = types.ModuleType("erpnext_enhancements.crm_enhancements.addon_templates")
	addon.OPEN_DOCTYPES = ("Contact", "Customer")

	def render_record(doc, user, doctype=None, name=None, sign_off=None):
		state.calls.append(("render_record", doc.get("response"), doctype, name, sign_off))
		if name == "MISSING":
			raise CaptureRefused("You cannot read that record.")
		return {"ok": True, "subject": doc.get("subject"), "html": "<p>rendered</p>", "text": "rendered"}

	addon.render_record = render_record
	return {"email_capture": capture, "addon_templates": addon}


@pytest.fixture()
def env(monkeypatch):
	state = types.SimpleNamespace(
		calls=[],
		docs={},
		doctype_perms={
			("Email Template", "read"),
			("Email Template", "write"),
			("Newsletter", "read"),
			("Newsletter", "write"),
			("Quotation", "read"),
		},
		doc_perms={"read", "write"},
		levels=[0],
		on_save=None,
		meta={
			"Email Template": TEMPLATE_FIELDS,
			"Newsletter": NEWSLETTER_FIELDS,
			"Quotation": QUOTATION_FIELDS,
		},
	)
	frappe = install_frappe_stub(state)
	monkeypatch.delitem(sys.modules, "erpnext_enhancements.api.email_editor", raising=False)
	campaigns = importlib.import_module("erpnext_enhancements.marketing.email_campaigns")
	for name, module in fake_campaign_modules(state).items():
		monkeypatch.setitem(sys.modules, module.__name__, module)
		monkeypatch.setattr(campaigns, name, module, raising=False)
	crm = importlib.import_module("erpnext_enhancements.crm_enhancements")
	for name, module in fake_letter_modules(state).items():
		monkeypatch.setitem(sys.modules, module.__name__, module)
		monkeypatch.setattr(crm, name, module, raising=False)
	api = importlib.import_module("erpnext_enhancements.api.email_editor")
	monkeypatch.setattr(
		api, "email_style", types.SimpleNamespace(wrap=lambda body, **k: f'<div class="shell">{body}</div>')
	)
	return types.SimpleNamespace(frappe=frappe, api=api, state=state, markup=api.markup)


@pytest.fixture()
def markup():
	return importlib.import_module("erpnext_enhancements.email_markup")


def library():
	"""Every template body ``email_library.py`` seeds, as ``(name, source)``."""
	if "frappe" not in sys.modules:
		install_frappe_stub(types.SimpleNamespace(calls=[], docs={}, doctype_perms=set(), meta={}))
	lib = importlib.import_module("erpnext_enhancements.email_library")
	return [(t["name"], t["response"]) for t in lib.STARTER_TEMPLATES + lib.PERSONAL_TEMPLATES]


def template(env, name="Sales - Your quote", source="<p>Hi {{ first_name }},</p><p>Thanks,</p>", **values):
	values.setdefault("subject", "Your quote")
	values.setdefault("response", source)
	doc = FakeDoc(env.state, "Email Template", name, **values)
	env.state.docs[name] = doc
	return doc


def campaign(env, name="Spring 2027", source='<p>Hi {{ first_name or "there" }},</p>', **values):
	values.setdefault("subject", "Spring is here")
	values.setdefault("content_type", "Rich Text")
	values.setdefault("message", source)
	values.setdefault("custom_campaign_status", "Draft")
	doc = FakeDoc(env.state, "Newsletter", name, **values)
	env.state.docs[name] = doc
	return doc


def design_of(markup, source):
	return markup.to_design(source)["html"]


def chip(markup, construct):
	"""A chip as the page would hold one."""
	return markup.to_design(construct)["html"]


# ------------------------------------------------------------------------------- a browser, roughly


class BrowserLike(HTMLParser):
	"""``innerHTML`` as Chromium writes it: names in lower case, every attribute in double quotes with
	``&``, ``"``, ``<``, ``>`` and no-break spaces as entities, text with ``&``, ``<``, ``>`` and no-break
	spaces as entities, void elements without an end tag, comments as they were."""

	VOID = {
		"area",
		"base",
		"br",
		"col",
		"embed",
		"hr",
		"img",
		"input",
		"link",
		"meta",
		"source",
		"track",
		"wbr",
	}

	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.out = []

	@staticmethod
	def _attr(value):
		return (
			(value or "")
			.replace("&", "&amp;")
			.replace('"', "&quot;")
			.replace("\xa0", "&nbsp;")
			.replace("<", "&lt;")
			.replace(">", "&gt;")
		)

	def handle_starttag(self, tag, attrs):
		self.out.append("<" + tag + "".join(f' {k}="{self._attr(v)}"' for k, v in attrs) + ">")

	def handle_startendtag(self, tag, attrs):
		self.handle_starttag(tag, attrs)
		if tag not in self.VOID:
			self.out.append(f"</{tag}>")

	def handle_endtag(self, tag):
		if tag not in self.VOID:
			self.out.append(f"</{tag}>")

	def handle_data(self, data):
		self.out.append(
			data.replace("&", "&amp;").replace("\xa0", "&nbsp;").replace("<", "&lt;").replace(">", "&gt;")
		)

	def handle_comment(self, data):
		self.out.append(f"<!--{data}-->")


def browser(markup_html):
	parser = BrowserLike()
	parser.feed(markup_html)
	parser.close()
	return "".join(parser.out)


SYNTHETIC = [
	'<h2>Spring is here</h2>\n<p>Hi {{ first_name or "there" }},</p>\n'
	'<p><img src="/files/hero.jpg" alt="A fountain" width="600"></p>\n'
	'{{ ee_button("https://example.com/book?a=1&b=2", "BOOK A VISIT") }}\n'
	'<p>Questions? <a href="mailto:hello@example.com">Write to us</a> &amp; we reply.</p>\n'
	"<!--[if mso]><p>{{ x }}</p><![endif]-->",
	'<p><a href="{{ url }}" title=\'{{ "a > b" }}\'>{{ label }}</a> and <img src="{{ ee_email_logo_url() }}" alt=""></p>',
	"{% if project_name %}\n<p>About {{ project_name|e }}.</p>\n{% else %}\n<p>About your fountain.</p>\n{% endif %}",
	'<p>{{ "}}" }} {{- y -}} {% raw %}{{ z }}{% endraw %} {# note #} &nbsp; two  spaces</p><p>x<br>y</p>',
	"<ul>{% for row in items %}<li>{{ row.item_name }}</li>{% endfor %}</ul>",
]


# ------------------------------------------------------------------------------- the round trip


def test_every_library_template_opens_in_the_editor(markup):
	templates = library()
	assert len(templates) >= 20
	for name, source in templates:
		design = markup.to_design(source)
		assert design["chips"] == len(markup.constructs(source)), name
		assert "{{" not in re.sub(r"<span[^>]*>.*?</span>", "", design["html"]), name


def test_what_a_real_browser_wrote_back_turns_into_the_template_again(markup):
	recorded = json.loads((DATA / "email_editor_browser_round_trip.json").read_text(encoding="utf-8"))
	names = {name for name, _source in library()}
	cases = recorded["cases"]
	assert len(cases) >= 25
	assert names <= {case["name"] for case in cases}, "a library template has no browser run"
	for case in cases:
		returned = markup.to_source(case["browser"])
		if case["name"] in names:
			assert returned == case["source"], case["name"]
		else:
			assert markup.same_meaning(case["source"], returned) == (True, None), case["name"]


def test_the_library_survives_a_browser_byte_for_byte(markup):
	for name, source in library():
		assert markup.to_source(browser(design_of(markup, source))) == source, name


@pytest.mark.parametrize("source", SYNTHETIC)
def test_hard_cases_survive_a_browser(markup, source):
	returned = markup.to_source(browser(design_of(markup, source)))
	assert markup.construct_texts(returned) == markup.construct_texts(source)
	assert markup.same_meaning(source, returned) == (True, None)


def test_an_attribute_placeholder_keeps_the_quote_marks_it_needs(markup):
	source = '<p><a href="{{ url }}" title=\'{{ "a > b" }}\'>x</a></p>'
	assert markup.to_source(browser(design_of(markup, source))) == source
	with pytest.raises(markup.MarkupRefused) as refused:
		markup.to_design("<p><a title={{'a'~\"b\"}}>x</a></p>")
	assert refused.value.code == "quotes"


def test_edits_come_back_as_the_desk_writes_them(markup):
	source = "<p>Hello {{ first_name }}</p>"
	edited = browser(design_of(markup, source)).replace("Hello", "<b>Good</b> <i>day</i>")
	assert markup.to_source(edited) == "<p><strong>Good</strong> <em>day</em> {{ first_name }}</p>"
	kept = '<p><span class="eedit-selected note">x</span></p>'
	assert markup.to_source(kept) == '<p><span class="note">x</span></p>'


@pytest.mark.parametrize(
	"source, code",
	[
		("<table>{% for r in rows %}<tr><td>{{ r.a }}</td></tr>{% endfor %}</table>", "table"),
		("<p {{ attrs }}>x</p>", "tag"),
		("<{{ tag }}>x</{{ tag }}>", "tag"),
		("<style>p { color: {{ colour }} }</style>", "rawtext"),
		("<p>{{ first_name </p>", "unclosed"),
	],
)
def test_a_placeholder_the_browser_would_move_opens_read_only(markup, source, code):
	with pytest.raises(markup.MarkupRefused) as refused:
		markup.to_design(source)
	assert refused.value.code == code
	assert refused.value.message


def test_a_chip_that_lost_its_code_is_never_saved_as_its_label(markup):
	html_ = browser(design_of(markup, "<p>Hi {{ first_name }}</p>"))
	stripped = re.sub(r' data-ee="[^"]*"', "", html_)
	with pytest.raises(markup.MarkupRefused) as refused:
		markup.to_source(stripped)
	assert refused.value.code == "leftover"
	damaged = re.sub(r'data-ee="[^"]*"', 'data-ee="!!not base64!!"', html_)
	with pytest.raises(markup.MarkupRefused):
		markup.to_source(damaged)
	with pytest.raises(markup.MarkupRefused):
		markup.to_source("<p>\x00</p>")


def test_words_typed_with_braces_are_not_saved_as_code(markup):
	for typed in ("<p>Use {{ frappe.session.user }}</p>", "<p>{% if x %}</p>", "<p>{# hidden #}</p>"):
		with pytest.raises(markup.MarkupRefused) as refused:
			markup.to_source(typed)
		assert refused.value.code == "braces"
	# A brace on its own is words, and a conditional comment carried from the template is the template's.
	assert markup.to_source("<p>{ x } and }}</p>") == "<p>{ x } and }}</p>"
	assert markup.to_source("<!--[if mso]>{{ x }}<![endif]-->") == "<!--[if mso]>{{ x }}<![endif]-->"


def test_same_meaning_names_what_would_change(markup):
	assert markup.same_meaning("<p>a <b>b</b></p>", "<p>a  <strong>b</strong></p>") == (True, None)
	ok, why = markup.same_meaning("<p>{{ a }}</p>", "<p>{{ b }}</p>")
	assert not ok and "placeholder" in why
	ok, why = markup.same_meaning("<table><tr><td>a</td></tr></table>", "<p>a</p>")
	assert not ok and "layout" in why


def test_added_lists_only_new_placeholders(markup):
	assert markup.added("<p>{{ a }}</p>", "<p>{{ a }} {{ b }} {{ b }}</p>") == ["{{ b }}"]
	assert markup.added("<p>{{ a }}</p>", "<p></p>") == []


# ------------------------------------------------------------------------------- labels and new chips


@pytest.mark.parametrize(
	"construct, label",
	[
		("{% if project_name %}", "If Project name ▸"),
		("{% elif x > 1 %}", "Or if x > 1 ▸"),
		("{% else %}", "Otherwise ▸"),
		("{% endif %}", "◂ End of if"),
		("{% for row in items %}", "For each of Items ▸"),
		("{% endfor %}", "◂ End of for each"),
		("{{ ee_sender() }}", "Your first name"),
		("{{ ee_greeting_name(doctype, name) }}", "Their first name"),
		("{{ ee_date(valid_till) }}", "Date: Valid till"),
		('{{ ee_button("https://example.com", "BOOK") }}', "Button: BOOK"),
		("{# a note #}", "Note"),
		("{% raw %}{{ x }}{% endraw %}", "Code"),
	],
)
def test_chips_say_what_they_are_in_words(markup, construct, label):
	assert markup.describe(construct)["label"] == label


def test_a_button_made_in_the_editor_reads_back_as_written(markup):
	from jinja2 import Environment

	env = Environment()
	env.globals["ee_button"] = lambda *args: json.dumps(args)
	url, label = "https://example.com/book?a=1&b=<2>", 'Book "now" & save'
	construct = markup.button_source(url, label)
	assert not re.search(r"[<>&]", construct), "a sanitized field would rewrite it"
	assert json.loads(env.from_string(construct).render()) == [url, label]
	assert markup.describe(construct)["button"] == {"url": url, "label": label, "tone": "primary"}
	assert markup.button_source("example.com", "  Book   a visit ") == (
		'{{ ee_button("https://example.com", "Book a visit") }}'
	)
	assert '"quiet"' in markup.button_source("https://example.com", "More", "quiet")


@pytest.mark.parametrize(
	"url, label, tone",
	[
		("https://example.com", "", "primary"),
		("https://example.com", "x" * 61, "primary"),
		("javascript:alert(1)", "Click", "primary"),
		("https://example.com", "Click", "bad tone"),
	],
)
def test_a_button_is_refused_without_words_a_web_link_or_a_known_style(markup, url, label, tone):
	with pytest.raises(markup.MarkupRefused):
		markup.button_source(url, label, tone)


def test_a_field_prints_nothing_when_it_is_empty(markup):
	assert markup.field_source("customer_name", "Data") == '{{ customer_name or "" }}'
	assert markup.field_source("valid_till", "Date") == "{{ ee_date(valid_till) }}"
	for bad in ("", "Customer Name", "x;y", "__class__.x", "a" * 141):
		with pytest.raises(markup.MarkupRefused):
			markup.field_source(bad)


def test_links_follow_the_vectors_the_page_shares(markup):
	vectors = json.loads((DATA / "email_editor_links.json").read_text(encoding="utf-8"))
	for typed, expected in vectors["cases"]:
		assert markup.clean_link(typed) == expected, typed


# ------------------------------------------------------------------------------- what may be saved


def test_pictures_in_the_email_itself_and_code_links_are_refused(markup):
	assert markup.problems('<p><img src="data:image/png;base64,AAAA"></p>', False)
	assert markup.problems('<p><img src="blob:https://x/1"></p>', False)
	for href in (
		"javascript:alert(1)",
		" JavaScript:x",
		"java&#x09;script:x",
		"vbscript:x",
		"data:text/html,x",
	):
		assert markup.problems(f'<a href="{href}">x</a>', False), href
	assert markup.problems('<a href="https://example.com">x</a> <a href="{{ url }}">y</a>', False) == []


def test_a_sanitized_field_refuses_placeholders_its_cleaner_would_rewrite(markup):
	source = '<p>{% if a > 1 %}x{% endif %} {{ "a & b" }}</p>'
	assert len(markup.problems(source, True)) == 2  # the if and the string; the endif is plain
	assert markup.problems(source, False) == []
	assert markup.problems(markup.button_source("https://example.com/?a=1&b=2", "<Go>"), True) == []


def test_the_desk_sanitizer_keeps_what_the_editor_writes(markup):
	nh3 = pytest.importorskip("nh3")
	button = markup.button_source("https://example.com/?a=1&b=2", 'Book "now" <today> & save')
	source = (
		f'<p>Hi {{{{ first_name or "there" }}}},</p>{button}'
		'<p><a href="{{ url }}">x</a> <img src="/files/email-picture-0123456789.jpg" alt="A fountain" '
		'width="600" style="display:block;width:100%;max-width:600px;height:auto;border:0"></p>'
	)
	cleaned = nh3.clean(
		source,
		tags={"p", "a", "img", "strong", "em", "span", "br", "h2", "h3", "ul", "ol", "li", "div"},
		attributes={"*": {"href", "src", "alt", "width", "style", "title", "class"}},
		generic_attribute_prefixes={"data-"},
		strip_comments=False,
	)
	assert markup.construct_texts(cleaned) == markup.construct_texts(source)


# ------------------------------------------------------------------------------- the API: opening


def test_the_record_is_checked_in_an_order_that_reveals_nothing(env):
	api, state = env.api, env.state
	with pytest.raises(ValidationError):
		api.load("User", "someone")
	assert state.calls == []
	state.doctype_perms.discard(("Email Template", "read"))
	with pytest.raises(PermissionError_):
		api.load("Email Template", "Sales - Your quote")
	assert [c[0] for c in state.calls] == ["has_permission"]
	state.doctype_perms.add(("Email Template", "read"))
	state.calls.clear()
	with pytest.raises(DoesNotExistError):
		api.load("Email Template", "Nobody")
	assert [c[0] for c in state.calls] == ["has_permission", "exists"]
	template(env)
	state.doc_perms = set()
	state.calls.clear()
	with pytest.raises(PermissionError_):
		api.load("Email Template", "Sales - Your quote")
	assert [c[0] for c in state.calls] == ["has_permission", "exists", "get_doc", "check_permission"]


def test_a_personal_template_opens_as_a_letter(env):
	template(env, reference_doctype="Quotation")
	out = env.api.load("Email Template", "Sales - Your quote")
	assert (out["layout"], out["field"], out["sanitized"]) == ("letter", "response", True)
	assert out["frame"] == env.api.LETTER_FRAME and env.api.SLOT in out["frame"]
	assert out["design"]["chips"] == 1 and out["locked"] is None and out["problem"] is None
	assert out["pictures"] is False
	assert out["record_doctypes"] == ["Quotation"]
	assert [p["source"] for p in out["placeholders"]] == [s for _l, s in env.markup.LETTER_PLACEHOLDERS]
	assert [f["fieldname"] for f in out["fields"]] == ["customer_name", "valid_till"]


def test_an_html_template_edits_its_code_field(env):
	template(env, use_html=1, response_html="<p>{{ a }}</p>")
	out = env.api.load("Email Template", "Sales - Your quote")
	assert (out["field"], out["sanitized"]) == ("response_html", False)


def test_a_campaign_opens_inside_its_shell(env):
	campaign(env)
	out = env.api.load("Newsletter", "Spring 2027")
	assert (out["layout"], out["field"], out["pictures"], out["column"]) == ("campaign", "message", True, 776)
	assert out["frame"] == f'<div class="shell">{env.api.SLOT}</div>'
	assert out["fields"] == [] and out["record_doctypes"] == []
	campaign(env, content_type="HTML", message_html="<p>x</p>")
	assert env.api.load("Newsletter", "Spring 2027")["field"] == "message_html"
	campaign(env, content_type="Markdown")
	with pytest.raises(ValidationError):
		env.api.load("Newsletter", "Spring 2027")


def test_a_template_opens_read_only_without_write_or_once_a_campaign_is_going_out(env):
	template(env)
	env.state.doc_perms = {"read"}
	assert env.api.load("Email Template", "Sales - Your quote")["locked"]
	env.state.doc_perms = {"read", "write"}
	for status in ("Sending", "Paused", "Sent", "Stopped"):
		campaign(env, custom_campaign_status=status)
		assert status.lower() in env.api.load("Newsletter", "Spring 2027")["locked"]
	# Approved again after a pause, waiting for Resume sending: some people already have it (v1.932.0).
	campaign(env, custom_campaign_status="Approved", email_sent=1)
	out = env.api.load("Newsletter", "Spring 2027")
	assert "started sending" in out["locked"] and out["notes"] == []
	campaign(env, custom_campaign_status="Approved")
	out = env.api.load("Newsletter", "Spring 2027")
	assert out["locked"] is None and "approval" in out["notes"][0]


def test_a_template_the_editor_cannot_carry_says_why_instead_of_failing(env):
	template(env, source="<table>{% for r in rows %}<tr><td>{{ r }}</td></tr>{% endfor %}</table>")
	out = env.api.load("Email Template", "Sales - Your quote")
	assert out["design"] is None and "table" in out["problem"]
	template(env, source="<p>{% if x %}never closed</p>")
	out = env.api.load("Email Template", "Sales - Your quote")
	assert out["design"] is None and "line 1" in out["problem"]


def test_check_says_whether_the_browser_kept_the_template(env):
	doc = template(env)
	good = browser(design_of(env.markup, doc.response))
	assert env.api.check("Email Template", doc.name, good) == {"ok": True, "why": None}
	assert env.api.check("Email Template", doc.name, good.replace("Thanks", "Bye"))["ok"] is False
	assert env.api.check("Email Template", doc.name, "<p>\x00</p>")["ok"] is False


def test_fields_offered_are_the_ones_the_person_may_read(env):
	doc = template(env, reference_doctype="Quotation")
	assert [f["fieldname"] for f in env.api._fields(doc)] == ["customer_name", "valid_till"]
	env.state.levels = [0, 1]
	assert "margin_note" in [f["fieldname"] for f in env.api._fields(doc)]
	env.state.doctype_perms.discard(("Quotation", "read"))
	assert env.api._fields(doc) == []


# ------------------------------------------------------------------------------- the API: new chips


def test_only_the_editors_own_offers_become_chips(env):
	api = env.api
	doc = template(env, reference_doctype="Quotation")
	made = api.make_chip("Email Template", doc.name, "placeholder", source="{{ ee_sender() }}")
	assert made["source"] == "{{ ee_sender() }}" and "data-ee" in made["html"]
	made = api.make_chip("Email Template", doc.name, "field", fieldname="valid_till")
	assert made["source"] == "{{ ee_date(valid_till) }}"
	for kwargs in (
		{"kind": "placeholder", "source": "{{ frappe.session.user }}"},
		{"kind": "field", "fieldname": "margin_note"},
		{"kind": "field", "fieldname": "grand_total"},
		{"kind": "button", "url": "https://example.com", "label": "Book"},
		{"kind": "other"},
	):
		with pytest.raises(ValidationError):
			api.make_chip("Email Template", doc.name, **kwargs)
	campaign(env)
	made = api.make_chip("Newsletter", "Spring 2027", "button", url="example.com", label="Book a visit")
	assert made["source"] == '{{ ee_button("https://example.com", "Book a visit") }}'
	assert made["previews"] == {"1": '<div class="drawn"></div>'}
	with pytest.raises(ValidationError):
		api.make_chip("Newsletter", "Spring 2027", "button", url="javascript:x", label="Book")
	with pytest.raises(ValidationError):
		api.make_chip("Newsletter", "Spring 2027", "field", fieldname="valid_till")


# ------------------------------------------------------------------------------- the API: saving


def edited(env, doc, field="response", old="Thanks,", new="Thank you,"):
	return browser(design_of(env.markup, doc.get(field))).replace(old, new)


def test_saving_is_the_records_own_save(env):
	doc = template(env)
	out = env.api.save("Email Template", doc.name, edited(env, doc), "  Your   quote  ", OPENED)
	saves = [c for c in env.state.calls if c[0] == "save"]
	assert len(saves) == 1
	assert saves[0][2]["response"] == "<p>Hi {{ first_name }},</p><p>Thank you,</p>"
	assert saves[0][2]["subject"] == "Your quote"
	assert out["modified"] == SAVED and out["design"]["chips"] == 1
	assert ("rollback",) not in env.state.calls


def test_a_save_is_refused_when_someone_saved_since_it_opened(env):
	doc = template(env)
	with pytest.raises(ValidationError) as refused:
		env.api.save("Email Template", doc.name, edited(env, doc), None, "2026-12-15 09:00:00.000000")
	assert "after you opened it" in str(refused.value)
	assert not [c for c in env.state.calls if c[0] == "save"]


def test_a_save_is_refused_without_write_or_while_a_campaign_is_going_out(env):
	doc = template(env)
	env.state.doctype_perms.discard(("Email Template", "write"))
	with pytest.raises(PermissionError_):
		env.api.save("Email Template", doc.name, edited(env, doc), None, OPENED)
	for values in ({"custom_campaign_status": "Sending"}, {"custom_campaign_status": "Paused"}):
		doc = campaign(env, **values)
		with pytest.raises(ValidationError):
			env.api.save(
				"Newsletter", doc.name, edited(env, doc, "message", "<p>Hi", "<p>Hello"), None, OPENED
			)
	assert not [c for c in env.state.calls if c[0] == "save"]


def test_a_save_that_changed_a_placeholder_is_rolled_back(env):
	doc = template(env)

	def cleaner(saved):
		saved.values["response"] = saved.values["response"].replace("{{ first_name }}", "{{ first_name}}")

	env.state.on_save = cleaner
	with pytest.raises(ValidationError) as refused:
		env.api.save("Email Template", doc.name, edited(env, doc), None, OPENED)
	assert "nothing was saved" in str(refused.value)
	assert ("rollback",) in env.state.calls


@pytest.mark.parametrize(
	"change",
	[
		lambda html_: html_.replace("Thanks,", '<a href="javascript:alert(1)">Thanks</a>'),
		lambda html_: html_.replace("Thanks,", '<img src="data:image/png;base64,AAAA">'),
		lambda html_: html_.replace("Thanks,", "{{ frappe.session.user }}"),
		lambda html_: html_.replace("<p>Thanks,</p>", "<p>{% if x %}</p>"),
		lambda html_: re.sub(r' data-ee="[^"]*"', "", html_),
	],
)
def test_a_broken_or_unsafe_edit_is_never_saved(env, change):
	doc = template(env)
	with pytest.raises(ValidationError):
		env.api.save(
			"Email Template", doc.name, change(browser(design_of(env.markup, doc.response))), None, OPENED
		)
	assert not [c for c in env.state.calls if c[0] == "save"]


def test_placeholders_that_no_longer_fit_together_are_not_saved(env):
	doc = template(env, source="<p>{% if valid_till %}Good until {{ ee_date(valid_till) }}.{% endif %}</p>")
	html_ = browser(design_of(env.markup, doc.response))
	endif = re.search(r'<span class="eedit-chip"[^>]*data-ee="eyUgZW5kaWYgJX0="[^>]*>[^<]*</span>', html_)
	with pytest.raises(ValidationError) as refused:
		env.api.save("Email Template", doc.name, html_.replace(endif.group(0), ""), None, OPENED)
	assert "End of" in str(refused.value)
	assert not [c for c in env.state.calls if c[0] == "save"]


def test_a_placeholder_the_editor_did_not_make_is_refused(env):
	doc = template(env, reference_doctype="Quotation")
	planted = chip(env.markup, '{{ frappe.db.sql("select 1") }}')
	html_ = edited(env, doc, new="Thanks, " + planted)
	with pytest.raises(ValidationError) as refused:
		env.api.save("Email Template", doc.name, html_, None, OPENED)
	assert "did not make" in str(refused.value)
	with pytest.raises(ValidationError):
		env.api.preview("Email Template", doc.name, html_, None, "Quotation", "QTN-0001")
	assert not [c for c in env.state.calls if c[0] in ("save", "render_record")]


def test_the_editors_own_placeholders_are_saved(env):
	doc = template(env, reference_doctype="Quotation")
	offered = [
		chip(env.markup, "{{ ee_sign_off() }}"),
		chip(env.markup, "{{ ee_date(valid_till) }}"),
		chip(env.markup, '{{ customer_name or "" }}'),
	]
	env.api.save(
		"Email Template", doc.name, edited(env, doc, new="Thanks, " + " ".join(offered)), None, OPENED
	)
	doc = campaign(env)
	button = chip(env.markup, env.markup.button_source("https://example.com/?a=1&b=2", "Book <now>"))
	env.api.save(
		"Newsletter", doc.name, edited(env, doc, "message", "<p>Hi", "<p>" + button + " Hi"), None, OPENED
	)
	assert len([c for c in env.state.calls if c[0] == "save"]) == 2


def test_a_sanitized_field_refuses_a_placeholder_its_cleaner_would_rewrite(env):
	doc = template(env, source="<p>{{ a }}</p>")
	doc.values["response"] = '<p>{{ "x > y" }}</p>'
	with pytest.raises(ValidationError) as refused:
		env.api.save("Email Template", doc.name, browser(design_of(env.markup, doc.response)), None, OPENED)
	assert "rewrites" in str(refused.value)
	doc.values.update(use_html=1, response_html='<p>{{ "x > y" }}</p>')
	env.api.save("Email Template", doc.name, browser(design_of(env.markup, doc.response_html)), None, OPENED)


def test_the_subject_is_checked_too(env):
	doc = template(env)
	for subject in ("   ", "{% if x %}Quote", "Quote {{ unknown_name }}", "Quote {{ open"):
		with pytest.raises(ValidationError):
			env.api.save("Email Template", doc.name, edited(env, doc), subject, OPENED)
	assert not [c for c in env.state.calls if c[0] == "save"]
	# A placeholder the editor offers may be added, as in the body.
	env.api.save("Email Template", doc.name, edited(env, doc), "Quote for {{ ee_sender() }}", OPENED)
	saves = [c for c in env.state.calls if c[0] == "save"]
	assert saves[-1][2]["subject"] == "Quote for {{ ee_sender() }}"


def test_a_subject_or_body_that_looks_like_a_file_name_is_refused(env):
	# frappe 16.63.2 reads one line ending in .txt, .html and the like as the name of a file, whatever
	# is_path says (guess_is_path), so such text would never be sent as written.
	doc = template(env, reference_doctype="Quotation")
	for subject in ("Your quote.txt", "Prices.html", "notes.md"):
		with pytest.raises(ValidationError, match="looks like a file name"):
			env.api.save("Email Template", doc.name, edited(env, doc), subject, OPENED)
		with pytest.raises(ValidationError, match="looks like a file name"):
			env.api.preview("Email Template", doc.name, edited(env, doc), subject, "Quotation", "QTN-0001")
	plain = template(env, name="Plain", source="See the menu")
	body = edited(env, plain, old="See the menu", new="See the menu.txt")
	assert env.markup.to_source(body) == "See the menu.txt"
	with pytest.raises(ValidationError, match="looks like a file name"):
		env.api.save("Email Template", plain.name, body, None, OPENED)
	# Previewed with no subject posted, the stored one is rendered, so it is held to the same rule.
	stored = template(env, name="Stored", reference_doctype="Quotation", subject="Your quote.txt")
	with pytest.raises(ValidationError, match="looks like a file name"):
		env.api.preview("Email Template", stored.name, edited(env, stored), None, "Quotation", "QTN-0001")
	assert not [c for c in env.state.calls if c[0] in ("save", "render_record", "render_for")]
	env.api.save("Email Template", doc.name, edited(env, doc), "Your quote.txt is attached", OPENED)
	assert [c for c in env.state.calls if c[0] == "save"][-1][2]["subject"] == "Your quote.txt is attached"


def test_spacing_inside_a_stored_placeholder_is_kept(env):
	# Spaces are tidied between placeholders, never inside one: tidied, a stored placeholder would read
	# as a new one the editor did not offer, and an unchanged subject would be refused.
	stored = "Quote  for {{  first_name }}"
	doc = template(env, reference_doctype="Quotation", subject=stored)
	out = env.api.preview("Email Template", doc.name, edited(env, doc), stored, "Quotation", "QTN-0001")
	assert out["subject"] == "Quote for {{  first_name }}"
	env.api.save("Email Template", doc.name, edited(env, doc), " New  quote\nfor {{  first_name }} ", OPENED)
	assert [c for c in env.state.calls if c[0] == "save"][-1][2][
		"subject"
	] == "New quote for {{  first_name }}"


def test_a_save_with_nothing_changed_writes_nothing(env):
	doc = template(env)
	body = browser(design_of(env.markup, doc.get("response")))
	out = env.api.save("Email Template", doc.name, body, "  Your   quote ", OPENED)
	assert not [c for c in env.state.calls if c[0] == "save"], "no save, no new version, no hooks"
	assert out["modified"] == OPENED and out["subject"] == "Your quote" and out["design"]["chips"] == 1


# ------------------------------------------------------------------------------- the API: preview


def test_preview_renders_the_unsaved_letter_and_saves_nothing(env):
	doc = template(env, reference_doctype="Quotation")
	out = env.api.preview(
		"Email Template", doc.name, edited(env, doc), "New subject", "Quotation", "QTN-0001", "full"
	)
	assert out["html"] == env.api.LETTER_FRAME.replace(env.api.SLOT, "<p>rendered</p>")
	assert out["subject"] == "New subject" and out["as"] == "QTN-0001"
	rendered = [c for c in env.state.calls if c[0] == "render_record"]
	assert rendered == [
		("render_record", "<p>Hi {{ first_name }},</p><p>Thank you,</p>", "Quotation", "QTN-0001", "full")
	]
	assert not [c for c in env.state.calls if c[0] in ("save", "insert")]
	with pytest.raises(ValidationError):
		env.api.preview("Email Template", doc.name, edited(env, doc), None, "Quotation", "MISSING")


def test_preview_renders_a_campaign_as_a_test_send_would(env):
	doc = campaign(env)
	html_ = edited(env, doc, "message", "<p>Hi", "<p>Hello")
	out = env.api.preview("Newsletter", doc.name, html_, None)
	assert out["as"] == USER and out["html"].startswith("<shell><p>Hello")
	assert next(c for c in env.state.calls if c[0] == "render_for")[2] == USER
	assert not [c for c in env.state.calls if c[0] in ("save", "insert")]


def _reader_only(env):
	env.state.doctype_perms -= {("Email Template", "write"), ("Newsletter", "write")}
	env.state.doc_perms = {"read"}


def test_preview_checks_the_subject_the_same_way_as_the_body(env):
	# Preview needs only read, and the subject is rendered as a template: a reader may not bring a
	# placeholder of their own into it, on either path.
	_reader_only(env)
	letter = template(env, reference_doctype="Quotation")
	news = campaign(env)
	for doc, field in ((letter, "response"), (news, "message")):
		body = browser(design_of(env.markup, doc.get(field)))
		for subject in ("Quote {{ unknown_name }}", "Quote {% if x %}yes{% endif %}", "Quote {{ open"):
			with pytest.raises(ValidationError):
				env.api.preview(doc.doctype, doc.name, body, subject, "Quotation", "QTN-0001")
	assert not [c for c in env.state.calls if c[0] in ("render_record", "render_for")]


def test_preview_shows_a_subject_whose_placeholders_are_stored_or_offered(env):
	_reader_only(env)
	stored = "Your quote {{ unknown_name }}"
	letter = template(env, reference_doctype="Quotation", subject=stored)
	body = browser(design_of(env.markup, letter.get("response")))
	out = env.api.preview("Email Template", letter.name, body, stored, "Quotation", "QTN-1")
	assert out["subject"] == stored
	out = env.api.preview(
		"Email Template", letter.name, body, "Hi {{ ee_greeting_name(doctype, name) }}", "Quotation", "QTN-1"
	)
	assert out["subject"] == "Hi {{ ee_greeting_name(doctype, name) }}"
	news = campaign(env)
	out = env.api.preview(
		"Newsletter",
		news.name,
		browser(design_of(env.markup, news.get("message"))),
		'For {{ first_name or "there" }}',
	)
	assert out["subject"] == 'For {{ first_name or "there" }}'


# ------------------------------------------------------------------------------- pictures


def jpeg_with_metadata(size=(2000, 1000)):
	from PIL import Image

	picture = Image.new("RGB", size, (10, 120, 200))
	exif = Image.Exif()
	exif[0x0112] = 6  # shown turned a quarter clockwise
	exif[0x8825] = {1: "N", 2: (40.0, 45.0, 0.0), 3: "W", 4: (111.0, 53.0, 0.0)}
	xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description GPSLatitude="40,45N"/></rdf:RDF></x:xmpmeta>'
	out = io.BytesIO()
	picture.save(out, "JPEG", exif=exif.tobytes(), comment=b"camera note", xmp=xmp)
	return out.getvalue()


def test_a_photo_loses_its_location_and_is_turned_upright(env):
	from PIL import Image

	raw = jpeg_with_metadata()
	assert b"GPSLatitude" in raw and b"camera note" in raw
	data, extension, width, height = env.api.prepare_picture(raw)
	assert (extension, width, height) == ("jpg", 1000, 2000)
	for trace in (b"GPSLatitude", b"camera note", b"Exif\x00\x00"):
		assert trace not in data, trace
	assert not Image.open(io.BytesIO(data)).getexif()


def test_a_wide_picture_is_shrunk_to_the_widest_an_email_needs(env):
	from PIL import Image

	out = io.BytesIO()
	Image.new("RGB", (3200, 1600), (200, 10, 10)).save(out, "JPEG")
	_data, _ext, width, height = env.api.prepare_picture(out.getvalue())
	assert (width, height) == (1600, 800)


def test_a_png_keeps_its_transparency_and_nothing_else(env):
	from PIL import Image, PngImagePlugin

	text = PngImagePlugin.PngInfo()
	text.add_text("Location", "a private place")
	out = io.BytesIO()
	exif = Image.Exif()
	exif[0x010F] = "Camera maker"
	Image.new("RGBA", (300, 200), (0, 0, 0, 0)).save(out, "PNG", pnginfo=text, exif=exif.tobytes())
	data, extension, _w, _h = env.api.prepare_picture(out.getvalue())
	assert extension == "png" and b"a private place" not in data and b"eXIf" not in data
	assert Image.open(io.BytesIO(data)).mode == "RGBA"
	palette = Image.new("P", (40, 40), 0)
	out = io.BytesIO()
	palette.save(out, "PNG", transparency=0)
	data, _ext, _w, _h = env.api.prepare_picture(out.getvalue())
	assert Image.open(io.BytesIO(data)).info.get("transparency") is not None


def animated_gif_with_extras():
	"""Two frames, looping, with a comment, an XMP application block and bytes after the end."""
	from PIL import Image

	# Two different frames: Pillow merges frames that look the same.
	frames = [Image.new("RGB", (20, 20), (200, 0, 0)), Image.new("RGB", (20, 20), (0, 0, 200))]
	out = io.BytesIO()
	frames[0].save(
		out,
		"GIF",
		save_all=True,
		append_images=frames[1:],
		duration=[120, 240],
		loop=0,
		comment=b"camera note",
	)
	raw = out.getvalue()
	xmp = b"<x:xmpmeta>GPSLatitude 40,45N</x:xmpmeta>"
	block = b"!\xff\x0bXMP DataXMP" + bytes([len(xmp)]) + xmp + b"\x00"
	at = raw.index(b"!\xfe")  # Pillow writes the comment block in the header
	return raw[:at] + block + raw[at:] + b"trailing bytes"


def test_a_gif_is_written_again_with_only_what_plays_it(env):
	from PIL import Image, ImageSequence

	raw = animated_gif_with_extras()
	for trace in (b"camera note", b"GPSLatitude", b"trailing bytes"):
		assert trace in raw, trace
	data, extension, width, height = env.api.prepare_picture(raw)
	assert (extension, width, height) == ("gif", 20, 20)
	for trace in (b"camera note", b"GPSLatitude", b"XMP Data", b"trailing bytes"):
		assert trace not in data, trace
	again = Image.open(io.BytesIO(data))
	assert again.format == "GIF" and again.n_frames == 2 and again.info.get("loop") == 0
	assert [f.info.get("duration") for f in ImageSequence.Iterator(again)] == [120, 240]


def test_a_gif_too_heavy_or_too_long_is_refused(env, monkeypatch):
	raw = animated_gif_with_extras()
	monkeypatch.setattr(env.api, "MAX_GIF", 10)
	with pytest.raises(ValidationError, match="over 3 MB"):
		env.api.prepare_picture(raw)
	monkeypatch.setattr(env.api, "MAX_GIF", 3 * 1024 * 1024)
	monkeypatch.setattr(env.api, "MAX_GIF_PIXELS", 799)  # two frames of 20 x 20 are 800
	with pytest.raises(ValidationError, match="too many frames"):
		env.api.prepare_picture(raw)


def _gif_blocks(raw):
	"""``(head, blocks)``: a GIF's header, screen and global palette, then each block after them, the
	trailer left off."""
	flags = raw[10]
	at = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
	head, blocks, i = raw[:at], [], at
	while raw[i] != 0x3B:
		start = i
		if raw[i] == 0x21:  # an extension: introducer, label, then sub-blocks
			i += 2
		else:  # an image: descriptor, any local palette, the LZW code size, then sub-blocks
			local = raw[i + 9]
			i += 10 + (3 * 2 ** ((local & 7) + 1) if local & 0x80 else 0) + 1
		while raw[i]:
			i += raw[i] + 1
		blocks.append(raw[start : i + 1])
		i += 1
	return head, blocks


def growing_gif(size=(1000, 1000), frames=3):
	"""A GIF that declares a 2 by 2 picture, whose later frames reach far past it: the first frame of
	one GIF, then the frames of a larger one, under one palette."""
	from PIL import Image

	palette = [v for i in range(256) for v in (i, 255 - i, i // 2)]

	def gif(images):
		for image in images:
			image.putpalette(palette)
		out = io.BytesIO()
		images[0].save(out, "GIF", save_all=len(images) > 1, append_images=images[1:], optimize=False)
		return out.getvalue()

	head, first = _gif_blocks(gif([Image.new("P", (2, 2), 0)]))
	_, rest = _gif_blocks(gif([Image.new("P", size, n + 1) for n in range(frames)]))
	later = [block for block in rest if not block.startswith(b"!\xff")]  # its loop block left out
	return head + b"".join(first + later) + b";"


def test_a_gif_whose_later_frames_grow_is_counted_frame_by_frame(env, monkeypatch):
	# The size a GIF declares when it is opened is no limit: Pillow (12.3, 13.0) makes the canvas larger when a
	# later frame reaches past it, and every frame kept is the whole canvas.
	from PIL import Image

	raw = growing_gif()
	picture = Image.open(io.BytesIO(raw))
	assert picture.size == (2, 2) and picture.n_frames == 4
	picture.seek(1)
	assert picture.size == (1000, 1000), "the premise: a later frame grew the canvas"
	# Declared: 4 frames of 2 x 2. Read: 4 + 3 x 1,000,000 pixels.
	monkeypatch.setattr(env.api, "MAX_GIF_PIXELS", 2_000_000)
	with pytest.raises(ValidationError, match="too many frames"):
		env.api.prepare_picture(raw)
	monkeypatch.setattr(env.api, "MAX_PIXELS", 999_999)  # one frame alone past the picture limit
	monkeypatch.setattr(env.api, "MAX_GIF_PIXELS", 30_000_000)
	with pytest.raises(ValidationError, match="too large"):
		env.api.prepare_picture(raw)


def test_a_gif_frame_past_pillows_bomb_limit_is_too_large_not_an_error(env, monkeypatch):
	# Pillow checks a canvas a later frame makes larger as it reads that frame, after the open.
	from PIL import Image

	raw = growing_gif()
	monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100_000)  # refused past twice this: 200,000
	with pytest.raises(ValidationError, match="too large"):
		env.api.prepare_picture(raw)


def _control(disposal=0, delay=1):
	"""A GIF's graphic control block: how a frame is cleared, and its delay in hundredths of a second."""
	return b"!\xf9\x04" + bytes([disposal << 2]) + struct.pack("<H", delay) + b"\x00\x00"


def _declared(x, y, width, height):
	"""An image descriptor with a few bytes of picture: a frame a GIF can declare whatever its size."""
	return b"," + struct.pack("<HHHH", x, y, width, height) + b"\x00\x02\x02\x4c\x01\x00"


def _small_gif(size=(2, 2)):
	"""``(head, first frame)`` of a one-colour GIF Pillow wrote."""
	from PIL import Image

	picture = Image.new("P", size, 1)
	picture.putpalette([0, 0, 0, 255, 255, 255] * 128)
	out = io.BytesIO()
	picture.save(out, "GIF")
	head, blocks = _gif_blocks(out.getvalue())
	return head, next(block for block in blocks if block.startswith(b","))


def _no_pillow(monkeypatch):
	from PIL import Image

	def refuse(*a, **k):
		raise AssertionError("Pillow opened a GIF that its headers already refuse")

	monkeypatch.setattr(Image, "open", refuse)


def test_a_gif_is_measured_from_its_headers_before_pillow_reads_a_frame(env, monkeypatch):
	# Pillow sizes the buffer that clears a frame's area when it moves to that frame, before the frame's
	# size can be checked: this 76-byte GIF took hundreds of megabytes on Pillow 13.0.
	head, first = _small_gif()
	raw = head + _control() + first + _control(disposal=2) + _declared(0, 0, 13300, 13300) + b";"
	assert len(raw) < 100
	_no_pillow(monkeypatch)
	with pytest.raises(ValidationError, match="too large"):
		env.api.prepare_picture(raw)


def test_a_gif_of_too_many_frames_is_refused_before_it_is_read(env, monkeypatch):
	# 125,000 frames of 1 by 1 fit in 3 MB and are within the pixel budget; reading them took seconds.
	head, first = _small_gif((1, 1))
	frame = _control() + first
	raw = head + frame * (3 * 1024 * 1024 // len(frame) - 10) + b";"
	assert len(raw) <= env.api.MAX_GIF
	_no_pillow(monkeypatch)
	with pytest.raises(ValidationError, match="too many frames"):
		env.api.prepare_picture(raw)
	assert len(env.api._gif_canvases(raw)) == env.api.MAX_GIF_FRAMES + 1, "it stops counting at the cap"


def test_a_gif_that_plays_too_long_is_shortened_not_an_error(env):
	# Pillow writes two identical frames as one with their delays added, into a two-byte field: two of the
	# longest delay overflowed it, and the save raised past every handler.
	from PIL import Image, ImageSequence

	head, first = _small_gif()
	raw = head + (_control(delay=65535) + first) * 2 + b";"
	data = env.api.prepare_picture(raw)[0]
	again = [frame.info.get("duration") for frame in ImageSequence.Iterator(Image.open(io.BytesIO(data)))]
	assert sum(again) == env.api.MAX_GIF_DURATION, again
	# Within the cap, delays are kept as they are.
	data = env.api.prepare_picture(animated_gif_with_extras())[0]
	again = [frame.info.get("duration") for frame in ImageSequence.Iterator(Image.open(io.BytesIO(data)))]
	assert again == [120, 240]


def _netscape_then_terminator(head, first, later):
	"""A GIF whose NETSCAPE2.0 block ends at once, with no loop count. On the first frame Pillow reads
	one more sub-block after that block whatever it is, so it reads the terminator as that sub-block
	and the next bytes, ``01 3B 00``, as one more: the ``;`` there, which a walk that stopped at the
	terminator takes for the trailer, is inside a sub-block to Pillow, and the frames after it are
	real."""
	return (
		head
		+ b"!\xff\x0bNETSCAPE2.0\x00"
		+ b"\x01;\x00"
		+ _control()
		+ first
		+ _control(disposal=2)
		+ later
		+ b";"
	)


def test_a_gif_read_as_pillow_reads_it_after_a_netscape_block_with_no_loop(env, monkeypatch):
	# A walk that stopped at the NETSCAPE block's terminator saw no frames here; Pillow saw two, the
	# second 13,300 by 13,300 and cleared to the background, and prepare_picture went from 23 MB to
	# 700 MB before anything refused it.
	head, first = _small_gif()
	raw = _netscape_then_terminator(head, first, _declared(0, 0, 13300, 13300))
	assert len(raw) < 300
	assert env.api._gif_canvases(raw) == [(2, 2), (13300, 13300)]
	_no_pillow(monkeypatch)
	with pytest.raises(ValidationError, match="too large"):
		env.api.prepare_picture(raw)


def test_a_gif_pillow_counts_differently_is_refused(env, monkeypatch):
	# The measuring is a copy of Pillow's reading; should the two ever disagree, Pillow's own count, taken
	# without decoding a frame, refuses the GIF before any frame after the first is read.
	raw = animated_gif_with_extras()
	assert len(env.api._gif_canvases(raw)) == 2
	monkeypatch.setattr(env.api, "_gif_canvases", lambda content: [(20, 20)])
	with pytest.raises(ValidationError, match="could not be read all the way through"):
		env.api.prepare_picture(raw)


def test_a_gif_is_refused_on_a_pillow_its_reading_was_not_checked_against(env, monkeypatch):
	# frappe's updates can move Pillow; one that finds frames differently would read a GIF as larger than
	# the measuring did. JPG and PNG do not depend on the copy.
	import PIL
	import PIL.Image

	raw = animated_gif_with_extras()
	for version in ("13.1.0", "14.0.0", "12.2.0", "", "dev"):
		monkeypatch.setattr(PIL, "__version__", version)
		with pytest.raises(ValidationError, match="GIFs cannot be uploaded"):
			env.api.prepare_picture(raw)
	monkeypatch.setattr(PIL, "__version__", "13.1.0")
	png = io.BytesIO()
	PIL.Image.new("RGB", (10, 10)).save(png, "PNG")
	assert env.api.prepare_picture(png.getvalue())[1] == "png"
	for version in ("13.0.2", "12.3.0"):
		monkeypatch.setattr(PIL, "__version__", version)
		assert env.api.prepare_picture(raw)[1] == "gif"


def _ci_step_running(suite):
	"""The ``ci-suites.yml`` step whose commands run ``suite``, as text: from its ``- name:`` to the next."""
	workflow = (REPO_ROOT / ".github" / "workflows" / "ci-suites.yml").read_text(encoding="utf-8")
	steps = re.split(r"\n(?=\s*- name: )", workflow)
	found = [step for step in steps if f"python -m pytest erpnext_enhancements/tests/{suite}" in step]
	assert len(found) == 1, f"one step runs {suite}"
	return found[0]


def test_the_checked_pillows_include_the_one_ci_installs(env):
	# The editor's own step, not the first Pillow pin in the file: another suite's step pins 12.3.
	step = _ci_step_running("test_email_editor.py")
	pins = re.findall(r'"Pillow~=(\d+)\.(\d+)\.\d+"', step)
	assert len(pins) == 1, step
	assert (int(pins[0][0]), int(pins[0][1])) in env.api.GIF_PILLOW


def test_a_gif_that_ends_inside_a_frame_is_refused_in_words(env):
	# Pillow raises IndexError reading these (the picture-data byte after a descriptor, or an
	# extension's label), which reached the person as a server error.
	head, first = _small_gif()
	for tail in (b"," + struct.pack("<HHHH", 0, 0, 2, 2) + b"\x00", b"!"):
		raw = head + _control() + first + tail
		assert env.api._gif_canvases(raw) == [(2, 2)]
		with pytest.raises(ValidationError, match="could not be read all the way through"):
			env.api.prepare_picture(raw)


def test_the_header_count_agrees_with_pillow(env):
	# _gif_canvases walks the blocks as Pillow 13.0's GifImageFile._seek does. Each GIF here is read both
	# ways: frame by frame, the canvas Pillow holds and the one the headers give must be the same.
	from PIL import Image

	head, first = _small_gif()
	# Stray bytes before a frame, which Pillow skips, and a last frame that reaches past the canvas.
	odd = head + b"\x00\x07" + _control() + first + _control() + _declared(5, 0, 3, 4) + b";"
	# Pillow's own quirks: an extension whose first sub-block is empty (its terminator is read as that
	# sub-block and what follows as more of them), and a NETSCAPE2.0 block with no loop count.
	empty = (
		head + b"!\xf9\x00" + b"\x01;\x00" + _control() + first + _control() + _declared(0, 0, 9, 9) + b";"
	)
	for raw in (
		animated_gif_with_extras(),
		growing_gif(),
		growing_gif((300, 40), 5),
		odd,
		empty,
		_netscape_then_terminator(head, first, _declared(0, 0, 300, 40)),
	):
		picture = Image.open(io.BytesIO(raw))
		read = []
		for index in range(picture.n_frames):
			picture.seek(index)
			read.append(picture.size)
		assert env.api._gif_canvases(raw) == read


def test_a_jpeg_holding_a_second_picture_is_a_jpeg(env):
	# MPO: Pillow names a JPEG with a second picture in it (many phone and camera photos) "MPO".
	from PIL import Image

	out = io.BytesIO()
	first, second = Image.new("RGB", (40, 20), (200, 10, 10)), Image.new("RGB", (40, 20), (10, 10, 200))
	first.save(out, "MPO", save_all=True, append_images=[second])
	assert Image.open(io.BytesIO(out.getvalue())).format == "MPO"
	data, extension, width, height = env.api.prepare_picture(out.getvalue())
	assert (extension, width, height) == ("jpg", 40, 20)
	again = Image.open(io.BytesIO(data))
	assert again.format == "JPEG" and getattr(again, "n_frames", 1) == 1
	assert again.getpixel((20, 10))[0] > 150, "the first picture, not the second"


def test_a_picture_past_pillows_bomb_limit_is_too_large_not_an_error(env, monkeypatch):
	from PIL import Image

	monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # Pillow refuses past twice this
	out = io.BytesIO()
	Image.new("RGB", (20, 20)).save(out, "PNG")
	with pytest.raises(ValidationError, match="too large"):
		env.api.prepare_picture(out.getvalue())


def test_a_chip_that_cannot_be_drawn_leaves_no_message_behind(env, monkeypatch):
	# frappe.render_template queues a message before it raises; caught, it would still show a dialog.
	log = ["an earlier message"]
	monkeypatch.setattr(env.frappe, "local", types.SimpleNamespace(message_log=log), raising=False)

	def fails(*a, **k):
		log.append("Error in Template")
		raise ValidationError("Error in Template")

	monkeypatch.setattr(env.frappe, "render_template", fails, raising=False)
	assert env.api._draw("{{ broken(") is None
	assert log == ["an earlier message"]


def test_the_page_saves_only_a_change():
	js = (APP / "marketing" / "page" / "email_editor" / "email_editor.js").read_text(encoding="utf-8")
	start = js.index("async save() {")
	body = js[start : start + 700]
	assert "if (!rec.dirty) {" in body and body.index("if (!rec.dirty) {") < body.index('this.call("save"')


def test_anything_but_a_jpg_png_or_gif_is_refused(env, monkeypatch):
	from PIL import Image

	out = io.BytesIO()
	Image.new("RGB", (20, 20)).save(out, "BMP")
	for raw in (out.getvalue(), b"not a picture at all", b""):
		with pytest.raises(ValidationError):
			env.api.prepare_picture(raw)
	monkeypatch.setattr(env.api, "MAX_PIXELS", 100)
	with pytest.raises(ValidationError):
		env.api.prepare_picture(jpeg_with_metadata((20, 20)))


def test_an_uploaded_picture_is_a_public_file_of_the_campaign_with_a_name_of_its_own(env):
	doc = campaign(env)
	upload = types.SimpleNamespace(
		filename="Customer's backyard GPS.jpg", stream=io.BytesIO(jpeg_with_metadata())
	)
	env.frappe.request = types.SimpleNamespace(files={"file": upload})
	out = env.api.upload_image("Newsletter", doc.name)
	inserted = [c[1] for c in env.state.calls if c[0] == "insert"]
	assert len(inserted) == 1
	saved = inserted[0]
	assert saved["file_name"] == "email-picture-0123456789.jpg"
	assert (saved["is_private"], saved["attached_to_doctype"], saved["attached_to_name"]) == (
		0,
		"Newsletter",
		doc.name,
	)
	assert b"GPSLatitude" not in saved["content"]
	assert out == {"file_url": "/files/email-picture-0123456789.jpg", "width": 1000, "height": 2000}


def test_a_personal_template_or_a_campaign_going_out_takes_no_picture(env):
	env.frappe.request = types.SimpleNamespace(
		files={"file": types.SimpleNamespace(stream=io.BytesIO(jpeg_with_metadata()))}
	)
	template(env)
	with pytest.raises(ValidationError):
		env.api.upload_image("Email Template", "Sales - Your quote")
	campaign(env, custom_campaign_status="Sent")
	with pytest.raises(ValidationError):
		env.api.upload_image("Newsletter", "Spring 2027")
	campaign(env)
	env.frappe.request = types.SimpleNamespace(files={})
	with pytest.raises(ValidationError):
		env.api.upload_image("Newsletter", "Spring 2027")
	assert not [c for c in env.state.calls if c[0] == "insert"]


# ------------------------------------------------------------------------------- the wiring


def test_every_endpoint_declares_its_methods():
	tree = ast.parse((APP / "api" / "email_editor.py").read_text(encoding="utf-8"))
	found = {}
	for node in tree.body:
		if isinstance(node, ast.FunctionDef):
			for deco in node.decorator_list:
				if isinstance(deco, ast.Call) and getattr(deco.func, "attr", "") == "whitelist":
					found[node.name] = [
						ast.literal_eval(k.value) for k in deco.keywords if k.arg == "methods"
					]
	assert found == {
		"catalogue": [["GET"]],
		"load": [["GET"]],
		"check": [["POST"]],
		"make_chip": [["POST"]],
		"preview": [["POST"]],
		"save": [["POST"]],
		"upload_image": [["POST"]],
	}


def test_the_page_is_for_every_desk_user_and_the_records_decide():
	page = json.loads((PAGE / "email_editor.json").read_text(encoding="utf-8"))
	assert (page["name"], page["page_name"], page["module"], page["standard"]) == (
		"email-editor",
		"email-editor",
		"Marketing",
		"Yes",
	)
	assert [r["role"] for r in page["roles"]] == ["Desk User"]
	icons = (DATA / "desk_icon_names.txt").read_text(encoding="utf-8").split()
	assert page["icon"] in icons
	assert (PAGE / "__init__.py").exists()


def test_the_page_never_runs_a_templates_code_and_writes_no_app_links():
	js = (PAGE / "email_editor.js").read_text(encoding="utf-8")
	assert 'sandbox="allow-same-origin"' in js, "the edit frame must not run scripts"
	assert "allow-scripts" not in js
	assert "/app/" not in js
	css = (PAGE / "email_editor.css").read_text(encoding="utf-8")
	css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
	selectors = [one.strip() for group in re.findall(r"([^{}]+)\{", css) for one in group.split(",")]
	assert len(selectors) > 10
	assert all(one.startswith((".eed-", "@media")) for one in selectors), "a Page's CSS is global"


def test_the_form_buttons_are_wired_for_both_doctypes():
	hooks = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
	doctype_js = next(
		ast.literal_eval(node.value)
		for node in hooks.body
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "doctype_js"
	)
	for doctype in ("Email Template", "Newsletter"):
		assert "public/js/email_editor_link.js" in doctype_js[doctype], doctype
	js = LINK_JS.read_text(encoding="utf-8").strip()
	assert re.sub(r"^(//[^\n]*\n)*", "", js).startswith("(function ()"), "doctype_js is joined: wrap it"
	assert 'frappe.set_route("email-editor"' in js


def test_the_endpoints_are_documented():
	readme = (APP / "api" / "README.md").read_text(encoding="utf-8")
	assert "email_editor.py" in readme


def test_this_suite_and_the_page_harness_run_in_ci():
	# Its own pytest step at the end of unit-tests-2 in ci-suites.yml (ci.yml is at GitHub's 500 KB
	# workflow-file limit), with Pillow and nh3 at frappe 16.63.2's pins. The node harness runs from
	# inside this suite (test_the_pages_own_helpers_under_node), so it needs no step of its own.
	workflow = (CI.parent / "ci-suites.yml").read_text(encoding="utf-8")
	step = workflow[workflow.index("- name: Email editor (bench-free pytest suite)") :]
	assert '"Pillow~=13.0.0"' in step and '"nh3~=0.3.2"' in step
	assert "python -m pytest erpnext_enhancements/tests/test_email_editor.py" in step
	allowed = (CI.parents[2] / "erpnext_enhancements/tests/test_suites_are_in_ci.py").read_text(
		encoding="utf-8"
	)
	assert '"test_email_editor"' not in allowed


@pytest.mark.skipif(not shutil.which("node"), reason="node is not on PATH")
def test_the_pages_own_helpers_under_node():
	for path in (PAGE / "email_editor.js", LINK_JS):
		result = subprocess.run([shutil.which("node"), "--check", str(path)], capture_output=True, text=True)
		assert result.returncode == 0, result.stderr
	result = subprocess.run(
		[shutil.which("node"), str(HARNESS)], capture_output=True, text=True, timeout=120, cwd=REPO_ROOT
	)
	output = (result.stdout + result.stderr)[-4000:]
	assert result.returncode == 0, output
	assert "checks passed" in result.stdout and "FAIL" not in result.stdout, output


def test_the_browser_fixture_is_what_it_says():
	recorded = json.loads((DATA / "email_editor_browser_round_trip.json").read_text(encoding="utf-8"))
	for case in recorded["cases"]:
		for code in re.findall(r'data-ee="([^"]+)"', case["browser"]):
			assert base64.b64decode(code).decode("utf-8") in case["source"], case["name"]
