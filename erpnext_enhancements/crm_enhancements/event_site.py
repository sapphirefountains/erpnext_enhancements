"""Water Source and Electricity Source on an event Opportunity, and the rule that requires them.

The operations manager, 2026-12-14: an event Opportunity says where the event crew fills the
fountain and where it plugs in, from the day the event is sold, and both reach the Project the
crew works from (``project_copy.DIRECT``), its form and its printed brief
(``project_enhancements/project_brief._events_blocks``). An **event** Opportunity is one whose Value
Stream (``custom_value_stream``) includes **Events**: the same test that shows the form's Events
sections (``public/js/crm_enhancements/opportunity_migrated_scripts.js``) and offers the guided
flow's Events steps (``form_kit/config/opportunity.py``). Opportunity Type is hidden and unused.

**Where they are required** (:func:`required`): while the deal is an event, is not Lost and has no
Project yet. A Lost deal never reaches a crew; once the Project exists the crew reads the Project's
own copy, which the project manager corrects there, so asking the converted deal would change
nothing anyone reads.

**How, in two halves, and why not a plain ``reqd``.**

* **In the browser**, by the fields' ``mandatory_depends_on`` (:data:`REQUIRED_WHEN`), which is not
  enforced the same way everywhere:

  - the **Desk form** refuses to save while it holds and either field is blank, new deals and old
    alike: the six event deals on production that were open or won without a Project on 2026-12-14
    ask for both on their next edit in the form;
  - the **guided page and the board's quick add** check it only when they **create** a deal
    (``public/js/form_kit/ui/editor.js`` ``required_now``), naming the missing fields before
    anything is sent. Once the deal exists their edits go out through the autosave queue, which
    checks no requirement, so an old event deal edited there, or moved on the board, saves without
    them; the fields still show the required asterisk.
* **On the server**, by :func:`require_on_save` (``validate``), which refuses only a save that
  **opens** the gap (:func:`opened_gaps`): a new event deal without them, a deal that becomes an
  event deal in this save, or a value cleared in this save. Frappe 16.63 never evaluates
  ``mandatory_depends_on`` on the server (``Document._get_missing_mandatory_fields`` reads ``reqd``
  alone), so without this half an API or assistant create would skip the rule.

What the server half lets through on purpose, each one a path a plain ``reqd`` would break:

* a save of an existing event deal that already lacked them and clears nothing: a board move,
  ERPNext's Declare Lost (which saves the whole document), the Project-creation job's link back,
  the Closed Won popup's "No". ERPNext's Quotation and Sales Order status writes go through
  ``db_set`` and never reach ``validate`` at all;
* server code acting on its own authority (``flags.ignore_permissions``: the fountain-move
  conversion; the maintenance follow-up and service-call intake are Service deals anyway) and a
  save that asked to skip required fields (``flags.ignore_mandatory``);
* a deleted deal brought back from Deleted Document. Frappe's ``restore`` re-inserts it, so it looks
  new, but sets ``flags.from_restore`` first (read at the v16.63.2 tag); it comes back as it was
  rather than being refused with no form to add the fields in;
* imports, migrate, patches, installs and the setup wizard.

The halves must agree: :data:`REQUIRED_WHEN` is :func:`required` written for the browser, and
``tests/test_event_site_fields.py`` holds the fixtures to these strings and the rule to its cases.

Defensive like every doc_event here: ``doc_events`` fire during ERPNext's own test bootstrap,
before this app's Custom Fields exist, so without the fields on the meta it does nothing.
"""

import frappe
from frappe import _

#: The value stream that makes an Opportunity an event, and the Table MultiSelect that holds it.
EVENTS = "Events"
STREAMS_FIELD = "custom_value_stream"
STREAM_ROW_FIELD = "value_stream"

#: The two fields, the same fieldnames on Opportunity and Project, with their labels.
WATER = "custom_water_source"
POWER = "custom_electricity_source"
FIELDS = (WATER, POWER)
LABELS = {WATER: "Water Source", POWER: "Electricity Source"}

#: Their section and column break, placed right after the Events Scope on both doctypes: the
#: Scope tab, since where the crew fills up and plugs in is part of what was sold. They sat at the
#: end of the Events Schedule on the Schedule tab until the operations review of 2026-12-17.
SECTION = "custom_event_site_section"
COLUMN = "custom_event_site_column"
AFTER = "custom_rent_deliverables"

_EVENT_JS = "(doc.custom_value_stream || []).some((row) => row.value_stream === 'Events')"

#: ``depends_on`` of the Opportunity section and fields: shown on an event deal.
SHOWN_WHEN = f"eval:{_EVENT_JS}"
#: ``mandatory_depends_on`` of the two Opportunity fields: :func:`required`, for the browser.
REQUIRED_WHEN = f"eval:{_EVENT_JS} && doc.status !== 'Lost' && !doc.custom_created_project"
#: ``depends_on`` of the Project section: an Events job by stage or by stream, or one that holds a
#: value (a Build job whose deal also sold an event keeps what the deal said).
PROJECT_SHOWN_WHEN = (
	"eval:doc.project_type === 'Events' || "
	f"{_EVENT_JS} || !!doc.custom_water_source || !!doc.custom_electricity_source"
)

#: Stages where the fields are never required.
EXEMPT_STATUSES = frozenset({"Lost"})


def _blank(value):
	return not str(value or "").strip()


def is_event(doc):
	"""Whether ``doc`` (a Document or a dict) has the Events value stream."""
	if doc is None:
		return False
	for row in doc.get(STREAMS_FIELD) or []:
		value = row.get(STREAM_ROW_FIELD) if hasattr(row, "get") else None
		if str(value or "").strip() == EVENTS:
			return True
	return False


def required(doc):
	"""Whether the two fields are required on ``doc``: an event deal, not Lost, with no Project."""
	if not is_event(doc):
		return False
	if (doc.get("status") or "") in EXEMPT_STATUSES:
		return False
	return _blank(doc.get("custom_created_project"))


def missing(doc):
	"""The required fields ``doc`` leaves blank, in form order. Empty when nothing is required."""
	if not required(doc):
		return []
	return [fieldname for fieldname in FIELDS if _blank(doc.get(fieldname))]


def opened_gaps(doc, before, is_new):
	"""The fields this save leaves blank that the server refuses: only a gap the save opened.

	``before`` is the stored record (``doc.get_doc_before_save()``), ``None`` for a new one. A new
	event deal must carry both; a deal that becomes an event deal in this save must too; otherwise
	only a field this save cleared counts, so a save of an old deal that already lacked them, such as
	a status change, goes through. An existing record with no stored copy to compare is let through.
	"""
	gaps = missing(doc)
	if not gaps:
		return []
	if is_new:
		return gaps
	if before is None:
		return []
	if not is_event(before):
		return gaps
	return [fieldname for fieldname in gaps if not _blank(before.get(fieldname))]


def _bulk_context():
	flags = frappe.flags
	return bool(
		flags.in_import or flags.in_migrate or flags.in_patch or flags.in_install or flags.in_setup_wizard
	)


def _has_fields(doc):
	try:
		meta = frappe.get_meta(doc.doctype)
	except Exception:
		return False
	return all(meta.has_field(fieldname) for fieldname in FIELDS)


def require_on_save(doc, method=None):
	"""``Opportunity.validate``: refuse a person's save that leaves an event deal without its water or
	electricity source, when this save is what opened the gap. See the module docstring."""
	flags = doc.flags
	if flags.ignore_mandatory or flags.ignore_permissions or flags.from_restore or _bulk_context():
		return
	if not _has_fields(doc):
		return
	is_new = doc.is_new()
	before = None if is_new else doc.get_doc_before_save()
	gaps = opened_gaps(doc, before, is_new)
	if not gaps:
		return
	frappe.throw(
		_(
			"An event opportunity needs {0}: they tell the event crew where to fill the fountain and "
			"where to plug in, and they are copied to the project. If the venue has not said yet, "
			"write who to ask."
		).format(_(" and ").join(frappe.bold(_(LABELS[fieldname])) for fieldname in gaps)),
		title=_("Water and power for the event"),
	)
