# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A certified pay application as a Sales Invoice, as arithmetic. No frappe. (Estimating B8.)

The invoice is **gross**, with retainage to its own account (Nik's concept page, 2026-11-04)::

    items              one per schedule-of-values line that moved: G now - G on the previous
                       application (= this period's work + the change in stored material), qty 1,
                       rate = that amount, into income. A line whose work went down is a negative row.
    retainage held     - (change in retainage before releases), an Actual charge row against
                       Retainage Receivable. Negative when retainage grows, which is the usual case.
    retainage released + what this application releases (B9), an Actual charge row against the same
                       account. A pure Retainage Release application bills only this, on one 0-rate
                       line (an invoice needs an item).

so ``grand total = sum(items) - (retainage now - retainage on the previous application)``, which is
the change in G702 line 6 (earned less retainage) since the previous application.

**That is G702 line 8 less any shortfall carried forward**, and the difference is deliberate:

    line 8 = line 6 - line 7,   line 7 = what the earlier applications were CERTIFIED for

A short certification (``amount_certified < current_payment_due``) still invoices the whole amount
due: the shortfall is a dispute and stays receivable on that invoice. Line 7 then carries the same
shortfall into the next application's line 8, by construction, so invoicing the next line 8 in full
would bill the disputed amount twice. The invoice therefore bills ``line 8 - carried shortfall``,
where ``carried shortfall = previous line 6 - line 7``; it is 0 on every job whose applications were
all certified in full, and then the invoice is exactly line 8. :func:`plan_invoice` computes the
total both ways, from the lines up and from the G702 down, and refuses when they differ by a cent.

Every figure is in whole cents (``pay_app_math.cents``); the plan comes back in dollars.
"""

from erpnext_enhancements.estimating import pay_app_math as pm

#: Why no invoice is made, as codes the controller turns into a message.
MISMATCH = "TOTAL_MISMATCH"
NEGATIVE = "NEGATIVE_TOTAL"
NOTHING = "NOTHING_TO_BILL"


class InvoiceMismatch(ValueError):
	"""The invoice built from the lines does not equal what the G702 says is due."""


def _label(line):
	return f"{line.get('item_no') or ''} {line.get('description') or ''}".strip() or "Line"


def plan_invoice(application, lines, previous=None, previous_lines=None):
	"""The Sales Invoice for one certified pay application, before any frappe document exists.

	``application``: the stored G702 of this application, ``current_payment_due`` (line 8),
	``total_earned_less_retainage`` (line 6), ``less_previous_certificates`` (line 7),
	``total_retainage`` (line 5), ``retainage_released`` (released on this application),
	``amount_certified``, ``application_type``.
	``lines``: its lines, each ``line_key``, ``item_no``, ``description``, ``total_completed`` (G),
	``this_period`` (E) and ``stored`` (F).
	``previous``: the previous application's ``total_earned_less_retainage`` and
	``total_retainage``, or None for the first one. ``previous_lines``: its lines by ``line_key``,
	each ``total_completed`` and ``stored``.

	Returns ``{"items", "retainage_held", "retainage_released", "grand_total", "expected_total",
	"current_payment_due", "carried_shortfall", "shortfall", "refusal"}`` in dollars. ``items`` are
	``{"line_key", "label", "amount", "this_period", "stored_change"}`` in schedule order, lines that
	did not move left out. ``refusal`` is None, or ``(code, message)`` when no invoice should be made;
	a mismatch raises :class:`InvoiceMismatch` instead, because it is a bug and not a state of the job.
	"""
	previous = previous or {}
	previous_lines = previous_lines or {}
	items = []
	seen = set()
	for line in lines or []:
		key = line.get("line_key")
		seen.add(key)
		before = previous_lines.get(key) or {}
		g_change = pm.cents(line.get("total_completed")) - pm.cents(before.get("total_completed"))
		stored_change = pm.cents(line.get("stored")) - pm.cents(before.get("stored"))
		if not g_change:
			continue
		items.append(
			{
				"line_key": key,
				"label": _label(line),
				"amount": g_change,
				"this_period": pm.cents(line.get("this_period")),
				"stored_change": stored_change,
			}
		)
	# A line billed before and gone now (never expected: a change order on a certified application cannot
	# be canceled) takes its billing back, so the identity below still holds to the cent.
	for key, before in previous_lines.items():
		if key in seen or not pm.cents(before.get("total_completed")):
			continue
		amount = -pm.cents(before.get("total_completed"))
		items.append(
			{
				"line_key": key,
				"label": _label(before),
				"amount": amount,
				"this_period": 0,
				"stored_change": -pm.cents(before.get("stored")),
			}
		)

	retainage_change = pm.cents(application.get("total_retainage")) - pm.cents(
		previous.get("total_retainage")
	)
	released = pm.cents(application.get("retainage_released"))
	held_change = retainage_change + released  # what retainage did before this application's releases
	gross = sum(i["amount"] for i in items)
	grand = gross - held_change + released

	due = pm.cents(application.get("current_payment_due"))
	carried = (
		pm.cents(previous.get("total_earned_less_retainage"))
		- pm.cents(application.get("less_previous_certificates"))
		if previous
		else 0
	)
	expected = due - carried
	line_6_change = pm.cents(application.get("total_earned_less_retainage")) - pm.cents(
		previous.get("total_earned_less_retainage")
	)
	if grand != expected or grand != line_6_change:
		raise InvoiceMismatch(
			f"The invoice built from the lines comes to {pm.dollars(grand):,.2f}, but the application says "
			f"{pm.dollars(expected):,.2f} is due on it (line 8 {pm.dollars(due):,.2f} less "
			f"{pm.dollars(carried):,.2f} carried forward)."
		)

	refusal = None
	if grand < 0:
		refusal = (
			NEGATIVE,
			f"This application takes back {pm.dollars(-grand):,.2f} more than it bills, so it needs a credit "
			"note, not an invoice. Make the credit note by hand.",
		)
	elif grand == 0 and not items and not held_change and not released:
		refusal = (NOTHING, "This application bills nothing, so no invoice was made.")

	certified = application.get("amount_certified")
	shortfall = max(due - pm.cents(certified), 0) if certified is not None else 0
	for item in items:
		for k in ("amount", "this_period", "stored_change"):
			item[k] = pm.dollars(item[k])
	return {
		"items": items,
		"retainage_held": pm.dollars(-held_change),
		"retainage_released": pm.dollars(released),
		"grand_total": pm.dollars(grand),
		"expected_total": pm.dollars(expected),
		"current_payment_due": pm.dollars(due),
		"carried_shortfall": pm.dollars(carried),
		"shortfall": pm.dollars(shortfall),
		"refusal": refusal,
	}


def item_description(item):
	"""What one invoice line says it bills: this period's work, and the stored material that moved."""
	parts = [item["label"]]
	if item.get("this_period"):
		parts.append(f"work this period {item['this_period']:,.2f}")
	if item.get("stored_change"):
		verb = "added to" if item["stored_change"] > 0 else "installed from"
		parts.append(f"{abs(item['stored_change']):,.2f} {verb} stored materials")
	return parts[0] if len(parts) == 1 else f"{parts[0]}: " + "; ".join(parts[1:])
