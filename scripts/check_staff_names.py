#!/usr/bin/env python3
"""Fail the build when a Sapphire Fountains staff name lands in a tracked file.

This repository is public. On 2026-12-04 the operations manager decided that staff names
come out of it, replaced by roles ("the AP/AR lead", "a technician"), and v1.876.4 did that.
This check keeps them out.

**The names are not in this repository, not even here.** `staff_name_guard.json` holds
salted SHA-256 digests. Every tracked text file is split into lower-case words (`[a-z]+`, so
an email address or a username splits into its parts), each word and each pair of adjacent
words is hashed with the same salt, and a digest on the `block` list is a finding.

Be honest about what that buys. The salt is public, so anybody can hash a dictionary of first
names and learn which ones are listed. The list is a few dozen common names with no context
attached, which is far less than the sentences the cleanup removed, and it needs no secret
and no repository setting, so the check runs the same on a laptop as in CI. The alternative,
a list held in a GitHub Actions secret, would hide the names fully but makes the check
unrunnable outside CI and dependent on a setting nobody can review in a pull request.

**When it fires.** Write the role instead of the name. A test needs a person: use a fictional
name (the suite uses Avery Hayes, Kurt Jewell, Lena Sutter, Piper Barlow…). If the word is not
a staff member at all (a customer contact, a place, a record that code must match by name),
add an `allow` entry: the digest of the word or of the two-word phrase, and the paths where it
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
MAX_BYTES = 8 * 1024 * 1024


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


def scan_text(text, path, salt, block, allow, memo=None):
	"""Return [(line_number, word_or_phrase)] for every listed name in ``text``."""
	memo = {} if memo is None else memo

	def h(phrase):
		value = memo.get(phrase)
		if value is None:
			value = memo[phrase] = digest(salt, phrase)
		return value

	findings = []
	for number, line in enumerate(text.lower().splitlines(), 1):
		words = WORD.findall(ESCAPE.sub(" ", line))
		for i, word in enumerate(words):
			if h(word) in block:
				prev_pair = f"{words[i - 1]} {word}" if i else None
				next_pair = f"{word} {words[i + 1]}" if i + 1 < len(words) else None
				if _allowed(allow, h(word), path) or any(
					pair and _allowed(allow, h(pair), path) for pair in (prev_pair, next_pair)
				):
					continue
				findings.append((number, word))
			if i + 1 < len(words):
				pair = f"{word} {words[i + 1]}"
				if h(pair) in block and not _allowed(allow, h(pair), path):
					findings.append((number, pair))
	return findings


def tracked_files():
	out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode(
		"utf-8"
	)
	return [p for p in out.split("\0") if p]


def read_text(path):
	full = os.path.join(ROOT, path)
	try:
		if os.path.getsize(full) > MAX_BYTES:
			return None
		with open(full, "rb") as fh:
			raw = fh.read()
	except OSError:
		return None
	if b"\0" in raw[:8192]:
		return None
	return raw.decode("utf-8", errors="replace")


def main(argv):
	if argv[:1] == ["--digest"]:
		salt = load_config()[0]
		for phrase in argv[1:]:
			print(digest(salt, phrase))
		return 0
	salt, block, allow, skip = load_config()
	paths = [p.replace("\\", "/") for p in argv] or tracked_files()
	memo = {}
	total = 0
	for path in paths:
		if path == "scripts/staff_name_guard.json" or any(fnmatch.fnmatch(path, s) for s in skip):
			continue
		text = read_text(path)
		if text is None:
			continue
		for number, word in scan_text(text, path, salt, block, allow, memo):
			total += 1
			print(
				f"{path}:{number}: a staff name ({word!r}): write the role instead (see {os.path.basename(__file__)})"
			)
	if total:
		print(f"\n{total} staff name(s) found in tracked files. This repository is public.", file=sys.stderr)
		return 1
	print(f"No staff names in {len(paths)} tracked files.")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
