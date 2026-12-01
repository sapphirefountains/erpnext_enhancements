# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Portal Access Grant: the explicit record that a portal account may use one Contact.

A portal account sees the records of the Customers its Contact links to, but only through a Contact
that holds a grant for that account (``portals.parties.contacts_for_user``). frappe binds a Contact's
blank ``user`` to any User with the same email on every save (``Contact.set_user``), so without a
grant, typing a customer's email onto a Contact would have been enough to open that customer's records
to whoever holds the address. Rows are made only by ``portals.access.grant_portal_access`` (staff
invite, rental invite, a signed events agreement), never from a form: no role may create one, and
deleting a row takes the access away while the account stays.
"""

from frappe.model.document import Document


class PortalAccessGrant(Document):
	pass
