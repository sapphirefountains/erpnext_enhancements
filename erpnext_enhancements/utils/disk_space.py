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

**What "low" means.** Less than ``disk_space_alert_min_free_gib`` GiB free (default 15) or less
than ``disk_space_alert_min_free_percent`` per cent of the filesystem (default 10), whichever is
larger, or fewer than :data:`MIN_FREE_INODE_PERCENT` per cent of its inodes. Both thresholds can
be changed live with ``bench --site <site> set-config``. Free means what ``df`` calls *Avail*, the
space an ordinary user can still write (``f_bavail``), which is also what ``bench_update.sh``
measures.

**And on the disk that holds the pre-migrate backups, bench_update.sh's own rule plus 5 GiB.** The
script refuses below twice its newest kept run plus ``PRE_MIGRATE_MIN_FREE_MB`` (default 5120);
:func:`deploy_floor_bytes` computes the same figure from the same directory, and the disk is low
below it plus :data:`DEPLOY_HEADROOM_GIB`. The floor was 10 GiB until the review of v1.851.0
(2026-12-01) pointed out what that meant: deploys refuse at about 6.4 GB, one upgrade took about
4 GB, and the check runs daily, so the first alert could arrive on the day deploys began refusing.
The site config can lower the general rule but never this one: it is a fact about the next deploy,
not a preference.

How to grow a disk, and what to clean first: ``infra/README.md``, "Runbook: disk space on the
production VM".

The measuring and judging below are standard library only, so they test with no bench. Only
:func:`check_disk_space` and :func:`_watched_paths` import frappe, and lazily.
"""

import os
import re
import tempfile

#: Below this many GiB free, a filesystem is low (unless the percentage rule asks for more). Was
#: 10 until 2026-12-01: see "What low means" above.
DEFAULT_MIN_FREE_GIB = 15.0

#: Below this share of a filesystem free, it is low (unless the GiB rule asks for more).
DEFAULT_MIN_FREE_PERCENT = 10.0

#: Below this share of a filesystem's inodes free, it is low whatever its bytes say. node_modules
#: trees are millions of small files, so a disk can run out of inodes with gigabytes to spare.
MIN_FREE_INODE_PERCENT = 5.0

#: One line, no newline: frappe v16's ``log_error`` swaps title and message when the title holds a
#: newline. It is also the alert email's subject (``[Error] {{ doc.method }}``).
ALERT_TITLE = "Disk space low on the server"

#: How far above bench_update.sh's refusal point the disk that holds its backups counts as low: a
#: little more than one Frappe/ERPNext upgrade's worth of growth (about 4 GB on 2026-11-30).
DEPLOY_HEADROOM_GIB = 5.0

#: bench_update.sh's defaults: ``<bench>/pre-migrate-backups``, a 5120 MB margin, and run
#: directories named like 20261119T201500Z (``RUN_RE``). Its unfinished runs (``.partial-*``) and
#: anything else in the directory are not runs, and it never counts a symlink.
PRE_MIGRATE_DIRNAME = "pre-migrate-backups"
PRE_MIGRATE_DEFAULT_MARGIN_MB = 5120
PRE_MIGRATE_RUN_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
PRE_MIGRATE_LABEL = "the pre-migrate backups"

GIB = 1024**3
MIB = 1024**2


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


def pre_migrate_root(bench, environ=None):
	"""Where bench_update.sh puts its backups: ``PRE_MIGRATE_BACKUP_DIR`` or ``<bench>/pre-migrate-backups``.

	The same rules as the script's ``backup_root``: the override must be absolute and not inside
	``<bench>/sites``. A value the script would refuse is ignored here, since no backup goes there.
	The scheduler's own environment rarely carries the variable -- it is set, if at all, in the
	shell that runs a deploy -- so where it is set for deploys, set it for the bench too.
	"""
	environ = os.environ if environ is None else environ
	default = bench.rstrip("/") + "/" + PRE_MIGRATE_DIRNAME
	value = (environ.get("PRE_MIGRATE_BACKUP_DIR") or "").rstrip("/")
	if not value.startswith("/"):
		return default
	sites = bench.rstrip("/") + "/sites/"
	if (value + "/").startswith(sites):
		return default
	return value


def pre_migrate_margin_bytes(environ=None):
	"""``PRE_MIGRATE_MIN_FREE_MB`` as bytes, or the script's default when it is unset or not a number."""
	environ = os.environ if environ is None else environ
	value = (environ.get("PRE_MIGRATE_MIN_FREE_MB") or "").strip()
	mb = int(value) if value.isdigit() else PRE_MIGRATE_DEFAULT_MARGIN_MB
	return mb * MIB


def newest_run_bytes(root, listdir=None, walk=None, islink=None, isdir=None, size_of=None):
	"""Size of bench_update.sh's newest kept run under ``root``, or 0 when there is none to read.

	"Newest" is the last name in sort order, as the script's ``list_runs | tail -n 1``. Apparent file
	sizes, where the script's ``du -sk`` counts blocks; for a few compressed dumps the two agree to
	within a few KB. ``root`` is a POSIX path: the run directory is joined with ``/``.
	"""
	listdir = listdir or os.listdir
	walk = walk or os.walk
	islink = islink or os.path.islink
	isdir = isdir or os.path.isdir
	size_of = size_of or (lambda path: os.lstat(path).st_size)
	try:
		names = sorted(
			name
			for name in listdir(root)
			if PRE_MIGRATE_RUN_RE.match(name) and isdir(f"{root}/{name}") and not islink(f"{root}/{name}")
		)
	except OSError:
		return 0
	if not names:
		return 0
	total = 0
	for folder, _dirs, files in walk(f"{root}/{names[-1]}"):
		for name in files:
			try:
				total += size_of(f"{folder}/{name}")
			except OSError:
				continue
	return total


def deploy_floor_bytes(newest_bytes, margin_bytes=PRE_MIGRATE_DEFAULT_MARGIN_MB * MIB):
	"""Below this much free space bench_update.sh refuses to back up, so the deploy refuses to migrate."""
	return 2 * newest_bytes + margin_bytes


def required_free_bytes(
	total_bytes, min_free_gib=DEFAULT_MIN_FREE_GIB, min_free_percent=DEFAULT_MIN_FREE_PERCENT
):
	"""The free space below which a filesystem of ``total_bytes`` is low: the larger of the two rules."""
	return max(min_free_gib * GIB, total_bytes * min_free_percent / 100.0)


def filesystem_need_bytes(
	filesystem, min_free_gib=DEFAULT_MIN_FREE_GIB, min_free_percent=DEFAULT_MIN_FREE_PERCENT
):
	"""The free space below which ``filesystem`` is low.

	The general rule; or, on the disk that holds the pre-migrate backups (``deploy_floor_bytes``, set
	by :func:`check_disk_space`), bench_update.sh's refusal point plus :data:`DEPLOY_HEADROOM_GIB`
	when that asks for more.
	"""
	need = required_free_bytes(filesystem["total_bytes"], min_free_gib, min_free_percent)
	floor = filesystem.get("deploy_floor_bytes")
	if floor is not None:
		need = max(need, floor + DEPLOY_HEADROOM_GIB * GIB)
	return need


def judge(filesystem, min_free_gib=DEFAULT_MIN_FREE_GIB, min_free_percent=DEFAULT_MIN_FREE_PERCENT):
	"""A one-line description of why ``filesystem`` is low, or ``None`` when it is not."""
	if filesystem.get("device") is None:
		return None
	total = filesystem["total_bytes"]
	free = filesystem["free_bytes"]
	need = filesystem_need_bytes(filesystem, min_free_gib, min_free_percent)
	where = ", ".join(filesystem["labels"])
	reasons = []
	if free < need:
		reason = (
			f"{free / GIB:.1f} GiB free of {total / GIB:.1f} GiB ({_percent(free, total)}), "
			f"and the alert asks for at least {need / GIB:.1f} GiB"
		)
		floor = filesystem.get("deploy_floor_bytes")
		if floor is not None:
			state = "already refuse" if free < floor else "refuse"
			reason += f"; deploys {state} below {floor / GIB:.1f} GiB here (infra/bench_update.sh)"
		reasons.append(reason)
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
				"required_gib": round(filesystem_need_bytes(fs, min_free_gib, min_free_percent) / GIB, 1),
				"deploy_floor_gib": (
					round(fs["deploy_floor_bytes"] / GIB, 1)
					if fs.get("deploy_floor_bytes") is not None
					else None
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
		(PRE_MIGRATE_LABEL, pre_migrate_root(bench)),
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

	watched = _watched_paths()
	filesystems = group_by_filesystem(watched)
	# bench_update.sh's own refusal point, on the disk its backups land on.
	root = dict(watched).get(PRE_MIGRATE_LABEL)
	floor = deploy_floor_bytes(newest_run_bytes(root), pre_migrate_margin_bytes()) if root else None
	for fs in filesystems:
		if floor is not None and PRE_MIGRATE_LABEL in fs.get("labels", ()):
			fs["deploy_floor_bytes"] = floor
	summary = summarize(filesystems, min_gib, min_pct)
	problems = [p for p in (judge(fs, min_gib, min_pct) for fs in filesystems) if p]
	message = alert_message(frappe.local.site, problems, summary["unread"])
	if message:
		frappe.log_error(title=ALERT_TITLE, message=message)
	return summary
