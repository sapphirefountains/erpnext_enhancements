# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The ``make_email_body_message`` hook that puts one-click unsubscribe headers on a campaign email.

frappe calls this hook for **every** email the site sends (``EMail.make`` in
``frappe/email/email_body.py``, 16.63.2), invoices and password resets included, and its queue
catches only ``InvalidEmailAddressError`` around it. So an import that fails here makes
``frappe.sendmail`` raise for every email on the site. That is why it lives in a module of its own
that imports only frappe and ``rules`` (standard library only), rather than in ``sending.py``, which
pulls in the rest of the campaign package. ``tests/test_email_campaigns.py`` fails the build if it
imports anything else from the package.
"""

import frappe

from erpnext_enhancements.marketing.email_campaigns import rules

#: The flag ``sending._send`` sets around its own ``frappe.sendmail`` call.
FLAG = "ee_list_unsubscribe"


class _Unfolded(str):
	"""A header value written out exactly as given. Python's SMTP policy may fold or encode a long
	unbroken value, and an encoded ``List-Unsubscribe`` is one no mail provider can read."""

	def __new__(cls, name, value):
		obj = super().__new__(cls, value)
		obj.name = name
		return obj

	def fold(self, *, policy):
		return f"{self.name}: {self}{policy.linesep}"


def add_list_unsubscribe(email):
	"""``make_email_body_message`` hook: one-click unsubscribe headers on a campaign email.

	frappe's ``email_headers`` cannot set these: it puts ``X-`` in front of every name. So the
	campaign sets ``frappe.flags.ee_list_unsubscribe`` around its own ``sendmail`` call, and this
	acts only when that flag is set and the email has exactly that one recipient, no Cc and no Bcc.

	The Bcc matters because frappe adds the Email Account's *Always BCC* address before this runs,
	and the copy in that mailbox is the same message: a one-click header there is the recipient's
	own, and pressing that mailbox's Unsubscribe button would unsubscribe them. A campaign never
	sends through such an account (``sending.copied_to``), so only *Send a test to me* arrives here
	with one, and the test then goes without the headers rather than leave the tester's one-click
	link in a shared mailbox. Its footer link still goes: that opens a page that asks first."""
	wanted = getattr(frappe.flags, FLAG, None)
	if not wanted:
		return
	to = [rules.normalize_email(r) for r in (getattr(email, "recipients", None) or [])]
	if to != [wanted.get("recipient")] or getattr(email, "cc", None) or getattr(email, "bcc", None):
		return
	url = wanted.get("url") or ""
	if not rules.header_value_ok(url):
		return
	for name, value in (
		("List-Unsubscribe", f"<{url}>"),
		("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
	):
		if name in email.msg_root:
			del email.msg_root[name]
		email.msg_root[name] = _Unfolded(name, value)
