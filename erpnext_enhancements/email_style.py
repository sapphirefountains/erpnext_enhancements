# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The email design system — the one place an email's chrome and components live.

This module is the email twin of ``project_enhancements/contract_style.py``, and
it is deliberately shaped like it: a :func:`wrap` that adds chrome around a body
it does not touch, a cached logo accessor, and degradation to plain output rather
than a raised exception, because an email that loses its letterhead is a nuisance
and an email that raises inside a background job is a lost notification.

It diverges from ``contract_style`` in exactly one place, and for one reason.
That module inlines the logo as ``<svg>`` because its renderer is wkhtmltopdf.
**Gmail and Outlook strip inline SVG entirely**, so email uses a hosted ``<img>``.

**Three caller shapes, one layout.** The app emails from three surfaces and they
cannot be unified into one calling convention, so the layout is unified instead:

===========================  =========================  ========================
Surface                      Shape                      Entry point
===========================  =========================  ========================
``templates/emails/*.html``  Jinja file template        ``{% extends %}`` _shell
~26 ``sendmail`` callers     Python holding an HTML     :func:`wrap` / :func:`render`
                             string
19 ``Notification`` rows      Jinja string in the DB     the ``ee_*`` globals
===========================  =========================  ========================

The markup itself exists **once**, in ``templates/emails/_components.html``, as
pure Jinja macros. The Python functions below are thin adapters over those
macros, reached through Jinja's own module API rather than reimplemented — so
there is no second copy of a ``<td>`` to drift.

Notification bodies use the ``ee_*`` globals rather than ``{% extends %}``, and
that is a considered choice: ``{% extends %}`` does work from a DB-stored string
(frappe's jenv keeps its loader through ``overlay()``), but in a child template
anything outside a ``{% block %}`` is *silently discarded*, and a typo in the
extends path raises at send time inside ``Notification.send()``'s own
``except``, which logs an Error Log and drops the email. Neither failure is
survivable in a field people edit through the Desk.

The palette and the pillar records are the Sapphire Fountains design system's
tokens; ``print_style`` holds the pillar records so paper and email agree, and
this module imports them rather than copying them.

See ``docs/email-design-system.md`` for the guide and the full inventory.
"""

import functools

import frappe

from erpnext_enhancements.print_style import PILLARS as _PILLARS
from erpnext_enhancements.print_style import pillar as _pillar
from erpnext_enhancements.print_style import stripe_css as _stripe_css
from erpnext_enhancements.utils.deploy import get_deploy_version
from erpnext_enhancements.utils.url_safety import is_safe_url

SHELL = "erpnext_enhancements/templates/emails/_shell.html"
COMPONENTS = "erpnext_enhancements/templates/emails/_components.html"

LOGO_ASSET = "/assets/erpnext_enhancements/images/email/logo.png"

# The measure. Fluid to the width of the reading pane, capped here so body copy
# does not run 1400px wide on a maximised desktop window. Set to None for
# full-bleed; the shell drops both the cap and its Outlook ghost table.
MAX_WIDTH = 840

# ---------------------------------------------------------------------------
# The palette. These are the only email colours in the app: the guard test
# asserts every hex literal in _shell.html and _components.html is one of them.
#
# Since v1.494.0 every value is a token of the Sapphire Fountains design system
# (named beside it), applied as the "Pillar Stripe" concept the operations manager picked from the
# design canvas on 2026-09-21. The two status colours the token set lacks come
# from the 2016 brand guide's supportive set, as the design system directs.
#
# Contrast against white is measured, not assumed, because the two values the
# first palette replaced both failed AA and the app already gated on that rule
# elsewhere (scripts/test_chat_source_rules.js banned #00a0dd as text at 2.97:1).
# Rejected then and still banned: #1E9E5A, the old CTA fill, 3.52:1 with white
# text; #00A1DE, the old link colour, 2.90:1.
INK = "#00263e"  # deep-sea-blue — titles, table rules — 14.1:1
BODY_INK = "#363636"  # ink-700 — body copy — 12.1:1
MUTED = "#363636"  # the design system has no muted grey: small print is ink-700, smaller
ACCENT = "#00609c"  # bahama-blue — links, labels, sub-heads on the light ground — 6.7:1
SUCCESS = "#316564"  # teal-deep — completed, submitted, paid — 6.4:1
# The brand has no warm text colour. The guide's Gold (#8e7631) measures 4.39:1
# on white — under AA — so a warning is ink-700 text under a yellow rule, and the
# words carry the severity, as they must anyway under Gmail's forced dark mode.
WARNING = "#363636"
DANGER = "#bd2e2b"  # red (brand guide supportive set) — failed, error — 5.9:1
RULE = "#dadbdd"  # border-100 — hairlines. Never carries text.
SURFACE = "#f8f8f8"  # off-white — the ground of a callout or KPI. Never carries text.

# Fills and rules. fresh-blue is the design system's "signature sapphire" and the
# fill of every primary button; its label is navy-900 (6.5:1) rather than the
# website's off-white (2.8:1), which the design system itself flags as its most
# visible contrast failure. teal and yellow are rule colours only — 1.8:1 and
# 1.7:1 as text — which is why they appear as `br` and never as `fg`.
FRESH_BLUE = "#00a0df"
NAVY_900 = "#00111c"
TEAL = "#62cbc9"
YELLOW = "#ffb819"

# Tone fills and tints, mirrored in _components.html. The guard test asserts
# every hex literal in the two template files appears somewhere in this module,
# which is what keeps the two copies from drifting. `fg` is the text, `br` the
# rule along the top of a callout or KPI and the edge of a pill, `fill`/`label`
# the button.
TONE_COLORS = {
	"primary": {"fg": ACCENT, "bg": SURFACE, "br": FRESH_BLUE, "fill": FRESH_BLUE, "label": NAVY_900},
	"success": {"fg": SUCCESS, "bg": SURFACE, "br": TEAL, "fill": SUCCESS, "label": SURFACE},
	"warning": {"fg": WARNING, "bg": SURFACE, "br": YELLOW, "fill": WARNING, "label": SURFACE},
	"danger": {"fg": DANGER, "bg": SURFACE, "br": DANGER, "fill": DANGER, "label": SURFACE},
	"info": {"fg": ACCENT, "bg": SURFACE, "br": FRESH_BLUE, "fill": FRESH_BLUE, "label": NAVY_900},
}

TONES = tuple(TONE_COLORS)

# Used by the shell only. White is the page: the design deliberately has no
# tinted canvas and no card, because a card is what made the old emails read as
# a narrow centred box.
WHITE = "#ffffff"

# ---------------------------------------------------------------------------
# The pillars. The four things the company sells each own a colour, and a mail
# that belongs to one carries its stripe and its name; everything else — alerts,
# digests, anything internal — takes the brand's dark band and no name. The
# records themselves live in print_style so paper and email cannot disagree.
PILLARS = tuple(_PILLARS)


def pillar_context(key):
	"""The shell's `pillar` variable for ``key``: name, open, deep and the
	stripe's CSS. ``None`` or an unknown key is the neutral dark band."""
	record = _pillar(key)
	return {
		"name": record["name"],
		"open": record["open"],
		"deep": record["deep"],
		"stripe": _stripe_css(key),
	}


@functools.lru_cache(maxsize=1)
def logo_url():
	"""Absolute, cache-busted URL of the email letterhead logo.

	Absolute because an email client has no site origin to resolve against.
	Cache-busted with the deploy token because ``/assets`` is served immutable
	for a year with no content hash, so an edited logo would never reach a
	client that had already cached one.

	Note this is computed in Python rather than written into the template: the
	``deploy_version`` used elsewhere for this is *page context* set by each
	``www/`` controller, not a Jinja global, so a template cannot reach it.
	"""
	try:
		return f"{frappe.utils.get_url(LOGO_ASSET)}?v={get_deploy_version()}"
	except Exception:
		# A logo is not worth failing a send over; the shell falls back to a
		# styled wordmark in text.
		return ""


def _log(message):
	"""Log, and never raise doing it.

	``frappe.log_error`` is not safe to call from inside an ``except`` that is
	guarding a send: it writes to the database, so on a dead connection it raises
	and the "never raises" promise below quietly becomes false — the same shape as
	the background-job trap in CLAUDE.md. CI found it the blunter way, through a
	test stub whose ``log_error`` took a different signature.
	"""
	try:
		frappe.log_error(message)
	except Exception:
		pass


def _components():
	"""The component macros as a Jinja module.

	Deliberately not cached: ``frappe.get_template`` already hits the jenv
	template cache, and caching the module object here would only defeat the
	dev-server template reload.
	"""
	return frappe.get_template(COMPONENTS).make_module({})


# ---------------------------------------------------------------------------
# The two entry points.


def wrap(
	body_html,
	*,
	title=None,
	eyebrow=None,
	preheader=None,
	footer_note=None,
	tagline=False,
	pillar=None,
	campaign=None,
):
	"""``body_html`` inside the standard letterhead, heading and footer.

	The body is passed through untouched — this adds chrome, it does not restyle
	what it is given. That matters for the two bodies the app does not own:
	``md_to_html`` output in the morning briefing, and ``Auto Email Report``
	content in the commission report.

	``tagline`` adds "Add Water. Make Magic." and is for customer-facing mail;
	it reads oddly under an Error Log alert, so it is off by default.

	``pillar`` is ``"service"``, ``"build"``, ``"design"`` or ``"rent"`` for a
	mail that belongs to one of the four things the company sells — it colours
	the stripe and names the pillar in the letterhead — and ``None`` for
	everything else, which takes the brand's dark band. Customer-facing mail
	almost always has one; an Error Log alert does not.

	``campaign`` is ``{"notice", "unsubscribe_url"}`` for a marketing email
	(``marketing/email_campaigns/sending.py``): the footer then carries the
	advertisement notice and an Unsubscribe link in place of "Automated
	notification". The postal address stays in both, as CAN-SPAM asks.

	Never raises. A failure here would take an otherwise-deliverable email down
	with it, so the unwrapped body is returned instead.
	"""
	try:
		return frappe.render_template(
			SHELL,
			{
				"body": body_html or "",
				"title": title,
				"eyebrow": eyebrow,
				"preheader": preheader,
				"footer_note": footer_note,
				"tagline": tagline,
				"pillar": pillar_context(pillar),
				"campaign": campaign,
				"logo_url": logo_url(),
				"site_url": frappe.utils.get_url(),
			},
		)
	except Exception:
		_log("email_style.wrap failed; sent unwrapped")
		return body_html or ""


def render(template, context=None, **kwargs):
	"""Render a body template, then :func:`wrap` it.

	The convenience form for the callers that already hold a template path. Note
	the two-step: callers that also write a ``Notification Log`` row want the
	*unwrapped* fragment for the bell panel, and can call
	``frappe.render_template`` and :func:`wrap` separately to get both.
	"""
	return wrap(frappe.render_template(template, context or {}), **kwargs)


# ---------------------------------------------------------------------------
# Components. Each delegates to the macro of the same name; none of them
# contains markup.


def _macro(name, *args):
	try:
		return str(getattr(_components(), name)(*args))
	except Exception:
		_log(f"email_style.{name} failed")
		return ""


def h(text):
	return _macro("h", text)


def p(text):
	return _macro("p", text)


def rich(html):
	"""A paragraph of caller-authored markup — prose carrying inline ``<b>`` or
	a link. Its argument is **not** escaped, so escape every value you
	interpolate. Prefer :func:`p`; reach for this only when the sentence needs
	inline markup."""
	return _macro("rich", html)


def note(text):
	"""Small print — the explanatory aside under the main content."""
	return _macro("note", text)


def note_rich(html):
	"""Small print carrying inline markup. Same escaping contract as :func:`rich`."""
	return _macro("note_rich", html)


def prose(text):
	"""Human sentences containing newlines. Body font, newlines kept, no box."""
	return _macro("prose", text)


def code(text):
	"""Machine output — a traceback, a transcript, a backup log."""
	return _macro("code", text)


def kv(rows):
	"""Label/value facts. ``rows`` is ``[(label, value), ...]``."""
	return _macro("kv", rows)


def table(headers, rows):
	"""A data table. Four columns or fewer — five will not fit a phone."""
	return _macro("table", headers, rows)


def kpis(cards):
	"""Headline numbers. ``cards`` is ``[{"label", "value", "tone"}, ...]``."""
	return _macro("kpis", cards)


def callout(text, tone="info"):
	return _macro("callout", text, tone)


def bullets(items):
	return _macro("bullets", items)


def links(items):
	"""``items`` is ``[(url, label), ...]``. Unsafe URLs are dropped."""
	return _macro("links", [(u, label) for u, label in items if is_safe_url(u)])


def button(url, label, tone="primary"):
	"""The call to action.

	An unsafe URL degrades to plain bold text rather than a live ``href`` —
	``utils.url_safety`` is sound rather than exact, which is the right trade
	for something the recipient is being invited to click.
	"""
	if not is_safe_url(url):
		_log(f"email_style.button refused an unsafe URL: {url!r}")
		return p(label)
	return _macro("button", url, label, tone)


def item(title, detail, url, label):
	"""One thing in a list that has its own button: a bold title, a line under it, and a compact
	button at the right — the My Work summary's assignments. An unsafe URL drops the button and
	keeps the words."""
	return _macro("item", title, detail, url if is_safe_url(url) else "", label)


def button_fallback(url):
	"""The copy-this-link escape hatch, for mail clients that strip buttons."""
	return _macro("button_fallback", url) if is_safe_url(url) else ""


def pill(label, tone="info"):
	return _macro("pill", label, tone)


def signature(name, role, phones, url, url_label):
	"""A person's email signature, as lines of text (``email_library`` draws it from their User and
	Employee records). An unsafe URL drops the web address and keeps the rest."""
	if not is_safe_url(url):
		url, url_label = "", ""
	return _macro("signature", name, role, list(phones or ()), url, url_label)


def markdown(md_text):
	"""Markdown rendered into the house style.

	The generated tags carry no attributes, so no inline styling can reach them.
	The ``.ee-md`` descendant rules in the shell do it instead — premailer
	inlines them onto the generated elements when the email is sent (verified on
	this site: ``<h2 id="heading" style="color:#00263E; font-size:18px">``).

	Sanitized (v1.623.0). The one caller, the morning briefing, renders text an AI
	model wrote from a prompt carrying record text other people type (task subjects,
	comments), and ``md_to_html`` is markdown2 with no safe mode, so raw HTML in that
	text passed straight into the email. ``sanitize_html`` (nh3) keeps everything
	markdown generates — headings, lists, tables, links — and drops scripts, event
	handlers and unsafe URLs. The Desk copy needs nothing: ``frappe.markdown`` has
	sanitized its own output since frappe v16.30.0, and prod runs 16.50.
	"""
	from frappe.utils.html_utils import sanitize_html

	html = str(frappe.utils.md_to_html(md_text or "") or "")
	return f'<div class="ee-md">{sanitize_html(html, always_sanitize=True)}</div>'


#: Between a number and the name it stands for: ``PRJ-00769 · Sample Plaza Fountain``.
PROJECT_SEP = " · "


def _label(number, name):
	"""``number · name``, or whichever of the two there is. A name that already carries the
	number is used alone rather than repeating it."""
	number = str(number or "").strip()
	name = " ".join(str(name or "").split())
	if not name:
		return number
	if not number or number.casefold() in name.casefold():
		return name
	return f"{number}{PROJECT_SEP}{name}"


def _project_names(ids):
	"""``{project id: project_name}`` in one query; ``{}`` when the read fails. Never raises."""
	if not ids:
		return {}
	try:
		return dict(
			frappe.get_all(
				"Project", filters={"name": ["in", list(ids)]}, fields=["name", "project_name"], as_list=True
			)
		)
	except Exception:
		_log("email_style project names could not be read; projects shown by number")
		return {}


def project_labels(projects):
	"""``{project id: label}`` for many projects in one query, for a digest that lists them.

	A project with no name, one that no longer exists, or a failed read maps to its id alone,
	so a caller can always use ``labels.get(p, p)``. Never raises.
	"""
	ids = sorted({str(p) for p in projects or () if p})
	names = _project_names(ids)
	return {p: _label(p, names.get(p)) for p in ids}


def project_label(project, number=None):
	"""A project as people know it: ``PRJ-00769 · Sample Plaza Fountain`` (v1.903.0).

	The business owner asked for the name of the project rather than just its number in the
	notification emails, and an id alone means nothing to anyone outside the office.

	``number`` is what goes in front, the project's own id by default. Pass a record named after
	the project (a maintenance visit, ``SRV-00769-2026-V004``) to put that in front instead.
	The name is ``Project.project_name``. Blank, a project that no longer exists or a failed read
	gives the number alone, which is what the email said before. No project and no number
	gives ``""``, which ``kv()`` draws as a dash.

	Plain text, never HTML: the components escape it once, and a subject line must not carry
	entities. Never raises, because Notification.send() turns a raise into a dropped email.
	"""
	if not project:
		return str(number or "")
	return _label(number or project, _project_names([str(project)]).get(str(project)))


#: Named after its project (``SRV-00769-2026-V004``) and with no title field of its own, so
#: frappe's ``get_title`` gives back the bare number.
VISIT_DOCTYPE = "Sapphire Maintenance Record"


def record_title(doctype, name):
	"""What an email calls a record: frappe's ``get_title`` (a Project's name, a Task's subject),
	except a maintenance visit, which is ``SRV-00769-2026-V004 · Sample Plaza Fountain``
	(v1.903.0) rather than its number alone. Falls back to ``name``; never raises."""
	if not (doctype and name):
		return name or None
	if doctype == VISIT_DOCTYPE:
		try:
			project = frappe.db.get_value(VISIT_DOCTYPE, name, "project")
		except Exception:
			project = None
		return project_label(project, name)
	try:
		from frappe.desk.doctype.notification_log.notification_log import get_title

		return get_title(doctype, name) or name
	except Exception:
		return name


def raw(html):
	"""HTML this app did not generate and must not restyle, passed through.

	Two legitimate callers, both bodies produced by frappe core:
	``Auto Email Report.get_report_content()`` and pre-rendered feedback bodies.
	Anything else should use a component; the guard test counts occurrences.
	"""
	return html or ""


# ---------------------------------------------------------------------------
# Jinja globals for Notification bodies, registered individually in hooks.py.
#
# Individually, and prefixed, because get_jinja_hooks exports *every* function
# of a module-valued hook entry into the global Jinja namespace — which would
# put `wrap`, `table` and `render` into the environment of every Print Format
# and web template on the site.


def ee_email(body, title=None, eyebrow=None, preheader=None, tagline=False, pillar=None):
	return wrap(body, title=title, eyebrow=eyebrow, preheader=preheader, tagline=tagline, pillar=pillar)


def ee_button(url, label, tone="primary"):
	return button(url, label, tone)


def ee_doc_button(doc, label, tone="primary"):
	"""A CTA pointing at ``doc``'s form, built here so the body need not know
	how to construct a desk URL."""
	return button(frappe.utils.get_url_to_form(doc.doctype, doc.name), label, tone)


def ee_kv(rows):
	return kv(rows)


def ee_table(headers, rows):
	return table(headers, rows)


def ee_kpis(cards):
	return kpis(cards)


def ee_callout(text, tone="info"):
	return callout(text, tone)


def ee_code(text):
	return code(text)


def ee_prose(text):
	return prose(text)


def ee_pill(label, tone="info"):
	return pill(label, tone)


# `ee_h` and `ee_p` were called by four enabled Notification bodies from v1.331.0 --
# "Maintenance Finalized" and "Maintenance Contract Renewal Due" (ee_p), "High Escalation
# Risk Call" and "Compliance Flag on Call" (ee_h) -- but never defined. Calling an undefined
# Jinja global raises, and Notification.send() catches it, writes an Error Log and sends
# nothing, so each of those emails would have been dropped the first time it fired (none
# had yet, 2026-09-24). test_email_design now fails the build on any `ee_*` a fixture calls
# that hooks.py does not register.


def ee_h(text):
	return h(text)


def ee_p(text):
	return p(text)


def ee_project(project, number=None):
	""":func:`project_label` for a Notification body or subject:
	``{{ ee_project(doc.get("project")) }}`` gives ``PRJ-00769 · Sample Plaza Fountain``, and
	``{{ ee_project(doc.get("project"), doc.name) }}`` puts a visit's own name in front."""
	return project_label(project, number)


# v1.923.0: the merge helpers of the personal email library (email_library.py, option P1 of
# docs/email-templates-plan.md). An Email Template is rendered with the record's fields as top-level
# names, so these take `doctype` and `name` rather than a doc. Each returns text and never raises:
# a raise is an empty composer for the person who picked the template.


def ee_greeting_name(doctype, name):
	"""``{{ ee_greeting_name(doctype, name) }}``: the first name of the record's contact, else
	"there". Reads the saved record after a read check."""
	from erpnext_enhancements.email_library import greeting_name

	return greeting_name(doctype, name)


def ee_sender(part="first"):
	"""The person writing: their first name, or with ``"full"`` their full name."""
	from erpnext_enhancements.email_library import person_name

	return person_name(None, part)


def ee_person(person, part="first"):
	"""A member of staff named on the record, a User (``technician``) or an Employee
	(``custom_project_owner``): first name, or with ``"full"`` the full name. ``""`` when the field
	is empty, never the sender's own name."""
	if not person:
		return ""
	from erpnext_enhancements.email_library import person_name

	return person_name(person, part)


def ee_sign_off():
	"""``<p>Thanks,<br>{{ ee_sign_off() }}</p>``: how the person writing signs a personal template
	(v1.926.0).
	Their full name, title and phone on separate lines, or their first name alone when the draft
	already carries their signature. Escaped HTML; never raises; never a company name."""
	from erpnext_enhancements.email_library import sign_off

	return sign_off()


def ee_sender_phone():
	"""The phone a customer can reach the person writing on, or ``""``."""
	from erpnext_enhancements.email_library import sender_phone

	return sender_phone()


def ee_date(value, with_time=False):
	"""``Wednesday, March 3`` (with the year when it is not this year, and with ``with_time`` the
	time of a datetime) rather than ``2027-03-03``."""
	from erpnext_enhancements.email_library import format_date

	return format_date(value, with_time=with_time)


def ee_visit_billing(doc):
	"""Where a finished maintenance visit's invoice stands, as ``value`` (a few words for a
	``kv`` row), ``line`` (a sentence), and ``invoice`` / ``url`` when one exists. The
	"Maintenance Finalized" email claimed a draft every time, and there never was one when it
	rendered (``sapphire_maintenance/visit_billing.py`` says why)."""
	from erpnext_enhancements.sapphire_maintenance.visit_billing import billing_status

	return billing_status(doc)


def ee_email_logo_url():
	""":func:`logo_url` under a prefixed name.

	get_jinja_hooks registers a function-valued hook entry under its own
	``__name__``, so exposing ``logo_url`` directly would put a global by that
	generic name into every Print Format and web template on the site.
	"""
	return logo_url()


def ee_assignment(doc):
	"""What an assignment email says, for the ToDo Notification (WI-081): a dict of ``subject``,
	``title``, ``record`` ("Opportunity CRM-OPP-2026-00187"), ``ask`` (one line), ``body`` (the ask
	with its paragraph breaks), ``due``, ``url`` and ``button``.

	The old email was titled "ToDo: CRM-OPP-2026-00187 [For Opportunity CRM-OPP-2026-00187]" and its
	button opened the ToDo form, where the record you were actually assigned to is a link at the
	bottom. Since v1.739.0 ``url`` follows the rule every assignment link shares
	(``assignment_alerts.link``): a Task or a maintenance visit opens the record, where the
	"Assigned to you" banner waits with Done, Snooze, Reassign and Reply; anything else opens the
	ToDo, which now leads with the same strip and a card for its record. ``button`` is the button's
	words ("OPEN TASK", "OPEN TO-DO"). The message is rendered once for every recipient, so the
	link is chosen for the assignee. ``due`` is ``None`` when the ToDo's date is only the day it was
	made (``task_enhancements/assignments.due_date``). Degrades to the bare names rather than
	raising, because Notification.send() turns a raise into a dropped email.
	"""
	from erpnext_enhancements.task_enhancements import assignment_alerts, assignments

	ref_type, ref_name = doc.get("reference_type"), doc.get("reference_name")
	# A visit's title is its number and its project's name (v1.903.0), not the number alone.
	title = record_title(ref_type, ref_name) if ref_type and ref_name else None
	try:
		target = assignment_alerts.link(doc)
		url, button_label = target["url"], target["label"].upper()
	except Exception:
		url = frappe.utils.get_url_to_form("ToDo", doc.get("name"))
		button_label = frappe._("Open to-do").upper()
	ask = assignments.the_ask(doc.get("description"), ref_type, ref_name)
	body = assignments.paragraphs(doc.get("description")) if ask else ""
	label = frappe._(ref_type) if ref_type else None
	due = assignments.due_date(doc.get("date"), doc.get("creation"))
	return {
		"subject": assignments.email_subject(title, ask, label),
		"title": title or assignments.truncate(ask, 80) or frappe._("New to-do"),
		"record": f"{label} {ref_name}" if ref_type and ref_name else None,
		"ask": ask,
		"body": body,
		"due": frappe.utils.formatdate(due) if due else None,
		"url": url,
		"button": button_label,
	}
