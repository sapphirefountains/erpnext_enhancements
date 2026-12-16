# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The two guest endpoints that take somebody off campaign emails (v1.931.0).

* ``one_click``: the ``List-Unsubscribe`` header's target. The mail provider (Gmail, Yahoo, Apple
  Mail) POSTs ``List-Unsubscribe=One-Click`` to it from its own servers when the person presses
  the provider's Unsubscribe button (RFC 8058). It unsubscribes at once.
* ``confirm``: the button on ``/email-preferences``, which the footer's visible link opens.

The signed link is the only authority (``links.verify``). Both are POST only: a GET is what a
link scanner sends, and it must change nothing. A refused signature says nothing about the
address. CSRF: a Guest session has no token and frappe checks none; a signed-in user opening the
page sends their session's token with the button (``www/email_preferences.py``).

The rate limits are per IP address and generous for ``one_click``, because every Gmail user's
unsubscribe arrives from Google's servers, and refusing a real unsubscribe is the one failure
here that matters.
"""

import frappe
from frappe.rate_limiter import rate_limit

from erpnext_enhancements.marketing.email_campaigns import consent, links, rules


def _apply(email, campaign, sig, source):
	if not links.verify(email, campaign, sig):
		frappe.local.response.http_status_code = 403
		return {"ok": False}
	consent.unsubscribe(email, source, ip=frappe.local.request_ip or "", campaign=campaign or None)
	return {"ok": True}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=3600, methods=["POST"])
def one_click(email=None, campaign=None, sig=None):
	"""RFC 8058 one-click unsubscribe, POSTed by the recipient's mail provider."""
	return _apply(email, campaign, sig, rules.SOURCE_ONE_CLICK)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=3600, methods=["POST"])
def confirm(email=None, campaign=None, sig=None):
	"""The Unsubscribe button on ``/email-preferences``."""
	return _apply(email, campaign, sig, rules.SOURCE_LINK)
