#!/usr/bin/env python3
"""Fail the build when a Sapphire Fountains staff name lands in a tracked file.

This repository is public. On 2026-12-04 the operations manager decided that staff names
come out of it, replaced by roles ("the Finance & Accounting Manager", "a technician"), and
v1.876.4 did that. This check keeps them out.

**The names are not in this repository, not even here.** `staff_name_guard.json` holds
salted SHA-256 digests. Every tracked text file is split into lower-case words (`[a-z]+`, so
an email address or a username splits into its parts), each word and each pair of adjacent
words is hashed with the same salt, and a digest on the `block` list is a finding. Each
file's path is checked the same way. A binary file has only its path checked, and a text
file the check cannot read, or one over `MAX_BYTES`, fails the build rather than passing
unread.

Be honest about what that buys. The salt is public, so anybody can hash a dictionary of first
names and learn which ones are listed. The list is a few dozen common names with no context
attached, which is far less than the sentences the cleanup removed, and it needs no secret
and no repository setting, so the check runs the same on a laptop as in CI. The alternative,
a list held in a GitHub Actions secret, would hide the names fully but makes the check
unrunnable outside CI and dependent on a setting nobody can review in a pull request.

**When it fires.** Write the role instead of the name. A test needs a person: use a fictional
name (the suite uses Avery Hayes, Kurt Jewell, Lena Sutter, Piper Barlow…). If the word is not
a staff member at all (a customer contact, a place, a record that code must match by name),
add an `allow` entry: the digest of the shortest phrase that pins it down (up to four words,
such as a record name or an identifier, rather than the bare name) and the paths where it
may appear (`*` for anywhere). `--digest` prints the digest of a word or phrase, so the entry
can be written without the name ever being committed in plain text:

    python scripts/check_staff_names.py --digest "some phrase"

Usage:
    python scripts/check_staff_names.py            # scan every tracked file
    python scripts/check_staff_names.py PATH...    # scan these files only
"""

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "scripts", "staff_name_guard.json")
WORD = re.compile(r"[a-z]+")
#: A backslash escape written in source (\n, \r, \t) separates words. Without this,
#: "a@x.com\nsam@x.com" reads as the word "nsam", and a name right after it is missed.
ESCAPE = re.compile(r"\\[nrt]")
#: Far above the largest tracked file (CHANGELOG.md: 5.5 MB in December 2026, growing about
#: 1 MB a month). A text file over it is a FAILURE, never a silent skip: a file that is not
#: read cannot be clean.
MAX_BYTES = 64 * 1024 * 1024
#: An allow entry is a phrase of up to this many words, so a name inside a record name or an
#: identifier ("<name> s closed won", "<name> erpnext") can be excused exactly, rather than
#: as a bare first name that would then pass anywhere in the file.
MAX_ALLOW_WORDS = 4


def digest(salt, phrase):
	"""The salted SHA-256 of a lower-case word or space-joined phrase."""
	normal = " ".join(WORD.findall(phrase.lower()))
	return hashlib.sha256(f"{salt}\0{normal}".encode()).hexdigest()


def load_config(path=None):
	with open(path or CONFIG, encoding="utf-8") as fh:
		config = json.load(fh)
	allow = {}
	for entry in config.get("allow", []):
		allow.setdefault(entry["digest"], []).extend(entry["paths"])
	return config["salt"], frozenset(config["block"]), allow, tuple(config.get("skip_paths", []))


def _allowed(allow, key, path):
	return any(p == "*" or fnmatch.fnmatch(path, p) for p in allow.get(key, ()))


def scan_text(text, path, salt, block, allow, memo=None, first_line=1):
	"""Return [(line_number, word_or_phrase)] for every listed name in ``text``.

	A listed word or pair is excused when an allowed phrase of up to ``MAX_ALLOW_WORDS`` words
	on the same line covers it, on this path. The word check and the pair check are separate,
	so a word excused by one phrase does not excuse a listed pair that starts with it.
	"""
	memo = {} if memo is None else memo

	def h(phrase):
		value = memo.get(phrase)
		if value is None:
			value = memo[phrase] = digest(salt, phrase)
		return value

	def excused(words, start, length):
		end = start + length
		for a in range(max(0, end - MAX_ALLOW_WORDS), start + 1):
			for b in range(end, min(len(words), a + MAX_ALLOW_WORDS) + 1):
				if _allowed(allow, h(" ".join(words[a:b])), path):
					return True
		return False

	findings = []
	for number, line in enumerate(text.lower().splitlines(), first_line):
		words = WORD.findall(ESCAPE.sub(" ", line))
		for i, word in enumerate(words):
			if h(word) in block and not excused(words, i, 1):
				findings.append((number, word))
			if i + 1 < len(words):
				pair = f"{word} {words[i + 1]}"
				if h(pair) in block and not excused(words, i, 2):
					findings.append((number, pair))
	return findings


def tracked_files():
	out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode(
		"utf-8"
	)
	return [p for p in out.split("\0") if p]


def read_text(path):
	"""``(text, None)``, ``(None, "binary")``, or ``(None, reason)`` for a file that was not read.

	Binary means a NUL byte in the first 8 KiB; only its path is checked. Anything else that
	cannot be read is a reason, and ``main`` fails on it.
	"""
	full = os.path.join(ROOT, path)
	try:
		with open(full, "rb") as fh:
			head = fh.read(8192)
			if b"\0" in head:
				return None, "binary"
			if os.path.getsize(full) > MAX_BYTES:
				return None, f"over {MAX_BYTES // (1024 * 1024)} MiB, so it was not scanned"
			raw = head + fh.read()
	except OSError as exc:
		return None, f"could not be read ({exc.strerror or exc})"
	return raw.decode("utf-8", errors="replace"), None


def main(argv):
	if argv[:1] == ["--digest"]:
		salt = load_config()[0]
		for phrase in argv[1:]:
			print(digest(salt, phrase))
		return 0
	salt, block, allow, skip = load_config()
	paths = [p.replace("\\", "/") for p in argv] or tracked_files()
	memo = {}
	total = unread = binary = 0
	for path in paths:
		if path == "scripts/staff_name_guard.json" or any(fnmatch.fnmatch(path, s) for s in skip):
			continue
		# The path is checked too: a file can be named after somebody.
		for _line, word in scan_text(path, path, salt, block, allow, memo):
			total += 1
			print(f"{path}: a staff name in the file's path ({word!r}): rename it to the role")
		text, reason = read_text(path)
		if reason == "binary":
			binary += 1
			continue
		if reason:
			unread += 1
			print(f"{path}: {reason}. A file the check does not read is not clean.")
			continue
		for number, word in scan_text(text, path, salt, block, allow, memo):
			total += 1
			print(
				f"{path}:{number}: a staff name ({word!r}): write the role instead (see {os.path.basename(__file__)})"
			)
	if total or unread:
		print(
			f"\n{total} staff name(s) found and {unread} file(s) not read. This repository is public.",
			file=sys.stderr,
		)
		return 1
	print(f"No staff names in {len(paths)} tracked files ({binary} binary: path checked only).")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
