"""Controller for the ``QuickBooks Raw Payload`` doctype.

Append-only audit log of every QBO payload the integration fetched or received,
written by ``sync.store_raw_payload``. Stores the source (Import/Resync/Webhook/
CDC/Manual), entity type/id, owning realm, the linked sync log and the verbatim
JSON payload. It is also the data source replayed by ``sync.run_resync`` and
``mapping.link_existing_record``. No custom controller logic.

**The lookup index (v1.850.0).** Everything that reads "the newest payload for this QuickBooks
record" filters on type and id and sorts by ``creation`` (``mapping._latest_raw_payload``,
``reconcile._payload_total``, the QuickBooks Invoice Total Check report). With only the
single-column ``qbo_id`` index that meant sorting every payload a record ever had, across a
table of about a million rows and 2.6 GB on production (2026-12-01); the report took 27 s for a
range across every year. ``PAYLOAD_LOOKUP_FIELDS`` makes it an index read.
``on_doctype_update`` gives it to a fresh install and to any later re-import of this DocType;
an existing site got it from ``patches/add_raw_payload_lookup_index.py``, which builds it online
and can never fail a migrate.
"""

import frappe
from frappe.model.document import Document

PAYLOAD_LOOKUP_INDEX = "qbo_entity_type_qbo_id_creation_index"
PAYLOAD_LOOKUP_FIELDS = ("qbo_entity_type", "qbo_id", "creation")


class QuickBooksRawPayload(Document):
	"""Stored QBO payload record; behaviour is entirely the Frappe default."""

	pass


def on_doctype_update():
	"""Frappe calls this when the DocType is (re)imported; ``add_index`` skips an index that exists."""
	frappe.db.add_index(
		"QuickBooks Raw Payload", list(PAYLOAD_LOOKUP_FIELDS), index_name=PAYLOAD_LOOKUP_INDEX
	)
