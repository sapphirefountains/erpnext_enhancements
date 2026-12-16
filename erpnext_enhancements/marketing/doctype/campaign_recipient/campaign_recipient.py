# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Controller for Campaign Recipient (v1.931.0): one row per email a campaign tried to send.

Written and moved on only by ``marketing.email_campaigns.recipients``; see that module for why the
campaign keeps its own record rather than reading the Email Queue."""

from frappe.model.document import Document


class CampaignRecipient(Document):
	pass
