# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Reading Web Store Settings. Nothing in this module writes to it.

It is a Single, and the app's rule for Singles holds: code never writes one field of it. On a
site where nobody has saved the page yet it loads from ``new_doc()`` with every JSON default; a
single ``set_single_value`` would switch it to reading ``tabSingles``, where every other field is
blank. So the sync keeps its own state on the Web Order rows, never on the settings.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint

SETTINGS = "Web Store Settings"


def get_settings():
	return frappe.get_single(SETTINGS)


def is_enabled(settings=None) -> bool:
	"""The master switch: take orders from the website."""
	settings = settings or get_settings()
	return bool(cint(settings.get("enabled")))
