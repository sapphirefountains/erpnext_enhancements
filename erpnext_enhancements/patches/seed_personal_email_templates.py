"""Seed the personal 1-on-1 Email Templates (v1.926.0).

The operations manager asked on 2026-12-15 for templates a person uses to write to one customer
that read as a note from them, not as a mailing: after a visit or call, checking in on a quote, a
thank-you when a job is done, finding a time to visit. The wording is
``email_library.PERSONAL_TEMPLATES``; each signs off with the sender's own name, title and phone
(``ee_sign_off``).

Each template is created **only when no template of that name exists** (``seed_templates``), so a
template someone has edited is never put back, and a deleted one stays deleted. Nothing is sent by
seeding them. Cannot raise, safe twice, and it prints what it did.
"""

from erpnext_enhancements.email_library import PERSONAL_TEMPLATES, seed_templates


def execute():
	seed_templates(PERSONAL_TEMPLATES, "seed_personal_email_templates")
