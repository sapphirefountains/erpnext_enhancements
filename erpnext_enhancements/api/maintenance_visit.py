"""Backend for the Visit Wizard desk page (``/desk/visit-wizard``).

Three whitelisted endpoints drive the technician's guided visit flow:
:func:`get_visit_bootstrap` (load + first-open template instantiation),
:func:`save_visit` (step autosave with optimistic locking and a field
allowlist) and :func:`finish_visit` (workflow-aware finish). Since v1.917.0,
:func:`preview_apply_to_all` and :func:`apply_to_all` copy one water feature's work
done to the visit's other features (``sapphire_maintenance/apply_to_all.py``). Everything reads
and writes the ordinary **Sapphire Maintenance Record**, so the downstream
automation chain — Stock Entry, Timesheet, Warranty Claim, Sales Invoice,
next-visit scheduling — fires exactly as it does for the desk form.

All endpoints run with the session user's permissions (no
``ignore_permissions`` writes); the active "Sapphire Maintenance Workflow"
governs who may edit/advance which state, same as the desk form.
"""

import frappe
from frappe import _

# The unchecked builders: every endpoint here checks the visit itself first (_get_record).
from erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_record.sapphire_maintenance_record import (
    build_dashboard_context,
    build_visit_payload,
)

# A visit by its v1.610.0 name or the random one it had before (patches/rename_hash_named_visits.py).
from erpnext_enhancements.sapphire_maintenance.visit_names import current_visit_name

# Imports only frappe, like visit_names.
from erpnext_enhancements.sapphire_maintenance.item_sizes import size_choices

# Apply to all fountains (v1.917.0): the rules, which import nothing from frappe, and the note.
from erpnext_enhancements.sapphire_maintenance import apply_to_all as apply_to_all_rules
from erpnext_enhancements.sapphire_maintenance import apply_to_all_note

DOCTYPE = "Sapphire Maintenance Record"
# The state a technician's Finish moves a visit into. Kept in step with the record's
# REVIEW_STATE (not imported: several bench-free suites stub that module with only the two
# functions above).
REVIEW_STATE = "Pending Review"

# Wizard-writable fields. Anything else in a patch is silently dropped — the
# wizard never edits identity/scheduling fields, so the API doesn't accept
# them either.
ALLOWED_PARENT_FIELDS = {"visit_notes", "safety_acknowledged", "client_sign_off", "visit_date", "fountain_photo"}
ALLOWED_ROW_FIELDS = {
    "maintenance_results": {"selection", "answer", "other_details", "photo"},
    "chemistry_readings": {"reading_value", "notes", "photo"},
    "cleaning_tasks": {"is_done", "not_applicable", "notes", "photo"},
    # serial_no (v1.635.0): the feature tab it was added on; the record's validate clears one
    # the visit does not cover (sapphire_maintenance/follow_ups.py check_consumable_features).
    "consumables": {"item", "qty", "warehouse", "uom", "serial_no"},
    # v1.600.0. serial_no and source_question are set when the wizard adds the row; the
    # record's validate keeps serial_no on a feature the visit covers.
    "follow_ups": {"description", "item", "qty", "told", "photo", "serial_no", "source_question"},
}
# Tables that accept appended rows from the wizard (the "add other item" flow).
APPENDABLE_TABLES = {"consumables", "follow_ups"}

# "Do Visit Today" creates a record carrying this visit_label. A labelled visit
# is skipped by api.maintenance_scheduling.update_next_visit_dates, so pulling a
# future visit forward is an EXTRA one-off — the feature's regular
# next_visit_date is untouched and its originally scheduled visit still fires.
EXTRA_VISIT_LABEL = "Extra Visit"

# How far ahead get_upcoming_visits looks, and where it starts (just past the
# 7-day scheduler horizon, whose due visits already appear as drafts in the
# kiosk's "Today's Visits").
UPCOMING_WINDOW_DAYS = 30
UPCOMING_WINDOW_START_DAYS = 8
UPCOMING_LIMIT = 50

# How far back create_visit will accept a backfilled visit_date. A backfill is
# meant for "I forgot to fill the form in on Tuesday", not for reconstructing
# last season — and a mistyped year would otherwise roll the contract cadence
# to a nonsense date, since the roll-forward keys on visit_date. A visit with an
# older scheduled_visit_date may still be dated back to that day (checked_visit_date).
MAX_BACKFILL_DAYS = 60

PAYLOAD_TABLE_MAP = {
    "maintenance_results": "results",
    "chemistry_readings": "readings",
    "cleaning_tasks": "tasks",
    "consumables": "consumables",
}


def open_regular_draft(contract):
    """The open draft of a site's *regular* visit, or None.

    A regular visit is one with no ``visit_label``. A labelled draft (a
    Winterization or Seasonal Startup, a Chemistry Follow-Up, an Extra Visit) is
    a separate visit with its own template, so it never stands in for the
    regular one. Before v1.574.1 any open draft did: once Myers Mortuary's
    Winterization draft existed, "Log a visit" and the kiosk both opened it, and
    there was no way to start that day's regular visit. The scheduler
    (``tasks.predictive_maintenance_scheduling``) dedupes on the same filter.
    """
    return frappe.db.get_value(
        "Sapphire Maintenance Record",
        {"maintenance_contract": contract, "visit_label": ["is", "not set"], "docstatus": 0},
        "name",
    )


@frappe.whitelist()
def resolve_visit(name):
    """The current name of visit ``name`` (its own or a ``legacy_name``) if the user may read it.

    None for a visit that does not exist or that the user may not read, never an error: the
    Visit Wizard asks this about names kept on a phone, where "not found" is an answer.
    """
    current = current_visit_name(name)
    if not current or not frappe.has_permission(DOCTYPE, "read", doc=current):
        return None
    return current


def _get_record(record):
    # A visit renamed in v1.610.0 still opens, saves and finishes by its old name: a page
    # loaded before the deploy, or a save kept on a phone, carries the old one.
    doc = frappe.get_doc(DOCTYPE, current_visit_name(record) or record)
    doc.check_permission("read")
    return doc


def _clocked_into_project(user, project):
    """True if ``user``'s Employee has an Open/Paused Job Interval on ``project``.

    A technician has at most one active kiosk interval at a time, so this is a
    reliable "is actually on-site for this job" signal. Used to let a substitute
    who is covering a site take ownership of a visit pre-assigned (dispatched) to
    the site's default technician, so clock autofill and attribution follow the
    real performer rather than the planned one.
    """
    if not user or not project:
        return False
    employee = frappe.db.get_value("Employee", {"user_id": user}, "name")
    if not employee:
        return False
    return bool(frappe.db.exists("Job Interval", {
        "employee": employee,
        "project": project,
        "status": ["in", ["Open", "Paused"]],
    }))


def _claim_visit(doc):
    """Stamp the opening technician onto a draft visit when appropriate.

    ``technician`` drives clock autofill (``_job_interval``) and the kiosk
    Today's Visits key, so the person actually performing the work should own the
    record. A Maintenance User opener claims when the visit is unassigned, or —
    for a visit pre-dispatched to a site's default technician — when the opener is
    clocked into the project and that assigned technician is NOT (a substitute
    on-site takes over from an absent tech). A supervisor merely peeking (not
    clocked in) never claims, and an assigned tech actively clocked in is never
    displaced. Evaluated on every open (not just first instantiation) because a
    substitute usually reads the site briefing before clocking in, then reopens
    after clock-in to take the visit.

    **A crew member** (P1.8: anyone on the visit's ``crew`` table may fill it in)
    claims under exactly the same rule, but the technician they take over from is
    not dropped from the visit: they **move into the crew**, in the claimer's
    place, so nobody silently falls off a visit they were booked on. Their
    assignments need no change (both already hold one), and their digest stamps
    swap with their places so the morning SMS stays at most once per person.

    Returns the previously-assigned technician (``str``) when a substitute from
    outside the crew displaced them, so the caller re-points that technician's
    dispatch assignment (after saving); ``""`` when ``technician`` changed with no
    assignment to move (an unassigned draft, or a crew member's claim); else
    ``None``. Consumable warehouses need no realignment here: approval issues no
    stock (v1.594.0), so a row's warehouse is informational.
    """
    from erpnext_enhancements.sapphire_maintenance.visit_crew import crew_users

    user = frappe.session.user
    if doc.technician == user or "Maintenance User" not in frappe.get_roles():
        return None
    on_crew = user in crew_users(doc)
    if not doc.technician:
        doc.technician = user
        if on_crew:
            _take_crew_place(doc, user, None)
        return ""  # was unassigned — no prior owner / assignment to move
    if _clocked_into_project(user, doc.project) and not _clocked_into_project(doc.technician, doc.project):
        prior = doc.technician
        doc.technician = user
        if on_crew:
            _take_crew_place(doc, user, prior)
            return ""
        return prior
    return None


def _take_crew_place(doc, user, prior):
    """``user`` (on the crew) became the technician: swap them with ``prior`` in the crew.

    The claimer's crew row goes; ``prior`` (the technician they displaced, if any)
    joins the crew with the visit's length (blank hours) — the claimer's own row
    hours described the claimer, not them. Digest stamps travel with the people:
    ``prior`` keeps the record's "technician digest sent" date on their new row,
    and the record takes the claimer's, so a same-day re-run of the digest texts
    neither of them twice.
    """
    rows = list(doc.get("crew") or [])
    mine = next((row for row in rows if row.get("user") == user), None)
    claimer_stamp = mine.get("digest_sent_on") if mine is not None else None
    if mine is not None:
        doc.remove(mine)
    if prior and prior not in [row.get("user") for row in doc.get("crew") or []]:
        doc.append(
            "crew",
            {
                "user": prior,
                "full_name": frappe.db.get_value("User", prior, "full_name"),
                "hours": 0,
                "digest_sent_on": doc.get("dispatch_digest_sent_on"),
            },
        )
    doc.dispatch_digest_sent_on = claimer_stamp


def _reassign_todo(doc, prior):
    """Move the dispatch assignment (ToDo + share) from a displaced technician to
    the visit's new owner.

    Dispatch stamps the planned technician and a Frappe assignment at draft time
    (tasks._draft_maintenance_record); when a substitute takes over, the ToDo must
    follow or "assigned to me" / workload views keep listing the visit under the
    planned tech. Best-effort — a missing or duplicate assignment never blocks the
    open. Call AFTER doc.save() so the save can't clobber the ``_assign`` field
    these writes update.
    """
    from frappe.desk.form.assign_to import add as _assign_add
    from frappe.desk.form.assign_to import remove as _assign_remove

    try:
        _assign_remove(doc.doctype, doc.name, prior)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Maintenance dispatch reassign (remove) failed")
    try:
        _assign_add({
            "assign_to": [doc.technician],
            "doctype": doc.doctype,
            "name": doc.name,
            "description": _("Scheduled maintenance visit."),
        })
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Maintenance dispatch reassign (add) failed")


def checked_visit_date(value, scheduled=None):
    """The day a visit's work was done, checked. Today when ``value`` is empty.

    Never in the future, and at most :data:`MAX_BACKFILL_DAYS` back: the same rule whether
    the visit is started by Log a visit (:func:`create_visit`) or an existing draft is
    re-dated in the wizard (:func:`save_visit`).

    A visit with a ``scheduled`` date may always be dated on or after that day, however long
    ago it was. The window is for unscheduled work, where a mistyped year would roll the
    contract cadence to a nonsense date; a scheduled visit's own day is not a typo. Until
    v1.774.1 the window refused it: PRJ-00744-2026-V002, scheduled 96 days back, could only be
    dated on the desk form (the operations manager, 2026-11-02).

    A Maintenance Reviewer has no window: the desk form already lets them set any date, and
    the wizard now agrees with it. The future is refused for everyone.
    """
    from frappe.utils import add_days, getdate, nowdate

    today = getdate(nowdate())
    day = getdate(value) if value else today
    if day > today:
        frappe.throw(_("A visit cannot be logged for a future date."))
    if "Maintenance Reviewer" in frappe.get_roles():
        return day
    scheduled = getdate(scheduled) if scheduled else None
    if scheduled and scheduled < add_days(today, -MAX_BACKFILL_DAYS):
        if day < scheduled:
            from frappe.utils import formatdate

            frappe.throw(
                _("This visit was scheduled for {0}; you can date it any day from then to today.").format(
                    formatdate(scheduled)
                )
            )
        return day
    if day < add_days(today, -MAX_BACKFILL_DAYS):
        frappe.throw(
            _("A visit can only be backdated {0} days. Check the date, or ask a supervisor to enter it.").format(
                MAX_BACKFILL_DAYS
            )
        )
    return day


def _clear_clock_from_another_day(doc, day):
    """Drop clock times that fall on a different day from the visit's new date. True if any did.

    The wizard cannot enter clock times; the only way a draft gets them is the kiosk autofill
    (``_autofill_clock_in``), which stamps whatever interval is running when the form is
    opened. A technician filling in last Tuesday's form today, while clocked in somewhere,
    would otherwise carry today's times onto Tuesday's visit, and the timesheet built from
    them at submit would put the labor on the wrong day. With the times cleared a backfilled
    visit makes no timesheet, as one logged through Log a visit never did; the office enters
    the real times on the desk form if it wants one.
    """
    from frappe.utils import get_datetime, getdate

    if not day:
        return False
    stamps = [doc.get("clock_in_time"), doc.get("clock_out_time")]
    if not any(stamps) or all(getdate(get_datetime(stamp)) == getdate(day) for stamp in stamps if stamp):
        return False
    doc.clock_in_time = None
    doc.clock_out_time = None
    doc.paused_duration = 0
    return True


def _check_not_stale(doc, modified):
    """Optimistic lock: reject writes based on a version someone else replaced."""
    if modified and str(doc.modified) != str(modified):
        frappe.throw(
            _("This visit was changed elsewhere (e.g. on the desk form) since you loaded it. Reload to continue."),
            title=_("Visit Out of Date"),
        )


def _wizard_state(doc):
    """The slice of server truth the wizard re-syncs after every write."""
    return {
        "name": doc.name,
        "modified": str(doc.modified),
        "docstatus": doc.docstatus,
        "workflow_state": doc.get("workflow_state"),
        "completion_percent": doc.completion_percent,
        "has_out_of_range_readings": doc.has_out_of_range_readings,
        "visit_date": str(doc.visit_date) if doc.get("visit_date") else None,
        "readings": [
            {"name": row.name, "out_of_range": row.out_of_range}
            for row in doc.get("chemistry_readings", [])
        ],
    }


@frappe.whitelist()
def get_visit_state(record):
    """The visit as it stands, read-only, for the wizard's background sender (v1.596.0).

    Answers, photos and a Finish kept on a technician's phone are sent for visits nobody is
    looking at (``VisitWizard.sync_record``). That needs the rows and the version and nothing
    else. :func:`get_visit_bootstrap` would also instantiate a bare draft's template, claim
    the visit for the caller (``_claim_visit``), which must happen only when someone opens it,
    and compute the whole dashboard, on every retry. A missing or forbidden visit raises
    here as there (404 / 403), which the sender treats as "turned down", not "no signal".
    """
    doc = _get_record(record)
    doc.apply_fieldlevel_read_permissions()
    return {"record": doc.as_dict(), "state": _wizard_state(doc)}


@frappe.whitelist()
def get_visit_bootstrap(record):
    """Everything the wizard needs to render a visit in one round trip.

    Scheduler-drafted records arrive as bare headers; when the caller can
    write and the section tables are empty, the resolved template is
    instantiated **and saved** here so every row has a real ``name`` for
    :func:`save_visit` to patch (the desk form instantiates client-side
    instead — both go through ``build_visit_payload``).

    Returns:
        dict: {"record": full doc dict, "dashboard": on-site briefing
        (safety, access codes, contract context, trends; ``{}`` for a caller without one
        of the roles ``get_dashboard_context`` requires), "state": the
        :func:`_wizard_state` slice}.
    """
    doc = _get_record(record)

    dirty = False
    can_write = (
        doc.docstatus == 0
        and (doc.project or doc.maintenance_contract or doc.get("service_call"))
        and frappe.has_permission(doc.doctype, ptype="write", doc=doc)
    )

    # First open of a bare scheduler draft: instantiate the template's rows.
    if can_write and not any(doc.get(table) for table in PAYLOAD_TABLE_MAP):
        payload = build_visit_payload(
            project=doc.project,
            serial_no=doc.serial_no,
            maintenance_contract=doc.maintenance_contract,
            technician=doc.technician or frappe.session.user,
            visit_label=doc.visit_label,
            # The day the work is done decides which weekday lines it gets (v1.619.0).
            visit_date=doc.get("visit_date") or doc.get("scheduled_visit_date"),
            # A one-off job with no contract takes its template from the call (v1.778.0).
            service_call=doc.get("service_call"),
        )
        appended = 0
        for table, payload_key in PAYLOAD_TABLE_MAP.items():
            for row in payload.get(payload_key) or []:
                doc.append(table, row)
                appended += 1
        if appended:
            if payload.get("template"):
                doc.template = payload["template"]
            dirty = True

    # Ownership claim — see _claim_visit. Evaluated on every open of a writable
    # draft (not only at first instantiation), so a substitute who reads the
    # briefing before clocking in still claims when they reopen after clock-in.
    prior_tech = _claim_visit(doc) if can_write else None
    if prior_tech is not None:
        dirty = True

    if dirty:
        doc.save()

    # A substitute displacing a pre-assigned technician: move the dispatch ToDo
    # too (after save, so it isn't clobbered). An unassigned draft (prior "")
    # had no assignment, so there is nothing to move.
    if prior_tech:
        _reassign_todo(doc, prior_tech)

    # as_dict() does not strip permlevel fields; total_labor_cost is pay-derived (v1.542.0).
    # After the save on purpose: stripping first would save the field back as null.
    doc.apply_fieldlevel_read_permissions()

    return {
        "record": doc.as_dict(),
        # With the record: the "Last visit here" card on the Safety step (v1.596.0). Only for the
        # roles the briefing endpoint (get_dashboard_context) answers; reading the visit is wider.
        "dashboard": build_dashboard_context(doc.project, doc.serial_no, record=doc.name)
        if doc.project and _may_see_briefing()
        else {},
        "sections": _section_meta(doc),
        "template_meta": _template_meta(doc.get("template")),
        "features": _feature_names(doc),
        "state": _wizard_state(doc),
        # v1.614.0: the address the Wrap-up's "Email the client to sign off" prefills, and the
        # link already out, if any. Never raises.
        "sign_off": _sign_off_context(doc),
        # v1.712.0: a chemical sold in sizes (1" or 3" tablets) is a size toggle on its line.
        # Never raises.
        "sizes": size_choices(),
        # v1.917.0: whether this user may change this draft, for the buttons that only a writer
        # can use (Apply to all fountains). The server checks again on every write.
        "may_edit": bool(doc.docstatus == 0 and frappe.has_permission(doc.doctype, ptype="write", doc=doc)),
    }


def _may_see_briefing():
    """The briefing endpoint's role rule (``get_dashboard_context``), as a yes or no."""
    # Imports only frappe, like visit_names.
    from erpnext_enhancements.sapphire_maintenance.permissions import _sees_all

    return _sees_all(frappe.session.user)


def _sign_off_context(doc):
    """Never raises: the visit opens without its sign-off prefill rather than not at all."""
    try:
        from erpnext_enhancements.sapphire_maintenance.sign_off import wizard_context

        return wizard_context(doc)
    except Exception:
        frappe.log_error(title="Visit sign-off: wizard context failed", message=frappe.get_traceback())
        return {"default_email": "", "request": None}


def _feature_names(doc):
    """Readable labels for the water features this record covers.

    A Per Site Visit record tags its rows with a Serial No, and the wizard's
    feature tabs used to show that raw docname — "MAINT-DAYDAIRY-East-Fountain"
    across a phone-width tab strip. Map each one to its Serial No ``item_name``
    so the tabs read the way the site does.

    Returns:
        dict: {serial_no: label}. Serials with no item_name are omitted, and the
        wizard falls back to the docname for those.
    """
    serials = set()
    for table in PAYLOAD_TABLE_MAP:
        for row in doc.get(table, []):
            if row.get("serial_no"):
                serials.add(row.get("serial_no"))
    if not serials:
        return {}
    return {
        row.name: row.item_name
        for row in frappe.get_all(
            "Serial No", filters={"name": ["in", list(serials)]}, fields=["name", "item_name"]
        )
        if row.item_name
    }


def _section_meta(doc):
    """Per-section how-to content for the wizard's collapsible step panels.

    Keyed by Section docname (the ``section`` link every visit row carries):
    {title, type, instructions (Text Editor HTML), images:[{image, caption}],
    location: {note, photo, latitude, longitude} or None, order: the section's
    position in the record's template, or None}. Instructions/images
    come from the Section library (write once, used everywhere); the location
    comes from the record's resolved template's step row — templates are
    customer/project-scoped, so each site's form carries its own spots. Only
    sections the record actually references are returned; the wizard sanitises
    the HTML and shows a panel only when there's content.
    """
    seen = []
    for table in PAYLOAD_TABLE_MAP:
        for row in doc.get(table, []):
            section = row.get("section")
            if section and section not in seen:
                seen.append(section)
    if not seen:
        return {}

    rows = frappe.get_all(
        "Sapphire Maintenance Section",
        filters={"name": ["in", seen]},
        fields=["name", "section_title", "section_type", "step_instructions"],
    )
    images = frappe.get_all(
        "Sapphire Section Image",
        filters={"parent": ["in", seen], "parenttype": "Sapphire Maintenance Section"},
        fields=["parent", "image", "caption"],
        order_by="parent asc, idx asc",
    )
    images_by_section = {}
    for image in images:
        images_by_section.setdefault(image.parent, []).append(
            {"image": image.image, "caption": image.caption}
        )

    # Step locations live on the resolved template's section rows. A Per Site
    # Visit can mix per-feature templates; the header template's spots are
    # shown (a section's location rarely differs between a site's templates).
    # The same rows give each section its place in the template, which the
    # wizard uses to put the Cleaning and Inspection steps in the order the
    # template lists them (Water Chemistry is always first, Chemicals Used last).
    locations = {}
    positions = {}
    if doc.get("template"):
        for row in frappe.get_all(
            "Sapphire Template Section",
            filters={"parent": doc.template, "parenttype": "Sapphire Maintenance Template"},
            fields=["section", "location_note", "location_photo", "latitude", "longitude"],
            order_by="idx asc",
        ):
            positions.setdefault(row.section, len(positions))
            if row.section in locations:
                continue
            if row.location_note or row.location_photo or (row.latitude and row.longitude):
                locations[row.section] = {
                    "note": row.location_note,
                    "photo": row.location_photo,
                    "latitude": row.latitude,
                    "longitude": row.longitude,
                }

    return {
        row.name: {
            "title": row.section_title,
            "type": row.section_type,
            "instructions": row.step_instructions,
            "images": images_by_section.get(row.name, []),
            "location": locations.get(row.name),
            "order": positions.get(row.name),
        }
        for row in rows
    }


def _template_meta(template):
    """The template's Safety/Wrap-up guidance for the wizard's fixed steps.

    Returns {safety: {instructions, images}, wrapup: {instructions, images}}
    (or {}). Site-specific wrap-up reminders live on the Maintenance Profile
    and ride along in the dashboard context; the wizard stacks both.
    """
    if not template:
        return {}
    fields = frappe.db.get_value(
        "Sapphire Maintenance Template",
        template,
        ["safety_instructions", "wrapup_instructions"],
        as_dict=True,
    )
    if not fields:
        return {}

    images_by_field = {}
    for image in frappe.get_all(
        "Sapphire Section Image",
        filters={"parent": template, "parenttype": "Sapphire Maintenance Template"},
        fields=["parentfield", "image", "caption"],
        order_by="idx asc",
    ):
        images_by_field.setdefault(image.parentfield, []).append(
            {"image": image.image, "caption": image.caption}
        )

    return {
        "safety": {
            "instructions": fields.safety_instructions,
            "images": images_by_field.get("safety_images", []),
        },
        "wrapup": {
            "instructions": fields.wrapup_instructions,
            "images": images_by_field.get("wrapup_images", []),
        },
    }


@frappe.whitelist(methods=["POST"])
def save_visit(record, patch, modified=None):
    """Apply a wizard step's changes and return the re-validated state.

    Args:
        record: Sapphire Maintenance Record name.
        patch: JSON ``{"fields": {...parent...}, "rows": {table: [{"name":
            row_name, ...changes}]}}``. Row entries without a ``name`` are
            appended (consumables only — the ad-hoc item flow). Fields outside
            the allowlists are dropped.
        modified: the ``modified`` timestamp the client loaded — mismatched
            saves are rejected instead of silently overwriting.

    Returns:
        dict: :func:`_wizard_state` — fresh ``modified``, completion percent,
        per-reading out-of-range flags (validate ran server-side), plus
        ``added`` row names for appended rows, in patch order.
    """
    doc = _get_record(record)
    if doc.docstatus != 0:
        frappe.throw(_("This visit is already submitted."))
    _check_not_stale(doc, modified)

    patch = frappe.parse_json(patch) or {}

    clock_cleared = False
    for field, value in (patch.get("fields") or {}).items():
        if field not in ALLOWED_PARENT_FIELDS:
            continue
        if field == "visit_date":
            # Filling in a form for an earlier day (the operations manager, 2026-10-12: "Sometimes the workers
            # might forget a visit wizard form"). Empty means "the day it is submitted".
            value = checked_visit_date(value, doc.get("scheduled_visit_date")) if value else None
            clock_cleared = _clear_clock_from_another_day(doc, value) or clock_cleared
        doc.set(field, value)

    added = {}
    rows_by_name = {row.name: row for table in ALLOWED_ROW_FIELDS for row in doc.get(table, [])}
    for table, row_patches in (patch.get("rows") or {}).items():
        allowed = ALLOWED_ROW_FIELDS.get(table)
        if not allowed:
            continue
        for row_patch in row_patches or []:
            changes = {field: value for field, value in row_patch.items() if field in allowed}
            row_name = row_patch.get("name")
            if row_name:
                row = rows_by_name.get(row_name)
                if row is None or row.parentfield != table:
                    frappe.throw(_("Unknown row {0} in {1}.").format(row_name, table))
                row.update(changes)
            elif table in APPENDABLE_TABLES:
                # A chemical added on site carries the dose unit the technician typed
                # ("cap full"); with none, the item's stock unit, as before v1.594.0.
                if table == "consumables" and not (changes.get("uom") or "").strip() and changes.get("item"):
                    changes["uom"] = frappe.db.get_value("Item", changes["item"], "stock_uom")
                new_row = doc.append(table, changes)
                added.setdefault(table, []).append(new_row)

    doc.save()

    state = _wizard_state(doc)
    state["added"] = {
        table: [row.name for row in rows] for table, rows in added.items()
    }
    state["clock_cleared"] = clock_cleared
    return state


def _copyable_visit(record):
    """The visit, if the caller may fill it in and it has water features to copy between."""
    doc = _get_record(record)
    if doc.docstatus != 0:
        frappe.throw(_("This visit is already submitted."))
    doc.check_permission("write")
    serials = apply_to_all_rules.features(doc)
    if not serials:
        frappe.throw(_("Apply to all fountains needs a site visit with more than one water feature."))
    return doc, serials


def _feature_labels(doc, serials):
    return apply_to_all_rules.feature_labels(serials, _feature_names(doc))


@frappe.whitelist(methods=["GET", "POST"])
def preview_apply_to_all(record, source=None):
    """What **Apply to all fountains** would do on this visit, from ``source``. Changes nothing.

    The dialog's content (v1.917.0): every water feature by name, and for each other one how
    many lines would be filled, how many are already answered and left as they were, and which
    required lines would still be blank (readings are never copied). ``source`` defaults to the
    first feature. The rules are in ``sapphire_maintenance/apply_to_all.py``.
    """
    doc, serials = _copyable_visit(record)
    source = source if source in serials else serials[0]
    labels = _feature_labels(doc, serials)
    summary = apply_to_all_rules.describe(apply_to_all_rules.plan(doc, source), labels)
    summary["features"] = [{"serial": serial, "label": labels[serial]} for serial in serials]
    summary["modified"] = str(doc.modified)
    return summary


@frappe.whitelist(methods=["POST"])
def apply_to_all(record, source, targets, modified=None):
    """Copy the work done on ``source`` to ``targets``, the visit's other water features (v1.917.0).

    The operations manager, 2026-12-14: a technician fills in one fountain and marks the same
    work complete on the rest in one step. Only lines nothing was entered on are filled, and
    only work done is copied (``sapphire_maintenance/apply_to_all.py``). The visit is saved the
    ordinary way, ``doc.save()`` as :func:`save_visit` does, so its permissions, ``validate``
    and the workflow apply as they do to any edit, with the same optimistic lock.

    The trail is an ``Info`` note on the visit's timeline: which feature to which and every line
    filled; who and when are the note's own author and time. ``review_history`` shows it in the
    visit's Review history. An ``Info`` note, because the comment box makes a ``Comment``; and
    frappe lets a comment's owner rewrite it, which here is whoever pressed Apply, so
    ``apply_to_all_note.guard_comment`` refuses adding, editing or deleting one by any other way.
    Nothing is saved and no note is left when there is nothing to fill.

    Args:
        record: the visit.
        source: the Serial No whose answers are copied.
        targets: JSON list of the Serial Nos to fill. Each must be another feature of the visit.
        modified: the ``modified`` the caller loaded.

    Returns:
        dict: ``state`` (:func:`_wizard_state`), ``rows`` (each filled row: ``table``, ``name``
        and the values now on it, for the wizard to show without reloading), and the counts as
        :func:`preview_apply_to_all` gives them.
    """
    doc, serials = _copyable_visit(record)
    _check_not_stale(doc, modified)
    if source not in serials:
        frappe.throw(_("Pick the water feature to copy from."))
    chosen = frappe.parse_json(targets) if isinstance(targets, str) else targets
    if not isinstance(chosen, list) or not chosen:
        frappe.throw(_("Tick at least one water feature to fill."))
    unknown = [target for target in chosen if target not in serials or target == source]
    if unknown:
        frappe.throw(
            _("{0} is not another water feature of this visit.").format(frappe.utils.escape_html(str(unknown[0])))
        )

    labels = _feature_labels(doc, serials)
    result = apply_to_all_rules.plan(doc, source, chosen)
    rows = []
    for target in result["targets"]:
        for table, row, changes in target["fill"]:
            row.update(changes)
            rows.append({"table": table, "name": row.name, **changes})
    if rows:
        doc.save()
        apply_to_all_note.add_note(doc, apply_to_all_rules.trail(result, labels))

    summary = apply_to_all_rules.describe(result, labels)
    summary["state"] = _wizard_state(doc)
    summary["rows"] = rows
    return summary


@frappe.whitelist(methods=["POST"])
def finish_visit(record, signature=None, modified=None, technician_signature=None, email_sign_off=None):
    """Finish the visit: sign off and advance it through the house workflow.

    ``signature`` is the client's sign-off. ``technician_signature`` (v1.610.0) is the
    technician's own, which the move into Pending Review requires (the record's
    ``_finish_on_review``). It is taken only from someone finishing a visit that is not yet
    waiting for review: a reviewer's Approve & Submit also comes through here, and must
    never sign the visit as its technician. A visit signed earlier (sent back, finished
    again) keeps its signature when none is sent.

    ``email_sign_off`` (v1.614.0) is the address to email the client a sign-off link at,
    when they were not there to sign. It is sent **after** the visit has moved on, in the
    same transaction (so a Finish kept on the phone and sent later sends it then, once), and
    it never stops the Finish: a bad address or a failed send comes back as
    ``sign_off_error`` beside a visit that went for review anyway
    (``sapphire_maintenance.sign_off.send_after_finish``). A client signature drawn on site
    wins: then nothing is emailed.

    With the "Sapphire Maintenance Workflow" active this applies the first
    workflow action available to the session user from the record's current
    state (a technician's Draft moves to Pending Review; a reviewer's Pending
    Review is approved and submitted — automation fires on docstatus 1). On a
    site without an active workflow the record submits directly.

    ``before_submit`` enforcement (mandatory rows, clock-out autofill) runs
    inside whichever path changes docstatus.

    Only a transition the user may actually apply is taken (see
    :func:`_workflow_actions`). The person who started a visit can send it
    for review but not approve it: the office reviews every visit before
    it is billed.
    """
    doc = _get_record(record)
    if doc.docstatus != 0:
        frappe.throw(_("This visit is already submitted."))
    _check_not_stale(doc, modified)

    signing = technician_signature and (doc.get("workflow_state") or "") != REVIEW_STATE
    if signing:
        doc.technician_signature = technician_signature
    if signature:
        doc.client_sign_off = signature
    if signature or signing:
        doc.save()

    from frappe.model.workflow import apply_workflow, get_workflow_name

    if get_workflow_name(doc.doctype):
        available, usable = _workflow_actions(doc)
        if not usable:
            if available:
                # Only the self-approval rule stands in the way: the transition
                # exists for this user's role but not for the record's creator.
                frappe.throw(_("A visit is approved by someone other than the person who started it."))
            frappe.throw(
                _("You don't have a workflow action available from the {0} state.").format(
                    doc.get("workflow_state") or _("current")
                )
            )
        doc = apply_workflow(doc, usable[0]["action"])
    else:
        doc.submit()

    state = _wizard_state(doc)
    if signature:
        # Signed on site: a link emailed earlier is done with (it could not sign over this
        # signature anyway; sign_off.sign_visit checks).
        _retire_sign_off_links(doc.name)
    elif email_sign_off:
        from erpnext_enhancements.sapphire_maintenance.sign_off import send_after_finish

        state.update(send_after_finish(doc, email_sign_off))
    return state


def _retire_sign_off_links(name):
    try:
        from erpnext_enhancements.sapphire_maintenance.sign_off import retire_live

        retire_live(name)
    except Exception:
        frappe.log_error(title="Visit sign-off: retiring links failed", message=frappe.get_traceback())


def _workflow_actions(doc):
    """(every transition open to the user's roles, the ones they may apply).

    ``get_transitions`` filters by role only. ``apply_workflow`` then refuses a
    transition without ``allow_self_approval`` when the user created the record,
    so the second list drops those. That refusal applies to *every* transition,
    sending for review included: when the fixture left the flag out (a fixture
    import applies no defaults; see CHANGELOG), a technician who had started
    their own visit could not even Request Review, and taking the first
    transition blindly answered "Self approval is not allowed".

    A transition back to the workflow's first state (the reviewer's "Send
    Back") is never a way to *finish* a visit, so it is left out. Otherwise a
    reviewer who started a visit, and so may not approve it, would have
    Finish send their own visit back to Draft.
    """
    from frappe.model.workflow import get_transitions, get_workflow, has_approval_access

    workflow = get_workflow(doc.doctype)
    start = workflow.states[0].state if workflow.states else None
    available = [t for t in get_transitions(doc, workflow) if t.get("next_state") != start]
    user = frappe.session.user
    return available, [t for t in available if has_approval_access(user, doc, t)]


@frappe.whitelist()
def get_upcoming_visits(days=UPCOMING_WINDOW_DAYS):
    """Future contract visits a tech can pull forward and do today.

    Looks past the 7-day scheduler horizon (today's/this-week's due visits are
    already drafted and shown in "Today's Visits") through ``days`` ahead, at
    Active contracts' covered features whose ``next_visit_date`` falls in that
    window and which have **no open draft yet**. Per Site Visit contracts
    collapse to a single earliest-due site entry. Sorted soonest-first, capped.

    Returns:
        list[dict]: [{contract, project, project_title, serial_no, item_name,
        visit_shape, next_visit_date, days_until}].
    """
    from frappe.utils import add_days, cint, date_diff, getdate, nowdate

    days = cint(days) or UPCOMING_WINDOW_DAYS
    today = getdate(nowdate())
    window_start = add_days(today, UPCOMING_WINDOW_START_DAYS)
    window_end = add_days(today, days)

    contracts = frappe.get_list(
        "Sapphire Maintenance Contract",
        filters={"status": "Active"},
        fields=["name", "project", "customer", "visit_shape"],
    )
    by_name = {c.name: c for c in contracts}
    if not by_name:
        return []

    features = frappe.get_all(
        "Sapphire Contract Feature",
        filters={
            "parent": ["in", list(by_name)],
            "parenttype": "Sapphire Maintenance Contract",
            "next_visit_date": ["between", [window_start, window_end]],
        },
        fields=["parent", "serial_no", "next_visit_date"],
        order_by="next_visit_date asc",
    )
    if not features:
        return []

    projects = {by_name[f.parent].project for f in features if by_name[f.parent].project}
    titles = dict(
        frappe.get_all("Project", filters={"name": ["in", list(projects)]},
                       fields=["name", "project_name"], as_list=True)
    ) if projects else {}
    serials = {f.serial_no for f in features if f.serial_no}
    item_names = dict(
        frappe.get_all("Serial No", filters={"name": ["in", list(serials)]},
                       fields=["name", "item_name"], as_list=True)
    ) if serials else {}

    entries = []
    site_seen = set()
    for feature in features:
        contract = by_name[feature.parent]
        if contract.visit_shape == "Per Site Visit":
            # one entry per site, at its earliest-due feature (features are
            # ordered, so the first one wins). Suppress when the contract
            # already has the scheduler's regular site draft, or an Extra Visit
            # a tech just pulled forward, so a site can't be queued twice. A
            # seasonal draft is a different visit and does not hide the
            # regular one.
            if contract.name in site_seen:
                continue
            site_seen.add(contract.name)
            open_labels = frappe.get_all(
                "Sapphire Maintenance Record",
                filters={"maintenance_contract": contract.name, "docstatus": 0},
                pluck="visit_label",
            )
            if any(not label or label == EXTRA_VISIT_LABEL for label in open_labels):
                continue
            serial_no = None
        else:
            if frappe.db.exists(
                "Sapphire Maintenance Record",
                {"project": contract.project, "serial_no": feature.serial_no, "docstatus": 0},
            ):
                continue
            serial_no = feature.serial_no

        entries.append({
            "contract": contract.name,
            "project": contract.project,
            "project_title": titles.get(contract.project) or contract.project,
            "serial_no": serial_no,
            "item_name": item_names.get(serial_no) if serial_no else None,
            "visit_shape": contract.visit_shape,
            "next_visit_date": str(feature.next_visit_date),
            "days_until": date_diff(feature.next_visit_date, today),
        })
        if len(entries) >= UPCOMING_LIMIT:
            break

    return entries


@frappe.whitelist(methods=["POST"])
def create_visit_today(contract, serial_no=None):
    """Create a draft visit record now for a feature scheduled later.

    The "Do Visit Today" action: an **extra one-off** visit (carries
    :data:`EXTRA_VISIT_LABEL`, so submitting it does not advance the feature's
    cadence — the regularly scheduled visit still happens later). Per Feature
    contracts pass the feature ``serial_no``; Per Site Visit contracts pass
    none (the record covers all features). Created with the caller's own
    permissions; the opening tech claims it as technician.

    Returns:
        str: the new Sapphire Maintenance Record name (the wizard opens it).
    """
    contract_doc = frappe.get_doc("Sapphire Maintenance Contract", contract)
    if contract_doc.status != "Active":
        frappe.throw(_("{0} is not an Active contract.").format(contract))

    if serial_no and serial_no not in [row.serial_no for row in contract_doc.covered_features]:
        frappe.throw(_("{0} is not a covered feature on {1}.").format(serial_no, contract))

    record = frappe.new_doc("Sapphire Maintenance Record")
    record.customer = contract_doc.customer
    record.project = contract_doc.project
    record.maintenance_contract = contract_doc.name
    record.serial_no = serial_no or None
    record.visit_label = EXTRA_VISIT_LABEL
    if "Maintenance User" in frappe.get_roles():
        record.technician = frappe.session.user
    record.insert()
    return record.name


@frappe.whitelist()
def get_loggable_sites():
    """Every site a technician may log a visit against, right now.

    Unlike :func:`get_upcoming_visits` this applies **no date window and no
    due-date filter** — it is the "I'm standing at a fountain and there is no
    visit scheduled for today" list, and the entry point for backfilling a
    form somebody forgot to fill in on the day.

    Each Active contract yields one entry carrying its covered features, so
    the caller can offer a feature picker for Per Feature contracts (a Per
    Site Visit contract logs one record for the whole site). ``open_draft``
    names the site's open regular draft when there is one (see
    :func:`open_regular_draft`), which the caller should open rather than
    create a second.

    Returns:
        list[dict]: [{contract, project, project_title, customer, visit_shape,
        next_visit_date, open_draft, open_draft_scheduled, features: [{serial_no,
        item_name}]}],
        ordered by project title.
    """
    contracts = frappe.get_list(
        "Sapphire Maintenance Contract",
        filters={"status": "Active"},
        fields=["name", "project", "customer", "visit_shape"],
    )
    if not contracts:
        return []

    by_name = {c.name: c for c in contracts}
    features = frappe.get_all(
        "Sapphire Contract Feature",
        filters={"parent": ["in", list(by_name)], "parenttype": "Sapphire Maintenance Contract"},
        fields=["parent", "serial_no", "next_visit_date"],
        order_by="idx asc",
    )
    projects = {c.project for c in contracts if c.project}
    titles = dict(
        frappe.get_all(
            "Project", filters={"name": ["in", list(projects)]}, fields=["name", "project_name"], as_list=True
        )
    ) if projects else {}
    serials = {f.serial_no for f in features if f.serial_no}
    item_names = dict(
        frappe.get_all(
            "Serial No", filters={"name": ["in", list(serials)]}, fields=["name", "item_name"], as_list=True
        )
    ) if serials else {}

    grouped = {}
    for feature in features:
        grouped.setdefault(feature.parent, []).append(feature)

    entries = []
    for contract in contracts:
        rows = grouped.get(contract.name, [])
        due = [row.next_visit_date for row in rows if row.next_visit_date]
        draft = open_regular_draft(contract.name)
        scheduled = frappe.db.get_value(DOCTYPE, draft, "scheduled_visit_date") if draft else None
        entries.append({
            "contract": contract.name,
            "project": contract.project,
            "project_title": titles.get(contract.project) or contract.project,
            "customer": contract.customer,
            "visit_shape": contract.visit_shape,
            "next_visit_date": str(min(due)) if due else None,
            "open_draft": draft,
            # Log a visit may date that draft back to this day (checked_visit_date).
            "open_draft_scheduled": str(scheduled) if scheduled else None,
            "features": [
                {"serial_no": row.serial_no, "item_name": item_names.get(row.serial_no)}
                for row in rows
                if row.serial_no
            ],
        })

    entries.sort(key=lambda entry: (entry["project_title"] or "").lower())
    return entries


def _date_existing_draft(name, visit_date):
    """Give the site's open draft the date the technician chose, if it has none yet.

    Until v1.592.0 :func:`create_visit` returned the open draft and dropped the date picked in
    Log a visit, so a technician filling in a form they forgot (the scheduler had already
    drafted it) could not say which day the work was done (the operations manager, 2026-10-12). A draft that
    already carries a date keeps it: that is somebody's answer, and the wizard's Wrap-up step
    can change it. So does one past Draft, which a technician may not edit (the workflow gives
    Pending Review to the Maintenance Reviewer).
    """
    try:
        doc = frappe.get_doc("Sapphire Maintenance Record", name)
        if doc.docstatus != 0 or doc.get("visit_date"):
            return
        if (doc.get("workflow_state") or "Draft") != "Draft":
            return
        if not frappe.has_permission(doc.doctype, ptype="write", doc=doc):
            return
        doc.visit_date = visit_date
        _clear_clock_from_another_day(doc, visit_date)
        doc.save()
    except Exception:
        # Dating the draft is a convenience; opening it is the point. A refusal here must not
        # stop Log a visit handing the technician their form: the Wrap-up step can still set
        # the date. Logged, because a draft that silently keeps no date is the bug this fixed.
        try:
            frappe.log_error(title="Log a visit could not date the open draft", message=frappe.get_traceback())
        except Exception:
            pass


@frappe.whitelist(methods=["POST"])
def create_visit(contract, serial_no=None, visit_date=None):
    """Start a visit record for a site on a chosen date — today, or backfilled.

    This is the unscheduled path: it does not care whether anything was due.
    ``visit_date`` defaults to today and may be **backdated** up to
    :data:`MAX_BACKFILL_DAYS` so a technician can fill in the form for work
    already done on an earlier day, or further, to the scheduled day of the
    site's open regular draft when that is older (:func:`checked_visit_date`).

    Deliberately carries **no** ``visit_label``. A label suppresses the cadence
    roll-forward in ``api.maintenance_scheduling.update_next_visit_dates``,
    which is right for a pulled-forward extra visit (:func:`create_visit_today`)
    and wrong here: a backfilled form *is* the visit that was due, so it must
    advance the schedule — from ``visit_date``, not from the day it was typed in.

    The site's open regular draft is returned instead of creating a duplicate, so
    two technicians tapping the same site converge on one record. A draft with no
    date yet takes the one chosen here (:func:`_date_existing_draft`).
    An open seasonal or other labelled draft is a different visit and is left
    alone (:func:`open_regular_draft`).

    Returns:
        str: the Sapphire Maintenance Record name (the wizard opens it).
    """
    contract_doc = frappe.get_doc("Sapphire Maintenance Contract", contract)
    if contract_doc.status != "Active":
        frappe.throw(_("{0} is not an Active contract.").format(contract))

    # An open regular draft is the visit being filled in, so its scheduled day sets the
    # earliest date allowed; a new record has none and keeps the plain window.
    existing = open_regular_draft(contract_doc.name)
    scheduled = frappe.db.get_value(DOCTYPE, existing, "scheduled_visit_date") if existing else None
    visit_date = checked_visit_date(visit_date, scheduled)

    covered = [row.serial_no for row in contract_doc.covered_features]
    if not covered:
        frappe.throw(
            _("{0} has no covered water features, so there is nothing to fill in. Add them to the contract first.").format(
                contract
            )
        )
    if serial_no and serial_no not in covered:
        frappe.throw(_("{0} is not a covered feature on {1}.").format(serial_no, contract))

    if existing:
        _date_existing_draft(existing, visit_date)
        return existing

    record = frappe.new_doc("Sapphire Maintenance Record")
    record.customer = contract_doc.customer
    record.project = contract_doc.project
    record.maintenance_contract = contract_doc.name
    record.serial_no = serial_no or None
    record.scheduled_visit_date = visit_date
    record.visit_date = visit_date
    if "Maintenance User" in frappe.get_roles():
        record.technician = frappe.session.user
    record.insert()
    return record.name
