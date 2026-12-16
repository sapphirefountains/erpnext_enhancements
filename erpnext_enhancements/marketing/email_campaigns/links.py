# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The two unsubscribe links every campaign email carries (v1.931.0).

* ``page_url``: the visible link in the footer. It opens ``/email-preferences``, a page with one
  button. A GET never unsubscribes anyone, because mail filters open every link in a message to
  scan it, and a scan must not take somebody off the list.
* ``one_click_url``: the ``List-Unsubscribe`` header's link. Gmail, Yahoo and Apple Mail show their
  own Unsubscribe button for it and POST ``List-Unsubscribe=One-Click`` there (RFC 8058), which
  unsubscribes at once.

Both carry the address, the campaign and a signature (``rules.sign``) under the site's secret,
the same key frappe signs its own links with. frappe's ``verify_request`` is not used: it accepts
GET with no body only, and RFC 8058 is a POST with one.
"""

from urllib.parse import urlencode

import frappe
from frappe.utils.verified_command import get_secret

from erpnext_enhancements.marketing.email_campaigns import rules

ONE_CLICK_METHOD = "erpnext_enhancements.marketing.email_campaigns.unsubscribe.one_click"
PAGE_ROUTE = "/email-preferences"


def _query(email, campaign):
	email = rules.normalize_email(email)
	return urlencode(
		{"email": email, "campaign": campaign or "", "sig": rules.sign(get_secret(), email, campaign)}
	)


def page_url(email, campaign):
	return frappe.utils.get_url(f"{PAGE_ROUTE}?{_query(email, campaign)}")


def one_click_url(email, campaign):
	return frappe.utils.get_url(f"/api/method/{ONE_CLICK_METHOD}?{_query(email, campaign)}")


def verify(email, campaign, sig):
	"""True when ``sig`` was made here for this address and campaign."""
	try:
		return rules.signature_ok(get_secret(), email, campaign, sig)
	except Exception:
		return False
