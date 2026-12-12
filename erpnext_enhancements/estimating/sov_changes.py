# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Change orders against a schedule of values, as arithmetic. No frappe.

The operations manager, 2026-12-11: "make change orders simple and a change order could be used to remove
scoped items too". One change order picks lines of the project's locked schedule of values and, for each:

* **Add** a new scope line (its amount is the new line's value);
* **Change** a line's value up or down (the amount is the signed change, the figure the customer signs);
* **Remove** a line (the amount is minus what the line is worth now).

The change order's cost impact is the sum of its lines, so a change order that only removes scope is a
deduction and one that adds and removes is whatever the two net to.

**What the schedule keeps.** Approval never deletes a row. A changed line keeps its row and its key, and its
value becomes what it was signed at plus every approved change to it; a removed line stays at zero, flagged,
so the continuation sheet of every earlier application still adds up and a later one shows what was taken
off. An added line becomes its own change-order row. Every approved change is also a dated entry in the
schedule's change history (:func:`ledger`), and a pay application reads a line's value as it stood at the end
of its period (:func:`as_of`), so a change approved after a period never reaches that period's certificate.

**The floor: refused, never clipped.** A change may not leave a line below what has already been billed on
it: its billed to date, column G of the latest certified application, which counts the retainage held on it
and any stored material. Taking a line down to exactly that is allowed, and finishes the line. Anything lower
is refused with a plain message that says what was billed and how far the line can go. The refusal is
deliberate rather than a reduction clipped to the floor: a change order is the figure the customer signs,
and a figure that quietly becomes another one is the argument a change order exists to prevent. Removing a
line that has anything billed is refused the same way, and the message names the change that takes off what
was not billed.

**Past nothing, and canceling under a later change.** A change may not take a line past zero either (a
deduction bigger than the line is a removal and more), and a removed line stays at exactly zero. Those
rules hold for every line whose value moves, however it moves (:func:`standing_refusals`): canceling an
older change order while a later one still changes the same line would otherwise leave that line below
what was billed, below zero, or "removed" at something, so it is refused and the message names the later
change order to cancel first.

**The G702 summary** splits additions from deductions by each change order's net, approved in previous
months and this month, as the industry's form does (:func:`g702_split`). "This month" means not on the
previous application, the rule the pay application already used for change-order rows.

Money is in integer cents throughout (``pay_app_math.cents``), so nothing drifts.
"""

from erpnext_enhancements.estimating import pay_app_math as pm

ADD, CHANGE, REMOVE = "Add", "Change", "Remove"
ACTIONS = (ADD, CHANGE, REMOVE)


# ---------------------------------------------------------------------------------- helpers


def _get(obj, field, default=None):
	if obj is None:
		return default
	if isinstance(obj, dict):
		value = obj.get(field, default)
	else:
		value = getattr(obj, field, default)
	return default if value is None else value


def money(value_cents):
	"""``$1,234.56`` or ``-$1,234.56`` from whole cents."""
	value_cents = int(value_cents or 0)
	sign = "-" if value_cents < 0 else ""
	return f"{sign}${abs(value_cents) / 100:,.2f}"


def signed(value_cents):
	"""``+$500.00`` / ``-$2,000.00``: a change, always with its sign."""
	return ("+" if int(value_cents or 0) > 0 else "") + money(value_cents)


def iso(value):
	"""A date as ``YYYY-MM-DD`` text, or "" (dates compare as text in this module)."""
	return str(value)[:10] if value else ""


def line_name(item_no, description):
	return f"{item_no or ''} {description or ''}".strip() or "a line"


def _within(billed, value):
	"""Whether ``billed`` sits between 0 and ``value`` (either sign): the line is not billed past its value."""
	low, high = sorted((0, value))
	return low <= billed <= high


# ------------------------------------------------------------------------- one change order


def crosses_zero(start, new):
	"""Whether ``new`` has passed zero from the side ``start`` is on (cents): a line taken past nothing. A line
	at zero counts as positive, so it can be added back but not taken below."""
	return (start >= 0 and new < 0) or (start < 0 and new > 0)


def floor_problem(name, action, current, new, billed):
	"""Why a change leaves a line below what has been billed on it, or past nothing, or None. In cents."""
	if crosses_zero(current, new) and not current:
		return f"{name} is worth nothing, so a change order can add to it but not take anything off."
	if crosses_zero(current, new):
		return (
			f"{name} is worth {money(current)}. A change order can take it to nothing but not past it, so the "
			f"most this line can change by is {signed(-current)}"
			+ (": to take all of it off, remove it." if current > 0 else ".")
		)
	if _within(billed, new):
		return None
	if action == REMOVE:
		return (
			f"{name} has {money(billed)} billed to date, retainage included, so it cannot be removed. "
			f"Change it by {signed(billed - current)} to {money(billed)} instead: that takes off the "
			f"{money(current - billed)} not billed yet."
		)
	return (
		f"{name} has {money(billed)} billed to date, retainage included. A change order can take it to "
		f"{money(billed)} but not past it, so the most this line can change by is {signed(billed - current)}."
	)


def prepare_lines(lines, rows, mint):
	"""Check a change order's lines against the schedule's rows and fill in what each one is worth.

	``lines``: the change order's rows (dicts or rows), each with ``action``, ``item_no`` or ``line_key``,
	``description`` and ``amount`` (the signed change; for a removal it is computed). ``rows``: the
	schedule's rows, each with ``line_key``, ``item_no``, ``description``, ``scheduled_value``,
	``billed_to_date`` and ``by_others`` (a line by others is worth nothing and cannot be changed: work
	taken back from others is a new line). ``mint()`` returns a new line key, for an added line that has none yet.

	Returns ``(prepared, problems)``. ``prepared`` has one dict per line, in order: ``action``, ``line_key``,
	``item_no``, ``description``, ``current_value``, ``billed_to_date``, ``amount`` and ``new_value``, in
	dollars. ``problems`` lists every reason the lines cannot stand, all at once, in line order.
	"""
	by_key = {_get(r, "line_key"): r for r in rows or [] if _get(r, "line_key")}
	by_item = {}
	for r in rows or []:
		item = (_get(r, "item_no", "") or "").strip()
		if item:
			by_item.setdefault(item.lower(), r)
	prepared, problems, seen = [], [], {}
	for i, line in enumerate(lines or [], start=1):
		action = (_get(line, "action", "") or "").strip().title()
		where = f"Line {i}"
		amount = pm.cents(_get(line, "amount", 0))
		out = {
			"action": action,
			"line_key": _get(line, "line_key", "") or "",
			"item_no": (_get(line, "item_no", "") or "").strip(),
			"description": (_get(line, "description", "") or "").strip(),
			"current_value": 0.0,
			"billed_to_date": 0.0,
			"amount": pm.dollars(amount),
			"new_value": pm.dollars(amount),
		}
		prepared.append(out)
		if action not in ACTIONS:
			problems.append(f"{where}: pick Add, Change or Remove.")
			continue
		if action == ADD:
			if out["line_key"] in by_key:
				out["line_key"] = ""
			if not out["line_key"]:
				out["line_key"] = mint()
			if not out["description"]:
				problems.append(f"{where}: say what the new line is.")
			if not amount:
				problems.append(f"{where}: give the new line's amount.")
			out["item_no"] = ""
			continue
		row = by_key.get(out["line_key"]) if out["line_key"] else None
		if row is None and out["item_no"]:
			row = by_item.get(out["item_no"].lower())
		if row is None:
			what = f"line {out['item_no']}" if out["item_no"] else "a line"
			problems.append(f"{where}: there is no {what} on the schedule of values. Pick one of its lines.")
			continue
		key = _get(row, "line_key")
		out["line_key"] = key
		out["item_no"] = (_get(row, "item_no", "") or "").strip()
		out["description"] = (_get(row, "description", "") or "").strip()
		name = line_name(out["item_no"], out["description"])
		if key in seen:
			problems.append(f"{where}: {name} is already on line {seen[key]}. Change each line once.")
			continue
		seen[key] = i
		if _get(row, "by_others"):
			problems.append(f"{where}: {name} is work by others, worth nothing on the schedule. Add a new line instead.")
			continue
		current = pm.cents(_get(row, "scheduled_value", 0))
		billed = pm.cents(_get(row, "billed_to_date", 0))
		if action == REMOVE:
			amount = -current
			if not current:
				problems.append(f"{where}: {name} is already at nothing, so there is nothing to remove.")
		elif not amount:
			problems.append(f"{where}: give the change for {name}, up or down.")
		new = current + amount
		out.update(
			{
				"current_value": pm.dollars(current),
				"billed_to_date": pm.dollars(billed),
				"amount": pm.dollars(amount),
				"new_value": pm.dollars(new),
			}
		)
		why = floor_problem(name, action, current, new, billed)
		if why:
			problems.append(f"{where}: {why}")
	return prepared, problems


def split(lines):
	"""``{"additions", "deductions", "net"}`` in cents over a change order's lines, deductions signed (<= 0)."""
	additions = deductions = 0
	for line in lines or []:
		amount = pm.cents(_get(line, "amount", 0))
		if amount > 0:
			additions += amount
		else:
			deductions += amount
	return {"additions": additions, "deductions": deductions, "net": additions + deductions}


def describe(line):
	"""One plain sentence for a line, for the change order's scope addendum."""
	action = _get(line, "action", "")
	amount = pm.cents(_get(line, "amount", 0))
	name = line_name(_get(line, "item_no", ""), _get(line, "description", ""))
	if action == ADD:
		return f"Add: {name}, {money(amount)}"
	if action == REMOVE:
		return f"Remove: {name}, {money(-amount)}"
	current = pm.cents(_get(line, "current_value", 0))
	return f"Change: {name}, {money(current)} to {money(current + amount)} ({signed(amount)})"


def change_from_new_value(current, new_value):
	"""The signed change, in dollars, that takes a line from ``current`` to ``new_value`` (both dollars)."""
	return pm.dollars(pm.cents(new_value) - pm.cents(current))


# ----------------------------------------------------------------------------- the schedule


def add_item_numbers(changes):
	"""Item numbers for the rows a change order adds: ``CO-03`` for its only new line, else ``CO-03.1``,
	``CO-03.2`` in the order of its lines. Fills ``item_no`` on each Add entry, in place."""
	adds = {}
	for entry in changes:
		if entry.get("action") == ADD:
			adds.setdefault(entry.get("change_order"), []).append(entry)
	for entries in adds.values():
		for k, entry in enumerate(sorted(entries, key=lambda e: int(e.get("idx") or 0)), start=1):
			number = int(entry.get("co_number") or 0)
			stem = f"CO-{number:02d}" if number else str(entry.get("change_order") or "CO")
			entry["item_no"] = stem if len(entries) == 1 else f"{stem}.{k}"
	return changes


def lump_item_no(co_number, change_order, taken):
	"""The item number of a lump-sum change order's row: ``CO-03``, or the change order's own name when it has
	no number or ``CO-03`` is already a line's number (typed by hand, say). ``taken``: the item numbers on the
	schedule, any case."""
	used = {(t or "").strip().lower() for t in taken or ()}
	number = int(co_number or 0)
	stem = f"CO-{number:02d}" if number else ""
	return stem if stem and stem.lower() not in used else str(change_order or "")


def ledger(changes):
	"""The schedule's change history: every approved change, oldest first (approval date, then change-order
	number, then line). Each entry: ``change_order``, ``co_number``, ``approved_on`` (text), ``action``,
	``line_key``, ``item_no``, ``description``, ``amount`` (dollars), ``idx``."""
	out = []
	for entry in changes or []:
		out.append(
			{
				"change_order": entry.get("change_order"),
				"co_number": int(entry.get("co_number") or 0),
				"approved_on": iso(entry.get("approved_on")),
				"action": entry.get("action"),
				"line_key": entry.get("line_key"),
				"item_no": entry.get("item_no") or "",
				"description": entry.get("description") or "",
				"amount": pm.dollars(pm.cents(entry.get("amount"))),
				"idx": int(entry.get("idx") or 0),
			}
		)
	out.sort(key=lambda e: (e["approved_on"], e["co_number"], str(e["change_order"] or ""), e["idx"]))
	return out


def apply(rows, entries, originals):
	"""What every row of a schedule is worth once the approved changes are applied.

	``rows``: the schedule's rows (``line_key``, ``change_order``). ``entries``: :func:`ledger` entries, a
	lump-sum change order's row included as one Add entry for its whole price. ``originals``: per base row's
	key, its value as signed, in cents.

	Returns ``{"values": {key: {...}}, "new_rows": [...], "orphans": [...]}``. Each value is
	``scheduled_value`` and ``co_adjustment`` (the part of it change orders made) in dollars, ``removed``
	(1 when the last change to it removed it and it is at nothing) and ``changed_by`` (the change orders that
	touched it, in order). ``new_rows`` are the rows an Add entry needs that the schedule lacks yet;
	``orphans`` are entries naming a row that is neither on the schedule nor added.
	"""
	keys = [_get(r, "line_key") for r in rows or [] if _get(r, "line_key")]
	is_change_row = {_get(r, "line_key"): bool(_get(r, "change_order")) for r in rows or []}
	known = set(keys)
	new_rows = []
	for entry in entries or []:
		if entry.get("action") == ADD and entry.get("line_key") not in known:
			known.add(entry["line_key"])
			is_change_row[entry["line_key"]] = True
			new_rows.append(
				{
					"line_key": entry["line_key"],
					"item_no": entry.get("item_no") or "",
					"description": entry.get("description") or "",
					"change_order": entry.get("change_order"),
					"approved_on": entry.get("approved_on") or None,
				}
			)
	by_key = {}
	orphans = []
	for entry in entries or []:
		key = entry.get("line_key")
		if key not in known:
			orphans.append(entry)
			continue
		by_key.setdefault(key, []).append(entry)
	values = {}
	for key in keys + [r["line_key"] for r in new_rows]:
		mine = by_key.get(key, [])
		adjustment = sum(pm.cents(e.get("amount")) for e in mine)
		if is_change_row.get(key):
			value = adjustment
		else:
			value = int(originals.get(key, 0)) + adjustment
		names = []
		for e in mine:
			if e.get("change_order") not in names:
				names.append(e.get("change_order"))
		values[key] = {
			"scheduled_value": pm.dollars(value),
			"co_adjustment": pm.dollars(value if is_change_row.get(key) else adjustment),
			"removed": 1 if (mine and mine[-1].get("action") == REMOVE and value == 0) else 0,
			"changed_by": ", ".join(str(n) for n in names if n),
		}
	for row in new_rows:
		row.update(values[row["line_key"]])
	return {"values": values, "new_rows": new_rows, "orphans": orphans}


def floor_refusals(rows, values, keys):
	"""Rows whose new value is past what has been billed on them, for the change orders just applied.

	``rows``: the schedule's rows (``line_key``, ``item_no``, ``description``, ``billed_to_date``,
	``scheduled_value`` as it stood before). ``values``: :func:`apply`'s values. ``keys``: the rows the
	new change orders touched. Returns one message per row."""
	out = []
	for row in rows or []:
		key = _get(row, "line_key")
		if key not in keys or key not in values:
			continue
		billed = pm.cents(_get(row, "billed_to_date", 0))
		new = pm.cents(values[key]["scheduled_value"])
		current = pm.cents(_get(row, "scheduled_value", 0))
		action = REMOVE if values[key]["removed"] else CHANGE
		why = floor_problem(line_name(_get(row, "item_no"), _get(row, "description")), action, current, new, billed)
		if why:
			out.append(why)
	return out


def standing_refusals(rows, entries, values, originals, prior, touched=(), canceled=None):
	"""Every row whose value moved on this save, held to the rules each change order was held to when it was
	made: not below what has been billed on it (retainage included), not past nothing, and a removed row at
	exactly nothing. :func:`floor_refusals` checks the change orders a save applies for the first time; this
	catches the rest, above all a change order canceled while a later one still changes the same line.

	``rows``: the schedule's rows (``line_key``, ``item_no``, ``description``, ``billed_to_date``,
	``change_order``). ``entries``: the :func:`ledger` entries in force now. ``values``: :func:`apply`'s
	values. ``originals``: per base row's key, its value as signed, in cents. ``prior``: per key, its value
	as stored before this save, in cents (a row new on this save is skipped). ``touched``: keys the stored
	change history named, so a row whose only change order was canceled is still checked. ``canceled``:
	``{change_order: approval date}`` for change orders applied before and not now.

	Returns one message per row. With ``canceled``, each says which change orders still on the line came
	after and are to be canceled first.
	"""
	canceled = canceled or {}
	by_key = {}
	for entry in entries or []:
		by_key.setdefault(entry.get("line_key"), []).append(entry)
	first = min(((iso(v), str(k)) for k, v in canceled.items()), default=None)
	out = []
	for row in rows or []:
		key = _get(row, "line_key")
		if not key or key not in values or key not in prior:
			continue
		mine = by_key.get(key, [])
		if not mine and key not in touched:
			continue  # edited by hand on a draft schedule: no change order is involved
		new = pm.cents(values[key]["scheduled_value"])
		if new == int(prior[key]):
			continue
		start = 0 if _get(row, "change_order") else int(originals.get(key, 0))
		billed = pm.cents(_get(row, "billed_to_date", 0))
		left = None
		running = start
		for entry in mine:
			running += pm.cents(entry.get("amount"))
			if entry.get("action") == REMOVE and running != 0:
				left = f"at {money(running)} although {entry.get('change_order')} removed it"
				break
		reference = start or (pm.cents(mine[0].get("amount")) if mine else 0)
		if left is None and crosses_zero(reference, new):
			left = f"at {money(new)}, past nothing"
		if left is None and not _within(billed, new):
			left = f"at {money(new)}, below the {money(billed)} billed on it, retainage included"
		if left is None:
			continue
		name = line_name(_get(row, "item_no"), _get(row, "description"))
		if not canceled:
			out.append(f"This would leave {name} {left}.")
			continue
		later = []
		for entry in mine:
			co = entry.get("change_order")
			if co and co not in later and (first is None or (iso(entry.get("approved_on")), str(co)) > first):
				later.append(co)
		if not later:
			later = list(dict.fromkeys(e.get("change_order") for e in mine if e.get("change_order")))
		gone = ", ".join(sorted(str(c) for c in canceled))
		if later:
			after = ", ".join(later)
			out.append(
				f"Canceling {gone} would leave {name} {left}. {after} changed this line after it: cancel "
				f"{after} first."
			)
		else:
			out.append(f"Canceling {gone} would leave {name} {left}.")
	return out


def as_of(row, entries, end):
	"""A row's ``(value, co_adjustment, removed)`` in cents at the end of a period (``end``, a date or text;
	empty means now). ``row`` carries its stored ``scheduled_value``, ``co_adjustment`` and ``change_order``;
	``entries`` are the :func:`ledger` entries for this row's key. A change approved after ``end`` is taken
	back off."""
	end = iso(end)
	now_value = pm.cents(_get(row, "scheduled_value", 0))
	now_adjustment = pm.cents(_get(row, "co_adjustment", 0))
	later = [e for e in entries or [] if end and iso(e.get("approved_on")) > end]
	taken_back = sum(pm.cents(e.get("amount")) for e in later)
	if _get(row, "change_order"):
		value = now_value - taken_back
		adjustment = value
	else:
		adjustment = now_adjustment - taken_back
		value = now_value - taken_back
	kept = [e for e in entries or [] if e not in later]
	removed = 1 if (kept and kept[-1].get("action") == REMOVE and value == 0) else 0
	return value, adjustment, removed


def entries_from_rows(rows):
	"""The schedule's stored change history (``Schedule of Values Change`` rows) as :func:`ledger` entries."""
	return ledger(
		[
			{
				"change_order": _get(r, "change_order"),
				"approved_on": _get(r, "approved_on"),
				"action": _get(r, "action"),
				"line_key": _get(r, "line_key"),
				"item_no": _get(r, "item_no", ""),
				"description": _get(r, "description", ""),
				"amount": _get(r, "amount", 0),
				"idx": _get(r, "idx", 0),
			}
			for r in rows or []
		]
	)


def counted(value):
	"""The change orders a pay application stored as counted (``change_orders_on``, a JSON list), or []."""
	import json

	try:
		names = json.loads(value or "[]")
	except (TypeError, ValueError):
		return []
	return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def effective_entries(rows, entries):
	"""The schedule's entries plus one for every change-order row the history lacks (a row added before the
	history existed): an Add for whatever of the row's value no entry explains, dated by the row."""
	have = {}
	for entry in entries or []:
		have.setdefault(entry.get("line_key"), []).append(entry)
	out = list(entries or [])
	for row in rows or []:
		key = _get(row, "line_key")
		if not _get(row, "change_order") or any(e.get("action") == ADD for e in have.get(key, [])):
			continue
		rest = pm.cents(_get(row, "scheduled_value", 0)) - sum(pm.cents(e.get("amount")) for e in have.get(key, []))
		out.append(
			{
				"change_order": _get(row, "change_order"),
				"approved_on": iso(_get(row, "approved_on")),
				"action": ADD,
				"line_key": key,
				"item_no": _get(row, "item_no", ""),
				"description": _get(row, "description", ""),
				"amount": pm.dollars(rest),
				"idx": 0,
			}
		)
	return ledger(out)


def nets_in_effect(entries, end, skip=()):
	"""``{change_order: net cents}`` over the entries approved by ``end`` (all when ``end`` is empty),
	leaving out the change orders in ``skip``."""
	end = iso(end)
	out = {}
	for entry in entries or []:
		name = entry.get("change_order")
		if not name or name in skip:
			continue
		if end and iso(entry.get("approved_on")) > end:
			continue
		out[name] = out.get(name, 0) + pm.cents(entry.get("amount"))
	return out


def g702_split(nets_now, before):
	"""The G702 change-order summary in cents: additions and deductions approved in previous months and this
	month, by each change order's net. ``nets_now``: :func:`nets_in_effect` for this application.
	``before``: the change orders the previous application already carried. Deductions are signed (<= 0).
	A change order whose lines net to nothing is neither."""
	out = {"previous_additions": 0, "previous_deductions": 0, "this_additions": 0, "this_deductions": 0}
	for name, net in (nets_now or {}).items():
		when = "previous" if name in (before or ()) else "this"
		if net > 0:
			out[f"{when}_additions"] += net
		elif net < 0:
			out[f"{when}_deductions"] += net
	out["previous_net"] = out["previous_additions"] + out["previous_deductions"]
	out["this_net"] = out["this_additions"] + out["this_deductions"]
	out["additions"] = out["previous_additions"] + out["this_additions"]
	out["deductions"] = out["previous_deductions"] + out["this_deductions"]
	out["net"] = out["previous_net"] + out["this_net"]
	return out
