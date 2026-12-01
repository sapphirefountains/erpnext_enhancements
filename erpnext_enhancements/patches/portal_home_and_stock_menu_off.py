# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Portals step 1: the portal home becomes ``/my-account`` and ERPNext's stock portal menu rows go off.

Everything is in ``portals/setup.py`` (``apply_portal_settings``), which explains both changes and
never raises: a patch that raises aborts ``bench migrate``, which on this repository is the deploy.
Only a portal home that still points at the Desk, or is blank, is changed. Safe twice: the second run
finds ``/my-account`` and no enabled stock row, and changes nothing.
"""

from erpnext_enhancements.portals.setup import apply_portal_settings


def execute():
	apply_portal_settings()
