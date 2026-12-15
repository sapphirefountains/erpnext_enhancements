# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Server-side controller for the **Travel Trip** doctype.

A Travel Trip is the non-submittable hub of the Travel Management module:
a crew of travelers (``travelers`` -> Trip Traveler), logistics child tables
(``flights`` / ``accommodations`` / ``ground_transport`` / ``freight`` /
``other_costs`` / ``mileage``), an itinerary (``itinerary`` -> Trip Agenda) and
the trip's files (``documents`` -> Trip Document: boarding passes,
confirmations, a site map; never a receipt, which stays on its cost row). The lifecycle is
a plain ``status`` Select (Planning -> Booked -> In Progress -> Completed ->
Closed); In Progress and Completed are auto-advanced from the trip dates by
``travel_management.tasks.auto_advance_trip_statuses``, Booked and Closed are
manual. There is deliberately no Workflow and no submit step — trips are
edited collaboratively until Closed.

Expense Claims / Employee Advances / Vehicle Logs are created explicitly via
``travel_management.api`` (never as a save side-effect) and link back through
their ``custom_travel_trip`` custom field; their status is mirrored onto the
traveler rows by ``travel_management.integrations``.

IMPORTANT: the parent must never grow an ``employee`` field. The Employee
dashboard's Travel Trip count resolves the default ``employee`` fieldname
through the Trip Traveler child table (frappe ``get_filter`` falls back to
child-table metas) — a parent field with that name would silently zero it.

Form behaviour is layered on by ``public/js/travel_trip.js`` and the map by
``public/js/travel/travel_trip_map.js`` (hooks.py ``doctype_js``).
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import date_diff, flt, getdate, now_datetime

from erpnext_enhancements.travel_management import (
	COST_TABLES,
	RELATED_PARTY_DOCTYPES,
	TRAVEL_COORDINATOR_ROLES,
	TRAVEL_FOR_DOCTYPES,
	expense_claims_available,
)
from erpnext_enhancements.travel_management import trip_prefill
from erpnext_enhancements.travel_management.completeness import find_gaps, repeated_freight_groups

# Status transitions a plain Employee may perform manually. Coordinators are
# unrestricted; the date-driven transitions belong to the daily job.
EMPLOYEE_ALLOWED_TRANSITIONS = {
	("Planning", "Booked"),
	("Booked", "Planning"),
	("Completed", "Closed"),
}


def get_travel_settings():
	return frappe.get_cached_doc("Travel Settings")


def user_is_travel_coordinator(user=None):
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return bool(TRAVEL_COORDINATOR_ROLES & set(frappe.get_roles(user)))


def _has_travel_backlink(doctype):
	"""True only when ``doctype``'s table exists *and* carries the fixture-managed
	``custom_travel_trip`` back-link.

	HRMS is optional, so Expense Claim / Employee Advance / Vehicle Log may be
	absent entirely. ``has_column`` raises ``TableMissingError`` for a missing
	table (it returns False only for a missing column on a table that exists), so
	gate on ``table_exists`` first — otherwise rollups/cleanup crash on a
	no-HRMS site."""
	return frappe.db.table_exists(doctype) and frappe.db.has_column(
		doctype, "custom_travel_trip"
	)


class TravelTrip(Document):
	"""Validation pipeline + financial rollups; document creation lives in api.py."""

	def onload(self):
		# Tell the form whether HRMS is around so it can hide the Expense
		# Claim / Employee Advance / Vehicle Log create buttons (api.py also
		# refuses those endpoints with a clear message). HRMS is optional.
		self.set_onload("expense_claims_available", expense_claims_available())
		# The trip checklist (a bed every night, travel both ways, confirmation
		# numbers, costs) for the form's headline. savedocs runs onload again
		# after every save, so the headline follows the edits. The paperwork gaps
		# (check "documents") come along as data, and travel_trip.js tallies them
		# apart as a quiet "N files not attached yet" line: they are never in the
		# headline's count (completeness.counted_gaps / files_not_attached).
		self.set_onload("trip_gaps", find_gaps(self))

	def before_insert(self):
		# v1.887.0: a new trip for a Project or an Opportunity fills its blanks from the job
		# (the trip's first day, its crew, notes for the crew, a job-site stop), and a trip
		# made from the Project's Connections adopts that Project as Travel For. Never raises.
		trip_prefill.apply_to_doc(self)

	def validate(self):
		self._before = self.get_doc_before_save()
		self._check_closed_lock()
		self._validate_dates()
		self._validate_travel_for()
		self._validate_travelers()
		self._validate_cost_rows()
		self._validate_trip_files()
		self._compute_mileage()
		self._compute_per_diem()
		self._compute_rollups()
		self._handle_status_change()

	def on_trash(self):
		"""Block deletion while submitted financial documents point here;
		unlink drafts (and Leads/Opportunities, and the trips copied from this
		one, which are provenance only).

		Every query is guarded by ``_has_travel_backlink``: the HRMS doctypes may
		be absent entirely, and the ``custom_travel_trip`` back-link fields are
		fixture-managed Custom Fields that may not exist yet mid-migrate or on a
		partially set-up site.
		"""
		linked = []
		for doctype in ("Expense Claim", "Employee Advance", "Vehicle Log"):
			if not _has_travel_backlink(doctype):
				continue
			for row in frappe.get_all(
				doctype,
				filters={"custom_travel_trip": self.name},
				fields=["name", "docstatus"],
			):
				if row.docstatus == 1:
					linked.append(f"{doctype} {row.name}")
				else:
					frappe.db.set_value(doctype, row.name, "custom_travel_trip", None)
		if linked:
			frappe.throw(
				_("Cannot delete {0}: submitted documents are linked to it ({1}). Cancel them first.").format(
					self.name, ", ".join(linked)
				)
			)
		for doctype in ("Lead", "Opportunity"):
			if not _has_travel_backlink(doctype):
				continue
			frappe.db.set_value(
				doctype, {"custom_travel_trip": self.name}, "custom_travel_trip", None
			)
		# A copy names the trip it was copied from (``copied_from``, Plan a Trip's "Copy a
		# past trip"). That is provenance too: frappe's link check runs after on_trash and would
		# otherwise refuse to delete any trip that had ever been copied. The copies' `modified`
		# is left alone, so a copy open on the Plan a Trip page still saves.
		frappe.db.set_value(
			"Travel Trip", {"copied_from": self.name}, "copied_from", None, update_modified=False
		)

	def get_invalid_links(self, *args, **kwargs):
		"""frappe's link check, once ``copied_from`` is settled (``_settle_copied_from``).
		frappe v16 runs it from ``_validate_links``, before ``before_insert`` and before
		``validate``, so this is the one hook early enough; ``check_if_latest`` has already
		loaded the stored row by then.

		Every argument goes through to frappe untouched. frappe 16.63 calls this with
		``prefetched=`` (the link values ``_validate_links`` batch-reads up front), and the
		fixed ``(self, is_submittable=False)`` this used to declare raised ``TypeError`` on every
		save of a trip until v1.920.1. Whatever frappe sends next has to reach it the same way."""
		self._settle_copied_from()
		return super().get_invalid_links(*args, **kwargs)

	def _settle_copied_from(self):
		"""``copied_from`` is the server's to write, and it is provenance only, so it never
		refuses a save. On an update the stored value wins: ``planner.save_plan`` sets it on a
		first save and never again, and the source trip's ``on_trash`` clears it without
		touching ``modified``. A Desk form opened before that delete still posts the deleted
		name, and frappe's link check would refuse the save as "Could not find Copied From",
		on a field nobody can edit. A source trip that is gone is dropped, not checked: a copy
		restored from Deleted Document after its source was deleted too comes back copied from
		nothing."""
		before = self.get_doc_before_save()
		if before is not None:
			self.copied_from = before.get("copied_from")
		if self.get("copied_from") and not frappe.db.exists("Travel Trip", self.copied_from):
			self.copied_from = None

	# ------------------------------------------------------------------ dates

	def _validate_dates(self):
		if getdate(self.end_date) < getdate(self.start_date):
			frappe.throw(_("End Date cannot be before Start Date."))

		start, end = getdate(self.start_date), getdate(self.end_date)
		clamped = []
		for traveler in self.travelers:
			traveler.from_date = traveler.from_date or self.start_date
			traveler.to_date = traveler.to_date or self.end_date
			if getdate(traveler.from_date) < start:
				traveler.from_date = self.start_date
				clamped.append(traveler.employee_name or traveler.employee)
			if getdate(traveler.to_date) > end:
				traveler.to_date = self.end_date
				clamped.append(traveler.employee_name or traveler.employee)
			if getdate(traveler.to_date) < getdate(traveler.from_date):
				frappe.throw(
					_("Traveler {0}: To Date cannot be before From Date.").format(
						traveler.employee_name or traveler.employee
					)
				)
		if clamped:
			frappe.msgprint(
				_("Traveler dates were clamped to the trip dates for: {0}").format(
					", ".join(sorted(set(clamped)))
				),
				alert=True,
			)

		out_of_range = []
		for row in self.mileage:
			if row.date and not (start <= getdate(row.date) <= end):
				out_of_range.append(_("Mileage row {0} ({1})").format(row.idx, row.date))
		for row in self.other_costs:
			if row.expense_date and not (start <= getdate(row.expense_date) <= end):
				out_of_range.append(_("Other Costs row {0} ({1})").format(row.idx, row.expense_date))
		if out_of_range:
			# Tolerated on purpose (pre-trip purchases, late receipts) — just flag it.
			frappe.msgprint(
				_("Dates outside the trip range: {0}").format("; ".join(out_of_range)), alert=True
			)

	# ------------------------------------------------------- business reason

	def _validate_travel_for(self):
		if self.travel_for_doctype and self.travel_for_doctype not in TRAVEL_FOR_DOCTYPES:
			frappe.throw(
				_("Travel For must be one of: {0}").format(", ".join(TRAVEL_FOR_DOCTYPES))
			)
		for stop in self.itinerary:
			if stop.related_party_doctype and stop.related_party_doctype not in RELATED_PARTY_DOCTYPES:
				frappe.throw(
					_("Itinerary row {0}: Related Party must be one of: {1}").format(
						stop.idx, ", ".join(RELATED_PARTY_DOCTYPES)
					)
				)

		# Mirror fields consumed by Expense Claim generation, the Project
		# dashboard count and the billable-costs report.
		self.project = (
			self.travel_for_name if self.travel_for_doctype == "Project" else None
		)
		self.customer = self._derive_customer()

	def _derive_customer(self):
		if not (self.travel_for_doctype and self.travel_for_name):
			return None
		if self.travel_for_doctype == "Customer":
			return self.travel_for_name
		if self.travel_for_doctype == "Project":
			return frappe.db.get_value("Project", self.travel_for_name, "customer")
		if self.travel_for_doctype == "Opportunity":
			party_type, party = frappe.db.get_value(
				"Opportunity", self.travel_for_name, ["opportunity_from", "party_name"]
			) or (None, None)
			return party if party_type == "Customer" else None
		return None  # Lead has no customer yet

	# -------------------------------------------------------------- travelers

	def _validate_travelers(self):
		if not self.travelers:
			frappe.throw(_("A Travel Trip needs at least one traveler."))

		seen = set()
		for traveler in self.travelers:
			if traveler.employee in seen:
				frappe.throw(
					_("Traveler {0} appears more than once.").format(
						traveler.employee_name or traveler.employee
					)
				)
			seen.add(traveler.employee)

		leads = [t for t in self.travelers if t.is_trip_lead]
		if not leads:
			self.travelers[0].is_trip_lead = 1
		elif len(leads) > 1:
			frappe.throw(_("Only one traveler can be the Trip Lead."))

		# A traveler row with financial history must not be deleted — the
		# linked Expense Claim / Advance would dangle.
		if self._before:
			current = {t.name for t in self.travelers}
			for old in self._before.travelers:
				if old.name in current:
					continue
				if old.expense_claim or old.employee_advance or old.per_diem_claimed:
					frappe.throw(
						_(
							"Cannot remove traveler {0}: an Expense Claim or Employee Advance is linked to them. Cancel those documents first."
						).format(old.employee_name or old.employee)
					)

	# -------------------------------------------------------------- cost rows

	def _validate_cost_rows(self):
		traveler_employees = {t.employee for t in self.travelers}

		for fieldname in COST_TABLES:
			for row in self.get(fieldname):
				if fieldname == "ground_transport" and row.transport_type == "Company Fleet":
					# Fleet usage is never reimbursed.
					row.paid_by = "Company"
					row.paid_by_traveler = None
				if row.paid_by == "Employee":
					if not row.paid_by_traveler:
						frappe.throw(
							_("{0} row {1}: Paid By Traveler is required for employee-paid costs.").format(
								_(self.meta.get_label(fieldname)), row.idx
							)
						)
					if row.paid_by_traveler not in traveler_employees:
						frappe.throw(
							_("{0} row {1}: {2} is not a traveler on this trip.").format(
								_(self.meta.get_label(fieldname)), row.idx, row.paid_by_traveler
							)
						)

		for row in self.mileage:
			if row.traveler not in traveler_employees:
				frappe.throw(
					_("Mileage row {0}: {1} is not a traveler on this trip.").format(
						row.idx, row.traveler
					)
				)

	# ------------------------------------------------------------- trip files

	def _validate_trip_files(self):
		"""The rules the trip's files keep on every save, the form's included (Plan a Trip's
		own checks are in ``planner.merge_documents``, on its saves only).

		* **A receipt is never a trip file.** A receipt is money, which the trip views,
		  ``/itinerary`` and the emails never carry, and every Trip Document is shown to the
		  crew. frappe v16 reuses a ``file_url`` for the same content uploaded again to the
		  same trip, so paperwork uploaded first and the same PDF later as a cost's Receipt
		  would be one URL on both, in either order. Refused here, naming both.
		* **A shipment's id is its own.** The grid's Duplicate copies the hidden
		  ``booking_group`` too (``completeness.repeated_freight_groups``); the copy's is
		  cleared, so the two shipments' files, checklist and money stay apart.
		"""
		receipts = {}
		for fieldname in COST_TABLES:
			for row in self.get(fieldname) or []:
				url = str(getattr(row, "attachment", None) or "").strip()
				if url and url not in receipts:
					receipts[url] = (fieldname, row)
		for document in self.get("documents") or []:
			url = str(getattr(document, "file", None) or "").strip()
			if url not in receipts:
				continue
			fieldname, row = receipts[url]
			frappe.throw(
				_(
					"Trip Documents row {0} ({1}) is also the Receipt on {2} row {3}. A receipt is money and stays with its cost, where the trip views never show it: remove it from Trip Documents, or take it off that cost's Receipt."
				).format(
					document.idx,
					getattr(document, "title", None) or url.rsplit("/", 1)[-1],
					_(self.meta.get_label(fieldname)),
					row.idx,
				)
			)

		for row in repeated_freight_groups(self.get("freight") or []):
			row.booking_group = None

	# ------------------------------------------------------ computed amounts

	def _compute_mileage(self):
		# The rate is kept to a tenth of a cent (both rate fields carry precision 3, because the
		# rate we reimburse is $0.725 a mile), so miles x rate can land between cents:
		# 43 x 0.725 = 31.175. The amount is money, rounded to its own field's precision
		# (cents), so the row and every total summed from it read 31.18.
		settings = get_travel_settings()
		for row in self.mileage:
			if row.expense_claim:
				continue  # claimed rows are frozen
			if not flt(row.rate):
				row.rate = flt(settings.mileage_rate)
			row.amount = flt(flt(row.distance) * flt(row.rate), row.precision("amount"))

	def _compute_per_diem(self):
		settings = get_travel_settings()
		rate_row = next(
			(r for r in settings.per_diem_rates if r.travel_type == self.travel_type), None
		)
		changed_after_claim = []

		for traveler in self.travelers:
			if traveler.per_diem_claimed:
				# Frozen: the amount already sits on an Expense Claim.
				if self._before:
					old = next(
						(t for t in self._before.travelers if t.name == traveler.name), None
					)
					if old and (
						str(old.from_date) != str(traveler.from_date)
						or str(old.to_date) != str(traveler.to_date)
					):
						changed_after_claim.append(traveler.employee_name or traveler.employee)
				continue
			if not traveler.per_diem_eligible:
				traveler.per_diem_amount = 0
				continue

			rate = flt(traveler.per_diem_override_rate) or (
				flt(rate_row.daily_rate) if rate_row else 0
			)
			pct = flt(rate_row.first_last_day_percent) if rate_row else 100
			days = date_diff(traveler.to_date, traveler.from_date) + 1
			if days <= 1:
				traveler.per_diem_amount = rate * pct / 100
			else:
				traveler.per_diem_amount = rate * (days - 2) + 2 * rate * pct / 100

		if changed_after_claim:
			frappe.msgprint(
				_(
					"Per diem was already claimed for {0}; their dates changed but the claimed amount stays frozen. Adjust the Expense Claim manually if needed."
				).format(", ".join(changed_after_claim)),
				alert=True,
				indicator="orange",
			)

	def _compute_rollups(self):
		estimated = actual = company_paid = employee_paid = 0
		for fieldname in COST_TABLES:
			for row in self.get(fieldname):
				estimated += flt(row.estimated_cost)
				actual += flt(row.cost)
				if row.paid_by == "Employee":
					employee_paid += flt(row.cost)
				else:
					company_paid += flt(row.cost)

		per_diem = sum(flt(t.per_diem_amount) for t in self.travelers)
		mileage = sum(flt(m.amount) for m in self.mileage)

		self.total_per_diem = per_diem
		self.total_mileage_amount = mileage
		self.total_estimated_cost = estimated + per_diem + mileage
		self.total_actual_cost = actual + per_diem + mileage
		self.total_company_paid = company_paid
		# Per diem and mileage are always owed to the traveler.
		self.total_employee_paid = employee_paid + per_diem + mileage

		if self.is_new():
			self.total_claimed_amount = 0
			self.total_advance_amount = 0
		else:
			self.total_claimed_amount = self._linked_total(
				"Expense Claim", "total_claimed_amount"
			)
			self.total_advance_amount = self._linked_total("Employee Advance", "advance_amount")

	def _linked_total(self, doctype, amount_field):
		if not _has_travel_backlink(doctype):
			return 0  # fixture-managed back-link field not applied yet
		# Query builder: frappe 16 rejects SQL functions as get_all field strings.
		from frappe.query_builder.functions import Sum

		table = frappe.qb.DocType(doctype)
		rows = (
			frappe.qb.from_(table)
			.select(Sum(table[amount_field]).as_("total"))
			.where((table.custom_travel_trip == self.name) & (table.docstatus < 2))
		).run(as_dict=True)
		return flt(rows[0].total) if rows else 0

	# ----------------------------------------------------------------- status

	def _handle_status_change(self):
		old_status = self._before.status if self._before else None
		if old_status == self.status:
			return

		if self.is_new():
			if self.status not in ("Planning", "Booked") and not user_is_travel_coordinator():
				frappe.throw(_("New trips start in Planning or Booked."))
		elif not user_is_travel_coordinator():
			if (old_status, self.status) not in EMPLOYEE_ALLOWED_TRANSITIONS:
				frappe.throw(
					_(
						"You cannot move this trip from {0} to {1}. In Progress and Completed advance automatically from the trip dates; ask a Travel Coordinator for anything else."
					).format(_(old_status or "Planning"), _(self.status))
				)

		if self.status == "Booked" and old_status != "Booked":
			self.booked_on = now_datetime()
		if self.status == "Closed" and old_status != "Closed":
			self.closed_on = now_datetime()
			self._warn_unclaimed_on_close()

	def _warn_unclaimed_on_close(self):
		"""A warning for whoever closes the trip while it still shows money owed to someone —
		never a refusal: closing stays possible, and the close goes ahead.

		Whoever closes it may be a traveler (Completed -> Closed is in
		EMPLOYEE_ALLOWED_TRANSITIONS), so it says what they need to know. With HRMS, owed means
		"not yet on an Expense Claim", as it always has. Without it (production, where HRMS
		cannot be installed: accounting_intake/actions/receipt_expense.py) nothing is ever on a
		claim, so the claim wording fired on every close and asked for something nobody could
		make. There it says who is owed, that accounting reimburses them from the trip, how many
		employee-paid costs still have no receipt, and that a closed trip is a Travel
		Coordinator's to change (_check_closed_lock), so a receipt added later means asking one
		to reopen it. Per diem and mileage take no receipt (the operations manager, 2026-09-28)."""
		owed = {}  # employee -> amount still owed to them from this trip
		unreceipted = 0  # employee-paid cost rows with nothing in their Receipt field
		for fieldname in COST_TABLES:
			for row in self.get(fieldname):
				if row.paid_by == "Employee" and not row.expense_claim:
					owed[row.paid_by_traveler] = owed.get(row.paid_by_traveler, 0) + flt(row.cost)
					if not row.get("attachment"):
						unreceipted += 1
		for row in self.mileage:
			if not row.expense_claim:
				owed[row.traveler] = owed.get(row.traveler, 0) + flt(row.amount)
		for traveler in self.travelers:
			if traveler.per_diem_eligible and not traveler.per_diem_claimed:
				owed[traveler.employee] = owed.get(traveler.employee, 0) + flt(traveler.per_diem_amount)
		unclaimed = sum(owed.values())
		if not unclaimed:
			return
		amount = frappe.format_value(unclaimed, {"fieldtype": "Currency"})

		if expense_claims_available():
			frappe.msgprint(
				_(
					"This trip is being closed with {0} of employee-paid costs, per diem or mileage not yet on an Expense Claim."
				).format(amount),
				indicator="orange",
			)
			return

		# Who is owed, in the crew's order; someone owed who is no longer on it comes last.
		crew = [t.employee for t in self.travelers]
		names = {t.employee: t.employee_name or t.employee for t in self.travelers}
		who = [
			names.get(employee) or employee
			for employee in sorted(
				(employee for employee, value in owed.items() if employee and flt(value)),
				key=lambda employee: crew.index(employee) if employee in crew else len(crew),
			)
		]
		parts = [
			_(
				"This trip is being closed while it shows {0} owed to {1} for employee-paid costs, per diem or mileage. Accounting reimburses that from the trip; there is no claim to make."
			).format(amount, ", ".join(who) if who else _("its travelers"))
		]
		if unreceipted == 1:
			parts.append(_("1 employee-paid cost has no receipt attached yet."))
		elif unreceipted:
			parts.append(_("{0} employee-paid costs have no receipt attached yet.").format(unreceipted))
		parts.append(
			_(
				"Only a Travel Coordinator can change a closed trip, so a receipt attached after this means asking one to reopen it. Per diem and mileage need no receipts."
			)
		)
		frappe.msgprint(" ".join(parts), indicator="orange")

	def _check_closed_lock(self):
		if self._before and self._before.status == "Closed" and not user_is_travel_coordinator():
			frappe.throw(
				_(
					"This trip is Closed. Ask a Travel Coordinator to reopen it before making changes."
				)
			)
