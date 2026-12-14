# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Sapphire's time clock provider for Kremio (v1.912.0; ``auto_close_end`` v1.913.0; ``sign_in_ended`` v1.920.0): an adapter, nothing more.

Kremio Connect's time clock (its ``docs/TIMECLOCK.md``, protocol "1") asks a site app for one
provider class, named in ``hooks.py``::

    kremio_time_clock = ["erpnext_enhancements.kremio_actions.time_clock.SapphireTimeClock"]

Every method here turns Kremio's models into plain values, calls the function of the same name in
``workforce/time_clock.py``, where all of Sapphire's rules are, and turns its refusals into
Kremio's: :class:`~erpnext_enhancements.workforce.time_clock.Refusal` into ``refuse(reason, ...)``
(a ``conflict`` with ``details.reason``) and ``BadInput`` into ``invalid_input``.

**Kremio Connect is optional on this site.** The import below is guarded: without Kremio Connect
the module still imports (the class is then a plain ``object`` subclass that nothing loads), and
nothing else in the app imports this module. Only Kremio Connect's provider loader reads the
``kremio_time_clock`` hook, so a site without it installs, migrates and runs exactly as before.
``kremio_connect`` is not in ``required_apps`` and must not be.

Features offered: ``pause``, ``switch``, ``summary`` and ``photos`` (the pilot's T1), and
``auto_close_end`` (v1.913.0), which needs no method. With it, Kremio Connect checks a clock-out's
order only against its own log for the person and leaves the rest to the provider, so a late
clock-out can replace the auto-close's guessed end (``workforce/time_clock._late_clock_out``). Only a
Kremio Connect that knows the feature does that (0.12.0, kremio-connect#44 at ``924e14e``); an older
one ignores it and still refuses such a clock-out, as before.

``sign_in_ended`` (v1.920.0): Kremio Connect 0.13.0 calls :meth:`SapphireTimeClock.sign_in_ended`
when a person's Kremio sign-in on the site ends (signed out in the app, revoked or deleted in the
desk), and ``workforce/kremio_sign_out.py`` flags their open interval for review and emails them
and their supervisor. It never clocks anyone out. The feature is declared only to a Kremio Connect
that knows it: an older one would write "unknown feature" to the Error Log once a day.

The My Day, edits, corrections, photos tab, trail and visits features (T2, T3) are not offered yet.
"""

from erpnext_enhancements.workforce import kremio_sign_out, time_clock

try:  # Kremio Connect is optional: see the module docstring.
	from kremio_connect.actions.errors import InvalidInput
	from kremio_connect.timeclock import TimeClockProvider, refuse

	KREMIO_CONNECT = True
except ImportError:  # pragma: no cover - exercised by the suite without kremio_connect
	TimeClockProvider = object
	InvalidInput = refuse = None
	KREMIO_CONNECT = False

try:  # The features this Kremio Connect knows, so a newer one is offered only to one that knows it.
	from kremio_connect.timeclock.provider import FEATURE_METHODS as _KNOWN_FEATURES
except ImportError:  # pragma: no cover - without kremio_connect, or one too old to export it
	_KNOWN_FEATURES = {}

#: Kremio Connect 0.13.0 and later.
_SIGN_IN_ENDED = frozenset({"sign_in_ended"} & set(_KNOWN_FEATURES))


def _plain(value):
	"""A Kremio model as a plain dict (UUIDs as strings); dicts and None pass through."""
	if value is None:
		return None
	dump = getattr(value, "model_dump", None)
	return dump(mode="json") if callable(dump) else value


def _ref(target):
	"""A ``TargetRef`` (model or dict) as ``(doctype, name)``."""
	target = _plain(target) or {}
	return target.get("doctype"), target.get("name")


def _call(fn, *args, **kwargs):
	try:
		return fn(*args, **kwargs)
	except time_clock.Refusal as exc:
		raise refuse(exc.reason, exc.message, **exc.details) from None
	except time_clock.BadInput as exc:
		raise InvalidInput(exc.message, details=exc.details or None) from None


class SapphireTimeClock(TimeClockProvider):
	"""Kremio's time clock on Sapphire's Job Interval, Time Kiosk Log and Job Interval Photo."""

	title = "Sapphire Time Clock"
	protocol = "1"
	features = frozenset({"pause", "switch", "summary", "photos", "auto_close_end"}) | _SIGN_IN_ENDED

	# --- Required ---------------------------------------------------------------------

	def status(self, user):
		return _call(time_clock.status, user)

	def targets(self, user, q, near, limit):
		return _call(time_clock.targets, user, q, _plain(near), limit)

	def tasks(self, user, target):
		return _call(time_clock.tasks, user, *_ref(target))

	def clock(self, user, kind, request):
		request = _plain(request)
		target = request.get("target")
		return _call(
			time_clock.clock,
			user,
			kind,
			request.get("event") or {},
			target=_ref(target) if target else None,
			task=request.get("task"),
			activity=request.get("activity"),
			note=request.get("note"),
			offsite_acknowledged=bool(request.get("offsite_acknowledged")),
			break_minutes=request.get("break_minutes"),
			skip_reason=request.get("skip_reason"),
		)

	def open_spans(self, user, interval_id):
		return _call(time_clock.open_spans, user, interval_id)

	def points(self, user, interval_id, points, device, batch_uid):
		fixes = [_plain(p) for p in points or []]
		return _call(time_clock.points, user, interval_id, fixes, _plain(device), str(batch_uid or ""))

	def consent(self, user, policy_version, accepted, device):
		_call(time_clock.record_consent, user, policy_version, accepted, _plain(device))

	# --- With defaults ----------------------------------------------------------------

	def policy(self, user):
		return time_clock.policy()

	def offline_events(self, user):
		return time_clock.offline_events()

	def last_event_ms(self, user):
		return time_clock.last_event_ms(user)

	# --- Optional ---------------------------------------------------------------------

	def tracking_spans(self, user, from_ms, to_ms):
		"""Optional: when tracking was on and the caller held the notice then in force, so Kremio
		Connect judges each point at its own time instead of the whole batch at upload."""
		return _call(time_clock.tracking_spans, user, from_ms, to_ms)

	def summary(self, user):
		return _call(time_clock.summary, user)

	def photo(self, user, event_uid, interval_id, uid, captured_ms, fix, caption, failed):
		return _call(time_clock.photo, user, interval_id, str(uid), captured_ms, _plain(fix), caption, failed)

	def photo_upload(self, user, interval_id, uid, file_name, content):
		return _call(time_clock.photo_upload, user, interval_id, str(uid), file_name, content)

	def sign_in_ended(self, user, ending):
		"""Optional (``sign_in_ended``): the person's Kremio sign-in ended. Flags their open interval
		and tells them and their supervisor, unless another live Kremio sign-in remains
		(``signed_in_elsewhere``); never ends it. ``user`` is the token's, not the session's:
		Kremio Connect calls this as whoever ended the sign-in, Guest for the app's own sign-out."""
		ending = _plain(ending) or {}
		kremio_sign_out.flag_open_intervals(
			user, ending.get("reason"), ending.get("ended_ms"), bool(ending.get("signed_in_elsewhere"))
		)
