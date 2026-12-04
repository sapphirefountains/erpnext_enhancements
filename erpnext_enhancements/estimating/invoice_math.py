# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A certified pay application as a Sales Invoice, as arithmetic. No frappe. (Estimating B8.)

The invoice is **gross**, with retainage to its own account (the operations manager's concept page, 2026-11-04), and it
bills **the amount certified** (the operations manager, 2026-12-01: "Amount certified")::

    items              one per schedule-of-values line: G now - G on the previous application
                       (= this period's work + the change in stored material), qty 1, rate = that
                       amount, into income. A line whose work went down is a negative row.
    retainage held     - (change in retainage before releases), an Actual charge row against
                       Retainage Receivable. Negative when retainage grows, which is the usual case.
    retainage released + what this application releases (B9), an Actual charge row against the same
                       account. A pure Retainage Release application bills only this, on one 0-rate
                       line (an invoice needs an item).

Those components add up to the change in G702 line 6 (earned less retainage). Certified in full, the
invoice is exactly them, and exactly G702 line 8.

**A short certification** (``amount_certified < current_payment_due``) invoices only what was
certified. The shortfall is split across **this application's own components** in proportion (whole
cents, largest remainder, so they add up to the amount certified exactly): each line's gross and the
retainage rows are billed at the same fraction, so the retainage on the part not certified is not
booked either. What is left of each component is **carried** to the next application, because G702
line 7 sums what was certified and so puts the shortfall back into the next line 8::

    line 8 (next) = change in line 6 (next) + carried    carried = previous line 6 - line 7

The next invoice bills its own components plus the carried ones, at the fraction that application is
certified for. So across a job the invoices add up to line 7 of the application after the last one
(everything ever certified), and on a job certified in full they add up to line 6. A Final
application must be certified in full (``pay_app_math.refusals``), so it clears whatever is carried.

The carried amounts are not stored anywhere: they are worked out again from the chain of
applications (:func:`plan_invoice` takes the previous application's ``carried_out``), and the net of
them is checked against ``previous line 6 - line 7`` from the stored G702. :func:`plan_invoice` also
checks its components against line 8, in cents, and refuses when they differ.

Every figure is in whole cents (``pay_app_math.cents``); the plan comes back in dollars, except
``carried_out``, which is cents for the next application's plan.
"""

import math
from fractions import Fraction

from erpnext_enhancements.estimating import pay_app_math as pm

#: Why no invoice is made, as codes the controller turns into a message.
MISMATCH = "TOTAL_MISMATCH"
NEGATIVE = "NEGATIVE_TOTAL"
NOTHING = "NOTHING_TO_BILL"

NO_CARRY = {"lines": {}, "labels": {}, "held": 0, "released": 0}


class InvoiceMismatch(ValueError):
	"""The invoice built from the lines does not equal what the G702 says is due."""


def _label(line):
	return f"{line.get('item_no') or ''} {line.get('description') or ''}".strip() or "Line"


def apportion(parts, target):
	"""``parts`` (whole cents, any sign) scaled to add up to ``target`` exactly: each part gets its
	share ``part x target / sum``, rounded down, and the cents left over go to the largest remainders
	(ties to the earlier part). ``parts`` unchanged when ``target`` is their sum."""
	full = sum(parts)
	if target == full or not full:
		return list(parts)
	exact = [Fraction(p * target, full) for p in parts]
	shares = [math.floor(e) for e in exact]
	left = target - sum(shares)  # 0 <= left < len(parts), since the shares sum to target exactly
	order = sorted(range(len(parts)), key=lambda i: (-(exact[i] - shares[i]), i))
	for i in order[:left]:
		shares[i] += 1
	return shares


def plan_invoice(application, lines, previous=None, previous_lines=None, carried=None):
	"""The Sales Invoice for one certified pay application, before any frappe document exists.

	``application``: the stored G702 of this application, ``current_payment_due`` (line 8),
	``total_earned_less_retainage`` (line 6), ``less_previous_certificates`` (line 7),
	``total_retainage`` (line 5), ``retainage_released`` (released on this application) and
	``amount_certified`` (None reads as the payment due).
	``lines``: its lines, each ``line_key``, ``item_no``, ``description``, ``total_completed`` (G),
	``this_period`` (E) and ``stored`` (F).
	``previous``: the previous application's ``total_earned_less_retainage`` and
	``total_retainage``, or None for the first one. ``previous_lines``: its lines by ``line_key``,
	each ``total_completed`` and ``stored``. ``carried``: the previous application's plan's
	``carried_out`` (None when nothing was left uncertified).

	Returns ``{"items", "retainage_held", "retainage_released", "grand_total", "expected_total",
	"current_payment_due", "carried_in", "shortfall", "carried_out", "refusal"}``, money in dollars.
	``items`` are ``{"line_key", "label", "amount", "this_period", "stored_change", "carried_in",
	"not_certified"}`` in schedule order, lines with nothing to bill left out. ``refusal`` is None, or
	``(code, message)`` when no invoice should be made; a mismatch raises :class:`InvoiceMismatch`,
	because it is a bug and not a state of the job.
	"""
	previous = previous or {}
	previous_lines = previous_lines or {}
	carried = carried or NO_CARRY
	carried_lines = carried.get("lines") or {}
	labels = dict(carried.get("labels") or {})

	# This application's own components, per line, in schedule order.
	rows = []  # (key, change in G, this period, stored change)
	seen = set()
	for line in lines or []:
		key = line.get("line_key")
		seen.add(key)
		labels[key] = _label(line)
		before = previous_lines.get(key) or {}
		rows.append(
			(
				key,
				pm.cents(line.get("total_completed")) - pm.cents(before.get("total_completed")),
				pm.cents(line.get("this_period")),
				pm.cents(line.get("stored")) - pm.cents(before.get("stored")),
			)
		)
	# A line billed before and gone now (never expected: a change order on a certified application cannot
	# be canceled) takes its billing back, so the identities below still hold to the cent.
	for key, before in previous_lines.items():
		if key not in seen and pm.cents(before.get("total_completed")):
			labels.setdefault(key, _label(before))
			rows.append((key, -pm.cents(before.get("total_completed")), 0, -pm.cents(before.get("stored"))))
			seen.add(key)
	# A line carrying an uncertified amount but not on this application at all.
	for key in carried_lines:
		if key not in seen:
			rows.append((key, 0, 0, 0))
			seen.add(key)

	retainage_change = pm.cents(application.get("total_retainage")) - pm.cents(
		previous.get("total_retainage")
	)
	released = pm.cents(application.get("retainage_released"))
	held_change = retainage_change + released  # what retainage did before this application's releases
	own_total = sum(r[1] for r in rows) - held_change + released

	# The checks, all in cents. Our own components are the change in line 6; with what is carried they are
	# line 8; and what is carried is what line 7 left out.
	due = pm.cents(application.get("current_payment_due"))
	line_6_change = pm.cents(application.get("total_earned_less_retainage")) - pm.cents(
		previous.get("total_earned_less_retainage")
	)
	carried_net = (
		sum(carried_lines.values()) + int(carried.get("held") or 0) + int(carried.get("released") or 0)
	)
	line_7_gap = (
		pm.cents(previous.get("total_earned_less_retainage"))
		- pm.cents(application.get("less_previous_certificates"))
		if previous
		else 0
	)
	if own_total != line_6_change or own_total + carried_net != due or carried_net != line_7_gap:
		raise InvoiceMismatch(
			f"The invoice built from the lines comes to {pm.dollars(own_total + carried_net):,.2f} "
			f"({pm.dollars(carried_net):,.2f} of it carried from earlier applications), but the application "
			f"says {pm.dollars(due):,.2f} is due (line 8), of which {pm.dollars(line_7_gap):,.2f} was left "
			"uncertified before."
		)

	# Full components (own + carried), then scaled to the amount certified.
	full = [r[1] + int(carried_lines.get(r[0]) or 0) for r in rows]
	full_held = -held_change + int(carried.get("held") or 0)
	full_released = released + int(carried.get("released") or 0)
	certified = application.get("amount_certified")
	target = due if certified is None else pm.cents(certified)
	billed = apportion([*full, full_held, full_released], target) if 0 <= target <= due else None

	refusal = None
	if billed is None:
		refusal = (
			NEGATIVE,
			f"The amount certified, {pm.dollars(target):,.2f}, is not between nothing and the "
			f"{pm.dollars(due):,.2f} due, so no invoice was made.",
		)
		billed = [0] * (len(full) + 2)
	elif target == 0:
		refusal = (
			NOTHING,
			"This application is certified for nothing, so no invoice was made."
			if due
			else "This application bills nothing, so no invoice was made.",
		)

	bill_lines, bill_held, bill_released = billed[: len(full)], billed[-2], billed[-1]
	items = []
	carried_out = {
		"lines": {},
		"labels": {},
		"held": full_held - bill_held,
		"released": full_released - bill_released,
	}
	for (key, _g, e, stored_change), f, b in zip(rows, full, bill_lines, strict=True):
		if f - b:
			carried_out["lines"][key] = f - b
			carried_out["labels"][key] = labels.get(key) or "Line"
		if not b:
			continue
		items.append(
			{
				"line_key": key,
				"label": labels.get(key) or "Line",
				"amount": pm.dollars(b),
				"this_period": pm.dollars(e),
				"stored_change": pm.dollars(stored_change),
				"carried_in": pm.dollars(int(carried_lines.get(key) or 0)),
				"not_certified": pm.dollars(f - b),
			}
		)
	return {
		"items": items,
		"retainage_held": pm.dollars(bill_held),
		"retainage_released": pm.dollars(bill_released),
		"grand_total": pm.dollars(sum(billed)),
		"expected_total": pm.dollars(target),
		"current_payment_due": pm.dollars(due),
		"carried_in": pm.dollars(carried_net),
		"shortfall": pm.dollars(due - target),
		"carried_out": carried_out,
		"refusal": refusal,
	}


def item_description(item):
	"""What one invoice line says it bills: this period's work, the stored material that moved, and
	any amount certified now from earlier applications or left uncertified for the next one."""
	parts = [item["label"]]
	if item.get("this_period"):
		parts.append(f"work this period {item['this_period']:,.2f}")
	if item.get("stored_change"):
		verb = "added to" if item["stored_change"] > 0 else "installed from"
		parts.append(f"{abs(item['stored_change']):,.2f} {verb} stored materials")
	if item.get("carried_in"):
		parts.append(f"{item['carried_in']:,.2f} left uncertified on earlier applications")
	if item.get("not_certified"):
		parts.append(f"{item['not_certified']:,.2f} not certified, carried to the next application")
	return parts[0] if len(parts) == 1 else f"{parts[0]}: " + "; ".join(parts[1:])
