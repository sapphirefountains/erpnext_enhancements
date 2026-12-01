# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Percent-complete accounting: the WIP schedule's data and the month-end entry. The frappe glue.

The arithmetic and every rule are in :mod:`erpnext_enhancements.estimating.wip_math` (no frappe,
tested without a bench). This module asks the database what that module cannot:

* **Which jobs.** Every Locked or Closed Schedule of Values, read with ``frappe.get_list`` so a person
  sees only the jobs they may read, locked on or before the date. One schedule per project.
* **Contract, as of the date**, from the latest certified Pay Application whose period ended on or
  before it (``contract_sum_to_date``, G702 line 3), else the schedule's contract sum to date.
* **Billed, as of the date: what was invoiced, by posting date** (``wip_math.billed_as_of``). The net
  total of the submitted Sales Invoices made from the job's pay applications (B8,
  ``Sales Invoice.custom_pay_application``) and posted by the date, because that is when the revenue
  reaches the ledger. What the latest certified application says (G702 line 4) but no invoice has yet
  billed is shown beside it. Where Sales Invoice has no such link, billed is G702 line 4.
* **Cost to date, as of the date**, from what ERPNext records against the project:

  - submitted **Purchase Invoice** lines for non-stock, non-asset items (``base_net_amount``, the
    project on the line or else on the invoice: the same union ``budget_rollup`` uses, since either
    alone drops lines). A stock item bought for the job sits in a warehouse until it is used;
  - **stock issued** to the project: Stock Entry GL rows on Expense accounts carrying the project;
  - **Journal Entry** GL rows on Expense accounts carrying the project;
  - submitted **Timesheet** costing that did not come from the kiosk (a Timesheet Detail with
    ``custom_job_interval`` set is a kiosk interval synced at clock-out, already counted below);
  - **kiosk labor**: each closed Job Interval's ``labor_cost``, stamped from the pay rate in force.

  Not counted: purchase orders, which are commitments, not cost.
* **What is missing**: kiosk hours with no labor cost (open, or no pay rate), purchase-order lines
  with no price, purchase-order value not yet invoiced, cost naming no budget category, and stock
  bought for the job but not yet issued to it.
* **The EAC**, from the job's **Estimated Cost at Completion** (revisions effective on or before the
  date) or, with none, the project's budget lines.

Cost and revenue figures are read with SQL and ``frappe.get_all``, not ``get_list``: the WIP report
admits only Accounts Manager and System Manager, and ``get_list`` on Job Interval or Project would
apply permissions those roles were never meant to need. The jobs themselves come through
``get_list``, so nobody sees a job they cannot open.
"""

import frappe
from frappe import _
from frappe.utils import escape_html, getdate, nowdate

from erpnext_enhancements.estimating import pay_app_math as pm
from erpnext_enhancements.estimating import wip_math

SETTINGS = "WIP Accounting Settings"
EAC_DOCTYPE = "Estimated Cost at Completion"
JOB_STATES = ("Locked", "Closed")
SOV_FIELDS = ["name", "project", "customer", "company", "status", "contract_sum_to_date", "locked_on"]
APP_FIELDS = [
	"name",
	"schedule_of_values",
	"application_no",
	"period_to",
	"contract_sum_to_date",
	"total_completed_stored",
]
BUDGET_CATEGORY_FIELD = "custom_budget_category"
#: The Custom Field on Timesheet Detail naming the kiosk interval it was synced from (api/time_kiosk).
KIOSK_LINK_FIELD = "custom_job_interval"
#: The Custom Field on Sales Invoice naming the Pay Application it bills (B8, estimating/invoicing).
INVOICE_LINK_FIELD = "custom_pay_application"


# ----------------------------------------------------------------------------- jobs


def contracted_jobs(as_of, company=None, project=None):
	"""``[{project, schedule_of_values, customer, contract_sum, billed_to_date}]`` as of ``as_of``."""
	as_of = getdate(as_of)
	filters = {"status": ["in", list(JOB_STATES)]}
	if project:
		filters["project"] = project
	schedules = frappe.get_list("Schedule of Values", filters=filters, fields=SOV_FIELDS, limit_page_length=0)
	schedules = [
		s
		for s in schedules
		if s.get("project")
		and (not s.get("locked_on") or getdate(s.get("locked_on")) <= as_of)
		and (not company or not s.get("company") or s.get("company") == company)
	]
	names = [s.name for s in schedules]
	apps = (
		frappe.get_list(
			"Pay Application",
			filters={"schedule_of_values": ["in", names], "docstatus": 1, "period_to": ["<=", as_of]},
			fields=APP_FIELDS,
			limit_page_length=0,
		)
		if names
		else []
	)
	latest = {}
	for app in apps:
		key = app.get("schedule_of_values")
		if key not in latest or int(app.get("application_no") or 0) > int(
			latest[key].get("application_no") or 0
		):
			latest[key] = app
	linked, invoiced = invoiced_by_schedule(names, as_of)
	jobs = []
	for sov in sorted(schedules, key=lambda s: s.get("project") or ""):
		app = latest.get(sov.name)
		billed, uninvoiced, basis = wip_math.billed_as_of(
			pm.cents((app or {}).get("total_completed_stored")),
			pm.cents(invoiced.get(sov.name)),
			linked,
		)
		jobs.append(
			{
				"project": sov.get("project"),
				"schedule_of_values": sov.name,
				"customer": sov.get("customer"),
				"contract_sum": (app or sov).get("contract_sum_to_date") or 0,
				"billed_to_date": pm.dollars(billed),
				"uninvoiced": pm.dollars(uninvoiced),
				"billed_basis": basis,
			}
		)
	return jobs


#: Matches a pay-application Sales Invoice, or a credit note against one (a return carries no link
#: of its own, so it is matched through ``return_against``).
_LINKED_INVOICES = f"""
	  from `tabSales Invoice` si
	  left join `tabSales Invoice` original
	         on si.is_return = 1 and original.name = si.return_against
	 where coalesce(nullif(si.{INVOICE_LINK_FIELD}, ''), original.{INVOICE_LINK_FIELD}) is not null
"""


def linked_invoices(docstatus, company=None, on_or_before=None, on_or_after=None):
	"""Pay-application invoices and the credit notes against them: ``name``, ``posting_date``,
	``modified``, ``amount`` (``base_net_total``). Empty where Sales Invoice has no link (B8 absent)."""
	if not _has_column("Sales Invoice", INVOICE_LINK_FIELD):
		return []
	where, values = ["si.docstatus = %(docstatus)s"], {"docstatus": docstatus}
	if company:
		where.append("si.company = %(company)s")
		values["company"] = company
	if on_or_before:
		where.append("si.posting_date <= %(before)s")
		values["before"] = str(getdate(on_or_before))
	if on_or_after:
		where.append("si.posting_date >= %(after)s")
		values["after"] = str(getdate(on_or_after))
	return _sql(
		"select si.name, si.posting_date, si.modified, si.base_net_total as amount"
		+ _LINKED_INVOICES
		+ "".join(f" and {w}" for w in where)
		+ " order by si.posting_date, si.name",
		values,
	)


def month_end_entries(company=None):
	"""Every uncanceled month-end entry (not its reversal): ``[{"period", "name", "creation"}]``."""
	filters = {"cheque_no": ["like", "WIP-%"], "docstatus": ["<", 2]}
	if company:
		filters["company"] = company
	out = []
	for je in frappe.get_all("Journal Entry", filters=filters, fields=["name", "cheque_no", "creation"]):
		marker = je.get("cheque_no") or ""
		if len(marker) == 11 and marker[4:8].isdigit() and marker[8] == "-" and marker[9:].isdigit():
			out.append({"period": marker[4:], "name": je.get("name"), "creation": je.get("creation")})
	return out


def stale(company=None):
	"""The month-end entries an invoice submitted after them has made stale (``wip_math.stale_entries``)."""
	entries = month_end_entries(company)
	if not entries:
		return []
	earliest = min(e["period"] for e in entries) + "-01"
	return wip_math.stale_entries(entries, linked_invoices(1, company=company, on_or_after=earliest))


def invoiced_by_schedule(schedules, as_of):
	"""``(linked, {schedule: invoiced dollars})``: the net total of submitted Sales Invoices made from
	each schedule's pay applications and posted on or before ``as_of``, less the credit notes against
	them. ``linked`` is False where Sales Invoice has no link to Pay Application (B8 not installed);
	then nothing is read.

	A credit note (``is_return``) never carries the link itself: B8 keeps it off so a return is never
	taken for the application's own invoice. It is matched through ``return_against`` instead, and its
	``base_net_total`` is already negative, so billed drops by what was credited, as the ledger's
	revenue does. An amended invoice keeps the link (B8 copies it from ``amended_from``), and the
	canceled original is docstatus 2, so an amendment is counted once."""
	if not _has_column("Sales Invoice", INVOICE_LINK_FIELD):
		return False, {}
	if not schedules:
		return True, {}
	rows = _sql(
		f"""
		select pa.schedule_of_values as sov, sum(si.base_net_total) as amount
		  from `tabSales Invoice` si
		  left join `tabSales Invoice` original
		         on si.is_return = 1 and original.name = si.return_against
		  join `tabPay Application` pa
		         on pa.name = coalesce(nullif(si.{INVOICE_LINK_FIELD}, ''), original.{INVOICE_LINK_FIELD})
		 where si.docstatus = 1 and si.posting_date <= %(as_of)s
		   and pa.schedule_of_values in %(schedules)s
		 group by pa.schedule_of_values
		""",
		{"as_of": str(getdate(as_of)), "schedules": tuple(schedules)},
	)
	return True, {r.get("sov"): r.get("amount") or 0 for r in rows}


# ----------------------------------------------------------------------------- cost


def _by_project(rows, key="amount"):
	return {r.get("project"): r.get(key) or 0 for r in rows or []}


def _has_column(doctype, column):
	try:
		return bool(frappe.db.has_column(doctype, column))
	except Exception:
		return False


def _sql(query, values):
	try:
		return frappe.db.sql(query, values, as_dict=True)
	except Exception:
		# A table missing (the kiosk not installed, ERPNext's own test bootstrap) is "nothing recorded",
		# which the coverage line then reports; it is never a crash of a month-end report.
		frappe.log_error(
			title="WIP schedule: a cost source could not be read", message=frappe.get_traceback()
		)
		return []


def cost_sources(projects, as_of):
	"""``{project: sources}`` for :func:`wip_math.cost_to_date` and :func:`wip_math.coverage`."""
	projects = [p for p in dict.fromkeys(projects or []) if p]
	if not projects:
		return {}
	as_of = str(getdate(as_of))
	values = {"projects": tuple(projects), "as_of": as_of, "as_of_end": f"{as_of} 23:59:59.999999"}

	category = (
		f"ifnull(nullif(pii.{BUDGET_CATEGORY_FIELD}, ''), '') = ''"
		if _has_column("Purchase Invoice Item", BUDGET_CATEGORY_FIELD)
		else "1"
	)
	# A stock item bought for the job is inventory until it is issued (then it is cost through the Stock
	# Entry below), and an asset is never job cost: counting either here would count stock twice.
	held = "(ifnull(item.is_stock_item, 0) = 1 or ifnull(pii.is_fixed_asset, 0) = 1)"
	pi = _sql(
		f"""
		select ifnull(nullif(pii.project, ''), pi.project) as project,
		       sum(pii.base_net_amount) as total,
		       sum(case when {held} then 0 else pii.base_net_amount end) as amount,
		       sum(case when {held} then pii.base_net_amount else 0 end) as stock,
		       sum(case when {held} then 0 when {category} then pii.base_net_amount else 0 end) as unclassified
		  from `tabPurchase Invoice Item` pii
		  join `tabPurchase Invoice` pi on pi.name = pii.parent
		  left join `tabItem` item on item.name = pii.item_code
		 where pi.docstatus = 1 and pi.posting_date <= %(as_of)s
		   and ifnull(nullif(pii.project, ''), pi.project) in %(projects)s
		 group by 1
		""",
		values,
	)
	gl = _sql(
		"""
		select gle.project, gle.voucher_type, sum(gle.debit - gle.credit) as amount
		  from `tabGL Entry` gle
		  join `tabAccount` acc on acc.name = gle.account
		 where gle.voucher_type in ('Journal Entry', 'Stock Entry') and gle.is_cancelled = 0
		   and gle.posting_date <= %(as_of)s and acc.root_type = 'Expense'
		   and gle.project in %(projects)s
		 group by gle.project, gle.voucher_type
		""",
		values,
	)
	je = [r for r in gl if r.get("voucher_type") == "Journal Entry"]
	issued = [r for r in gl if r.get("voucher_type") == "Stock Entry"]
	# Every closed kiosk interval is synced into a Timesheet Detail at clock-out with costing_amount =
	# burdened rate x hours (api/time_kiosk.sync_interval_to_timesheet), and its labor_cost is counted
	# from the Job Interval below. Those rows are left out here, or kiosk labor counts twice.
	not_kiosk = (
		f"and ifnull(td.{KIOSK_LINK_FIELD}, '') = ''"
		if _has_column("Timesheet Detail", KIOSK_LINK_FIELD)
		else ""
	)
	ts = _sql(
		f"""
		select td.project, sum(ifnull(td.costing_amount, 0)) as amount
		  from `tabTimesheet Detail` td
		  join `tabTimesheet` t on t.name = td.parent
		 where t.docstatus = 1 and td.project in %(projects)s and td.from_time <= %(as_of_end)s
		   {not_kiosk}
		 group by td.project
		""",
		values,
	)
	kiosk = _sql(
		"""
		select project,
		       sum(case when ifnull(labor_cost, 0) > 0 then labor_cost else 0 end) as amount,
		       sum(case when ifnull(labor_cost, 0) > 0 then 0
		                else greatest(timestampdiff(second, start_time, ifnull(end_time, now()))
		                              - ifnull(total_paused_seconds, 0), 0) end) / 3600 as uncosted_hours
		  from `tabJob Interval`
		 where project in %(projects)s and start_time <= %(as_of_end)s
		 group by project
		""",
		values,
	)
	po = _sql(
		"""
		select ifnull(nullif(poi.project, ''), po.project) as project,
		       sum(poi.base_net_amount) as amount,
		       sum(case when ifnull(poi.base_net_amount, 0) = 0 then 1 else 0 end) as unpriced
		  from `tabPurchase Order Item` poi
		  join `tabPurchase Order` po on po.name = poi.parent
		 where po.docstatus = 1 and po.transaction_date <= %(as_of)s
		   and ifnull(nullif(poi.project, ''), po.project) in %(projects)s
		 group by 1
		""",
		values,
	)
	pi_amount, pi_unclassified = _by_project(pi), _by_project(pi, "unclassified")
	pi_total, pi_stock = _by_project(pi, "total"), _by_project(pi, "stock")
	je_amount, ts_amount, issued_amount = _by_project(je), _by_project(ts), _by_project(issued)
	kiosk_amount, kiosk_hours = _by_project(kiosk), _by_project(kiosk, "uncosted_hours")
	po_amount, po_unpriced = _by_project(po), _by_project(po, "unpriced")
	out = {}
	for project in projects:
		out[project] = {
			"purchase_invoices": pi_amount.get(project) or 0,
			"journal_entries": je_amount.get(project) or 0,
			"stock_issued": issued_amount.get(project) or 0,
			"stock_purchased": pi_stock.get(project) or 0,
			"timesheets": ts_amount.get(project) or 0,
			"kiosk_labor": kiosk_amount.get(project) or 0,
			# Journal entry cost names no budget category by construction.
			"unclassified": pm.dollars(
				pm.cents(pi_unclassified.get(project)) + pm.cents(je_amount.get(project))
			),
			"uncosted_hours": float(kiosk_hours.get(project) or 0),
			"unpriced_po_lines": int(po_unpriced.get(project) or 0),
			"committed_not_invoiced": max(
				float(po_amount.get(project) or 0) - float(pi_total.get(project) or 0), 0
			),
		}
	return out


def sources_not_in_use():
	"""Cost sources holding no rows anywhere on the site: their zeros are about the instrument."""
	out = []
	for label, doctype in (
		("Purchase Invoices", "Purchase Invoice"),
		("Timesheets", "Timesheet"),
		("kiosk Job Intervals", "Job Interval"),
	):
		try:
			if not frappe.db.sql(f"select name from `tab{doctype}` where docstatus < 2 limit 1"):
				out.append(label)
		except Exception:
			out.append(label)
	return out


# ----------------------------------------------------------------------------- EAC


def budget_cents(projects):
	"""``{project: budget EAC in cents}`` from the projects' budget lines."""
	projects = [p for p in projects or [] if p]
	if not projects:
		return {}
	lines = frappe.get_all(
		"Project Budget Line",
		filters={"parenttype": "Project", "parentfield": "custom_budget_lines", "parent": ["in", projects]},
		fields=["parent", "budgeted_amount", "committed_amount", "actual_amount"],
		limit_page_length=0,
	)
	grouped = {}
	for line in lines:
		grouped.setdefault(line.get("parent"), []).append(line)
	return {p: wip_math.budget_eac(grouped.get(p)) for p in projects}


def eacs(projects, as_of):
	"""``{project: (source, cents)}``: the EAC in force on ``as_of`` for each project."""
	budgets = budget_cents(projects)
	revisions = {}
	if projects:
		for rev in frappe.get_all(
			"EAC Revision",
			filters={"parenttype": EAC_DOCTYPE, "parent": ["in", list(projects)]},
			fields=["parent", "idx", "effective_on", "changed_on", "new_source", "new_eac"],
			limit_page_length=0,
		):
			revisions.setdefault(rev.get("parent"), []).append(rev)
	return {p: wip_math.eac_in_force(budgets.get(p) or 0, revisions.get(p), as_of) for p in projects or []}


# ----------------------------------------------------------------------------- the schedule


def build_rows(as_of=None, company=None, project=None):
	"""``(rows, summary)``: the WIP schedule as of ``as_of`` and its coverage line."""
	as_of = getdate(as_of or nowdate())
	jobs = contracted_jobs(as_of, company=company, project=project)
	projects = [j["project"] for j in jobs]
	costs = cost_sources(projects, as_of)
	eac_map = eacs(projects, as_of)
	rows = []
	for job in jobs:
		source, cents = eac_map.get(job["project"], (wip_math.EAC_BUDGET, 0))
		rows.append(
			wip_math.job_row(
				{**job, "eac": cents, "eac_source": source, "sources": costs.get(job["project"]) or {}}
			)
		)
	return rows, wip_math.coverage_summary(rows, sources_not_in_use(), stale(company))


# ----------------------------------------------------------------------------- month-end entry


SETTINGS_FIELDS = (
	"enabled",
	"company",
	"cost_center",
	"billings_in_excess_account",
	"costs_in_excess_account",
	"revenue_adjustment_account",
	"cpa_confirmed_on",
	"cpa_confirmed_by",
)


def _settings():
	doc = frappe.get_single(SETTINGS)
	return {f: doc.get(f) for f in SETTINGS_FIELDS}


def account_facts(settings):
	"""``{account: facts}`` for :func:`wip_math.account_refusals`."""
	out = {}
	for field, _label, _root in wip_math.ACCOUNT_FIELDS:
		name = settings.get(field)
		if name and name not in out:
			out[name] = frappe.db.get_value(
				"Account",
				name,
				["root_type", "is_group", "disabled", "freeze_account", "company"],
				as_dict=True,
			)
	return out


def refusals(settings):
	"""Every reason no entry can be built, at once (the switch alone while it is off)."""
	out = wip_math.settings_refusals(settings)
	if out or not settings.get("enabled"):
		return out
	out = wip_math.account_refusals(settings, account_facts(settings))
	if settings.get("cost_center"):
		cc = frappe.db.get_value(
			"Cost Center", settings["cost_center"], ["company", "is_group", "disabled"], as_dict=True
		)
		if not cc:
			out.append(f"Cost center {settings['cost_center']} does not exist.")
		elif (
			int(cc.get("is_group") or 0)
			or int(cc.get("disabled") or 0)
			or cc.get("company") != settings.get("company")
		):
			out.append(
				f"Cost center {settings['cost_center']} must be an enabled ledger of {settings.get('company')}."
			)
	return out


def _journal_entry(settings, posting_date, lines, marker, remark, reversal_of=None):
	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = settings["company"]
	je.posting_date = posting_date
	je.cheque_no = marker
	je.cheque_date = posting_date
	je.title = marker
	je.user_remark = remark
	if reversal_of:
		je.reversal_of = reversal_of
	for line in lines:
		je.append(
			"accounts",
			{
				"account": line["account"],
				"project": line["project"],
				"cost_center": line["cost_center"],
				"debit_in_account_currency": pm.dollars(line["debit"]),
				"credit_in_account_currency": pm.dollars(line["credit"]),
				"user_remark": line["remark"],
			},
		)
	je.insert()
	return je.name


@frappe.whitelist(methods=["POST"])
def build_month_end_entry(period):
	"""Draft the month-end over/under-billing Journal Entry for ``period`` (``YYYY-MM``) and its reversal.

	Accounts Manager and System Manager only (the revenue roles: the entry books revenue), and they must
	be able to create a Journal Entry. Refused,
	with every reason at once, while the switch is off, before the CPA's confirmation is recorded, or
	while an account is unset or the wrong kind. Refused when the period already has an entry that is
	not canceled. Both entries are **drafts**: accounting reviews them and submits. Jobs with no EAC or
	no cost recorded are left out and named in the remark.
	"""
	frappe.only_for(list(wip_math.ENTRY_ROLES))
	frappe.has_permission("Journal Entry", "create", throw=True)
	settings = _settings()
	reasons = refusals(settings)
	if reasons:
		frappe.throw("<br>".join(escape_html(r) for r in reasons), title=_("Cannot build the WIP entry"))

	first, last, next_first = wip_math.period_dates(period)
	marker, reversal_marker = wip_math.entry_marker(period)
	existing = frappe.get_all(
		"Journal Entry",
		filters={
			"company": settings["company"],
			"cheque_no": ["in", [marker, reversal_marker]],
			"docstatus": ["<", 2],
		},
		pluck="name",
	)
	if existing:
		frappe.throw(
			_("{0} already has a WIP entry: {1}. Cancel or delete it to build again.").format(
				f"{first:%B %Y}", ", ".join(existing)
			)
		)

	# A draft invoice dated in the month is not billed now but would be once submitted: build after it.
	refusal = wip_math.draft_invoice_refusal(
		linked_invoices(0, company=settings["company"], on_or_before=last)
	)
	if refusal:
		frappe.throw(escape_html(refusal), title=_("Cannot build the WIP entry"))

	rows, summary = build_rows(as_of=last, company=settings["company"])
	lines, skipped = wip_math.journal_lines(rows, settings)
	skipped_text = "; ".join(f"{p}: {why}" for p, why in skipped)
	if not lines:
		frappe.throw(
			escape_html(
				_("Nothing to post for {0}.").format(f"{first:%B %Y}")
				+ (f" Skipped: {skipped_text}" if skipped_text else "")
			)
		)

	remark = (
		f"Percent-complete WIP adjustment for {first:%B %Y}, from the WIP Schedule as of {last}. "
		f"Draft built by {frappe.session.user}: review, then submit, with its reversal dated {next_first}. "
		f"Coverage: {summary['text']}" + (f" Left out: {skipped_text}." if skipped_text else "")
	)
	savepoint = "wip_month_end_entry"
	frappe.db.savepoint(savepoint)
	try:
		entry = _journal_entry(settings, last, lines, marker, remark)
		reversal = _journal_entry(
			settings,
			next_first,
			wip_math.reversal_lines(lines),
			reversal_marker,
			f"Reverses {entry} (percent-complete WIP adjustment for {first:%B %Y}) on the first day of the next month.",
			reversal_of=entry,
		)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise
	return {
		"entry": entry,
		"reversal": reversal,
		"posting_date": str(last),
		"reversal_date": str(next_first),
		"jobs": len(lines) // 2,
		"skipped": [{"project": p, "reason": why} for p, why in skipped],
	}
