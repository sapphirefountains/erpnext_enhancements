# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Every judgement the Warehouse Map makes (v1.818.0). No Frappe, no I/O.

The operations manager, 2026-11-12: "we need a map for the location bins and a way to edit and create the map for
our warehouse locations at our office."

A map is one floor or area: a picture of the floor plan with boxes placed over it. A box stands
for a Warehouse. What is *inside* a box is never drawn by hand: a box tied to a bay shows that
bay's shelves and bins because the Warehouse tree already says which bins are on which shelf of
which bay. So a person places about thirty boxes and the map shows more than two hundred bins,
and a bin added in ERPNext later appears inside its bay with nobody touching the map.

What is decided here:

* :func:`clean_shape` / :func:`clean_shapes` -- what a box may be. The page sends whatever the
  editor holds; only the fields named here are kept, every number is made finite and held inside
  the drawing, and a box that cannot mean anything (a rack tied to nothing, a label with no
  words) is refused in a sentence that says which box.
* :func:`levels` -- a box's front view: the rows a person sees standing in front of it. Each
  group directly under the box's warehouse is one row (a shelf), holding every bin below it;
  bins directly under the box's own warehouse are a first row with no name. A shelf with no bins
  is kept: it is there in the building, and an empty row says so.
* :func:`position_key` -- the order of the bins on a shelf and of the shelves in a box. Numbers
  count (bin 9 before bin 10), and a position word is read as a position (Left, Center, Right;
  Top, Middle, Bottom), because sorted as words "Center" comes before "Left" and the row on
  screen would not match the row on the wall. Where no rule can know the order (rows named for
  colors, say), a box carries its own (``bin_order``, :func:`clean_order`, :func:`ordered`).
* :func:`units` -- the boxes worth placing: the highest group that is at most two steps above its
  bins (a bay over shelves over bins; a row of alcoves over bins) and every bin that hangs
  higher than that (a room). It is only a suggestion list for the editor; any warehouse can be
  placed.
* :func:`locate` -- which map and which box show a warehouse: the box for it, or else for the
  nearest group above it.
* :func:`bin_status` / :func:`summarize` -- a bin's color, from the same three counts the Bin
  Manager shows: a problem (an assigned item with none on hand, or stock nobody assigned),
  else has stock, else empty.
* Slice 2 (v1.820.0): :func:`suggest_name`, :func:`parent_problem`, :func:`location_name_problem`
  -- making a bay, a shelf or a bin from the editor.
* Slice 3 (v1.821.0): :func:`space_state` / :func:`space_summary` -- free space (free, kept for an
  item, in use), for shop bins only; :func:`walk_order` / :func:`auto_walk` / :func:`rows_as_seen`
  -- the order a count is walked in.

The floor plan picture is a real building's layout and this app's code is public, so the picture
is site data: :func:`background_problem` accepts a private file on this site and nothing else.

Indentation is tabs (new file).
"""

import math
import re

from erpnext_enhancements.inventory_enhancements.stock_scan_rules import natural_key

SHAPE_RACK = "Rack"
SHAPE_ROOM = "Room"
SHAPE_LABEL = "Label"
SHAPE_TYPES = (SHAPE_RACK, SHAPE_ROOM, SHAPE_LABEL)

TOP = "Top"
BOTTOM = "Bottom"
LEFT = "Left"
RIGHT = "Right"

#: The role that may create and change maps (with System Manager). Everyone with a Stock Scan role
#: may look. Granted in the Desk; ``patches/seed_warehouse_map_editor_role`` only creates it.
EDITOR_ROLE = "Warehouse Map Editor"

DEFAULT_WIDTH = 1200.0
DEFAULT_HEIGHT = 800.0
MIN_CANVAS = 200.0
MAX_CANVAS = 20000.0
#: The smallest side a box may have, in map units: smaller cannot be tapped or picked up again.
MIN_SIZE = 6.0
MAX_SHAPES = 500
MAX_LABEL = 60
MAX_NAME = 60

#: A floor plan picture must be a private file on this site.
PRIVATE_PREFIX = "/private/files/"

#: A map's name is one part of the page's address, so it cannot hold what splits an address
#: (``/ \ ? # % &``). It also cannot hold a double quote: on every route change the Desk builds a
#: jQuery selector out of the first two parts of the address
#: (``container.js`` ``has_sidebar``: ``.page-container[data-page-route="<page>/<map>"]``, read at
#: v16.56.0), a quote in it makes jQuery throw before the page is told it is on show, and the page
#: then sits on "Loading" for everyone. ``<`` and ``>`` are Frappe's own refusals for any name.
_NAME_REFUSED = "/\\?#%&\"<>"

STATUS_PROBLEM = "problem"
STATUS_STOCK = "stock"
STATUS_EMPTY = "empty"

#: How far above its bins a group may be and still be suggested as one box.
UNIT_HEIGHT = 2

#: Words that say where something is, with the place each takes when names are put in order:
#: left to right as you face the rack, top to bottom, front to back. Sorted as words they come
#: out Center, Left, Right, which is not the order on the wall. Production's tree (read on
#: 2026-11-12) uses Left, Center, Right and Top; the rest are the same idea in other words.
POSITION_RANK = {
	"left": 0,
	"center": 1,
	"centre": 1,
	"middle": 1,
	"mid": 1,
	"right": 2,
	"top": 0,
	"upper": 0,
	"bottom": 2,
	"lower": 2,
	"front": 0,
	"back": 2,
	"rear": 2,
}

#: A box's own order holds at most this many names: more than any one rack has places.
MAX_ORDER = 600

#: Why a box's warehouse cannot be drawn (:func:`missing_reason`).
MISSING_DELETED = "deleted"
MISSING_DISABLED = "disabled"
MISSING_TRANSIT = "transit"

#: What the editor can make (v1.820.0, slice 2): a bay on the floor, a shelf in a bay, a bin on a
#: shelf. ``word`` starts a name when there is nothing to follow; ``children`` is what a new one can
#: be made with in the same step (a bay with its shelves, a shelf with its bins).
KIND_BAY = "bay"
KIND_SHELF = "shelf"
KIND_BIN = "bin"
KINDS = {
	KIND_BAY: {"is_group": 1, "word": "Bay", "noun": "bay", "children": KIND_SHELF},
	KIND_SHELF: {"is_group": 1, "word": "Shelf", "noun": "shelf", "children": KIND_BIN},
	KIND_BIN: {"is_group": 0, "word": "Bin", "noun": "bin", "children": None},
}
#: The most shelves or bins one step makes: more than any rack here has.
MAX_CHILDREN = 30
#: A location's name, without the company's suffix. ERPNext allows 140 with it.
MAX_LOCATION_NAME = 100


class MapError(ValueError):
	"""A map or a box the rules refuse. The message is a sentence for the person."""


def text(value):
	return "" if value is None else str(value).strip()


def number(value, default=None):
	"""``value`` as a finite float, or ``default``."""
	try:
		out = float(value)
	except (TypeError, ValueError):
		return default
	return out if math.isfinite(out) else default


def _get(row, key, default=None):
	if row is None:
		return default
	getter = getattr(row, "get", None)
	if callable(getter):
		value = getter(key)
		return default if value is None else value
	return getattr(row, key, default)


# ---------------------------------------------------------------------------
# The map itself
# ---------------------------------------------------------------------------


def map_name_problem(name):
	"""Why ``name`` cannot be a map's name, or ``None``."""
	name = text(name)
	if not name:
		return "Give the map a name, like Shop Floor or Upstairs."
	if len(name) > MAX_NAME:
		return f"A map's name can be at most {MAX_NAME} characters."
	if any(ch in name for ch in _NAME_REFUSED) or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
		return "A map's name cannot contain / \\ ? # % & \" < or >."
	# The browser reads "." and ".." in an address as "here" and "up one", so the page's address
	# for such a map would be some other page's.
	if name in (".", ".."):
		return "A map's name cannot be only dots."
	return None


def canvas_size(width, height):
	"""The drawing's size, held between :data:`MIN_CANVAS` and :data:`MAX_CANVAS`; a missing or
	zero side gets the default."""
	w = number(width) or DEFAULT_WIDTH
	h = number(height) or DEFAULT_HEIGHT
	return (
		round(min(max(w, MIN_CANVAS), MAX_CANVAS), 1),
		round(min(max(h, MIN_CANVAS), MAX_CANVAS), 1),
	)


def background_problem(url):
	"""Why ``url`` cannot be a map's floor plan picture, or ``None``.

	Only a private file on this site. A public file is readable by anyone who has its address
	with no sign-in, and a web address would send every viewer's browser to somebody else's
	server; the plan is a real building's layout, so neither.
	"""
	url = text(url)
	if not url:
		return None
	if not url.startswith(PRIVATE_PREFIX) or ".." in url:
		return (
			"Upload the floor plan as a private file, so only people signed in here can see it. "
			"A public file or a web address is not accepted."
		)
	return None


# ---------------------------------------------------------------------------
# Boxes
# ---------------------------------------------------------------------------


def clean_shape(raw, width, height, index=0):
	"""One box as it is stored, from whatever the editor sent. Raises :class:`MapError`."""
	n = index + 1
	kind = text(_get(raw, "shape_type")) or SHAPE_RACK
	if kind not in SHAPE_TYPES:
		raise MapError(f"Box {n}: a box is a rack, a room or a label.")
	warehouse = text(_get(raw, "warehouse"))
	label = text(_get(raw, "label"))[:MAX_LABEL]
	if kind == SHAPE_LABEL:
		warehouse = ""
		if not label:
			raise MapError(f"Box {n}: a label needs its words.")
	elif kind == SHAPE_RACK and not warehouse:
		raise MapError(f"Box {n}: a rack needs the row, bay or shelf it stands for.")
	elif kind == SHAPE_ROOM and not (warehouse or label):
		raise MapError(f"Box {n}: a room needs a name or a warehouse.")

	w = number(_get(raw, "w"))
	h = number(_get(raw, "h"))
	x = number(_get(raw, "x"))
	y = number(_get(raw, "y"))
	if w is None or h is None or x is None or y is None:
		raise MapError(f"Box {n}: its place or size is not a number.")
	w = min(max(w, MIN_SIZE), width)
	h = min(max(h, MIN_SIZE), height)
	x = min(max(x, 0.0), width - w)
	y = min(max(y, 0.0), height - h)
	rotation = (number(_get(raw, "rotation"), 0.0) or 0.0) % 360.0
	return {
		"shape_type": kind,
		"warehouse": warehouse or None,
		"label": label or None,
		"x": round(x, 1),
		"y": round(y, 1),
		"w": round(w, 1),
		"h": round(h, 1),
		"rotation": round(rotation, 1) % 360.0,
		"shelves_from": BOTTOM if text(_get(raw, "shelves_from")) == BOTTOM else TOP,
		"bins_from": RIGHT if text(_get(raw, "bins_from")) == RIGHT else LEFT,
		# Only a box that stands for a warehouse has anything inside it to put in order.
		"bin_order": "\n".join(clean_order(_get(raw, "bin_order"))) or None if warehouse else None,
		# Its place in the walk for a count (v1.821.0): 0 follows where the boxes stand.
		"walk_order": walk_number(_get(raw, "walk_order")) if warehouse else 0,
	}


def clean_order(value, known=None):
	"""A box's own order as a list of warehouse names: what was sent (lines of text, or a list),
	each name once, blanks dropped, cut to :data:`MAX_ORDER`. With ``known`` (the warehouses that
	exist), a name that is no longer a warehouse is dropped, so a deleted bin leaves no trace."""
	if isinstance(value, (list, tuple)):
		lines = value
	else:
		lines = text(value).splitlines()
	out, seen = [], set()
	for line in lines:
		name = text(line)[:140]
		if not name or name in seen or (known is not None and name not in known):
			continue
		seen.add(name)
		out.append(name)
		if len(out) >= MAX_ORDER:
			break
	return out


def clean_shapes(rows, width, height, known=None):
	"""Every box of one map, cleaned, in the order given.

	Refused: more than :data:`MAX_SHAPES`; one warehouse on two boxes (a tap on it would have two
	answers); and, when ``known`` (the warehouses that exist) is given, a box tied to a warehouse
	that is not there. ``known`` is every warehouse there is, disabled ones included: a box whose
	bay was disabled keeps its place and is drawn again when the bay is enabled, where a box
	whose warehouse was deleted has nothing left to stand for.
	"""
	rows = list(rows or [])
	if len(rows) > MAX_SHAPES:
		raise MapError(f"A map can hold at most {MAX_SHAPES} boxes. Split it into two maps.")
	out, seen = [], {}
	for index, raw in enumerate(rows):
		shape = clean_shape(raw, width, height, index)
		warehouse = shape["warehouse"]
		if warehouse:
			if warehouse in seen:
				raise MapError(
					f"{warehouse} is on this map twice (boxes {seen[warehouse] + 1} and {index + 1}). "
					"Remove one of them."
				)
			seen[warehouse] = index
			if known is not None and warehouse not in known:
				raise MapError(
					f"Box {index + 1}: {warehouse} is not a warehouse any more. "
					"Remove the box or tie it to another warehouse."
				)
			if known is not None and shape["bin_order"]:
				shape["bin_order"] = "\n".join(clean_order(shape["bin_order"], known)) or None
		out.append(shape)
	return out


def elsewhere_problem(shapes, placed_elsewhere):
	"""Why these boxes clash with the other maps, or ``None``. ``placed_elsewhere`` is
	``{warehouse: map name}`` for every other map."""
	for shape in shapes or []:
		warehouse = _get(shape, "warehouse")
		if warehouse and warehouse in (placed_elsewhere or {}):
			return (
				f"{warehouse} is already on the map {placed_elsewhere[warehouse]}. "
				"A warehouse can be on one map only; remove it there first."
			)
	return None


# ---------------------------------------------------------------------------
# The warehouse tree
# ---------------------------------------------------------------------------


def _name_of(tree, name):
	return text(_get(tree.get(name), "warehouse_name")) or name


def is_group(row):
	return bool(int(number(_get(row, "is_group"), 0) or 0))


def usable(row):
	"""Whether a warehouse is drawn at all: not disabled, and not Transit (goods in transit sit
	on a truck, not a shelf; the labels page leaves them out for the same reason)."""
	return missing_reason(row) == ""


def missing_reason(row):
	"""Why a box's warehouse cannot be drawn, or ``""`` when it can: it was deleted, it is
	disabled, or it is a Transit warehouse. The editor says which, because what to do differs:
	a deleted warehouse's box has to go (the map's next save is refused until it does), and a
	disabled one's box may stay and comes back with the warehouse."""
	if row is None:
		return MISSING_DELETED
	if int(number(_get(row, "disabled"), 0) or 0):
		return MISSING_DISABLED
	if text(_get(row, "warehouse_type")) == "Transit":
		return MISSING_TRANSIT
	return ""


_WORDS = re.compile(r"(\d+|[^\W\d_]+)", re.UNICODE)


def position_key(name):
	"""The key that puts sibling warehouses in the order a person sees them.

	``stock_scan_rules.natural_key`` with one more reading: a position word sorts by the place it
	names (:data:`POSITION_RANK`), not by its spelling. So ``Bin K1-2-9`` is before
	``Bin K1-2-10`` and ``Nook 1 Left``, ``Nook 1 Center``, ``Nook 1 Right`` come out in that
	order, where plain sorting gives Center, Left, Right. A number or a position sorts before a
	word, as a number does in ``natural_key``. Punctuation between the parts is ignored, so
	``A-2`` and ``A 2`` are the same place.
	"""
	key = []
	for part in _WORDS.findall(text(name)):
		lowered = part.lower()
		if part.isdigit():
			key.append((0, int(part), ""))
		elif lowered in POSITION_RANK:
			key.append((0, POSITION_RANK[lowered], ""))
		else:
			key.append((1, 0, lowered))
	return key


def ordered(names, order):
	"""``names`` (already in the rule's order) with a box's own order laid over them: the names
	the box lists come first, in its order, and every other name follows in the rule's order. So
	a bin made after the order was set still shows, at the end of its shelf, and a name the box
	lists that is no longer here is simply skipped."""
	names = list(names or [])
	if not order:
		return names
	place = {name: n for n, name in enumerate(order)}
	listed = sorted((name for name in names if name in place), key=lambda name: place[name])
	return listed + [name for name in names if name not in place]


def children_index(tree):
	"""``{parent: [children]}``, each list in the order a person sees them
	(:func:`position_key`): ``Bin K1-2-9`` before ``Bin K1-2-10``, Left before Center before
	Right. The tree's own order is creation order, which on production already reads
	``Bin C2-3-6`` before ``Bin C2-3-5``, so it is never used."""
	out = {}
	for name, row in tree.items():
		parent = text(_get(row, "parent_warehouse"))
		out.setdefault(parent if parent in tree else "", []).append(name)
	for parent in out:
		out[parent].sort(key=lambda n: (position_key(_name_of(tree, n)), n))
	return out


def leaves_under(name, tree, kids):
	"""Every usable bin under ``name`` (or ``name`` itself when it is one), in shelf order."""
	out, stack, seen = [], [name], set()
	while stack:
		at = stack.pop()
		if at in seen or at not in tree:
			continue
		seen.add(at)
		row = tree[at]
		if not usable(row):
			continue
		if not is_group(row):
			out.append(at)
			continue
		stack.extend(reversed(kids.get(at, [])))
	return out


def levels(name, tree, kids=None, order=None):
	"""A box's front view: ``[{"warehouse", "label", "bins": [...]}]``, top row first as the
	tree numbers them. Empty for a bin (a room that is one bin has nothing inside to show).

	``order`` is the box's own order (:func:`clean_order`), or nothing. It is one list of names
	for the rows and the bins alike, laid over the rule's order by :func:`ordered`.
	"""
	row = tree.get(name)
	if row is None or not is_group(row):
		return []
	kids = children_index(tree) if kids is None else kids
	direct, groups = [], []
	for child in kids.get(name, []):
		child_row = tree[child]
		if not usable(child_row):
			continue
		(groups if is_group(child_row) else direct).append(child)
	out = []
	if direct:
		out.append({"warehouse": name, "label": "", "bins": ordered(direct, order)})
	for group in ordered(groups, order):
		out.append(
			{
				"warehouse": group,
				"label": _name_of(tree, group),
				"bins": ordered(leaves_under(group, tree, kids), order),
			}
		)
	return out


def _heights(tree, kids):
	"""How many steps each warehouse is above its lowest bin: a bin 0, a shelf of bins 1."""
	out = {}

	def height(name, guard):
		if name in out:
			return out[name]
		if name in guard or not is_group(tree[name]):
			out[name] = 0
			return 0
		guard = guard | {name}
		out[name] = 1 + max((height(child, guard) for child in kids.get(name, [])), default=0)
		return out[name]

	for name in tree:
		height(name, frozenset())
	return out


def units(tree, skip=()):
	"""The boxes worth placing, in tree order: ``[{"warehouse", "warehouse_name", "is_group",
	"bins", "suggested_type"}]``.

	Walking down from each root: a group at most :data:`UNIT_HEIGHT` steps above its bins is one
	box (a bay), and nothing below it is listed; a bin met on the way down is its own box (a
	room). A root is never a box: on a company whose warehouses are all directly under the root,
	the root would otherwise swallow them. ``skip`` names warehouses to leave out with everything
	below them (vehicles and job sites: they are not in the building).
	"""
	skip = set(skip or ())
	kids = children_index(tree)
	heights = _heights(tree, kids)
	out = []

	def walk(name, is_root):
		row = tree[name]
		if name in skip or not usable(row):
			return
		group = is_group(row)
		if group and (is_root or heights[name] > UNIT_HEIGHT):
			for child in kids.get(name, []):
				walk(child, False)
			return
		bins = len(leaves_under(name, tree, kids)) if group else 1
		out.append(
			{
				"warehouse": name,
				"warehouse_name": _name_of(tree, name),
				"is_group": group,
				"bins": bins,
				"suggested_type": SHAPE_RACK if group and bins else SHAPE_ROOM,
			}
		)

	for root in kids.get("", []):
		walk(root, True)
	return out


def ancestors(name, tree):
	"""The groups above ``name``, nearest first."""
	out, seen = [], {name}
	at = text(_get(tree.get(name), "parent_warehouse"))
	while at and at in tree and at not in seen:
		seen.add(at)
		out.append(at)
		at = text(_get(tree[at], "parent_warehouse"))
	return out


def trail(name, tree):
	"""``Lane 7 › Bay K1``: the groups above ``name``, outermost first, the tree's root dropped."""
	names = [_name_of(tree, a) for a in reversed(ancestors(name, tree))]
	return " › ".join(names[1:])


def descendants(name, tree, kids):
	out, stack, seen = [], list(kids.get(name, [])), {name}
	while stack:
		at = stack.pop()
		if at in seen:
			continue
		seen.add(at)
		out.append(at)
		stack.extend(kids.get(at, []))
	return out


def locate(warehouse, placed, tree, kids=None):
	"""Where ``warehouse`` is shown: ``{"map", "shape"}``, or ``None`` when no map shows it.

	``placed`` is ``{warehouse: map name}`` for every box on every map. The answer is the box for
	the warehouse itself, else the box for the nearest group above it (a bin is shown by its
	bay's box). A group nobody placed but whose parts are placed (a row whose bays are on the
	map) answers with the map that shows most of them and no box.
	"""
	warehouse = text(warehouse)
	if not warehouse or warehouse not in tree:
		return None
	for at in [warehouse, *ancestors(warehouse, tree)]:
		if at in placed:
			return {"map": placed[at], "shape": at}
	kids = children_index(tree) if kids is None else kids
	counts = {}
	for name in descendants(warehouse, tree, kids):
		if name in placed:
			counts[placed[name]] = counts.get(placed[name], 0) + 1
	if not counts:
		return None
	best = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
	return {"map": best, "shape": None}


# ---------------------------------------------------------------------------
# Making a location (slice 2)
# ---------------------------------------------------------------------------

#: A note at the end of a name, as in ``Bin D2-2-1 (Boneyard)``: not part of the number.
_NOTE = re.compile(r"\s*\([^()]*\)\s*$")
#: A name that ends in a number: the stem before it, and the number.
_NUMBERED = re.compile(r"^(.*?)(\d+)$")


def bare_name(name, suffix):
	"""``name`` as typed, without the company's suffix (`` - XX``) when it was typed too:
	``Bin A1-3-7 - XX`` becomes ``Bin A1-3-7``. ERPNext's ``autoname`` adds the suffix to the
	name and keeps ``warehouse_name`` as given, so a suffix typed by hand would be stored twice
	over in the one and once in the other."""
	name = text(name)
	suffix = text(suffix)
	if suffix and name.lower().endswith(suffix.lower()):
		name = name[: -len(suffix)].strip()
	return name


def location_name_problem(name):
	"""Why ``name`` cannot be a new location's name, or ``None``. The name becomes part of
	addresses (the map's own, ``/desk/warehouse-map/<map>/<location>``, and Stock Scan's
	``?w=``), so it is held to the same characters as a map's name."""
	name = text(name)
	if not name:
		return "Give the location a name."
	if len(name) > MAX_LOCATION_NAME:
		return f"A location's name can be at most {MAX_LOCATION_NAME} characters."
	if any(ch in name for ch in _NAME_REFUSED) or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
		return "A location's name cannot contain / \\ ? # % & \" < or >."
	if name.strip(".") == "":
		return "A location's name cannot be only dots."
	return None


def parent_problem(row, name, outside=(), shelf=None):
	"""Why nothing can be made inside the warehouse ``name`` (its tree ``row``), or ``None``.

	Only a group holds other places. A bin (a room that is one place, the Project Shelf, the
	boneyard) is refused rather than turned into a group: ERPNext refuses that change once a
	place has ever held stock, and doing it from a map would move every item assigned there.
	``outside`` names the vehicles and job sites, whose places are made where they are managed;
	``shelf`` is the Project Shelf's warehouse, or (v1.856.0) the set of its locations, each of which
	gets a sentence of its own. A group whose locations are the shelf (``Project Shelf 1``) is not
	in that set: a bay made inside it is on the shelf from the start.
	"""
	label = _name_of({name: row}, name) if row is not None else text(name)
	if row is None:
		return f"There is no location called {label or 'that'}."
	reason = missing_reason(row)
	if reason == MISSING_DISABLED:
		return f"{label} is disabled, so nothing can be made inside it."
	if reason == MISSING_TRANSIT:
		return f"{label} is a Transit warehouse, so nothing can be made inside it."
	if name in set(outside or ()):
		return f"{label} is not in the building, so its places are not made from the map."
	if shelf and (name == shelf if isinstance(shelf, str) else name in set(shelf)):
		return f"{label} is the Project Shelf, the shared shelf where parts wait for their jobs. Nothing is made inside it."
	if not is_group(row):
		return (
			f"{label} is one place, not a group of places, so nothing can be made inside it. "
			"Only an Item Manager can turn it into a group, in ERPNext, and only while nothing has ever been kept there."
		)
	return None


def is_top_level(name, tree):
	"""Whether ``name`` sits directly under the top of the warehouse tree: its parent is the root
	group, the one with no parent of its own (ERPNext's ``All Warehouses - XX``). Taken from the
	tree, never from a name."""
	row = tree.get(name)
	parent = text(_get(row, "parent_warehouse"))
	return bool(parent) and parent in tree and not text(_get(tree[parent], "parent_warehouse"))


def _some(names, tree):
	shown = ", ".join(_name_of(tree, n) for n in names[:3])
	return shown + (", and more" if len(names) > 3 else "")


def placement_problem(parent, kind, tree, kids):
	"""Why a ``kind`` (bay, shelf or bin) cannot go inside ``parent`` given what it holds today, or
	``None``. Decided by the shape of the tree, never by names (production's upstairs has word names
	and mixed parents). The manager's rule, 2026-11-16:

	* **A bin is refused in a group whose children are all groups** (a row that holds bays, a bay
	  that holds shelves, ``Upstairs Storage`` that holds two areas): a bin goes on one of those.
	* **A bay or a shelf is refused in a group whose children are all bins** (a shelf of bins), with
	  one exception: **a group directly under the top of the tree is a room or an area, and a bay or
	  shelving unit can always go in it**, whatever it holds today. That is the Lagoon, which holds
	  only the Cage and the Equipment Room and is exactly where a new rack would stand.
	* **An empty group, and one that already mixes groups and bins, take either.**

	Only the children the front view shows count (not disabled, not Transit), so the sentence never
	names a place the editor cannot see; a group whose only child is disabled is empty here. (The
	name rule, :func:`siblings_of`, still counts disabled ones: a number in use is in use.)
	"""
	spec = KINDS.get(kind)
	children = [c for c in kids.get(parent, []) if c in tree and usable(tree[c])]
	if not spec or not children or parent not in tree:
		return None
	groups = [c for c in children if is_group(tree[c])]
	leaves = [c for c in children if not is_group(tree[c])]
	label = _name_of(tree, parent)
	if not spec["is_group"] and not leaves:
		return (
			f"{label} holds only groups of places ({_some(groups, tree)}), so a bin cannot go directly in it. "
			"Put it on a shelf inside one of them."
		)
	if spec["is_group"] and not groups and not is_top_level(parent, tree):
		return f"{label} holds only single places ({_some(leaves, tree)}), so a {spec['noun']} cannot go inside it."
	return None


def takes(parent, tree, kids):
	"""What ``parent`` can have made inside it today, for the editor's buttons:
	``{"takes_group", "takes_bin"}``. The server asks :func:`placement_problem` again at Make it."""
	return {
		"takes_group": placement_problem(parent, KIND_SHELF, tree, kids) is None,
		"takes_bin": placement_problem(parent, KIND_BIN, tree, kids) is None,
	}


def _numbered(name):
	"""``(stem, number, digits)`` for a name that ends in a number, or ``None``."""
	found = _NUMBERED.match(_NOTE.sub("", text(name)))
	return (found.group(1), int(found.group(2)), found.group(2)) if found else None


def _code_of(name):
	"""The part of a name after its first word, notes dropped: ``A1-6`` from ``Shelf A1-6``."""
	parts = _NOTE.sub("", text(name)).split(None, 1)
	return parts[1].strip() if len(parts) > 1 else ""


def suggest_name(siblings, parent_name, word, taken=(), suffix=""):
	"""The name a new location under ``parent_name`` takes, following its ``siblings`` (the names
	of the places of the same kind already there, disabled ones included).

	* Siblings that end in a number: the stem most of them share, and **the highest number plus
	  one**, never the last name in text order (a shelf can hold more than nine bins, and
	  ``Bin C2-3-16`` sorts before ``Bin C2-3-9`` as text). A note in brackets at the end of a
	  name (``Bin D2-2-1 (Boneyard)``) is not part of the number.
	* Siblings with no number to follow (``Nook 1 Left``, ``Nook 1 Center``): ``""``. A guess
	  there would be wrong more often than right, so the person types the name.
	* No siblings: ``word`` and the parent's code, then ``-1``: ``Shelf A3-1`` in ``Bay A3``,
	  ``Bin A3-1-1`` on ``Shelf A3-1``.

	A number written with leading zeros keeps its width (``Bin A1-3-07`` and ``-08`` give ``-09``).

	A name already used (``taken``: every warehouse's name; ``suffix`` is the company's ``" - XX"``,
	and both the bare and the suffixed name are compared, without regard to case, as the database
	compares) is passed over for the next number.
	"""
	names = [text(n) for n in siblings or () if text(n)]
	stems, widths = {}, {}
	for n in names:
		found = _numbered(n)
		if found:
			stems.setdefault(found[0], []).append(found[1])
			# A number written with leading zeros (``07``) keeps its width: the next is ``09``, not ``9``.
			if found[2].startswith("0") and len(found[2]) > 1:
				widths[found[0]] = max(widths.get(found[0], 0), len(found[2]))
	width = 0
	if stems:
		stem = max(stems, key=lambda s: (len(stems[s]), max(stems[s]), s))
		number = max(stems[stem]) + 1
		width = widths.get(stem, 0)
	elif names:
		return ""
	else:
		code = _code_of(parent_name)
		stem, number = (f"{word} {code}-" if code else f"{word} "), 1
	used = {text(t).lower() for t in taken or ()}
	for _ in range(1000):
		candidate = f"{stem}{number:0{width}d}" if width else f"{stem}{number}"
		full = f"{candidate}{suffix or ''}"
		if candidate.lower() not in used and full.lower() not in used:
			return candidate
		number += 1
	return ""


def siblings_of(parent, tree, kids, is_group_kind):
	"""The names of the places directly under ``parent`` that are groups (``is_group_kind``) or
	bins, disabled and Transit ones included: a number in use is in use."""
	return [
		_name_of(tree, child) for child in kids.get(parent, []) if is_group(tree[child]) == bool(is_group_kind)
	]


def shown_by(warehouse, placed, tree, kids):
	"""How a unit is already on a map: ``{"map", "via"}``, ``via`` the boxes that show it (its
	own, the one for a group above it, or the ones for parts of it on that map). ``None`` means
	nothing of it is on any map yet. The editor reads ``via`` to know when a box removed since it
	opened puts the unit back on its list of things to place."""
	found = locate(warehouse, placed, tree, kids)
	if not found:
		return None
	if found["shape"]:
		return {"map": found["map"], "via": [found["shape"]]}
	parts = [name for name in descendants(warehouse, tree, kids) if placed.get(name) == found["map"]]
	return {"map": found["map"], "via": sorted(parts)}


# ---------------------------------------------------------------------------
# Colors
# ---------------------------------------------------------------------------


def _count(row, key):
	return int(number(_get(row, key), 0) or 0)


def bin_status(row):
	"""A bin's color. A problem is what the Bin Manager's Problems view lists for a bin: an
	assigned item with none on hand, or stock on hand that nobody assigned there."""
	if _count(row, "missing_items") > 0 or _count(row, "unassigned_items") > 0:
		return STATUS_PROBLEM
	if _count(row, "on_hand_items") > 0:
		return STATUS_STOCK
	return STATUS_EMPTY


def summarize(rows):
	"""A box's numbers from its bins' rows: how many bins, how many hold stock, how many have a
	problem, how many item lines are on hand, and the box's own color (a problem anywhere inside
	wins, so it can be seen from the floor view)."""
	rows = list(rows or [])
	stock = sum(1 for row in rows if _count(row, "on_hand_items") > 0)
	problem = sum(1 for row in rows if bin_status(row) == STATUS_PROBLEM)
	return {
		"bins": len(rows),
		"stock_bins": stock,
		"problem_bins": problem,
		"items": sum(_count(row, "on_hand_items") for row in rows),
		"status": STATUS_PROBLEM if problem else STATUS_STOCK if stock else STATUS_EMPTY,
	}


# ---------------------------------------------------------------------------
# Free space and the walk (v1.821.0, slice 3)
# ---------------------------------------------------------------------------

#: A bin's space, for the map's *Free space* view. Free: nothing on hand, nothing on order to it, no
#: negative balance and no enabled Putaway Rule points at it. Kept: an item is assigned there, or on
#: order to it, and none is on hand (the place is spoken for). In use: something is on hand, or the
#: balance is negative (stock the records say has left but which may well be there).
SPACE_FREE = "free"
SPACE_KEPT = "kept"
SPACE_IN_USE = "in_use"

#: The only kind of place that is space to fill: a shop bin (``project_stock_rules.KIND_BIN``, the
#: Bin Manager's word). The Project Shelf, the boneyard, a vehicle and a job site are never free
#: space, whatever their counts say: nothing is kept on them as an item's bin. A bin whose kind could
#: not be read is not counted either, rather than guessed at.
FILLABLE_KINDS = ("shop_bin",)


def space_state(row):
	"""``free``, ``kept`` or ``in_use`` for a shop bin; ``""`` for anything that is not a bin to fill.

	Read from the Bin Manager's own counts for the bin (``on_hand_items``: items with stock on hand;
	``assigned_items``: items with an enabled Putaway Rule there), so the map and the Bin Manager
	cannot disagree about a bin. ``bin_views.decorate`` sets ``assigned_items`` to 0 at the Project
	Shelf, which would make an empty shelf look free; the kind test comes first for that reason.
	"""
	if text(_get(row, "kind")) not in FILLABLE_KINDS:
		return ""
	if _count(row, "on_hand_items") > 0 or _count(row, "negative_items") > 0:
		return SPACE_IN_USE
	if _count(row, "assigned_items") > 0 or _count(row, "on_order_items") > 0:
		return SPACE_KEPT
	return SPACE_FREE


def space_summary(rows):
	"""A box's space from its bins' rows: ``{"bins", "free", "kept", "in_use"}``, ``bins`` counting
	only the bins to fill. "6 of 14 bins free" is ``free`` of ``bins``."""
	states = [space_state(row) for row in rows or []]
	return {
		"bins": sum(1 for state in states if state),
		"free": states.count(SPACE_FREE),
		"kept": states.count(SPACE_KEPT),
		"in_use": states.count(SPACE_IN_USE),
	}


def rows_as_seen(levels, shelves_from=TOP, bins_from=LEFT):
	"""A box's rows as a person facing it reads them: top row first, left bin first. The stored
	front view is in the tree's order (shelf 1 first, bin 1 first); a box whose shelf 1 is at the
	bottom has its rows turned over, one whose bin 1 is at the right has each row turned around.
	The same reading as the page's ``level_rows``."""
	rows = [
		{
			"warehouse": _get(level, "warehouse"),
			"label": text(_get(level, "label")),
			"bins": list(reversed(_get(level, "bins") or [])) if bins_from == RIGHT else list(_get(level, "bins") or []),
		}
		for level in levels or []
	]
	return list(reversed(rows)) if shelves_from == BOTTOM else rows


def owned_leaves(shape_warehouses, tree, kids):
	"""``{warehouse: [bins]}`` for every box's warehouse on one map: the bins under it that no
	other box on the same map, drawn for a warehouse inside it, already shows (review R2-S1).

	A room box whose warehouse is the parent of the bays drawn inside it would otherwise list every
	bay's bins as its own, and the bays' boxes, walked after it, would have nothing left: their
	bins would come out in tree order under the room instead of as the racks' snake. With this the
	room keeps what is directly its own (its own bins, and any shelf no box shows), and each bay
	takes its bins at its own stop. It holds wherever the inner box is drawn, inside the room's box
	or not. A box with nothing of its own has no stop. The free-space sums use it too, so a room and
	the racks inside it never count a bin twice."""
	placed = [w for w in dict.fromkeys(shape_warehouses or []) if w and w in tree]
	out = {}
	for warehouse in placed:
		taken = set()
		for other in placed:
			if other != warehouse and warehouse in ancestors(other, tree):
				taken.update(leaves_under(other, tree, kids))
		out[warehouse] = [leaf for leaf in leaves_under(warehouse, tree, kids) if leaf not in taken]
	return out


def walk_number(value):
	"""A box's stored place in the walk: a whole number from 1, or 0 for "where it stands"."""
	return max(0, min(int(number(value, 0) or 0), MAX_SHAPES))


def _median(values):
	values = sorted(values)
	if not values:
		return 0.0
	mid = len(values) // 2
	return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


#: A box this many times taller than the usual box is not a row of its own (S2): a room drawn 300
#: high beside 80-high racks would otherwise be a row, and turn the walk round after it.
TALL = 2.0


def _geometry(shapes):
	out = []
	for index, shape in enumerate(shapes or []):
		x, y = number(_get(shape, "x"), 0.0), number(_get(shape, "y"), 0.0)
		w, h = number(_get(shape, "w"), 0.0), number(_get(shape, "h"), 0.0)
		out.append(
			{
				"i": index,
				"x": x,
				"y": y,
				"w": w,
				"h": h,
				"cx": x + w / 2,
				"cy": y + h / 2,
				"room": text(_get(shape, "shape_type")) == SHAPE_ROOM,
				"turn": (number(_get(shape, "rotation"), 0.0) or 0.0) % 360.0,
			}
		)
	return out


def _holds(room, x, y):
	"""Whether the point ``(x, y)`` is inside ``room``'s rectangle as drawn, turned about its middle
	when the box sits at an angle (``rotation``)."""
	dx, dy = x - room["cx"], y - room["cy"]
	if room["turn"]:
		angle = math.radians(-room["turn"])
		dx, dy = dx * math.cos(angle) - dy * math.sin(angle), dx * math.sin(angle) + dy * math.cos(angle)
	return abs(dx) <= room["w"] / 2 and abs(dy) <= room["h"] / 2


def _container(box, boxes):
	"""The smallest room box that holds ``box``'s middle and is bigger than it, or ``None``."""
	best = None
	for other in boxes:
		if other is box or not other["room"] or other["w"] * other["h"] <= box["w"] * box["h"]:
			continue
		if _holds(other, box["cx"], box["cy"]):
			if best is None or other["w"] * other["h"] < best["w"] * best["h"]:
				best = other
	return best


def _snake(boxes):
	"""Rows of boxes in turn, top first, each row the other way from the one before. A row is the
	boxes whose middles are within half the usual height of the row's first box. A box much taller
	than the usual (:data:`TALL`) forms no row: it joins the row whose middle is nearest its own, at
	its place along that row, so it never turns the walk round."""
	if not boxes:
		return []
	usual = _median([b["h"] for b in boxes])
	normal = [b for b in boxes if b["h"] <= TALL * usual] or list(boxes)
	tall = [b for b in boxes if b not in normal]
	tolerance = max(_median([b["h"] for b in normal]) / 2, 1.0)
	bands = []
	for box in sorted(normal, key=lambda b: (b["cy"], b["cx"], b["i"])):
		if bands and abs(box["cy"] - bands[-1][0]["cy"]) <= tolerance:
			bands[-1].append(box)
		else:
			bands.append([box])
	for box in sorted(tall, key=lambda b: (b["cy"], b["cx"], b["i"])):
		middles = [sum(b["cy"] for b in band) / len(band) for band in bands]
		nearest = min(range(len(bands)), key=lambda k: (abs(middles[k] - box["cy"]), k))
		bands[nearest].append(box)
	out = []
	for n, band in enumerate(bands):
		out.extend(sorted(band, key=lambda b: (b["cx"], b["i"]), reverse=bool(n % 2)))
	return out


def auto_walk(shapes):
	"""The boxes in the order a person walks them when nobody has said otherwise. Returns the
	positions in ``shapes``.

	* **Rows in turn, each the other way** (:func:`_snake`), so nobody walks back down an aisle
	  empty-handed. A box much taller than the usual box joins the nearest row instead of making
	  one, so a big room beside rows of racks does not turn the walk round (review S2).
	* **A room's box holds what is drawn inside it.** A box whose middle is inside a bigger room box
	  belongs to the smallest such room: the room is one stop, and the racks inside it are walked as
	  their own snake right after it, before the walk leaves the room. The operations manager's bays will most
	  likely be drawn inside the Inventory Room's box.
	"""
	boxes = _geometry(shapes)
	inside, top = {}, []
	for box in boxes:
		home = _container(box, boxes)
		if home is None:
			top.append(box)
		else:
			inside.setdefault(home["i"], []).append(box)

	def walk(group, seen):
		out = []
		for box in _snake(group):
			if box["i"] in seen:
				continue
			seen.add(box["i"])
			out.append(box["i"])
			out.extend(walk(inside.get(box["i"], []), seen))
		return out

	return walk(top, set())


def walk_order(shapes):
	"""The order the walk takes one map's boxes in, as positions in ``shapes``: boxes an editor put
	in order (``walk_order`` from 1) first, in that order, then every other box in the order of
	:func:`auto_walk`. Only boxes that stand for a warehouse are walked: a label has nothing to count.
	A box added after the order was set (``walk_order`` 0) is walked at the end."""
	shapes = list(shapes or [])
	walkable = {
		i for i, shape in enumerate(shapes) if text(_get(shape, "warehouse")) and text(_get(shape, "shape_type")) != SHAPE_LABEL
	}
	placed = sorted(
		(i for i in walkable if walk_number(_get(shapes[i], "walk_order"))),
		key=lambda i: (walk_number(_get(shapes[i], "walk_order")), i),
	)
	done = set(placed)
	# Every other box but labels takes part in the shape of the walk, a room with no warehouse
	# included: it is walked past, not counted, but what is drawn inside it is walked with it.
	geometry = [i for i, shape in enumerate(shapes) if i not in done and text(_get(shape, "shape_type")) != SHAPE_LABEL]
	order = [geometry[k] for k in auto_walk([shapes[i] for i in geometry])]
	return placed + [i for i in order if i in walkable]
