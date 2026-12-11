"""What a finished visit's email may truthfully say about its invoice (v1.903.0).

Until v1.903.0 the "Maintenance Finalized" Notification said "A draft Sales Invoice has been
generated for your review" over a **Draft Sales Invoice** row, and on prod that row was empty
on every one it ever sent. The field name was right (``sales_invoice``, the Link
``create_sales_invoice`` stamps). Three separate causes, and any one of them is enough:

1. **Timing, so it is empty by design.** The Notification fires on the ``workflow_state``
   change to Final/Submitted, inside the submit request: frappe evaluates a Value Change
   alert synchronously in ``Document.run_notifications`` (read at v16.63.2). The draft comes
   from ``api.maintenance_workflow.process_maintenance_submission``, which ``on_submit``
   enqueues and which cannot start until that request commits. So the row is blank when the
   email renders, whatever the settings say.
2. **The switch is off.** ERPNext Enhancements Settings → Draft Invoices from Approved Visits
   (``maintenance_invoicing_enabled``) defaults off until the QuickBooks cutover, and
   ``create_sales_invoice`` returns before drafting anything while it is.
3. **Most contracts never get a per-visit draft.** A Monthly, Quarterly or Annual contract
   bills in arrears from the contract (``api.maintenance_billing``, under its own Recurring
   Maintenance Billing switch). ``create_sales_invoice`` only comments and returns.

Read-only on prod, 2026-12-11: 17 visits had reached Final/Submitted since 2026-10-12 (8 on
Monthly contracts, 9 Per Visit), none had a ``sales_invoice``, no Sales Invoice named a visit
in ``custom_maintenance_record``, and the switch was off.

So the email now says what is true when it renders: the invoice when there is one, otherwise
why there is none, or that one is on its way. :func:`billing_status` decides; the
``ee_visit_billing`` Jinja global in ``email_style`` hands it to the Notification body.
"""

import frappe
from frappe import _

SETTINGS = "ERPNext Enhancements Settings"
PER_VISIT = "Per Visit"


def billing_status(doc):
	"""``{"invoice", "url", "value", "line"}`` for a Sapphire Maintenance Record.

	``value`` is a few words for a label/value row, ``line`` a sentence for the body, and
	``invoice`` / ``url`` name the Sales Invoice when one covers the visit (else ``None``).
	Never raises: Notification.send() turns a raise into a dropped email, and an email that
	cannot say where the invoice stands is still worth sending.
	"""
	try:
		return _status(doc)
	except Exception:
		return _result(_("Not known"), _("Open the record to see whether it has a Sales Invoice."))


def _result(value, line, invoice=None, url=None):
	return {"invoice": invoice, "url": url, "value": value, "line": line}


def _status(doc):
	from frappe.utils import cint

	invoice = _invoice_for(doc)
	if invoice:
		name, docstatus = invoice
		url = frappe.utils.get_url_to_form("Sales Invoice", name)
		if docstatus == 0:
			return _result(
				_("{0} (draft)").format(name),
				_("Draft Sales Invoice {0} covers this visit. Review it before it posts.").format(name),
				name,
				url,
			)
		return _result(name, _("Sales Invoice {0} covers this visit.").format(name), name, url)

	frequency, contract = _frequency(doc)
	if frequency != PER_VISIT:
		if cint(frappe.db.get_single_value(SETTINGS, "recurring_maintenance_billing")):
			return _result(
				_("On the contract's {0} invoice").format(_(frequency)),
				_(
					"No invoice is drafted for this visit on its own: contract {0} bills {1}, and the visit "
					"goes on the contract's draft invoice when its billing period closes."
				).format(contract, _(frequency)),
			)
		return _result(
			_("Not drafted in ERPNext"),
			_(
				"No invoice is drafted for this visit: contract {0} bills {1}, and Recurring Maintenance "
				"Billing is switched off in ERPNext, so bill it outside ERPNext."
			).format(contract, _(frequency)),
		)

	if not cint(frappe.db.get_single_value(SETTINGS, "maintenance_invoicing_enabled")):
		return _result(
			_("Not drafted in ERPNext"),
			_(
				"Draft Invoices from Approved Visits is switched off, so no Sales Invoice is drafted in "
				"ERPNext for this visit. Bill it outside ERPNext."
			),
		)

	return _result(
		_("Being drafted"),
		_(
			"A draft Sales Invoice is being made in the background and will be linked on the record "
			"within a few minutes. If it does not appear, the record's comments say why."
		),
	)


def _invoice_for(doc):
	"""``(name, docstatus)`` of the live Sales Invoice covering the visit, or ``None``.

	The record's own ``sales_invoice`` first (the per-visit draft and the monthly roll-up both
	stamp it), then any invoice whose ``custom_maintenance_record`` names the visit. A canceled
	invoice covers nothing.
	"""
	name = doc.get("sales_invoice")
	if name:
		docstatus = frappe.db.get_value("Sales Invoice", name, "docstatus")
		if docstatus is not None and int(docstatus) < 2:
			return name, int(docstatus)
	if doc.get("name") and frappe.db.has_column("Sales Invoice", "custom_maintenance_record"):
		row = frappe.db.get_value(
			"Sales Invoice",
			{"custom_maintenance_record": doc.get("name"), "docstatus": ["<", 2]},
			["name", "docstatus"],
		)
		if row:
			return row[0], int(row[1])
	return None


def _frequency(doc):
	"""``(invoicing frequency, contract name)``. A Service Call visit bills per visit and has no
	contract; so does a visit whose contract has no frequency set (``create_sales_invoice``'s
	own default)."""
	if doc.get("service_call"):
		return PER_VISIT, None
	contract = doc.get("maintenance_contract")
	if not contract:
		return PER_VISIT, None
	frequency = frappe.db.get_value("Sapphire Maintenance Contract", contract, "invoicing_frequency")
	return (frequency or PER_VISIT), contract
