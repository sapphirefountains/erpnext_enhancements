"""Bench-free tests for ``scripts/check_staff_names.py``, the guard that keeps staff names out.

The guard compares salted SHA-256 digests, so a bug in it fails quietly: a normalisation
that differs between the digest it writes and the digest it reads finds nothing, forever,
and the job stays green. These tests use a made-up salt and made-up names, never the real
list, and check what has to hold for the guard to mean anything:

- a listed word is found in prose, in an email address and in a username, in any case;
- a listed two-word name is found as a pair, and its first word alone is not;
- an ``allow`` entry excuses a word only on its own paths, and a pair excuses its words only
  when they stand together;
- the committed ``staff_name_guard.json`` holds digests and nothing readable, and no ``why``
  in it names anybody.

Run: python -m unittest erpnext_enhancements.tests.test_staff_name_guard -v
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "check_staff_names.py")


def _load():
	spec = importlib.util.spec_from_file_location("check_staff_names", SCRIPT)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


guard = _load()
SALT = "unit-test-salt"
# Invented words, so this file needs no allow entry and teaches nobody the real list.
BLOCK = frozenset(guard.digest(SALT, p) for p in ("zorblax", "quillon vandermeer"))


def scan(text, path="docs/notes.md", allow=None):
	return guard.scan_text(text, path, SALT, BLOCK, allow or {})


class DigestTests(unittest.TestCase):
	def test_case_spacing_and_punctuation_do_not_change_the_digest(self):
		self.assertEqual(guard.digest(SALT, "Quillon  VANDERMEER!"), guard.digest(SALT, "quillon vandermeer"))

	def test_the_salt_is_part_of_the_digest(self):
		self.assertNotEqual(guard.digest(SALT, "zorblax"), guard.digest("another-salt", "zorblax"))


class ScanTests(unittest.TestCase):
	def test_a_listed_word_is_found_in_prose_addresses_and_usernames(self):
		text = "Ask Zorblax.\nzorblax.smith@example.com\nuser zorblax_erp\nZORBLAX"
		self.assertEqual([n for n, _w in scan(text)], [1, 2, 3, 4])

	def test_a_name_after_an_escape_in_source_is_found(self):
		# A recipients list written as one string: the backslash-n is a separator, so the
		# word after it is "zorblax", not "nzorblax".
		self.assertEqual(scan(r'recipients="a@x.com\nzorblax@x.com"'), [(1, "zorblax")])
		self.assertEqual(scan(r"col\tZorblax"), [(1, "zorblax")])

	def test_a_word_inside_a_longer_word_is_not_found(self):
		self.assertEqual(scan("zorblaxian zorblaxes"), [])

	def test_a_listed_pair_is_found_and_its_first_word_alone_is_not(self):
		self.assertEqual(scan("signed by Quillon Vandermeer today"), [(1, "quillon vandermeer")])
		self.assertEqual(scan("Quillon signed it"), [])

	def test_a_pair_broken_across_lines_is_two_unlisted_words(self):
		# The documented limit: the scan is per line. A pair wrapped at the margin is
		# not found, which is why the cleanup rejoined every wrapped name it touched.
		self.assertEqual(scan("Quillon\nVandermeer"), [])


class AllowTests(unittest.TestCase):
	def setUp(self):
		self.allow = {
			guard.digest(SALT, "zorblax station"): ["data/*.json"],
			guard.digest(SALT, "quillon vandermeer"): ["templates/contract.html"],
		}

	def test_an_allowed_pair_excuses_its_listed_word_on_its_own_paths(self):
		self.assertEqual(scan("ZORBLAX STATION", "data/stations.json", self.allow), [])

	def test_the_same_pair_is_found_on_any_other_path(self):
		self.assertEqual(scan("ZORBLAX STATION", "docs/stations.md", self.allow), [(1, "zorblax")])

	def test_the_word_alone_is_still_found_on_the_allowed_path(self):
		self.assertEqual(scan("ask zorblax", "data/stations.json", self.allow), [(1, "zorblax")])

	def test_an_allowed_listed_pair_excuses_the_pair(self):
		self.assertEqual(scan("Attention: Quillon Vandermeer", "templates/contract.html", self.allow), [])
		self.assertEqual(
			scan("Attention: Quillon Vandermeer", "docs/x.md", self.allow), [(1, "quillon vandermeer")]
		)

	def test_a_star_path_allows_anywhere(self):
		allow = {guard.digest(SALT, "zorblax"): ["*"]}
		self.assertEqual(scan("zorblax", "any/where.py", allow), [])


class ConfigTests(unittest.TestCase):
	def setUp(self):
		with open(guard.CONFIG, encoding="utf-8") as fh:
			self.raw = json.load(fh)
		self.salt, self.block, self.allow, self.skip = guard.load_config()

	def test_it_holds_digests_not_names(self):
		self.assertTrue(self.salt)
		self.assertTrue(self.block, "an empty list passes every file")
		hexdigest = re.compile(r"[0-9a-f]{64}")
		for value in list(self.block) + [e["digest"] for e in self.raw.get("allow", [])]:
			self.assertRegex(value, hexdigest)

	def test_every_allow_entry_says_where_and_why(self):
		for entry in self.raw.get("allow", []):
			with self.subTest(digest=entry["digest"][:12]):
				self.assertTrue(entry["paths"], "an entry with no paths allows nothing")
				self.assertTrue(entry.get("why", "").strip(), "say why the word is not staff")

	def test_no_why_names_anybody(self):
		# The one free-text field in the file is checked against the list itself.
		for entry in self.raw.get("allow", []):
			with self.subTest(digest=entry["digest"][:12]):
				self.assertEqual(guard.scan_text(entry["why"], "why", self.salt, self.block, {}), [])

	def test_digest_mode_prints_the_digest_an_allow_entry_needs(self):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			self.assertEqual(guard.main(["--digest", "Zorblax Station"]), 0)
		self.assertEqual(out.getvalue().strip(), guard.digest(self.salt, "zorblax station"))


class MainTests(unittest.TestCase):
	def test_a_file_with_a_listed_name_fails_and_a_clean_one_passes(self):
		with tempfile.TemporaryDirectory() as tmp:
			os.makedirs(os.path.join(tmp, "scripts"))
			config = os.path.join(tmp, "scripts", "staff_name_guard.json")
			with open(config, "w", encoding="utf-8") as fh:
				json.dump({"salt": SALT, "block": sorted(BLOCK), "allow": []}, fh)
			for name, body in (("dirty.md", "Thanks, Zorblax.\n"), ("clean.md", "Thanks, the CEO.\n")):
				with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
					fh.write(body)
			old = guard.ROOT, guard.CONFIG
			guard.ROOT, guard.CONFIG = tmp, config
			try:
				with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
					self.assertEqual(guard.main(["dirty.md"]), 1)
					self.assertEqual(guard.main(["clean.md"]), 0)
			finally:
				guard.ROOT, guard.CONFIG = old


if __name__ == "__main__":
	unittest.main()
