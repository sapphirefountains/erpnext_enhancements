# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Text for Google Chat: its own light markup, its length limit, and the live checklist.

Chat formats ``*bold*``, ``_italic_``, ``~strike~``, inline and fenced code, and links written
``<url|text>``. It does not render Markdown headings, ``**bold**`` or ``[text](url)`` from an app. The
system prompt asks Claude to write Chat's markup; :func:`to_chat_text` converts the Markdown habits
that get through anyway. All of it is pure, and ``tests/test_claude_chat.py`` drives it.
"""

import re

from erpnext_enhancements.claude_chat import constants as c

_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
_BULLET = re.compile(r"^(\s*)[-*]\s+", re.MULTILINE)
_FENCE = re.compile(r"(```.*?```)", re.DOTALL)


def to_chat_text(text):
	"""Claude's answer with Markdown links, bold, headings and bullets turned into Chat's markup.

	Fenced code is left exactly as written."""
	parts = _FENCE.split(text or "")
	out = []
	for i, part in enumerate(parts):
		if i % 2:  # a fenced block
			out.append(part)
			continue
		part = _LINK.sub(lambda m: f"<{m.group(2)}|{m.group(1)}>", part)
		part = _HEADING.sub(lambda m: f"*{m.group(1).strip('*').strip()}*", part)
		part = _BOLD.sub(lambda m: f"*{m.group(1)}*", part)
		part = _BULLET.sub(lambda m: f"{m.group(1)}• ", part)
		out.append(part)
	return "".join(out).strip()


def split_message(text, limit=c.MESSAGE_LIMIT):
	"""``text`` cut into pieces no longer than ``limit``, at a paragraph, then a line, then a space."""
	text = (text or "").strip()
	pieces = []
	while len(text) > limit:
		cut = text.rfind("\n\n", 0, limit)
		if cut < limit // 3:
			cut = text.rfind("\n", 0, limit)
		if cut < limit // 3:
			cut = text.rfind(" ", 0, limit)
		if cut < limit // 3:
			cut = limit
		pieces.append(text[:cut].rstrip())
		text = text[cut:].lstrip()
	if text:
		pieces.append(text)
	return pieces or [""]


def checklist(steps, heading="_Working on it…_"):
	"""The live message while Claude works: a heading and one line per step.

	``steps`` is a list of ``(state, label)``; state is "running", "done" or "failed"."""
	marks = {"running": "◌", "done": "✓", "failed": "✗"}
	lines = [heading]
	for state, label in steps[-12:]:
		lines.append(f"{marks.get(state, '•')} {label}")
	if len(steps) > 12:
		lines.insert(1, f"_…and {len(steps) - 12} earlier steps_")
	return "\n".join(lines)


def footer(steps):
	"""One short italic line under the answer naming what Claude looked at, or an empty string."""
	done = [label for state, label in steps if state == "done"]
	if not done:
		return ""
	shown = done[:4]
	more = len(done) - len(shown)
	line = " · ".join(shown) + (f" · {more} more" if more else "")
	return f"_Checked: {line}_"


_VERBS = {
	"get_document": "Opened",
	"list_documents": "Listed",
	"search_documents": "Searched",
	"search": "Searched",
	"fetch": "Opened",
	"generate_report": "Ran report",
	"report_list": "Listed reports",
	"report_requirements": "Read report filters",
	"get_doctype_info": "Read the fields of",
}


def tool_label(name, arguments):
	"""A short, plain description of a tool call for the checklist, e.g. "Opened Project PRJ-00123".

	Built from the doctype and record name only, never from free text the person typed."""
	arguments = arguments if isinstance(arguments, dict) else {}
	doctype = _clean(arguments.get("doctype") or arguments.get("report_name") or "")
	record = _clean(arguments.get("name") or arguments.get("id") or "")
	verb = _VERBS.get(name)
	if verb and doctype and record and name in ("get_document", "fetch"):
		return f"{verb} {doctype} {record}"
	if verb and doctype:
		return f"{verb} {doctype}"
	if verb:
		return verb
	return (name or "tool").replace("_", " ").capitalize()


def _clean(value):
	value = str(value or "").replace("\n", " ").strip()
	return value[:60]
