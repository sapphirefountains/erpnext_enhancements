# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A small WooCommerce REST client on ``requests``, read-only in this release.

No SDK, for the same reason as the Stripe and QuickBooks clients: the production host is managed
and packages cannot be pip-installed there. Only two calls exist, both GET:

* :func:`get_order` reads one order. Processing always reads the order fresh from the store
  rather than trusting a webhook body, so the store, not the request, is the source of what was
  bought and paid.
* :func:`list_orders` pages through orders modified since a moment, for the hourly poll.

**Authentication is HTTP Basic with the REST key and secret**, which WooCommerce accepts over
HTTPS. The query-string form (``?consumer_key=``) is never used: it lands in web server and
Cloudflare logs.

**No secret reaches a log or the Error Log.** A bare re-raise out of a background job renders the
frame locals of every frame in the traceback into the Error Log, and frappe's redaction misses most
names. ``from None`` only drops the chained exception; it does not drop the locals of a frame the
exception passes through. So the credentials live only in :func:`_send`, and no exception ever leaves
that frame: it deletes them and returns a failure message instead, and :func:`_get` raises
:class:`WooCommerceError` (status code and WooCommerce's own message only) from a frame that never
held them. :func:`_credentials` clears its locals before it raises too.
"""

from __future__ import annotations

import requests

from erpnext_enhancements.web_store import rules

#: Seconds per call. The store sits behind Cloudflare and answers cached pages fast; an uncached
#: REST call that takes longer than this is better retried by the sweep than waited on.
TIMEOUT = 20
#: Orders per page for the poll; WooCommerce's maximum is 100.
PER_PAGE = 50


class WooCommerceError(Exception):
	"""A call to the store failed. ``status`` is the HTTP status, or None when nothing came back."""

	def __init__(self, message, status=None):
		super().__init__(message)
		self.status = status


def _base_url(settings) -> str:
	url = str(settings.get("store_url") or "").strip().rstrip("/")
	if not url.startswith("https://"):
		raise WooCommerceError("Web Store Settings needs the store's https:// address.")
	return f"{url}/wp-json/wc/v3"


def _credentials(settings):
	from erpnext_enhancements.stripe_payments.core.utils import get_secret

	key = get_secret(settings, "consumer_key")
	secret = get_secret(settings, "consumer_secret")
	if not key or not secret:
		key = secret = None
		raise WooCommerceError("Web Store Settings has no WooCommerce REST key and secret.")
	return key, secret


def _send(settings, url, params):
	"""``(response, None)``, or ``(None, message)`` on any failure. Never raises.

	It catches every exception, not only ``requests.RequestException``: whatever ``requests`` (or a
	library under it) raises carries requests' own frames, and those hold the ``auth`` tuple as a
	local. The exception object is dropped here; only its class name leaves.
	"""
	try:
		auth = _credentials(settings)
	except WooCommerceError as exc:
		return None, str(exc)
	try:
		response = requests.get(
			url,
			params=params or {},
			auth=auth,
			timeout=TIMEOUT,
			headers={"Accept": "application/json", "User-Agent": "erpnext-web-store-sync"},
		)
		failure = None
	except Exception as exc:  # every exception, so no frame holding auth leaves here
		response, failure = None, f"The store did not answer: {type(exc).__name__}."
	finally:
		del auth
	return response, failure


def _get(settings, path: str, params=None):
	response, failure = _send(settings, f"{_base_url(settings)}{path}", params)
	if failure:
		raise WooCommerceError(failure)
	if response.status_code >= 400:
		raise WooCommerceError(_describe(response), status=response.status_code) from None
	try:
		return response.json()
	except ValueError:
		raise WooCommerceError(
			"The store answered with something that is not JSON (a Cloudflare challenge page, most likely).",
			status=response.status_code,
		) from None


def _describe(response) -> str:
	"""WooCommerce's own message for a refused call, without echoing the request."""
	try:
		body = response.json()
		message = body.get("message") or body.get("code") or ""
	except ValueError:
		message = ""
	message = str(message)[:200]
	return f"The store refused the call (HTTP {response.status_code}){': ' + message if message else ''}."


def get_order(settings, store_order_id) -> dict:
	"""One order, as the store holds it now."""
	return _get(settings, f"/orders/{int(store_order_id)}")


def list_orders(settings, *, modified_after: str, page: int = 1, per_page: int = PER_PAGE) -> list:
	"""Orders modified after ``modified_after`` (ISO 8601, GMT), oldest change first."""
	result = _get(
		settings,
		"/orders",
		params={
			"modified_after": modified_after,
			"dates_are_gmt": "true",
			"orderby": "modified",
			"order": "asc",
			"page": int(page),
			"per_page": int(per_page),
			"status": "any",
		},
	)
	return result if isinstance(result, list) else []


def check_connection(settings) -> dict:
	"""Read one order to prove the address and the key work. Returns what a person needs to see."""
	orders = _get(settings, "/orders", params={"per_page": 1})
	newest = orders[0] if isinstance(orders, list) and orders else {}
	return {
		"ok": True,
		"store": rules.store_host(settings.get("store_url")),
		"newest_order": str(newest.get("number") or newest.get("id") or "") or None,
	}
