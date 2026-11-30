# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The two scheduled backstops behind the webhook (commerce plan section 7).

* :func:`poll_orders`, hourly: asks the store for every order modified in the last two days and
  makes a row for any it has not seen. A webhook that never arrived, or arrived while the bench was
  restarting, costs at most an hour. Two days rather than "since the last poll" keeps the sync's
  state off Web Store Settings (a Single; see ``settings.py``) and survives a poll that failed for a
  day. Rows that already exist are only re-queued if they still need work.
* :func:`redrive`, every 10 minutes: re-queues any row that is not finished and has not been
  touched for 10 minutes. A deploy flushes the job queue (``FLUSHDB`` on both Redis instances), so
  this sweep, not the queue, is what guarantees an order is processed.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, add_to_date, now_datetime

from erpnext_enhancements.web_store import client, orders, rules
from erpnext_enhancements.web_store.settings import get_settings, is_enabled

#: How far back the hourly poll looks.
POLL_HOURS = 48
#: Pages of PER_PAGE orders the poll reads at most per run.
MAX_PAGES = 10
#: A row untouched this long is re-queued by the sweep.
IDLE_MINUTES = 10
#: A row older than this is no longer re-queued by the sweep (an order still unpaid after two
#: weeks is an abandoned one; an old Error waits for a person's Retry).
MAX_AGE_DAYS = 14


def poll_orders():
	settings = get_settings()
	if not is_enabled(settings):
		return
	since = add_to_date(now_datetime(), hours=-POLL_HOURS, as_datetime=True)
	# The store is asked in GMT (dates_are_gmt); since is in the site's own zone.
	modified_after = _as_gmt_iso(since)
	try:
		for page in range(1, MAX_PAGES + 1):
			batch = client.list_orders(settings, modified_after=modified_after, page=page)
			for order in batch:
				name = rules.web_order_name(order.get("id"))
				if frappe.db.exists(orders.WO, name) or rules.worth_a_row(order):
					orders.ingest(order.get("id"), source="Poll", store_status=order.get("status"))
			if len(batch) < client.PER_PAGE:
				break
	except client.WooCommerceError as exc:
		frappe.log_error(title="Web store: hourly poll failed", message=str(exc))


def _as_gmt_iso(local_dt) -> str:
	"""A naive site-local datetime as an ISO 8601 string in GMT."""
	import zoneinfo

	from frappe.utils import get_system_timezone

	aware = local_dt.replace(tzinfo=zoneinfo.ZoneInfo(get_system_timezone()))
	return aware.astimezone(zoneinfo.ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S")


def redrive():
	if not is_enabled():
		return
	idle = add_to_date(now_datetime(), minutes=-IDLE_MINUTES)
	rows = frappe.get_all(
		orders.WO,
		filters={
			"status": ["in", list(rules.RETRYABLE)],
			"modified": ["<", idle],
			"attempts": ["<", rules.MAX_ATTEMPTS],
			"creation": [">", add_days(now_datetime(), -MAX_AGE_DAYS)],
		},
		pluck="name",
		limit=50,
	)
	for name in rows:
		orders.enqueue_process(name)
