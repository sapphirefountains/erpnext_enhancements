# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Close the newsletter app's own sign-up and unsubscribe routes (v1.932.0).

Campaigns go to people the company already works with (audience (a), opt-out), and each one carries
its own signed unsubscribe links (``unsubscribe.py``, ``/email-preferences``). The newsletter app
ships two older doors into the same Email Groups, read at its ``version-16`` branch
(``newsletter/newsletter/doctype/newsletter/newsletter.py`` and ``newsletter/www/unsubscribe.py``):

* **Sign-up.** ``subscribe`` is a guest method (10 an hour per IP) that emails "Confirm Your Email"
  to any address it is given, with no approval; the link it sends, ``confirm_subscription``, adds the
  address to whichever Email Group the link names, with ``ignore_permissions``, and creates the group
  if it does not exist. Since re-approval, anyone joining a sending campaign's group pauses it
  (``rules.joined_since_approval``), so a stranger could keep a campaign paused for ever, and the
  confirmation email goes out under the company's name to whoever was typed in. Both names are
  overridden here with functions that refuse, and their originals are taken off frappe's whitelist
  (:func:`seal_originals`): frappe's whitelist matches the function object, so any module that imports
  them would otherwise serve them under a second dotted name. No sign-up form uses them: prod had no
  Email Group at all on 2026-12-15.
* **Unsubscribe.** The ``/unsubscribe`` page takes a POST with ``user_email`` and group names and
  marks those Email Group Member rows unsubscribed, with no signature check (only its GET checks
  one). ``consent.refusals_elsewhere`` counts an unsubscribed member row in any group as a refusal for every
  campaign, so anyone could quietly take any address off all of them. A POST that would render that
  page is answered 403 (:class:`NewsletterUnsubscribePost`). Its GET still shows the form; nothing
  this app sends links to it.
"""

import frappe
from frappe import _

SUBSCRIBE = "newsletter.newsletter.doctype.newsletter.newsletter.subscribe"
CONFIRM = "newsletter.newsletter.doctype.newsletter.newsletter.confirm_subscription"
#: The newsletter app's functions this module stands in for, by their canonical dotted names.
ORIGINALS = (SUBSCRIBE, CONFIRM)

SIGN_UP_CLOSED = (
	"Signing up for marketing email on this site is turned off. Our campaigns go only to people we "
	"already work with, and every one of them can unsubscribe from the link in its footer."
)
UNSUBSCRIBE_PAGE_CLOSED = (
	"This page no longer changes subscriptions. To stop marketing email, use the Unsubscribe link at "
	"the foot of the email you received."
)

_SEALED = set()
_seal_failure_logged = False


@frappe.whitelist(methods=["POST"])
def subscribe(email=None, email_group=None):
	"""Stands in for the newsletter app's ``subscribe``: refused for everyone. A guest never reaches
	it, because it is not guest-callable."""
	frappe.throw(_(SIGN_UP_CLOSED), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def confirm_subscription(email=None, email_group=None):
	"""Stands in for the newsletter app's ``confirm_subscription``: refused for everyone, so a
	confirmation link sent before this change adds nobody to any group."""
	frappe.throw(_(SIGN_UP_CLOSED), frappe.PermissionError)


def seal_originals():
	"""``before_request``: take the newsletter app's two originals off the whitelist while this site
	overrides them, and put each back once its override is gone.

	Never raises: a before_request hook that raises fails every request on the site. A site without
	the newsletter app has nothing to seal and logs nothing; any other failure is logged once per
	process, and the alias stays callable, which is the newsletter app's own behaviour."""
	global _seal_failure_logged
	for name in ORIGINALS:
		try:
			try:
				fn = frappe.get_attr(name)
			except ImportError:
				continue
			if frappe.override_whitelisted_method(name) != name:
				if fn in frappe.whitelisted:
					frappe.whitelisted.discard(fn)
					_SEALED.add(fn)
			elif fn in _SEALED:
				frappe.whitelisted.add(fn)
				_SEALED.discard(fn)
		except Exception:
			if not _seal_failure_logged:
				_seal_failure_logged = True
				try:
					frappe.log_error(
						title="Email campaigns: sealing the newsletter app's sign-up failed",
						message=frappe.get_traceback(),
						defer_insert=True,
					)
				except Exception:
					pass


def _posted():
	request = getattr(frappe.local, "request", None)
	return bool(request) and (getattr(request, "method", "") or "").upper() == "POST"


class NewsletterUnsubscribePost:
	"""``page_renderer`` hook: a POST that would render another app's ``unsubscribe`` page gets a 403.

	frappe asks every ``page_renderer`` before its own renderers and passes the endpoint, the path
	after ``website_route_rules``. Which file that endpoint renders is decided as frappe's own
	``TemplatePage`` decides it, so ``/unsubscribe/``, ``/unsubscribe.html`` and any rule pointing at it
	are all caught. The newsletter app ships the page today, and frappe's own ``www`` had one through
	version 15; whichever app's page it is, a POST is refused. A GET, and every other page, passes after a method check. Never raises; when the
	lookup itself fails on an unsubscribe address, it refuses."""

	def __init__(self, path=None, http_status_code=None):
		self.path = (path or "").strip("/ ")
		self.http_status_code = http_status_code

	def can_render(self):
		try:
			if not _posted() or "unsubscribe" not in self.path.lower():
				return False
		except Exception:
			return False
		try:
			from frappe.website.page_renderers.template_page import TemplatePage

			page = TemplatePage(self.path, self.http_status_code)
			return getattr(page, "name", None) == "unsubscribe" and getattr(page, "app", None) != (
				"erpnext_enhancements"
			)
		except Exception:
			return True

	def render(self):
		from frappe.website.page_renderers.error_page import ErrorPage

		return ErrorPage(
			http_status_code=403,
			title=_("Not Permitted"),
			message=_(UNSUBSCRIBE_PAGE_CLOSED),
		).render()
