"""How long each supplier takes to deliver, from the received dates on its orders.

ER-2026-1368785, TASK-2026-03591. Built on the fields ``po_received_dates`` keeps on the
Purchase Order (v1.935.0): ``custom_last_received_date`` and ``custom_turnaround_days``, the
calendar days from the PO Date to the last receipt. Two readers:

* the **Supplier Delivery Turnaround** report (``inventory_enhancements/report/``), one row per
  supplier: received orders, average, median, fastest and slowest turnaround, and the average
  days late against the supplier's Expected Delivery Date and against Required By;
* the **hint on a draft Purchase Order** (``api/supplier_turnaround`` and
  ``public/js/po_supplier_turnaround.js``): the supplier's median days and how many orders it
  rests on, over the last 12 months.

The rules are the operations manager's picks of 2026-12-18:

* **Only fully received orders count** (``per_received`` at 100, the boundary
  ``po_received_dates`` uses). ``custom_turnaround_days`` is 0 on a part-received order because
  an Int column cannot be blank, so the filter is what keeps those zeros out. A same-day order is a
  real 0 and is counted.
* **The hint shows the median**, not the average. On prod a few orders took over 90 days while
  most took under a week, and one slow order would drag an average past what the supplier
  usually does. The report shows the average, median, fastest and slowest side by side.
* **Lateness is measured against the supplier's Expected Delivery Date when it is set**
  (``custom_expected_delivery_date``, the date the supplier promised), and separately against
  Required By (``schedule_date``, when we needed it). The Task's draft named only Required By,
  but that is our date, not the supplier's, so on its own it would blame the supplier for an
  order placed late. Both are the order header's: ERPNext keeps the header's Required By at the
  earliest line's.
* **A window by date received.** The report's dates and the hint's 12 months filter on Last
  Received, so "the last 12 months" means deliveries in the last 12 months.

**Permissions.** The orders come from ``frappe.get_list`` with plain field names, so the reader's
Purchase Order read permission and any User Permissions apply, and no SQL function is written as a
string (frappe 16 refuses that in ``get_list``). The arithmetic is done here in Python.
"""

import datetime
import statistics

import frappe
from frappe.utils import nowdate

# The hint's window: deliveries in the last 12 months.
HINT_WINDOW_DAYS = 365

# The same boundary po_received_dates and po_order_stage use for "fully received".
FULLY_RECEIVED = 100.0

ORDER_FIELDS = [
	"name",
	"supplier",
	"supplier_name",
	"project",
	"transaction_date",
	"schedule_date",
	"custom_expected_delivery_date",
	"custom_last_received_date",
	"custom_turnaround_days",
	"per_received",
]


def _as_date(value):
	"""A ``datetime.date`` from a date, a datetime or a ``YYYY-MM-DD`` string, else ``None``."""
	if not value:
		return None
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	try:
		return datetime.date.fromisoformat(str(value)[:10])
	except ValueError:
		return None


def days_late(due, arrived):
	"""Calendar days ``arrived`` came after ``due``: negative when early, ``None`` without both."""
	due, arrived = _as_date(due), _as_date(arrived)
	if not due or not arrived:
		return None
	return (arrived - due).days


def _rounded(value):
	return None if value is None else round(float(value), 1)


def _mean(values):
	return _rounded(statistics.fmean(values)) if values else None


def _median(values):
	return _rounded(statistics.median(values)) if values else None


def counts(order):
	"""The order is fully received and has a last received date, so its turnaround is real."""
	try:
		received = float(order.get("per_received") or 0)
	except (TypeError, ValueError):
		return False
	return received >= FULLY_RECEIVED and _as_date(order.get("custom_last_received_date")) is not None


def _turnaround(order):
	try:
		return int(order.get("custom_turnaround_days") or 0)
	except (TypeError, ValueError):
		return 0


def summarize(orders):
	"""One row per supplier from its fully received orders, by supplier name.

	Orders that are not fully received are dropped here as well as in the query, so the rule holds
	whatever the caller passes.
	"""
	by_supplier = {}
	for order in orders:
		if counts(order) and order.get("supplier"):
			by_supplier.setdefault(order["supplier"], []).append(order)

	rows = []
	for supplier, mine in by_supplier.items():
		days = [_turnaround(o) for o in mine]
		late_expected = [
			days_late(o.get("custom_expected_delivery_date"), o.get("custom_last_received_date"))
			for o in mine
			if _as_date(o.get("custom_expected_delivery_date"))
		]
		late_required = [
			days_late(o.get("schedule_date"), o.get("custom_last_received_date"))
			for o in mine
			if _as_date(o.get("schedule_date"))
		]
		rows.append(
			{
				"supplier": supplier,
				"supplier_name": mine[0].get("supplier_name") or supplier,
				"orders": len(mine),
				"average_days": _mean(days),
				"median_days": _median(days),
				"min_days": min(days),
				"max_days": max(days),
				"orders_with_expected": len(late_expected),
				"average_late_vs_expected": _mean(late_expected),
				"average_late_vs_required": _mean(late_required),
				"last_received": max(_as_date(o.get("custom_last_received_date")) for o in mine),
			}
		)
	rows.sort(key=lambda r: (str(r["supplier_name"]).lower(), r["supplier"]))
	return rows


def hint(orders, since):
	"""The draft Purchase Order's hint: median days and how many orders it rests on.

	``{"orders": 0, ...}`` with no median for a supplier with nothing received in the window: the
	form then says nothing rather than "0 days".
	"""
	days = [_turnaround(o) for o in orders if counts(o)]
	return {
		"orders": len(days),
		"median_days": _median(days),
		"since": str(_as_date(since)) if since else None,
	}


def fields_exist():
	"""The v1.935.0 columns are there. ``has_column`` raises on a missing table, so it is caught."""
	try:
		return bool(
			frappe.db.has_column("Purchase Order", "custom_last_received_date")
			and frappe.db.has_column("Purchase Order", "custom_turnaround_days")
		)
	except Exception:
		return False


def received_orders(from_date=None, to_date=None, supplier=None, project=None):
	"""Fully received, submitted Purchase Orders the reader may see, by Last Received date.

	Every filter is optional. ``frappe.get_list`` applies the reader's permissions.
	"""
	if not fields_exist():
		return []
	filters = [
		["docstatus", "=", 1],
		["per_received", ">=", FULLY_RECEIVED],
		["custom_last_received_date", "is", "set"],
	]
	if from_date:
		filters.append(["custom_last_received_date", ">=", from_date])
	if to_date:
		filters.append(["custom_last_received_date", "<=", to_date])
	if supplier:
		filters.append(["supplier", "=", supplier])
	if project:
		filters.append(["project", "=", project])
	return frappe.get_list(
		"Purchase Order",
		filters=filters,
		fields=ORDER_FIELDS,
		order_by="custom_last_received_date desc",
		limit_page_length=0,
	)


def supplier_hint(supplier, today=None):
	"""The hint for one supplier, over deliveries in the last ``HINT_WINDOW_DAYS`` days."""
	# The site's own today, not the server's: prod's clock is UTC and the site is America/Denver.
	today = _as_date(today) or _as_date(nowdate())
	since = today - datetime.timedelta(days=HINT_WINDOW_DAYS)
	orders = received_orders(from_date=str(since), to_date=str(today), supplier=supplier)
	return dict(hint(orders, since), supplier=supplier)
