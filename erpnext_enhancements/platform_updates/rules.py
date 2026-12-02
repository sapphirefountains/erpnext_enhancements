# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The decisions behind a Platform Update record, with no frappe import, so the bench-free tests
can hold them.

``infra/upstream_auto.py`` (in Cloud Build) decides whether to install; this module decides what
the record on the site says about it: its name, which status it takes, which fields a run may
write, when ERPNext emails, and what the email's subject says. The status spellings are shared
with ``upstream_auto.py`` and with the DocType's Select options, and
``tests/test_platform_updates.py`` holds the three equal.
"""

from __future__ import annotations

import re

MARKER = "UPSTREAM-AUTO-JSON "

WAITING = "Waiting for Approval"
APPROVED = "Approved"
QUEUED = "Queued"
RUNNING = "Running"
SUCCEEDED = "Succeeded"
FAILED = "Failed"
SKIPPED = "Skipped"
DRY_RUN = "Dry Run"
STATUSES = (WAITING, APPROVED, QUEUED, RUNNING, SUCCEEDED, FAILED, SKIPPED, DRY_RUN)

#: A record in one of these stops every later automatic run until a person presses Retry or Skip.
BLOCKING = (FAILED, RUNNING)
#: What Approve may move on from.
APPROVABLE = (WAITING, QUEUED, DRY_RUN)
#: What Retry and Skip may move on from (Skip also from APPROVABLE and APPROVED).
RETRYABLE = (FAILED, RUNNING)
#: A run is emailed when it moves into one of these (a dry run is emailed every time).
EMAIL_ON = (WAITING, SUCCEEDED, FAILED)
#: Still open: a later install of an equal or newer pair makes these Skipped.
OPEN = (WAITING, APPROVED, QUEUED, DRY_RUN)

#: Platform Update Settings.test_policy's options, in the same words infra/upstream_auto.py uses.
TEST_HOLD = "Hold prod until test is updated"
TEST_SKIP = "Go to prod without test"

#: The settings the automation reads, as infra/upstream_auto.py reads them from `state`.
POLICY_FIELDS = (
	"enabled",
	"approve_each",
	"hold_flagged",
	"test_policy",
	"soak_days",
	"pin_frappe",
	"pin_erpnext",
	"window_start",
	"window_end",
)
CHECK_FIELDS = ("enabled", "approve_each", "hold_flagged")

#: The fields a run may write on its record. Everything else (status, the pair, the approval and
#: the log) has its own rule below.
RUN_FIELDS = (
	"preflight_report",
	"flagged",
	"hold_reason",
	"test_result",
	"prod_result",
	"result",
	"health",
	"backup_dir",
	"previous_commits",
	"build_id",
	"build_url",
)
PAIR_FIELDS = ("frappe_from", "frappe_to", "erpnext_from", "erpnext_to")

TAG_RE = re.compile(r"^v16\.(\d+)\.(\d+)$")
#: The only link a run may put on its record, and so in the email: a Cloud Build console page, as
#: infra/upstream_auto.py's build_url makes it. Whoever can run the record step (the deploy account,
#: through bench-run) could otherwise mail any link from ERPNext (v1.871.0).
BUILD_URL_RE = re.compile(r"https://console\.cloud\.google\.com/cloud-build/builds[^\s\"'<>]*")
LOG_MAX_CHARS = 60000
TEXT_MAX_CHARS = 60000


def version(tag: str) -> tuple[int, int, int]:
	match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", (tag or "").strip())
	if not match:
		raise ValueError(f"not a version: {tag!r}")
	return tuple(int(part) for part in match.groups())


def clean_pair(pair: dict) -> dict:
	"""The four tags of a pair, each a v16 release tag, and never a move to a lower version."""
	pair = pair or {}
	out = {}
	for field in PAIR_FIELDS:
		value = str(pair.get(field) or "").strip()
		if not TAG_RE.match(value):
			raise ValueError(f"{field} is not a v16 release tag: {value!r}")
		out[field] = value
	for app in ("frappe", "erpnext"):
		if version(out[f"{app}_to"]) < version(out[f"{app}_from"]):
			raise ValueError(f"{app} would move down, {out[f'{app}_from']} -> {out[f'{app}_to']}")
	return out


def record_name(pair: dict) -> str:
	"""One record per release pair: `UPD-<frappe>-<erpnext>`, for example UPD-16.61.0-16.61.0."""
	return f"UPD-{pair['frappe_to'][1:]}-{pair['erpnext_to'][1:]}"


def title(pair: dict) -> str:
	return f"frappe {pair['frappe_to'][1:]} / erpnext {pair['erpnext_to'][1:]}"


def next_status(old: str, requested: str | None, dry_run: bool) -> str:
	"""The status a record takes. A dry run never moves a record a live run or a person has
	moved; it only says Dry Run on a record that has nothing else to say. Skipped is final for a
	run, with one exception: a person's Skip, or an install that overtook the record, is never undone
	by a run that was already going, unless that run failed. A failure after the update changed
	something must stop the automation and reach a person, whoever skipped the release meanwhile."""
	old = old or ""
	if dry_run:
		return DRY_RUN if old in ("", DRY_RUN) else old
	if old == SKIPPED:
		return FAILED if requested == FAILED else SKIPPED
	if not requested:
		return old or QUEUED
	if requested not in STATUSES:
		raise ValueError(f"not a status: {requested!r}")
	return requested


def run_may_write(old: str, dry_run: bool) -> bool:
	"""Whether a run's fields (report, results, build link) may land on the record. A dry run
	writes them only on a record that has nothing else to say, so it never overwrites a failed
	run's build link or the report a person approved; it adds a log line either way."""
	return not dry_run or (old or "") in ("", DRY_RUN)


def should_email(old: str, new: str, dry_run: bool) -> bool:
	if dry_run:
		return True
	return new != (old or "") and new in EMAIL_ON


def clean_fields(fields: dict) -> dict:
	"""The run fields a payload may set, as text, each cut to a length the column holds."""
	out = {}
	for key, value in (fields or {}).items():
		if key in ("started", "finished", "rerun"):
			out[key] = bool(value)
		elif key == "flagged":
			out[key] = 1 if value else 0
		elif key == "build_url":
			if isinstance(value, str) and BUILD_URL_RE.fullmatch(value):
				out[key] = value[:TEXT_MAX_CHARS]
		elif key in RUN_FIELDS and value is not None:
			out[key] = str(value)[:TEXT_MAX_CHARS]
	return out


def append_log(existing: str | None, stamp: str, line: str | None, dry_run: bool = False) -> str:
	"""One timestamped line at the end of the record's log, the oldest lines dropped past the cap."""
	if not line:
		return existing or ""
	prefix = "[dry run] " if dry_run else ""
	text = (existing or "").rstrip("\n")
	text = (text + "\n" if text else "") + f"{stamp}  {prefix}{line.strip()}"
	if len(text) > LOG_MAX_CHARS:
		text = text[-LOG_MAX_CHARS:]
		text = text[text.find("\n") + 1 :]
	return text


def superseded(pair: dict, other: dict) -> bool:
	"""Whether installing `pair` makes the open record `other` pointless: both its targets are
	at or below what is now installed."""
	try:
		return version(other["frappe_to"]) <= version(pair["frappe_to"]) and version(
			other["erpnext_to"]
		) <= version(pair["erpnext_to"])
	except (KeyError, ValueError):
		return False


def subject(status: str, pair: dict, dry_run: bool) -> str:
	moves = []
	for app in ("frappe", "erpnext"):
		if pair[f"{app}_from"] != pair[f"{app}_to"]:
			moves.append(f"{app} {pair[f'{app}_from'][1:]} -> {pair[f'{app}_to'][1:]}")
	what = ", ".join(moves) or title(pair)
	words = {
		WAITING: "waits for your approval",
		SUCCEEDED: "installed",
		FAILED: "FAILED",
		APPROVED: "approved",
		QUEUED: "queued",
		RUNNING: "running",
		SKIPPED: "skipped",
		DRY_RUN: "dry run",
	}
	text = f"Frappe/ERPNext update {words.get(status, status)}: {what}"
	return f"[dry run] {text}" if dry_run else text


def tone(status: str) -> str:
	return {SUCCEEDED: "success", FAILED: "danger", WAITING: "warning"}.get(status, "info")


def recipients(text: str | None) -> list[str]:
	"""The addresses in Platform Update Settings' notify box: one per line, or comma-separated."""
	return [part for part in re.split(r"[\s,;]+", text or "") if "@" in part]


def hms(value) -> str:
	"""A Time value as HH:MM:SS. A Single gives it as text; a timedelta prints as H:MM:SS."""
	text = str(value or "").strip()
	match = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?", text)
	if not match:
		return ""
	return f"{int(match.group(1)):02d}:{match.group(2)}:{match.group(3) or '00'}"
