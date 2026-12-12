# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Approving a change order — WI-075 sub-phase K.

The approval stamps are read-only on the form and are written only here, from the **server
clock** and the **session user**. Each endpoint sets ``APPROVAL_FLAG`` on the document it saves,
and the controller refuses a stamp changed by any save without it. That is not ceremony: the old client path on
`process_steps.complete_step` let the browser propose its own timestamp, and the audit that
followed found retroactive box-ticking. On a commercial instrument the date somebody agreed to
pay more is the fact most worth being able to defend.

Two approvals, two different acts
----------------------------------

The **project manager** approves that the work is right and the figure is real. The **customer**
approves that they will pay for it. Both are required before submit, and submit is the lock —
after it the added acceptance criteria start appearing on inspections for the milestones they
name, which is the whole reason a change order is worth raising rather than agreeing verbally.

Recording the customer's approval is deliberately not the same act as the customer clicking
something. Approval arrives by signature, by email, or in a meeting, and `customer_approval_note`
is where a person says which. Pretending a portal click is the only valid form would mean the
common case gets recorded as nothing at all.

Raising one from the schedule of values
----------------------------------------

``raise_change_order`` is the simple path (v1.908.0): from a locked schedule of values, pick lines and
for each add a new one, change one up or down, or remove one, give the reason, and the draft change
order exists, priced by its lines. Approval and the lock are the same two buttons and submit as any
other change order's. Every check is the change order's own controller's
(``ChangeOrder._check_schedule_lines``), so the dialog and the form cannot disagree about what is
allowed.

Indentation note: this file is 4-space, matching the rest of ``api/``. See ``api/README.md``.
"""

import json

import frappe
from frappe import _

from erpnext_enhancements.estimating import sov_changes
from erpnext_enhancements.project_enhancements.doctype.change_order.change_order import (
    APPROVAL_FLAG,
    insert_with_retry,
)
from erpnext_enhancements.quality import change_orders


def _editable(name):
    doc = frappe.get_doc("Change Order", name)
    if doc.docstatus != 0:
        frappe.throw(
            _("{0} is already locked. Approvals are recorded before it is submitted.").format(name),
            title=_("Already locked"),
        )
    return doc


@frappe.whitelist(methods=["POST"])
def approve_change_order(change_order, note=None):
    """Record the project manager's approval. Returns the change order's derived state.

    Permission is checked explicitly — a whitelisted function is reachable over HTTP by any
    logged-in user, and session permissions are not applied on the caller's behalf. ``submit``
    is the right gate rather than ``write``: approving is the act that makes locking possible,
    so whoever may approve should be somebody who could lock it.
    """
    frappe.has_permission("Change Order", "submit", doc=change_order, throw=True)
    doc = _editable(change_order)

    if doc.pm_approved:
        frappe.throw(
            _("{0} was already approved by {1} on {2}.").format(
                change_order, doc.pm_approved_by, doc.pm_approved_on
            ),
            title=_("Already approved"),
        )

    doc.pm_approved = 1
    doc.pm_approved_by = frappe.session.user
    doc.pm_approved_on = frappe.utils.now_datetime()
    if note:
        doc.notes = f"{doc.notes}\n{note}" if doc.notes else note
    doc.flags[APPROVAL_FLAG] = True
    doc.save()
    return _state(doc)


@frappe.whitelist(methods=["POST"])
def record_customer_approval(change_order, how):
    """Record that the customer has agreed, and **how**.

    ``how`` is required. A customer approval with no account of how it was obtained is the
    sentence missing from every change-order dispute — "they said yes" is not a record, and the
    field exists so that whoever writes it has to think for a second about whether they can point
    at something.
    """
    frappe.has_permission("Change Order", "submit", doc=change_order, throw=True)
    how = (how or "").strip()
    if not how:
        frappe.throw(
            _("Say how the customer approved — a signature, an email, or the meeting it was "
              "agreed in. An approval nobody can point at is not a record."),
            title=_("How did they approve?"),
        )

    doc = _editable(change_order)
    doc.customer_approved = 1
    doc.customer_approved_on = frappe.utils.now_datetime()
    doc.customer_approval_note = how
    doc.flags[APPROVAL_FLAG] = True
    doc.save()
    return _state(doc)


@frappe.whitelist(methods=["POST"])
def revoke_approval(change_order, which):
    """Undo an approval that was recorded in error. ``which`` is ``pm`` or ``customer``.

    Kept deliberately simple and only available before submit. A change order approved by
    mistake is corrected here; one that was *wrong* is cancelled and re-raised, because amending
    is refused — see the controller.
    """
    frappe.has_permission("Change Order", "submit", doc=change_order, throw=True)
    doc = _editable(change_order)

    if which == "pm":
        doc.pm_approved = 0
        doc.pm_approved_by = None
        doc.pm_approved_on = None
    elif which == "customer":
        doc.customer_approved = 0
        doc.customer_approved_on = None
        doc.customer_approval_note = None
    else:
        frappe.throw(_("Approval to revoke must be 'pm' or 'customer'."))

    doc.flags[APPROVAL_FLAG] = True
    doc.save()
    return _state(doc)


@frappe.whitelist(methods=["POST"])
def raise_change_order(schedule, reason, changes, cause=None):
    """A draft change order against a schedule of values, in one step. Returns ``{"name", "cost_impact"}``.

    ``changes`` is a list, or its JSON, of ``{"action", "line_key", "description", "amount",
    "new_value"}``: ``Add`` a new line (``description`` and ``amount``), ``Change`` a line (``amount``,
    the signed change, or ``new_value``, what the line should be worth, turned into the change against
    its value now), or ``Remove`` a line (its amount is the line's whole value, worked out by the change
    order). ``reason`` is what the customer reads first, the change order's "what was asked for";
    ``cause`` is one of the change order causes, Customer Request when not given.

    Needs read on the schedule and create on Change Order, checked here: a whitelisted function is
    reachable by any signed-in user. The change order's controller refuses anything else, every reason
    at once, and nothing is made.
    """
    # Imported here, not at the top: the approval-stamp suite loads this module over a frappe stub
    # whose frappe.utils has none of these.
    from frappe.utils import escape_html, flt, nowdate

    sov = frappe.get_doc("Schedule of Values", schedule)
    sov.check_permission("read")
    frappe.has_permission("Change Order", "create", throw=True)
    if isinstance(changes, str):
        try:
            changes = json.loads(changes or "[]")
        except ValueError:
            frappe.throw(_("The lines could not be read. Reload the page and try again."))
    if not isinstance(changes, list) or not changes:
        frappe.throw(_("Pick at least one line to add, change or remove."), title=_("Nothing to change"))
    reason = (reason or "").strip()
    if not reason:
        frappe.throw(
            _("Say why the scope changed. It is the first thing the customer reads."),
            title=_("Why?"),
        )
    cause = cause or "Customer Request"
    if cause not in change_orders.CAUSES:
        frappe.throw(_("Cause must be one of {0}.").format(", ".join(change_orders.CAUSES)))

    values = {row.line_key: row.scheduled_value for row in sov.lines if row.line_key}
    co = frappe.new_doc("Change Order")
    co.update(
        {
            "project": sov.project,
            "transaction_date": nowdate(),
            "cause": cause,
            "client_request_description": "<p>{0}</p>".format(escape_html(reason)),
        }
    )
    for change in changes:
        if not isinstance(change, dict):
            frappe.throw(_("The lines could not be read. Reload the page and try again."))
        action = (change.get("action") or "").strip().title()
        key = change.get("line_key") or None
        amount = change.get("amount")
        new_value = change.get("new_value")
        if action == sov_changes.CHANGE and new_value not in (None, "") and key in values:
            amount = sov_changes.change_from_new_value(values[key], new_value)
        co.append(
            "sov_changes",
            {
                "action": action,
                "line_key": None if action == sov_changes.ADD else key,
                "description": (change.get("description") or "").strip() if action == sov_changes.ADD else None,
                "amount": flt(amount),
            },
        )
    insert_with_retry(co)
    return {"name": co.name, "cost_impact": co.cost_impact}


@frappe.whitelist()
def get_project_change_orders(project):
    """Every change order on a project, with the totals a person actually asks for.

    Additions and credits are reported separately as positive figures alongside the net. A single
    net number hides a job that added fifty thousand and credited forty-eight, which is a very
    different job from one that barely changed.
    """
    frappe.has_permission("Project", "read", doc=project, throw=True)
    if not frappe.db.exists("DocType", "Change Order"):
        return {"change_orders": [], "totals": change_orders.totals([])}
    # The rows are Change Orders, so reading them needs Change Order read as well.
    frappe.has_permission("Change Order", "read", throw=True)

    rows = frappe.get_all(
        "Change Order",
        filters={"project": project, "docstatus": ["!=", 2]},
        fields=[
            "name", "co_number", "status", "cause", "cost_impact", "cost_impact_type",
            "schedule_impact_days", "transaction_date", "pm_approved", "customer_approved",
            "executed_on",
        ],
        order_by="co_number asc",
    )
    # Totals count only what is locked. A draft is a proposal, and a proposal in the contract
    # value is how a number that nobody agreed to ends up on a dashboard.
    locked = [r for r in rows if r.get("status") in (change_orders.STATUS_LOCKED, change_orders.STATUS_EXECUTED)]
    return {
        "change_orders": rows,
        "totals": change_orders.totals(locked),
        "draft_count": len(rows) - len(locked),
    }


def _state(doc):
    return {
        "name": doc.name,
        "status": doc.status,
        "pm_approved": doc.pm_approved,
        "pm_approved_by": doc.pm_approved_by,
        "pm_approved_on": doc.pm_approved_on,
        "customer_approved": doc.customer_approved,
        "customer_approved_on": doc.customer_approved_on,
        "blocking": change_orders.blocking_reasons(doc),
    }
