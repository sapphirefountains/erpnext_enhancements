# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The email editor (v1.933.0): the Desk page ``email-editor`` edits a template in place.

The person who maintains the email templates is not expected to read HTML. The page shows an Email
Template (a personal 1-on-1 or library template) or a campaign (a Newsletter) as the email it is, and
lets them change the words, swap a picture by uploading another, and save. This module is everything
the page asks the server; ``email_markup.py`` turns the template's source into the editor's markup and
back, and says why that is safe.

What it is careful about:

* **What the person sees is what is sent.** A campaign is edited inside ``email_style.wrap``, the
  shell every campaign email goes out in, with its stripe, tagline and footer; a personal template
  inside a letter drawn in Gmail's own type, where it is sent from. *Preview* is not an imitation: a
  campaign goes through ``sending.render_for`` exactly as *Send a test to me* does, and a personal
  template through ``addon_templates.render_record``, the code the Gmail add-on inserts with. Neither
  sends anything or saves anything.
* **Placeholders come back byte for byte, or nothing is saved.** ``email_markup`` carries each one
  through the browser encoded, and the page checks the round trip when a template opens (``check``),
  so a template the browser would rearrange opens read-only rather than being saved changed. After the
  save, the placeholders as stored are compared again: frappe cleans a Text Editor or HTML Editor
  field on every save (``_sanitize_content``), and if the cleaning changed one the save is rolled back.
* **Saving is the record's own save** (``doc.save()``), as the person, with every rule that brings:
  write permission (on prod, Email Template is written by System Manager, Agent and Agent Manager, a
  Newsletter by Newsletter Manager), and a campaign's own rules (no content change once it is sending;
  a change to approved content takes the approval back). The page cannot widen any of them. A save
  is refused if someone else saved the template after it was opened.
* **Pictures are public, and only these.** An email client fetches a picture with no sign-in, so a
  picture uploaded here is a public File attached to its template. It is re-encoded on the way in:
  that drops the camera's metadata (a phone photo carries the place it was taken), turns it upright,
  and shrinks it to at most 1600 pixels wide. Nothing else in the app is made public by this, and the
  upload takes JPG, PNG and GIF only. A personal template takes no picture at all.
* **The preview applies field-level read permissions.** A personal template's record reaches it only
  through ``addon_templates.merge_fields``; a campaign's merge fields are the previewing person's own.
"""

import io
import re
import struct

import frappe
from frappe import _

from erpnext_enhancements import email_markup as markup
from erpnext_enhancements import email_style
from erpnext_enhancements.marketing.email_campaigns import rules

EDITABLE = ("Email Template", "Newsletter")
#: Field types frappe's save never cleans (``BaseDocument._sanitize_content``, frappe 16.63.2).
UNCLEANED_TYPES = ("Attach", "Attach Image", "Barcode", "Code", "JSON")
#: Record fields a personal template can be given from the editor's Insert menu.
FIELD_TYPES = ("Data", "Link", "Select", "Small Text", "Date", "Datetime", "Int", "Phone", "Dynamic Link")

#: Where the page puts the editable body in a frame.
SLOT = '<div class="eedit-slot"></div>'
#: A personal template is sent from Gmail, whose composer writes in Arial at its "Normal" size.
LETTER_FRAME = (
	'<div style="font-family:Arial,Helvetica,sans-serif;font-size:small;line-height:1.5;color:#222222;'
	'padding:28px 32px;max-width:720px">' + SLOT + "</div>"
)
#: The campaign shell's text column: 840 pixels at most, less 32 on each side (``_shell.html``).
COLUMN = 776

MAX_UPLOAD = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_WIDTH = 1600
MAX_GIF = 3 * 1024 * 1024
#: Every frame of a GIF together, counted as each frame is read: an animation is decoded whole to be
#: written again, at four bytes a pixel, so this is about 120 MB. A 600 by 400 animation of 100 frames
#: is 24 million.
MAX_GIF_PIXELS = 30_000_000
#: Frames in one GIF. An email animation runs to a few dozen; 300 is ten seconds at 30 a second. Without
#: a cap, a 3 MB GIF of 1 by 1 frames holds 125,000 of them, and reading them all takes seconds of CPU.
MAX_GIF_FRAMES = 300
#: The longest a GIF written again may play, in milliseconds: the most one frame's delay can hold
#: (65,535 hundredths of a second). Pillow merges frames that follow each other unchanged and adds up
#: their delays, and a sum past this cannot be written (``_gif_again``).
MAX_GIF_DURATION = 655_350
#: What a GIF written again keeps of what it read: what plays it, nothing that describes it.
GIF_KEPT = ("duration", "transparency", "background", "loop")
#: The Pillow releases, as (major, minor), whose GIF reading ``_gif_canvases`` copies and was checked
#: against: 13.0, which frappe 16.63.2 pins, and 12.3. frappe's updates can move Pillow, and a release
#: that finds frames differently would let a GIF past the measuring that Pillow then reads as larger.
#: Add one only after reading its ``GifImagePlugin._open``/``_seek`` and running the editor's tests on it.
GIF_PILLOW = frozenset({(12, 3), (13, 0)})
PICTURE_FORMATS = {"JPEG": "jpg", "PNG": "png", "GIF": "gif"}


# ------------------------------------------------------------------------------- the record


def _record(doctype, name, ptype):
	"""The template, after the DocType check, then existence, then the record's own permission: asked
	in any other order, a refusal tells the caller whether a name exists."""
	if doctype not in EDITABLE or not isinstance(name, str) or not name:
		frappe.throw(_("The email editor opens Email Templates and campaigns only."))
	if not frappe.has_permission(doctype, ptype):
		raise frappe.PermissionError(_("You cannot open that template."))
	if not frappe.db.exists(doctype, name):
		frappe.throw(_("That template is not in ERPNext any more."), frappe.DoesNotExistError)
	doc = frappe.get_doc(doctype, name)
	doc.check_permission(ptype)
	return doc


def _target(doc):
	"""``(fieldname, layout)``: the field the editor edits and how it is shown, ``"letter"`` for an
	Email Template and ``"campaign"`` for a Newsletter."""
	if doc.doctype == "Email Template":
		return ("response_html" if doc.get("use_html") else "response"), "letter"
	content_type = doc.get("content_type") or "Rich Text"
	if content_type == "Markdown":
		frappe.throw(
			_(
				"This campaign is written in Markdown. Switch its content type to Rich Text or HTML in the "
				"form to use the email editor."
			)
		)
	return ("message_html" if content_type == "HTML" else "message"), "campaign"


def _sanitized(doc, field):
	"""Whether frappe cleans ``field`` on every save, by its own rule."""
	df = doc.meta.get_field(field)
	return bool(df) and not df.get("ignore_xss_filter") and df.get("fieldtype") not in UNCLEANED_TYPES


def _locked(doc):
	"""Why ``doc`` opens read-only, or ``None``."""
	if not doc.has_permission("write"):
		return _("You can read this template but not change it. Ask the operations manager for access.")
	# A campaign that has started sending has fixed content (``rules.edit_problem``): Sending, Sent and
	# Stopped, and from v1.932.0 also Paused for a new approval, or approved again to resume.
	if doc.doctype == "Newsletter" and rules.started(doc):
		status = rules.status_of(doc)
		if status == rules.APPROVED:
			return _(
				"This campaign has started sending, so its content can no longer change. Duplicate it in the "
				"form to send a changed copy."
			)
		return _(
			"This campaign is {0}, so its content can no longer change. Duplicate it in the form to send a "
			"changed copy."
		).format(_(status).lower())
	return None


def _notes(doc):
	notes = []
	if doc.doctype == "Newsletter" and rules.status_of(doc) == rules.APPROVED and not rules.started(doc):
		notes.append(_("This campaign is approved. Saving a change takes the approval back."))
	return notes


def _draw(construct):
	"""The HTML a block component with plain arguments draws, for its chip; ``None`` when it cannot.

	``frappe.render_template`` reports a template it cannot render through ``frappe.throw``, which
	queues a message for the browser before it raises; caught here, that message would still open a
	red dialog over the editor. So what a failed draw queued is taken back out."""
	log = getattr(getattr(frappe, "local", None), "message_log", None)
	queued = len(log) if isinstance(log, list) else None
	try:
		return frappe.render_template(construct, {}, is_path=False)
	except Exception:
		if queued is not None:
			del log[queued:]
		return None


def _frame(doc, layout):
	"""The email around the editable body, with ``SLOT`` where the body goes."""
	if layout == "letter":
		return LETTER_FRAME
	from erpnext_enhancements.marketing.email_campaigns import rules, sending

	values = sending.settings()
	return email_style.wrap(
		SLOT,
		tagline=True,
		pillar=rules.pillar_key(doc.get("custom_pillar")),
		# The notice everyone but a Subscribed person gets; the link goes nowhere in the editor.
		campaign={
			"notice": rules.ad_notice(values.get("advertisement_notice"), None),
			"unsubscribe_url": "#",
		},
	)


def _placeholders(layout):
	rows = markup.CAMPAIGN_PLACEHOLDERS if layout == "campaign" else markup.LETTER_PLACEHOLDERS
	return [{"label": label, "source": source} for label, source in rows]


def _fields(doc):
	"""The record fields a personal template can name: its reference DocType's plain fields that the
	person may read, field-level permission included."""
	reference = doc.get("reference_doctype") if doc.doctype == "Email Template" else None
	if not reference or not frappe.has_permission(reference, "read"):
		return []
	meta = frappe.get_meta(reference)
	try:
		levels = set(meta.get_permlevel_access("read")) or {0}
	except Exception:
		levels = {0}
	fields = [
		{"fieldname": df.fieldname, "label": _(df.label or df.fieldname), "fieldtype": df.fieldtype}
		for df in meta.fields
		if df.fieldname
		and df.fieldtype in FIELD_TYPES
		and not df.get("hidden")
		and (df.get("permlevel") or 0) in levels
	]
	return sorted(fields, key=lambda f: f["label"].lower())


def _record_doctypes(doc, layout):
	if layout != "letter":
		return []
	from erpnext_enhancements.crm_enhancements import addon_templates

	reference = doc.get("reference_doctype")
	return [reference] if reference else list(addon_templates.OPEN_DOCTYPES)


def _offered(construct, doc, layout):
	"""Whether the editor itself offers ``construct``: a placeholder from the layout's list, a button it
	writes (campaigns), or a field of the template's record the person may read (personal templates)."""
	if construct in {p["source"] for p in _placeholders(layout)}:
		return True
	if layout == "campaign":
		button = markup.describe(construct).get("button")
		if not button:
			return False
		try:
			return markup.button_source(button["url"], button["label"], button.get("tone")) == construct
		except markup.MarkupRefused:
			return False
	return construct in {markup.field_source(f["fieldname"], f["fieldtype"]) for f in _fields(doc)}


def _not_a_file_name(text, what, title):
	"""Refuse ``text`` that frappe would take for the name of a file rather than render.

	frappe 16.63.2's ``render_template`` asks ``guess_is_path`` before it looks at ``is_path``: one line
	with a dot, ending in ``.html``, ``.txt``, ``.md`` or one of six other template endings, is read as
	a file in an app (``rules.looks_like_a_file_name``). A subject or body like that would not be sent
	as written, so it is not saved, and Preview does not render it."""
	if rules.looks_like_a_file_name(text):
		frappe.throw(_(rules.FILE_NAME_PROBLEM.format(what, str(text).rsplit(".")[-1])), title=title)


def _source_of(markup_html, doc, layout, stored):
	"""The template source for the page's markup, or a refusal the person can read.

	A placeholder the stored template does not have must be one the editor offers. The page only ever
	inserts those, so another one came in some other way (a chip pasted from another page carries
	whatever code it was given), and the person never chose it."""
	try:
		source = markup.to_source(markup_html or "")
	except markup.MarkupRefused as exc:
		frappe.throw(exc.message, title=_("Not saved"))
	foreign = [c for c in markup.added(stored, source) if not _offered(c, doc, layout)]
	if foreign:
		frappe.throw(
			_(
				"The email has a placeholder the editor did not make ({0}). Remove it, and use Insert to add "
				"placeholders."
			).format(frappe.utils.escape_html(markup._short(foreign[0], 60))),
			title=_("Not saved"),
		)
	problem = markup.syntax_problem(source, frappe.get_jenv())
	if problem:
		frappe.throw(
			_(
				"The placeholders no longer fit together ({0}). A start such as “If … ▸” needs its “◂ End of "
				"if”. Undo the last change, or reload the page."
			).format(problem),
			title=_("Not saved"),
		)
	_not_a_file_name(source, "content", _("Not saved"))
	return source


_SPACES = re.compile(r"\s+")


def _tidy_subject(subject):
	"""``subject`` on one line: each run of spaces and line breaks between placeholders made one space,
	and each placeholder kept exactly as written. Tidying inside one would make it another placeholder
	(``{{  doc.name }}`` is not ``{{ doc.name }}`` to ``markup.added``), and a stored subject would then
	be refused unchanged. Raises ``MarkupRefused`` for a placeholder that never closes."""
	out, last = [], 0
	for start, end in markup.constructs(subject):
		out.append(_SPACES.sub(" ", subject[last:start]))
		out.append(subject[start:end])
		last = end
	out.append(_SPACES.sub(" ", subject[last:]))
	return "".join(out).strip()


def _subject_of(subject, doc, layout, title):
	"""The posted subject, spaces tidied (``_tidy_subject``), or a refusal: the body's rule
	(``_source_of``) applied to it.

	The subject is rendered as a template like the body, so a placeholder the stored subject does not
	have must be one the editor offers, and the whole of it must be one Jinja can read. Preview applies
	it too, so what it renders is never more than what is stored plus what the editor offers."""
	try:
		subject = _tidy_subject(str(subject))
		foreign = [c for c in markup.added(doc.get("subject") or "", subject) if not _offered(c, doc, layout)]
	except markup.MarkupRefused as exc:
		frappe.throw(exc.message, title=title)
	if foreign:
		frappe.throw(
			_(
				"The subject has a placeholder the editor did not make ({0}). Remove it, or keep the "
				"subject's placeholders as they were."
			).format(frappe.utils.escape_html(markup._short(foreign[0], 60))),
			title=title,
		)
	problem = markup.syntax_problem(subject, frappe.get_jenv())
	if problem:
		frappe.throw(_("The subject's placeholders do not fit together ({0}).").format(problem), title=title)
	_not_a_file_name(subject, "subject", title)
	return subject


def _refuse(problems):
	if problems:
		frappe.throw("<br>".join(frappe.utils.escape_html(p) for p in problems), title=_("Not saved"))


# ------------------------------------------------------------------------------- the endpoints


@frappe.whitelist(methods=["GET"])
def catalogue():
	"""The templates and campaigns the person can open, for the page's first screen."""
	out = {"templates": [], "campaigns": [], "can_write": {}}
	if frappe.has_permission("Email Template", "read"):
		out["templates"] = frappe.get_list(
			"Email Template",
			fields=["name", "subject", "reference_doctype", "modified"],
			order_by="name asc",
			limit_page_length=500,
		)
		out["can_write"]["Email Template"] = bool(frappe.has_permission("Email Template", "write"))
	if frappe.db.exists("DocType", "Newsletter") and frappe.has_permission("Newsletter", "read"):
		fields = ["name", "subject", "content_type", "modified"]
		if frappe.get_meta("Newsletter").has_field("custom_campaign_status"):
			fields.append("custom_campaign_status")
		out["campaigns"] = frappe.get_list(
			"Newsletter", fields=fields, order_by="modified desc", limit_page_length=200
		)
		out["can_write"]["Newsletter"] = bool(frappe.has_permission("Newsletter", "write"))
	return out


@frappe.whitelist(methods=["GET"])
def load(doctype=None, name=None):
	"""Everything the page needs to show one template: the frame, the editable body as the editor's
	markup, and why it opens read-only when it does (``locked``: no permission or a campaign already
	going out; ``problem``: a template the editor cannot carry, edited in the form instead)."""
	doc = _record(doctype, name, "read")
	field, layout = _target(doc)
	source = doc.get(field) or ""
	design = None
	problem = markup.syntax_problem(source, frappe.get_jenv())
	if problem:
		problem = _(
			"This template has an error the editor cannot work around ({0}). Fix it in the form."
		).format(problem)
	else:
		try:
			design = markup.to_design(source, preview=_draw)
		except markup.MarkupRefused as exc:
			problem = exc.message
	return {
		"doctype": doc.doctype,
		"name": doc.name,
		"subject": doc.get("subject") or "",
		"layout": layout,
		"field": field,
		"sanitized": _sanitized(doc, field),
		"modified": str(doc.modified),
		"frame": _frame(doc, layout),
		"slot": SLOT,
		"design": design,
		"problem": problem,
		"locked": _locked(doc),
		"notes": _notes(doc),
		"placeholders": _placeholders(layout),
		"fields": _fields(doc),
		"pictures": layout == "campaign",
		"column": COLUMN,
		"record_doctypes": _record_doctypes(doc, layout),
	}


@frappe.whitelist(methods=["POST"])
def check(doctype=None, name=None, html=None):
	"""Whether the browser's markup of the template, as it opened and before any edit, turns back into
	the stored source. Called once when the page opens a template; ``ok: false`` opens it read-only."""
	doc = _record(doctype, name, "read")
	field, _layout = _target(doc)
	try:
		returned = markup.to_source(html or "")
	except markup.MarkupRefused as exc:
		return {"ok": False, "why": exc.message}
	ok, why = markup.same_meaning(doc.get(field) or "", returned)
	return {"ok": ok, "why": why}


@frappe.whitelist(methods=["POST"])
def make_chip(doctype=None, name=None, kind=None, source=None, url=None, label=None, fieldname=None):
	"""The markup of a placeholder, a button or a record field the person is inserting. Only the
	editor's own offers are accepted: a placeholder from the layout's list, a button whose link is a web,
	email or phone link, a field of the template's record that the person may read."""
	doc = _record(doctype, name, "read")
	_field, layout = _target(doc)
	try:
		if kind == "placeholder":
			if source not in {p["source"] for p in _placeholders(layout)}:
				frappe.throw(_("That placeholder is not one the editor offers."))
			construct = source
		elif kind == "button" and layout == "campaign":
			construct = markup.button_source(url, label)
		elif kind == "field" and layout == "letter":
			known = {f["fieldname"]: f for f in _fields(doc)}
			if fieldname not in known:
				frappe.throw(_("That field is not one this template's record has."))
			construct = markup.field_source(fieldname, known[fieldname]["fieldtype"])
		else:
			frappe.throw(_("That cannot be inserted here."))
	except markup.MarkupRefused as exc:
		frappe.throw(exc.message)
	design = markup.to_design(construct, preview=_draw)
	return {"source": construct, "html": design["html"], "previews": design["previews"]}


@frappe.whitelist(methods=["POST"])
def preview(
	doctype=None, name=None, html=None, subject=None, record_doctype=None, record_name=None, sign_off=None
):
	"""The template as it would be sent, with the page's unsaved changes: ``{"subject", "html", "as"}``.
	Nothing is saved and nothing is sent. A campaign is rendered for the person previewing, as *Send a
	test to me* would send it; a personal template against the record they pick."""
	doc = _record(doctype, name, "read")
	field, layout = _target(doc)
	doc.set(field, _source_of(html, doc, layout, doc.get(field) or ""))
	if isinstance(subject, str):
		doc.subject = _subject_of(subject, doc, layout, _("Not shown"))
	else:
		# The stored subject is rendered as it stands (a letter's through ``get_formatted_email``), so the
		# same rule holds for it.
		_not_a_file_name(doc.get("subject") or "", "subject", _("Not shown"))
	if layout == "campaign":
		return _campaign_preview(doc)
	return _letter_preview(doc, record_doctype, record_name, sign_off)


def _campaign_preview(doc):
	from erpnext_enhancements.marketing.email_campaigns import consent, rules, sending

	email = rules.normalize_email(frappe.db.get_value("User", frappe.session.user, "email") or "")
	if not email:
		frappe.throw(_("Your user has no email address, so there is nobody to show the campaign as."))
	person = consent.people([email]).get(email)
	consent_value = rules.consent_of(consent.records_for([email]).get(email, []))
	subject, html = sending.render_for(doc, email, person, consent_value, sending.settings())
	return {"subject": subject, "html": html, "as": email}


def _letter_preview(doc, record_doctype, record_name, sign_off):
	from erpnext_enhancements.crm_enhancements import addon_templates
	from erpnext_enhancements.crm_enhancements import email_capture as capture

	try:
		out = addon_templates.render_record(
			doc, frappe.session.user, record_doctype or None, record_name or None, sign_off
		)
	except capture.CaptureRefused as exc:
		frappe.throw(exc.message)
	return {"subject": out["subject"], "html": LETTER_FRAME.replace(SLOT, out["html"]), "as": record_name}


@frappe.whitelist(methods=["POST"])
def save(doctype=None, name=None, html=None, subject=None, modified=None):
	"""Save the edited body (and subject) through the record's own save, as the person.

	Refused when the template changed since it was opened (``modified``), when a placeholder was broken,
	or when a placeholder would not survive the field's cleaning; rolled back when the save changed one
	all the same. Returns the saved template's markup, so the page carries on from what was stored."""
	doc = _record(doctype, name, "write")
	locked = _locked(doc)
	if locked:
		frappe.throw(locked, title=_("Not saved"))
	field, layout = _target(doc)
	if str(doc.modified) != str(modified or ""):
		frappe.throw(
			_(
				"Someone saved this template after you opened it, so your change was not saved. Copy what you "
				"wrote, reload the page, and make the change again."
			),
			title=_("Changed since you opened it"),
		)
	values = {field: _source_of(html, doc, layout, doc.get(field) or "")}
	if isinstance(subject, str):
		if not subject.strip():
			frappe.throw(_("The email needs a subject."), title=_("Not saved"))
		values["subject"] = _subject_of(subject, doc, layout, _("Not saved"))
	found = []
	for fieldname, value in values.items():
		found += markup.problems(value, _sanitized(doc, fieldname))
	_refuse(found)
	if all((doc.get(fieldname) or "") == value for fieldname, value in values.items()):
		# Nothing to save: no new version, no new modified stamp, no save hooks. The page also stops a
		# save with no changes, but a request can come from anywhere.
		return _state(doc, field)

	expected = {fieldname: markup.construct_texts(value) for fieldname, value in values.items()}
	doc.update(values)
	doc.save()
	changed = [f for f, texts in expected.items() if markup.construct_texts(doc.get(f) or "") != texts]
	if changed:
		frappe.db.rollback()
		frappe.throw(
			_(
				"Saving would have changed a placeholder, so nothing was saved. Ask for the template to be "
				"checked in the form."
			),
			title=_("Not saved"),
		)
	return _state(doc, field)


def _state(doc, field):
	"""What the page carries on from after a save: the template as stored."""
	return {
		"modified": str(doc.modified),
		"subject": doc.get("subject") or "",
		"design": markup.to_design(doc.get(field) or "", preview=_draw),
		"notes": _notes(doc),
	}


# ------------------------------------------------------------------------------- pictures


@frappe.whitelist(methods=["POST"])
def upload_image(doctype=None, name=None):
	"""A picture for a campaign, from the request's ``file``: re-encoded (``prepare_picture``) and kept
	as a public File attached to the campaign. ``{"file_url", "width", "height"}``."""
	doc = _record(doctype, name, "write")
	locked = _locked(doc)
	if locked:
		frappe.throw(locked)
	_field, layout = _target(doc)
	if layout != "campaign":
		frappe.throw(_("Personal templates are plain letters, so they take no pictures."))
	upload = frappe.request.files.get("file") if getattr(frappe, "request", None) else None
	if not upload:
		frappe.throw(_("Choose a picture to upload."))
	content = upload.stream.read(MAX_UPLOAD + 1)
	if len(content) > MAX_UPLOAD:
		frappe.throw(_("That picture is over 15 MB. Save a smaller copy and upload that."))
	data, extension, width, height = prepare_picture(content)
	saved = frappe.get_doc(
		{
			"doctype": "File",
			# A name of its own, not the uploaded one: a file name can carry a person's or a site's name,
			# and this File is public.
			"file_name": f"email-picture-{frappe.generate_hash(length=10)}.{extension}",
			"content": data,
			"is_private": 0,
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
			"folder": "Home",
		}
	).insert()
	return {"file_url": saved.file_url, "width": width, "height": height}


def prepare_picture(content):
	"""``(bytes, extension, width, height)`` of an uploaded picture as an email carries it.

	JPG and PNG are opened and written again, upright (the camera's rotation applied) and at most
	``MAX_WIDTH`` wide; writing again keeps no metadata, so a photo's location and camera details never
	reach a public file. A GIF is written again frame by frame (``_gif_again``), so it stays animated
	but carries only its frames and their timing, and is no larger than ``MAX_GIF``. A JPEG that also
	holds a second picture (MPO: many phone and camera photos) is a JPEG here; only its first picture is
	kept. Anything else is refused, in words a person can act on."""
	from PIL import Image, ImageOps, UnidentifiedImageError

	if content[:6] in (b"GIF87a", b"GIF89a"):
		if not _gif_reading_checked():
			frappe.throw(
				_(
					"GIFs cannot be uploaded until the editor has been checked against this server's updated "
					"picture library. Use a JPG or PNG for now, and tell whoever looks after ERPNext."
				)
			)
		# Measured from its own block headers before Pillow reads a frame (``_measure_gif``).
		if len(content) > MAX_GIF:
			frappe.throw(_("That GIF is over 3 MB, too heavy for an email. Use a shorter or smaller one."))
		gif_frames = _measure_gif(content)
	try:
		picture = Image.open(io.BytesIO(content))
		kind = "JPEG" if picture.format == "MPO" else picture.format
	except Image.DecompressionBombError:
		frappe.throw(_("That picture is too large to use. Save a smaller copy and upload that."))
	except (UnidentifiedImageError, OSError, ValueError):
		frappe.throw(_("That file is not a picture ERPNext can read. Upload a JPG, PNG or GIF."))
	if kind not in PICTURE_FORMATS:
		frappe.throw(
			_(
				"Emails show JPG, PNG and GIF pictures. Save this one as a JPG or PNG first (a phone photo in "
				"HEIC can be exported as JPG)."
			)
		)
	width, height = picture.size
	if width * height > MAX_PIXELS:
		frappe.throw(_("That picture is too large to use. Save a smaller copy and upload that."))
	if kind == "GIF":
		if len(content) > MAX_GIF:
			frappe.throw(_("That GIF is over 3 MB, too heavy for an email. Use a shorter or smaller one."))
		return _gif_again(picture, gif_frames), "gif", width, height
	try:
		picture.seek(0)  # an MPO's first picture; a no-op for anything else
		picture = ImageOps.exif_transpose(picture)
		if picture.width > MAX_WIDTH:
			picture = picture.resize(
				(MAX_WIDTH, max(1, round(picture.height * MAX_WIDTH / picture.width))),
				Image.Resampling.LANCZOS,
			)
		# Pillow writes some of what it read back out (a JPEG comment, XMP, a colour profile), and XMP
		# can hold the place a photo was taken. Only a palette PNG's transparency is kept.
		picture.info = {k: v for k, v in picture.info.items() if k == "transparency"}
		out = io.BytesIO()
		if kind == "JPEG":
			picture.convert("RGB").save(out, "JPEG", quality=82, optimize=True, progressive=True)
		else:
			if picture.mode not in ("RGB", "RGBA", "L", "LA", "P"):
				picture = picture.convert("RGBA")
			picture.save(out, "PNG", optimize=True)
	except (OSError, ValueError):
		frappe.throw(
			_("That picture could not be read all the way through. Save it again and upload the copy.")
		)
	return out.getvalue(), PICTURE_FORMATS[kind], picture.width, picture.height


def _gif_reading_checked():
	"""True when the installed Pillow is one ``_gif_canvases`` was checked against (``GIF_PILLOW``)."""
	import PIL

	parts = str(getattr(PIL, "__version__", "")).split(".")
	try:
		return (int(parts[0]), int(parts[1])) in GIF_PILLOW
	except (IndexError, ValueError):
		return False


class _GifBytes:
	"""A GIF's bytes read the way Pillow reads its file: ``read`` past the end gives what is left, and
	``data`` is ``GifImageFile.data``, one sub-block, or None at a zero length or the end."""

	def __init__(self, content, at):
		self.content, self.at = content, at

	def read(self, size):
		chunk = self.content[self.at : self.at + size]
		self.at += len(chunk)
		return chunk

	def data(self):
		size = self.read(1)
		if size and size[0]:
			return self.read(size[0])
		return None


def _gif_canvases(content):
	"""The canvas Pillow holds for each frame of a GIF, ``[(width, height), ...]``, read from the GIF's
	own bytes without decoding anything; at most ``MAX_GIF_FRAMES + 1``.

	A line-for-line copy of how Pillow 13.0's ``GifImageFile._open`` and ``_seek`` find each frame (frappe
	16.63.2 pins ``Pillow~=13.0.0``; 12.3 reads them the same way), quirks included, because a walk that
	reads the blocks more sensibly than Pillow does counts different frames from the ones Pillow then
	decodes. The quirks that matter: an extension whose first sub-block is empty has its terminator
	read as that sub-block, and the bytes after it read as more sub-blocks; on the first frame, a
	NETSCAPE2.0 block always has one more sub-block read after it, whatever it is; any byte that starts
	no block is skipped. A frame that reaches past the canvas makes it larger for that frame and every
	frame after it, and each frame kept is the whole canvas. Where Pillow would raise reading a frame
	(the bytes end inside it), the walk stops: Pillow reads nothing of that frame either, and
	``_gif_again`` refuses the GIF when Pillow's count differs. ``test_the_header_count_agrees_with_pillow``
	holds the two together."""
	if len(content) < 13:
		return []
	width, height = int.from_bytes(content[6:8], "little"), int.from_bytes(content[8:10], "little")
	flags = content[10]
	fp = _GifBytes(content, 13 + ((3 << ((flags & 7) + 1)) if flags & 0x80 else 0))
	canvases, offset, frame = [], 0, 0
	while len(canvases) <= MAX_GIF_FRAMES:
		if offset:  # past the last frame's picture data
			fp.at = offset
			while fp.data():
				pass
			offset = 0
		s = fp.read(1)
		if not s or s == b";":
			break
		interlace = None
		while True:
			if not s:
				s = fp.read(1)
			if not s or s == b";":
				break
			if s == b"!":
				s = fp.read(1)
				block = fp.data()
				if not s:
					return canvases  # Pillow: IndexError
				if s[0] == 249 and block is not None:
					if len(block) < 3 or (block[0] & 1 and len(block) < 4):
						return canvases  # Pillow: struct.error or IndexError
				elif s[0] == 254:
					while block:
						block = fp.data()
					s = b""
					continue
				elif s[0] == 255 and frame == 0 and block is not None:
					if block.startswith(b"NETSCAPE2.0"):
						block = fp.data()
				while fp.data():
					pass
			elif s == b",":
				s = fp.read(9)
				if len(s) < 9:
					return canvases  # Pillow: struct.error
				x0, y0 = int.from_bytes(s[0:2], "little"), int.from_bytes(s[2:4], "little")
				x1, y1 = x0 + int.from_bytes(s[4:6], "little"), y0 + int.from_bytes(s[6:8], "little")
				width, height = max(width, x1), max(height, y1)
				interlace = (s[8] & 64) != 0
				if s[8] & 128:
					fp.read(3 << ((s[8] & 7) + 1))
				if not fp.read(1):
					return canvases  # Pillow: IndexError
				offset = fp.at
				break
			s = b""
		if interlace is None:
			break
		canvases.append((width, height))
		frame += 1
	return canvases


def _measure_gif(content):
	"""Refuse a GIF whose frames would take too much memory or time to write again, before Pillow reads
	one. Pillow sizes the buffers for a frame, the one that clears a frame's area among them, when it
	moves to that frame, before the frame's size can be checked: a 76-byte GIF that declared a frame of
	13,300 by 13,300 took hundreds of megabytes that way. So the frames are counted and measured here,
	from the headers (``_gif_canvases``)."""
	too_large = _("That picture is too large to use. Save a smaller copy and upload that.")
	too_many = _("That GIF has too many frames to use. Use a shorter or smaller one.")
	canvases = _gif_canvases(content)
	if len(canvases) > MAX_GIF_FRAMES:
		frappe.throw(too_many)
	total = 0
	for width, height in canvases:
		if width * height > min(MAX_PIXELS, MAX_GIF_PIXELS):
			frappe.throw(too_large)
		total += width * height
		if total > MAX_GIF_PIXELS:
			frappe.throw(too_many)
	return len(canvases)


def _gif_again(picture, expected):
	"""A GIF written again from its frames, keeping only what plays it (``GIF_KEPT``).

	Kept as it was, a GIF would publish whatever it carries besides its frames: comment blocks,
	application blocks (XMP, which can say where and on what a picture was made) and any bytes after
	its end. Pillow writes back a comment it read, so each frame's details are cut to ``GIF_KEPT``
	before it is written.

	``expected`` is the count ``_measure_gif`` measured. Pillow counts frames without decoding them
	(``n_frames``); a GIF it counts differently is one the measuring did not read as Pillow will, so it
	is refused before any frame past the first is read."""
	from PIL import Image

	too_many = _("That GIF has too many frames to use. Use a shorter or smaller one.")
	unread = _("That picture could not be read all the way through. Save it again and upload the copy.")
	try:
		frames = getattr(picture, "n_frames", 1)
		if frames != expected:
			frappe.throw(unread)
		if frames > MAX_GIF_FRAMES or picture.width * picture.height * frames > MAX_GIF_PIXELS:
			frappe.throw(too_many)
		loop = picture.info.get("loop")
		copies, pixels = [], 0
		for index in range(frames):
			picture.seek(index)
			# The size the GIF declared when it was opened is not a limit: a later frame that reaches past
			# it makes the canvas larger (Pillow 12.3, and 13.0, which frappe 16.63.2 pins), and every
			# copy is the whole canvas. So each frame is counted at its own size before it is kept.
			width, height = picture.size
			pixels += width * height
			if width * height > MAX_PIXELS or pixels > MAX_GIF_PIXELS:
				frappe.throw(too_many)
			copy = picture.copy()
			copy.info = {k: v for k, v in picture.info.items() if k in GIF_KEPT}
			copies.append(copy)
		_cap_duration(copies)
		out = io.BytesIO()
		options = {"save_all": len(copies) > 1, "append_images": copies[1:]}
		if loop is not None:
			options["loop"] = loop
		copies[0].save(out, "GIF", **options)
	except Image.DecompressionBombError:
		# Pillow checks the larger canvas a later frame makes as it reads that frame.
		frappe.throw(_("That picture is too large to use. Save a smaller copy and upload that."))
	except (OSError, ValueError, EOFError, IndexError, OverflowError, struct.error):
		# IndexError and struct.error: Pillow reading a GIF whose bytes end inside a frame or a block.
		# OverflowError and struct.error: a delay too long for the GIF's two-byte field, should one get
		# past ``_cap_duration``.
		frappe.throw(unread)
	data = out.getvalue()
	if len(data) > MAX_GIF:
		frappe.throw(_("That GIF is over 3 MB, too heavy for an email. Use a shorter or smaller one."))
	return data


def _cap_duration(copies):
	"""Keep a GIF's frames' delays, together, within ``MAX_GIF_DURATION``.

	Pillow writes frames that follow each other unchanged as one, with their delays added up, into a
	two-byte field of hundredths of a second; two identical frames of the longest delay overflow it and
	the save raises. Within the cap no run of frames can, so a GIF that plays longer is shortened in
	proportion: nothing made for an email plays for ten minutes."""
	delays = [max(0, int(copy.info.get("duration") or 0)) for copy in copies]
	total = sum(delays)
	if total <= MAX_GIF_DURATION:
		return
	for copy, delay in zip(copies, delays, strict=True):
		if "duration" in copy.info:
			copy.info["duration"] = delay * MAX_GIF_DURATION // total
