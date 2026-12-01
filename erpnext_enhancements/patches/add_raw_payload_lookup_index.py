"""Index ``tabQuickBooks Raw Payload`` on (type, id, creation), online, without ever failing a migrate.

The newest-payload lookup (``mapping._latest_raw_payload``, ``reconcile._payload_total`` and the
QuickBooks Invoice Total Check report, v1.850.0) filters on ``qbo_entity_type`` and ``qbo_id`` and
sorts by ``creation``. The table had only a single-column ``qbo_id`` index; on production
(2026-12-01) it held about a million rows and 2.6 GB, and the report spent 27 s on a range across
every year before it fetched a single payload. The composite index makes that lookup an index
read. Its name and columns live on the controller (``quickbooks_raw_payload.PAYLOAD_LOOKUP_*``),
whose ``on_doctype_update`` gives a fresh install the same index.

**Why a patch that cannot raise.** On this repo ``bench migrate`` is the deploy, and a patch that
raises stops it half-way (CLAUDE.md, the ``tabSingles`` bullet). An index is a speed-up, not data:
if it cannot be built now, the deploy must still finish and the report still works, only slower.
So a failure is printed to the migrate log and written to the Error Log as a plain message (never
``log_error`` with a traceback, which publishes frame locals) and the patch returns. Patch Log then
records it as run; to try again, run ``execute`` from a bench console.

**Why it is safe on a live table.** MariaDB 10.11 builds a secondary InnoDB index in place with
concurrent reads and writes allowed. ``ALGORITHM=INPLACE, LOCK=NONE`` is spelled out so the server
refuses, rather than quietly falling back to a table copy or a lock, if it ever cannot. The only
lock is the brief metadata lock at the start and end; ``lock_wait_timeout`` is cut to 60 s for this
statement so a long transaction holding the table makes the ALTER give up instead of stalling the
deploy, and every query queued behind it, for the server default of a day. It is restored after.

Safe to run twice: an existing index is skipped before any ALTER is sent.
"""

import frappe

from erpnext_enhancements.quickbooks_online.doctype.quickbooks_raw_payload.quickbooks_raw_payload import (
	PAYLOAD_LOOKUP_FIELDS,
	PAYLOAD_LOOKUP_INDEX,
)

TABLE = "tabQuickBooks Raw Payload"
LOCK_WAIT_SECONDS = 60


def alter_statement() -> str:
	columns = ", ".join(f"`{field}`" for field in PAYLOAD_LOOKUP_FIELDS)
	return (
		f"ALTER TABLE `{TABLE}` ADD INDEX IF NOT EXISTS `{PAYLOAD_LOOKUP_INDEX}` ({columns}), "
		"ALGORITHM=INPLACE, LOCK=NONE"
	)


def execute() -> None:
	if frappe.db.has_index(TABLE, PAYLOAD_LOOKUP_INDEX):
		return
	frappe.db.commit()
	try:
		frappe.db.sql(f"SET SESSION lock_wait_timeout = {int(LOCK_WAIT_SECONDS)}")
		frappe.db.sql(alter_statement())
	except Exception as exc:
		note = (
			f"{type(exc).__name__}: {exc}. The QuickBooks Raw Payload lookup index was not added; "
			"reports that read the newest payload still work, only slower. To retry: bench --site <site> "
			"execute erpnext_enhancements.patches.add_raw_payload_lookup_index.execute"
		)
		print(note)
		try:
			frappe.log_error(title="QuickBooks Raw Payload index not added", message=note)
		except Exception:
			pass
	finally:
		try:
			frappe.db.sql("SET SESSION lock_wait_timeout = DEFAULT")
		except Exception:
			pass
