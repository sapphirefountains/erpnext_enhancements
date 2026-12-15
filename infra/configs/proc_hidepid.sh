#!/bin/bash
# Keep every process on this VM out of sight of the other accounts: /proc mounted with
# hidepid=invisible, and systemd's process lists kept to root. Runbook: infra/docs/process-privacy.md.
#
#   sudo bash proc_hidepid.sh           hide them (startup_script.sh runs this at every boot)
#   bash proc_hidepid.sh --check        say whether they are hidden; change nothing
#   sudo bash proc_hidepid.sh --off     show them again, until the next boot
#
# Why. Hardening. On a stock Debian VM every account can read every other account's processes,
# command lines included, and a command line is not always meant for every account. With
# hidepid=invisible a process's /proc entry is visible only to its own account, to root holding
# CAP_SYS_PTRACE, and to members of the gid= group.
#
# The group. systemd treats a system-wide hidepid as unsupported, and with reason: a root service
# without CAP_SYS_PTRACE is shut out like any other account. systemd-logind is one
# (CapabilityBoundingSet, systemd 252 on Debian 12). It must see the process an SSH sign-in
# comes from to register the session. polkit, where it is installed, runs as its own user and
# must see the process that asks it. Each gets the group procview through a drop-in
# (SupplementaryGroups=). polkitd also switches to its own account itself, resetting its groups
# from /etc/group (polkit 122, src/polkitbackend/polkitd.c become_user), which drops the
# drop-in's group, so its account joins the group as well (MEMBERS). /proc is remounted only once
# every one of them that is running carries that group. A unit or account that does not exist is
# skipped.
#
# systemd's process lists. PID 1 lists any unit's processes, each with its command line, to any
# account that asks over D-Bus (GetUnitProcesses, GetProcesses: systemd 252's own bus policy lets
# every account call them, and PID 1 reads the command lines as root). hidepid cannot reach that,
# so a bus policy in /etc/dbus-1/system.d, read after systemd's own in /usr/share, refuses both to
# every account but root. After the remount the script asks as nobody and as root, and fails
# unless nobody is refused and root answered. As a plain account, `systemctl status` then shows
# no process list. sudo shows it.
#
# It is not written to /etc/fstab, on purpose. A boot that went wrong with it would go wrong at
# every boot after, and only a sign-in could take it out. startup_script.sh applies it at each
# boot instead, unless the instance metadata attribute proc-hidepid is "off". So that attribute
# and a reset undo the mount without anyone signing in, and --off undoes both at once. The bus
# policy outlives a reboot, but it refuses only a list of processes, never a sign-in.
#
# The environment overrides (SYSTEMD_DIR, DBUS_DIR, SYSTEMCTL, BUSCTL, RUNUSER, PROC_DIR, MOUNT,
# FINDMNT, GETENT, GROUPADD, GPASSWD, REQUIRE_ROOT) exist for tests/test_proc_hidepid.py; on a VM,
# run it bare.
set -euo pipefail

SYSTEMD_DIR=${SYSTEMD_DIR:-/etc/systemd/system}
DBUS_DIR=${DBUS_DIR:-/etc/dbus-1/system.d}
SYSTEMCTL=${SYSTEMCTL:-systemctl}
BUSCTL=${BUSCTL:-busctl}
RUNUSER=${RUNUSER:-runuser}
PROC_DIR=${PROC_DIR:-/proc}
MOUNT=${MOUNT:-mount}
FINDMNT=${FINDMNT:-findmnt}
GETENT=${GETENT:-getent}
GROUPADD=${GROUPADD:-groupadd}
GPASSWD=${GPASSWD:-gpasswd}
REQUIRE_ROOT=${REQUIRE_ROOT:-1}

readonly GROUP=procview
# The services that must still see every process. Each is skipped where it is not installed.
readonly UNITS="systemd-logind.service polkit.service"
# account:unit for the services that switch to their own account and reset their groups as they
# do, so that only a membership in /etc/group survives. Each is skipped where the account is absent.
readonly MEMBERS="polkitd:polkit.service"
readonly DROPIN_NAME=procview.conf
# bench_update.sh's `state` looks for this file by name: keep the two in step.
readonly DBUS_POLICY_NAME=procview-systemd1.conf

say() { printf 'proc_hidepid: %s\n' "$*"; }
die() {
	printf 'proc_hidepid: %s\n' "$*" >&2
	exit 1
}

usage() {
	printf 'usage: sudo bash proc_hidepid.sh [--check | --off]\n' >&2
	exit 2
}

need_root() {
	[ "$REQUIRE_ROOT" = 0 ] || [ "$(id -u)" -eq 0 ] || die "run this as root (sudo bash $0); nothing was changed"
}

# The options /proc is mounted with now, comma-separated, as the kernel reports them.
proc_options() {
	"$FINDMNT" -n -o OPTIONS /proc 2>/dev/null || true
}

# Whether /proc hides processes, with the group $1 exempt when one is given. The kernel spells the
# mode "invisible" (since 5.8) and older ones "2"; it reports the group by number.
hidden() {
	local opts
	opts=",$(proc_options),"
	case $opts in
	*,hidepid=invisible,* | *,hidepid=2,*) ;;
	*) return 1 ;;
	esac
	[ -z "${1:-}" ] || [[ $opts == *",gid=$1,"* ]]
}

# The group's id, or nothing before it exists (getent then exits 2, which pipefail would pass on).
group_id() {
	"$GETENT" group "$GROUP" 2>/dev/null | cut -d: -f3 || true
}

# Whether account $1 is listed as a member of the group (the fourth field of its entry).
is_member() {
	local members
	members=$("$GETENT" group "$GROUP" 2>/dev/null | cut -d: -f4 || true)
	[[ ,$members, == *",$1,"* ]]
}

installed() {
	"$SYSTEMCTL" cat -- "$1" >/dev/null 2>&1
}

# The unit's main process, 0 when it is not running. Fails when systemd cannot say, so that the
# gate refuses rather than taking an unanswered question for a stopped service.
main_pid() {
	local pid
	pid=$("$SYSTEMCTL" show -p MainPID --value -- "$1" 2>/dev/null) || return 1
	[[ $pid =~ ^[0-9]+$ ]] || return 1
	printf '%s\n' "$pid"
}

# Whether process $1 carries group $2 among its groups.
carries_group() {
	[ -r "$PROC_DIR/$1/status" ] || return 1
	awk -v gid="$2" '$1 == "Groups:" { for (i = 2; i <= NF; i++) if ($i == gid) found = 1 } END { exit !found }' \
		"$PROC_DIR/$1/status"
}

dropin_text() {
	printf '%s\n' \
		"# erpnext_enhancements: infra/configs/proc_hidepid.sh. This service must see other accounts'" \
		"# processes while /proc is mounted with hidepid=invisible; the group exempts it." \
		"[Service]" \
		"SupplementaryGroups=$GROUP"
}

dbus_policy_text() {
	printf '%s\n' \
		'<?xml version="1.0"?>' \
		'<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"' \
		'  "https://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">' \
		'<!-- erpnext_enhancements: infra/configs/proc_hidepid.sh. systemd lists any unit'"'"'s processes,' \
		'     command lines included, to any account that asks. With /proc hidden, only root may ask:' \
		'     this file is read after systemd'"'"'s own policy, so its refusals win, and root'"'"'s own' \
		'     policy there, applied after every default one, still lets root ask. -->' \
		'<busconfig>' \
		'  <policy context="default">' \
		'    <deny send_destination="org.freedesktop.systemd1" send_member="GetUnitProcesses"/>' \
		'    <deny send_destination="org.freedesktop.systemd1" send_member="GetProcesses"/>' \
		'  </policy>' \
		'</busconfig>'
}

# Whether file $1 holds exactly the text $2 and one closing newline.
holds() {
	[ -f "$1" ] && cmp -s <(printf '%s\n' "$2") "$1"
}

# Write the text $2 and one closing newline to file $1, mode 0644, through a temporary file beside
# it, which is removed again if anything fails.
write_file() {
	local tmp
	mkdir -p -- "$(dirname -- "$1")" || return 1
	tmp=$(mktemp "$1.XXXXXX") || return 1
	if ! { printf '%s\n' "$2" >"$tmp" && chmod 0644 -- "$tmp" && mv -f -- "$tmp" "$1"; }; then
		rm -f -- "$tmp"
		return 1
	fi
}

ask_for_processes() {
	"$@" call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager \
		GetUnitProcesses s init.scope
}

# Whether systemd refuses its process lists to an account other than root, asked as nobody, while
# root is still answered: a refusal from a bus that answers nobody at all would prove nothing.
dbus_refuses() {
	local out
	ask_for_processes "$BUSCTL" >/dev/null 2>&1 || return 1
	if out=$(ask_for_processes "$RUNUSER" -u nobody -- "$BUSCTL" 2>&1); then
		return 1
	fi
	[[ $out == *"Rejected send message"* || $out == *"ccess denied"* || $out == *AccessDenied* ]]
}

check() {
	local gid opts policy=$DBUS_DIR/$DBUS_POLICY_NAME
	gid=$(group_id)
	opts=$(proc_options)
	if [ -n "$gid" ] && hidden "$gid"; then
		if holds "$policy" "$(dbus_policy_text)"; then
			say "hidden: /proc is mounted $opts (group $GROUP is $gid), and $policy keeps systemd's process lists to root"
			return 0
		fi
		say "hidden in /proc ($opts), but systemd still lists every process to every account: $policy is missing or not this script's"
		return 1
	fi
	if hidden; then
		say "hidden, but not with the $GROUP group exempt: /proc is mounted $opts"
	else
		say "not hidden: every account on this VM can read every process's command line (/proc is mounted $opts)"
	fi
	return 1
}

off() {
	local policy=$DBUS_DIR/$DBUS_POLICY_NAME
	need_root
	"$MOUNT" -o remount,hidepid=off /proc || die "could not remount /proc with hidepid=off"
	if hidden; then
		die "/proc still hides processes after the remount ($(proc_options))"
	fi
	if [ -e "$policy" ]; then
		rm -f -- "$policy" || die "/proc is visible again, but $policy could not be removed"
		"$SYSTEMCTL" reload dbus.service ||
			die "/proc is visible again and $policy is removed, but the bus did not reload; it reads its policy again at the next boot"
	fi
	say "every process is visible to every account again, until the next boot (/proc is mounted $(proc_options))"
}

hide() {
	local gid unit dropin pid pair account policy=$DBUS_DIR/$DBUS_POLICY_NAME reload="" restart="" restarted=""
	need_root

	gid=$(group_id)
	if [ -z "$gid" ]; then
		"$GROUPADD" --system "$GROUP" || die "could not create the group $GROUP; /proc was left as it was"
		gid=$(group_id)
		[[ $gid =~ ^[0-9]+$ ]] || die "could not read the id of the group $GROUP; /proc was left as it was"
		say "created the group $GROUP ($gid)"
	fi
	[[ $gid =~ ^[0-9]+$ ]] || die "could not read the id of the group $GROUP; /proc was left as it was"

	for unit in $UNITS; do
		installed "$unit" || continue
		dropin=$SYSTEMD_DIR/$unit.d/$DROPIN_NAME
		holds "$dropin" "$(dropin_text)" && continue
		write_file "$dropin" "$(dropin_text)" || die "could not write $dropin; /proc was left as it was"
		say "wrote $dropin"
		reload+=" $unit"
		restart+=" $unit"
	done
	for pair in $MEMBERS; do
		account=${pair%%:*}
		unit=${pair#*:}
		"$GETENT" passwd "$account" >/dev/null 2>&1 || continue
		is_member "$account" && continue
		"$GPASSWD" -a "$account" "$GROUP" >/dev/null ||
			die "could not add $account to the group $GROUP; /proc was left as it was"
		say "added $account to the group $GROUP"
		installed "$unit" || continue
		[[ " $restart " == *" $unit "* ]] || restart+=" $unit"
	done
	if [ -n "$reload" ]; then
		"$SYSTEMCTL" daemon-reload || die "systemctl daemon-reload failed; /proc was left as it was"
	fi
	if [ -n "$restart" ]; then
		for unit in $restart; do
			# Only a running service needs the restart; a stopped one picks the group up when it starts.
			# Restarting systemd-logind keeps the open sessions: it holds them in /run and its file store.
			"$SYSTEMCTL" try-restart -- "$unit" || die "could not restart $unit; /proc was left as it was"
			restarted+=" $unit"
		done
		say "restarted$restarted, so they carry the group"
	fi

	# The gate. Each installed service that is running must carry the group before /proc changes.
	for unit in $UNITS; do
		installed "$unit" || continue
		pid=$(main_pid "$unit") || die "could not read the main process of $unit; /proc was left as it was"
		[ "$pid" -gt 0 ] || continue
		carries_group "$pid" "$gid" ||
			die "$unit (process $pid) does not carry the group $GROUP ($gid), so it could not see other accounts' processes; /proc was left as it was"
	done

	"$MOUNT" -o "remount,hidepid=invisible,gid=$gid" /proc ||
		die "could not remount /proc with hidepid=invisible,gid=$gid"
	hidden "$gid" || die "the remount did not take: /proc is mounted $(proc_options)"

	# systemd's process lists, last: they need no group, and refusing them cannot touch a sign-in.
	if ! holds "$policy" "$(dbus_policy_text)"; then
		write_file "$policy" "$(dbus_policy_text)" ||
			die "/proc hides processes, but $policy could not be written, so systemd still lists them to every account"
		"$SYSTEMCTL" reload dbus.service ||
			die "/proc hides processes, but the bus did not reload $policy, so systemd still lists them to every account"
		say "wrote $policy"
	fi
	dbus_refuses ||
		die "/proc hides processes, but systemd still lists them to an account other than root: $policy did not take"
	say "hidden: each process is visible only to its own account, root and the group $GROUP (/proc is mounted $(proc_options)), and systemd lists processes to root alone"
}

case ${1:-} in
"") [ "$#" -eq 0 ] || usage; hide ;;
--check) [ "$#" -eq 1 ] || usage; check ;;
--off) [ "$#" -eq 1 ] || usage; off ;;
*) usage ;;
esac
