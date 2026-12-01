# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Portal Access Grant: the explicit record that a portal account may see one party through one Contact.

A portal account sees the records of a Customer (or Supplier) only through a grant naming that
Contact, that account and that party, and only while the Contact is still bound to the account and
still links to the party (``portals.parties.parties_for_user``). frappe binds a Contact's blank
``user`` to any User with the same email on every save (``Contact.set_user``), and staff can link a
Contact to more customers at any time, so neither the binding nor the links alone can be what gives
access. Rows are made only by ``portals.access.grant_portal_access`` (staff invite, rental invite, a
signed events agreement), never from a form: no role may create one. Deleting a row takes the access
away while the account stays.

**The name is the grant.** :func:`grant_name` derives it from the four values, so a second insert of
the same grant, from a retry or two requests at once, fails on the primary key instead of leaving
two rows.
"""

import hashlib

from frappe.model.document import Document


def grant_name(contact, user, party_type, party):
	"""``PAG-`` and 20 hex characters of a SHA-256 of the four values, case folded."""
	key = "|".join(str(v or "").strip().lower() for v in (contact, user, party_type, party))
	return "PAG-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


class PortalAccessGrant(Document):
	def autoname(self):
		self.name = grant_name(self.contact, self.user, self.party_type, self.party)
