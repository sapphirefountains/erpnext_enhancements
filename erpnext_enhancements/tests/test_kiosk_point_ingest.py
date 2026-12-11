"""The Time Kiosk's batch point ingest (``api.time_kiosk.log_geolocation_batch``): three data bugs.

1. **A retried batch was written twice.** The kiosk gave every point a ``client_id`` and resent the same
   one on a retry, but the site never stored it, so a batch whose answer was lost went in again.
   ``Time Kiosk Log`` now has a unique ``client_id``; a point whose id is already held is skipped without
   an error, answered as accepted (the sender must clear it from its queue) and counted in ``duplicates``.
   A sender with no id (every client before this one) still works, and its rows store **NULL**, never
   ``''``: a unique index lets any number of NULLs share it and lets only one empty string in.
2. **``Offline Sync`` fixes were stored and counted by nothing.** They are positions like any other: held
   to the same coordinate and accuracy checks as a ``Success`` fix, and counted in coverage, the trail,
   the live position, the sweeper's last-fix time, distance and the GPX export.
3. **An unknown ``fix_source`` became ``Watch`` without a word, and ``Background`` was unknown.**

Bench-free: the real functions are cut out of ``api/time_kiosk.py`` with ``ast`` and run over a stand-in
``frappe`` and a small fake table. The fake table models MariaDB's unique index on purpose (NULLs never
collide, a second ``''`` does, and the collation ignores case) and does **not** model Frappe's own
blank-to-NULL step on insert, so a passing test shows what *this* code puts in the column.

Run: python -m unittest erpnext_enhancements.tests.test_kiosk_point_ingest
"""

import ast
import json
import re
import shutil
import subprocess
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
TIME_KIOSK = APP / "api" / "time_kiosk.py"
SWEEPER = APP / "workforce" / "sweeper.py"
GEO_JS = APP / "public" / "js" / "kiosk" / "geo.js"
DOCTYPE_JSON = APP / "workforce" / "doctype" / "time_kiosk_log" / "time_kiosk_log.json"
GEO_HARNESS = REPO / "scripts" / "test_kiosk_geo_points.js"

EMPLOYEE = "HR-EMP-0001"
OTHER_EMPLOYEE = "HR-EMP-0002"
INTERVAL = "JI-0001"
OTHER_INTERVAL = "JI-0002"
KIOSK_OFFLINE = "erpnext_enhancements.workforce.kiosk_offline"


class UniqueValidationError(Exception):
	"""``frappe.UniqueValidationError``."""


class _Store:
	"""Time Kiosk Log, with the unique index on ``client_id`` the way MariaDB keeps it."""

	def __init__(self):
		self.rows = []

	def collides(self, client_id):
		if client_id is None:  # NULLs never collide
			return False
		wanted = str(client_id).lower()  # utf8mb4_unicode_ci: case does not matter
		return any(r.get("client_id") is not None and str(r["client_id"]).lower() == wanted for r in self.rows)


STATE = {}


class _Doc:
	def __init__(self, values):
		self.values = dict(values)

	def insert(self, ignore_permissions=False):
		if STATE["race"] and self.values.get("client_id") is not None:
			# Somebody else's request stored this id between our look-up and this insert.
			STATE["messages"].append("Client ID must be unique")
			raise UniqueValidationError("Time Kiosk Log")
		if STATE["store"].collides(self.values.get("client_id")):
			STATE["messages"].append("Client ID must be unique")
			raise UniqueValidationError("Time Kiosk Log")
		if self.values["log_status"] == "Error":  # a row the fake cannot take, to prove one bad point is alone
			raise ValueError("fake insert failure")
		STATE["store"].rows.append(self.values)


class _Db:
	def has_column(self, doctype, column):
		if doctype.startswith("tab"):  # the real one prefixes "tab" itself and raises on an unknown table
			raise AssertionError(f"has_column takes a DocType, not a table name: {doctype!r}")
		STATE["has_column_calls"].append((doctype, column))
		return STATE["has_column"]

	def exists(self, doctype, filters):
		return doctype == "Job Interval" and (filters["name"], filters["employee"]) in {
			(INTERVAL, EMPLOYEE),
			(OTHER_INTERVAL, OTHER_EMPLOYEE),
		}


def _get_all(doctype, filters=None, pluck=None, **kwargs):
	STATE["get_all_calls"].append((doctype, filters, pluck))
	if doctype != "Time Kiosk Log":
		raise AssertionError(doctype)
	if "log_status" in (filters or {}):
		return []
	assert list(filters) == ["client_id"] and filters["client_id"][0] == "in", filters
	wanted = {str(i).lower() for i in filters["client_id"][1]}
	return [r["client_id"] for r in STATE["store"].rows if r.get("client_id") and r["client_id"].lower() in wanted]


def _frappe():
	frappe = types.ModuleType("frappe")
	frappe.db = _Db()
	frappe.get_all = _get_all
	frappe.get_doc = lambda values: _Doc(values)
	frappe.whitelist = lambda *a, **k: (lambda fn: fn)
	frappe.log_error = lambda *a, **k: STATE["errors"].append(k.get("message") or (a[0] if a else ""))
	frappe.clear_last_message = lambda: STATE["messages"].pop()
	frappe.throw = lambda message, *a, **k: (_ for _ in ()).throw(RuntimeError(message))
	frappe.session = types.SimpleNamespace(user="tech@example.com")
	frappe.UniqueValidationError = UniqueValidationError
	frappe.PermissionError = PermissionError
	return frappe


def _cint(value):
	try:
		return int(float(value or 0))
	except (TypeError, ValueError):
		return 0


def _flt(value):
	return float(value or 0)


def _get_datetime(value):
	if isinstance(value, datetime):
		return value
	return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")


def _parse_timestamp(ts):
	return _get_datetime(ts) if ts else None


SETTINGS = {"max_batch_size": 50, "min_accuracy_m": 100, "keep_low_accuracy_fixes": 1}


def _names(tree):
	"""Top-level names the module defines: assignments and functions."""
	out = {}
	for node in tree.body:
		if isinstance(node, ast.FunctionDef):
			out[node.name] = node
		elif isinstance(node, ast.Assign):
			for target in node.targets:
				if isinstance(target, ast.Name):
					out[target.id] = node
	return out


def _cut(path, wanted, namespace):
	"""Run ``wanted`` (top-level names) of ``path`` in ``namespace``, in source order."""
	tree = ast.parse(path.read_text(encoding="utf-8"))
	defined = _names(tree)
	missing = set(wanted) - set(defined)
	if missing:
		raise AssertionError(f"not in {path.name}: {sorted(missing)}")
	nodes = [n for n in tree.body if any(n is defined[name] for name in wanted)]
	exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
	return namespace


INGEST_NAMES = (
	"TRACKED_STATUSES", "PRECISE_STATUSES", "POSITION_STATUSES", "FIX_SOURCES", "_FIX_SOURCE_BY_LOWER",
	"_CLIENT_ID_PATTERN", "_storable_client_id", "_client_id_column_exists", "_known_client_ids",
	"_canonical_fix_source", "_valid_coords", "_validated_interval", "log_geolocation_batch",
)


def _namespace(frappe):
	touched = STATE["touched"]
	return {
		"frappe": frappe,
		"json": json,
		"re": re,
		"_": lambda s, *a, **k: s,
		"cint": _cint,
		"flt": _flt,
		"now_datetime": lambda: datetime(2026, 12, 11, 12, 0, 0),
		"get_settings": lambda: dict(STATE["settings"]),
		"_resolve_employee": lambda claimed=None: EMPLOYEE,
		"_parse_timestamp": _parse_timestamp,
		"_touch_interval_fixes": lambda interval, count, latest: touched.append((interval, count, latest)),
		"get_datetime": _get_datetime,
	}


_SAVED = {}


def setUpModule():
	for name in (KIOSK_OFFLINE,):
		_SAVED[name] = sys.modules.get(name)


def tearDownModule():
	for name, module in _SAVED.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


class _IngestCase(unittest.TestCase):
	def setUp(self):
		STATE.clear()
		STATE.update(
			store=_Store(), race=False, messages=[], errors=[], touched=[], has_column=True,
			has_column_calls=[], get_all_calls=[], settings=dict(SETTINGS), belongs=True,
		)
		offline = types.ModuleType(KIOSK_OFFLINE)
		offline.belongs_to_session = lambda key: STATE["belongs"]
		sys.modules[KIOSK_OFFLINE] = offline
		self.frappe = _frappe()
		self.ns = _cut(TIME_KIOSK, INGEST_NAMES, _namespace(self.frappe))
		self.ingest = self.ns["log_geolocation_batch"]

	def point(self, client_id="p-1", **fields):
		point = {
			"client_id": client_id,
			"job_interval": INTERVAL,
			"timestamp": "2026-12-11 10:00:00",
			"latitude": 40.7,
			"longitude": -111.9,
			"accuracy": 10,
			"log_status": "Success",
			"fix_source": "Watch",
		}
		point.update(fields)
		if client_id is None:
			del point["client_id"]
		return point

	@property
	def rows(self):
		return STATE["store"].rows


# ---------------------------------------------------------------------------
# 1. A retry is stored once
# ---------------------------------------------------------------------------


class TestARetryIsStoredOnce(_IngestCase):
	def test_the_same_batch_twice_writes_each_point_once(self):
		batch = [self.point("a"), self.point("b", timestamp="2026-12-11 10:05:00"), self.point("c", timestamp="2026-12-11 10:10:00")]
		first = self.ingest(batch)
		self.assertEqual((first["inserted"], first["duplicates"]), (3, 0))
		second = self.ingest(batch)  # the answer was lost; the sender sends the batch again
		self.assertEqual((second["inserted"], second["duplicates"]), (0, 3))
		self.assertEqual(len(self.rows), 3)
		self.assertEqual(second["rejected"], [])

	def test_a_repeat_is_answered_as_accepted_so_the_sender_clears_its_queue(self):
		self.ingest([self.point("a")])
		second = self.ingest([self.point("a")])
		self.assertEqual(second["accepted"], ["a"])
		self.assertEqual(second["status"], "success")

	def test_a_repeat_is_not_counted_toward_the_intervals_fix_count_again(self):
		batch = [self.point("a"), self.point("b", timestamp="2026-12-11 10:05:00")]
		self.ingest(batch)
		self.ingest(batch)
		self.assertEqual(STATE["touched"], [(INTERVAL, 2, datetime(2026, 12, 11, 10, 5, 0))])

	def test_only_the_new_points_of_a_half_repeated_batch_are_written(self):
		self.ingest([self.point("a")])
		result = self.ingest([self.point("a"), self.point("b", timestamp="2026-12-11 10:05:00")])
		self.assertEqual(result["accepted"], ["a", "b"])
		self.assertEqual((result["inserted"], result["duplicates"]), (1, 1))
		self.assertEqual([r["client_id"] for r in self.rows], ["a", "b"])

	def test_the_same_id_twice_in_one_batch_is_one_row(self):
		result = self.ingest([self.point("a"), self.point("a")])
		self.assertEqual((result["inserted"], result["duplicates"]), (1, 1))
		self.assertEqual(len(self.rows), 1)

	def test_ids_are_compared_the_way_the_index_compares_them(self):
		self.ingest([self.point("ABC-1")])
		result = self.ingest([self.point("abc-1")])
		self.assertEqual((result["inserted"], result["duplicates"]), (0, 1))

	def test_a_repeat_is_recognized_before_it_is_judged(self):
		"""A point stored once stays a repeat even if the settings would refuse it now."""
		self.ingest([self.point("a", accuracy=50)])
		STATE["settings"].update(min_accuracy_m=20, keep_low_accuracy_fixes=0)
		result = self.ingest([self.point("a", accuracy=50)])
		self.assertEqual((result["accepted"], result["rejected"]), (["a"], []))

	def test_a_request_that_loses_the_race_is_a_repeat_and_shows_nobody_a_message(self):
		"""Two requests carry one point: the look-up found nothing, the insert met the index."""
		STATE["race"] = True
		result = self.ingest([self.point("a")])
		self.assertEqual((result["accepted"], result["inserted"], result["duplicates"]), (["a"], 0, 1))
		self.assertEqual(result["rejected"], [])
		self.assertEqual(STATE["messages"], [], "the 'must be unique' message was taken back")
		self.assertEqual(STATE["errors"], [], "and nothing was logged as an error")

	def test_one_bad_point_does_not_take_the_batch_with_it(self):
		result = self.ingest([self.point("a", log_status="Error"), self.point("b", timestamp="2026-12-11 10:05:00")])
		self.assertEqual(result["accepted"], ["b"])
		self.assertEqual(result["rejected"], [{"client_id": "a", "reason": "server_error"}])

	def test_the_id_is_looked_up_in_one_query_not_one_per_point(self):
		self.ingest([self.point(f"id-{n}") for n in range(10)])
		lookups = [c for c in STATE["get_all_calls"] if c[0] == "Time Kiosk Log"]
		self.assertEqual(len(lookups), 1)
		self.assertEqual(lookups[0][1]["client_id"][0], "in")

	def test_the_response_keeps_its_shape_and_adds_the_counts(self):
		result = self.ingest([self.point("a")])
		self.assertEqual(set(result), {"status", "accepted", "rejected", "inserted", "duplicates", "relabeled"})

	def test_a_batch_for_somebody_else_is_still_refused_whole(self):
		STATE["belongs"] = False
		result = self.ingest([self.point("a")], offline_key="not-mine")
		self.assertEqual(result["status"], "other_person")
		self.assertEqual(result["rejected"], [{"client_id": "a", "reason": "other_person"}])
		self.assertEqual((result["inserted"], result["duplicates"]), (0, 0))
		self.assertEqual(self.rows, [])
		self.assertEqual(STATE["get_all_calls"], [], "refused before it looked anything up")


# ---------------------------------------------------------------------------
# 1b. No id: NULL, never ''
# ---------------------------------------------------------------------------


class TestNoIdStoresNull(_IngestCase):
	def test_the_fake_index_rejects_a_second_empty_string_and_accepts_many_nulls(self):
		"""The trap, as the fake models it: if this did not hold the tests below would prove nothing."""
		store = _Store()
		store.rows.append({"client_id": ""})
		self.assertTrue(store.collides(""))
		store.rows[:] = [{"client_id": None}, {"client_id": None}]
		self.assertFalse(store.collides(None))

	def test_points_from_an_old_client_with_no_id_still_work_and_store_null(self):
		batch = [self.point(None, timestamp=f"2026-12-11 10:0{n}:00") for n in range(3)]
		result = self.ingest(batch)
		self.assertEqual((result["inserted"], result["duplicates"], result["rejected"]), (3, 0, []))
		self.assertEqual(result["accepted"], [None, None, None])
		self.assertEqual([r.get("client_id") for r in self.rows], [None, None, None])
		self.assertTrue(all("client_id" not in r for r in self.rows), "the column is not written at all")

	def test_a_second_batch_with_no_ids_is_not_skipped_and_does_not_fail(self):
		"""Without an id there is nothing to recognize, so it writes as it always did."""
		self.ingest([self.point(None)])
		result = self.ingest([self.point(None)])
		self.assertEqual((result["inserted"], result["duplicates"]), (1, 0))
		self.assertEqual(len(self.rows), 2)

	def test_an_empty_blank_or_unusable_id_is_no_id_and_never_stored_as_a_string(self):
		unusable = ["", "   ", "\t", None, 17, 0, ["x"], {"a": 1}, "x" * 141, "has space", "<b>x</b>", "ünï", "a/b", "a;b"]
		batch = [self.point(bad, timestamp=f"2026-12-11 10:{n:02d}:00") for n, bad in enumerate(unusable)]
		result = self.ingest(batch)
		self.assertEqual((result["inserted"], result["duplicates"], result["rejected"]), (len(unusable), 0, []))
		self.assertEqual(result["accepted"], unusable, "each is answered under the value the sender used")
		for row in self.rows:
			self.assertIsNone(row.get("client_id"), row)
			self.assertNotEqual(row.get("client_id"), "")

	def test_empty_ids_would_have_collided_in_the_index(self):
		"""Storing the sender's blank value as it came would fail the second point: why it is NULL."""
		store = _Store()
		store.rows.append({"client_id": ""})
		self.assertTrue(store.collides(""))

	def test_what_the_helper_makes_of_an_id(self):
		storable = self.ns["_storable_client_id"]
		self.assertEqual(storable("0f8fad5b-d9cb-469f-a165-70867728950e"), "0f8fad5b-d9cb-469f-a165-70867728950e")
		self.assertEqual(storable("  p-1.a_b:c  "), "p-1.a_b:c")
		self.assertEqual(storable("x" * 140), "x" * 140)
		self.assertIsNone(storable("x" * 141))
		for bad in ("", " ", None, 5, b"abc", "a b"):
			self.assertIsNone(storable(bad), repr(bad))

	def test_before_the_migrate_has_run_nothing_is_stored_or_skipped(self):
		"""The minutes between the new code and the migrate that adds the column."""
		STATE["has_column"] = False
		result = self.ingest([self.point("a"), self.point("a")])
		self.assertEqual((result["inserted"], result["duplicates"], result["rejected"]), (2, 0, []))
		self.assertTrue(all("client_id" not in r for r in self.rows))
		self.assertEqual(STATE["get_all_calls"], [])
		self.assertEqual(STATE["has_column_calls"], [("Time Kiosk Log", "client_id")])


# ---------------------------------------------------------------------------
# 2. Offline Sync is a fix
# ---------------------------------------------------------------------------


class TestOfflineSyncIsCounted(_IngestCase):
	def test_an_offline_fix_is_stored_as_offline_sync_and_counts_toward_its_interval(self):
		result = self.ingest([self.point("a", log_status="Offline Sync")])
		self.assertEqual(result["accepted"], ["a"])
		self.assertEqual(self.rows[0]["log_status"], "Offline Sync")
		self.assertEqual(STATE["touched"], [(INTERVAL, 1, datetime(2026, 12, 11, 10, 0, 0))])

	def test_an_offline_fix_with_bad_coordinates_is_refused_like_an_online_one(self):
		for lat, lng in ((200, 0), (None, -111.9), (40.7, ""), (0, 181)):
			STATE["store"].rows.clear()
			result = self.ingest([self.point("a", log_status="Offline Sync", latitude=lat, longitude=lng)])
			self.assertEqual(result["rejected"], [{"client_id": "a", "reason": "invalid_coords"}], (lat, lng))
			self.assertEqual(self.rows, [])

	def test_a_poor_offline_fix_is_kept_as_low_accuracy_or_refused_like_an_online_one(self):
		result = self.ingest([self.point("a", log_status="Offline Sync", accuracy=300)])
		self.assertEqual(result["accepted"], ["a"])
		self.assertEqual(self.rows[0]["log_status"], "Low Accuracy")
		STATE["settings"]["keep_low_accuracy_fixes"] = 0
		result = self.ingest([self.point("b", log_status="Offline Sync", accuracy=300)])
		self.assertEqual(result["rejected"], [{"client_id": "b", "reason": "low_accuracy"}])

	def test_a_status_with_no_position_is_stored_as_before_with_no_checks(self):
		result = self.ingest([self.point("a", log_status="Permission Denied", latitude=None, longitude=None)])
		self.assertEqual(result["accepted"], ["a"])
		self.assertEqual(self.rows[0]["log_status"], "Permission Denied")
		self.assertEqual(STATE["touched"], [], "and it is no fix, so it counts toward nothing")

	def test_offline_sync_is_in_every_set_that_decides_what_counts(self):
		ns = self.ns
		self.assertEqual(ns["TRACKED_STATUSES"], ("Success", "Offline Sync", "Low Accuracy"))
		self.assertEqual(ns["PRECISE_STATUSES"], ("Success", "Offline Sync"))
		self.assertNotIn("Low Accuracy", ns["PRECISE_STATUSES"])
		self.assertEqual(ns["POSITION_STATUSES"], ns["PRECISE_STATUSES"])


class TestTheReaders(unittest.TestCase):
	"""The readers: coverage, trail, distance and export, each driven from the real source."""

	def setUp(self):
		STATE.clear()
		STATE.update(get_all_calls=[], store=_Store(), settings=dict(SETTINGS), touched=[])
		self.frappe = _frappe()

	def run_names(self, wanted, **extra):
		namespace = _namespace(self.frappe)
		namespace.update(extra)
		return _cut(TIME_KIOSK, wanted, namespace)

	def test_coverage_and_the_history_read_ask_for_offline_sync_too(self):
		ns = self.run_names(("TRACKED_STATUSES", "_fix_times", "_history_rows"))
		ns["_fix_times"]("JI-1")
		ns["_history_rows"](EMPLOYEE, datetime(2026, 12, 11), datetime(2026, 12, 12))
		asked = [call[1]["log_status"] for call in STATE["get_all_calls"]]
		self.assertEqual(len(asked), 2)
		for condition in asked:
			self.assertEqual(condition[0], "in")
			self.assertIn("Offline Sync", condition[1])
			self.assertEqual(sorted(condition[1]), sorted(["Success", "Offline Sync", "Low Accuracy"]))

	def test_the_trail_and_the_live_position_use_the_one_list(self):
		"""``get_my_trail`` and ``get_live_positions`` filter on TRACKED_STATUSES itself."""
		source = TIME_KIOSK.read_text(encoding="utf-8")
		trail = source[source.index("def get_my_trail"):][:2000]
		self.assertIn('"log_status": ["in", list(TRACKED_STATUSES)]', trail)
		live = source[source.index("def get_live_positions"):][:3500]
		self.assertIn('"statuses": TRACKED_STATUSES', live)
		self.assertEqual(live.count("log_status in %(statuses)s"), 2)

	def test_the_sweepers_last_fix_is_the_same_list_not_a_copy_of_it(self):
		source = SWEEPER.read_text(encoding="utf-8")
		fn = source[source.index("def _latest_fix"):][:900]
		self.assertIn("from erpnext_enhancements.api.time_kiosk import TRACKED_STATUSES", fn)
		self.assertIn("log_status in %(statuses)s", fn)
		self.assertNotIn("'Success'", fn)

	def test_distance_and_gpx_count_an_offline_fix_but_not_a_low_accuracy_one(self):
		from erpnext_enhancements.workforce import tracking_health

		ns = self.run_names(
			("PRECISE_STATUSES", "STOP_RADIUS_M", "STOP_MIN_MINUTES", "_anchor", "_valid_coords", "_describe_group", "history_gpx"),
			tracking_health=tracking_health,
			haversine_m=tracking_health.haversine_m,
			_worked_seconds=lambda meta, now: 0,
			_utc_iso=lambda value: str(value),
			_xml_escape=lambda text: text,
		)
		points = [
			{"timestamp": datetime(2026, 12, 11, 10, minute, 0), "latitude": 40.70 + step * 0.01, "longitude": -111.9,
			 "accuracy": 10, "log_status": "Offline Sync"}
			for step, minute in enumerate((0, 10, 20))
		]
		settings = {"gap_minutes": 15, "tracking_enabled": True}
		window = (datetime(2026, 12, 11, 9, 0, 0), datetime(2026, 12, 11, 11, 0, 0))
		block = ns["_describe_group"]({}, points, *window, datetime(2026, 12, 11, 12, 0, 0), settings)
		self.assertEqual(block["stats"]["fix_count"], 3)
		self.assertGreater(block["stats"]["distance_m"], 2000, "three offline fixes 1.1 km apart make a path")

		poor = [dict(p, log_status="Low Accuracy") for p in points]
		block = ns["_describe_group"]({}, poor, *window, datetime(2026, 12, 11, 12, 0, 0), settings)
		self.assertEqual(block["stats"]["distance_m"], 0, "a Low Accuracy fix invents no movement")

		rows = [dict(p, job_interval="JI-1") for p in points] + [dict(poor[0], job_interval="JI-1")]
		gpx = ns["history_gpx"](rows, {}, EMPLOYEE)
		self.assertEqual(gpx.count("<trkpt"), 3)


# ---------------------------------------------------------------------------
# 3. fix_source
# ---------------------------------------------------------------------------


class TestFixSource(_IngestCase):
	def test_background_is_accepted_and_stored_as_background(self):
		result = self.ingest([self.point("a", fix_source="Background")])
		self.assertEqual(self.rows[0]["fix_source"], "Background")
		self.assertEqual((result["relabeled"], result["rejected"]), (0, []))

	def test_every_known_source_is_stored_as_itself(self):
		for n, source in enumerate(("Watch", "Heartbeat", "Catch-up", "Anchor", "Background")):
			self.ingest([self.point(f"s{n}", fix_source=source, timestamp=f"2026-12-11 10:0{n}:00")])
		self.assertEqual([r["fix_source"] for r in self.rows], ["Watch", "Heartbeat", "Catch-up", "Anchor", "Background"])

	def test_the_spelling_is_forgiven_case_and_space_but_the_stored_value_is_canonical(self):
		for n, spelled in enumerate(("background", "BACKGROUND", " Background ", "catch-up", "ANCHOR")):
			self.ingest([self.point(f"s{n}", fix_source=spelled, timestamp=f"2026-12-11 10:0{n}:00")])
		self.assertEqual(
			[r["fix_source"] for r in self.rows], ["Background", "Background", "Background", "Catch-up", "Anchor"]
		)

	def test_a_point_with_no_source_is_a_watch_fix_and_is_not_called_relabeled(self):
		for n, missing in enumerate((None, "")):
			point = self.point(f"s{n}", timestamp=f"2026-12-11 10:0{n}:00")
			point["fix_source"] = missing
			result = self.ingest([point])
			self.assertEqual(result["relabeled"], 0)
		del_point = self.point("s9", timestamp="2026-12-11 10:09:00")
		del del_point["fix_source"]
		self.assertEqual(self.ingest([del_point])["relabeled"], 0)
		self.assertEqual({r["fix_source"] for r in self.rows}, {"Watch"})

	def test_an_unrecognized_source_still_keeps_the_position_but_is_no_longer_silent(self):
		result = self.ingest(
			[self.point("a", fix_source="Gps"), self.point("b", fix_source=7, timestamp="2026-12-11 10:05:00")]
		)
		self.assertEqual(result["accepted"], ["a", "b"])
		self.assertEqual(result["relabeled"], 2)
		self.assertEqual([r["fix_source"] for r in self.rows], ["Watch", "Watch"])

	def test_the_ingest_and_the_doctype_agree_on_the_sources(self):
		meta = json.loads(DOCTYPE_JSON.read_text(encoding="utf-8"))
		field = next(f for f in meta["fields"] if f["fieldname"] == "fix_source")
		self.assertEqual(tuple(field["options"].split("\n")), self.ns["FIX_SOURCES"])
		self.assertEqual(field["default"], "Watch")


# ---------------------------------------------------------------------------
# The DocType, geo.js and the way they reach a phone
# ---------------------------------------------------------------------------


class TestTheDocType(unittest.TestCase):
	def setUp(self):
		self.meta = json.loads(DOCTYPE_JSON.read_text(encoding="utf-8"))
		self.field = next(f for f in self.meta["fields"] if f["fieldname"] == "client_id")

	def test_client_id_is_a_unique_data_field_that_can_be_empty(self):
		self.assertEqual(self.field["fieldtype"], "Data")
		self.assertEqual(self.field.get("unique"), 1)
		for never in ("default", "reqd", "not_nullable", "fetch_from", "length"):
			self.assertNotIn(never, self.field, f"{never} on a unique column breaks the NULL rule")

	def test_nobody_edits_it_and_a_duplicated_row_does_not_copy_it(self):
		self.assertEqual(self.field.get("read_only"), 1)
		self.assertEqual(self.field.get("no_copy"), 1)

	def test_it_is_in_the_field_order(self):
		self.assertIn("client_id", self.meta["field_order"])
		self.assertEqual(set(self.meta["field_order"]), {f["fieldname"] for f in self.meta["fields"]})

	def test_the_doctype_was_touched_so_a_migrate_applies_it(self):
		self.assertGreaterEqual(self.meta["modified"], "2026-12-11")

	def test_nothing_else_in_the_table_became_unique(self):
		self.assertEqual([f["fieldname"] for f in self.meta["fields"] if f.get("unique")], ["client_id"])


class TestGeoJs(unittest.TestCase):
	def test_every_buffered_point_is_given_an_id_once(self):
		source = GEO_JS.read_text(encoding="utf-8")
		build = source[source.index("function buildPoint"):][:900]
		self.assertEqual(build.count("client_id: uuid()"), 1)
		self.assertEqual(source.count("client_id: uuid()"), 1)
		self.assertIn("function uuid()", source)

	def test_geo_js_is_loaded_with_the_deploy_token_so_a_cached_copy_is_replaced(self):
		"""The only way the new file reaches a phone that already holds the old one."""
		html = (APP / "www" / "kiosk.html").read_text(encoding="utf-8")
		self.assertIn("/assets/erpnext_enhancements/js/kiosk/geo.js?v={{ deploy_version }}", html)
		worker = (APP / "www" / "kiosk-sw.js").read_text(encoding="utf-8")
		self.assertIn("'/assets/erpnext_enhancements/js/kiosk/geo.js'", worker)
		self.assertIn("{ keyPath: 'client_id' }", worker, "the worker queues each point under the id geo.js gave it")


@unittest.skipUnless(shutil.which("node"), "node is not on PATH")
class TestGeoJsInTheBrowserHarness(unittest.TestCase):
	"""Runs scripts/test_kiosk_geo_points.js: the real geo.js over a fake browser."""

	def test_the_geo_points_harness_passes(self):
		result = subprocess.run([shutil.which("node"), str(GEO_HARNESS)], capture_output=True, text=True, timeout=120)
		output = (result.stdout + result.stderr)[-4000:]
		self.assertEqual(result.returncode, 0, output)
		self.assertIn("checks passed", result.stdout, output)


if __name__ == "__main__":
	unittest.main()
