# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Controller for the Time Clock Consent doctype (v1.910.0).

One person's answer to the location notice that Kremio's time clock shows before it asks for
location permission (decision E of the Kremio-on-Sapphire plan): who answered, which notice
version (Time Kiosk Settings ``tracking_policy_version``), accepted or declined, when, and from
which app and phone.

Rows are written only by ``workforce/time_clock.record_consent``, with ``ignore_permissions``,
as the session user. Nobody can create or edit one from the Desk (``in_create``, every field
read-only, no write permission). The person reads their own rows (``if_owner``), and the Location
Timeline's roles (System Manager, HR Manager, Projects Manager) read everyone's.
``workforce/time_clock.consent_state`` reads the latest row for the current version.

No custom controller logic.
"""

from frappe.model.document import Document


class TimeClockConsent(Document):
	pass
