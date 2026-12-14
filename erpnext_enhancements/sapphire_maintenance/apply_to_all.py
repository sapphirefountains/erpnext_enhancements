# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Apply to all fountains (v1.917.0): one water feature's work done, copied to the others.

The operations manager, 2026-12-14: on a site visit each water feature has its own checklist,
and a technician ticked every line on every fountain, which takes a long time at a site with
thirteen of them. Now they fill in one feature and copy **the work done** to the visit's other
features in one step, from the Visit Wizard or the visit's form. The endpoints are
``api/maintenance_visit.preview_apply_to_all`` and ``apply_to_all``; this module holds the rules
and imports nothing from frappe, so the rules run without a bench.

**What is copied, and only this.** Copying must never invent something nobody checked:

* A cleaning task marked **done**. Not N/A: N/A says this fountain did not need the task, which
  is a call made at each fountain, and not a task left undone with a reason either.
* An inspection answer that says the line **passed**: :data:`PASS_ANSWERS`, and only when the
  other fountain's line offers that same answer. Fail, Replace and Other are findings about one
  fountain. Yes and No are not copied at all, because what they mean depends on the question:
  "Was ORP and pH in spec on arrival?" is a reading, and "Chemicals used?" differs by fountain.

**Never copied:** readings and every other number (chemicals and their amounts), notes and
details, photos, follow-ups, signatures, and the visit's own fields. Those stay blank on each
fountain, so the dialog lists the *required* lines that will still be blank after the copy.
The visit can still be sent for review with them blank; it cannot be approved until they are
filled (the record's ``_validate_mandatory_rows``, which runs in ``before_submit``).

**Never overwritten.** A line on another fountain is filled only when nothing was entered on it:
no answer, no note, no photo (:func:`entered`). Anything there is left as it was and counted, so
the technician is told "N items filled, M left as they were".

**A blank line that cannot take the answer is said, not skipped.** When the other fountain's line
does not offer the source's answer (the source says "Good", the line offers only Pass, Fail,
Replace and Other), it stays blank and is counted and named as not filled, so the dialog, the
result and the note all add up.

**Which line is "the same line".** Same table, same section, same wording (``task`` or
``question``), and the same position among lines that share all three. Each feature of a Per
Site Visit can have its own form, so a line only one form has is simply not matched.

**Untagged rows** (a form ticked Once per Site Visit, the wizard's *Whole site* tab) belong to no
fountain: they are never copied from or to.
"""

import html
import re

from erpnext_enhancements.sapphire_maintenance.task_rules import DONE, task_answered, task_state

#: The two tables whose answers are work done. Readings and consumables are measured amounts.
COPIED_TABLES = ("cleaning_tasks", "maintenance_results")
#: Tables whose rows carry the feature they belong to, in the order the wizard reads them for
#: its tabs (``build_features``), so features come out in the order of the tab strip.
FEATURE_TABLES = ("chemistry_readings", "consumables", "maintenance_results", "cleaning_tasks")
#: Inspection answers that say the line passed. Compared without case or surrounding spaces.
#: Read from the forms on prod on 2026-12-14: Pass (Pass/Fail/Replace/N/A and the default list),
#: Good (two condition lists), Nothing outstanding (winterization sign-off). OK is the plain
#: synonym a future form may use.
PASS_ANSWERS = ("Pass", "Good", "OK", "Nothing outstanding")
#: The wizard's choices for an inspection line with no options of its own (``result_card``).
DEFAULT_CHOICES = ("Pass", "Fail", "Replace", "Other")
#: The trail starts with this, and the Visit Review history finds it by it (review_history.py).
TRAIL_PREFIX = "Applied to all fountains:"
_TAG = re.compile(r"<[^>]*>")

_LABEL_FIELD = {
	"cleaning_tasks": "task",
	"maintenance_results": "question",
	"chemistry_readings": "reading",
}


def _text(value):
	return str(value or "").strip()


def _number(value):
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def is_trail(content):
	"""Whether a Comment's content reads as the trail, as the Visit Review history reads it.

	The same test as ``review_history.timeline``: tags removed, entities decoded, then the prefix
	(``review_history.plain``). ``apply_to_all_note.guard_comment`` uses this one, so it guards
	exactly the notes the history shows.
	"""
	return html.unescape(_TAG.sub("", str(content or ""))).strip().startswith(TRAIL_PREFIX)


def label(table, row):
	"""The words of a line, as the technician reads them."""
	return _text(row.get(_LABEL_FIELD.get(table, "")))


def line_key(table, row):
	"""What makes two lines on two fountains the same line (see the module docstring)."""
	return (_text(row.get("section")), _text(row.get("section_title")), label(table, row))


def features(doc):
	"""The water features a site visit's rows are tagged with, in tab order.

	Empty when there is nothing to copy between: a visit for one feature (``serial_no`` on the
	visit itself), or rows tagged with fewer than two features.
	"""
	if doc.get("serial_no"):
		return []
	seen = []
	for table in FEATURE_TABLES:
		for row in doc.get(table) or []:
			serial = _text(row.get("serial_no"))
			if serial and serial not in seen:
				seen.append(serial)
	return seen if len(seen) > 1 else []


def choices(row):
	"""The answers an inspection line offers: its own options, else the standard four."""
	options = [_text(option) for option in (row.get("options") or "").split("\n")]
	return [option for option in options if option] or list(DEFAULT_CHOICES)


def is_pass(answer):
	wanted = _text(answer).casefold()
	return bool(wanted) and any(wanted == candidate.casefold() for candidate in PASS_ANSWERS)


def copy_of(table, row):
	"""What a source line gives the same line on another fountain, as field values; or None."""
	if table == "cleaning_tasks":
		return {"is_done": 1, "not_applicable": 0} if task_state(row) == DONE else None
	if table == "maintenance_results":
		selection = _text(row.get("selection"))
		return {"selection": selection} if is_pass(selection) else None
	return None


def entered(table, row):
	"""Anything entered on a line: an answer, a note, a detail or a photo.

	Wider than "answered" (``compute_completion_percent``) on purpose: a photo with no answer
	yet is the technician in the middle of that line, and is not ours to finish.
	"""
	if _text(row.get("photo")):
		return True
	if table == "cleaning_tasks":
		# Done, N/A, or a note (the reason it was not done).
		return task_answered(row)
	if table == "maintenance_results":
		return any(_text(row.get(field)) for field in ("selection", "answer", "other_details"))
	return True


def fitted(table, row, changes):
	"""``changes`` as the target line takes them, or None when it cannot.

	An inspection answer goes only onto a line that offers it, spelled as that line spells it.
	"""
	if table != "maintenance_results":
		return dict(changes)
	wanted = changes["selection"].casefold()
	for option in choices(row):
		if option.casefold() == wanted:
			return {"selection": option}
	return None


def unanswered_required(doc, serial, skip=()):
	"""The required lines of one feature still blank: the visit cannot be approved until they are filled.

	The record's own rule (``_validate_mandatory_rows``): an inspection line needs an answer or
	a note, a reading a value, a task done, N/A or a note. ``skip`` holds ``id()`` of rows about
	to be filled.
	"""
	missing = []
	for table in ("chemistry_readings", "cleaning_tasks", "maintenance_results"):
		for row in doc.get(table) or []:
			if _text(row.get("serial_no")) != serial or not row.get("is_mandatory") or id(row) in skip:
				continue
			if table == "chemistry_readings":
				answered = bool(_number(row.get("reading_value")))
			elif table == "cleaning_tasks":
				answered = task_answered(row)
			else:
				answered = bool(_text(row.get("selection")) or _text(row.get("answer")))
			if not answered:
				missing.append(label(table, row))
	return missing


def plan(doc, source, targets=None):
	"""What copying ``source``'s work to ``targets`` does, line by line. Changes nothing.

	``targets`` defaults to every other feature; one that is not a feature of this visit, or is
	the source, is left out. Returns::

		{
			"source": serial,
			"copyable": lines on the source with something to copy,
			"not_copied": [labels of source lines answered but not copied (N/A, Fail, Yes ...)],
			"targets": [{
				"serial": serial,
				"fill": [(table, row, changes)],
				"kept": [(table, row)],        # the same line, already entered there
				"unmatched": [(table, row, changes)],  # blank, but offers no such answer
				"still_needed": [labels],      # required lines still blank after the copy
			}],
		}
	"""
	all_features = features(doc)
	if source not in all_features:
		raise ValueError(f"{source!r} is not a water feature of this visit")
	wanted = all_features if targets is None else [_text(target) for target in targets]
	chosen = [serial for serial in all_features if serial != source and serial in wanted]

	given = {}
	not_copied = []
	for table in COPIED_TABLES:
		for row in doc.get(table) or []:
			if _text(row.get("serial_no")) != source:
				continue
			changes = copy_of(table, row)
			given.setdefault((table, line_key(table, row)), []).append(changes)
			if changes is None and entered(table, row):
				not_copied.append(label(table, row))

	out = []
	for serial in chosen:
		seen = {}
		fill, kept, unmatched = [], [], []
		for table in COPIED_TABLES:
			for row in doc.get(table) or []:
				if _text(row.get("serial_no")) != serial:
					continue
				key = (table, line_key(table, row))
				position = seen.get(key, 0)
				seen[key] = position + 1
				offered = given.get(key) or []
				changes = offered[position] if position < len(offered) else None
				if not changes:
					continue
				if entered(table, row):
					kept.append((table, row))
					continue
				fitting = fitted(table, row, changes)
				if fitting:
					fill.append((table, row, fitting))
				else:
					unmatched.append((table, row, changes))
		filling = {id(row) for _table, row, _changes in fill}
		out.append(
			{
				"serial": serial,
				"fill": fill,
				"kept": kept,
				"unmatched": unmatched,
				"still_needed": unanswered_required(doc, serial, skip=filling),
			}
		)
	return {
		"source": source,
		"copyable": sum(1 for answers in given.values() for changes in answers if changes),
		"not_copied": not_copied,
		"targets": out,
	}


def feature_labels(serials, names):
	"""``{serial: label}``: the Serial No's item name, made unique by the serial where two share one.

	Three fountains all called "Tiered Fountain" would otherwise read as one name three times in
	a dialog that asks which of them to fill.
	"""
	names = names or {}
	base = {serial: _text(names.get(serial)) or serial for serial in serials}
	counts = {}
	for value in base.values():
		counts[value] = counts.get(value, 0) + 1
	return {
		serial: (f"{value} ({serial})" if counts[value] > 1 and value != serial else value)
		for serial, value in base.items()
	}


def unmatched_line(table, row, changes):
	"""A line left blank because it offers no such answer, as the dialog and the note name it."""
	return f"{label(table, row)} (no {changes['selection']})"


def describe(result, labels):
	"""The plan as the dialog shows it: counts and words, no rows."""
	targets = [
		{
			"serial": target["serial"],
			"label": labels.get(target["serial"]) or target["serial"],
			"fill": len(target["fill"]),
			"kept": len(target["kept"]),
			"unmatched": [unmatched_line(*line) for line in target.get("unmatched") or []],
			"still_needed": target["still_needed"],
		}
		for target in result["targets"]
	]
	return {
		"source": result["source"],
		"source_label": labels.get(result["source"]) or result["source"],
		"copyable": result["copyable"],
		"not_copied": result["not_copied"],
		"targets": targets,
		"filled": sum(target["fill"] for target in targets),
		"kept": sum(target["kept"] for target in targets),
		"unmatched": sum(len(target["unmatched"]) for target in targets),
	}


def _line(table, row, changes):
	words = label(table, row)
	if table == "maintenance_results":
		return f"{words}: {changes['selection']}"
	return f"{words}: done"


def trail(result, labels):
	"""The note left on the visit: which feature to which, and every line filled.

	HTML, every value escaped. It starts with :data:`TRAIL_PREFIX`. Who did it and when are the
	note's own author and time. Lines left as they were are counted, not listed: they hold what
	was entered by hand. When every fountain got the same lines, they are listed once.
	"""

	def name(serial):
		return html.escape(labels.get(serial) or serial)

	targets = result["targets"]
	parts = [
		html.escape(TRAIL_PREFIX)
		+ " "
		+ html.escape("the work done on ")
		+ f"<b>{name(result['source'])}</b>"
		+ html.escape(" was copied to ")
		+ ", ".join(f"<b>{name(target['serial'])}</b>" for target in targets)
		+ "."
	]
	counts = []
	for target in targets:
		words = f"{len(target['fill'])} filled, {len(target['kept'])} left as they were"
		if target.get("unmatched"):
			words += f", {len(target['unmatched'])} not filled (no matching answer)"
		counts.append(f"{name(target['serial'])}: " + html.escape(words))
	parts.append("; ".join(counts) + ".")
	lists = [[_line(table, row, changes) for table, row, changes in target["fill"]] for target in targets]
	filled = [lines for lines in lists if lines]
	if filled and all(lines == filled[0] for lines in filled) and len(filled) == len(targets):
		parts.append(html.escape("Filled on each: " + "; ".join(filled[0]) + "."))
	else:
		for target, lines in zip(targets, lists, strict=True):
			if lines:
				parts.append(
					f"{html.escape('Filled on ')}{name(target['serial'])}: "
					+ html.escape("; ".join(lines) + ".")
				)
	for target in targets:
		if target.get("unmatched"):
			parts.append(
				f"{html.escape('Not filled on ')}{name(target['serial'])}"
				+ html.escape(
					", its line has no such answer: "
					+ "; ".join(unmatched_line(*line) for line in target["unmatched"])
					+ "."
				)
			)
	parts.append(
		html.escape("Not copied: readings, chemicals and amounts, notes, photos, follow-ups and signatures.")
	)
	# A line break a person sees on the timeline, and a space once the tags are stripped
	# (review_history.plain).
	return "<br>\n".join(parts)
