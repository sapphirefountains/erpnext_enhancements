# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Opens and clicks for campaign emails (v1.932.0).

**Opens** come from a 1x1 image in the shell's footer whose address names the email's Campaign
Recipient row, signed (``audience_rules.sign_open``) so nobody can mark someone else's email opened
by guessing a row. Treat them as an indicator, never a fact: mail filters and privacy features fetch
every image on delivery (93% of this site's tracked email reads as "opened"), and a reader who blocks
images never fires it. The endpoint always answers with the image, signed or not, and records the open
after the response, as frappe's own read tracker does.

**Clicks** are counted per campaign, not per person, by UTM tags (the operations manager's pick:
no counting redirect, so no new public endpoint and no link that stops working if this site does).
Every link in the content to the company's website gets ``utm_source=newsletter``,
``utm_medium=email`` and the campaign, through the Tracked Link code (``insights.tracked_url``), so
GA4 and the Marketing Performance page count the visits, and ``crm_enhancements/attribution.py``
already turns ``utm_medium=email`` into the Lead Source "Email Campaign". Links to this ERPNext site
(a portal page, the preferences page) are left alone: GA4 does not see them. So is a link the author
tagged themselves, as social posts do (``publish/tracking.has_utm``): somebody tagged it on purpose.
"""

from urllib.parse import urlencode, urlsplit

import frappe
from frappe.database.utils import commit_after_response
from frappe.rate_limiter import rate_limit
from frappe.utils.verified_command import get_secret

from erpnext_enhancements.marketing.email_campaigns import audience_rules, recipients

PIXEL_METHOD = "erpnext_enhancements.marketing.email_campaigns.tracking.opened"


def open_url(row):
	"""The signed pixel address for one Campaign Recipient row."""
	query = urlencode({"r": row, "sig": audience_rules.sign_open(get_secret(), row)})
	return frappe.utils.get_url(f"/api/method/{PIXEL_METHOD}?{query}")


def _verified(row, sig):
	try:
		return audience_rules.open_ok(get_secret(), row, sig)
	except Exception:
		return False


def _record(row):
	try:
		recipients.opened(row)
	except Exception:
		frappe.log_error(title="Email campaigns: an open could not be recorded")


# Guest and GET: an image in an email is fetched by the recipient's mail client or its image proxy,
# signed in to nothing. Generous limit, because every Gmail reader's image arrives from Google's proxy.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=3000, seconds=3600, methods=["GET"])
def opened(r=None, sig=None):
	if isinstance(r, str) and isinstance(sig, str) and _verified(r, sig):
		commit_after_response(lambda: _record(r))
	frappe.response.update(frappe.utils.get_imaginary_pixel_response())


def link_tagger(campaign):
	"""``tag(url)`` for ``audience_rules.tag_links``: the website's links tagged for ``campaign``."""
	from erpnext_enhancements.marketing.performance import insights
	from erpnext_enhancements.marketing.publish import tracking

	site_host = (urlsplit(frappe.utils.get_url()).hostname or "").lower()

	def tag(url):
		if not tracking.is_own(url) or tracking.has_utm(url):
			return None
		if (urlsplit(url.strip()).hostname or "").lower() == site_host:
			return None
		try:
			return insights.tracked_url(url, audience_rules.UTM_SOURCE, audience_rules.UTM_MEDIUM, campaign)
		except ValueError:
			return None

	return tag


def campaign_tag(doc):
	"""The ``utm_campaign`` a campaign's links carry."""
	return audience_rules.campaign_slug(doc.get("campaign"), doc.get("subject"), doc.get("name"))


def tag_campaign_links(body, doc):
	return audience_rules.tag_links(body, link_tagger(campaign_tag(doc)))
