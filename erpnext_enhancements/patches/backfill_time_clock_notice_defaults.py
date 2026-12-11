"""Give the **existing** Time Kiosk Settings row the location notice's two new defaults (v1.908.0).

v1.908.0 adds ``tracking_policy_version`` (default ``1``) and ``tracking_consent_text`` (the notice
Kremio's time clock shows before it asks for location permission) to Time Kiosk Settings. **A
``default`` on a new field of a Single never reaches the row that already exists** (CLAUDE.md):
``bench migrate`` adds no ``tabSingles`` row for it, so the settings page would show both blank
while ``get_settings()`` ran on its in-process ``DEFAULTS``. The first save of the page would then
store the blank text, and a blank version.

This reuses ``backfill_time_kiosk_settings_defaults.backfill_time_kiosk_settings_defaults``, which
fills each declared default **only where ``tabSingles`` has no row** for the field, and never over
a stored value. It reads ``tabSingles`` in raw SQL, never through ``frappe.db.get_value("Singles",
...)``, which raises on every site (CLAUDE.md). That patch has already run on every site, so its own
entry in ``patches.txt`` will not run again: this is a new entry calling the same function.

Its policy flips (wake lock, retention) are **not** applied again: they were one-time decisions,
and a later opt-out must survive.

Safe to run twice. It never raises: a failure is logged, and ``DEFAULTS`` covers the gap.
"""

import frappe

from erpnext_enhancements.patches.backfill_time_kiosk_settings_defaults import (
	backfill_time_kiosk_settings_defaults,
)


def execute() -> None:
	try:
		written = backfill_time_kiosk_settings_defaults()
		print(f"Time Kiosk Settings: {written} default(s) backfilled for the location notice")
	except Exception:
		frappe.log_error(title="backfill_time_clock_notice_defaults")
