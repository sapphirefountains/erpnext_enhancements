"""Is the server about to run out of disk?

Production is one VM with two disks (``infra/docs/GCP_SETUP.md``): a 50 GB boot disk that holds
the bench at ``/home/frappe/frappe-bench`` -- code, virtualenv, node_modules, built assets, logs
and the pre-migrate backups ``infra/bench_update.sh`` keeps -- and a 200 GB data disk at ``/data``
that holds MariaDB (``@@datadir`` is ``/data/mysql/``) and the site's files and scheduled backups.

The boot disk is the one that fills. Every Frappe/ERPNext upgrade leaves it smaller: on
2026-11-23 it had 14 GB free, and on 2026-11-30, after the 16.61 update, 9.7 GB. And it fails in
the worst way: ``bench_update.sh`` refuses to back up -- so the deploy refuses to migrate -- below
twice the newest pre-migrate backup plus a 5 GB margin (about 6.4 GB on production), and below that
the bench itself, MariaDB's temporary tables in ``/tmp`` and the logs start failing writes.

Nothing watched it. Compute Engine reports no disk usage by itself. The Ops Agent is installed (a
console-made VM Manager policy put it there), but the VM's service account holds no roles, so every
metric and log it sends is refused with ``PermissionDenied``. Cloud Monitoring has never had a
disk-usage figure for this VM, and the agent's own error lines were the largest thing growing on
the boot disk (survey of 2026-11-30: 276,541 of the first 300,000 lines of ``/var/log/syslog``).
The offsite backup's own check (``offsite_backup.backup._assert_disk_headroom``) looks only at the
volume that holds the site's backups -- the data disk -- and only at 2 GiB, as a reason to refuse a
dump, not as a warning.

:func:`check_disk_space` runs daily. It measures every filesystem that holds something the site
needs, and writes one Error Log row -- which the ``Error Log`` Notification emails to the *Error
Log Recipient* role -- naming each filesystem that is low, what lives on it, and what to do.
Quiet when nothing is low; one row a day for as long as something is, which is the right volume
for a fault that ends with deploys refusing and then with the site down.

**What "low" means.** Less than ``disk_space_alert_min_free_gib`` GiB free (default 10) or less
than ``disk_space_alert_min_free_percent`` per cent of the filesystem (default 10), whichever is
larger, or fewer than :data:`MIN_FREE_INODE_PERCENT` per cent of its inodes. Both thresholds can
be changed live with ``bench --site <site> set-config``. Free means what ``df`` calls *Avail*, the
space an ordinary user can still write (``f_bavail``), which is also what ``bench_update.sh``
measures.

How to grow a disk, and what to clean first: ``infra/README.md``, "Runbook: disk space on the
production VM".

The measuring and judging below are standard library only, so they test with no bench. Only
:func:`check_disk_space` and :func:`_watched_paths` import frappe, and lazily.
"""

import os
import tempfile

#: Below this many GiB free, a filesystem is low (unless the percentage rule asks for more).
DEFAULT_MIN_FREE_GIB = 10.0

#: Below this share of a filesystem free, it is low (unless the GiB rule asks for more).
DEFAULT_MIN_FREE_PERCENT = 10.0

#: Below this share of a filesystem's inodes free, it is low whatever its bytes say. node_modules
#: trees are millions of small files, so a disk can run out of inodes with gigabytes to spare.
MIN_FREE_INODE_PERCENT = 5.0

#: One line, no newline: frappe v16's ``log_error`` swaps title and message when the title holds a
#: newline. It is also the alert email's subject (``[Error] {{ doc.method }}``).
ALERT_TITLE = "Disk space low on the server"

GIB = 1024**3


def measure(path, statvfs=None, stat=None):
	"""Size, free space and inodes of the filesystem that holds ``path``.

	``path`` that does not exist is measured at its nearest existing parent, so a directory that
	has not been created yet (the pre-migrate backups before the first run) still reports the disk
	it will land on. Returns ``None`` when nothing on the way up can be read. ``path`` must be
	absolute: :func:`_watched_paths` resolves every one it hands over.
	"""
	statvfs = statvfs or os.statvfs  # looked up here: Windows has none, and the tests pass fakes
	stat = stat or os.stat
	current = path
	while True:
		try:
			info = statvfs(current)
			device = stat(current).st_dev
			break
		except FileNotFoundError:
			parent = os.path.dirname(current)
			if parent == current:
				return None
			current = parent
		except OSError:
			return None
	return {
		"path": current,
		"device": device,
		"total_bytes": info.f_blocks * info.f_frsize,
		"free_bytes": info.f_bavail * info.f_frsize,
		"total_inodes": info.f_files,
		"free_inodes": info.f_favail,
	}


def group_by_filesystem(watched, measure_fn=None):
	"""Measure each ``(label, path)`` and merge the ones that share a filesystem.

	Returns one dict per filesystem, in the order its first label was given, with ``labels`` (what
	lives there) and ``paths`` added. A path that cannot be measured is listed under ``unread``
	in a final entry with ``device`` ``None``, so the report says what it could not see rather than
	silently leaving it out. ``measure_fn`` defaults to :func:`measure`.
	"""
	measure_fn = measure_fn or measure
	filesystems = {}
	unread = []
	for label, path in watched:
		if not path:
			continue
		found = measure_fn(path)
		if found is None:
			unread.append(f"{label} ({path})")
			continue
		entry = filesystems.get(found["device"])
		if entry is None:
			entry = dict(found, labels=[], paths=[])
			filesystems[found["device"]] = entry
		if label not in entry["labels"]:
			entry["labels"].append(label)
		if found["path"] not in entry["paths"]:
			entry["paths"].append(found["path"])
	result = list(filesystems.values())
	if unread:
		result.append({"device": None, "unread": unread})
	return result


def required_free_bytes(
	total_bytes, min_free_gib=DEFAULT_MIN_FREE_GIB, min_free_percent=DEFAULT_MIN_FREE_PERCENT
):
	"""The free space below which a filesystem of ``total_bytes`` is low: the larger of the two rules."""
	return max(min_free_gib * GIB, total_bytes * min_free_percent / 100.0)


def judge(filesystem, min_free_gib=DEFAULT_MIN_FREE_GIB, min_free_percent=DEFAULT_MIN_FREE_PERCENT):
	"""A one-line description of why ``filesystem`` is low, or ``None`` when it is not."""
	if filesystem.get("device") is None:
		return None
	total = filesystem["total_bytes"]
	free = filesystem["free_bytes"]
	need = required_free_bytes(total, min_free_gib, min_free_percent)
	where = ", ".join(filesystem["labels"])
	reasons = []
	if free < need:
		reasons.append(
			f"{free / GIB:.1f} GiB free of {total / GIB:.1f} GiB ({_percent(free, total)}), "
			f"and the alert asks for at least {need / GIB:.1f} GiB"
		)
	inodes = filesystem.get("total_inodes") or 0
	if inodes and filesystem["free_inodes"] * 100.0 / inodes < MIN_FREE_INODE_PERCENT:
		reasons.append(
			f"only {_percent(filesystem['free_inodes'], inodes)} of its inodes free "
			f"(fewer than {MIN_FREE_INODE_PERCENT:g}%): it can refuse new files with space to spare"
		)
	if not reasons:
		return None
	return f"The disk that holds {where} ({', '.join(filesystem['paths'])}) has " + "; ".join(reasons) + "."


def summarize(filesystems, min_free_gib=DEFAULT_MIN_FREE_GIB, min_free_percent=DEFAULT_MIN_FREE_PERCENT):
	"""Plain data for ``bench execute``: each filesystem, its free space, and whether it is low."""
	rows = []
	unread = []
	for fs in filesystems:
		if fs.get("device") is None:
			unread.extend(fs["unread"])
			continue
		rows.append(
			{
				"holds": list(fs["labels"]),
				"paths": list(fs["paths"]),
				"free_gib": round(fs["free_bytes"] / GIB, 1),
				"total_gib": round(fs["total_bytes"] / GIB, 1),
				"required_gib": round(
					required_free_bytes(fs["total_bytes"], min_free_gib, min_free_percent) / GIB, 1
				),
				"low": judge(fs, min_free_gib, min_free_percent) is not None,
			}
		)
	return {"filesystems": rows, "unread": unread}


def alert_message(site, problems, unread=()):
	"""The Error Log body for ``problems`` (lines from :func:`judge`), or ``None`` when there are none."""
	if not problems:
		return None
	lines = [f"Disk space is low on the server that runs {site}.", ""]
	lines += [f"  - {problem}" for problem in problems]
	if unread:
		lines += ["", "Could not measure: " + "; ".join(unread) + "."]
	lines += [
		"",
		"What happens next if nothing is done: on the disk that holds the bench, deploys refuse to "
		"migrate once its free space falls below twice the newest pre-migrate backup plus 5 GB "
		"(infra/bench_update.sh), and below that the bench, MariaDB's temporary tables in /tmp and "
		"the logs start failing writes.",
		"",
		"What to do: infra/README.md, 'Runbook: disk space on the production VM'. Growing a disk "
		"is online and has no downtime; it cannot be shrunk afterwards. Never delete a pre-migrate "
		"or scheduled backup to make room without checking a newer one exists.",
	]
	return "\n".join(lines)


def _percent(part, whole):
	return f"{part * 100.0 / whole:.0f}%" if whole else "0%"


def _conf_number(conf, key, default, low, high):
	"""A number from site config, or ``default`` when it is missing, not a number or out of range."""
	value = conf.get(key) if conf else None
	if value in (None, ""):
		return default
	try:
		number = float(value)
	except (TypeError, ValueError):
		return default
	return number if low <= number <= high else default


def _watched_paths():
	"""``(label, path)`` for everything the site needs room for, read from the running bench."""
	import frappe
	from frappe.utils import get_bench_path

	bench = get_bench_path()
	watched = [
		("the bench (code, virtualenv, assets, logs)", bench),
		("the pre-migrate backups", os.path.join(bench, "pre-migrate-backups")),
		("the site's files", os.path.realpath(frappe.get_site_path())),
		("the site's scheduled backups", os.path.realpath(frappe.get_site_path("private", "backups"))),
		("temporary files", tempfile.gettempdir()),
	]
	try:
		row = frappe.db.sql("select @@datadir")
		datadir = row[0][0] if row and row[0] else None
	except Exception:
		datadir = None
	if datadir:
		# The database may live on another host; then the path is not on this server at all and
		# measuring it would describe some unrelated local directory. Only measure it if it exists.
		if os.path.isdir(datadir):
			watched.append(("MariaDB's data", datadir))
	return watched


def check_disk_space():
	"""Daily: write an Error Log row when a disk the site needs is low. Returns the summary.

	Read-only apart from that row, and ungated -- a handful of ``statvfs`` calls and one
	``select @@datadir`` a day. ``bench --site <site> execute
	erpnext_enhancements.utils.disk_space.check_disk_space`` prints what it measured.
	"""
	import frappe

	min_gib = _conf_number(frappe.conf, "disk_space_alert_min_free_gib", DEFAULT_MIN_FREE_GIB, 0, 100000)
	min_pct = _conf_number(frappe.conf, "disk_space_alert_min_free_percent", DEFAULT_MIN_FREE_PERCENT, 0, 100)

	filesystems = group_by_filesystem(_watched_paths())
	summary = summarize(filesystems, min_gib, min_pct)
	problems = [p for p in (judge(fs, min_gib, min_pct) for fs in filesystems) if p]
	message = alert_message(frappe.local.site, problems, summary["unread"])
	if message:
		frappe.log_error(title=ALERT_TITLE, message=message)
	return summary
