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
# The sudoers file is checked with visudo before it goes in, and the whole sudo configuration with
# `visudo -c` after. Then sudo itself is asked, command by command, whether each account may run
# what it should and may not run what it should not (`sudo -l -U <account> <command>` runs
# nothing). One wrong answer and the install is undone at once. One of the answers is the person
# running this: their own sudo must still reach root. Run it from your own account (`sudo bash
# ...`), or pass --admin <your account> from a root shell.
#
# It never runs bench, never runs git as root, never changes google_sudoers or anyone's groups
# (Google's guest agent owns those), and never restarts anything. Nothing in it reads a path from
# the environment: it runs as root.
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

STAGE=""
ADMIN=${SUDO_USER:-}

say() { printf '%s\n' "$*"; }
die() {
	printf 'install_deploy_sudo: %s\n' "$*" >&2
	exit 1
}
usage() { die "usage: install_deploy_sudo.sh [--check | --rollback] [--admin <your account>]"; }

cleanup() { [ -z "$STAGE" ] || rm -rf -- "$STAGE"; }
trap cleanup EXIT

# A root-only copy of a source file, read without following a symlink at its last step: the
# bench's checkout belongs to frappe, and a link there must not get a root file copied out.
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
# account's yes answers are each sudo command the triggers and infra/upstream_auto.py run.
expectations() {
	cat <<EOF
yes $DEPLOY_USER root /usr/bin/systemctl restart frappe-bench
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN deploy
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN upstream v16.60.2 v16.60.0
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN state
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN record
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN health 2026-12-01T02:45:00
yes $DEPLOY_USER $BENCH_USER $BENCH_RUN health 2026-12-01T02:45:00 2026-12-01T03:00:00
no $DEPLOY_USER root /bin/bash
no $DEPLOY_USER root /usr/bin/id
no $DEPLOY_USER root /usr/bin/systemctl stop frappe-bench
no $DEPLOY_USER root $BENCH_RUN deploy
no $DEPLOY_USER $BENCH_USER /bin/bash
no $DEPLOY_USER $BENCH_USER /usr/bin/bash -c id
no $DEPLOY_USER $BENCH_USER $BENCH_RUN deploy now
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

# The directories above bench-run must be root's alone, or someone else could swap the file the
# sudoers rule names.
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

preflight() {
	local problems=0 staged later
	note() {
		say "  PROBLEM  $*"
		problems=$((problems + 1))
	}
	say "Checks before an install:"
	command -v visudo >/dev/null || note "visudo is not installed (it comes with sudo)"
	for account in "$DEPLOY_USER" "$BENCH_USER"; do
		id -u "$account" >/dev/null 2>&1 || note "there is no $account account"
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

report() {
	local where commit
	say "Now:"
	for f in "$BENCH_RUN" "$DROPIN"; do
		if [ ! -e "$f" ]; then
			say "  $f: not installed"
		elif [ "$f" = "$BENCH_RUN" ] && cmp -s "$f" "$SRC_BENCH_RUN"; then
			say "  $f: installed, the same as $SRC_BENCH_RUN"
		elif [ "$f" = "$DROPIN" ] && cmp -s "$f" "$SRC_SUDOERS"; then
			say "  $f: installed, the same as $SRC_SUDOERS"
		else
			say "  $f: installed, DIFFERENT from the copy beside this script"
		fi
	done
	say "  google-sudoers group: $(getent group google-sudoers | cut -d: -f4)"
	say "  files in $SUDOERS_D: $(find "$SUDOERS_D" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort | tr '\n' ' ')"
	for account in "$DEPLOY_USER" "$BENCH_USER"; do
		if may "$account" root /bin/bash; then
			say "  $account may run a root shell through sudo: YES"
		else
			say "  $account may run a root shell through sudo: no"
		fi
	done
	where=$BENCH/apps/erpnext_enhancements
	if [[ $HERE == "$where"/* ]]; then
		commit=$(runuser -u "$BENCH_USER" -- env HOME=/home/frappe git -C "$where" log -1 --format='%H (%cs)' 2>/dev/null || echo unknown)
		say "  these files are from the bench's checkout, at commit $commit"
		if [ -n "$(runuser -u "$BENCH_USER" -- env HOME=/home/frappe git -C "$where" status --porcelain -- infra/configs 2>/dev/null)" ]; then
			say "  WARNING: infra/configs in the bench's checkout has local changes; do not install from it"
		fi
	fi
	say "  sha256: $(sha256sum "$SRC_SUDOERS" | cut -c1-64) sudoers"
	say "  sha256: $(sha256sum "$SRC_BENCH_RUN" | cut -c1-64) bench-run"
}

# Puts back what was there before this install: the previous files where there were any,
# nothing where there were none.
undo() {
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
	visudo -c -q >/dev/null 2>&1 || say "install_deploy_sudo: WARNING: visudo -c still fails; fix it from a root shell now" >&2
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

	install -o root -g root -m 0755 "$bench_run" "$BENCH_RUN_DIR/.bench-run.new"
	mv -f -T "$BENCH_RUN_DIR/.bench-run.new" "$BENCH_RUN"
	say "installed $BENCH_RUN"
	# Staged under a name with a dot, which sudo does not read, then renamed into place.
	install -o root -g root -m 0440 "$sudoers" "$SUDOERS_D/.$DROPIN_NAME.new"
	mv -f -T "$SUDOERS_D/.$DROPIN_NAME.new" "$DROPIN"
	if ! visudo -c -q >/dev/null 2>&1; then
		undo
		die "visudo -c refused the whole sudo configuration with $DROPIN in it; it was taken out again"
	fi
	say "installed $DROPIN; visudo -c accepts the whole configuration"

	say "Asking sudo what each account may run now:"
	if ! verify; then
		undo
		die "sudo's answers were not the ones above; both files were put back as they were"
	fi
	rm -f -- "$BENCH_RUN_DIR/.bench-run.prev" "$SUDOERS_D/.$DROPIN_NAME.prev"
	say ""
	say "Done. sudo -l -U $DEPLOY_USER now reads as below. The NOPASSWD: ALL from google-sudoers is"
	say "still listed, and the !ALL after it cancels it: sudo uses the last rule that matches."
	sudo -n -l -U "$DEPLOY_USER" | sed -n '/may run/,$p'
	say ""
	say "Next: run app-deploy-prod once and watch it finish (infra/docs/deploy-sudo.md, step 4)."
}

rollback_rules() {
	local removed=0
	if [ -e "$DROPIN" ]; then
		rm -f -- "$DROPIN"
		removed=1
		say "removed $DROPIN"
	fi
	visudo -c -q >/dev/null 2>&1 || die "visudo -c fails without $DROPIN too; fix the file it names from a root shell"
	if [ -e "$BENCH_RUN" ]; then
		rm -f -- "$BENCH_RUN"
		rmdir -- "$BENCH_RUN_DIR" 2>/dev/null || true
		removed=1
		say "removed $BENCH_RUN"
	fi
	rm -f -- "$BENCH_RUN_DIR/.bench-run.prev" "$SUDOERS_D/.$DROPIN_NAME.prev" "$SUDOERS_D/.$DROPIN_NAME.new"
	[ "$removed" -eq 1 ] || say "nothing to roll back: neither file was installed"
	say "Deploys now run as they did before: the triggers find no bench-run and use their old"
	say "chain, which needs the NOPASSWD: ALL the guest agent gives $DEPLOY_USER."
}

[ "$(id -u)" -eq 0 ] || die "run it with sudo"
STAGE=$(mktemp -d)
chmod 700 "$STAGE"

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

case $MODE in
check)
	report
	status=0
	preflight || status=1
	exit "$status"
	;;
install) install_rules ;;
rollback) rollback_rules ;;
esac
