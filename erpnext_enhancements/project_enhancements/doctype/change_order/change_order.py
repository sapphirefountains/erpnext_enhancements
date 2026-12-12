# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A change order — WI-075 sub-phase K.

A first-class record rather than a `Project Contract` revision, and the reason is one field:
**cause**. A revision counter can tell you a contract changed; it can never tell you whether the
customer asked for something, the site turned out different, or we got it wrong. That attribution
is what `docs/KPI_DASHBOARD_DESIGN.md` calls impossible today, and it is the only version of this
number worth having — "how much did the job change" and "how much change did we cause" are
different questions and only the second is a quality signal.

Submit is the lock, exactly as it is on `Project Scope of Work`. After submit the added criteria
are contracted, and the inspection generator starts putting them on inspections for the milestones
they name.

Three refusals
---------------

**An amendment is refused outright.** Frappe's amend path appends ``-1`` to the name, so amending
``PRJ-00580-CO-003`` produces ``PRJ-00580-CO-003-1`` — a second commercial instrument with almost
the same name as the first, in a place where the two would be quoted at each other. A wrong change
order is cancelled and a new one raised.

**Submit is refused without both approvals.** They are the gates; making them advisory would make
submit a formality, and submit is what turns this into contracted scope.

**An added criterion naming no milestone is called out.** Not refused — a criterion may genuinely
be verified by something other than an inspection — but said out loud on every save, because a
change order is the scope most likely to be agreed in a hurry and inspected by nobody.

The judgement lives in :mod:`erpnext_enhancements.quality.change_orders`, which imports no
``frappe``. It is in ``quality/`` rather than beside this file because
``project_enhancements/__init__`` imports ``frappe`` at module scope, which would put it out of
reach of the bench-free test tier — the same reason ``quality/scope_criteria.py`` sits there while
`Project Scope of Work` sits here.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_datetime

from erpnext_enhancements.quality import change_orders, stable_keys

#: How many times to retry a colliding name before giving up. One is enough: two people creating
#: a change order on the same project in the same instant is already unusual, three is a bug
#: somewhere else and a loop would hide it.
NAME_RETRIES = 1

#: Set on the document by the approve, record and revoke endpoints in ``api/change_order.py``.
#: Only a save carrying it may change an approval stamp.
APPROVAL_FLAG = "change_order_approval_transition"

#: The approval stamps, written only by those endpoints.
APPROVAL_FIELDS = (
	"pm_approved",
	"pm_approved_by",
	"pm_approved_on",
	"customer_approved",
	"customer_approved_on",
	"customer_approval_note",
)
CHECK_FIELDS = ("pm_approved", "customer_approved")
DATETIME_FIELDS = ("pm_approved_on", "customer_approved_on")

#: Roles whose Data Import keeps the stamps in the file (historical records).
IMPORT_ROLES = ("System Manager",)


def _trusted_write():
	"""True during migrate, install, a patch, or a Data Import run by a System Manager."""
	if frappe.flags.in_migrate or frappe.flags.in_install or frappe.flags.in_patch:
		return True
	if not getattr(frappe.flags, "in_import", None):
		return False
	return bool(set(IMPORT_ROLES) & set(frappe.get_roles()))


def _same(fieldname, old, new):
	"""Whether a stamp is unchanged, comparing a stored datetime with its text form the way
	Frappe's own set-only-once check does, and a Check as a number."""
	if fieldname in CHECK_FIELDS:
		return cint(old) == cint(new)
	if not old and not new:
		return True
	if fieldname in DATETIME_FIELDS and old and new:
		return get_datetime(old) == get_datetime(new)
	return old == new


class ChangeOrder(Document):
	def autoname(self):
		self.co_number = change_orders.next_number(self._used_numbers())
		self.name = change_orders.co_name(self.project, self.co_number)

	def _used_numbers(self):
		"""Numbers already used **on this project** — including cancelled ones.

		Cancelled change orders keep their number. Reusing it would put two different documents
		behind one number in somebody's email, and a voided change order is exactly the one
		people go back and look for.
		"""
		if not self.project:
			frappe.throw(_("A change order needs a project before it can be numbered."))
		return frappe.get_all(
			"Change Order",
			filters={"project": self.project},
			pluck="co_number",
			limit_page_length=0,
		)

	def before_insert(self):
		"""Retry once on a colliding name.

		Two people creating a change order on the same project at the same moment both compute
		the same next number. The collision surfaces on insert, and it can arrive as either
		exception: a primary-key clash raises ``DuplicateEntryError`` while a unique-index clash
		raises ``UniqueValidationError``. Catching only one of them makes this retry fail open,
		which is how a dedupe quietly stops deduping.
		"""
		self._mint_criterion_keys()

	def validate(self):
		self._refuse_amendment()
		self._guard_approvals()
		self._mint_criterion_keys()
		self._check_schedule_lines()
		self._derive()
		self._warn_unassigned_criteria()

	def before_submit(self):
		reasons = change_orders.blocking_reasons(self)
		if reasons:
			frappe.throw(
				"<ul>" + "".join(f"<li>{frappe.utils.escape_html(r)}</li>" for r in reasons) + "</ul>",
				title=_("Not ready to lock"),
			)

	def on_submit(self):
		self._derive()

	def before_cancel(self):
		# Here, not in on_cancel: Frappe 16 writes the row before on_cancel runs and skips
		# validate on a cancel, so a status derived in on_cancel is never stored (v1.898.2).
		self._derive()

	# ------------------------------------------------------------------ helpers

	def _refuse_amendment(self):
		if not self.get("amended_from"):
			return
		frappe.throw(
			_(
				"A change order cannot be amended. Amending would name it {0}-1, which is a second "
				"commercial instrument with almost the same name as the first. Cancel {0} and raise "
				"a new change order instead."
			).format(self.amended_from),
			title=_("Amendment refused"),
		)

	def _guard_approvals(self):
		"""The approval stamps change only through ``api/change_order.py``.

		``read_only`` hides a field in the Desk form; it is not checked on the server. So a new
		change order that arrives carrying an approval is refused, and a save of an existing one
		that changes a stamp is refused, unless the save came from one of the approve, record or
		revoke endpoints (:data:`APPROVAL_FLAG`). Migrate, install, patches and a System
		Manager's Data Import keep the values they write.
		"""
		if self.flags.get(APPROVAL_FLAG) or _trusted_write():
			return
		if self.is_new():
			if any(self.get(field) for field in APPROVAL_FIELDS):
				frappe.throw(
					_(
						"Approvals are recorded with the Approvals buttons on a saved change order, "
						"not entered on a new one."
					),
					frappe.PermissionError,
				)
			return
		before = self.get_doc_before_save()
		if not before:
			return
		for field in APPROVAL_FIELDS:
			if not _same(field, before.get(field), self.get(field)):
				frappe.throw(
					_(
						"Approvals are recorded and revoked with the Approvals buttons on this form, "
						"not by editing them."
					),
					frappe.PermissionError,
				)

	def _mint_criterion_keys(self):
		"""Every added criterion gets its stable key, minted once and never regenerated.

		The same identity the Scope of Work uses, so a criterion added by change order joins the
		inspection, the non-conformance and the corrective action on the same value — and
		inserting a row above it never repoints a closed record at a different standard.
		"""
		rows = self.get("added_criteria") or []
		stable_keys.mint_missing_keys(rows, frappe.generate_hash, "criterion_key")
		for row in rows:
			row.source = "Change Order"
			row.source_document = self.name

		duplicates = stable_keys.duplicate_keys(rows, "criterion_key")
		if duplicates:
			frappe.throw(
				_("Two added criteria share the key {0}. A result recorded against one of them "
				  "would be ambiguous.").format(", ".join(duplicates)),
				title=_("Duplicate criterion key"),
			)

	def _check_schedule_lines(self):
		"""Lines against the project's schedule of values: add one, change one up or down, or remove one.

		The arithmetic and every refusal are :mod:`erpnext_enhancements.estimating.sov_changes`. Here: the
		project's schedule must be locked (before that its lines are edited on the schedule itself), each
		line is resolved to the schedule's row and filled in (what it is worth now, what has been billed on
		it, what it will be), and the cost impact becomes the lines' sum, so the figure the customer
		approves is the one the schedule takes. A line that would go below what has been billed on it is
		refused with every reason at once. Runs on every save and again on submit, so a pay application
		certified in between is caught at the lock. A change order with no lines is a lump sum, as before.

		Once the customer has approved, the lines are what they approved: a save that would change them is
		refused until the approval is revoked, whoever saves it (the project manager's approval and the
		submit included). That includes the quiet case, a removal whose amount follows the line, after
		another change order moved the line in between.
		"""
		lines = self.get("sov_changes") or []
		if not lines:
			self.schedule_of_values = None
			return
		from erpnext_enhancements.estimating import sov_changes

		if not self.project:
			frappe.throw(_("Pick the project first: its schedule of values is what these lines change."))
		sov = frappe.db.get_value(
			"Schedule of Values", {"project": self.project}, ["name", "status"], as_dict=True
		)
		if not sov:
			frappe.throw(
				_(
					"Project {0} has no schedule of values, so there are no lines to change. Remove the lines and "
					"type the change order's cost impact instead."
				).format(frappe.utils.escape_html(self.project)),
				title=_("No schedule of values"),
			)
		if sov.status == "Closed":
			frappe.throw(
				_(
					"Schedule of values {0} is closed: its final pay application has been certified, so it takes "
					"no change order. Cancel the final application first."
				).format(sov.name),
				title=_("Billed out"),
			)
		if sov.status != "Locked":
			frappe.throw(
				_(
					"Lock schedule of values {0} first. Until it is locked its lines are not the contract yet, so "
					"change them on the schedule itself."
				).format(sov.name),
				title=_("Schedule not locked"),
			)
		self.schedule_of_values = sov.name
		rows = frappe.get_all(
			"Schedule of Values Line",
			filters={"parent": sov.name, "parenttype": "Schedule of Values"},
			fields=["line_key", "item_no", "description", "scheduled_value", "billed_to_date", "by_others"],
		)
		prepared, problems = sov_changes.prepare_lines(lines, rows, frappe.generate_hash)
		if problems:
			frappe.throw(
				"<ul>" + "".join(f"<li>{frappe.utils.escape_html(p)}</li>" for p in problems) + "</ul>",
				title=_("These lines cannot stand"),
			)
		before = self.get_doc_before_save() if not self.is_new() else None
		# Compared whenever the customer's approval stands on both sides, the approval endpoints' own saves
		# included: the project manager's approval is exactly the save on which a removal's amount, which
		# follows its line, would otherwise move to a figure the customer never saw. Only a revoke (the
		# approval going away) skips it.
		if before and cint(before.get("customer_approved")) and cint(self.get("customer_approved")):
			cents = sov_changes.pm.cents
			was = [
				((r.get("action") or "").title(), r.get("line_key"), cents(r.get("amount")))
				for r in before.get("sov_changes") or []
			]
			now = [(p["action"], p["line_key"], cents(p["amount"])) for p in prepared]
			if was != now:
				frappe.throw(
					_(
						"The customer approved these lines as they were, at {0}. As they stand now they come to {1}. "
						"Revoke the customer's approval, check the lines, and record the approval again."
					).format(
						sov_changes.money(cents(before.get("cost_impact"))),
						sov_changes.money(sov_changes.split(prepared)["net"]),
					),
					title=_("Approved lines changed"),
				)
		for row, values in zip(lines, prepared, strict=True):
			row.update(values)
		self.cost_impact = sov_changes.pm.dollars(sov_changes.split(prepared)["net"])
		if not (self.scope_addendum or "").strip():
			self.scope_addendum = "".join(
				f"<p>{frappe.utils.escape_html(sov_changes.describe(p))}</p>" for p in prepared
			)

	def _derive(self):
		"""Status and impact type, computed from what the document is.

		Neither is ever typed. A stored status beside ``docstatus``, or an impact type beside the
		sign of the money, is a second copy of a fact that is free to disagree with the first —
		and on a commercial instrument that disagreement is the argument.
		"""
		self.cost_impact_type = change_orders.impact_type(self.cost_impact)
		self.status = change_orders.derive_status(
			self.docstatus,
			pm_approved=self.pm_approved,
			customer_approved=self.customer_approved,
			executed_on=self.executed_on,
		)

	def _warn_unassigned_criteria(self):
		unassigned = change_orders.unassigned_added_criteria(self.get("added_criteria"))
		if not unassigned:
			return
		frappe.msgprint(
			_("These added criteria name no milestone, so no inspection will ever check them:")
			+ "<ul>"
			+ "".join(f"<li>{frappe.utils.escape_html(text)}</li>" for _key, text in unassigned)
			+ "</ul>"
			+ _("That may be right — some things are verified another way — but it is worth "
				"saying out loud on the scope most likely to be agreed in a hurry."),
			title=_("Sold, inspected by nothing"),
			indicator="orange",
		)


def insert_with_retry(doc):
	"""Insert a change order, recomputing its number once if the name is taken.

	Exposed as a function rather than buried in ``before_insert`` because the retry has to
	re-run ``autoname``, and a controller hook cannot rename the document it is already
	inserting.
	"""
	for attempt in range(NAME_RETRIES + 1):
		try:
			doc.insert()
			return doc
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			if attempt >= NAME_RETRIES:
				raise
			frappe.db.rollback()
			doc.name = None
			doc.co_number = None
	return doc
