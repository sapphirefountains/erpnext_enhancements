# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Controller for the Tracking Setting Change doctype (v1.912.0).

One row each time Time Kiosk Settings' ``enable_tracking`` switch or the location notice's
``tracking_policy_version`` changes, with both values before and after, when and by whom. Kremio's
time clock needs that history: a point recorded while tracking was on, or while the person held
an acceptance of the notice then in force, is kept even if it reaches the site after the switch
or the notice changed (``workforce/time_clock.tracking_spans``).

Rows are written only by ``TimeKioskSettings.on_update``, with ``ignore_permissions``. Nobody
creates, edits or deletes one from the Desk (``in_create``, every field read-only, no write or
delete permission): the history is evidence. The Location Timeline's roles (System Manager, HR
Manager, Projects Manager) read it.

Carrying the values *before* each change means the first row says what was in force before it,
so no baseline row is needed and nothing is written on migrate. With no row at all, nothing has
changed since this table existed, and the current settings hold throughout.

No custom controller logic.
"""

from frappe.model.document import Document


class TrackingSettingChange(Document):
	pass
