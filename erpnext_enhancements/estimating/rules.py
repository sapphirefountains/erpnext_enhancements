# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The Estimate's decisions that are not arithmetic: cost codes, phases, and what the quotation says.

Imports no frappe, so ``tests/test_estimating_rules.py`` runs it in the bench-free CI tier. The
controller (``doctype/estimate/estimate.py``) and the quotation builder (``api/estimating.py``) call
it; :mod:`estimate_math` does the money.

Things this is careful about:

* **A cost code is checked against the catalog, not a pattern.** ``quality/cost_codes.py`` is the one
  authority (WI-077): ``01 5433`` has a perfectly legal shape and is not a section. Whitespace runs and
  non-breaking spaces are collapsed here, in Python, because under MariaDB's PAD SPACE collation a
  trailing-space check in SQL is always false.
* **Fee and contingency codes are refused on a line.** ``FEE`` and ``01 2116`` are computed from the
  rates; keying them as a line would charge them twice.
* **Phases are the integers Task carries** (``Task.custom_phase_number`` is an Int), numbered by the
  Fountain Cost Codes activity list: 050 General Conditions to 990 Service & Maintenance
  (``cost_codes.ACTIVITY_CODES``). A design-build job's design stages are 110 to 140 inside 100 - the
  names match the Design Project template's four stages - and an event has no phases at all (phase 0).
  970 Rework is refused: it is job cost only.
* **The quotation shows one price per phase, never cost.** Concept flow step 4: "One price per phase,
  scope text per phase". A line with no phase (an event) is its own quotation line. Allowances are
  named under their phase with their amount, and "by others" lines become the exclusions list, so the
  customer reads what is not included.
"""

from __future__ import annotations

import re

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.quality import cost_codes

#: Default labels: the Fountain Cost Codes activity titles as the sheet writes them, with the design stages
#: inside 100 (``cost_codes.ACTIVITY_CODES``, choice C1 of docs/fountain-cost-codes.md). The number is the
#: key; an estimate can relabel a phase for its job (card 2). Until v1.901.0 these were eight labels on
#: 100-800 with other meanings (200 "Groundwork and prep", 800 "Maintenance"); an estimate made then keeps
#: its own labels, because each Estimate Phase stores one.
DEFAULT_PHASE_LABELS = dict(
	sorted(
		[(row["number"], row["title"]) for row in cost_codes.ACTIVITY_CODES] + list(cost_codes.DESIGN_STAGES)
	)
)

#: Activity numbers an estimate may not use: 970 Rework is job cost only (choice C10).
REFUSED_PHASES = tuple(row["number"] for row in cost_codes.ACTIVITY_CODES if not row["on_estimate"])

_SPACES = re.compile(r"\s+")


def _catalog():
	rows = {}
	for row in cost_codes.COST_CODES:
		rows[row["cost_code"]] = {
			"code": row["cost_code"],
			"title": row["code_title"],
			"cost_type": row["cost_type"],
			"budget_category": row["budget_category"],
			"computed": bool(row.get("is_overhead")),
		}
	for row in cost_codes.RESOURCE_CODES:
		rows[row["resource_code"]] = {
			"code": row["resource_code"],
			"title": row["title"],
			"cost_type": row["cost_type"],
			"budget_category": row["budget_category"],
			"computed": bool(row.get("is_overhead")),
		}
	return rows


CATALOG = _catalog()


def normalize_code(raw):
	"""Collapse whitespace (including U+00A0) and upper-case a resource code: `` lab-pm `` -> ``LAB-PM``."""
	text = _SPACES.sub(" ", str(raw or "").replace(" ", " ")).strip()
	return text.upper()


def code_problem(code):
	"""Why a cost code cannot go on a line, or None. Blank is allowed until acceptance."""
	if not code:
		return None
	row = CATALOG.get(code)
	if row is None:
		if code in cost_codes.OLD_TO_NEW:
			return f"{code} is an old code; it is {cost_codes.OLD_TO_NEW[code]} now."
		return f"{code} is not in the cost code catalog."
	if row["computed"]:
		return f"{code} ({row['title']}) is computed from the rates, never keyed as a line."
	return None


def code_options():
	"""Every code a line may carry, for the editor's picker, each with its home activity (None: any)."""
	return [
		{
			"code": r["code"],
			"title": r["title"],
			"cost_type": r["cost_type"],
			"activity": cost_codes.HOME_ACTIVITY.get(r["code"]),
		}
		for r in sorted(CATALOG.values(), key=lambda r: (r["code"][0].isalpha(), r["code"]))
		if not r["computed"]
	]


def code_activity_note(code, number):
	"""A soft note when a line's code usually belongs in another activity, or None (choice C5).

	Never a refusal: a code is not tied to one activity (final cleaning under 01 7400 belongs in 950 though
	its home is 050), and LAB-DIRECT has no home at all. A line with no phase gets no note, and a design
	stage counts as 100. The twin of ``editor.code_activity_note``."""
	home = cost_codes.HOME_ACTIVITY.get(code)
	top = em.top_phase(number)
	if not home or not top or top == home:
		return None
	title = (CATALOG.get(code) or {}).get("title") or ""
	return f"{code} {title} usually goes in {phase_title(home)}."


def phase_problem(number):
	"""Why an estimate may not use a phase number, or None. 970 Rework is job cost only (choice C10)."""
	number = em.phase_number(number)
	if number in REFUSED_PHASES:
		return f"{phase_title(number)} is job cost only and never goes on an estimate."
	return None


def cost_type_letter(cost_type):
	"""The activity list's suffix for a stored cost type: Labor -> L, Expense -> O (choice C8), else ""."""
	return cost_codes.COST_TYPE_LETTERS.get(cost_type or "", "")


def activity_cost_code(number, cost_type):
	"""A line's field code: ``500-L``. The phase alone when the type is blank, "" with no phase."""
	code = em.phase_code(number)
	letter = cost_type_letter(cost_type)
	return f"{code}-{letter}" if code and letter else code


def default_cost_type(code):
	row = CATALOG.get(code)
	return row["cost_type"] if row and row["cost_type"] in em.COST_TYPES else None


def phase_label(number, labels=None):
	number = em.phase_number(number)
	if labels and labels.get(number):
		return labels[number]
	return DEFAULT_PHASE_LABELS.get(number) or f"Phase {number}"


def phase_title(number, labels=None):
	"""A phase as a heading: its code and label, ``050 General Conditions / Project Management``."""
	return f"{em.phase_code(number)} {phase_label(number, labels)}"


def missing_phases(existing, line_numbers):
	"""The phase numbers lines use (and their parents) that the estimate has no row for, sorted."""
	have = {em.phase_number(n) for n in existing}
	need = set()
	for n in line_numbers:
		need.update(em.phase_chain(n))
	return sorted(need - have)


#: The value streams an estimate can tick, in the order they add phases (the owner's review, 2026-12-08:
#: a job ticks several, and never picks from a list of every combination). The check field, then the
#: name an Estimate Template's ``value_stream`` carries.
STREAMS = (
	("stream_design", "Design"),
	("stream_build", "Build"),
	("stream_custom_panel", "Custom Panel"),
	("stream_event", "Event"),
	("stream_rental", "Rental"),  # hidden on the form since v1.895.0; kept for an older estimate that has it
	("stream_product", "Product"),
)

#: The job kind an older estimate carried, as the streams it means (for the backfill patch).
JOB_KIND_STREAMS = {
	"Design-Build": ("Design", "Build"),
	"Build": ("Build",),
	"Design": ("Design",),
	"Event": ("Event",),
	"Rental": ("Rental",),
	"Custom Panel": ("Custom Panel",),
	"Product": ("Product",),
}


def ticked_streams(doc):
	"""The value streams ticked on an estimate (a mapping or a Document), in :data:`STREAMS` order."""
	get = doc.get if hasattr(doc, "get") else lambda f: getattr(doc, f, None)
	return [name for field, name in STREAMS if get(field)]


def job_kind_for(streams):
	"""The job kind the ticked streams make, or None when none is ticked (the stored kind stands).

	Kept because lists filter by it, the head band's stripe reads it, and the quotation adds sales tax
	only for a Product job: so Product is the kind only when nothing that improves real property is
	ticked with it. Design with Build is Design-Build; otherwise the first match below wins."""
	ticked = set(streams or ())
	if not ticked:
		return None
	if {"Design", "Build"} <= ticked:
		return "Design-Build"
	for name in ("Build", "Custom Panel", "Design", "Product", "Event", "Rental"):
		if name in ticked:
			return name
	return "Other"


def stream_phases(streams, templates):
	"""The phase rows the ticked streams add, each number once, in stream order then number.

	``templates`` are ``{"value_stream", "phases": [{"phase_number", "label", "scope_text"}]}``; the
	first stream to list a phase gives its label and scope (Design's 100 before Build's)."""
	by_stream = {}
	for tpl in templates or []:
		stream = tpl.get("value_stream")
		if stream and stream not in by_stream:
			by_stream[stream] = tpl
	out = {}
	for stream in streams or ():
		for row in (by_stream.get(stream) or {}).get("phases") or []:
			number = em.phase_number(row.get("phase_number"))
			if number and number not in out:
				out[number] = {
					"phase_number": number,
					"label": (row.get("label") or "").strip() or phase_label(number),
					"scope_text": row.get("scope_text") or "",
				}
	return [out[n] for n in sorted(out)]


#: How many suggestions a phase keeps; the editor shows the first few and searches them all.
SUGGESTIONS_PER_PHASE = 40


def line_suggestions(template_lines, used):
	"""Descriptions to suggest in each phase: ``{"120": [{"description", "cost_type", "cost_code",
	"code_title", "uom", "streams", "phases", "uses"}]}``.

	``template_lines`` are the enabled templates' lines with their ``value_stream`` and ``phase_label``
	(the template's label for the line's phase); ``used`` are rows of ``phase_number, phase_label,
	description, cost_type, cost_code, uom, n`` counted from estimates already made, ``phase_label``
	being that estimate's label for the phase. The same description in a phase is one suggestion
	whatever its case or spacing; it takes the cost type, code and unit used most for it, else the
	template's. Most used first, then A to Z. The point is one name for one thing across estimators
	(the owner's review, 2026-12-08). A suggestion whose code :func:`code_problem` refuses (an old or
	computed code) is left out.

	``phases`` are the labels the description was seen under, and ``code_title`` its code's catalog
	title: the editor offers a suggestion under a phase whose label matches one of them
	(:func:`label_score`), not under a phase that merely shares its number. An estimate that renames
	500 to "Electrical and controls" keeps its 500 apart from a template's "500 Mechanical room"
	(the 2026-12-10 meeting: "Water treatment equipment" was offered under electrical)."""
	merged = {}

	def key(row):
		desc = _SPACES.sub(" ", str(row.get("description") or "")).strip()
		return em.phase_number(row.get("phase_number")), desc.casefold(), desc

	def label_of(row, number):
		label = _SPACES.sub(" ", str(row.get("phase_label") or "")).strip()
		return label or (phase_label(number) if number else "")

	def new_item(desc):
		return {
			"description": desc,
			"streams": set(),
			"phases": {},
			"uses": 0,
			"variants": {},
			"template": None,
		}

	for row in used or []:
		number, folded, desc = key(row)
		if not folded:
			continue
		item = merged.setdefault((number, folded), new_item(desc))
		n = int(row.get("n") or 0)
		item["uses"] += n
		variant = (row.get("cost_type") or "", normalize_code(row.get("cost_code")), row.get("uom") or "")
		item["variants"][variant] = item["variants"].get(variant, 0) + n
		label = label_of(row, number)
		if label:
			item["phases"].setdefault(label.casefold(), label)
	for row in template_lines or []:
		number, folded, desc = key(row)
		if not folded:
			continue
		item = merged.setdefault((number, folded), new_item(desc))
		label = label_of(row, number)
		if label:
			item["phases"].setdefault(label.casefold(), label)
		if row.get("value_stream"):
			item["streams"].add(row["value_stream"])
		if item["template"] is None:
			item["template"] = (
				row.get("cost_type") or "",
				normalize_code(row.get("cost_code")),
				row.get("uom") or "",
			)

	out = {}
	for (number, _folded), item in merged.items():
		if item["variants"]:
			cost_type, code, uom = max(item["variants"].items(), key=lambda kv: (kv[1], kv[0]))[0]
		else:
			cost_type, code, uom = item["template"] or ("", "", "")
		if code_problem(code):
			# A removed or computed code: a pick would set a code the save then refuses.
			continue
		out.setdefault(str(number), []).append(
			{
				"description": item["description"],
				"cost_type": cost_type if cost_type in em.COST_TYPES else "",
				"cost_code": code,
				"code_title": (CATALOG.get(code) or {}).get("title", "") if code else "",
				"uom": uom,
				"streams": sorted(item["streams"]),
				"phases": [item["phases"][k] for k in sorted(item["phases"])],
				"uses": item["uses"],
			}
		)
	for rows in out.values():
		rows.sort(key=lambda r: (-r["uses"], r["description"].casefold()))
		del rows[SUGGESTIONS_PER_PHASE:]
	return out


# ------------------------------------------------------------------------- what a phase is called

#: Words that say nothing about what a phase is. "Electrical and controls" is {electrical, controls}.
LABEL_STOP_WORDS = frozenset(
	("a", "an", "and", "by", "for", "in", "of", "on", "phase", "phases", "the", "to", "with", "work", "works")
)
_NOT_WORD = re.compile(r"[^a-z0-9]+")
_JOINED = re.compile(r"(?<=[a-z0-9])[-'’](?=[a-z0-9])")

#: How alike two phase labels must be (:func:`label_score`) to be the same phase.
LABEL_MATCH = 0.5


def phase_words(label):
	"""The words of a phase label that say what it is, in order, each once: ``"Start-up & training"`` ->
	``["startup", "training"]``. Lower case; a hyphen or apostrophe inside a word joins it; ``&`` is "and";
	:data:`LABEL_STOP_WORDS` go. The twin of ``editor.phase_words`` (``tests/data/phase_label_cases.json``)."""
	text = _JOINED.sub("", str(label or "").casefold().replace("&", " and "))
	out = []
	for word in _NOT_WORD.split(text):
		if word and word not in LABEL_STOP_WORDS and word not in out:
			out.append(word)
	return out


def same_word(a, b):
	"""Whether two label words are one word: equal, one a prefix of the other at four letters or more
	("prep", "preparation"), or sharing their first six ("structure", "structural")."""
	if a == b:
		return True
	short, long_ = sorted((a, b), key=len)
	if len(short) >= 4 and long_.startswith(short):
		return True
	common = 0
	for x, y in zip(a, b, strict=False):
		if x != y:
			break
		common += 1
	return common >= 6


def close_word(a, b):
	"""Whether two label words are one word by the stricter test used across phase numbers: equal, one a
	prefix of the other that is more than half of it ("control", "controls"), or sharing their first six
	("structure", "structural"). Not "water" and "waterproofing", or "prep" and "preparation": a short prefix
	of a long word says too little to tell one phase from another (docs/fountain-cost-codes.md 4.5)."""
	if a == b:
		return True
	short, long_ = sorted((a, b), key=len)
	if len(short) >= 4 and long_.startswith(short) and len(short) * 2 > len(long_):
		return True
	common = 0
	for x, y in zip(a, b):
		if x != y:
			break
		common += 1
	return common >= 6


def label_score(a, b):
	"""How alike two phase labels are, 0 to 1: the share of the shorter label's words found in the longer.

	Order and joining words do not count, so "Electrical and controls" and "Controls and electrical" score
	1, "Mechanical" and "Mechanical room" 1, "Site preparation" and "Groundwork and prep" 0.5, and
	"Electrical and controls" and "Mechanical room" 0. Whether two labels are the same phase is
	:func:`labels_match`, which also weighs the numbers. Pure; the twin of ``editor.label_score``."""
	hits, size = _label_overlap(a, b)
	return hits / size if size else 0.0


def _label_overlap(a, b, close=False):
	"""How many of the shorter label's words the longer one has, and how many words the shorter has.
	``close`` uses :func:`close_word`, the stricter test, instead of :func:`same_word`."""
	words_a, words_b = phase_words(a), phase_words(b)
	if not words_a or not words_b:
		return 0, 0
	short, long_ = (words_a, words_b) if len(words_a) <= len(words_b) else (words_b, words_a)
	alike = close_word if close else same_word
	return sum(1 for w in short if any(alike(w, x) for x in long_)), len(short)


def labels_match(a, b, same_number=False):
	"""Whether two phase labels name the same phase: :func:`label_score` of :data:`LABEL_MATCH` or more, and,
	for two phases with different numbers, more than one shared word when both labels have two or more, or
	the very word when one label is a single word.

	The number is evidence. Under one number a label sharing one word with the other is a rename ("Site
	preparation" for "Groundwork and prep"). Across numbers one shared word is not enough: the default 100
	"Design and planning", 120 "Schematic design" and 130 "Design development" all share "design", and
	"Mechanical room" and "Mechanical and electrical" share "mechanical", yet each is its own phase. So no
	two of the default labels match each other, and a one-word label still finds the longer one it is in
	("Mechanical" and "Mechanical room").

	A one-word label across numbers needs its word by :func:`close_word`: a short prefix is not enough.
	"Waterproofing" begins with "water", so a label such as "Water wall and lighting" would otherwise be 450
	Waterproofing as much as it is 650 Lighting (docs/fountain-cost-codes.md 4.5). Under one number the
	prefix still counts, so "Prep" is still a rename of "Site preparation". The twin of
	``editor.labels_match``."""
	hits, size = _label_overlap(a, b)
	if not size or hits / size < LABEL_MATCH:
		return False
	if same_number:
		return True
	if size < 2:
		return _label_overlap(a, b, close=True)[0] >= 1
	return hits >= 2


def catalog_key(description):
	"""A description as the catalog compares it: whitespace runs collapsed (U+00A0 too), case folded."""
	return _SPACES.sub(" ", str(description or "")).strip().casefold()


def custom_line(description, known):
	"""Whether a line's description is a custom one: typed, and in none of the templates' line lists
	(``known``, a set of :func:`catalog_key` values). A blank description is not a line yet."""
	key = catalog_key(description)
	return bool(key) and key not in known


#: The review a custom line gets (the 2026-12-10 meeting: finance and project management approve it as a
#: one-off or add it to the catalog). Blank is a catalog line, or one made while the review was off.
REVIEW_NEEDED = "Needs Review"
REVIEW_ONE_OFF = "Approved One-off"
REVIEW_CATALOG = "Added to Catalog"
REVIEW_STATES = (REVIEW_NEEDED, REVIEW_ONE_OFF, REVIEW_CATALOG)

#: A change order request that was decided (``api.estimating.decide_change_order_request``, the 2026-12-10
#: meeting). It stays as it was decided, as a superseded revision stays as it was quoted.
DECIDED_STATUSES = ("Approved", "Not Approved")

#: A change order request still waiting for the customer's answer: the statuses it can be decided from.
#: Accepted counts, since a project estimate marked Accepted by hand still has its change order to make.
UNDECIDED_STATUSES = ("Draft", "Issued", "Accepted")

#: Who reviews a custom line: finance and project management (the 2026-12-10 meeting). Each also needs to
#: be able to open the estimate, which today means an estimating role as well (Estimate's permissions).
REVIEW_ROLES = ("Finance Team", "Projects Manager", "Executive Team", "System Manager")


def schedule_refusal(status, change_order=None):
	"""Why an estimate may not fill a Schedule of Values, or None when it may. Pure; the twin of the
	Create > Schedule of Values button's own test in ``estimate.js``.

	* ``"superseded"``: a newer revision is the price.
	* ``"not_approved"``: the customer turned the change order request down, so there is nothing to bill.
	* ``"change_order"``: an approved request became a Change Order, which reaches the project's schedule
	  through Add Approved Change Orders. A second schedule from the estimate would bill it twice.

	An Accepted estimate, the base contract's price, is exactly when a schedule should be made."""
	if status == "Superseded":
		return "superseded"
	if status == "Not Approved":
		return "not_approved"
	if status == "Approved" and change_order:
		return "change_order"
	return None


def review_status(line, before, known, review_on, copied=False):
	"""The review status a line should carry after a save. Pure, for the bench-free test.

	``line`` is the line as saved, ``before`` the same row as stored before this save (None when the row
	is new), ``known`` the catalog's :func:`catalog_key` set and ``review_on`` the Estimating Settings
	switch. The status is the server's: what the browser sent is ignored, and the stored one is kept,
	except that

	* a description now in the catalog needs no review, so a waiting one is cleared;
	* a description changed after its approval is a new line: it is reviewed again;
	* with the switch on, a custom line with no status waits for review.

	``copied`` is a new revision's first save: its rows are new but their status is the old revision's,
	so what was approved there stays approved."""
	key = catalog_key(line.get("description"))
	if before is not None:
		status = before.get("review_status") or ""
		if status and catalog_key(before.get("description")) != key:
			status = ""
	elif copied:
		status = line.get("review_status") or ""
	else:
		status = ""
	if status not in REVIEW_STATES:
		status = ""
	if not custom_line(line.get("description"), known):
		return "" if status == REVIEW_NEEDED else status
	if not status and review_on:
		return REVIEW_NEEDED
	return status


def catalog_phase(label, number, phases):
	"""The template phase a line from an estimate's phase (``label``, ``number``) belongs under, or None.

	``phases`` are one template's ``{"phase_number", "label"}`` rows. The label decides, as it does for the
	suggestions (:func:`label_score`); the number breaks a tie, so a renamed 500 joins the template's
	"Controls and electrical", not its "500 Mechanical room". A template with no phases (an event's) takes
	only a phase-0 line."""
	number = em.phase_number(number)
	rows = [p for p in phases or [] if em.phase_number(p.get("phase_number"))]
	if not rows:
		return 0 if not number else None
	best, best_key = None, None
	mine = label or phase_label(number)
	for row in rows:
		theirs = row.get("label") or phase_label(row.get("phase_number"))
		same = em.phase_number(row.get("phase_number")) == number
		if not labels_match(mine, theirs, same):
			continue
		rank = (label_score(mine, theirs), same)
		if best_key is None or rank > best_key:
			best, best_key = em.phase_number(row.get("phase_number")), rank
	return best


def revision_chain(start, previous_of, next_of, read_rows, limit=100):
	"""An Estimate's revisions, oldest first, and the newest (the owner's review, 2026-12-08: the estimate
	opens on its latest revision, with the earlier ones a pick away).

	``previous_of(name)`` and ``next_of(name)`` return a neighbour's name or None; ``read_rows(names)``
	returns the rows the user may read. Walks back to the first revision, then forward to the newest,
	stopping at ``limit`` names or a name already seen, so a looping ``previous_revision`` cannot hang the
	request. ``latest`` is the end of the forward walk, or None when the user cannot read it: a superseded
	revision never claims to be the newest, and the name of an estimate they cannot open is not given out.
	Pure, for the bench-free test.
	"""
	root, seen = start, {start}
	while len(seen) < limit:
		prev = previous_of(root)
		if not prev or prev in seen:
			break
		seen.add(prev)
		root = prev
	chain, cur = [], root
	while cur and cur not in chain and len(chain) < limit:
		chain.append(cur)
		cur = next_of(cur)
	latest = chain[-1]
	if start not in chain:  # a loop or a fork cut the walk short of where it began
		chain.append(start)
	order = {name: i for i, name in enumerate(chain)}
	rows = sorted(
		(dict(r) for r in read_rows(chain) or [] if r.get("name") in order), key=lambda r: order[r["name"]]
	)
	return {"latest": latest if any(r["name"] == latest for r in rows) else None, "revisions": rows}


def money(amount):
	return f"{float(amount or 0):,.2f}"


def _qty(value):
	value = float(value or 0)
	return f"{value:g}"


def unpriced_lines(lines, results):
	"""Lines that would go on the quotation at nothing: no cost and no sheet price."""
	return [
		line
		for line, result in zip(lines, results)
		if not line.get("by_others") and not float(result.get("amount") or 0)
	]


def quotation_rows(phases, lines, results):
	"""What the quotation lists, in phase order: ``[{"item_name", "description", "amount"}]``.

	``phases`` are the estimate's phase rows (number, label, scope text), ``lines`` its lines and
	``results`` the matching :func:`estimate_math.price_estimate` line results. A phased line's price
	joins its own phase (110, not 100); an unphased line is a row of its own. Returns
	``(rows, exclusions)`` where exclusions are the "by others" descriptions.
	"""
	by_number = {em.phase_number(p.get("phase_number")): p for p in phases or []}
	labels = {n: (p.get("label") or "").strip() for n, p in by_number.items()}
	grouped = {}
	loose = []
	exclusions = []
	for line, result in zip(lines, results):
		if line.get("by_others"):
			exclusions.append((line.get("description") or "").strip())
			continue
		number = em.phase_number(line.get("phase_number"))
		if not number:
			loose.append((line, result))
			continue
		grouped.setdefault(number, []).append((line, result))

	rows = []
	for number in sorted(grouped):
		members = grouped[number]
		amount = em.round_money(sum(r["amount"] for _, r in members))
		parts = []
		phase = by_number.get(number) or {}
		parent = em.top_phase(number)
		if parent != number:
			parts.append(f"Part of {phase_title(parent, labels)}.")
		scope = (phase.get("scope_text") or "").strip()
		if scope:
			parts.append(scope)
		allowances = [(l, r) for l, r in members if l.get("basis") == "Allowance"]
		for line, result in allowances:
			parts.append(
				f"Includes an allowance: {(line.get('description') or '').strip()}, {money(result['amount'])}."
			)
		rows.append(
			{
				"item_name": phase_title(number, labels)[:140],
				"description": "\n".join(parts) or phase_title(number, labels),
				"amount": amount,
			}
		)
	for line, result in loose:
		desc = (line.get("description") or "").strip() or "Line"
		detail = f"{_qty(line.get('qty'))} {(line.get('uom') or '').strip()}".strip()
		if line.get("basis") == "Allowance":
			detail += ". Allowance"
		rows.append(
			{
				"item_name": desc[:140],
				"description": f"{desc}\n{detail}",
				"amount": em.round_money(result["amount"]),
			}
		)
	return rows, [e for e in exclusions if e]


def exclusions_html(exclusions):
	"""The "not included" list appended to the quotation's terms. Escaped: descriptions are typed."""
	if not exclusions:
		return ""
	items = "".join(f"<li>{_escape(e)}</li>" for e in exclusions)
	return f"<p><strong>Not included (by others):</strong></p><ul>{items}</ul>"


def _escape(text):
	return (
		str(text)
		.replace("&", "&amp;")
		.replace("<", "&lt;")
		.replace(">", "&gt;")
		.replace('"', "&quot;")
		.replace("'", "&#39;")
	)
