# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Email Capture User: one row per person who turned email capture on for themselves.

The Gmail add-on writes it (``email_capture.set_opt_in``) the first time the person ticks the
switch on its panel. Nobody's email is logged until their row says so.

A System Manager can untick a row to stop one person without touching anyone else, and that
untick sticks: the row records who turned it off (``turned_off_by``), and the add-on turns capture
back on only for a person who turned it off themself (``email_capture.can_turn_on``). Ticking the
row again, or setting Turned Off By to the person, lets them decide again.

Turning a row off, by either of them, or deleting it, also ends every thread the person kept logged
(``Watched Email Thread``, v1.928.0). Turning capture back on does not bring those back.
"""

import frappe
from frappe.model.document import Document
from frappe.utils import cint, now_datetime


class EmailCaptureUser(Document):
	def validate(self):
		if cint(self.enabled):
			self.turned_off_by = None
			self.turned_off_on = None
		elif self.is_new() or self.has_value_changed("enabled"):
			# Whoever is saving: the person themself from the add-on (the request runs as them), or
			# the System Manager on the form.
			self.turned_off_by = frappe.session.user
			self.turned_off_on = now_datetime()

	def on_update(self):
		if not cint(self.get("enabled")):
			self._stop_watching()

	def on_trash(self):
		self._stop_watching()

	def _stop_watching(self):
		from erpnext_enhancements.crm_enhancements import email_capture

		email_capture.stop_watching({"user": self.get("user") or self.name})
