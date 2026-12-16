# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Controller for the public ``/email-preferences`` page (v1.931.0).

**The filename matters.** Frappe imports a page's controller by the template's basename with
hyphens turned into underscores, so ``email-preferences.html`` needs ``email_preferences.py``
(``scripts/check_www_controllers.py`` fails the build on a hyphen).

The visible Unsubscribe link in a campaign email's footer opens this page
(``marketing/email_campaigns/links.page_url``). Opening it changes nothing: mail filters open
every link in a message to scan it. The page shows one button, which POSTs to
``marketing.email_campaigns.unsubscribe.confirm``. The signed link is the only authority, and an
unsigned or altered one shows the same "not valid" page whatever address it names.
"""

import frappe

from erpnext_enhancements.marketing.email_campaigns import consent, links, rules

no_cache = 1


def get_context(context):
	context.no_cache = 1
	email = rules.normalize_email(frappe.form_dict.get("email"))
	campaign = str(frappe.form_dict.get("campaign") or "")[:140]
	sig = str(frappe.form_dict.get("sig") or "")[:128]
	valid = links.verify(email, campaign, sig)

	context.valid = valid
	context.email = email if valid else ""
	context.already = bool(valid and email in consent.refused([email]))
	# Not ``boot``: frappe's web pages put their own ``boot`` in the context before get_context
	# runs, and base.html reads it for <html lang>, frappe.boot and frappe.sys_defaults.
	context.ep = {
		# A Guest session carries no CSRF token and frappe checks none for it; a signed-in user
		# opening the link does, so the session's existing token goes with the button (never
		# frappe.sessions.get_csrf_token(), which mints one a Guest session never keeps).
		"csrf_token": (getattr(frappe.session, "data", None) or {}).get("csrf_token") or "",
		"email": email if valid else "",
		"campaign": campaign if valid else "",
		"sig": sig if valid else "",
	}
	return context
