# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A template's source and the email editor's markup, each turned into the other (v1.933.0).

The email editor (``api/email_editor.py``, the ``email-editor`` Desk page) lets the person who maintains
the templates change an Email Template or a campaign's content in the browser's own editing, inside
the email as it is sent. The source is HTML with Jinja in it. The browser's editor must be able to
change the HTML, but it must never touch the Jinja, so on the way in every Jinja construct is lifted
out of the HTML and on the way back it is put back byte for byte:

* **In the text** (``Hi {{ first_name }},``) a construct becomes a *chip*: a ``<span
  contenteditable="false">`` that carries the construct's source, base64-encoded, in ``data-ee``,
  and shows a label ("First name"). The browser can move or delete a chip but cannot edit inside
  one, and the label is never what is saved: ``to_source`` puts the ``data-ee`` source back in its
  place, whatever the span came to contain.
* **Inside an attribute value** (``href="{{ url }}"``) a span cannot stand, so the construct becomes
  a *token*: a private-use character, the base64 of the source, another private-use character.
  Every browser writes those back unchanged in an attribute, quoted or not.
* **Inside an HTML comment** it is left alone: a browser writes a comment's text back as it read it.

Anything else is refused (``MarkupRefused``) rather than guessed at: a construct between table rows
(a browser moves anything that is not a cell out of a table, so the template would come back
rearranged), one inside a tag but not in an attribute value (``<p {{ attrs }}>``), or one inside
``<style>`` or ``<script>``. Those templates are edited in the form, as before.

What the browser does to the HTML around the chips (it writes ``<br>`` for ``<br/>``, quotes every
attribute, closes a list item it was not told to close) does not change what the email shows. What
it might change, such as a ``<div>`` the parser moves out of a ``<p>``, is caught when the editor
opens a template: the page sends the browser's markup straight back, ``same_meaning`` compares it
with the stored source, and a template that would not come back the same opens read-only.

Base64, not escaped source, because a construct holds ``<``, ``>``, ``&`` and quotes, and browsers
disagree about which of those they escape in an attribute (Chrome escapes ``<`` and ``>`` only from
version 138). Base64 has none of them, so no browser can change it.

Nothing here imports frappe: it is plain text in, plain text out, so the bench-free suite
(``tests/test_email_editor.py``) runs it against every template the app seeds.
"""

import base64
import binascii
import html
import json
import re
from html.parser import HTMLParser

#: Opens a chip and opens and closes an attribute token. U+E000 and U+E001 are private-use
#: characters: no template, keyboard or paste produces them by accident.
TOKEN_OPEN = ""
TOKEN_CLOSE = ""

#: Editor-only class names all start with this; ``to_source`` removes any that are left.
EDITOR_CLASS = "eedit-"

#: Elements whose content a browser reads as raw text, where a chip would become literal text.
RAWTEXT = {"script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes", "noscript"}
#: Elements a browser does not allow text inside (it moves the text, and so a chip, out of the table).
TABLE_PARTS = {"table", "thead", "tbody", "tfoot", "tr", "colgroup", "select"}
VOID = {
	"area",
	"base",
	"br",
	"col",
	"embed",
	"hr",
	"img",
	"input",
	"link",
	"meta",
	"source",
	"track",
	"wbr",
}
#: A start tag of one of these closes an open <p>, as a browser does.
CLOSES_P = {
	"address",
	"article",
	"aside",
	"blockquote",
	"div",
	"dl",
	"fieldset",
	"figure",
	"footer",
	"form",
	"h1",
	"h2",
	"h3",
	"h4",
	"h5",
	"h6",
	"header",
	"hr",
	"main",
	"nav",
	"ol",
	"p",
	"pre",
	"section",
	"table",
	"ul",
}
#: End tags a browser may supply by itself; ``same_meaning`` does not count them.
OPTIONAL_END = {
	"p",
	"li",
	"dt",
	"dd",
	"tr",
	"td",
	"th",
	"thead",
	"tbody",
	"tfoot",
	"option",
	"colgroup",
	"caption",
}

#: The components that draw a block of their own (a table or a box). A chip for one is shown as a
#: block, with the component itself drawn in it when its arguments are plain values.
BLOCK_CALLS = {
	"ee_button",
	"ee_doc_button",
	"ee_callout",
	"ee_kv",
	"ee_table",
	"ee_kpis",
	"ee_code",
	"ee_prose",
	"ee_h",
	"ee_p",
	"ee_visit_billing",
	"ee_email",
}

#: What a chip says for the names and helpers a template uses most.
KNOWN_NAMES = {
	"first_name": "First name",
	"last_name": "Last name",
	"full_name": "Full name",
	"account_name": "Account name",
	"email": "Email address",
	"name": "Record number",
}
KNOWN_CALLS = {
	"ee_greeting_name": "Their first name",
	"ee_sign_off": "Your sign-off",
	"ee_sender_phone": "Your phone",
	"ee_project": "Project",
	"ee_email_logo_url": "Logo",
	"ee_callout": "Note box",
	"ee_kv": "Details",
	"ee_table": "Table",
	"ee_kpis": "Figures",
	"ee_code": "Code",
	"ee_prose": "Text",
	"ee_h": "Heading",
	"ee_p": "Paragraph",
	"ee_pill": "Label",
	"ee_visit_billing": "Visit billing",
	"ee_assignment": "Assignment",
}

#: The placeholders the editor's Insert menu offers, per layout. Each is a label and its source.
#: Campaign merge fields are the ones ``marketing/email_campaigns/rules.person_context`` fills.
CAMPAIGN_PLACEHOLDERS = (
	("First name", '{{ first_name or "there" }}'),
	("Last name", "{{ last_name }}"),
	("Full name", "{{ full_name }}"),
	("Account name", "{{ account_name }}"),
	("Email address", "{{ email }}"),
)
#: A personal template is rendered with its record's fields as names (``email_library``).
LETTER_PLACEHOLDERS = (
	("Their first name", "{{ ee_greeting_name(doctype, name) }}"),
	("Your first name", "{{ ee_sender() }}"),
	("Your full name", '{{ ee_sender("full") }}'),
	("Your phone", "{{ ee_sender_phone() }}"),
	("Your sign-off", "{{ ee_sign_off() }}"),
)

FIELDNAME = re.compile(r"^[a-z_][a-z0-9_]{0,139}$")
LINK_SCHEMES = ("https://", "http://", "mailto:", "tel:")
MAX_LABEL = 60


class MarkupRefused(Exception):
	"""The editor cannot carry this template, or cannot put a placeholder back. ``code`` says which
	(``syntax``, ``table``, ``tag``, ``rawtext``, ``unclosed``, ``leftover``, ``unsafe``, ``bad``); the
	message is for the person, in words."""

	def __init__(self, code, message):
		super().__init__(message)
		self.code = code
		self.message = message


# ------------------------------------------------------------------------------- finding the Jinja


def _line(source, pos):
	return source.count("\n", 0, pos) + 1


def _scan_to(source, i, close):
	"""Index just past ``close`` for the construct opened before ``i``: Jinja's rules, so a ``}}``
	inside a string, or a ``}`` that closes a dict, does not end it."""
	depth = 0
	n = len(source)
	while i < n:
		ch = source[i]
		if ch in "'\"":
			j = i + 1
			while j < n and source[j] != ch:
				j += 2 if source[j] == "\\" else 1
			i = j + 1
			continue
		if depth == 0 and source.startswith(close, i):
			return i + len(close)
		if ch in "([{":
			depth += 1
		elif ch in ")]}" and depth:
			depth -= 1
		i += 1
	return -1


_RAW_END = re.compile(r"\{%[-+]?\s*endraw\s*[-+]?%\}")
_RAW_START = re.compile(r"\{%[-+]?\s*raw\s*[-+]?%\}")


def constructs(source):
	"""``[(start, end)]`` of every Jinja construct in ``source``, in order. A ``{% raw %}`` block is one
	construct, its end tag included. Raises ``MarkupRefused("unclosed")`` for one that never ends."""
	found = []
	i = 0
	while True:
		i = source.find("{", i)
		if i < 0 or i + 1 >= len(source):
			return found
		kind = source[i + 1]
		if kind == "#":
			end = source.find("#}", i + 2)
			end = end + 2 if end >= 0 else -1
		elif kind == "{":
			end = _scan_to(source, i + 2, "}}")
		elif kind == "%":
			end = _scan_to(source, i + 2, "%}")
			if end > 0 and _RAW_START.fullmatch(source, i, end):
				closing = _RAW_END.search(source, end)
				end = closing.end() if closing else -1
		else:
			i += 1
			continue
		if end < 0:
			raise MarkupRefused(
				"unclosed",
				f"A placeholder on line {_line(source, i)} is never closed, so the editor cannot tell where it ends.",
			)
		found.append((i, end))
		i = end


def construct_texts(source):
	"""The source of every construct, in order: what must come back unchanged."""
	return [source[a:b] for a, b in constructs(source or "")]


def syntax_problem(source, env=None):
	"""``None`` when ``source`` is a template Jinja can read, else where and why it cannot. ``env`` is
	the site's Jinja environment (``frappe.get_jenv()``); the default reads the same syntax."""
	from jinja2 import Environment, TemplateSyntaxError

	env = env or Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
	try:
		env.parse(source or "")
	except TemplateSyntaxError as exc:
		return f"line {exc.lineno}: {exc.message}"
	return None


# ------------------------------------------------------------------------------- where each one sits


class _Context:
	"""A small HTML tokenizer, enough to say where in the HTML each construct sits.

	The source is read with every construct replaced by one NUL, so a construct is one character the
	tokenizer can stop on. It is not a browser: it does not need to be, because a template whose markup
	a browser would rearrange is caught when the editor opens it (``same_meaning``)."""

	def __init__(self, masked):
		self.s = masked
		self.contexts = []
		self.stack = []

	def _note(self, where):
		self.contexts.append(where)

	def _in_table_part(self):
		return bool(self.stack) and self.stack[-1] in TABLE_PARTS

	def run(self):
		s = self.s
		n = len(s)
		i = 0
		while i < n:
			ch = s[i]
			if ch == "\0":
				self._note("table" if self._in_table_part() else "data")
				i += 1
			elif ch == "<" and s.startswith("<!--", i):
				end = s.find("-->", i + 4)
				end = n if end < 0 else end + 3
				self.contexts.extend("comment" for _ in range(s.count("\0", i, end)))
				i = end
			elif ch == "<" and i + 1 < n and s[i + 1] == "\0":
				# <{{ tag }}>: the element's own name is a placeholder.
				self._note("tag")
				i += 2
			elif ch == "<" and i + 1 < n and (s[i + 1].isalpha() or s[i + 1] == "/"):
				i = self._tag(i)
			elif ch == "<" and i + 1 < n and s[i + 1] in "!?":
				end = s.find(">", i)
				end = n if end < 0 else end + 1
				self.contexts.extend("tag" for _ in range(s.count("\0", i, end)))
				i = end
			else:
				i += 1
		return self.contexts

	def _tag(self, i):
		s = self.s
		n = len(s)
		closing = s[i + 1] == "/"
		j = i + (2 if closing else 1)
		start = j
		while j < n and s[j] not in " \t\n\r\f/>\0":
			j += 1
		name = s[start:j].lower()
		self_closing = False
		while j < n and s[j] != ">":
			ch = s[j]
			if ch == "\0":
				self._note("tag")
				j += 1
			elif ch in "\"'":
				end = s.find(ch, j + 1)
				end = n if end < 0 else end
				self.contexts.extend("attr" for _ in range(s.count("\0", j + 1, end)))
				j = end + 1
			elif ch == "=":
				j += 1
				while j < n and s[j] in " \t\n\r\f":
					j += 1
				if j < n and s[j] not in "\"'>":
					# An unquoted value: up to the next space or the tag's end.
					end = j
					while end < n and s[end] not in " \t\n\r\f>":
						end += 1
					self.contexts.extend("attr" for _ in range(s.count("\0", j, end)))
					j = end
			elif ch == "/" and j + 1 < n and s[j + 1] == ">":
				self_closing = True
				j += 1
			else:
				j += 1
		j += 1
		if closing:
			if name in self.stack:
				while self.stack and self.stack.pop() != name:
					pass
			return j
		if name in CLOSES_P and "p" in self.stack[-1:]:
			self.stack.pop()
		if name in ("li", "dt", "dd", "td", "th", "tr", "option") and self.stack[-1:] == [name]:
			self.stack.pop()
		if name in VOID or self_closing:
			return j
		if name in RAWTEXT:
			end = s.lower().find(f"</{name}", j)
			end = n if end < 0 else end
			self.contexts.extend("rawtext" for _ in range(s.count("\0", j, end)))
			return end
		self.stack.append(name)
		return j


REFUSALS = {
	"table": "placeholders between the rows of a table",
	"tag": "a placeholder inside an HTML tag",
	"rawtext": "a placeholder inside a style or script block",
	"quotes": "a placeholder inside an HTML attribute that uses both kinds of quote mark",
}


def _placed(source):
	"""``[(start, end, context)]``, or ``MarkupRefused`` for a construct the editor cannot carry."""
	spans = constructs(source)
	masked = []
	last = 0
	for a, b in spans:
		masked.append(source[last:a].replace("\0", ""))
		masked.append("\0")
		last = b
	masked.append(source[last:].replace("\0", ""))
	contexts = _Context("".join(masked)).run()
	placed = []
	for (a, b), where in zip(spans, contexts, strict=True):
		if where == "attr" and '"' in source[a:b] and "'" in source[a:b]:
			where = "quotes"
		if where in REFUSALS:
			raise MarkupRefused(
				where,
				f"This template has {REFUSALS[where]} (line {_line(source, a)}), which the editor cannot keep "
				"in place. Edit it in the form instead.",
			)
		placed.append((a, b, where))
	return placed


# ------------------------------------------------------------------------------- labels


def _b64(text):
	return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _unb64(value):
	try:
		return base64.b64decode(value.encode("ascii"), validate=True).decode("utf-8")
	except (binascii.Error, UnicodeError, ValueError) as exc:
		raise MarkupRefused("leftover", "A placeholder came back damaged, so nothing was saved.") from exc


def _humanize(name):
	name = (name or "").strip("_")
	if name in KNOWN_NAMES:
		return KNOWN_NAMES[name]
	words = name.replace("_", " ").strip()
	return (words[:1].upper() + words[1:]) if words else "Value"


def _short(text, limit=40):
	text = " ".join(text.split())
	return text if len(text) <= limit else text[: limit - 1] + "…"


def _expr_label(node, jnodes):
	"""Words for an expression node. Returns ``(label, call_name)``."""
	if isinstance(node, jnodes.Filter) and node.node is not None:
		return _expr_label(node.node, jnodes)
	if isinstance(node, jnodes.Or):
		return _expr_label(node.left, jnodes)
	if isinstance(node, jnodes.CondExpr):
		return _expr_label(node.expr1, jnodes)
	if isinstance(node, jnodes.Name):
		return _humanize(node.name), None
	if isinstance(node, jnodes.Getattr):
		return _humanize(node.attr), None
	if isinstance(node, jnodes.Getitem) and isinstance(node.arg, jnodes.Const):
		return _humanize(str(node.arg.value)), None
	if isinstance(node, jnodes.Call):
		target = node.node
		if isinstance(target, jnodes.Getattr) and target.attr == "get" and node.args:
			first = node.args[0]
			if isinstance(first, jnodes.Const):
				return _humanize(str(first.value)), None
		if isinstance(target, jnodes.Name):
			name = target.name
			consts = [a.value for a in node.args if isinstance(a, jnodes.Const)]
			if name == "ee_sender":
				return ("Your full name" if "full" in consts else "Your first name"), name
			if name in ("ee_button", "ee_doc_button"):
				label = node.args[1] if len(node.args) > 1 else None
				words = (
					label.value if isinstance(label, jnodes.Const) and isinstance(label.value, str) else ""
				)
				return (f"Button: {_short(words, 30)}" if words else "Button"), name
			if name == "ee_date" and node.args:
				inner, _call = _expr_label(node.args[0], jnodes)
				return f"Date: {inner}", name
			if name == "ee_person" and node.args:
				inner, _call = _expr_label(node.args[0], jnodes)
				return inner, name
			if name in KNOWN_CALLS:
				return KNOWN_CALLS[name], name
			return _humanize(name.removeprefix("ee_")), name
	return None, None


def _literal(node, jnodes):
	"""``(True, value)`` for a node that is a plain value (a string, number, list or dict of them)."""
	if isinstance(node, jnodes.Const):
		return True, node.value
	if isinstance(node, (jnodes.List, jnodes.Tuple)):
		values = [_literal(item, jnodes) for item in node.items]
		return all(ok for ok, _v in values), [v for _ok, v in values]
	if isinstance(node, jnodes.Dict):
		pairs = [(_literal(p.key, jnodes), _literal(p.value, jnodes)) for p in node.items]
		ok = all(k[0] and v[0] for k, v in pairs)
		return ok, {k[1]: v[1] for k, v in pairs} if ok else None
	return False, None


def _words(expression):
	"""Words for an expression written in a statement (``project_name`` in ``{% if project_name %}``)."""
	try:
		from jinja2 import Environment, nodes

		node = Environment().parse("{{" + expression + "}}").body[0].nodes[0]
	except Exception:
		return _short(expression, 30)
	label, _call = _expr_label(node, nodes)
	return _short(label or expression, 30)


_STATEMENT = re.compile(r"^\{%[-+]?\s*(\w+)\s*(.*?)\s*[-+]?%\}$", re.S)
_EXPRESSION = re.compile(r"^\{\{[-+]?(.*?)[-+]?\}\}$", re.S)


def describe(construct):
	"""What a chip shows for ``construct``: ``{"label", "block", "call", "static", "button"}``.

	``static`` is true for a block component whose arguments are all plain values, which can be drawn
	as it will be sent; ``button`` holds ``{"url", "label", "tone"}`` for an ``ee_button`` whose
	arguments are plain strings, which the editor can change in a dialog."""
	info = {"label": _short(construct), "block": False, "call": None, "static": False, "button": None}
	if construct.startswith("{#"):
		info["label"] = "Note"
		return info
	if _RAW_START.match(construct):
		info["label"] = "Code"
		return info
	statement = _STATEMENT.match(construct)
	if statement:
		keyword, rest = statement.group(1), statement.group(2)
		if keyword == "for":
			rest = rest.split(" in ", 1)[-1]
		words = _words(rest) if keyword in ("if", "elif", "for") else ""
		info["label"] = {
			"if": f"If {words} ▸",
			"elif": f"Or if {words} ▸",
			"else": "Otherwise ▸",
			"endif": "◂ End of if",
			"for": f"For each of {words} ▸",
			"endfor": "◂ End of for each",
			"set": "Sets a value",
		}.get(keyword, "Code")
		return info
	expression = _EXPRESSION.match(construct)
	if not expression:
		return info
	try:
		from jinja2 import Environment, nodes

		tree = Environment().parse("{{" + expression.group(1) + "}}")
		node = tree.body[0].nodes[0]
	except Exception:
		return info
	label, call = _expr_label(node, nodes)
	if label:
		info["label"] = _short(label, 44)
	info["call"] = call
	info["block"] = call in BLOCK_CALLS
	if info["block"] and isinstance(node, nodes.Call) and not node.kwargs and not node.dyn_args:
		values = [_literal(arg, nodes) for arg in node.args]
		info["static"] = all(ok for ok, _v in values) and call not in ("ee_doc_button", "ee_visit_billing")
		if call == "ee_button" and info["static"]:
			args = [v for _ok, v in values]
			if 2 <= len(args) <= 3 and all(isinstance(a, str) for a in args):
				info["button"] = {
					"url": args[0],
					"label": args[1],
					"tone": args[2] if len(args) == 3 else "primary",
				}
	return info


# ------------------------------------------------------------------------------- source to editor


def _chip(construct, number, info):
	classes = "eedit-chip eedit-chip-block" if info["block"] else "eedit-chip"
	extra = ""
	if info["button"]:
		extra = f' data-eedit-button="{_b64(json.dumps(info["button"]))}"'
	return (
		f'<span class="{classes}" contenteditable="false" data-ee="{_b64(construct)}" '
		f'data-eedit-id="{number}"{extra} title="{html.escape(_short(construct, 120))}">'
		f"{html.escape(info['label'])}</span>"
	)


def to_design(source, preview=None):
	"""The editor's markup for ``source``: ``{"html", "previews", "chips"}``.

	``previews`` maps a chip's ``data-eedit-id`` to the HTML its component draws, for the block
	components ``preview(construct)`` can draw (a callable; ``None`` draws none). The page puts each in
	the chip's shadow root, so it is seen but never becomes part of what is saved."""
	source = source or ""
	out = []
	previews = {}
	last = 0
	number = 0
	for a, b, where in _placed(source):
		out.append(source[last:a])
		construct = source[a:b]
		if where == "data":
			number += 1
			info = describe(construct)
			out.append(_chip(construct, number, info))
			if info["static"] and preview:
				drawn = preview(construct)
				if drawn:
					previews[str(number)] = drawn
		elif where == "attr":
			out.append(TOKEN_OPEN + _b64(construct) + TOKEN_CLOSE)
		else:
			out.append(construct)
		last = b
	out.append(source[last:])
	return {"html": "".join(out), "previews": previews, "chips": number}


# ------------------------------------------------------------------------------- editor to source

_ATTR = r"""(?:\s+[^\s"'>/=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)"""
_CHIP = re.compile(r"<span\b(?P<attrs>" + _ATTR + r"*)\s*>(?P<text>[^<]*)</span\s*>", re.I)
_DATA_EE = re.compile(r"""\sdata-ee\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.I)
_TOKEN = re.compile(TOKEN_OPEN + r"([A-Za-z0-9+/=]*)" + TOKEN_CLOSE)
#: One pass over the markup: a comment (left exactly as it is), or a start or end tag with its
#: attributes, quoted values and all, so a ``<b`` inside an attribute value is never taken for a tag.
_TAG_OR_COMMENT = re.compile(
	r"(?P<comment><!--.*?-->)|<(?P<end>/)?(?P<name>[A-Za-z][A-Za-z0-9-]*)(?P<attrs>"
	+ _ATTR
	+ r"*)\s*(?P<slash>/?)>",
	re.S,
)
_ONE_ATTR = re.compile(r"""\s+([^\s"'>/=]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'=<>`]+))?""")
_RENAMED = {"b": "strong", "i": "em"}
_LIFTED = re.compile("\x00(\\d+)\x00")
#: A chip's class attribute (``eedit-chip`` as a class of its own), counted before the tags are tidied.
_CHIP_CLASS = re.compile(r"""\sclass\s*=\s*(?:"[^"]*?|'[^']*?)(?<=["'\s])eedit-chip(?=["'\s])""", re.I)
#: The start of a construct, which the editor's own text must never hold: what a person types is words.
_CONSTRUCT_START = re.compile(r"\{[{%#]")
_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _tidy_tag(match):
	"""A tag as it is saved: ``<b>``/``<i>`` written as ``<strong>``/``<em>`` (what the Desk's editor
	writes), and without the editor's own attributes (``contenteditable``, ``data-eedit-*``) and classes
	(``eedit-*``). Every other attribute is kept as the browser wrote it; a comment is not touched."""
	if match.group("comment"):
		return match.group(0)
	name = match.group("name")
	renamed = _RENAMED.get(name.lower(), name)
	if match.group("end"):
		return f"</{renamed}>" if renamed != name else match.group(0)
	attrs = match.group("attrs")
	if (
		renamed == name
		and "eedit" not in attrs
		and "contenteditable" not in attrs.lower()
		and TOKEN_OPEN not in attrs
	):
		return match.group(0)
	kept = []
	for one in _ONE_ATTR.finditer(attrs):
		attr = one.group(1).lower()
		if attr == "contenteditable" or attr.startswith("data-eedit"):
			continue
		if attr == "class" and one.group(2):
			classes = [c for c in one.group(2).strip("\"'").split() if not c.startswith(EDITOR_CLASS)]
			if classes:
				kept.append(f' class="{" ".join(classes)}"')
			continue
		if one.group(2) and TOKEN_OPEN in one.group(2):
			kept.append(f" {one.group(1)}={_requote(one.group(2))}")
			continue
		kept.append(one.group(0))
	return f"<{renamed}{''.join(kept)}{match.group('slash')}>"


def _requote(value):
	"""An attribute value holding placeholders, quoted so the placeholders can go back in.

	A browser writes every attribute in double quotes, so ``title='{{ "a" }}'`` comes back from the
	editor as ``title="…"``, and putting the placeholder back would end the attribute at its first
	``"``. The value is quoted with whichever mark no placeholder in it uses; the browser escapes its
	own text, so only a quote mark of the other kind needs writing as an entity."""
	quoted = value[:1] in "\"'" and value[-1:] == value[:1] and len(value) > 1
	quote = value[0] if quoted else '"'
	inner = value[1:-1] if quoted else value
	inside = "".join(_unb64(t) for t in _TOKEN.findall(inner))
	if quote in inside:
		quote = "'" if quote == '"' else '"'
		if quote in inside:
			raise MarkupRefused(
				"attr",
				"A placeholder inside a link or picture uses both kinds of quote mark, so it cannot be saved.",
			)
	return quote + inner.replace(quote, "&#39;" if quote == "'" else "&quot;") + quote


def to_source(markup):
	"""The template source for the editor's markup: tags tidied (``_tidy_tag``), then every chip and
	token replaced by the construct it carries. The constructs go in last, so nothing done to the markup
	can reach inside one. Raises ``MarkupRefused("leftover")`` if anything of the editor's is still
	there before they go in, because a chip that could not be put back is a placeholder lost, and
	``MarkupRefused("braces")`` if the words themselves hold ``{{``, ``{%`` or ``{#``: a template would
	read what the person typed as code."""
	text = markup or ""
	if "\x00" in text:
		raise MarkupRefused("leftover", "The edited email has characters the editor cannot save.")
	chips = len(_CHIP_CLASS.findall(text))
	text = _TAG_OR_COMMENT.sub(_tidy_tag, text)
	lifted = []

	def lift(construct):
		lifted.append(construct)
		return f"\x00{len(lifted) - 1}\x00"

	def chip(match):
		found = _DATA_EE.search(match.group("attrs"))
		if not found:
			return match.group(0)
		return lift(_unb64(html.unescape(next(g for g in found.groups() if g is not None))))

	text = _CHIP.sub(chip, text)
	from_chips = len(lifted)
	text = _TOKEN.sub(lambda m: lift(_unb64(m.group(1))), text)
	# A chip that lost its data-ee would come back as its label, the placeholder gone without a trace
	# once its classes are tidied away; so the chips are counted before the tidying and after the lift.
	if from_chips != chips or any(
		left in text for left in ("data-ee", TOKEN_OPEN, TOKEN_CLOSE, EDITOR_CLASS)
	):
		raise MarkupRefused(
			"leftover",
			"The editor could not put every placeholder back, so nothing was saved. Reload the page and "
			"try the change again.",
		)
	if _CONSTRUCT_START.search(_COMMENT.sub("", text)):
		raise MarkupRefused(
			"braces",
			"The email's text has {{, {% or {#, which a template reads as the start of a placeholder. Use "
			"Insert to add a placeholder, or write it another way.",
		)
	return _LIFTED.sub(lambda m: lifted[int(m.group(1))], text)


def added(stored, returned):
	"""The constructs in ``returned`` that ``stored`` does not have, in order, each once."""
	before = set(construct_texts(stored))
	out = []
	for construct in construct_texts(returned):
		if construct not in before and construct not in out:
			out.append(construct)
	return out


# ------------------------------------------------------------------------------- same meaning


class _Canon(HTMLParser):
	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.items = []
		self._text = []

	def _flush(self):
		text = " ".join("".join(self._text).split())
		if text:
			self.items.append(("text", text))
		self._text = []

	@staticmethod
	def _name(tag):
		return {"b": "strong", "i": "em"}.get(tag, tag)

	def handle_starttag(self, tag, attrs):
		self._flush()
		tag = self._name(tag)
		if tag == "tbody":
			return
		kept = tuple(sorted((k, " ".join((v or "").split())) for k, v in attrs))
		self.items.append(("start", tag, kept))

	def handle_startendtag(self, tag, attrs):
		self.handle_starttag(tag, attrs)

	def handle_endtag(self, tag):
		tag = self._name(tag)
		if tag in VOID or tag in OPTIONAL_END:
			return
		self._flush()
		self.items.append(("end", tag))

	def handle_data(self, data):
		self._text.append(data)

	def handle_comment(self, data):
		self._flush()
		self.items.append(("comment", data))

	def close(self):
		super().close()
		self._flush()


def canonical(source):
	"""``source`` as a list of what a reader of it would see: tags with their attributes, text with
	its spaces run together, comments. Two sources with the same list show the same email."""
	parser = _Canon()
	parser.feed(source or "")
	parser.close()
	return parser.items


def same_meaning(stored, returned):
	"""``(True, None)`` when ``returned`` (the source the editor's markup turns back into) shows what
	``stored`` shows, with every construct byte for byte; else ``(False, why)``."""
	if construct_texts(stored) != construct_texts(returned):
		return False, "a placeholder would come back changed"
	a, b = canonical(stored), canonical(returned)
	if a == b:
		return True, None
	for x, y in zip(a, b, strict=False):
		if x != y:
			return False, f"the layout would change near {_short(str(x[1:]), 60)}"
	return False, "the layout would change at its end"


# ------------------------------------------------------------------------------- what may be saved

_DATA_URL = re.compile(r"""\ssrc\s*=\s*["']?\s*(?:data|blob):""", re.I)
_HREF = re.compile(r"""\shref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.I)
_SCRIPT_SCHEMES = ("javascript:", "vbscript:", "data:")
_UNSAFE_IN_SANITIZED = re.compile(r"[<>&]")


def _script_link(value):
	"""Whether a link runs code when clicked. Read as a browser reads it: entities decoded, and the
	spaces and control characters a browser skips inside a scheme taken out."""
	plain = "".join(ch for ch in html.unescape(value) if ch > " ").lower()
	return plain.startswith(_SCRIPT_SCHEMES)


def problems(source, sanitized):
	"""Why ``source`` must not be saved, as sentences (empty when it may be).

	``sanitized`` is true for a field frappe cleans on every save (Text Editor, HTML Editor). Its
	cleaner writes ``<``, ``>`` and ``&`` in text as entities, so a placeholder holding one of them
	would be saved broken. A picture written into the email itself (``data:`` or ``blob:``) is refused
	because mail providers block it; pictures are uploaded instead. So is a ``javascript:``,
	``vbscript:`` or ``data:`` link, which a reader's mail program would either block or run."""
	found = []
	if _DATA_URL.search(source or ""):
		found.append("A picture was pasted into the email itself. Use Insert picture to upload it instead.")
	for match in _HREF.finditer(source or ""):
		if _script_link(next(g for g in match.groups() if g is not None)):
			found.append(
				"A link in the email runs code instead of opening a page. Remove it or link to a page."
			)
			break
	if sanitized:
		for construct in construct_texts(source):
			if _UNSAFE_IN_SANITIZED.search(construct):
				found.append(
					f"The placeholder {_short(construct, 60)} contains <, > or &, which this field rewrites when "
					"it is saved."
				)
	return found


# ------------------------------------------------------------------------------- new chips


def jinja_string(value):
	"""``value`` as a Jinja string literal that a sanitized field cannot damage: ``<``, ``>`` and ``&``
	are written as ``\\u003c``-style escapes, which Jinja reads back as the characters themselves."""
	literal = json.dumps(str(value), ensure_ascii=False)
	return literal.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def clean_link(url):
	"""A link a person typed, as an email can carry it: ``https://``, ``http://``, ``mailto:`` or
	``tel:``, or a bare domain (``example.com/x``), which gets ``https://``. ``None`` for anything else."""
	url = (url or "").strip()
	if not url or any(ch.isspace() for ch in url) or len(url) > 2000:
		return None
	if url.lower().startswith(LINK_SCHEMES):
		return url
	if re.match(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/|$|\?|#)", url):
		return "https://" + url
	return None


def button_source(url, label, tone="primary"):
	"""``{{ ee_button(...) }}`` for a button a person made in the editor. Refuses an empty label, a long
	one, or a link that is not a web, email or phone link."""
	label = " ".join((label or "").split())
	link = clean_link(url)
	if not label or len(label) > MAX_LABEL:
		raise MarkupRefused("bad", f"A button needs words, at most {MAX_LABEL} characters.")
	if not link:
		raise MarkupRefused("bad", "A button needs a web address (https://…), an email or a phone link.")
	args = [jinja_string(link), jinja_string(label)]
	if tone and tone != "primary":
		if not FIELDNAME.match(tone):
			raise MarkupRefused("bad", "That button style is not one the emails have.")
		args.append(jinja_string(tone))
	return "{{ ee_button(" + ", ".join(args) + ") }}"


def field_source(fieldname, fieldtype=None):
	"""A record field as a placeholder that prints nothing when the field is empty. A date is written
	as a person writes one (``ee_date``)."""
	if not FIELDNAME.match(fieldname or ""):
		raise MarkupRefused("bad", "That is not a field name.")
	if fieldtype in ("Date", "Datetime"):
		return "{{ ee_date(" + fieldname + ") }}"
	return "{{ " + fieldname + ' or "" }}'
