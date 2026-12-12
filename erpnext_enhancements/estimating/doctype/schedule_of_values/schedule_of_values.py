# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Schedule of Values: the contract broken into the lines the customer signed.

Estimating milestone 2. Pay applications bill against these lines month by month
(``Pay Application``); the arithmetic is :mod:`erpnext_enhancements.estimating.pay_app_math`.

Things this is careful about:

* **No cost and no markup, anywhere on this document** (TASK-2026-02117). It is handed to a
  customer or a general contractor, so the fields are absent rather than hidden: a permlevel field
  that exists is one export or print format away from leaving the building.
* **A line's identity is its ``line_key``**, minted once (``quality.stable_keys``) and never
  regenerated. A pay application chains month to month by key, so reordering, renumbering or
  rewording rows never repoints a line that has been billed.
* **Manual is the day-one basis**, not a fallback: most jobs have no estimate. "From an estimate"
  fills the lines once (``api/estimating.make_schedule_of_values``) and they stay editable.
* **A locked schedule is the contract breakdown.** Nobody types over its lines' values; scope changes
  arrive only by change order. A change order with lines (``Change Order Line``, v1.909.0) adds a line,
  changes one up or down, or removes one, and approving it writes the schedule itself
  (:meth:`ScheduleofValues.apply_change_orders`): a changed line keeps its row at its new value, a
  removed one stays at zero, flagged, and an added one becomes a change-order row. A lump-sum change
  order is one change-order row at its price (``add_change_orders``). It cannot lock while the lines
  and the contract sum disagree, and it cannot unlock once a pay application has been certified
  against it or a change order has changed its lines.
* **Every approved change is a dated entry in the change history** (``change_log``), derived on every
  save from the approved change orders, never typed. A pay application reads a line's value as it
  stood at the end of its period from it, and the G702 splits additions from deductions with it. The
  arithmetic is :mod:`erpnext_enhancements.estimating.sov_changes`.
* **A billed line cannot be deleted**: the delete is refused with the line's name, never orphaned.
* **A closed schedule is billed out** (B9): its final pay application has been certified, so it takes
  no change order either. Canceling that application reopens it.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html, flt, getdate

from erpnext_enhancements.estimating import pay_app_math as pm
from erpnext_enhancements.estimating import sov_changes
from erpnext_enhancements.quality import stable_keys

#: What a locked schedule's base lines may not change.
FROZEN = ("scheduled_value", "description", "by_others")


def _name(row):
	return escape_html(f"{row.get('item_no') or ''} {row.get('description') or ''}".strip())


def _differs(prior, row):
	if (prior.get("description") or "").strip() != (row.get("description") or "").strip():
		return True
	return any(flt(prior.get(f)) != flt(row.get(f)) for f in FROZEN if f != "description")


def billed_keys(schedule):
	"""Line keys that appear on a certified pay application of this schedule, with or without work.

	A row with nothing billed yet still sits on the certificate: a change order row moved its lines 2
	and 3 the moment it appeared. So appearing is what counts, not a non-zero amount.
	"""
	if not schedule or not frappe.db.table_exists("Pay Application Line"):
		return set()
	rows = frappe.db.sql(
		"""select distinct pal.line_key from `tabPay Application Line` pal
		join `tabPay Application` pa on pa.name = pal.parent
		where pa.schedule_of_values = %s and pa.docstatus = 1""",
		(schedule,),
	)
	return {r[0] for r in rows}


def estimate_phase_labels(schedule):
	"""The phase labels of the estimate a schedule was made from, ``{phase_number: label}``, or ``{}``.

	The fallback title for a schedule or pay application line with no ``phase_label`` of its own, which is
	every line made before v1.901.0: without it an older schedule's groups would take the default labels
	instead of its estimate's (TEST's SOV-26-0001 group 200, "Site preparation" on its estimate, would read
	"200 Groundwork and prep"). Read, never written back, so a certified application is never touched. The labels are what the quotation already showed the
	customer, so no permission is asked beyond the schedule's own."""
	estimate = frappe.db.get_value("Schedule of Values", schedule, "estimate") if schedule else None
	if not estimate:
		return {}
	rows = frappe.get_all(
		"Estimate Phase",
		filters={"parent": estimate, "parenttype": "Estimate", "parentfield": "phases"},
		fields=["phase_number", "label"],
	)
	return {int(r.phase_number or 0): (r.label or "").strip() for r in rows if r.phase_number and r.label}


def has_certified(schedule):
	return bool(frappe.db.exists("Pay Application", {"schedule_of_values": schedule, "docstatus": 1}))


class ScheduleofValues(Document):
	def validate(self):
		if not self.title:
			self.title = self.project
		if not self.company:
			self.company = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value(
				"Global Defaults", "default_company"
			)
		self.hold_status()
		self.refuse_second_schedule()
		stable_keys.mint_missing_keys(self.lines, frappe.generate_hash, "line_key")
		self.refuse_duplicates()
		self.check_rates()
		self.check_change_orders()
		self.guard_locked_and_billed()
		for row in self.lines:
			if row.by_others:
				row.scheduled_value = 0
		self.apply_change_orders()
		self.refuse_duplicates()
		self.total_up()

	def hold_status(self):
		"""Status moves only through ``lock_schedule`` / ``unlock_schedule``, which write it with db_set
		after their own checks. A save never changes it: read_only is not enforced on a save at v16.56
		(``frappe.client.set_value`` and the REST update just save), so a typed status would skip both."""
		before = self.get_doc_before_save() if not self.is_new() else None
		# The retainage figures are the pay application's (refresh_billed), written without touching
		# modified, so a form open across a certify would save its stale copy back: the stored one wins.
		for field in ("status", "locked_on", "locked_by", "retainage_held", "retainage_released"):
			self.set(field, before.get(field) if before else None)
		if not self.status:
			self.status = "Draft"

	def refuse_second_schedule(self):
		if not self.project:
			return
		other = frappe.db.get_value(
			"Schedule of Values", {"project": self.project, "name": ["!=", self.name or ""]}, "name"
		)
		if other:
			frappe.throw(
				_("Project {0} already has schedule of values {1}. A job bills against one schedule.").format(
					escape_html(self.project), other
				)
			)

	def check_change_orders(self):
		"""A change-order row is its Change Order, exactly: an approved one of this project, at its price
		and approval date. The row cannot be typed to say anything else.

		A change order with lines (it names this schedule in ``schedule_of_values``) may have several rows,
		one per line it adds, and their values come from :meth:`apply_change_orders`, so here they are only
		checked. A lump-sum change order has exactly one row, at its price."""
		seen = set()
		self.flags.change_order_numbers = {}
		for row in self.lines:
			if not row.change_order:
				continue
			co = frappe.db.get_value(
				"Change Order",
				row.change_order,
				[
					"project",
					"docstatus",
					"customer_approved",
					"cost_impact",
					"customer_approved_on",
					"co_number",
					"schedule_of_values",
				],
				as_dict=True,
			)
			if not co or co.project != self.project or co.docstatus != 1 or not co.customer_approved:
				frappe.throw(
					_("{0} is not a submitted, customer-approved change order of project {1}.").format(
						escape_html(row.change_order), escape_html(self.project)
					)
				)
			self.flags.change_order_numbers[row.change_order] = co.co_number or 0
			row.by_others = 0
			row.approved_on = getdate(co.customer_approved_on) if co.customer_approved_on else None
			if co.get("schedule_of_values"):
				continue
			if row.change_order in seen:
				frappe.throw(
					_("Change order {0} is on the schedule twice.").format(escape_html(row.change_order))
				)
			seen.add(row.change_order)
			row.scheduled_value = flt(co.cost_impact)

	def refuse_duplicates(self):
		dupes = stable_keys.duplicate_keys(self.lines, "line_key")
		if dupes:
			frappe.throw(
				_("Two rows share a line key (a duplicated row). Delete the copy and add a new row.")
			)
		seen, repeated = set(), []
		for row in self.lines:
			number = (row.item_no or "").strip()
			if number and number in seen:
				repeated.append(escape_html(number))
			seen.add(number)
		if repeated:
			frappe.throw(_("Item numbers are used twice: {0}").format(", ".join(repeated)))

	def check_rates(self):
		for label, value in (
			(_("Retainage on work"), self.retainage_pct),
			(_("Retainage on stored materials"), self.stored_retainage_pct),
		):
			if flt(value) < 0 or flt(value) > 100:
				frappe.throw(_("{0} must be between 0 and 100%.").format(label))
		for step in self.retainage_steps or []:
			for value in (step.from_percent_complete, step.work_pct, step.stored_pct):
				if flt(value) < 0 or flt(value) > 100:
					frappe.throw(
						_("Retainage step {0}: every percent must be between 0 and 100.").format(step.idx)
					)
		if self.billing_mode == "Milestones":
			total = sum(flt(m.percent) for m in self.milestones or [])
			if total > 100.0001:
				frappe.throw(_("The milestones add up to {0}%, more than the whole contract.").format(total))
			for m in self.milestones or []:
				m.amount = pm.dollars(pm.share(pm.cents(self.contract_sum), m.percent))

	def guard_locked_and_billed(self):
		before = self.get_doc_before_save() if not self.is_new() else None
		if not before:
			return
		old = {r.line_key: r for r in before.lines if r.line_key}
		new = {r.line_key: r for r in self.lines if r.line_key}
		# Billed to date is written by the pay application (refresh_billed) without touching modified, so a
		# form open across a certify would save its stale copy back. The stored figure always wins.
		for key, row in new.items():
			row.billed_to_date = old[key].billed_to_date if key in old else 0
		billed = billed_keys(self.name)
		gone = [r for key, r in old.items() if key not in new]
		billed_gone = [_name(r) for r in gone if r.line_key in billed]
		if billed_gone:
			frappe.throw(
				_(
					"These lines have been billed on a certified pay application and cannot be deleted: {0}"
				).format(", ".join(billed_gone))
			)
		if before.status not in ("Locked", "Closed"):
			return
		closed = before.status == "Closed"
		if flt(before.contract_sum) != flt(self.contract_sum):
			frappe.throw(_("The schedule is locked: its contract sum changes only through a change order."))
		for field, label in (
			("project", _("project")),
			("billing_mode", _("billing mode")),
			("stored_materials", _("stored materials setting")),
		):
			if (before.get(field) or "") != (self.get(field) or ""):
				frappe.throw(
					_(
						"The schedule is locked: its {0} is part of how the job bills and cannot change."
					).format(label)
				)
		milestones = lambda doc: [((m.milestone or "").strip(), flt(m.percent)) for m in doc.milestones or []]  # noqa: E731
		if milestones(before) != milestones(self):
			frappe.throw(_("The schedule is locked: its milestones cannot change."))
		# The terms the job was signed on: unticking "held", or changing a rate or a step, mid-job would
		# change what every later application holds (and unticking would release retainage nobody has
		# agreed to release). Frozen at lock; accounting can still override one application's rate for
		# that period's work (permlevel 1). Earlier retainage stays held either way (keep holding).
		terms = lambda doc: (  # noqa: E731
			bool(doc.retainage_applies),
			flt(doc.retainage_pct),
			flt(doc.stored_retainage_pct),
			[
				(flt(x.from_percent_complete), flt(x.work_pct), flt(x.stored_pct))
				for x in doc.retainage_steps or []
			],
		)
		if terms(before) != terms(self):
			frappe.throw(_("The schedule is locked: its retainage terms cannot change."))
		changed = []
		for key, row in new.items():
			prior = old.get(key)
			if prior is None:
				if closed:
					frappe.throw(
						_(
							"The final pay application of this schedule has been certified, so it takes no new "
							"lines, change orders included. Cancel the final application first."
						)
					)
				if not row.change_order:
					changed.append(_name(row))
				continue
			# A row's change order is part of its identity: blanking it would turn an approved change
			# order into a base line that can be retyped (and then let the order be canceled), and
			# naming one on a base row would do the reverse. Neither moves on a locked schedule.
			if (prior.change_order or "") != (row.change_order or ""):
				changed.append(_name(row))
				continue
			if prior.change_order:
				continue
			if _differs(prior, row):
				changed.append(_name(row))
		changed += [_name(r) for r in gone if not r.change_order]
		if changed:
			frappe.throw(
				_(
					"The schedule is locked, so its lines are the contract breakdown. A change in scope is a change "
					"order. Changed: {0}"
				).format(", ".join(changed))
			)

	def _line_change_orders(self):
		"""The approved change orders with lines that change this schedule, ``{name: row}``."""
		if not self.name or not frappe.db.table_exists("Change Order Line"):
			return {}
		rows = frappe.get_all(
			"Change Order",
			filters={"schedule_of_values": self.name, "docstatus": 1, "customer_approved": 1},
			fields=["name", "project", "co_number", "customer_approved_on"],
		)
		return {r.name: r for r in rows if r.project == self.project}

	def apply_change_orders(self):
		"""Write every approved change order onto the rows, and the change history (``change_log``).

		Derived from scratch on every save, so canceling a change order takes it back off exactly. A line
		that is not a change-order row is worth what it was signed at plus every approved change to it;
		what it was signed at is its stored value less the part change orders made (``co_adjustment``),
		read from the stored copy, never from what a save sent. A change order that adds a line gets its
		row here, numbered ``CO-03`` (or ``CO-03.1``, ``CO-03.2`` for several). A change that would take
		a line below what has been billed on it, or past nothing, is refused, as the change order itself
		refuses it; so is a cancel that would, because a later change order still changes the same line.
		"""
		line_cos = self._line_change_orders()
		numbers = self.flags.change_order_numbers or {}
		changes = []
		if line_cos:
			rows = frappe.get_all(
				"Change Order Line",
				filters={"parent": ["in", list(line_cos)], "parenttype": "Change Order"},
				fields=["parent", "idx", "action", "line_key", "item_no", "description", "amount"],
				order_by="idx asc",
			)
			for line in rows:
				co = line_cos[line.parent]
				changes.append(
					{
						"change_order": line.parent,
						"co_number": co.co_number or 0,
						"approved_on": getdate(co.customer_approved_on) if co.customer_approved_on else None,
						"action": line.action,
						"line_key": line.line_key,
						"item_no": line.item_no or "",
						"description": line.description or "",
						"amount": line.amount,
						"idx": line.idx,
					}
				)
			sov_changes.add_item_numbers(changes)
			by_key = {r.line_key: r for r in self.lines if r.line_key}
			taken = {(r.item_no or "").strip().lower() for r in self.lines if (r.item_no or "").strip()}
			for entry in changes:
				if entry["action"] != sov_changes.ADD:
					continue
				if entry["line_key"] in by_key:
					entry["item_no"] = by_key[entry["line_key"]].item_no or entry["item_no"]
					continue
				if entry["item_no"].lower() in taken:  # somebody typed CO-03 on a line already
					entry["item_no"] = f"{entry['change_order']}.{entry['idx']}"
				taken.add(entry["item_no"].lower())
		for row in self.lines:
			if row.change_order and row.change_order not in line_cos:
				changes.append(
					{
						"change_order": row.change_order,
						"co_number": numbers.get(row.change_order, 0),
						"approved_on": row.approved_on,
						"action": sov_changes.ADD,
						"line_key": row.line_key,
						"item_no": row.item_no or "",
						"description": row.description or "",
						"amount": row.scheduled_value,
						"idx": 0,
					}
				)
		entries = sov_changes.ledger(changes)

		before = self.get_doc_before_save() if not self.is_new() else None
		prior = {r.line_key: r for r in (before.lines if before else []) if r.line_key}
		originals = {}
		for row in self.lines:
			if row.change_order or not row.line_key:
				continue
			made = pm.cents(prior[row.line_key].get("co_adjustment")) if row.line_key in prior else 0
			originals[row.line_key] = pm.cents(row.scheduled_value) - made
		result = sov_changes.apply(self.lines, entries, originals)
		if result["orphans"]:
			frappe.throw(
				"<ul>"
				+ "".join(
					"<li>"
					+ _("{0} cannot leave the schedule: change order {1} changes it. Cancel {1} first.").format(
						escape_html(sov_changes.line_name(e.get("item_no"), e.get("description"))),
						escape_html(e.get("change_order") or ""),
					)
					+ "</li>"
					for e in result["orphans"]
				)
				+ "</ul>",
				title=_("A changed line is missing"),
			)

		# The change orders this save applies for the first time get the floor checked again, against the
		# billed to date as stored now (guard_locked_and_billed has restored it): a pay application
		# certified between the change order's last save and its approval is caught here.
		applied_before = {r.change_order for r in (before.get("change_log") or [])} if before else set()
		fresh = {
			e["line_key"]
			for e in entries
			if e["change_order"] in line_cos
			and e["change_order"] not in applied_before
			and e["action"] != sov_changes.ADD
		}
		if fresh:
			current = [
				{
					"line_key": r.line_key,
					"item_no": r.item_no,
					"description": r.description,
					"billed_to_date": r.billed_to_date,
					"scheduled_value": prior[r.line_key].scheduled_value if r.line_key in prior else r.scheduled_value,
				}
				for r in self.lines
			]
			problems = sov_changes.floor_refusals(current, result["values"], fresh)
			if problems:
				frappe.throw(
					"<ul>" + "".join(f"<li>{escape_html(p)}</li>" for p in problems) + "</ul>",
					title=_("Below what has been billed"),
				)

		# Every other row whose value moved is held to the same rules, plus "not past nothing" and "a removed
		# row stays at nothing". Above all this catches a cancel: an older change order canceled while a later
		# one still changes the same line takes the later one's arithmetic out from under it (+1,000 then
		# -3,500 to exactly what was billed; cancel the +1,000 and the line sits 1,000 below the billed
		# figure). drop_canceled_change_order saves the schedule inside the cancel, so this refuses the cancel.
		in_force = {e["change_order"] for e in entries}
		canceled = {}
		touched = set()
		for r in (before.get("change_log") or []) if before else []:
			touched.add(r.line_key)
			if r.change_order and r.change_order not in in_force:
				canceled.setdefault(r.change_order, r.approved_on)
		standing = sov_changes.standing_refusals(
			self.lines,
			entries,
			result["values"],
			originals,
			{key: pm.cents(r.scheduled_value) for key, r in prior.items()},
			touched=touched,
			canceled=canceled,
		)
		if standing:
			frappe.throw(
				"<ul>" + "".join(f"<li>{escape_html(p)}</li>" for p in standing) + "</ul>",
				title=_("Cancel the later change order first") if canceled else _("A line would be left wrong"),
			)

		for row in self.lines:
			value = result["values"].get(row.line_key)
			if value:
				row.update(value)
		for row in result["new_rows"]:
			self.append("lines", dict(row, by_others=0))
		self.set("change_log", [])
		for e in entries:
			self.append(
				"change_log",
				{
					"change_order": e["change_order"],
					"approved_on": e["approved_on"] or None,
					"action": e["action"],
					"item_no": e["item_no"],
					"description": e["description"],
					"amount": e["amount"],
					"line_key": e["line_key"],
				},
			)

	def total_up(self):
		"""The lines as signed (``scheduled_total``, which must equal the contract sum to lock) and what
		change orders did to the contract (``change_order_total``): their own rows plus what they added to
		or took off the other lines."""
		base = [r for r in self.lines if not r.change_order]
		changes = [r for r in self.lines if r.change_order]
		made = sum(pm.cents(r.get("co_adjustment")) for r in base)
		scheduled = sum(pm.cents(r.scheduled_value) for r in base) - made
		change = sum(pm.cents(r.scheduled_value) for r in changes) + made
		self.scheduled_total = pm.dollars(scheduled)
		self.change_order_total = pm.dollars(change)
		self.difference = pm.dollars(pm.cents(self.contract_sum) - scheduled)
		self.contract_sum_to_date = pm.dollars(pm.cents(self.contract_sum) + change)
		self.billed_to_date = pm.dollars(sum(pm.cents(r.billed_to_date) for r in self.lines))

	def lock_problems(self):
		"""Why this schedule cannot lock yet, all at once."""
		out = []
		if not [r for r in self.lines if not r.by_others and not r.change_order]:
			out.append(_("Add the lines the customer signed."))
		if pm.cents(self.difference):
			out.append(
				_("The lines add up to {0}, not the contract sum of {1}.").format(
					frappe.format_value(self.scheduled_total, {"fieldtype": "Currency"}),
					frappe.format_value(self.contract_sum, {"fieldtype": "Currency"}),
				)
			)
		if self.billing_mode == "Milestones":
			total = sum(pm.cents(m.percent) for m in self.milestones or [])
			if total != 10000:
				out.append(
					_(
						"The milestones add up to {0}%. Billing by milestones needs them to total 100%."
					).format(pm.dollars(total))
				)
		missing = [_name(r) for r in self.lines if not (r.description or "").strip()]
		if missing:
			out.append(_("Every line needs a description."))
		return out

	def on_trash(self):
		if has_certified(self.name):
			frappe.throw(_("A pay application has been certified against this schedule, so it is kept."))
