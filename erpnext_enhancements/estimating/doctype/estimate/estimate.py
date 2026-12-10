# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Estimate: priced lines grouped by phase, built from a job-kind template, issuing a Quotation.

Milestone 1 of the estimating build (TASK-2026-02056; concept accepted 2026-11-04). Every save
prices the whole estimate again through :mod:`erpnext_enhancements.estimating.estimate_math`, so the
stored numbers are always the server's; the form's lines editor runs the JavaScript twin only to
show totals while you type.

Things this is careful about:

* **Rates are copied from the rate card when the estimate is made**, not read live. A rate card
  edited next month must never reprice a quote that already went out. The copy happens only while
  every rate on the estimate is still zero, so rates typed on a new estimate before its first save
  are kept.
* **Overrides are strings because "blank" and "0" mean different things** (D15: line -> phase ->
  estimate). A bad one names its row instead of being read as zero.
* **A phase row is added for any phase a line uses**, and for the phase it nests under, so the
  quotation and the totals never meet a line with no phase row.
* **An estimate links to an opportunity or a project, never both** (the operations manager and the CEO,
  2026-12-09). A new job's estimate names its opportunity; one on a project is a change order. An older
  estimate that names both keeps them until one of the two links is changed, and then it must lose one.
* **The labor burden and insurance are multipliers**, 0 or 1 (none) or inside their band: the burden 1 to
  3, insurance 1 to 1.25 (``estimate_math.FACTOR_BANDS``); everything else is a percent. A line's or phase's insurance override is a multiplier as well (see ``estimate_math``).
* **A superseded revision is read-only.** The newer revision is the one to change; the old one is
  the record of what was quoted. So is a change order request once it is decided, Approved or Not
  Approved (:data:`DECIDED_STATUSES`, the 2026-12-10 meeting): Approved made its Change Order, which is
  now the record, and a Not Approved one is revised into a new revision.
* **A custom line can wait for review** (the 2026-12-10 meeting), behind Estimating Settings, off by
  default. The status is the server's on every save (:func:`rules.review_status`); the browser's copy
  of it is ignored, so a line cannot approve itself.
* **Cost and margin are at permlevel 1**, readable by Estimator, Finance Team, Executive Team and
  System Manager only (the 2026-09-21 rule). In milestone 1 those are also the only roles that can
  open an Estimate at all; the permlevel is what keeps cost hidden when sales and project roles are
  given read access later.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.estimating import links, rules
from erpnext_enhancements.estimating.doctype.estimating_settings.estimating_settings import review_switches

RATE_FIELDS = (
	"labor_rate",
	"labor_burden_factor",
	"tax_pct",
	"markup_material",
	"markup_equipment",
	"markup_subcontract",
	"markup_expense",
	"contingency_pct",
	"insurance_factor",
	"fee_pct",
	"commission_pct",
)

LINE_OVERRIDES = (
	"markup_override",
	"contingency_override",
	"insurance_override",
	"fee_override",
	"commission_override",
)
PHASE_OVERRIDES = ("contingency_override", "insurance_override", "fee_override", "commission_override")

LINE_RESULTS = (
	"base_cost",
	"tax_amount",
	"burden_pct",
	"burden_amount",
	"cost_amount",
	"markup_pct",
	"markup_amount",
	"cost_of_work",
	"contingency_pct",
	"contingency_amount",
	"insurance_pct",
	"insurance_amount",
	"fee_pct",
	"fee_amount",
	"commission_pct",
	"commission_amount",
	"amount",
	"unit_price",
	"margin_amount",
	"margin_pct",
)

LINE_INPUTS = (
	"phase_number",
	"description",
	"cost_type",
	"cost_code",
	"basis",
	"by_others",
	"qty",
	"uom",
	"unit_cost",
	"sheet_price",
) + LINE_OVERRIDES


DECIDED_STATUSES = rules.DECIDED_STATUSES
FROZEN_STATUSES = ("Superseded",) + DECIDED_STATUSES


def default_rate_card():
	return frappe.db.get_value("Estimate Rate Card", {"is_default": 1, "disabled": 0}, "name")


def catalog_keys():
	"""Every enabled template line's description as :func:`rules.catalog_key`: what is not a custom line."""
	rows = frappe.db.sql(
		"""
		select line.description
		from `tabEstimate Template Line` line
		join `tabEstimate Template` tpl on tpl.name = line.parent
		where line.parenttype = 'Estimate Template' and coalesce(tpl.disabled, 0) = 0
		"""
	)
	return {rules.catalog_key(row[0]) for row in rows if rules.catalog_key(row[0])}


def review_recipients():
	"""Who the custom-line notice goes to: enabled desk users in a reviewing role who can open estimates."""
	users = frappe.db.sql(
		"""
		select distinct u.name, u.email
		from `tabUser` u
		join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
		where u.enabled = 1 and u.user_type = 'System User' and r.role in %(roles)s
		""",
		{"roles": rules.REVIEW_ROLES},
		as_dict=True,
	)
	return sorted(
		u.email for u in users if u.email and frappe.has_permission("Estimate", "read", user=u.name)
	)


class Estimate(Document):
	def before_insert(self):
		if not self.rate_card:
			self.rate_card = default_rate_card()
		if self.rate_card and not any(em.rate_is_set(f, self.get(f)) for f in RATE_FIELDS):
			self.copy_rates_from(self.rate_card)

	def copy_rates_from(self, rate_card):
		if not frappe.db.exists("Estimate Rate Card", rate_card):
			frappe.throw(_("Rate card {0} was not found.").format(escape_html(rate_card)))
		card = frappe.get_cached_doc("Estimate Rate Card", rate_card)
		for field in RATE_FIELDS:
			self.set(field, card.get(field) or 0)

	def on_trash(self):
		# The Estimate and its Quotation Link each other; this clears the links so either can go first.
		links.release_estimate(self)

	def validate(self):
		self.refuse_frozen_edit()
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value(
				"Global Defaults", "default_company"
			)
		if not self.prepared_by:
			self.prepared_by = frappe.session.user
		self.check_links()
		self.check_factors()
		self.set_job_kind()
		self.clean_lines()
		self.set_review_status()
		self.add_missing_phases()
		self.price()

	def on_update(self):
		self.notify_reviewers()

	def check_links(self):
		"""An opportunity or a project, never both (the 2026-12-09 meeting). The form locks the other field once
		one is picked; this is the rule for imports, the API and an older estimate that has both. That older
		one is left alone until a link on it is changed, so it saves as it is until somebody touches them, and
		its New Revision carries the same two (``api/estimating.new_revision`` sets ``links_copied``), or the
		revision could not be made at all."""
		if not (self.opportunity and self.project):
			return
		if self.is_new() and getattr(self.flags, "links_copied", None):
			return
		if self.is_new() or self.has_value_changed("opportunity") or self.has_value_changed("project"):
			frappe.throw(
				_(
					"An estimate links to an opportunity or a project, not both. Use the opportunity for a new job "
					"and the project only for a change order; clear the other one."
				),
				title=_("Opportunity or Project"),
			)

	def check_factors(self):
		for field in em.FACTOR_FIELDS:
			problem = em.factor_problem(field, self.get(field))
			if problem:
				frappe.throw(
					_("{0}: {1}").format(escape_html(_(self.meta.get_label(field))), escape_html(problem))
				)

	def set_job_kind(self):
		"""The job kind follows the ticked value streams. It is hidden and read-only, and the quotation adds
		sales tax for a Product job, so unticking the last stream clears it rather than leaving the old kind
		in charge of the tax (review of A2, 2026-12-08). A new estimate with no stream ticked, from an import
		or an older client, keeps the kind it was given."""
		kind = rules.job_kind_for(rules.ticked_streams(self))
		if kind:
			self.job_kind = kind
		elif not self.is_new() and any(self.has_value_changed(field) for field, _name in rules.STREAMS):
			self.job_kind = ""

	def refuse_frozen_edit(self):
		if self.is_new() or self.flags.from_revision:
			return
		status = frappe.db.get_value("Estimate", self.name, "status")
		if status == "Superseded":
			frappe.throw(
				_(
					"This revision is superseded and stays as it was quoted. Change the newer revision instead."
				),
				title=_("Superseded"),
			)
		if status in DECIDED_STATUSES:
			frappe.throw(
				_(
					"This change order request was marked {0} and stays as it was decided. Start a new revision to "
					"change it."
				).format(_(status))
				if status == "Not Approved"
				else _(
					"This change order request was approved and made its Change Order, which is now the record. "
					"A further change is a new change order request."
				),
				title=_(status),
			)

	def set_review_status(self):
		"""Each line's custom-line review (:func:`rules.review_status`), decided here from the stored rows.

		``_flagged`` keeps the lines this save newly marked Needs Review, for :meth:`notify_reviewers`. A new
		revision's first save carries ``flags.review_copied`` (``api/estimating.new_revision``): its rows
		are new, but what the old revision approved stays approved. With the review off and no line ever
		reviewed, nothing is read: every line is simply blank."""
		self._flagged = []
		review_on, _notice = review_switches()
		before_doc = None if self.is_new() else self.get_doc_before_save()
		before = {row.name: row for row in (before_doc.lines if before_doc else []) if row.name}
		copied = bool(self.is_new() and getattr(self.flags, "review_copied", None))
		reviewed = [r for r in before.values() if r.get("review_status")]
		if copied:
			reviewed += [l for l in self.lines if l.get("review_status")]
		if not review_on and not reviewed:
			for line in self.lines:
				line.review_status = ""
				line.reviewed_by = None
				line.reviewed_on = None
			return
		known = catalog_keys()
		for line in self.lines:
			prev = before.get(line.name) if line.name else None
			if prev is not None:
				was, by, on = (
					prev.get("review_status") or "",
					prev.get("reviewed_by"),
					prev.get("reviewed_on"),
				)
			elif copied:
				was, by, on = (
					line.get("review_status") or "",
					line.get("reviewed_by"),
					line.get("reviewed_on"),
				)
			else:
				was, by, on = "", None, None
			status = rules.review_status(line, prev, known, review_on, copied)
			if status not in (rules.REVIEW_ONE_OFF, rules.REVIEW_CATALOG):
				by, on = None, None
			line.review_status = status
			line.reviewed_by = by
			line.reviewed_on = on
			if status == rules.REVIEW_NEEDED and was != rules.REVIEW_NEEDED:
				self._flagged.append(line)

	def notify_reviewers(self):
		"""A bell notice to the reviewers when this save flagged a custom line, if Estimating Settings says so.

		Type "Alert", which frappe never emails (``notification_skip_email_types`` at v16.63). Never fails
		the save: an estimate that saved is worth more than the notice about it."""
		flagged = getattr(self, "_flagged", None) or []
		if not flagged:
			return
		_review_on, notice_on = review_switches()
		if not notice_on:
			return
		try:
			from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

			users = review_recipients()
			if not users:
				return
			names = ", ".join(line.description for line in flagged[:3])
			more = len(flagged) - 3
			enqueue_create_notification(
				users,
				{
					"type": "Alert",
					"document_type": "Estimate",
					"document_name": self.name,
					"subject": _("{0}: {1} custom line(s) need review: {2}").format(
						escape_html(self.title or self.name),
						len(flagged),
						escape_html(names + (_(" and {0} more").format(more) if more > 0 else "")),
					),
					"from_user": frappe.session.user,
				},
			)
		except Exception:
			frappe.log_error(title="Estimating: custom line notice not sent", message=frappe.get_traceback())

	def clean_lines(self):
		for line in self.lines:
			line.phase_number = em.phase_number(line.phase_number)
			line.description = (line.description or "").strip()
			line.cost_code = rules.normalize_code(line.cost_code)
			# The Fountain Cost Codes activity, its own field beside the phase (choice C1-B): "50" saves as
			# "050", blank stays blank (counted, never refused: D4), 970 Rework is refused (C10).
			activity = rules.normalize_activity(line.get("activity_code"))
			if activity != (line.get("activity_code") or ""):
				line.activity_code = activity
			problem = rules.code_problem(line.cost_code) or rules.activity_problem(activity)
			if problem:
				frappe.throw(
					_("Line {0} ({1}): {2}").format(line.idx, escape_html(line.description), problem)
				)
			if not line.cost_type:
				line.cost_type = rules.default_cost_type(line.cost_code) or "Material"
			if line.cost_type not in em.COST_TYPES:
				frappe.throw(
					_("Line {0}: cost type {1} is not one of {2}.").format(
						line.idx, escape_html(line.cost_type), ", ".join(em.COST_TYPES)
					)
				)
			if (line.qty or 0) < 0 or (line.unit_cost or 0) < 0 or (line.sheet_price or 0) < 0:
				frappe.throw(
					_(
						"Line {0} ({1}): quantity, cost and price cannot be negative. A credit belongs on a change order."
					).format(line.idx, escape_html(line.description))
				)
			if line.cost_type in em.BURDENED_COST_TYPES:
				# Labor takes no markup, and its markup override is hidden: a leftover from when the line was
				# another type would refuse the save over a field nobody can see, or come back on a switch.
				line.markup_override = ""
			for field in LINE_OVERRIDES:
				line.set(field, self.clean_override(line.get(field), _("Line {0}").format(line.idx), field))
		for phase in self.phases:
			phase.phase_number = em.phase_number(phase.phase_number)
			for field in PHASE_OVERRIDES:
				phase.set(
					field,
					self.clean_override(phase.get(field), _("Phase {0}").format(phase.phase_number), field),
				)
		seen = set()
		for phase in self.phases:
			if phase.phase_number in seen:
				frappe.throw(_("Phase {0} is listed twice.").format(phase.phase_number))
			seen.add(phase.phase_number)

	@staticmethod
	def clean_override(raw, where, field):
		if field.replace("_override", "") in em.FACTOR_OVERHEADS:
			# A multiplier: "3%" or a 2 meaning 2% is refused, not stored as x3 or x2 (review of A4). 0 means
			# none, as at the estimate level, so it is stored as an explicit 1; blank still inherits.
			problem = em.factor_problem(field, raw)
			if problem:
				frappe.throw(_("{0}: {1}").format(where, escape_html(problem)))
			value = em.parse_rate(raw)
			if value is None:
				return ""
			return em.shown(value or 1)  # every digit, as the patch writes it: "1.020625" stays whole
		try:
			value = em.parse_rate(raw)
		except (TypeError, ValueError):
			label = field.replace("_override", "").replace("_", " ")
			frappe.throw(
				_("{0}: the {1} override must be a number or blank, not {2}.").format(
					where, label, escape_html(raw)
				)
			)
		if value is None:
			return ""
		if value < 0 or value > 1000:
			frappe.throw(_("{0}: {1}% is not a usable rate.").format(where, value))
		return f"{value:g}"

	def add_missing_phases(self):
		missing = rules.missing_phases(
			[p.phase_number for p in self.phases], [l.phase_number for l in self.lines]
		)
		for number in missing:
			self.append("phases", {"phase_number": number, "label": rules.phase_label(number)})
		ordered = sorted(self.phases, key=lambda p: p.phase_number or 0)
		for idx, phase in enumerate(ordered, start=1):
			phase.idx = idx
			if not phase.label:
				phase.label = rules.phase_label(phase.phase_number)
		self.phases = ordered

	def price(self):
		estimate = {f: self.get(f) for f in RATE_FIELDS}
		phases = [
			{"phase_number": p.phase_number, **{f: p.get(f) for f in PHASE_OVERRIDES}} for p in self.phases
		]
		lines = [{f: l.get(f) for f in LINE_INPUTS} for l in self.lines]
		priced = em.price_estimate(estimate, phases, lines)
		for line, result in zip(self.lines, priced["lines"]):
			for field in LINE_RESULTS:
				line.set(field, result[field])
			line.needs_cost = 1 if result["needs_cost"] else 0
		for phase in self.phases:
			bucket = priced["phases"].get(str(phase.phase_number)) or {}
			phase.amount = bucket.get("amount", 0)
			phase.cost_amount = bucket.get("cost_amount", 0)
			phase.line_count = bucket.get("line_count", 0)
		t = priced["totals"]
		self.total_amount = t["amount"]
		self.line_count = t["line_count"]
		self.missing_cost_count = t["missing_cost"]
		self.missing_code_count = t["missing_code"]
		self.allowance_count = t["allowance_count"]
		self.total_cost = t["cost_amount"]
		self.margin_amount = t["margin_amount"]
		self.margin_pct = t["margin_pct"]
		self.commission_amount = t["commission_amount"]
		self.net_margin_amount = t["net_margin_amount"]
		self.net_margin_pct = t["net_margin_pct"]
		return priced
