#!/usr/bin/env bash
# The two bench operations that change the database, each behind a database backup.
#
#   bash bench_update.sh backup
#       A database-only backup of every site on the bench, taken with bench's own `backup`
#       command into a directory used only for these backups. The app deploy
#       (infra/deploy/cloudbuild_deploy.sh, run by infra/cloudbuild-deploy.yaml) runs it before
#       `bench --site all migrate`; when it fails, the deploy stops there.
#
#   bash bench_update.sh upstream <frappe-tag> <erpnext-tag>
#       Moves frappe and erpnext to exactly those release tags (v16.MINOR.PATCH), never to a
#       branch head: every check first, then the same backup, then a checkout of each tag,
#       then bench's own `setup requirements`, `--site all migrate` and `build`. This is the
#       only supported way to update Frappe and ERPNext. infra/cloudbuild-upstream.yaml runs
#       exactly this, and so does a person in a shell. Restart afterwards with
#       `sudo systemctl restart frappe-bench` (the trigger does that itself). It refuses a
#       tag lower than the version an app has now, unless ALLOW_DOWNGRADE=1 is set.
#
#   bash bench_update.sh deploy [<commit>]
#       An app deploy's steps after the fetch: the Redis check, the same backup, a reset of this
#       app's checkout to the fetched commit (FETCH_HEAD), `bench --site all migrate`, `bench
#       build` and a flush of both Redis instances, stopping at the first that fails. bench-run
#       runs it (infra/configs/deploy_sudo/bench-run, the one program the deploy user may run as
#       frappe; runbook infra/docs/deploy-sudo.md). bench-run takes the bench's lock, fetches main
#       and checks this script alone out of the fetched commit first, then runs it with the lock
#       still held on descriptor 8. Without that lock this refuses. A VM without bench-run runs
#       the same steps as the deploy script's chain (infra/deploy/cloudbuild_deploy.sh).
#       With a commit (40 lowercase hex digits; bench-run 2 passes the commit a prod build was
#       approved for, once it has seen that main is that commit), the reset is to that commit
#       itself, never to FETCH_HEAD, and the commit must already be in the checkout. Both are
#       checked before the Redis check, so a refusal changes nothing.
#
#   bash bench_update.sh redis
#       Checks that both Redis instances the bench is configured for answer, and changes
#       nothing. A migrate started while one is down stops partway, with part of its work
#       already in the database. `upstream` runs this check before its backup and again just
#       before its migrate; the app deploy (infra/deploy/cloudbuild_deploy.sh) runs it before
#       the deploy's backup.
#
#   bash bench_update.sh clear-mark
#       Clears the mark `upstream` leaves in <bench>/upstream-auto/upstream-state (see
#       mark_upstream), keeping the old line beside it as upstream-state.cleared. Only for a person
#       who settled an update some other way: restored it from its backup onto other commits than
#       the ones it started from, or finished it with `bench migrate` and `bench build`. It takes the
#       bench's run lock, so it never clears the mark of an update that is running.
#
#   bash bench_update.sh state
#   bash bench_update.sh record          (reads one JSON document on standard input)
#   bash bench_update.sh health <since> [<baseline-until>]
#                                        (both the site's clock, YYYY-MM-DDTHH:MM:SS)
#       What infra/upstream_auto.py, the automatic update, asks a VM over ssh.
#       `state` changes nothing. It reports the version and commit of frappe and erpnext on
#       disk, their changes to tracked files (leaving out GENERATED_FILES), whether the bench's
#       lock is free, whether a migrate is running, and the version of bench-run that started it
#       (blank without bench-run). It also reports the bench units'
#       automatic restarts and uptime, where the last `upstream` got to (mark_upstream), and
#       every app's `__version__`. Then it gives ERPNext's own answer:
#       Platform Update Settings, the recent Platform Update records, the versions
#       tabInstalled Application holds, whether the offsite backup is running, and the site's
#       clock.
#       `record` writes one Platform Update record, which may email. The JSON goes into a private
#       file that is removed when the script ends; only that file's name reaches the command line.
#       `health` asks the site's web workers for /api/method/ping (a few minutes of tries, for a
#       restart that is still coming up), watches the bench units for UPSTREAM_HEALTH_WATCH_S, then
#       asks for the ping again and /login. It checks one hashed bundle from assets.json,
#       on disk and through nginx. Then it asks ERPNext for the installed versions, the new kinds
#       of Error Log since <since>, and the DocTypes deleted since then.
#       Each prints `UPSTREAM-AUTO-JSON {...}` lines. All three need exactly one site on the bench,
#       and take no lock.
#
# Run it as the bench's owner (sudo -iu frappe), never with sudo. The bench is the directory
# three levels above this file (<bench>/apps/erpnext_enhancements/infra/). Runbook:
# infra/README.md, section 13.
#
# Settings, from the environment:
#   PRE_MIGRATE_BACKUP_DIR   where the backups go; default <bench>/pre-migrate-backups. It may
#                            not be inside <bench>/sites, where the scheduled backups live.
#   PRE_MIGRATE_MIN_FREE_MB  the free-space margin in MB; default 5120. Before it starts, the
#                            backup's disk must have twice the newest kept backup plus this
#                            margin free, or the margin alone when no backup is kept yet.
#   PRE_MIGRATE_LOCK_WAIT_S  how long, in seconds, a run waits for each of the two locks below;
#                            default 900. A run that cannot get one in time fails and deletes
#                            nothing. Neither lock file is ever deleted.
#   ALLOW_DOWNGRADE          set to 1 to let `upstream` install a tag lower than the version
#                            an app has now. Only a person in a shell can set it.
#   UPSTREAM_HEALTH_TRIES    how many times `health` asks the site for its ping before it gives
#                            up; default 36.
#   UPSTREAM_HEALTH_WAIT_S   the seconds between those tries; default 5 (three minutes in all).
#   UPSTREAM_HEALTH_NGINX_PORT  the port `health` fetches the hashed bundle from; default 80.
#   UPSTREAM_HEALTH_WATCH_S  how long `health` watches the bench's units for a restart once the site
#                            first answers; default 300.
#
# Two locks, both flock(1) (it ships in util-linux):
#   <bench>/.deploy.lock     one run at a time on the bench. `upstream` holds it from before its
#                            first check until it ends, and infra/cloudbuild-deploy.yaml holds
#                            the same file for a deploy's whole chain, so one run's backup is
#                            never taken while another run is migrating.
#   <backup dir>/.bench_update.lock
#                            one backup at a time, also for a backup taken by hand.
# Nothing this script starts is handed either lock (see `run`).
#
# File modes. A backup is readable by the bench's owner only: the backup directory, each
# run in it and every file are created under umask 077. Everything else a run writes is
# created under umask 022, whatever mask the caller had, because nginx serves the built
# assets and each app's public files from disk as another user. A run is as sensitive as
# site_config.json itself: bench's copy of that file beside the dump is plain text even when
# the dump is encrypted (frappe/utils/backups.py:371-376, and :235 for what is encrypted, at
# v16.60.2), so it holds the database password and the key the dump was encrypted with.
#
# Sizing. Three runs are kept and the margin is 5120 MB, from one measurement on production
# on 2026-11-23: a backup is 681 MiB and takes 2 min 50 s, with 14 GB free on a 49 GB disk.
# infra/README.md has the arithmetic and says how to measure again.
#
# A backup is written into <backup dir>/.partial-<UTC time> and gets its real name only once
# bench has exited cleanly, every site has a database file and each plain .sql.gz passes
# `gzip -t`. A run that is stopped or killed partway therefore never leaves a cut-off dump
# under a name that looks like a backup; the leftover is removed when the script exits, or by
# the next backup when the script could not.
#
# What the update's own steps install and build (frappe at v16.60.2): `bench setup requirements`
# installs each app's Python packages and the JavaScript packages of each app's root
# package.json. `bench build` installs and builds the rest itself, on every run: frappe's
# studio/frontend and flow apps (esbuild/esbuild.js:143-149, :567-581) and its island toolchain
# (frappe/commands/utils.py:100, ui/vite/island/toolchain.js). Neither installs operating-system
# packages: a release that needs new ones lists them in its pyproject.toml under
# [deploy.dependencies.apt], and a person installs those as root before the update.
#
# What bench's backup command does (frappe at v16.60.2): one `<time>-<site>-database[-enc].sql.gz`
# and one copy of site_config.json per site into --backup-path, and a non-zero exit when any site
# fails. --ignore-backup-conf makes the dump whole even where site config narrows the scheduled
# one. It also deletes files, and not in --backup-path:
#   frappe/commands/site.py:881 calls scheduled_backup() for each site, which calls new_backup()
#   (frappe/utils/backups.py:569, 608), whose first line (:625) is delete_temp_backups(). That
#   (:651-662) removes every file in get_backup_path() whose ctime is at least N hours old, where
#   N is the site's keep_backups_for_hours config value, or 23 when it is unset or 0 (:655).
#   get_backup_path() (:686) is <site>/private/backups, or the site's `backup_path` config key;
#   the --backup-path option does not change it. So every run of this script, and so every
#   deploy, deletes the scheduled backups in <site>/private/backups that are 23 hours old or older
#   (N hours, when set). The CLI has no option to skip that. This script itself deletes nothing
#   outside its own directory.

set -euo pipefail
umask 022

readonly TAG_RE='^v16\.[0-9]+\.[0-9]+$'
readonly RUN_RE='^[0-9]{8}T[0-9]{6}Z$'
readonly PARTIAL_PREFIX=.partial-
readonly KEEP=3
readonly LOCK_NAME=.bench_update.lock
readonly RUN_LOCK_NAME=.deploy.lock
readonly UPSTREAM_APPS=(frappe erpnext)
readonly MARKER='UPSTREAM-AUTO-JSON '
readonly SINCE_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$'
# A full commit, as `deploy <commit>` takes it; spelled out, as bench-run's COMMIT_RE is, so no
# locale's collation can widen the range.
readonly COMMIT_RE='^[0123456789abcdef]{40}$'
readonly SITE_RE='^[A-Za-z0-9][A-Za-z0-9._-]*$'
readonly SAFE_PATH_RE='^/[A-Za-z0-9/._-]+$'
readonly RECORD_MAX_BYTES=1048576
readonly AGENT=erpnext_enhancements.platform_updates.agent
# Tracked files that `bench build` rewrites inside an upstream app. erpnext 16.61.0 tracks
# islands/yarn.lock, and every build (each deploy's, and upstream's own) rewrites it, so a plain
# "changes to tracked files" check would refuse every update after the first deploy. These alone
# are left out of that check and put back to the committed copy: after the backup, just before the
# checkout (which would otherwise refuse to overwrite them), and again after the build.
readonly GENERATED_FILES=(islands/yarn.lock)
# The bench's systemd units whose restarts `state` and `health` read: frappe-bench.service always
# (honcho before the gunicorn cutover, the umbrella after it) and the web unit once the production
# units are installed (infra/docs/production-web-tier.md). Either one restarting by itself is the
# 2026-12-01 crash loop: the development server segfaulted in pyarrow fifteen times, honcho took
# both Redis instances down each time, and two deploys' migrates stopped partway.
readonly BENCH_UNITS=(frappe-bench.service frappe-bench-frappe-web.service)
# Where `upstream` marks how far it got, beside the record files.
readonly UPSTREAM_STATE_NAME=upstream-state
readonly APP_RE='^[a-z][a-z0-9_]*$'

PROG=$(basename -- "${BASH_SOURCE[0]}")
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BENCH_DIR=${BENCH_DIR:-$(cd -- "$SCRIPT_DIR/../../.." && pwd)}
LAST_BACKUP=""
PARTIAL=""
RECORD_FILE=""
SWITCHED=0
declare -A TAGS=() WAS=()
declare -a NOTES=()
MARK_PHASE="" MARK_FRAPPE="" MARK_ERPNEXT="" MARK_AT="" MARK_WAS_FRAPPE="" MARK_WAS_ERPNEXT="" MARK_BACKUP=""
# Set by mark_upstream when this run goes again over an unfinished update: its way back is the
# first attempt's (upstream_failed prints it), not this run's commits and backup.
RERUN=0 WAY_FRAPPE="" WAY_ERPNEXT="" WAY_BACKUP=""

say() { printf '%s: %s\n' "$PROG" "$*"; }
warn() { printf '%s: warning: %s\n' "$PROG" "$*" >&2; }
die() {
	printf '%s: %s\n' "$PROG" "$*" >&2
	exit 1
}

usage() {
	cat >&2 <<EOF
usage: bash $PROG backup
       bash $PROG upstream <frappe-tag> <erpnext-tag>    (release tags, for example v16.60.2 v16.60.0)
       bash $PROG deploy [<commit>]                      (only under bench-run's lock)
       bash $PROG redis
       bash $PROG clear-mark
       bash $PROG state
       bash $PROG record < record.json
       bash $PROG health <since> [<baseline-until>]  (the site's clock, for example 2026-12-01T02:45:00)
EOF
	exit 2
}

backup_failed() {
	printf '%s: PRE-MIGRATE BACKUP FAILED: %s\n' "$PROG" "$1" >&2
	printf '%s: this run migrated nothing and switched no app; stopping here.\n' "$PROG" >&2
	exit 1
}

# Run a command without this script's two lock descriptors, so that nothing it starts (git's
# background gc, a process a hook leaves behind) can go on holding a lock after the script
# has ended.
run() { "$@" 8>&- 9>&-; }

check_bench() {
	[ "$(id -u)" -ne 0 ] || die "run this as the bench's owner (sudo -iu frappe), never as root"
	{ [ -d "$BENCH_DIR/sites" ] && [ -d "$BENCH_DIR/apps/frappe" ]; } ||
		die "$BENCH_DIR is not a bench (it has no sites/ or apps/frappe)"
	command -v bench >/dev/null || die "bench is not on PATH (as frappe: export PATH=\$PATH:\$HOME/.local/bin)"
	cd -- "$BENCH_DIR"
}

# The sites `bench --site all` means: directories under sites/ with a site_config.json, not
# symlinks (frappe.utils.get_sites, frappe/utils/__init__.py:702-718 at v16.60.2). So
# sites/assets is not a site, and neither is sites/flow-server, which frappe 16.60 adds.
list_sites() {
	local path
	for path in "$BENCH_DIR"/sites/*/; do
		path=${path%/}
		[ -L "$path" ] && continue
		[ -f "$path/site_config.json" ] || continue
		printf '%s\n' "${path##*/}"
	done
}

backup_root() {
	local root=${PRE_MIGRATE_BACKUP_DIR:-$BENCH_DIR/pre-migrate-backups}
	root=${root%/}
	case $root in
	/?*) ;;
	*) backup_failed "PRE_MIGRATE_BACKUP_DIR must be an absolute path below /, not '$root'" ;;
	esac
	case $root/ in
	"$BENCH_DIR"/sites/*) backup_failed "PRE_MIGRATE_BACKUP_DIR may not be inside $BENCH_DIR/sites" ;;
	esac
	printf '%s\n' "$root"
}

# The runs this script made, oldest first: directories named like 20261119T201500Z (UTC).
list_runs() {
	local path name
	for path in "$1"/*/; do
		path=${path%/}
		name=${path##*/}
		[ -L "$path" ] && continue
		[[ $name =~ $RUN_RE ]] || continue
		printf '%s\n' "$name"
	done | LC_ALL=C sort
}

# Keep the newest $KEEP runs in this script's own directory. Nothing else is looked at. The
# new backup is already whole when this runs, so an older one that cannot be removed is a
# warning, not a failed backup. The backup an unfinished `upstream` names in its mark is kept
# besides, and does not count among the $KEEP: it is the only copy of the database from before
# that update, and every retry, and every deploy meanwhile, takes a backup of its own into this
# same directory.
prune() {
	local root=$1 count i name keep=""
	local -a runs=()
	read_mark
	if [ "$MARK_PHASE" = started ]; then keep=$MARK_BACKUP; fi
	while IFS= read -r name; do
		if [ -n "$keep" ] && [ "$name" = "$keep" ]; then
			say "keeping $name: the backup from before an unfinished update ($BENCH_DIR/upstream-auto/$UPSTREAM_STATE_NAME)"
			continue
		fi
		runs+=("$name")
	done < <(list_runs "$root")
	count=${#runs[@]}
	for ((i = 0; i < count - KEEP; i++)); do
		say "removing older pre-migrate backup ${runs[i]}"
		rm -rf -- "${root:?}/${runs[i]:?}" ||
			warn "could not remove the older pre-migrate backup $root/${runs[i]}; remove it by hand"
	done
}

# One backup at a time: an exclusive flock on <root>/$LOCK_NAME, held on file descriptor 9
# for the whole of take_backup. The lock file sits beside the run directories, never inside
# one, and prune never looks at it. A script that ends early needs no release: the lock goes
# with its descriptor.
release_lock() {
	flock -u 9 2>/dev/null || true
	exec 9>&-
}

acquire_lock() {
	local root=$1 wait_s lock
	wait_s=${PRE_MIGRATE_LOCK_WAIT_S:-900}
	[[ $wait_s =~ ^[0-9]+$ ]] || backup_failed "PRE_MIGRATE_LOCK_WAIT_S must be a whole number of seconds"
	lock=$root/$LOCK_NAME
	exec 9>>"$lock" || backup_failed "could not open the lock file $lock"
	flock -n 9 && return 0
	if [ "$wait_s" -gt 0 ]; then
		say "another pre-migrate backup is running; waiting up to ${wait_s}s for $lock"
		flock -w "$wait_s" 9 && return 0
	fi
	backup_failed "another pre-migrate backup still held $lock after ${wait_s}s (PRE_MIGRATE_LOCK_WAIT_S); nothing was deleted"
}

take_backup() {
	local root margin_mb need_kb newest newest_kb avail_kb stamp run_dir site slug f found rule stale
	local -a sites
	command -v flock >/dev/null ||
		backup_failed "flock is not installed; it ships in util-linux (sudo apt-get install util-linux)"
	root=$(backup_root)
	mapfile -t sites < <(list_sites)
	[ "${#sites[@]}" -gt 0 ] || backup_failed "no sites found under $BENCH_DIR/sites"
	# Only the bench's owner reads a backup. The narrow mask lasts to the end of this function.
	umask 077
	mkdir -p -- "$root" || backup_failed "could not create $root"
	chmod 700 -- "$root"
	acquire_lock "$root"

	# What a killed run left behind. With the lock held no other backup is being written, so
	# every unfinished directory here is dead.
	for stale in "$root"/"$PARTIAL_PREFIX"*/; do
		stale=${stale%/}
		{ [ -d "$stale" ] && [ ! -L "$stale" ]; } || continue
		say "removing the unfinished backup ${stale##*/} that an earlier run left"
		rm -rf -- "${stale:?}" || backup_failed "could not remove the unfinished backup $stale"
	done

	# Free space: twice the newest kept backup plus the margin, or the margin alone.
	margin_mb=${PRE_MIGRATE_MIN_FREE_MB:-5120}
	[[ $margin_mb =~ ^[0-9]+$ ]] || backup_failed "PRE_MIGRATE_MIN_FREE_MB must be a whole number of MB"
	need_kb=$((margin_mb * 1024))
	rule="a margin of $margin_mb MB, with no kept backup yet"
	newest=$(list_runs "$root" | tail -n 1)
	if [ -n "$newest" ]; then
		newest_kb=$(du -sk -- "$root/$newest" | cut -f1)
		need_kb=$((newest_kb * 2 + need_kb))
		rule="twice the newest kept backup ($newest, $((newest_kb / 1024)) MB) plus a margin of $margin_mb MB"
	fi
	avail_kb=$(df -Pk -- "$root" | awk 'NR == 2 {print $4}')
	[[ $avail_kb =~ ^[0-9]+$ ]] || backup_failed "could not read the free space on the disk that holds $root"
	if [ "$avail_kb" -lt "$need_kb" ]; then
		backup_failed "only $((avail_kb / 1024)) MB free on the disk that holds $root, and $((need_kb / 1024)) MB is required: $rule. Free space there first"
	fi

	# Written under an unfinished name, and renamed only when it is whole. From here until the
	# rename, the EXIT trap removes the directory however the script ends.
	stamp=$(date -u +%Y%m%dT%H%M%SZ)
	run_dir=$root/$stamp
	[ ! -e "$run_dir" ] || backup_failed "$run_dir already exists"
	PARTIAL=$root/$PARTIAL_PREFIX$stamp
	mkdir -- "$PARTIAL" || backup_failed "could not create $PARTIAL"
	say "pre-migrate backup of ${sites[*]} into $run_dir ($((avail_kb / 1024)) MB free)"
	run bench --site all backup --backup-path "$PARTIAL" --ignore-backup-conf ||
		backup_failed "bench backup exited with an error"
	for site in "${sites[@]}"; do
		slug=${site//./_}
		found=""
		for f in "$PARTIAL"/*-"$slug"-database*.sql.gz; do
			if [ -s "$f" ]; then found=$f; fi
		done
		[ -n "$found" ] || backup_failed "bench backup wrote no database file for $site"
	done
	# A dump that was cut off is not a backup. An encrypted one (-enc.sql.gz) is not gzip data
	# and cannot be tested without its key.
	for f in "$PARTIAL"/*.sql.gz; do
		[ -f "$f" ] || continue
		case $f in
		*-enc.sql.gz)
			say "note: ${f##*/} is encrypted, so only its size was checked, not its content"
			continue
			;;
		esac
		gzip -t -- "$f" 2>/dev/null || backup_failed "${f##*/} is not a whole gzip file"
	done
	mv -T -- "$PARTIAL" "$run_dir" || backup_failed "could not give the finished backup its name, $run_dir"
	PARTIAL=""
	say "pre-migrate backup written (name and size):"
	for f in "$run_dir"/*; do
		[ -f "$f" ] || continue
		printf '  %s  %s\n' "$(du -h -- "$f" | cut -f1)" "${f##*/}"
	done
	prune "$root"
	LAST_BACKUP=$run_dir
	release_lock
	umask 022
}

check_tag() {
	[[ $1 =~ $TAG_RE ]] ||
		die "the $2 tag '$1' is not a release tag like v16.60.2 (it must match $TAG_RE); nothing was changed"
}

# Both Redis instances must answer before a migrate starts. frappe reads a cache that is down
# as an empty one instead of stopping, so a migrate started then fails partway through, after
# it has already changed the database. The addresses are the ones frappe itself uses: the
# redis_cache and redis_queue keys of sites/common_site_config.json, behind frappe's two
# environment overrides and before its two defaults (frappe/config.py:123-129 at v16.60.2).
# They are asked with the bench's own Python and Redis client, so a URL with TLS, a socket path
# or a password works as it does for frappe; a password is never printed. $1 says what state
# the bench is in when the check fails.
check_redis() {
	local python=$BENCH_DIR/env/bin/python status=0
	[ -x "$python" ] || die "cannot check Redis: the bench has no env/bin/python; $1"
	run "$python" - "$BENCH_DIR/sites/common_site_config.json" "$PROG" <<'PY' || status=$?
import json
import os
import sys
from urllib.parse import urlsplit

path, prog = sys.argv[1:3]
INSTANCES = (
	("redis_cache", "FRAPPE_REDIS_CACHE", "redis://127.0.0.1:13311"),
	("redis_queue", "FRAPPE_REDIS_QUEUE", "redis://127.0.0.1:11311"),
)


def shown(url):
	parts = urlsplit(url)
	if parts.scheme == "unix":
		return f"unix://{parts.path}"
	return f"{parts.scheme}://{parts.hostname}:{parts.port or 6379}"


try:
	with open(path, encoding="utf-8") as handle:
		conf = json.load(handle)
	import redis
except Exception as exc:
	print(f"{prog}: could not check Redis: {type(exc).__name__}: {exc}", file=sys.stderr)
	sys.exit(2)

down = 0
for key, env, default in INSTANCES:
	if conf.get(f"{key}_sentinel_enabled"):
		print(f"{prog}: {key} is reached through Redis Sentinel; not checked here")
		continue
	url = os.environ.get(env) or conf.get(key) or default
	if not isinstance(url, str):
		down += 1
		print(f"{prog}: {key} in {path} is not a URL", file=sys.stderr)
		continue
	where, secret, refused = key, None, None
	try:
		where, secret = f"{key} at {shown(url)}", urlsplit(url).password
		redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5).ping()
	except (redis.exceptions.AuthenticationError, redis.exceptions.ResponseError) as exc:
		refused = exc
	except Exception as exc:
		down += 1
		reason = str(exc).replace(secret, "***") if secret else str(exc)
		print(f"{prog}: {where} did not answer: {type(exc).__name__}: {reason}", file=sys.stderr)
		continue
	if refused is None:
		print(f"{prog}: {where} answers")
	elif key == "redis_queue":
		# frappe can sign in to the queue with a user of its own (use_rq_auth), which this
		# check does not have: the instance is up, and that is all this can say.
		print(f"{prog}: {where} answers (it asks for a sign-in, which this check does not send)")
	else:
		# frappe has only this URL for the cache, so it would be refused the same way.
		down += 1
		print(f"{prog}: {where} refused the sign-in: {type(refused).__name__}", file=sys.stderr)
sys.exit(1 if down else 0)
PY
	case $status in
	0) ;;
	1) die "Redis is not ready, and a migrate started now would stop partway; $1. Start Redis (sudo systemctl start frappe-bench starts both instances), then run the same command again" ;;
	*) die "Redis could not be checked (the reason is above); $1" ;;
	esac
}

# The remote bench itself pulls from: `upstream` when there is one, else the first
# (bench.utils.app.get_remote, bench v5.31.1).
app_remote() {
	local remotes
	remotes=$(git -C "$1" remote)
	if [[ $'\n'$remotes$'\n' == *$'\n'upstream$'\n'* ]]; then
		printf 'upstream\n'
	elif [ -n "$remotes" ]; then
		printf '%s\n' "${remotes%%$'\n'*}"
	else
		return 1
	fi
}

# One run at a time on the bench: an exclusive flock on <bench>/$RUN_LOCK_NAME, held on file
# descriptor 8 until the script ends. infra/cloudbuild-deploy.yaml takes the same file for a
# deploy's whole chain.
acquire_run_lock() {
	local wait_s lock=$BENCH_DIR/$RUN_LOCK_NAME
	command -v flock >/dev/null ||
		die "flock is not installed; it ships in util-linux (sudo apt-get install util-linux); nothing was changed"
	wait_s=${PRE_MIGRATE_LOCK_WAIT_S:-900}
	[[ $wait_s =~ ^[0-9]+$ ]] || die "PRE_MIGRATE_LOCK_WAIT_S must be a whole number of seconds; nothing was changed"
	exec 8>>"$lock" || die "could not open the lock file $lock; nothing was changed"
	flock -n 8 && return 0
	if [ "$wait_s" -gt 0 ]; then
		say "a deploy or another update is running; waiting up to ${wait_s}s for $lock"
		flock -w "$wait_s" 8 && return 0
	fi
	die "a deploy or another update still held $lock after ${wait_s}s (PRE_MIGRATE_LOCK_WAIT_S); nothing was changed"
}

# The version an app's code declares, MAJOR.MINOR.PATCH: `__version__` in its package's
# __init__.py, which is what frappe reports as the installed version.
installed_version() {
	local line
	line=$(grep -m1 -E "^__version__ *= *[\"'][0-9]+\.[0-9]+\.[0-9]+" "apps/$1/$1/__init__.py" 2>/dev/null) || return 1
	[[ $line =~ ([0-9]+\.[0-9]+\.[0-9]+) ]] || return 1
	printf '%s\n' "${BASH_REMATCH[1]}"
}

# The script installs exactly the tags it is given, so an old command pasted again would take
# an app back. A tag lower than the version the app declares now is refused, unless a person
# sets ALLOW_DOWNGRADE=1. An equal version is not a downgrade: the same command run again
# after a failure must go through.
check_not_a_downgrade() {
	local app=$1 tag=$2 target have
	target=${tag#v}
	if [ "${ALLOW_DOWNGRADE:-}" = 1 ]; then
		say "ALLOW_DOWNGRADE=1: $app is not checked for a downgrade"
		return 0
	fi
	have=$(installed_version "$app") ||
		die "could not read the version of $app that is installed (apps/$app/$app/__init__.py), so a downgrade cannot be ruled out; nothing was changed. To go on without this check, set ALLOW_DOWNGRADE=1"
	if [ "$target" != "$have" ] && [ "$(printf '%s\n%s\n' "$target" "$have" | sort -V | head -n 1)" = "$target" ]; then
		die "$tag is lower than the $app that is installed ($have); nothing was changed. Name the release you mean to install, or set ALLOW_DOWNGRADE=1 to go back on purpose"
	fi
	if [ "$target" = "$have" ] &&
		[ "$(git -C "apps/$app" rev-parse HEAD)" != "$(git -C "apps/$app" rev-parse "refs/tags/$tag^{commit}" 2>/dev/null)" ]; then
		NOTES+=("$app declares $have, the same version as $tag, but is at another commit ($(git -C "apps/$app" rev-parse --short HEAD)); the checkout moves it to the tag")
	fi
}

is_generated() {
	local file
	for file in "${GENERATED_FILES[@]}"; do
		[ "$1" = "$file" ] && return 0
	done
	return 1
}

# An app's changes to tracked files, one path per line, leaving out GENERATED_FILES.
dirty_files() {
	local line path
	git -C "$1" status --porcelain --untracked-files=no 2>/dev/null | while IFS= read -r line; do
		path=${line:3}
		is_generated "$path" || printf '%s\n' "$path"
	done
}

# Put each GENERATED_FILES entry an app tracks back to its committed copy, when a build changed it.
reset_generated() {
	local file
	for file in "${GENERATED_FILES[@]}"; do
		git -C "$1" ls-files --error-unmatch -- "$file" >/dev/null 2>&1 || continue
		git -C "$1" diff --quiet -- "$file" && continue
		run git -C "$1" checkout --quiet -- "$file"
		say "put $1/$file back to its committed copy (bench build rewrites it)"
	done
}

# The mark mark_upstream leaves, read into MARK_*: MARK_PHASE is "" when there is none, "unreadable"
# when the file is not one, and otherwise started or finished, with the pair and the UTC time. A
# started mark from this script also names the commits that update started from and the backup taken
# before it (MARK_WAS_*, MARK_BACKUP); one from an older script does not.
read_mark() {
	local file=$BENCH_DIR/upstream-auto/$UPSTREAM_STATE_NAME phase="" frappe="" erpnext="" at="" was_f="" was_e="" backup=""
	MARK_PHASE="" MARK_FRAPPE="" MARK_ERPNEXT="" MARK_AT="" MARK_WAS_FRAPPE="" MARK_WAS_ERPNEXT="" MARK_BACKUP=""
	[ -f "$file" ] || return 0
	read -r phase frappe erpnext at was_f was_e backup _ <"$file" || true
	if ! { [[ $phase =~ ^(started|finished)$ ]] && [[ $frappe =~ $TAG_RE ]] && [[ $erpnext =~ $TAG_RE ]] && [[ $at =~ $RUN_RE ]]; }; then
		MARK_PHASE=unreadable
		return 0
	fi
	MARK_PHASE=$phase MARK_FRAPPE=$frappe MARK_ERPNEXT=$erpnext MARK_AT=$at
	if [[ $was_f =~ ^[0-9a-f]{40}$ ]] && [[ $was_e =~ ^[0-9a-f]{40}$ ]]; then
		MARK_WAS_FRAPPE=$was_f MARK_WAS_ERPNEXT=$was_e
	fi
	if [[ $backup =~ $RUN_RE ]]; then MARK_BACKUP=$backup; fi
	return 0
}

# Mark how far an update got, for `state`: just before the code is switched,
#   started <frappe-tag> <erpnext-tag> <UTC> <frappe commit before> <erpnext commit before> <backup run>
# and "finished <frappe-tag> <erpnext-tag> <UTC>" once the build is done. A started line with no
# finished one is an update that switched the code and stopped. That holds even when frappe had
# already stamped the new versions into tabInstalled Application, which it does before after_migrate,
# before the build and before this script's last steps, so comparing versions alone cannot see it.
#
# The commits and the backup are the way back. A run again over the same pair, while the code is
# still on the switched commits, keeps the first attempt's, even when that backup is gone: its own
# "before" is the half-finished state, and the first backup is the only copy of the database from
# before the update (prune spares it). Such a run is a re-run (RERUN=1), and upstream_failed prints
# the first attempt's way back. A run that starts from the commits the mark names (the earlier
# attempt was restored) is a fresh start and marks its own. A mark that cannot be written is a
# warning, never a failed update.
mark_upstream() {
	local dir=$BENCH_DIR/upstream-auto line was_f=${WAS[frappe]:-} was_e=${WAS[erpnext]:-} backup=${LAST_BACKUP##*/}
	if [ ! -d "$dir" ] && ! mkdir -m 700 -- "$dir" 2>/dev/null; then
		warn "could not create $dir, so this update's progress is not marked"
		return 0
	fi
	line="$1 ${TAGS[frappe]} ${TAGS[erpnext]} $(date -u +%Y%m%dT%H%M%SZ)"
	if [ "$1" = started ]; then
		read_mark
		if [ "$MARK_PHASE" = started ] && [ "$MARK_FRAPPE" = "${TAGS[frappe]}" ] && [ "$MARK_ERPNEXT" = "${TAGS[erpnext]}" ] &&
			[ -n "$MARK_WAS_FRAPPE" ] && { [ "$MARK_WAS_FRAPPE" != "$was_f" ] || [ "$MARK_WAS_ERPNEXT" != "$was_e" ]; }; then
			say "a run again over an unfinished update: keeping its first attempt's commits and backup as the way back"
			was_f=$MARK_WAS_FRAPPE was_e=$MARK_WAS_ERPNEXT backup=$MARK_BACKUP
			RERUN=1 WAY_FRAPPE=$MARK_WAS_FRAPPE WAY_ERPNEXT=$MARK_WAS_ERPNEXT WAY_BACKUP=$MARK_BACKUP
		fi
		line+=" ${was_f:--} ${was_e:--} ${backup:--}"
	fi
	printf '%s\n' "$line" >"$dir/$UPSTREAM_STATE_NAME" || warn "could not write $dir/$UPSTREAM_STATE_NAME"
}

# A person's way to settle a mark by hand (see the header). The old line stays beside it.
clear_mark() {
	local file=$BENCH_DIR/upstream-auto/$UPSTREAM_STATE_NAME
	check_bench
	acquire_run_lock
	if [ ! -f "$file" ]; then
		say "there is no mark to clear ($file)"
		return 0
	fi
	say "clearing the mark: $(head -c 300 -- "$file")"
	mv -f -- "$file" "$file.cleared" || die "could not move $file aside; nothing was changed"
	say "cleared; the old line is in $file.cleared"
}

upstream_failed() {
	local app root=${LAST_BACKUP%/*} gone=""
	{
		say "UPSTREAM UPDATE FAILED after the code was switched; the bench was not restarted."
		if [ "$RERUN" -eq 1 ]; then
			# This run's own "before" is the half-finished state: never print it as the way back.
			say "this was a run again over an unfinished update; the way back is still its first attempt's:"
			if [ -n "$WAY_BACKUP" ]; then
				[ -d "$root/$WAY_BACKUP" ] || gone=" (no longer there)"
				say "the database backup taken before the first attempt's switch is in $root/$WAY_BACKUP$gone"
			else
				say "the mark names no backup from before the first attempt"
			fi
			say "frappe was at commit $WAY_FRAPPE and erpnext at commit $WAY_ERPNEXT before the first attempt"
			say "this run's own backup, $LAST_BACKUP, was taken during the re-run, of the half-migrated database: it is no way back"
		else
			say "the database backup taken before the switch is in $LAST_BACKUP"
			for app in "${UPSTREAM_APPS[@]}"; do
				say "$app was at commit ${WAS[$app]:-unknown} before this run"
			done
		fi
		say "to go back, follow 'Restoring a pre-migrate backup' in infra/README.md"
	} >&2
}

upstream() {
	[ "$#" -eq 2 ] || usage
	local app dir tag remote note
	check_tag "$1" frappe
	check_tag "$2" erpnext
	TAGS=([frappe]=$1 [erpnext]=$2)
	check_bench
	acquire_run_lock

	# Every check before anything changes: a clean checkout, the tag fetched and found, no
	# downgrade, and both Redis instances answering.
	for app in "${UPSTREAM_APPS[@]}"; do
		dir=apps/$app
		tag=${TAGS[$app]}
		git -C "$dir" rev-parse --git-dir >/dev/null 2>&1 || die "$dir is not a git checkout; nothing was changed"
		if [ -n "$(dirty_files "$dir")" ]; then
			die "$dir has changes to tracked files; nothing was changed. See them with: git -C $BENCH_DIR/$dir status"
		fi
		remote=$(app_remote "$dir") || die "$dir has no git remote; nothing was changed"
		say "fetching $tag of $app from $remote"
		run git -C "$dir" fetch --quiet --no-tags "$remote" "refs/tags/$tag:refs/tags/$tag" ||
			die "could not fetch the tag $tag of $app from $remote; nothing was changed"
		git -C "$dir" rev-parse --verify --quiet "refs/tags/$tag^{commit}" >/dev/null ||
			die "the tag $tag of $app does not name a commit; nothing was changed"
		check_not_a_downgrade "$app" "$tag"
		WAS[$app]=$(git -C "$dir" rev-parse HEAD)
	done
	for note in ${NOTES[@]+"${NOTES[@]}"}; do say "note: $note"; done
	check_redis "nothing was changed"

	take_backup

	mark_upstream started
	SWITCHED=1
	for app in "${UPSTREAM_APPS[@]}"; do
		tag=${TAGS[$app]}
		reset_generated "apps/$app"
		run git -C "apps/$app" -c advice.detachedHead=false checkout --quiet --detach "refs/tags/$tag"
		say "$app is now at $tag (was ${WAS[$app]})"
	done
	run bench setup requirements
	# Again, now that the backup and the installs have taken their time.
	check_redis "the code was switched but nothing was migrated"
	run bench --site all migrate
	run bench build
	for app in "${UPSTREAM_APPS[@]}"; do reset_generated "apps/$app"; done
	mark_upstream finished
	SWITCHED=0
	say "frappe ${TAGS[frappe]} and erpnext ${TAGS[erpnext]} are installed and migrated."
	say "restart the bench now: sudo systemctl restart frappe-bench"
}

# --- An app deploy, under bench-run's lock --------------------------------------------------

# Whether descriptor 8 is <bench>/$RUN_LOCK_NAME and this process holds the lock on it. flock on a
# descriptor whose open file already holds the lock succeeds at once, and fails while another
# open of the file holds it, so this tells the lock bench-run handed over from someone else's.
holds_run_lock() {
	local lock=$BENCH_DIR/$RUN_LOCK_NAME on_8
	command -v flock >/dev/null || return 1
	on_8=$(stat -L -c '%d:%i' /dev/fd/8 2>/dev/null) || return 1
	[ "$on_8" = "$(stat -c '%d:%i' -- "$lock" 2>/dev/null)" ] || return 1
	flock -n 8
}

# The steps the deploy script's chain (infra/deploy/cloudbuild_deploy.sh) runs after its fetch, in
# its order, each stopping the deploy when it fails: the Redis check, the backup, this app's code,
# migrate, build and both Redis flushes. bench-run took the bench's lock before its fetch, because the fetch replaces this
# script, and hands it over on descriptor 8. So this never takes the lock itself; it refuses to run
# without it, and `run` keeps it from every command started here.
#
# With a commit, the code goes to exactly that commit. bench-run 2 has already seen that the fetched
# main is it, and FETCH_HEAD is only a file that any later `git fetch` in the checkout rewrites, so
# the reset names the commit instead. The commit must already be in the checkout: this never fetches.
deploy() {
	local target=FETCH_HEAD
	check_bench
	holds_run_lock ||
		die "deploy runs only under the bench's lock ($RUN_LOCK_NAME on descriptor 8), as bench-run takes it: sudo -n -u frappe /usr/local/lib/sapphire-deploy/bench-run deploy; nothing was changed"
	if [ "$#" -eq 1 ]; then
		[[ $1 =~ $COMMIT_RE ]] ||
			die "deploy takes one full commit (40 lowercase hex digits), not '$1'; nothing was changed"
		run git -C apps/erpnext_enhancements cat-file -e "$1^{commit}" ||
			die "commit $1 is not in this app's checkout (bench-run fetches main before it runs this); nothing was changed"
		target=$1
		say "deploying exactly $1"
	fi
	check_redis "nothing was changed"
	take_backup
	run git -C apps/erpnext_enhancements reset --hard "$target"
	run bench --site all migrate
	run bench build
	run redis-cli -p 13000 FLUSHDB
	run redis-cli -p 11000 FLUSHDB
}

# --- What the automatic update asks a VM (infra/upstream_auto.py) ---------------------------

# The one site the three subcommands below speak for. They write to or read from one site's
# database, and production and the test VM each have one; with more, nobody could say which.
only_site() {
	local -a sites
	mapfile -t sites < <(list_sites)
	[ "${#sites[@]}" -eq 1 ] || die "this needs exactly one site on the bench, and there are ${#sites[@]}: ${sites[*]:-none}"
	[[ ${sites[0]} =~ $SITE_RE ]] || die "the site name '${sites[0]}' has characters this does not pass on"
	printf '%s\n' "${sites[0]}"
}

# An app's version and commit for the state line, each checked against its own shape so that
# nothing else can reach the JSON.
app_version_or_blank() {
	local version
	version=$(installed_version "$1" 2>/dev/null) || version=""
	[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || version=""
	printf '%s\n' "$version"
}

app_commit_or_blank() {
	local commit
	commit=$(git -C "apps/$1" rev-parse HEAD 2>/dev/null) || commit=""
	[[ $commit =~ ^[0-9a-f]{40}$ ]] || commit=""
	printf '%s\n' "$commit"
}

# An app's dirty tracked files as a JSON array, at most five names, each passed only when it is
# made of characters that cannot break the JSON; any other name is counted, not printed.
dirty_json() {
	local path out="" n=0 hidden=0
	while IFS= read -r path; do
		[ -n "$path" ] || continue
		if [[ $path =~ ^[A-Za-z0-9._/@+-]+$ ]] && [ "$n" -lt 5 ]; then
			out+="${out:+,}\"$path\""
			n=$((n + 1))
		else
			hidden=$((hidden + 1))
		fi
	done < <(dirty_files "apps/$1")
	if [ "$hidden" -gt 0 ]; then out+="${out:+,}\"(and $hidden more)\""; fi
	printf '[%s]' "$out"
}

# A migrate the bench's lock does not see: one started by hand with `bench migrate`, or a
# deploy's still finishing on the VM after its build ended. frappe holds
# sites/<site>/locks/bench_migrate.lock (a flock, frappe/utils/synchronization.py) for the whole
# migrate; the process check covers a migrate that has not taken it yet.
migrate_busy() {
	local lock=$BENCH_DIR/sites/$1/locks/bench_migrate.lock
	if [ -f "$lock" ]; then
		exec 6>>"$lock" || return 0
		if ! flock -n 6; then
			exec 6>&-
			printf 'a migrate holds sites/%s/locks/bench_migrate.lock\n' "$1"
			return 0
		fi
		flock -u 6
		exec 6>&-
	fi
	if command -v pgrep >/dev/null && pgrep -u "$(id -u)" -f -- '(bench|frappe)( .*)? migrate( |$)' >/dev/null 2>&1; then
		printf 'a bench migrate process is running\n'
	fi
}

# The bench's units as a JSON array: each one's state, its automatic restarts (NRestarts, which a
# start by hand or by a deploy sets back to 0) and how long it has been up. A value that cannot be
# read is -1, and the run treats that as closed.
units_json() {
	local unit load active restarts entered now out=""
	if ! command -v systemctl >/dev/null; then
		printf '[]'
		return 0
	fi
	now=$(date +%s)
	for unit in "${BENCH_UNITS[@]}"; do
		load=$(systemctl show -p LoadState --value -- "$unit" 2>/dev/null) || continue
		[ "$load" = loaded ] || continue
		active=$(systemctl show -p ActiveState --value -- "$unit" 2>/dev/null) || active=unknown
		restarts=$(systemctl show -p NRestarts --value -- "$unit" 2>/dev/null) || restarts=""
		entered=$(systemctl show --timestamp=unix -p ActiveEnterTimestamp --value -- "$unit" 2>/dev/null) || entered=""
		entered=${entered#@}
		if ! [[ $entered =~ ^[0-9]+$ ]]; then
			entered=$(date -d "$(systemctl show -p ActiveEnterTimestamp --value -- "$unit" 2>/dev/null)" +%s 2>/dev/null) || entered=""
		fi
		[[ $active =~ ^[a-z-]+$ ]] || active=unknown
		[[ $restarts =~ ^[0-9]+$ ]] || restarts=-1
		if [[ $entered =~ ^[0-9]+$ ]] && [ "$entered" -gt 0 ] && [ "$entered" -le "$now" ]; then
			entered=$((now - entered))
		else
			entered=-1
		fi
		out+="${out:+,}{\"unit\":\"$unit\",\"active\":\"$active\",\"restarts\":$restarts,\"active_for_s\":$entered}"
	done
	printf '[%s]' "$out"
}

# Where the last `upstream` got to, from mark_upstream, as a JSON object ({} when it never ran).
# Every value has passed read_mark's pattern for it, so none can break the JSON.
upstream_json() {
	read_mark
	case $MARK_PHASE in
	"") printf '{}' ;;
	unreadable) printf '{"phase":"unreadable"}' ;;
	*)
		printf '{"phase":"%s","frappe":"%s","erpnext":"%s","at":"%s","was_frappe":"%s","was_erpnext":"%s","backup":"%s"}' \
			"$MARK_PHASE" "$MARK_FRAPPE" "$MARK_ERPNEXT" "$MARK_AT" "$MARK_WAS_FRAPPE" "$MARK_WAS_ERPNEXT" "$MARK_BACKUP"
		;;
	esac
}

# Every app's version as its code declares it (`__version__`), as a JSON object. The run compares
# each with what tabInstalled Application holds, so a deploy whose migrate stopped partway (as on
# 2026-12-01, when prod ran 1.851.0's code on a database still at 1.849.1) is seen, not only an
# update of frappe or erpnext.
versions_json() {
	local path app line out="" re="[\"']([0-9A-Za-z.+-]+)[\"']"
	for path in "$BENCH_DIR"/apps/*/; do
		app=${path%/}
		app=${app##*/}
		[[ $app =~ $APP_RE ]] || continue
		line=$(grep -m1 -E "^__version__ *= *[\"'][0-9A-Za-z.+-]+[\"']" "apps/$app/$app/__init__.py" 2>/dev/null) || continue
		[[ $line =~ $re ]] || continue
		out+="${out:+,}\"$app\":\"${BASH_REMATCH[1]}\""
	done
	printf '{%s}' "$out"
}

# Whether each account's processes are kept out of sight of the other accounts on this VM
# (v1.921.0, infra/configs/proc_hidepid.sh, runbook infra/docs/process-privacy.md):
#   hidden   /proc is mounted with hidepid, and the bus policy keeps systemd's process lists to root;
#   partly   /proc is hidden, but the bus policy is missing, so systemd still lists them to anyone;
#   visible  /proc is not hidden;
#   unknown  findmnt cannot say.
# Only reported: nothing refuses on it. PROC_DBUS_POLICY moves the policy's path for the tests.
proc_privacy() {
	local opts policy=${PROC_DBUS_POLICY:-/etc/dbus-1/system.d/procview-systemd1.conf}
	opts=$(run findmnt -n -o OPTIONS /proc 2>/dev/null) || {
		printf unknown
		return 0
	}
	case ",$opts," in
	*,hidepid=invisible,* | *,hidepid=2,*) ;;
	*)
		printf visible
		return 0
		;;
	esac
	if [ -f "$policy" ]; then
		printf hidden
	else
		printf partly
	fi
}

# Read-only. The bench's own state as one JSON line, then ERPNext's. The locks are only looked at:
# each held for an instant and let go before anything else runs.
state() {
	local site lock=held busy run_version
	check_bench
	site=$(only_site)
	command -v flock >/dev/null || die "flock is not installed; it ships in util-linux"
	exec 7>>"$BENCH_DIR/$RUN_LOCK_NAME" || die "could not open the lock file $BENCH_DIR/$RUN_LOCK_NAME"
	if flock -n 7; then
		lock=free
		flock -u 7
	fi
	exec 7>&-
	busy=$(migrate_busy "$site")
	run_version=${BENCH_RUN_VERSION:-}
	run_version=${run_version//[^0-9]/}
	# bench_run: the version of bench-run that started this (infra/configs/deploy_sudo/bench-run),
	# blank when a person or the old chain ran it. Digits only reach the JSON.
	# app_commit: the commit of this app the bench runs (v1.877.0). A prod deploy compares it with the
	# commit that was approved (infra/cloudbuild-deploy.yaml), and the automatic update holds while it
	# is not the commit the update's own pre-flight reads (infra/upstream_auto.py).
	# proc: whether other accounts' processes are hidden (proc_privacy, v1.921.0).
	printf '%s{"kind":"bench","site":"%s","lock":"%s","busy":"%s","bench_run":"%s","app_commit":"%s","apps":{"frappe":{"version":"%s","commit":"%s"},"erpnext":{"version":"%s","commit":"%s"}},"dirty":{"frappe":%s,"erpnext":%s},"units":%s,"upstream":%s,"versions":%s,"proc":"%s"}\n' \
		"$MARKER" "$site" "$lock" "$busy" "$run_version" "$(app_commit_or_blank erpnext_enhancements)" \
		"$(app_version_or_blank frappe)" "$(app_commit_or_blank frappe)" \
		"$(app_version_or_blank erpnext)" "$(app_commit_or_blank erpnext)" \
		"$(dirty_json frappe)" "$(dirty_json erpnext)" \
		"$(units_json)" "$(upstream_json)" "$(versions_json)" "$(proc_privacy)"
	run bench --site "$site" execute "$AGENT.state"
}

# One Platform Update record, from the JSON on standard input. The JSON is never put on a
# command line: it goes into a file only the bench's owner can read, and the file's name, which
# this script makes from safe characters, is all bench is given.
record() {
	local site dir file size
	check_bench
	site=$(only_site)
	dir=$BENCH_DIR/upstream-auto
	[[ $dir =~ $SAFE_PATH_RE ]] || die "the bench's path '$BENCH_DIR' has characters this does not pass on"
	umask 077
	mkdir -p -- "$dir" || die "could not create $dir"
	chmod 700 -- "$dir"
	file=$dir/record-$(date -u +%Y%m%dT%H%M%SZ)-$$.json
	RECORD_FILE=$file
	head -c $((RECORD_MAX_BYTES + 1)) >"$file" || die "could not read the record from standard input"
	umask 022
	size=$(wc -c <"$file")
	[ "$size" -gt 0 ] || die "no record was given on standard input"
	[ "$size" -le "$RECORD_MAX_BYTES" ] || die "the record is larger than $RECORD_MAX_BYTES bytes"
	run bench --site "$site" execute "$AGENT.record" --kwargs "{'path': '$file'}"
}

# The web checks, then ERPNext's own. The 2026-11-23 outage answered the ping and read the
# database while every page, /login included, errored, and the 2026-12-01 crash loop answered
# between its crashes, so neither a ping nor one look is enough:
#   - /api/method/ping from the web workers, asked directly on the address bench's config gives
#     them (127.0.0.1:webserver_port: gunicorn's bind after the cutover, infra/configs/gunicorn.conf.py,
#     and `bench serve` under honcho before it) with the site's name as the host, a few minutes of
#     tries for a restart that is still coming up;
#   - then a watch of UPSTREAM_HEALTH_WATCH_S seconds (default 300) over the bench's units: their
#     restart counts and uptimes before and after, so a crash loop shows;
#   - then the ping again and /login;
#   - one hashed bundle named in sites/assets/assets.json: on disk (the build ran) and served by
#     nginx (127.0.0.1:UPSTREAM_HEALTH_NGINX_PORT, default 80).
# <baseline_until>, when given, ends the 7 days of Error Log that count as already known: a retry
# passes the first attempt's start, so that attempt's errors are not taken as old ones.
health() {
	[ "$#" -ge 1 ] && [ "$#" -le 2 ] || usage
	local since=$1 baseline=${2:-} site port nginx_port code=000 login=000 tries=0 max wait_s
	local asset status=000 on_disk=false python=$BENCH_DIR/env/bin/python watch_s waited=0 step before after
	[[ $since =~ $SINCE_RE ]] || die "the time '$since' is not like 2026-12-01T02:45:00"
	if [ -n "$baseline" ] && ! [[ $baseline =~ $SINCE_RE ]]; then
		die "the time '$baseline' is not like 2026-12-01T02:45:00"
	fi
	max=${UPSTREAM_HEALTH_TRIES:-36}
	wait_s=${UPSTREAM_HEALTH_WAIT_S:-5}
	nginx_port=${UPSTREAM_HEALTH_NGINX_PORT:-80}
	watch_s=${UPSTREAM_HEALTH_WATCH_S:-300}
	[[ $watch_s =~ ^[0-9]+$ ]] || die "UPSTREAM_HEALTH_WATCH_S must be a whole number of seconds"
	[[ $max =~ ^[1-9][0-9]*$ ]] || die "UPSTREAM_HEALTH_TRIES must be a whole number above 0"
	[[ $wait_s =~ ^[0-9]+$ ]] || die "UPSTREAM_HEALTH_WAIT_S must be a whole number of seconds"
	[[ $nginx_port =~ ^[0-9]+$ ]] || die "UPSTREAM_HEALTH_NGINX_PORT must be a port number"
	check_bench
	site=$(only_site)
	command -v curl >/dev/null || die "curl is not installed"
	[ -x "$python" ] || die "the bench has no env/bin/python"
	port=$(run "$python" -c 'import json, sys; print(int(json.load(open(sys.argv[1])).get("webserver_port") or 8000))' \
		"$BENCH_DIR/sites/common_site_config.json") || die "could not read webserver_port from sites/common_site_config.json"
	[[ $port =~ ^[0-9]+$ ]] || die "webserver_port is not a port number"
	while [ "$tries" -lt "$max" ]; do
		tries=$((tries + 1))
		code=$(run curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H "Host: $site" \
			"http://127.0.0.1:$port/api/method/ping" || true)
		[[ $code =~ ^[0-9]{3}$ ]] || code=000
		if [ "$code" = 200 ]; then break; fi
		if [ "$tries" -lt "$max" ]; then sleep "$wait_s"; fi
	done
	if [ "$code" = 200 ]; then
		before=$(units_json)
		while [ "$waited" -lt "$watch_s" ]; do
			step=$((watch_s - waited))
			if [ "$step" -gt 15 ]; then step=15; fi
			sleep "$step"
			waited=$((waited + step))
		done
		after=$(units_json)
		printf '%s{"kind":"units","watched_s":%d,"before":%s,"after":%s}\n' "$MARKER" "$waited" "$before" "$after"
		code=$(run curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H "Host: $site" \
			"http://127.0.0.1:$port/api/method/ping" || true)
		[[ $code =~ ^[0-9]{3}$ ]] || code=000
		login=$(run curl -s -o /dev/null -w '%{http_code}' --max-time 30 -H "Host: $site" \
			"http://127.0.0.1:$port/login" || true)
		[[ $login =~ ^[0-9]{3}$ ]] || login=000
	fi
	printf '%s{"kind":"web","status":%d,"tries":%d,"login":%d}\n' "$MARKER" "$((10#$code))" "$tries" "$((10#$login))"
	asset=$(run "$python" - "$BENCH_DIR/sites/assets/assets.json" <<'PY'
import json
import re
import sys

try:
	with open(sys.argv[1], encoding="utf-8") as handle:
		data = json.load(handle)
except Exception:
	print("ERROR assets.json could not be read")
	sys.exit(0)
if not isinstance(data, dict):
	print("ERROR assets.json is not a map")
	sys.exit(0)
path = data.get("desk.bundle.js")
if not isinstance(path, str):
	path = next((v for k, v in sorted(data.items()) if k.endswith(".bundle.js") and isinstance(v, str)), "")
print(path if re.match(r"^/assets/[A-Za-z0-9/._-]+$", path) else "ERROR no bundle named in assets.json")
PY
	) || asset="ERROR assets.json could not be read"
	if [[ $asset == /assets/* ]]; then
		[ -s "$BENCH_DIR/sites$asset" ] && on_disk=true
		status=$(run curl -s -o /dev/null -w '%{http_code}' --max-time 20 -H "Host: $site" \
			"http://127.0.0.1:$nginx_port$asset" || true)
		[[ $status =~ ^[0-9]{3}$ ]] || status=000
		printf '%s{"kind":"assets","path":"%s","on_disk":%s,"status":%d}\n' "$MARKER" "$asset" "$on_disk" "$((10#$status))"
	else
		printf '%s{"kind":"assets","error":"%s"}\n' "$MARKER" "${asset#ERROR }"
	fi
	run bench --site "$site" execute "$AGENT.health" --kwargs "{'since': '$since', 'baseline_until': '$baseline'}"
}

# The one EXIT trap. A backup that did not finish is removed, while its directory still
# carries its unfinished name, and an update that failed after the switch says where things
# stand. A signal ends the script through here too: bash runs the trap once the command it
# is waiting for has returned, so the locks stay held until that command is really gone.
# shellcheck disable=SC2317,SC2329  # called from the traps set in main
on_exit() {
	local status=$?
	trap - EXIT
	if [ -n "$PARTIAL" ] && [ -d "$PARTIAL" ]; then
		rm -rf -- "${PARTIAL:?}" || warn "could not remove the unfinished backup $PARTIAL; the next backup removes it"
	fi
	if [ -n "$RECORD_FILE" ] && [ -f "$RECORD_FILE" ]; then
		rm -f -- "$RECORD_FILE" || warn "could not remove $RECORD_FILE"
	fi
	if [ "$SWITCHED" -eq 1 ] && [ "$status" -ne 0 ]; then
		upstream_failed
	fi
	exit "$status"
}

main() {
	trap on_exit EXIT
	trap 'exit 129' HUP
	trap 'exit 130' INT
	trap 'exit 143' TERM
	case ${1:-} in
	backup)
		[ "$#" -eq 1 ] || usage
		check_bench
		take_backup
		;;
	upstream)
		shift
		upstream "$@"
		;;
	deploy)
		{ [ "$#" -eq 1 ] || [ "$#" -eq 2 ]; } || usage
		shift
		deploy "$@"
		;;
	redis)
		[ "$#" -eq 1 ] || usage
		check_bench
		check_redis "nothing was changed"
		;;
	clear-mark)
		[ "$#" -eq 1 ] || usage
		clear_mark
		;;
	state)
		[ "$#" -eq 1 ] || usage
		state
		;;
	record)
		[ "$#" -eq 1 ] || usage
		record
		;;
	health)
		shift
		health "$@"
		;;
	*) usage ;;
	esac
}

main "$@"
