# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The WooCommerce order webhook: verify, record, enqueue. Nothing else happens in the request.

``api.woocommerce_webhook`` (guest, POST) calls :func:`handle`. The order is a record before it is
a job: the Web Order row is inserted and committed inside the request, and only then is processing
enqueued. A deploy's Redis flush can destroy the job; it cannot destroy the row, and the
10-minute sweep finds it again (``tasks.redrive``).

Careful about:

* **The signature is checked before the body is read as JSON.** ``X-WC-Webhook-Signature`` is the
  base64 HMAC-SHA256 of the raw body under the secret set on both sides. No secret configured
  means every delivery is refused, never accepted.
* **The body is not trusted for what was bought.** Even signed, a webhook body only says "order N
  changed". Processing reads order N from the store's REST API.
* **WooCommerce's delivery test is answered 200 unsigned.** Saving a webhook in wp-admin posts
  ``webhook_id=<n>`` with no signature, and WooCommerce will not activate a webhook whose test
  fails. It carries nothing to act on.
* **A disabled sync answers 200 "ignored".** WooCommerce switches a webhook off after repeated
  failed deliveries; answering an error while the sync is off would leave it switched off once
  the sync is turned on. The hourly poll picks up anything delivered meanwhile.
* **No ``frappe.set_user`` here.** It replaces the request's session; the Administrator switch
  happens in the background job (``orders.process``).
"""

from __future__ import annotations

import json

import frappe

from erpnext_enhancements.web_store import rules
from erpnext_enhancements.web_store.settings import get_settings, is_enabled


def handle():
	body = frappe.request.get_data() or b""
	if rules.is_ping(body):
		return {"status": "ping"}

	settings = get_settings()
	if not is_enabled(settings):
		return {"status": "ignored", "reason": "The web store sync is switched off."}

	from erpnext_enhancements.stripe_payments.core.utils import get_secret

	secret = get_secret(settings, "webhook_secret")
	header = frappe.get_request_header("X-WC-Webhook-Signature")
	if not rules.signature_ok(secret, body, header):
		frappe.local.response.http_status_code = 401
		return {"status": "error", "message": "Invalid or missing signature."}

	resource = str(frappe.get_request_header("X-WC-Webhook-Resource") or "").lower()
	if resource and resource != "order":
		return {"status": "ignored", "reason": f"Not an order ({resource})."}

	try:
		payload = json.loads(body.decode("utf-8"))
		store_order_id = int(payload.get("id"))
	except (ValueError, TypeError, AttributeError):
		return {"status": "ignored", "reason": "No order id in the body."}

	from erpnext_enhancements.web_store import orders

	name = orders.ingest(store_order_id, source="Webhook", store_status=payload.get("status"))
	if not name:
		return {"status": "ignored", "reason": "Not paid yet; a row is made when the store reports it paid."}
	return {"status": "success", "web_order": name}
