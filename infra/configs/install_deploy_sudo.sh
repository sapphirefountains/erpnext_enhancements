#!/bin/bash
# Install, check or roll back the deploy account's narrow sudo rules. Runbook: infra/docs/deploy-sudo.md.
#
#   sudo bash install_deploy_sudo.sh --check      report what is there and what an install would do; change nothing
#   sudo bash install_deploy_sudo.sh              install bench-run and the sudoers file, then prove the rules
#   sudo bash install_deploy_sudo.sh --rollback   remove both: deploys go back to the way they ran before
#
# Two files, from deploy_sudo/ beside this script:
#   deploy_sudo/bench-run -> /usr/local/lib/sapphire-deploy/bench-run   root:root 0755
#   deploy_sudo/sudoers   -> /etc/sudoers.d/zz-sapphire-deploy          root:root 0440
#
# Run it from a copy only root can change, never from the bench's checkout, which frappe owns:
# the runbook fetches the three files from GitHub at the merged commit into a directory under
# /root and checks their sha256 first. This refuses to run from anywhere a non-root account
# could write.
#
# The sudoers file is checked with visudo before it goes in, and the whole sudo configuration with
# `visudo -c` after. Then sudo itself is asked, command by command, whether each account may run
# what it should and may not run what it should not (`sudo -l -U <account> <command>` runs
# nothing), and the deploy account runs one real, read-only `bench-run state`. One wrong answer,
# an error, or the session dropping halfway, and the install is undone. One of the answers is the
# person running this: their own sudo must still reach root. Run it from your own account
# (`sudo bash ...`), or pass --admin <your account> from a root shell.
#
# It also takes deploy and frappe out of the groups that reach root without sudo (docker, lxd,
# disk), writing down each membership it takes away so a rollback puts back exactly those. That is
# the only group change it makes: it never touches google_sudoers, the google-sudoers group or any
# other account. It never runs bench or git as root, and never restarts anything. Nothing in it
# reads a path from the environment: it runs as root.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
readonly HERE
readonly SRC_SUDOERS=$HERE/deploy_sudo/sudoers
readonly SRC_BENCH_RUN=$HERE/deploy_sudo/bench-run
readonly SUDOERS_D=/etc/sudoers.d
readonly DROPIN_NAME=zz-sapphire-deploy
readonly DROPIN=$SUDOERS_D/$DROPIN_NAME
readonly BENCH_RUN_DIR=/usr/local/lib/sapphire-deploy
readonly BENCH_RUN=$BENCH_RUN_DIR/bench-run
readonly BENCH=/home/frappe/frappe-bench
readonly BENCH_SCRIPT=$BENCH/apps/erpnext_enhancements/infra/bench_update.sh
readonly DEPLOY_USER=deploy
readonly BENCH_USER=frappe
# Groups that reach root, or a whole disk, without sudo. Google's guest agent puts an account it
# creates into docker and lxd when those groups exist (its [Accounts] groups setting), and only
# then: it never adds groups to an account that already exists, so once taken out they stay out.
readonly ROOT_GROUPS="docker lxd disk"
# Where an install writes down the memberships it took away ("<account> <group>" lines).
readonly STATE_DIR=/var/lib/sapphire-deploy
readonly GROUPS_FILE=$STATE_DIR/removed-groups

STAGE=""
INSTALLING=0
ADMIN=${SUDO_USER:-}
# The memberships this run took away, for undo.
TAKEN=()

say() { printf '%s\n' "$*"; }
die() {
	printf 'install_deploy_sudo: %s\n' "$*" >&2
	exit 1
}
usage() { die "usage: install_deploy_sudo.sh [--check | --rollback] [--admin <your account>]"; }

# Puts back what was there before this install: the previous files where there were any,
# nothing where there were none.
undo() {
	INSTALLING=0
	if [ -e "$SUDOERS_D/.$DROPIN_NAME.prev" ]; then
		mv -f -T "$SUDOERS_D/.$DROPIN_NAME.prev" "$DROPIN"
	else
		rm -f -- "$DROPIN"
	fi
	if [ -e "$BENCH_RUN_DIR/.bench-run.prev" ]; then
		mv -f -T "$BENCH_RUN_DIR/.bench-run.prev" "$BENCH_RUN"
	else
		rm -f -- "$BENCH_RUN"
		rmdir -- "$BENCH_RUN_DIR" 2>/dev/null || true
	fi
	rm -f -- "$SUDOERS_D/.$DROPIN_NAME.new" "$BENCH_RUN_DIR/.bench-run.new"
	restore_groups "${TAKEN[@]+"${TAKEN[@]}"}"
	say "install_deploy_sudo: the install was undone; both files and the groups are as they were before" >&2
	config_problems >&2 || true
}

# What `visudo -c` says is wrong with the whole sudo configuration as it is now, one line each, with
# the exact fix where there is one; nothing when it is clean. Without -f, visudo also checks each
# file's owner and mode (0440), which sudo itself does not insist on, so a 0644 file passes sudo and
# fails this. Returns 1 when there is something to say.
config_problems() {
	local out line file found=0
	out=$(visudo -c 2>&1) && return 0
	while IFS= read -r line; do
		file=${line%%: *}
		case $line in
		*": parsed OK") continue ;;
		*": bad permissions, should be mode 0440") say "visudo -c: $file has mode $(stat -c '%a' -- "$file" 2>/dev/null || echo '?'), not 0440: sudo chmod 0440 $file" ;;
		*": wrong owner"*) say "visudo -c: $file is not root's: sudo chown root:root $file" ;;
		*) say "visudo -c: $line" ;;
		esac
		found=1
	done <<<"$out"
	[ "$found" -eq 1 ] || say "visudo -c failed and said nothing; run it by hand"
	return 1
}

# However the script ends while an install is half done (an error, a wrong answer, the SSH window
# closing), it is undone.
on_exit() {
	local status=$?
	# An undo that stops at its first failing step would leave the groups taken away.
	set +e
	trap - EXIT
	if [ "$INSTALLING" -eq 1 ]; then undo; fi
	[ -z "$STAGE" ] || rm -rf -- "$STAGE"
	exit "$status"
}
trap on_exit EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

in_group() { id -nG "$1" 2>/dev/null | tr ' ' '\n' | grep -qx "$2"; }

# Takes deploy and frappe out of each group in ROOT_GROUPS they are in, and writes each membership
# down in GROUPS_FILE (and TAKEN) before it goes, so a rollback, or an undo, can put it back.
take_root_groups() {
	local account group
	install -d -o root -g root -m 0700 "$STATE_DIR"
	for account in "$DEPLOY_USER" "$BENCH_USER"; do
		for group in $ROOT_GROUPS; do
			in_group "$account" "$group" || continue
			printf '%s %s\n' "$account" "$group" >>"$GROUPS_FILE"
			TAKEN+=("$account $group")
			gpasswd -d "$account" "$group" >/dev/null
			say "took $account out of the $group group (it reaches root without sudo)"
		done
	done
}

# Puts back the given "<account> <group>" memberships, and takes off GROUPS_FILE each one it put
# back. One it could not put back stays on the record, for the next rollback.
restore_groups() {
	local pair account group rest
	local -a restored=()
	[ "$#" -gt 0 ] || return 0
	for pair in "$@"; do
		read -r account group <<<"$pair"
		if getent group "$group" >/dev/null && gpasswd -a "$account" "$group" >/dev/null; then
			say "put $account back in the $group group, as it was before the install"
			restored+=("$pair")
		else
			say "install_deploy_sudo: WARNING: could not put $account back in the $group group; it stays on $GROUPS_FILE" >&2
		fi
	done
	[ -f "$GROUPS_FILE" ] && [ "${#restored[@]}" -gt 0 ] || return 0
	rest=$(grep -vxF -f <(printf '%s\n' "${restored[@]}") "$GROUPS_FILE" || true)
	if [ -n "$rest" ]; then printf '%s\n' "$rest" >"$GROUPS_FILE"; else rm -f -- "$GROUPS_FILE"; fi
}

# After the install, neither account may be in a group that reaches root without sudo.
groups_clear() {
	local account group wrong=0
	for account in "$DEPLOY_USER" "$BENCH_USER"; do
		for group in $ROOT_GROUPS; do
			if in_group "$account" "$group"; then
				say "  WRONG  $account is still in the $group group"
				wrong=1
			fi
		done
	done
	[ "$wrong" -eq 0 ] && say "  ok     neither $DEPLOY_USER nor $BENCH_USER is in ${ROOT_GROUPS// /, }"
	return "$wrong"
}

# A root-only copy of a source file, read without following a symlink at its last step.
stage() {
	local src=$1 name=$2
	{ [ -f "$src" ] && [ ! -L "$src" ]; } || die "$src is missing or is not a plain file"
	dd if="$src" of="$STAGE/$name" iflag=nofollow status=none || die "could not read $src"
	printf '%s\n' "$STAGE/$name"
}

# Whether sudo would let <account> run <command> as <runas>. Asks sudo; runs nothing.
may() {
	local account=$1 runas=$2
	shift 2
	sudo -n -l -U "$account" -u "$runas" -- "$@" >/dev/null 2>&1
}

# Every answer an install must get, as "<yes|no> <account> <runas> <command...>". The deploy
# account's yes answers are each sudo command the triggers and infra/upstream_auto.py run. A prod
# deploy passes its commit (bench-run 2); sudo lets any `deploy <...>` through and bench-run refuses
# all but one full commit, so `deploy now` is a yes here and a refusal in bench-run.
expectations() {
	cat <<EOF
yes $DEPLOY_USER root /usr/bin/systemctl restart frappe-bench
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN deploy
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN deploy 0123456789abcdef0123456789abcdef01234567
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN upstream v16.60.2 v16.60.0
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN state
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN record
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN health 2026-12-01T02:45:00
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN health 2026-12-01T02:45:00 2026-12-01T03:00:00
no $DEPLOY_USER root /bin/bash
no $DEPLOY_USER root /usr/bin/id
no $DEPLOY_USER root /usr/bin/systemctl stop frappe-bench
no $DEPLOY_USER root $BENCH_RUN deploy
no $DEPLOY_USER root $BENCH_RUN deploy 0123456789abcdef0123456789abcdef01234567
no $DEPLOY_USER $BENCH_USER /bin/bash
no $DEPLOY_USER $BENCH_USER /usr/bin/bash -c id
no $DEPLOY_USER $BENCH_USER $BENCH_RUN clear-mark
no $DEPLOY_USER $BENCH_USER $BENCH_RUN deploynow
no $BENCH_USER root /bin/bash
no $BENCH_USER root /usr/bin/systemctl restart frappe-bench
no $BENCH_USER $DEPLOY_USER /bin/bash
yes $ADMIN root /bin/bash
EOF
}

# Asks sudo each expectation and prints the answers. Returns how many were wrong.
verify() {
	local want account runas got wrong=0
	local -a cmd
	while read -r want account runas rest; do
		read -r -a cmd <<<"$rest"
		if may "$account" "$runas" "${cmd[@]}"; then got=yes; else got=no; fi
		if [ "$got" = "$want" ]; then
			say "  ok     $account as $runas: ${cmd[*]} -> $got"
		else
			say "  WRONG  $account as $runas: ${cmd[*]} -> $got (should be $want)"
			wrong=$((wrong + 1))
		fi
	done < <(expectations)
	return "$wrong"
}

# What the questions above cannot show: that sudo runs bench-run for the deploy account without a
# password. The deploy account runs `bench-run state` for real (it reads the bench and changes
# nothing), detached from this terminal so no prompt can reach it.
real_call() {
	local out
	out=$(cd / && timeout 300 setsid -w runuser -u "$DEPLOY_USER" -- sudo -n -u "$BENCH_USER" "$BENCH_RUN" state 2>&1) || true
	if [[ $out == *'UPSTREAM-AUTO-JSON {"kind":"bench"'* ]]; then
		say "  ok     $DEPLOY_USER ran bench-run state as $BENCH_USER, with no password"
		return 0
	fi
	say "  WRONG  $DEPLOY_USER could not run bench-run state as $BENCH_USER. It said:"
	printf '%s\n' "$out" | tail -n 8 | sed 's/^/           /'
	return 1
}

# A directory and every one above it must be root's alone, so no one else can swap a file in it.
root_only_path() {
	local dir=$1 owner mode
	while [ "$dir" != / ]; do
		if [ -e "$dir" ]; then
			read -r owner mode < <(stat -c '%u %a' -- "$dir")
			[ "$owner" -eq 0 ] || return 1
			[ $((8#$mode & 8#022)) -eq 0 ] || return 1
		fi
		dir=$(dirname -- "$dir")
	done
}

# A source file must be root's, writable by no one else, and not a link.
root_only_file() {
	local owner mode
	{ [ -f "$1" ] && [ ! -L "$1" ]; } || return 1
	read -r owner mode < <(stat -c '%u %a' -- "$1")
	[ "$owner" -eq 0 ] && [ $((8#$mode & 8#022)) -eq 0 ]
}

# This script and its two files must come from a copy only root can change.
check_source() {
	if root_only_path "$HERE" && root_only_path "$HERE/deploy_sudo" && root_only_file "$HERE/${0##*/}" &&
		root_only_file "$SRC_SUDOERS" && root_only_file "$SRC_BENCH_RUN"; then
		return 0
	fi
	die "run this from a copy only root can change, as the runbook fetches it into /root (infra/docs/deploy-sudo.md, 'Get the files'). $HERE, a directory above it, or one of its files can be changed by another account"
}

# The last directive in /etc/sudoers must be the include of /etc/sudoers.d, so that the files
# there, this one last, are read after everything else.
includedir_is_last() {
	local last
	last=$(grep -E '^[[:space:]]*([^#[:space:]]|[#@]include)' /etc/sudoers | tail -n 1)
	[[ $last =~ ^[[:space:]]*[#@]includedir[[:space:]]+/etc/sudoers\.d/?[[:space:]]*$ ]]
}

# Files sudo reads from /etc/sudoers.d after ours. It skips names with a "." or ending in "~",
# and sorts the rest bytewise.
files_after_ours() {
	local f name LC_ALL=C
	for f in "$SUDOERS_D"/*; do
		[ -e "$f" ] || continue
		name=${f##*/}
		case $name in *.* | *~) continue ;; esac
		[ "$name" = "$DROPIN_NAME" ] && continue
		if [[ $name > $DROPIN_NAME ]]; then printf '%s\n' "$name"; fi
	done
}

installed_version() {
	sed -n 's/^readonly BENCH_RUN_VERSION=\([0-9]*\)$/\1/p' "$1" 2>/dev/null | head -n 1
}

preflight() {
	local problems=0 staged later account group line
	note() {
		say "  PROBLEM  $*"
		problems=$((problems + 1))
	}
	say "Checks before an install:"
	command -v visudo >/dev/null || note "visudo is not installed (it comes with sudo)"
	for account in "$DEPLOY_USER" "$BENCH_USER"; do
		if ! id -u "$account" >/dev/null 2>&1; then
			note "there is no $account account"
			continue
		fi
		for group in $ROOT_GROUPS; do
			if in_group "$account" "$group"; then
				say "  will     take $account out of the $group group, which reaches root without sudo (--rollback puts it back)"
			fi
		done
		if in_group "$account" adm; then
			say "  note     $account is in the adm group: it can read the system logs (not root)"
		fi
	done
	if [ -z "$ADMIN" ]; then
		note "no admin account to keep root for: run this with sudo from your own account, or pass --admin <account>"
	elif [ "$ADMIN" = root ] || [ "$ADMIN" = "$DEPLOY_USER" ] || [ "$ADMIN" = "$BENCH_USER" ]; then
		note "the admin account is $ADMIN; run this from your own account, which keeps its root"
	elif ! id -u "$ADMIN" >/dev/null 2>&1; then
		note "there is no account $ADMIN"
	elif ! may "$ADMIN" root /bin/bash; then
		note "$ADMIN cannot get root through sudo now, so this cannot show that it still can afterwards"
	fi
	if staged=$(stage "$SRC_SUDOERS" sudoers) && visudo -c -q -f "$staged" >/dev/null 2>&1; then
		say "  ok       visudo accepts $SRC_SUDOERS"
	else
		note "visudo refuses $SRC_SUDOERS: $(visudo -c -f "$SRC_SUDOERS" 2>&1 | tail -n 1)"
	fi
	(stage "$SRC_BENCH_RUN" bench-run >/dev/null) || note "$SRC_BENCH_RUN is missing or is not a plain file"
	# The install runs `visudo -c` over the whole configuration once its file is in; anything already
	# wrong there (a 0644 file, a bad owner) would undo every install, so it is said here first.
	if config_problems >/dev/null; then
		say "  ok       visudo -c accepts the sudo configuration as it is now"
	else
		while IFS= read -r line; do note "$line"; done < <(config_problems)
	fi
	if includedir_is_last; then
		say "  ok       /etc/sudoers reads /etc/sudoers.d last"
	else
		note "the last rule in /etc/sudoers is not its includedir line for /etc/sudoers.d, so a rule there would be read after $DROPIN"
	fi
	later=$(files_after_ours)
	if [ -z "$later" ]; then
		say "  ok       nothing in $SUDOERS_D sorts after $DROPIN_NAME"
	else
		note "these files in $SUDOERS_D are read after $DROPIN_NAME and could grant more: $(echo "$later" | tr '\n' ' ')"
	fi
	if root_only_path "$BENCH_RUN_DIR"; then
		say "  ok       only root can write the directories above $BENCH_RUN"
	else
		note "someone other than root can write a directory above $BENCH_RUN"
	fi
	# bench-run's `deploy` runs bench_update.sh's `deploy` from the fetched commit. A bench whose
	# script has none has not had a deploy since the change was merged.
	if grep -qx $'\tdeploy)' "$BENCH_SCRIPT" 2>/dev/null && grep -qx 'deploy() {' "$BENCH_SCRIPT" 2>/dev/null; then
		say "  ok       the bench's bench_update.sh has the deploy subcommand"
	else
		note "$BENCH_SCRIPT has no deploy subcommand: merge the change and let one deploy run first"
	fi
	return "$problems"
}

same_as() {
	if cmp -s "$1" "$2"; then echo "the same as"; else echo "DIFFERENT from"; fi
}

report() {
	say "Now:"
	if [ -e "$BENCH_RUN" ]; then
		say "  $BENCH_RUN: installed, version $(installed_version "$BENCH_RUN"), $(same_as "$BENCH_RUN" "$SRC_BENCH_RUN") the copy beside this script (version $(installed_version "$SRC_BENCH_RUN"))"
	else
		say "  $BENCH_RUN: not installed (the copy beside this script is version $(installed_version "$SRC_BENCH_RUN"))"
	fi
	if [ -e "$DROPIN" ]; then
		say "  $DROPIN: installed, $(same_as "$DROPIN" "$SRC_SUDOERS") the copy beside this script"
	else
		say "  $DROPIN: not installed"
	fi
	say "  google-sudoers group: $(getent group google-sudoers | cut -d: -f4)"
	say "  files in $SUDOERS_D: $(find "$SUDOERS_D" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort | tr '\n' ' ')"
	for account in "$DEPLOY_USER" "$BENCH_USER"; do
		if may "$account" root /bin/bash; then
			say "  $account may run a root shell through sudo: YES"
		else
			say "  $account may run a root shell through sudo: no"
		fi
	done
	say "  sha256: $(sha256sum "$HERE/${0##*/}" | cut -c1-64) install_deploy_sudo.sh"
	say "  sha256: $(sha256sum "$SRC_SUDOERS" | cut -c1-64) deploy_sudo/sudoers"
	say "  sha256: $(sha256sum "$SRC_BENCH_RUN" | cut -c1-64) deploy_sudo/bench-run"
}

install_rules() {
	local sudoers bench_run
	preflight || die "nothing was changed: fix the problems above first (--check shows them)"
	sudoers=$(stage "$SRC_SUDOERS" sudoers)
	bench_run=$(stage "$SRC_BENCH_RUN" bench-run)

	install -d -o root -g root -m 0755 "$BENCH_RUN_DIR"
	rm -f -- "$BENCH_RUN_DIR/.bench-run.prev" "$SUDOERS_D/.$DROPIN_NAME.prev"
	[ ! -e "$BENCH_RUN" ] || cp -p -- "$BENCH_RUN" "$BENCH_RUN_DIR/.bench-run.prev"
	[ ! -e "$DROPIN" ] || cp -p -- "$DROPIN" "$SUDOERS_D/.$DROPIN_NAME.prev"
	# From here until the end of the checks, any way out undoes the install (on_exit).
	INSTALLING=1

	take_root_groups
	install -o root -g root -m 0755 "$bench_run" "$BENCH_RUN_DIR/.bench-run.new"
	mv -f -T "$BENCH_RUN_DIR/.bench-run.new" "$BENCH_RUN"
	say "installed $BENCH_RUN"
	# Staged under a name with a dot, which sudo does not read, then renamed into place.
	install -o root -g root -m 0440 "$sudoers" "$SUDOERS_D/.$DROPIN_NAME.new"
	mv -f -T "$SUDOERS_D/.$DROPIN_NAME.new" "$DROPIN"
	visudo -c -q >/dev/null 2>&1 ||
		die "visudo -c refused the whole sudo configuration with $DROPIN in it"
	say "installed $DROPIN; visudo -c accepts the whole configuration"

	say "Asking sudo what each account may run now:"
	verify || die "sudo's answers were not the ones above"
	groups_clear || die "an account is still in a group that reaches root without sudo"
	say "Running one read-only command as $DEPLOY_USER:"
	real_call || die "the deploy account could not run bench-run, so deploys would fail"
	INSTALLING=0
	rm -f -- "$BENCH_RUN_DIR/.bench-run.prev" "$SUDOERS_D/.$DROPIN_NAME.prev"
	say ""
	say "Done. sudo -l -U $DEPLOY_USER now reads as below. The NOPASSWD: ALL from google-sudoers is"
	say "still listed, and the !ALL after it cancels it: sudo uses the last rule that matches."
	sudo -n -l -U "$DEPLOY_USER" | sed -n '/may run/,$p'
	say ""
	say "Next: run app-deploy-prod once and watch it finish (infra/docs/deploy-sudo.md, step 4)."
}

# Every step runs whatever the others did: the sudoers file, bench-run and the groups each come back
# on their own, and what visudo -c thinks of the rest of the configuration is said at the end. Each
# removal is checked, not assumed, and anything left over makes the rollback end non-zero. A hangup
# or Ctrl-C cannot cut it off halfway: it finishes, and the groups record is only ever replaced
# whole.
rollback_rules() {
	local removed=0 path
	local -a pairs left=()
	set +e
	trap '' HUP INT TERM
	for path in "$DROPIN" "$BENCH_RUN"; do
		[ -e "$path" ] || continue
		rm -f -- "$path"
		removed=1
		if [ -e "$path" ]; then
			left+=("$path")
		else
			say "removed $path"
		fi
	done
	rmdir -- "$BENCH_RUN_DIR" 2>/dev/null
	rm -f -- "$BENCH_RUN_DIR/.bench-run.prev" "$SUDOERS_D/.$DROPIN_NAME.prev" "$SUDOERS_D/.$DROPIN_NAME.new"
	if [ -s "$GROUPS_FILE" ]; then
		mapfile -t pairs < <(sort -u "$GROUPS_FILE")
		printf '%s\n' "${pairs[@]}" >"$GROUPS_FILE.new" && mv -f -T "$GROUPS_FILE.new" "$GROUPS_FILE"
		restore_groups "${pairs[@]}"
		removed=1
	fi
	[ -s "$GROUPS_FILE" ] || rm -f -- "$GROUPS_FILE"
	[ ! -s "$GROUPS_FILE" ] || left+=("the group memberships still listed in $GROUPS_FILE")
	rmdir -- "$STATE_DIR" 2>/dev/null
	[ "$removed" -eq 1 ] || say "nothing to roll back: neither file was installed and no group was taken away"
	if ! config_problems >/dev/null; then
		say "WARNING: visudo -c still finds something wrong in the rest of the sudo configuration (sudo itself"
		say "may not mind, but fix it before the next install):"
		config_problems | sed 's/^/  /'
	fi
	# Without bench-run the triggers run their old chain, whose `sudo -u frappe bash -c` needs the
	# broad grant the guest agent gives through google-sudoers. Asking sudo -l cannot tell whether a
	# password would be wanted, so the deploy account runs `true` that way, detached from this terminal.
	if (cd / && timeout 60 setsid -w runuser -u "$DEPLOY_USER" -- sudo -n -u "$BENCH_USER" /usr/bin/bash -c true) >/dev/null 2>&1; then
		say "Deploys now run as they did before the install: the triggers find no bench-run and use"
		say "their old chain."
	else
		say "WARNING: deploys will FAIL now. Without bench-run the triggers run their old chain, which needs"
		say "$DEPLOY_USER to sudo to $BENCH_USER, and it cannot: it is not in google-sudoers any more."
		say "Put it back (sudo gpasswd -a $DEPLOY_USER google-sudoers) or install the rules again."
	fi
	if [ "${#left[@]}" -gt 0 ]; then
		say "ROLLBACK NOT COMPLETE. Still there:"
		printf '  %s\n' "${left[@]}"
		say "Fix those by hand from a root shell, then run --rollback again."
		return 1
	fi
}

[ "$(id -u)" -eq 0 ] || die "run it with sudo"

MODE=install
while [ "$#" -gt 0 ]; do
	case $1 in
	--check) MODE=check ;;
	--rollback) MODE=rollback ;;
	--admin)
		[ "$#" -ge 2 ] || usage
		ADMIN=$2
		shift
		;;
	*) usage ;;
	esac
	shift
done

check_source
STAGE=$(mktemp -d)
chmod 700 "$STAGE"

case $MODE in
check)
	report
	status=0
	preflight || status=1
	exit "$status"
	;;
install) install_rules ;;
rollback) rollback_rules || exit 1 ;;
esac
