# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""What a signed-in customer sees on ``/my-account``, and which of their invoices the portal shows.

**Whose records.** One rule for every customer page in this app: the user's Contact (by
``Contact.user``, else by email), then that Contact's Customer links
(``stripe_payments.core.api.get_portal_customers``). Every list below is filtered to those
Customers and to submitted records (``docstatus = 1``), and reads only the fields it names: a draft
is not yet the customer's and a canceled record no longer is.

**Which invoices (commerce plan D17, the operations manager's pick 2026-11-30).** Every Sales Invoice on production
before the cutover came from QuickBooks, from 2009 on, and 163 of them still show a balance, some
from 2010. Many are likely migration gaps (a payment QuickBooks recorded that never became a
Payment Entry), so a customer must not see them as overdue with a Pay button. Accounts reconciles
and names a date, and the operations manager (System Manager; Accounts Manager can only read the page) enters it in
``Portal Access Settings.invoice_history_from``:

* **Date set:** an invoice shows, and can be paid, only when its posting date is on or after it.
* **No date yet:** an invoice that came from QuickBooks (it has a ``QuickBooks Sync Mapping`` row)
  is hidden and cannot be paid in the portal; an invoice made in ERPNext, a rental invoice say,
  shows as before.

:func:`invoice_is_visible` is the same rule for one invoice. ``/pay``, the card page and the invoice
PDF all use it, so a hidden invoice cannot be paid or read by typing its name either.

Read-only: nothing here writes.
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate

INVOICE = "Sales Invoice"
QBO_MAPPING = "QuickBooks Sync Mapping"

#: How many rows each section of the page lists. The page says when there are more.
SECTION_LIMIT = 25

#: What a customer reads for a Sales Invoice status (ERPNext's own words are for staff).
INVOICE_STATUS = {
	"Paid": _("Paid"),
	"Partly Paid": _("Partly paid"),
	"Partly Paid and Discounted": _("Partly paid"),
	"Unpaid": _("Unpaid"),
	"Unpaid and Discounted": _("Unpaid"),
	"Overdue": _("Overdue"),
	"Overdue and Discounted": _("Overdue"),
	"Return": _("Credit note"),
	"Credit Note Issued": _("Credited"),
}

#: What a customer reads for a Sales Order status.
ORDER_STATUS = {
	"To Deliver and Bill": _("Being prepared"),
	"To Deliver": _("Being prepared"),
	"To Bill": _("Delivered"),
	"Completed": _("Complete"),
	"On Hold": _("On hold"),
	"Closed": _("Closed"),
}


def get_settings():
	"""``invitations_open`` (bool) and ``invoice_history_from`` (date or None). Never raises.

	A Single that was never saved has no rows, so both read as their safe values: closed, and no
	cut-off (QuickBooks invoices hidden).
	"""
	settings = frappe._dict(invitations_open=False, invoice_history_from=None)
	try:
		settings.invitations_open = bool(
			frappe.db.get_single_value("Portal Access Settings", "invitations_open")
		)
		cutoff = frappe.db.get_single_value("Portal Access Settings", "invoice_history_from")
		settings.invoice_history_from = getdate(cutoff) if cutoff else None
	except Exception:
		pass
	return settings


def portal_customers(user=None):
	from erpnext_enhancements.stripe_payments.core.api import get_portal_customers

	return get_portal_customers(user)


def from_quickbooks(names):
	"""The subset of Sales Invoice ``names`` that came from QuickBooks. Empty without the module."""
	names = [n for n in (names or []) if n]
	if not names:
		return set()
	try:
		if not frappe.db.table_exists(QBO_MAPPING):
			return set()
		return set(
			frappe.get_all(
				QBO_MAPPING,
				filters={"erpnext_doctype": INVOICE, "erpnext_name": ["in", names]},
				pluck="erpnext_name",
			)
		)
	except Exception:
		# Fail closed: an invoice we cannot place is treated as one from QuickBooks.
		return set(names)


def invoice_filters(customers, settings=None):
	"""``get_all`` filters for the invoices of ``customers`` the portal may show, before the
	QuickBooks rule (which :func:`drop_hidden` applies, because it needs the names)."""
	settings = settings or get_settings()
	filters = {"customer": ["in", list(customers)], "docstatus": 1}
	if settings.invoice_history_from:
		filters["posting_date"] = [">=", settings.invoice_history_from]
	return filters


def drop_hidden(rows, settings=None):
	"""``rows`` (dicts with ``name``) without the QuickBooks invoices, while no cut-off is set."""
	settings = settings or get_settings()
	if settings.invoice_history_from:
		return list(rows)
	hidden = from_quickbooks([row["name"] for row in rows])
	return [row for row in rows if row["name"] not in hidden]


def visible_invoices(customers, extra_filters=None, fields=None, order_by=None, limit=200, settings=None):
	"""The invoices of ``customers`` the portal may show, newest first unless ``order_by`` says."""
	if not customers:
		return []
	settings = settings or get_settings()
	filters = invoice_filters(customers, settings)
	filters.update(extra_filters or {})
	fields = list(fields or ["name"])
	if "name" not in fields:
		fields.insert(0, "name")
	rows = frappe.get_all(
		INVOICE,
		filters=filters,
		fields=fields,
		order_by=order_by or "posting_date desc, name desc",
		limit_page_length=limit,
	)
	return drop_hidden(rows, settings)


def invoice_is_visible(name, customers=None):
	"""True when ``name`` is a submitted invoice of one of ``customers`` that the portal shows.

	``customers`` defaults to the signed-in user's. The payment and PDF endpoints call this after
	their own ownership check, so a hidden invoice is refused with the same answer as another
	customer's.
	"""
	if not name or not isinstance(name, str):
		return False
	if customers is None:
		customers = portal_customers()
	if not customers:
		return False
	return bool(visible_invoices(customers, extra_filters={"name": name}, limit=1))


# ---------------------------------------------------------------------------------------------
# /my-account
# ---------------------------------------------------------------------------------------------


def _money(amount, currency):
	from frappe.utils import fmt_money

	return fmt_money(flt(amount), currency=currency or "USD")


def _has_column(doctype, column):
	try:
		return bool(frappe.db.has_column(doctype, column))
	except Exception:
		return False


def account_context(user=None):
	"""Everything ``/my-account`` shows for this portal user. Read-only."""
	customers = portal_customers(user)
	ctx = frappe._dict(
		customers=[],
		to_pay=frappe._dict(count=0, total="", next_due=None),
		invoices=[],
		invoices_more=False,
		orders=[],
		orders_more=False,
		visits=[],
		visits_more=False,
		rentals=[],
		cutoff=None,
	)
	if not customers:
		return ctx

	settings = get_settings()
	ctx.cutoff = settings.invoice_history_from
	ctx.customers = [frappe.db.get_value("Customer", c, "customer_name") or c for c in sorted(set(customers))]

	# Invoices: what is owed, then the history.
	unpaid = visible_invoices(
		customers,
		extra_filters={"outstanding_amount": [">", 0]},
		fields=["outstanding_amount", "currency", "due_date"],
		order_by="due_date asc",
		settings=settings,
	)
	if unpaid:
		currency = unpaid[0].get("currency") or "USD"
		ctx.to_pay = frappe._dict(
			count=len(unpaid),
			total=_money(sum(flt(r.get("outstanding_amount")) for r in unpaid), currency),
			next_due=next((r.get("due_date") for r in unpaid if r.get("due_date")), None),
		)

	invoices = visible_invoices(
		customers,
		fields=["posting_date", "due_date", "grand_total", "outstanding_amount", "currency", "status"],
		limit=SECTION_LIMIT + 1,
		settings=settings,
	)
	ctx.invoices_more = len(invoices) > SECTION_LIMIT
	for row in invoices[:SECTION_LIMIT]:
		row["status_label"] = INVOICE_STATUS.get(row.get("status"), _("Issued"))
		row["total_display"] = _money(row.get("grand_total"), row.get("currency"))
		row["balance_display"] = _money(row.get("outstanding_amount"), row.get("currency"))
		ctx.invoices.append(row)

	# Orders: submitted Sales Orders. Web orders carry the store's order number.
	order_fields = ["name", "transaction_date", "delivery_date", "grand_total", "currency", "status"]
	if _has_column("Sales Order", "custom_web_order"):
		order_fields.append("custom_web_order")
	orders = frappe.get_all(
		"Sales Order",
		filters={"customer": ["in", customers], "docstatus": 1},
		fields=order_fields,
		order_by="transaction_date desc, name desc",
		limit_page_length=SECTION_LIMIT + 1,
	)
	ctx.orders_more = len(orders) > SECTION_LIMIT
	for row in orders[:SECTION_LIMIT]:
		row["status_label"] = ORDER_STATUS.get(row.get("status"), _("Received"))
		row["total_display"] = _money(row.get("grand_total"), row.get("currency"))
		ctx.orders.append(row)

	# Visit reports: submitted maintenance visits.
	if frappe.db.table_exists("Sapphire Maintenance Record"):
		visits = frappe.get_all(
			"Sapphire Maintenance Record",
			filters={"customer": ["in", customers], "docstatus": 1},
			fields=["name", "visit_date"],
			order_by="visit_date desc, name desc",
			limit_page_length=SECTION_LIMIT + 1,
		)
		ctx.visits_more = len(visits) > SECTION_LIMIT
		ctx.visits = visits[:SECTION_LIMIT]

	# Rentals: the /rentals page's own list, already scoped the same way.
	if frappe.db.table_exists("Rental Booking"):
		from erpnext_enhancements.asset_management import rental_portal

		ctx.rentals = [
			frappe._dict(
				name=row.name,
				event_name=row.event_name,
				delivery_datetime=row.delivery_datetime,
				status_label=rental_portal.CUSTOMER_STATUS.get(row.status, row.status),
			)
			for row in rental_portal.list_bookings(user)[:SECTION_LIMIT]
		]

	return ctx
