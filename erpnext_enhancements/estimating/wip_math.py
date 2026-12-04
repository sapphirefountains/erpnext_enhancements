# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Percent-complete accounting (cost-to-cost), as arithmetic. No frappe.

The operations manager's pick on the 2026-11-04 concept page, card 15: full percent-complete accounting at launch rather
than "report first". Three parts, and this module is the arithmetic of all three, so
``tests/test_wip_accounting.py`` runs it without a bench:

1. **The estimated cost at completion (EAC)** of a job. By default it is the project budget's
   committed plus remaining (:func:`budget_eac`). A cost role may revise it, and every revision keeps
   the old value, who changed it, when and why (:func:`revision_for`). The EAC in force on a past
   date is the last revision made on or before it (:func:`eac_in_force`).
2. **The WIP schedule**, one row per contracted job (:func:`job_row`)::

       percent complete = cost to date / EAC                    (capped at 100%; None when EAC is 0)
       earned revenue   = percent complete x contract sum to date
       over-billing     = billed to date - earned revenue, when positive  (billings in excess of costs)
       under-billing    = earned revenue - billed to date, when positive  (costs in excess of billings)
       projected margin = contract sum to date - EAC

   Every sum is in **integer cents** (``pay_app_math.cents``). Earned revenue is rounded once, from the
   exact fraction ``contract x cost / EAC`` (banker's rounding), so it never inherits the two-place
   rounding of the percent shown beside it.
3. **The month-end journal entry** (:func:`journal_lines`): one pair of lines per job, into
   *billings in excess of costs* (a liability) or *costs in excess of billings* (an asset), with the
   offset to a revenue-adjustment account; and its reversal on the first day of the next period
   (:func:`reversal_lines`).

A zero is not "nothing spent"
-----------------------------

Build jobs record almost no cost in ERPNext today: labor hours were in QuickBooks Time until the
kiosk takes over, and most project purchase orders are unpriced store runs (measured on a build job
2026-11-04). Cost to date of 0 against an EAC would read as 0% complete, earn nothing, and book every
dollar billed as a liability: a confident number about nothing. So a job with **no cost recorded**
gets no percent, no earned revenue and no over/under figure (``None``), says why, and is left out of
the journal entry, listed as skipped. The same rule ``quality/budgets.py`` makes for a budget line
whose source is not in use, and the one A7 (TASK-2026-02064) set for the Estimate vs Actual report.

A job with *some* cost but known gaps (kiosk hours with no labor cost, purchase-order lines with no
price, purchase orders not yet invoiced) is computed and flagged ``Partial``: the figure is real but
low, and :func:`coverage_summary` says by how much in dollars and hours, at the top of the report.

What this module never decides
------------------------------

* **A projected loss.** Under percent-complete accounting a loss on a job is recognised in full as
  soon as it is foreseen, not spread over the job. :func:`job_row` flags it; the provision is the
  CPA's call and is not posted.
* **Sales tax** (WI-036, gated on the CPA). Nothing here touches tax.
* **Whether the method is right for Sapphire.** The CPA confirms the method, the three accounts and
  the first month's figures before the first close; :func:`settings_refusals` refuses to build an
  entry until a confirmation is recorded, and the switch is off by default.
"""

import calendar
import datetime
import re
from fractions import Fraction

from erpnext_enhancements.estimating import pay_app_math as pm

# ----------------------------------------------------------------------------- constants

EAC_BUDGET = "Budget"
EAC_REVISED = "Revised"

COVERAGE_COMPLETE = "Complete"
COVERAGE_PARTIAL = "Partial"
COVERAGE_NONE = "No cost recorded"

#: The roles that may see cost (the September rule, TASK-2026-02149): they keep the EAC.
COST_ROLES = ("System Manager", "Estimator", "Finance Team", "Executive Team")

#: The roles that may see revenue and margin (the operations manager, 2026-11-19 and 2026-11-27; the same set as
#: ``kpi_dashboards.money.REVENUE_ROLES``, held equal by test). The WIP Schedule shows earned revenue
#: and projected margin, so it admits only these, and so does the month-end entry, which books revenue.
REPORT_ROLES = ("Accounts Manager", "System Manager")
ENTRY_ROLES = REPORT_ROLES

#: Who may open an EAC: the cost roles, who keep it, and Accounts Manager, who reads it for the WIP
#: Schedule (it already sees the Project's cost totals at permlevel 3, 2026-11-27).
EAC_READERS = (*COST_ROLES, "Accounts Manager")

BILLED_FROM_INVOICES = "Invoices"
BILLED_FROM_APPLICATIONS = "Pay applications"

#: Settings fields naming the accounts, in the order a refusal lists them, with what each must be.
ACCOUNT_FIELDS = (
	("billings_in_excess_account", "Billings in Excess of Costs", "Liability"),
	("costs_in_excess_account", "Costs in Excess of Billings", "Asset"),
	("revenue_adjustment_account", "Revenue Adjustment", "Income"),
)


def _date(value):
	if not value:
		return None
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	return datetime.date.fromisoformat(str(value)[:10])


def money(value_cents):
	return None if value_cents is None else pm.dollars(value_cents)


# ----------------------------------------------------------------------------- 1. EAC


def budget_eac(lines):
	"""The default EAC from a project's budget lines, in cents: per line, committed plus what is left
	of the budget, which is the larger of budgeted and committed (and of actual, where spend has run
	past both). A category over budget raises the EAC; one under budget keeps its budget as the
	remaining cost. Lines carry ``budgeted_amount``, ``committed_amount`` and ``actual_amount``.
	"""
	total = 0
	for line in lines or []:
		budgeted = pm.cents(line.get("budgeted_amount"))
		committed = pm.cents(line.get("committed_amount"))
		actual = pm.cents(line.get("actual_amount"))
		total += max(budgeted, committed, actual, 0)
	return total


def eac_state(use_revised, revised_eac, budget_cents):
	"""``(source, cents)`` of the EAC in force from a document's fields."""
	if use_revised:
		return EAC_REVISED, max(pm.cents(revised_eac), 0)
	return EAC_BUDGET, budget_cents


def revision_for(before, after, note, budget_cents):
	"""Whether saving ``after`` over ``before`` revises the EAC, and the revision row if it does.

	``before`` and ``after`` are ``{"use_revised", "revised_eac"}`` (``before`` is None for a new
	document). Returns ``(row, refusal)``: ``row`` is the revision to append (``previous_source``,
	``previous_eac``, ``new_source``, ``new_eac``, ``note``, all money in dollars) or None when nothing
	changed; ``refusal`` is a sentence when the change cannot be saved (no note, a negative EAC).

	A new document on the budget figure is no revision: nothing was revised. Going back from a revised
	figure to the budget is one, and needs a note like any other.
	"""
	if after.get("use_revised") and pm.cents(after.get("revised_eac")) < 0:
		return None, "A revised EAC cannot be negative."
	new = eac_state(after.get("use_revised"), after.get("revised_eac"), budget_cents)
	if before is None:
		old = (EAC_BUDGET, budget_cents)
		changed = bool(after.get("use_revised"))
	else:
		old = eac_state(before.get("use_revised"), before.get("revised_eac"), budget_cents)
		changed = bool(before.get("use_revised")) != bool(after.get("use_revised")) or (
			bool(after.get("use_revised")) and old[1] != new[1]
		)
	if not changed:
		return None, None
	if not (note or "").strip():
		return None, "Say why the EAC changed: a revision needs a note."
	return (
		{
			"previous_source": old[0],
			"previous_eac": pm.dollars(old[1]),
			"new_source": new[0],
			"new_eac": pm.dollars(new[1]),
			"note": note.strip(),
		},
		None,
	)


def eac_in_force(budget_cents, revisions, as_of):
	"""``(source, cents)`` of the EAC in force on ``as_of``.

	``revisions`` carry ``effective_on``, ``changed_on``, ``new_source`` and ``new_eac``. A revision
	takes effect on its ``effective_on`` date (the day it was made when that is blank), so a revision
	made on December 3 for November applies to the November close. The last one in effect on ``as_of``
	decides; with none, or when it went back to the budget, it is ``budget_cents``, which is the budget
	as it stands now: budget lines keep no history, so a past month's budget figure is today's. A
	revision effective after ``as_of`` is ignored.
	"""
	as_of = _date(as_of)

	def effective(rev):
		return _date(rev.get("effective_on")) or _date(rev.get("changed_on"))

	chosen = None
	for rev in sorted(
		revisions or [],
		key=lambda r: (str(effective(r) or ""), str(r.get("changed_on") or ""), int(r.get("idx") or 0)),
	):
		day = effective(rev)
		if day and as_of and day <= as_of:
			chosen = rev
	if chosen is None or chosen.get("new_source") != EAC_REVISED:
		return EAC_BUDGET, budget_cents
	return EAC_REVISED, max(pm.cents(chosen.get("new_eac")), 0)


# ----------------------------------------------------------------------------- 2. the WIP schedule


#: The cost sources :func:`cost_to_date` adds up, each in dollars.
COST_KEYS = ("purchase_invoices", "journal_entries", "stock_issued", "timesheets", "kiosk_labor")


def cost_to_date(sources):
	"""Total recorded cost in cents from ``sources`` (:data:`COST_KEYS`).

	``timesheets`` must hold only Timesheet costing that did **not** come from the kiosk: every closed
	Job Interval is synced into a Timesheet Detail at clock-out (``api/time_kiosk``), and its cost is
	already ``kiosk_labor``. ``purchase_invoices`` hold non-stock lines only: a stock or asset purchase
	is inventory or an asset until it is used, and becomes cost through ``stock_issued``.
	"""
	return sum(pm.cents(sources.get(key)) for key in COST_KEYS)


def billed_as_of(certified, invoiced, invoices_linked):
	"""``(billed cents, on-applications-but-not-billed cents, basis)`` for one job as of a date.

	``certified`` is G702 line 4 of the latest certified application whose period ended by the date;
	``invoiced`` is the net total of the submitted Sales Invoices made from its applications and posted
	by the date, less the credit notes against them. With invoices linked to applications (B8), **billed
	is what was invoiced**, by posting date, because that is when the revenue reaches the ledger, and the
	WIP entry must compare earned revenue with the revenue the books hold. B8 dates an application's
	invoice on its ``period_to``, so a November application certified on December 5 is billed in
	November; only when November is closed to Sales Invoices (a closed Accounting Period, frozen
	accounts, a Period Closing Voucher, or November's WIP entry already made) is the invoice dated the
	day it is made, and then it is billed in that month, where its revenue lands. G702 line 4 less what
	was invoiced is reported beside it, never added: work on an
	application whose invoice is not yet submitted, work left out of a short certification (B8 invoices
	only the amount certified, and the rest waits for a later application), or work credited back.
	Without
	the link (B8 not installed) billed falls back to the applications.
	"""
	if not invoices_linked:
		return certified, 0, BILLED_FROM_APPLICATIONS
	return invoiced, max(certified - invoiced, 0), BILLED_FROM_INVOICES


def draft_invoice_refusal(drafts):
	"""The refusal for building a month's entry while pay-application invoices dated in or before it are
	still drafts, or None. ``drafts`` carry ``name`` and ``posting_date``.

	A draft is not billed, so an entry built now leaves it out; submitted after the entry, it puts its
	revenue into a month whose adjustment no longer counts it, and the month's revenue is overstated
	until the entry is rebuilt. So the entry waits for them."""
	if not drafts:
		return None
	names = ", ".join(f"{d.get('name')} ({d.get('posting_date')})" for d in drafts)
	return (
		"Pay-application invoices dated on or before the month end are still drafts: "
		f"{names}. Submit or cancel them first, then build the entry."
	)


def stale_entries(entries, invoices):
	"""Month-end entries that no longer match the ledger.

	``entries`` carry ``period`` (``YYYY-MM``), ``name`` and ``creation``; ``invoices`` are submitted
	pay-application invoices and credit notes against them, with ``name``, ``posting_date``,
	``modified`` and ``amount`` (dollars). An invoice dated inside an entry's month and submitted (last
	modified) after the entry was made changed that month's revenue after its adjustment was worked
	out. Returns ``[{"period", "entry", "invoices", "amount"}]`` (amount in dollars), oldest month first.
	"""
	out = []
	for entry in sorted(entries or [], key=lambda e: str(e.get("period") or "")):
		made = str(entry.get("creation") or "")
		late = [
			inv
			for inv in invoices or []
			if str(inv.get("posting_date") or "")[:7] == entry.get("period")
			and str(inv.get("modified") or "") > made
		]
		if late:
			out.append(
				{
					"period": entry.get("period"),
					"entry": entry.get("name"),
					"invoices": [inv.get("name") for inv in late],
					"amount": pm.dollars(sum(pm.cents(inv.get("amount")) for inv in late)),
				}
			)
	return out


def stale_text(stale):
	"""One sentence per stale entry, for the coverage line and the entry's remark."""
	return [
		f"The {s['period']} entry {s['entry']} is stale: {len(s['invoices'])} pay-application invoice"
		f"{'s' if len(s['invoices']) != 1 else ''} dated in that month ({', '.join(s['invoices'])}, "
		f"${s['amount']:,.2f}) were submitted after it was made. Cancel it and its reversal, then build"
		" it again."
		for s in stale or []
	]


def coverage(sources):
	"""``(state, gaps)`` for one job's cost to date.

	``gaps`` lists what is known to be missing, each a short phrase; ``state`` is
	:data:`COVERAGE_NONE` when nothing at all is recorded, :data:`COVERAGE_PARTIAL` when something is
	but there are gaps, else :data:`COVERAGE_COMPLETE`. Complete means "no gap we can see", not
	"audited": cost nobody enters anywhere cannot be seen from here.
	"""
	gaps = []
	hours = float(sources.get("uncosted_hours") or 0)
	if hours > 0:
		gaps.append(f"{hours:,.1f} kiosk hours with no labor cost")
	unpriced = int(sources.get("unpriced_po_lines") or 0)
	if unpriced:
		gaps.append(f"{unpriced} purchase-order line{'s' if unpriced != 1 else ''} with no price")
	open_po = pm.cents(sources.get("committed_not_invoiced"))
	if open_po > 0:
		gaps.append(f"${pm.dollars(open_po):,.2f} on purchase orders not yet invoiced")
	if not cost_to_date(sources):
		return COVERAGE_NONE, gaps
	return (COVERAGE_PARTIAL if gaps else COVERAGE_COMPLETE), gaps


def earned(contract_cents, cost_cents, eac_cents):
	"""Earned revenue in cents: ``contract x min(cost, EAC) / EAC``, rounded once (banker's)."""
	return round(Fraction(contract_cents * min(cost_cents, eac_cents), eac_cents))


def job_row(job):
	"""One row of the WIP schedule.

	``job`` carries ``project``, ``schedule_of_values``, ``customer``, ``contract_sum`` and
	``billed_to_date`` (dollars, as of the date), ``eac`` (cents) and ``eac_source``, and ``sources``
	(see :func:`cost_to_date` and :func:`coverage`). Money in the row is in dollars; ``percent_complete``
	to two places. ``notes`` says, in words, everything a reader must know before trusting the row.
	"""
	contract = pm.cents(job.get("contract_sum"))
	billed = pm.cents(job.get("billed_to_date"))
	eac = int(job.get("eac") or 0)
	sources = job.get("sources") or {}
	cost = cost_to_date(sources)
	state, gaps = coverage(sources)
	notes = []

	pct = earned_cents = over = under = None
	if eac <= 0:
		notes.append(
			"No EAC: the job has no budget and no revised EAC, so percent complete cannot be worked out."
		)
	elif state == COVERAGE_NONE:
		notes.append(
			"No cost recorded in ERPNext: a zero here is missing data, not nothing spent. Left out of the entry."
		)
	else:
		pct = min(pm.percent(cost, eac), 100.0)
		earned_cents = earned(contract, cost, eac)
		over = max(billed - earned_cents, 0)
		under = max(earned_cents - billed, 0)
		if cost > eac:
			notes.append("Cost to date is past the EAC: revise the EAC (percent complete is held at 100%).")
	if gaps:
		notes.append("Missing: " + "; ".join(gaps) + ".")
	uninvoiced = max(pm.cents(job.get("uninvoiced")), 0)
	if uninvoiced:
		notes.append(
			f"${pm.dollars(uninvoiced):,.2f} of work on pay applications is not invoiced by this date (not"
			" invoiced yet, not certified, or credited back), so it is not in billed to date."
		)
	margin = contract - eac if eac > 0 else None
	if margin is not None and margin < 0:
		notes.append(
			"Projected loss: the whole loss is normally recognised now. Ask the CPA; nothing is posted for it."
		)

	return {
		"project": job.get("project"),
		"schedule_of_values": job.get("schedule_of_values"),
		"customer": job.get("customer"),
		"contract_sum": pm.dollars(contract),
		"eac": pm.dollars(eac),
		"eac_source": job.get("eac_source") or EAC_BUDGET,
		"cost_to_date": pm.dollars(cost),
		"percent_complete": pct,
		"earned_revenue": money(earned_cents),
		"billed_to_date": pm.dollars(billed),
		"over_billing": money(over),
		"under_billing": money(under),
		"projected_margin": money(margin),
		"projected_margin_pct": pm.percent(margin, contract) if margin is not None else None,
		"coverage": state,
		"notes": " ".join(notes),
		# Kept for the coverage line and the journal entry; not columns.
		"_unclassified": pm.cents(sources.get("unclassified")),
		"_uncosted_hours": float(sources.get("uncosted_hours") or 0),
		"_unpriced_po_lines": int(sources.get("unpriced_po_lines") or 0),
		"_committed_not_invoiced": max(pm.cents(sources.get("committed_not_invoiced")), 0),
		"_stock_purchased": max(pm.cents(sources.get("stock_purchased")), 0),
		"_uninvoiced": uninvoiced,
		"_billed_basis": job.get("billed_basis") or BILLED_FROM_APPLICATIONS,
	}


def total_row(rows):
	"""The report's own total row, summed in cents. Percent complete overall is earned over contract
	for the jobs that have one (never an average of percents); frappe's own total row would average
	it, so the report turns that off."""

	def total(key, only=None):
		return sum(
			pm.cents(r.get(key)) for r in rows or [] if r.get(key) is not None and (only is None or only(r))
		)

	computed = lambda r: r.get("earned_revenue") is not None  # noqa: E731
	contract_all = total("contract_sum")
	margin = total("projected_margin")
	contract_with_eac = total("contract_sum", lambda r: r.get("projected_margin") is not None)
	earned_cents = total("earned_revenue")
	return {
		"project": "Total",
		"contract_sum": pm.dollars(contract_all),
		"eac": pm.dollars(total("eac")),
		"cost_to_date": pm.dollars(total("cost_to_date")),
		"percent_complete": pm.percent(earned_cents, total("contract_sum", computed)),
		"earned_revenue": pm.dollars(earned_cents),
		"billed_to_date": pm.dollars(total("billed_to_date")),
		"over_billing": pm.dollars(total("over_billing")),
		"under_billing": pm.dollars(total("under_billing")),
		"projected_margin": pm.dollars(margin),
		"projected_margin_pct": pm.percent(margin, contract_with_eac),
	}


def coverage_summary(rows, sources_not_in_use=(), stale=()):
	"""The coverage line shown above the WIP schedule: how much of the cost picture is missing.

	Returns ``{"text", "jobs", "complete", "partial", "none", "unclassified", "uncosted_hours",
	"unpriced_po_lines", "committed_not_invoiced", "not_in_use"}``. ``sources_not_in_use`` names the
	cost sources that hold no rows anywhere on the site (Timesheets, Purchase Invoices, ...): for
	those a zero is about the instrument, not the jobs.
	"""
	rows = rows or []
	counts = {
		s: sum(1 for r in rows if r.get("coverage") == s)
		for s in (COVERAGE_COMPLETE, COVERAGE_PARTIAL, COVERAGE_NONE)
	}
	unclassified = sum(r.get("_unclassified") or 0 for r in rows)
	cost = sum(pm.cents(r.get("cost_to_date")) for r in rows)
	hours = round(sum(r.get("_uncosted_hours") or 0 for r in rows), 1)
	unpriced = sum(r.get("_unpriced_po_lines") or 0 for r in rows)
	open_po = sum(r.get("_committed_not_invoiced") or 0 for r in rows)
	stock = sum(r.get("_stock_purchased") or 0 for r in rows)
	uninvoiced = sum(r.get("_uninvoiced") or 0 for r in rows)
	from_apps = sum(1 for r in rows if r.get("_billed_basis") == BILLED_FROM_APPLICATIONS)
	parts = [
		f"{len(rows)} job{'s' if len(rows) != 1 else ''}: {counts[COVERAGE_COMPLETE]} with no gap we can see, "
		f"{counts[COVERAGE_PARTIAL]} partial, {counts[COVERAGE_NONE]} with no cost recorded (left out of any entry)."
	]
	if cost:
		parts.append(
			f"${pm.dollars(unclassified):,.2f} of ${pm.dollars(cost):,.2f} cost to date names no budget category"
			" (counted, never spread over categories)."
		)
	gaps = []
	if hours:
		gaps.append(f"{hours:,.1f} kiosk hours with no labor cost")
	if unpriced:
		gaps.append(f"{unpriced} purchase-order lines with no price")
	if open_po:
		gaps.append(f"${pm.dollars(open_po):,.2f} on purchase orders not yet invoiced")
	if gaps:
		parts.append("Not in cost to date: " + "; ".join(gaps) + ".")
	if stock:
		parts.append(
			f"${pm.dollars(stock):,.2f} of stock or asset purchases for these jobs is not cost until it is"
			" issued to the job (Stock Entry)."
		)
	if uninvoiced:
		parts.append(
			f"Billed is invoiced by posting date: ${pm.dollars(uninvoiced):,.2f} of work on pay applications"
			" is not invoiced (not yet, not certified, or credited back) and is not in billed."
		)
	if from_apps:
		parts.append(
			f"{from_apps} job{'s' if from_apps != 1 else ''} billed from pay applications: no Sales Invoice links"
			" them, so billed may not match the revenue in the ledger."
		)
	parts.extend(stale_text(stale))
	not_in_use = [s for s in sources_not_in_use or () if s]
	if not_in_use:
		parts.append(
			"Not in use on this site, so their zeros mean nobody records them: " + ", ".join(not_in_use) + "."
		)
	return {
		"text": " ".join(parts),
		"jobs": len(rows),
		"complete": counts[COVERAGE_COMPLETE],
		"partial": counts[COVERAGE_PARTIAL],
		"none": counts[COVERAGE_NONE],
		"unclassified": pm.dollars(unclassified),
		"uncosted_hours": hours,
		"unpriced_po_lines": unpriced,
		"committed_not_invoiced": pm.dollars(open_po),
		"stock_purchased": pm.dollars(stock),
		"uninvoiced": pm.dollars(uninvoiced),
		"billed_from_applications": from_apps,
		"stale": list(stale or []),
		"not_in_use": not_in_use,
	}


# ----------------------------------------------------------------------------- 3. the journal entry


def period_dates(period):
	"""``(first day, last day, first day of the next period)`` of ``period``, a month as ``YYYY-MM``
	(or any date inside it)."""
	text = str(period or "").strip()
	if len(text) == 7:
		text += "-01"
	day = _date(text)
	first = day.replace(day=1)
	last = day.replace(day=calendar.monthrange(day.year, day.month)[1])
	return first, last, last + datetime.timedelta(days=1)


#: The start of every month-end entry's Reference Number. :func:`entry_marker` writes it and
#: :func:`marker_period` reads it; nothing else spells it out.
ENTRY_PREFIX = "WIP-"
#: Appended to a month-end entry's marker for its reversal, which closes nothing.
REVERSAL_SUFFIX = "-R"
#: The month part of a marker, ASCII digits only (``re.ASCII``: ``\d`` would otherwise take any digit).
_MARKER_MONTH = re.compile(r"(\d{4})-(\d{2})", re.ASCII)


def entry_marker(period):
	"""The Reference Number (``cheque_no``) of a period's entry and of its reversal, ``("WIP-2026-11",
	"WIP-2026-11-R")``. ERPNext keeps it as typed, so it is what a second build for the same period is
	refused by. ``period`` is a month (``2026-11``) or any day in it.

	**This module owns the format.** Its readers go through here: ``wip_schedule.month_end_entries``
	parses markers with :func:`marker_period` to find stale entries, and B8's invoicing
	(``invoicing.closed_reason``) looks up the month's marker from this function to treat a month that
	has an uncanceled entry as closed, dating a later pay-application invoice today."""
	first, _last, _next = period_dates(period)
	base = f"{ENTRY_PREFIX}{first:%Y-%m}"
	return base, base + REVERSAL_SUFFIX


def marker_period(marker):
	"""The month (``"2026-11"``) a month-end entry's Reference Number belongs to, or None when it is not
	one: a reversal (``-R``), a typo, or anybody else's reference that happens to start ``WIP-``.

	Read the way the database compares it, so every reader agrees on which entries exist: MariaDB's
	``utf8mb4_unicode_ci`` is **case-insensitive and PAD SPACE** (trailing spaces ignored), and the
	build's duplicate check and B8's month-closed lookup are database comparisons. So a hand-typed
	``wip-2026-11 `` is November's entry here too. Digits are ASCII only: ``str.isdigit`` accepts a
	superscript two that ``int`` then refuses, which would raise out of the WIP Schedule report. A
	month outside 01 to 12 is not a period."""
	text = str(marker or "").rstrip(" ").upper()
	if not text.startswith(ENTRY_PREFIX):
		return None
	match = _MARKER_MONTH.fullmatch(text[len(ENTRY_PREFIX) :])
	if not match or not 1 <= int(match.group(2)) <= 12:
		return None
	return match.group(0)


def settings_refusals(settings):
	"""Every reason the month-end entry cannot be built from ``settings`` (a dict), at once.

	The switch first: while it is off nothing else is checked, because nothing should be. Then the
	CPA's confirmation, the company, the cost center and the three accounts. Account types are
	checked by :func:`account_refusals` once the accounts are named.
	"""
	if not settings.get("enabled"):
		return [
			"Percent-complete accounting is off (WIP Accounting Settings). The CPA confirms the method, the "
			"accounts and the first month's figures before it is turned on."
		]
	out = []
	if not settings.get("cpa_confirmed_on") or not (settings.get("cpa_confirmed_by") or "").strip():
		out.append("Record the CPA's confirmation (who and when) in WIP Accounting Settings first.")
	if not settings.get("company"):
		out.append("Pick the company in WIP Accounting Settings.")
	if not settings.get("cost_center"):
		out.append("Pick the cost center in WIP Accounting Settings.")
	for field, label, _root in ACCOUNT_FIELDS:
		if not settings.get(field):
			out.append(f"Pick the {label} account in WIP Accounting Settings.")
	return out


def account_refusals(settings, accounts):
	"""Refusals for the named accounts. ``accounts`` maps an account name to its ``root_type``,
	``is_group``, ``disabled``, ``freeze_account`` and ``company`` (None when it does not exist)."""
	out = []
	names = [settings.get(f) for f, _l, _r in ACCOUNT_FIELDS if settings.get(f)]
	if len(set(names)) != len(names):
		out.append("The three accounts must be three different accounts.")
	for field, label, root in ACCOUNT_FIELDS:
		name = settings.get(field)
		if not name:
			continue
		acc = accounts.get(name)
		if not acc:
			out.append(f"{label}: account {name} does not exist.")
			continue
		if acc.get("root_type") != root:
			out.append(
				f"{label}: {name} is {acc.get('root_type') or 'untyped'}; it must be an {root} account."
			)
		if int(acc.get("is_group") or 0):
			out.append(f"{label}: {name} is a group; pick a ledger under it.")
		if int(acc.get("disabled") or 0):
			out.append(f"{label}: {name} is disabled.")
		if (acc.get("freeze_account") or "No") == "Yes":
			out.append(f"{label}: {name} is frozen.")
		if settings.get("company") and acc.get("company") != settings.get("company"):
			out.append(f"{label}: {name} belongs to {acc.get('company')}, not {settings.get('company')}.")
	return out


def journal_lines(rows, settings):
	"""``(lines, skipped)`` for the month-end entry from WIP schedule ``rows``.

	One pair per job with something to post:

	* over-billed: debit the revenue-adjustment account, credit billings in excess of costs;
	* under-billed: debit costs in excess of billings, credit the revenue-adjustment account.

	Every line carries the job's project and the settings' cost center. ``lines`` are dicts with
	``account``, ``project``, ``cost_center``, ``debit`` and ``credit`` (in cents) and ``remark``.
	``skipped`` are ``(project, reason)`` for jobs with no figure (no EAC, no cost recorded) or
	nothing to adjust. The entry balances by construction: each pair is one amount, twice.
	"""
	revenue = settings.get("revenue_adjustment_account")
	liability = settings.get("billings_in_excess_account")
	asset = settings.get("costs_in_excess_account")
	cost_center = settings.get("cost_center")
	lines, skipped = [], []
	for row in rows or []:
		if row.get("project") == "Total":
			continue
		project = row.get("project")
		over = row.get("over_billing")
		under = row.get("under_billing")
		if over is None or under is None:
			skipped.append(
				(project, row.get("coverage") if row.get("coverage") == COVERAGE_NONE else "No EAC")
			)
			continue
		over, under = pm.cents(over), pm.cents(under)
		if over:
			debit_account, credit_account, amount, what = (
				revenue,
				liability,
				over,
				"Billings in excess of costs",
			)
		elif under:
			debit_account, credit_account, amount, what = asset, revenue, under, "Costs in excess of billings"
		else:
			skipped.append((project, "Billed exactly as earned"))
			continue
		remark = f"{what}, {project} ({row.get('percent_complete')}% complete)"
		lines.append(
			{
				"account": debit_account,
				"project": project,
				"cost_center": cost_center,
				"debit": amount,
				"credit": 0,
				"remark": remark,
			}
		)
		lines.append(
			{
				"account": credit_account,
				"project": project,
				"cost_center": cost_center,
				"debit": 0,
				"credit": amount,
				"remark": remark,
			}
		)
	return lines, skipped


def reversal_lines(lines):
	"""The same lines with debit and credit swapped: the entry dated the first day of the next period
	that takes this period's adjustment back out, so next month's entry starts from nothing."""
	return [
		{**line, "debit": line["credit"], "credit": line["debit"], "remark": "Reversal: " + line["remark"]}
		for line in lines or []
	]
