# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A certified Pay Application becomes a draft Sales Invoice (estimating B8).

Behind **Progress Billing Settings** ``progress_billing_enabled`` (off by default): while it is off,
certifying does exactly what it did before. The arithmetic is :mod:`.invoice_math`; this module
builds the ERPNext document from it and keeps the two records tied together.

The rules, and why:

* **The switch needs the CPA first.** Turning it on settles "no sales tax on a progress invoice"
  (WI-036), so the settings refuse it, and :func:`enabled` reads off, until the CPA's confirmation is
  recorded.
* **Dated the day the period ends**, so revenue lands in the month the WIP Schedule counts it billed;
  today instead when ERPNext says that day is closed to Sales Invoices (:func:`posting_date_for`).
* **A draft, never submitted.** Accounting reviews the invoice and submits it herself. (The concept
  page said "creates and submits"; the draft is the safer reading for a ledger nobody has run yet.)
* **Certifying never fails because of the invoice.** An unset or unusable Retainage Receivable
  account, a negative total, or anything ERPNext refuses leaves the application certified, says why
  on screen and on the application's timeline, and is retried with **Make Sales Invoice**. The
  attempt runs inside a savepoint, so a refused insert leaves nothing half-written.
* **It bills the amount certified** (Nik, 2026-12-01). A short certification bills each of its lines
  and retainage rows at the same fraction and carries the rest to the next application, whose line 8
  includes it (``invoice_math``; the carried amounts are worked out again from the chain, :func:`plan_for`).
* **The total is checked before the insert and again after it**, in whole cents: the components
  against G702 line 8, what is carried against line 7, and the invoice against the amount certified
  (``invoice_math.plan_invoice``). They should never differ; when they do, the invoice is refused
  rather than posted with a defensible-looking wrong number.
* **Accounts are picked by hand, never created here.** The Retainage Receivable account is a
  balance-sheet Asset account of the invoice's company, and it must **not** have the account type
  Receivable: ERPNext demands a Customer on every ledger row against a Receivable account (GL Entry
  ``validate_account_type``, read at v16.61.0), and a charge row carries none.
* **No sales tax.** WI-036 (the CPA's confirmation) is still open, and build work bears no invoice tax
  (use tax is a cost inside the estimate). No template, no rows but the retainage ones; ERPNext can
  copy a customer's template into ``taxes_and_charges`` during validate, so it is cleared again after
  the insert.
* **No QuickBooks push.** Billing is contained in ERPNext; QuickBooks is being retired.
* **Prices are ours.** ``ignore_pricing_rule``, each line's ``price_list_rate`` equal to its rate (a
  falsy rate is otherwise repriced from the list), and the 0 EST-SCOPE list price held on the
  invoice's price list before the insert (prod auto-inserts a missing Item Price from the first rate
  it sees). Rounding is off on the invoice, so the total is the cents the G702 says.
* **Canceling the application** deletes its invoice while that is a draft, and is refused, naming the
  invoice, once accounting has submitted it.
"""

import frappe
from frappe import _
from frappe.utils import escape_html, nowdate

from erpnext_enhancements.estimating import invoice_math as im
from erpnext_enhancements.estimating import pay_app_math as pm
from erpnext_enhancements.estimating import seed

SETTINGS = "Progress Billing Settings"
LINK_FIELD = "custom_pay_application"  # on Sales Invoice (fixtures/custom_field.json)


class NotMade(Exception):
	"""No invoice was made, for a reason a person can act on."""


# ------------------------------------------------------------------------------------- settings


def enabled():
	"""On only when the switch is ticked AND the CPA's confirmation is recorded. The form refuses the
	switch without it; this holds the same rule for a value written any other way. A Check reads 1 when
	ticked; an unsaved Single reads None or 0, and nothing else counts as on."""
	if frappe.db.get_single_value(SETTINGS, "progress_billing_enabled") not in (1, "1"):
		return False
	return not cpa_problem(
		frappe.db.get_single_value(SETTINGS, "cpa_confirmed_by"),
		frappe.db.get_single_value(SETTINGS, "cpa_confirmed_on"),
		frappe.db.get_single_value(SETTINGS, "cpa_note"),
	)


def cpa_problem(confirmed_by, confirmed_on, note):
	"""Why the switch may not be on yet, or None. Turning it on settles "no sales tax on a progress
	invoice", which is WI-036's question for the CPA, so the CPA's confirmation is recorded first: who,
	when and what was confirmed (the fields WIP Accounting Settings uses)."""
	if not confirmed_on or not (confirmed_by or "").strip() or not (note or "").strip():
		return _(
			"Record the CPA's confirmation (who, when and what was confirmed) in Progress Billing Settings "
			"first: turning this on settles that progress invoices carry no sales tax, which is WI-036's "
			"question for the CPA."
		)
	return None


def retainage_account():
	return frappe.db.get_single_value(SETTINGS, "retainage_receivable_account") or None


def account_problem(account, company):
	"""Why ``account`` cannot take this company's retainage, or None when it can."""
	if not account:
		return _(
			"Pick the Retainage Receivable account in Progress Billing Settings. Finance creates it in the "
			"chart of accounts; nothing creates it automatically."
		)
	row = frappe.db.get_value(
		"Account",
		account,
		["company", "is_group", "account_type", "root_type", "disabled"],
		as_dict=True,
	)
	if not row:
		return _("The Retainage Receivable account {0} does not exist.").format(escape_html(account))
	if company and row.company != company:
		return _("The Retainage Receivable account {0} belongs to {1}, not {2}.").format(
			escape_html(account), escape_html(row.company or ""), escape_html(company)
		)
	if row.is_group:
		return _("The Retainage Receivable account {0} is a group. Pick a ledger account.").format(
			escape_html(account)
		)
	if row.disabled:
		return _("The Retainage Receivable account {0} is disabled.").format(escape_html(account))
	if row.root_type != "Asset":
		return _("The Retainage Receivable account {0} must be an Asset account.").format(
			escape_html(account)
		)
	if row.account_type in ("Receivable", "Payable"):
		return _(
			"The Retainage Receivable account {0} has the account type {1}. Clear its account type: ERPNext "
			"asks for a customer on every entry to a Receivable account, and the retainage row has none."
		).format(escape_html(account), escape_html(row.account_type))
	return None


# ------------------------------------------------------------------------------------- the link


def live_invoice(app, for_update=False):
	"""The application's Sales Invoice that is not canceled (draft or submitted), or None.

	The one ``sales_invoice`` names, or the amendment that replaced it when accounting canceled and
	amended it (``custom_pay_application`` is ``no_copy``, so an amendment, a return or a duplicate never
	carries the link; the amendment is found by ``amended_from``). ``for_update`` reads with row locks,
	which also read the latest committed rows rather than the transaction's snapshot: Make Sales Invoice
	pressed twice at once then makes one invoice, not two.
	"""
	name = (
		frappe.db.get_value("Pay Application", app.name, "sales_invoice", for_update=True)
		if for_update
		else app.get("sales_invoice")
	)
	for _hop in range(10):  # an amendment chain: SINV-1, SINV-1-1, SINV-1-2 ...
		if not name:
			break
		if frappe.db.get_value("Sales Invoice", name, "docstatus", for_update=for_update) in (0, 1):
			return name
		# Never a locking read: amended_from is not indexed, and FOR UPDATE on it would lock the table.
		name = frappe.db.get_value("Sales Invoice", {"amended_from": name}, "name", order_by=None)
	# An invoice made with the link whose name never reached the application. Guarded: this runs on every
	# Pay Application cancel, switch on or off, and the column is a fixture's.
	if not frappe.db.has_column("Sales Invoice", LINK_FIELD):
		return None
	rows = frappe.get_all(
		"Sales Invoice",
		filters={LINK_FIELD: app.name, "docstatus": ["<", 2], "is_return": 0},
		pluck="name",
		limit=1,
	)
	return rows[0] if rows else None


def posting_date_for(period_to, company):
	"""``(date, note)``: the invoice is dated the day the application's period ends, so its revenue
	lands in the application's month. The WIP Schedule counts billed as the submitted pay-application
	invoices (and credit notes against them) by posting date (``wip_schedule.invoiced_by_schedule``), so
	it counts the invoice in whatever month it is dated. When that day is already closed to Sales
	Invoices (a closed Accounting Period, the company's frozen-till date, a Period Closing Voucher, no
	fiscal year, or that month's WIP entry already made), it is dated today and the note says why.
	ERPNext's own checks decide "closed", not a copy of them."""
	today = nowdate()
	if not period_to:
		return today, None
	reason = closed_reason(str(period_to)[:10], company)
	if not reason:
		return str(period_to)[:10], None
	return today, _("Dated today, not {0}, the end of the period: {1}").format(str(period_to)[:10], reason)


#: The Reference Number (``cheque_no``) of a month's percent-complete Journal Entry, as the WIP
#: Schedule writes it (``wip_math.entry_marker``, #1532): "WIP-2026-11", and "-R" for its reversal.
WIP_ENTRY_PREFIX = "WIP-"


def closed_reason(date, company):
	"""Why ``date`` is closed to a Sales Invoice of ``company``, or None. **The strictest case**: the
	invoice is made by whoever certifies and submitted by whoever reviews it, so nobody's exemption counts.

	* No fiscal year, or a Period Closing Voucher on or after the date: ERPNext's own validators, called
	  (neither depends on who asks). The red messages they queue are dropped: a refusal is an answer here.
	* The company's frozen-till date, and a closed Accounting Period for Sales Invoice: read directly,
	  because ERPNext's checks for these (``check_freezing_date``, ``validate_accounting_period_on_doc_save``,
	  read at v16.61.0) wave through a user holding the exempt role, and the certifier holding it says
	  nothing about the accountant who will submit.
	* The month already has a percent-complete Journal Entry that is not canceled (the WIP Schedule's
	  month-end entry): an invoice dated into it would be revenue that entry never saw.
	"""
	from erpnext.accounts.general_ledger import validate_against_pcv
	from erpnext.accounts.utils import get_fiscal_year

	messages = _message_log()
	for check in (
		lambda: get_fiscal_year(date, company=company),
		lambda: validate_against_pcv(False, date, company),
	):
		mark = len(messages) if messages is not None else None
		try:
			check()
		except Exception as e:
			if mark is not None:
				del messages[mark:]
			return frappe.utils.strip_html(str(e)) or e.__class__.__name__

	frozen = frappe.db.get_value("Company", company, "accounts_frozen_till_date")
	if frozen and str(date) <= str(frozen)[:10]:
		return _("the company's accounts are frozen until {0}").format(str(frozen)[:10])
	period = frappe.db.sql(
		"""select ap.name from `tabAccounting Period` ap
		join `tabClosed Document` cd on cd.parent = ap.name and cd.parenttype = 'Accounting Period'
		where ap.company = %(company)s and ap.disabled = 0 and cd.closed = 1
		and cd.document_type = 'Sales Invoice' and %(date)s between ap.start_date and ap.end_date
		limit 1""",
		{"company": company, "date": date},
	)
	if period:
		return _("the Accounting Period {0} is closed to Sales Invoices").format(period[0][0])
	entry = frappe.db.get_value(
		"Journal Entry",
		{"company": company, "cheque_no": WIP_ENTRY_PREFIX + str(date)[:7], "docstatus": ["<", 2]},
		"name",
		order_by=None,
	)
	if entry:
		return _("the month's percent-complete entry {0} is already made").format(entry)
	return None


# ------------------------------------------------------------------------------------- the plan


def _inputs(doc):
	application = {
		f: doc.get(f)
		for f in (
			"current_payment_due",
			"total_earned_less_retainage",
			"less_previous_certificates",
			"total_retainage",
			"retainage_released",
			"amount_certified",
			"application_type",
		)
	}
	lines = [
		{
			f: r.get(f)
			for f in ("line_key", "item_no", "description", "total_completed", "this_period", "stored")
		}
		for r in doc.lines
	]
	return application, lines


def _previous_inputs(prev):
	if prev is None:
		return None, None
	previous = {
		"total_earned_less_retainage": prev.total_earned_less_retainage,
		"total_retainage": prev.total_retainage,
	}
	previous_lines = {
		r.line_key: {
			"item_no": r.item_no,
			"description": r.description,
			"total_completed": r.total_completed,
			"stored": r.stored,
		}
		for r in prev.lines
	}
	return previous, previous_lines


def plan_for(app):
	"""``invoice_math.plan_invoice`` for a stored, certified application.

	What earlier short certifications left uncertified is carried into this invoice, and it is worked out
	again rather than stored: walk back while an application's line 7 is short of the previous one's
	line 6 (something was carried into it), then plan forward from the first application that had
	nothing carried in. On a job certified in full that is just this application and the one before.
	"""
	docs = {app.name: app}

	def get(name):
		if name not in docs:
			docs[name] = frappe.get_doc("Pay Application", name)
		return docs[name]

	order = [app]
	doc = app
	while doc.previous_application:
		prev = get(doc.previous_application)
		if pm.cents(prev.total_earned_less_retainage) == pm.cents(doc.less_previous_certificates):
			break  # nothing left uncertified before `doc`
		order.append(prev)
		doc = prev
		if len(order) > 600:
			raise im.InvoiceMismatch("The chain of applications does not end.")
	carried = None
	plan = None
	for doc in reversed(order):
		prev = get(doc.previous_application) if doc.previous_application else None
		plan = im.plan_invoice(*_inputs(doc), *_previous_inputs(prev), carried=carried)
		carried = plan["carried_out"]
	return plan


# ------------------------------------------------------------------------------------- building


def _remarks(app, plan):
	text = _("Pay application {0}, application {1}, period to {2}, on schedule of values {3}.").format(
		app.name, app.application_no, app.period_to or "", app.schedule_of_values
	)
	if pm.cents(plan["shortfall"]):
		text += " " + _(
			"Certified for {0} of the {1} due: the {2} not certified is not invoiced, retainage included, and "
			"carries to the next application (G702 line 7 counts only what was certified)."
		).format(
			f"{plan['expected_total']:,.2f}",
			f"{plan['current_payment_due']:,.2f}",
			f"{plan['shortfall']:,.2f}",
		)
	if pm.cents(plan["carried_in"]):
		text += " " + _("Line 8 includes {0} left uncertified on earlier applications.").format(
			f"{plan['carried_in']:,.2f}"
		)
	return text


def build_invoice(app, plan, account, company):
	"""An unsaved Sales Invoice for the plan, priced and totalled. Raises NotMade."""
	if not frappe.db.exists("Item", seed.SCOPE_ITEM):
		raise NotMade(
			_(
				"The Item {0} that invoice lines use is missing. Create it as a non-stock, sales-only Item."
			).format(seed.SCOPE_ITEM)
		)
	item = frappe.db.get_value("Item", seed.SCOPE_ITEM, ["stock_uom"], as_dict=True)
	si = frappe.new_doc("Sales Invoice")
	posting_date, date_note = posting_date_for(app.period_to, company)
	remarks = _remarks(app, plan) + (" " + date_note if date_note else "")
	si.update(
		{
			"customer": app.customer,
			"company": company,
			"posting_date": posting_date,
			# Kept as given: without it ERPNext dates every invoice today (validate_posting_time).
			"set_posting_time": 1,
			"project": app.project,
			"remarks": remarks,
			# The G702's cents are the invoice's: never rounded to a whole currency unit.
			"disable_rounded_total": 1,
			# The schedule's values are the price: a selling Pricing Rule never reprices them.
			"ignore_pricing_rule": 1,
		}
	)
	if si.meta.has_field(LINK_FIELD):
		si.set(LINK_FIELD, app.name)
	rows = list(plan["items"])
	if not rows:
		# A pure retainage release bills no work, and an invoice needs a line.
		rows = [
			{
				"label": _("Retainage release, application {0}").format(app.application_no),
				"amount": 0.0,
				"this_period": 0.0,
				"stored_change": 0.0,
			}
		]
	for row in rows:
		si.append(
			"items",
			{
				"item_code": seed.SCOPE_ITEM,
				"item_name": row["label"][:140],
				# Sales Invoice Item description is HTML; the schedule's wording was typed.
				"description": escape_html(im.item_description(row)),
				"qty": 1,
				"uom": item.stock_uom,
				"stock_uom": item.stock_uom,
				"conversion_factor": 1,
				# No rate yet: ERPNext's insert_item_price (run from set_missing_values) would make an
				# Item Price at the first rate it sees on a list without one.
			},
		)
	si.set("taxes", [])
	si.taxes_and_charges = None
	si.run_method("set_missing_values")
	try:
		seed.hold_zero_price(si.get("selling_price_list"))
	except Exception:
		frappe.log_error(title="Estimating: EST-SCOPE zero price", message=frappe.get_traceback())
	# set_missing_values copies the customer's tax template in; build work bears no invoice tax (WI-036).
	si.set("taxes", [])
	si.taxes_and_charges = None
	si.flags.dont_auto_add_taxes = True
	for description, amount in (
		(_("Retainage held, application {0}").format(app.application_no), plan["retainage_held"]),
		(_("Retainage released, application {0}").format(app.application_no), plan["retainage_released"]),
	):
		if pm.cents(amount):
			si.append(
				"taxes",
				{
					"charge_type": "Actual",
					"account_head": account,
					"description": description,
					"tax_amount": amount,
					"included_in_print_rate": 0,
				},
			)
	for si_row, row in zip(si.get("items"), rows, strict=False):
		si_row.rate = row["amount"]
		# Equal to the rate, or a 0 or falsy rate is repriced from the list (calculate_item_rate).
		si_row.price_list_rate = row["amount"]
		si_row.discount_percentage = 0
		si_row.discount_amount = 0
		si_row.margin_rate_or_amount = 0
	si.run_method("calculate_taxes_and_totals")
	currency = frappe.get_cached_value("Company", company, "default_currency")
	if currency and si.get("currency") and si.currency != currency:
		raise NotMade(
			_(
				"The customer bills in {0}, not {1}. Progress billing invoices only in the company's currency."
			).format(escape_html(si.currency), escape_html(currency))
		)
	check_total(si, plan, account)
	return si


def check_total(si, plan, account):
	"""The invoice's total is the amount certified, to the cent, and its only charge rows are the
	retainage."""
	foreign = [t.account_head for t in si.get("taxes") or [] if t.account_head != account]
	if foreign:
		raise im.InvoiceMismatch(
			_("Charges other than retainage were added to the invoice: {0}.").format(
				escape_html(", ".join(foreign))
			)
		)
	if pm.cents(si.grand_total) != pm.cents(plan["expected_total"]):
		raise im.InvoiceMismatch(
			_("The invoice comes to {0}, but {1} is due on this application.").format(
				f"{float(si.grand_total or 0):,.2f}", f"{plan['expected_total']:,.2f}"
			)
		)


def _message_log():
	"""The request's queued messages (``frappe.local.message_log``), or None outside a request."""
	local = getattr(frappe, "local", None)
	log = getattr(local, "message_log", None) if local is not None else None
	return log if isinstance(log, list) else None


def make_invoice(app, automatic=False):
	"""Make the draft Sales Invoice for a certified application. Returns its name; raises NotMade.

	``automatic`` is the call from certify: the invoice is the certification's consequence, so it is
	made whatever the certifier's own Sales Invoice permissions are. **Make Sales Invoice** (the
	endpoint) checks them instead.
	"""
	if app.docstatus != 1:
		raise NotMade(_("Certify the application first."))
	if not enabled():
		raise NotMade(_("Progress billing is off (Progress Billing Settings)."))
	existing = live_invoice(app, for_update=True)
	if existing:
		raise NotMade(_("Application {0} already has Sales Invoice {1}.").format(app.name, existing))
	company = frappe.db.get_value("Schedule of Values", app.schedule_of_values, "company")
	if not company:
		raise NotMade(_("The schedule of values has no company, so the invoice would have no ledger."))
	if not app.customer:
		raise NotMade(_("The schedule of values has no customer to invoice."))
	account = retainage_account()
	problem = account_problem(account, company)
	if problem:
		raise NotMade(problem)
	try:
		plan = plan_for(app)
	except im.InvoiceMismatch as e:
		raise NotMade(_("No invoice was made: {0}").format(escape_html(str(e)))) from e
	if plan["refusal"]:
		raise NotMade(plan["refusal"][1])

	savepoint = "pay_app_invoice"
	frappe.db.savepoint(savepoint)
	messages = _message_log()
	mark = len(messages) if messages is not None else None
	try:
		si = build_invoice(app, plan, account, company)
		si.insert(ignore_permissions=automatic)
		if si.get("taxes_and_charges"):
			# Refilled from the customer during validate; the rows are ours, so the label goes too.
			si.db_set("taxes_and_charges", None, update_modified=False)
		check_total(si, plan, account)
		frappe.db.set_value("Pay Application", app.name, "sales_invoice", si.name, update_modified=False)
	except NotMade:
		frappe.db.rollback(save_point=savepoint)
		raise
	except im.InvoiceMismatch as e:
		frappe.db.rollback(save_point=savepoint)
		raise NotMade(_("No invoice was made: {0}").format(escape_html(str(e)))) from e
	except Exception as e:
		frappe.db.rollback(save_point=savepoint)
		if not automatic:
			raise
		if mark is not None:
			# ERPNext's refusal already queued its own red message; at certify it would read as "the certify
			# failed". The reason goes into the orange note on_certify shows instead.
			del messages[mark:]
		frappe.log_error(title=f"Pay Application {app.name}: Sales Invoice", message=frappe.get_traceback())
		raise NotMade(
			_("ERPNext refused the invoice: {0}").format(escape_html(str(e) or e.__class__.__name__))
		) from e
	app.sales_invoice = si.name
	app.add_comment(
		"Info",
		_("Made draft Sales Invoice {0} for {1}, for accounting to review and submit.").format(
			si.name, f"{float(si.grand_total or 0):,.2f}"
		),
	)
	return si.name


# ------------------------------------------------------------------------------------- the hooks


def on_certify(app):
	"""Pay Application ``on_submit``: make the invoice when progress billing is on. Never raises."""
	if not enabled():
		return None
	try:
		return make_invoice(app, automatic=True)
	except NotMade as e:
		message = str(e)
		app.add_comment(
			"Info",
			_("Certified without a Sales Invoice: {0} Use Make Sales Invoice once fixed.").format(message),
		)
		frappe.msgprint(
			_("The application is certified, but no Sales Invoice was made. {0}").format(message),
			title=_("No Sales Invoice"),
			indicator="orange",
		)
		return None


def guard_cancel(app):
	"""Pay Application ``before_cancel``: a submitted invoice keeps its application certified."""
	name = live_invoice(app)
	if name and frappe.db.get_value("Sales Invoice", name, "docstatus") == 1:
		frappe.throw(
			_(
				"Sales Invoice {0} for this application has been submitted. Accounting cancels the invoice first; "
				"then the application can be canceled. (A credit note does not release it: the invoice stays "
				"submitted.)"
			).format(name),
			title=_("Invoice submitted"),
		)


def release_on_cancel(app):
	"""Pay Application ``on_cancel``: delete its draft invoice. The link is cleared first, or the
	application's own Link to the invoice would make ``delete_doc`` refuse it."""
	name = live_invoice(app)
	if not name or frappe.db.get_value("Sales Invoice", name, "docstatus") != 0:
		return None
	if app.get("sales_invoice"):
		frappe.db.set_value("Pay Application", app.name, "sales_invoice", None, update_modified=False)
		app.sales_invoice = None
	frappe.delete_doc("Sales Invoice", name, ignore_permissions=True)
	app.add_comment("Info", _("Deleted draft Sales Invoice {0} with the application.").format(name))
	return name


def carry_link_to_amendment(doc, method=None):
	"""Sales Invoice ``before_insert``: an amendment of an application's invoice IS that application's
	invoice, so it keeps ``custom_pay_application``. The field is ``no_copy`` so a return or a duplicate
	never carries it; an amendment gets it back here. The WIP Schedule counts billed by this link, so an
	amended invoice that lost it would drop out of billed. Fires on every invoice, ERPNext's own test
	bootstrap included, so it reads nothing unless the invoice is an amendment, and guards the column."""
	if not doc.get("amended_from") or doc.get(LINK_FIELD) or doc.get("is_return"):
		return
	if not frappe.db.has_column("Sales Invoice", LINK_FIELD):
		return
	link = frappe.db.get_value("Sales Invoice", doc.amended_from, LINK_FIELD)
	if link:
		doc.set(LINK_FIELD, link)


def allow_cancel_with_pay_application(doc, method=None):
	"""Sales Invoice ``on_cancel``: a certified Pay Application's Link to its invoice must not stop
	accounting from canceling the invoice. frappe refuses a cancel while a SUBMITTED document links to it
	(``check_no_back_links_exist``, run after ``on_cancel``; read at v16.61.0), and the application is
	submitted, so without this a progress invoice could never be canceled, nor amended, nor its application
	ever canceled. ERPNext's own ``on_cancel`` sets ``ignore_linked_doctypes`` (a tuple) just before this
	runs; Pay Application is added to it. Cancel only: the application still blocks deleting the invoice
	until ``release_invoice_link`` clears the Link. Any invoice, so it reads nothing."""
	ignored = tuple(doc.get("ignore_linked_doctypes") or ())
	if "Pay Application" not in ignored:
		doc.ignore_linked_doctypes = (*ignored, "Pay Application")


def release_invoice_link(doc, method=None):
	"""Sales Invoice ``on_trash``: accounting may delete a draft invoice; the application's Link to it
	is cleared first so ``delete_doc``'s link check does not refuse, and Make Sales Invoice can make
	another."""
	app = doc.get(LINK_FIELD)
	if app and frappe.db.get_value("Pay Application", app, "sales_invoice") == doc.name:
		frappe.db.set_value("Pay Application", app, "sales_invoice", None, update_modified=False)


# ------------------------------------------------------------------------------------- endpoint


@frappe.whitelist(methods=["POST"])
def make_sales_invoice(pay_application):
	"""Make Sales Invoice on a certified application: when progress billing was off at certify, the
	account was unset, or the invoice was canceled or deleted since. Returns the invoice's name."""
	app = frappe.get_doc("Pay Application", pay_application)
	app.check_permission("read")
	frappe.has_permission("Sales Invoice", "create", throw=True)
	try:
		return make_invoice(app)
	except NotMade as e:
		frappe.throw(str(e), title=_("No Sales Invoice"))
