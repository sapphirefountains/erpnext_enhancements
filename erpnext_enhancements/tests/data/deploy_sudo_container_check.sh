#!/bin/bash
# The deploy account's sudo rules, tried for real (tests/test_deploy_sudo.py runs this).
#
# Runs as root inside a throwaway debian:12 container (the production VM's image family), with
# the repository mounted read-only at /repo. It sets sudo up as the VM has it: Google's guest
# agent's google-sudoers group (NOPASSWD: ALL) holding deploy, frappe and an admin, plus the
# startup script's old rule for deploy. Then it runs infra/configs/install_deploy_sudo.sh from a
# root-owned copy, as the runbook does, and asks sudo, then runs as the deploy account, what each
# account may do: the restart and bench-run's five verbs, and nothing else; bench-run refusing
# arguments sudo's two wildcards let through; sudo's environment reaching bench_update.sh; the
# admin keeping root. Then the installer's refusals and its rollback.
# One line per check, "ok - ..." or "not ok - ..."; the exit status is the number that failed.
set -u
REPO=${REPO:-/repo}
FAILED=0
ok() { printf 'ok - %s\n' "$*"; }
bad() {
	printf 'not ok - %s\n' "$*"
	FAILED=$((FAILED + 1))
}
# expect <0|nonzero> <description> <command...>
expect() {
	local want=$1 desc=$2 out status
	shift 2
	out=$("$@" 2>&1)
	status=$?
	if { [ "$want" = 0 ] && [ "$status" -eq 0 ]; } || { [ "$want" = nonzero ] && [ "$status" -ne 0 ]; }; then
		ok "$desc"
	else
		bad "$desc (exit $status, wanted $want): $(printf '%s' "$out" | tail -n 3 | tr '\n' ' ')"
	fi
}
may() { sudo -n -l -U "$1" -u "$2" -- "${@:3}" >/dev/null 2>&1; }
allowed() { if may "$@"; then ok "$1 may run as $2: ${*:3}"; else bad "$1 may run as $2: ${*:3}"; fi; }
refused() { if may "$@"; then bad "$1 may NOT run as $2: ${*:3}"; else ok "$1 may not run as $2: ${*:3}"; fi; }
# check <description> <command...>: ok when the command succeeds.
check() {
	local desc=$1
	shift
	if "$@"; then ok "$desc"; else bad "$desc"; fi
}
# Whether text holds a substring.
# shellcheck disable=SC2317,SC2329  # called through check
holds() { [[ $1 == *"$2"* ]]; }
as() {
	local who=$1
	shift
	su -s /bin/bash "$who" -c "$*"
}

export DEBIAN_FRONTEND=noninteractive
if ! { apt-get update -qq && apt-get install -y -qq --no-install-recommends sudo git ca-certificates; } >/dev/null 2>&1; then
	bad "apt-get install sudo git"
	exit 1
fi
ok "$(sudo -V | head -n 1) on $(grep -m1 '^PRETTY_NAME=' /etc/os-release | cut -d= -f2- | tr -d '"')"

# --- The VM as it is: Google's guest agent's group and file, the startup script's old rule -----
useradd -m -s /bin/bash frappe
useradd -m -s /bin/bash deploy
useradd -m -s /bin/bash nik
groupadd google-sudoers
for u in frappe deploy nik; do usermod -aG google-sudoers,sudo "$u"; done
printf '%%google-sudoers ALL=(ALL:ALL) NOPASSWD:ALL\n' >/etc/sudoers.d/google_sudoers
printf 'deploy ALL=(ALL) NOPASSWD: /usr/bin/systemctl restart frappe-bench\n' >/etc/sudoers.d/deploy
chmod 0440 /etc/sudoers.d/google_sudoers /etc/sudoers.d/deploy
# No systemd in a container: a systemctl that says what it was asked.
# shellcheck disable=SC2016  # the stand-in expands these when it runs, not now
printf '#!/bin/sh\necho "systemctl $* as $(id -un)"\n' >/usr/bin/systemctl
chmod 0755 /usr/bin/systemctl
check "the VM's sudo configuration, as copied, parses" visudo -c -q
allowed deploy root /bin/bash
allowed frappe root /bin/bash

# --- A bench, with this app's checkout pulling from an `upstream` remote ----------------------
BENCH=/home/frappe/frappe-bench
APPDIR=$BENCH/apps/erpnext_enhancements
STUB_SCRIPT=$(mktemp)
cat >"$STUB_SCRIPT" <<'STUB'
#!/usr/bin/env bash
# A stand-in bench_update.sh: says who ran it, with what, in which environment.
lock=free
exec 7>>"$PWD/.deploy.lock"
flock -n 7 || lock=held
exec 7>&-
printf 'stub user=%s pwd=%s args=[%s] home=%s path=%s allow_downgrade=[%s] bench_dir=[%s] lock=%s\n' \
	"$(id -un)" "$PWD" "$*" "$HOME" "$PATH" "${ALLOW_DOWNGRADE:-}" "${BENCH_DIR:-}" "$lock"
if [ "${1:-}" = record ]; then printf 'stdin=[%s]\n' "$(cat)"; fi
exit 0
STUB
# The two lines the installer looks for, to know the bench's script has a deploy subcommand.
printf ': <<MARKERS\n\tdeploy)\ndeploy() {\nMARKERS\n' >>"$STUB_SCRIPT"
install -d -o frappe -g frappe "$BENCH" "$BENCH/sites" "$BENCH/apps" "$BENCH/apps/frappe" "$APPDIR" "$APPDIR/infra" /home/frappe/upstream.git
as frappe "git init -q --bare /home/frappe/upstream.git"
as frappe "git -C $APPDIR init -q -b main && git -C $APPDIR config user.email t@example.invalid && git -C $APPDIR config user.name t"
install -o frappe -g frappe -m 0644 "$STUB_SCRIPT" "$APPDIR/infra/bench_update.sh"
as frappe "cd $APPDIR && git add -A && git commit -q -m one && git remote add upstream /home/frappe/upstream.git && git push -q upstream main"

# --- The installer, from a root-owned copy, as the runbook fetches it -------------------------
INST=$(mktemp -d)
cp -r "$REPO/infra/configs/install_deploy_sudo.sh" "$REPO/infra/configs/deploy_sudo" "$INST/"
expect nonzero "the installer refuses to run without root" as nik "bash $INST/install_deploy_sudo.sh --check"
expect nonzero "the installer refuses deploy as the admin to keep root for" bash "$INST/install_deploy_sudo.sh" --admin deploy
expect 0 "--check passes on the VM as copied" bash "$INST/install_deploy_sudo.sh" --check --admin nik
check "--check changes nothing" test ! -e /etc/sudoers.d/zz-sapphire-deploy -a ! -e /usr/local/lib/sapphire-deploy
expect 0 "the install succeeds" bash "$INST/install_deploy_sudo.sh" --admin nik
check "the sudoers file is root:root 0440" test "$(stat -c '%U:%G %a' /etc/sudoers.d/zz-sapphire-deploy)" = "root:root 440"
check "bench-run is root:root 0755" test "$(stat -c '%U:%G %a' /usr/local/lib/sapphire-deploy/bench-run)" = "root:root 755"
check "no staged or saved copies are left in /etc/sudoers.d" test -z "$(find /etc/sudoers.d -mindepth 1 -maxdepth 1 -name '.*')"

# --- What sudo says each account may run --------------------------------------------------
W=/usr/local/lib/sapphire-deploy/bench-run
allowed deploy root /usr/bin/systemctl restart frappe-bench
allowed deploy frappe "$W" deploy
allowed deploy frappe "$W" upstream v16.61.0 v16.61.1
allowed deploy frappe "$W" state
allowed deploy frappe "$W" record
allowed deploy frappe "$W" health 2026-12-01T02:45:00 2026-12-01T03:00:00
refused deploy root /bin/bash
refused deploy root /bin/sh
refused deploy root /usr/bin/id
refused deploy root /usr/bin/systemctl stop frappe-bench
refused deploy root /usr/bin/systemctl restart frappe-bench --no-block
refused deploy root /usr/bin/systemctl edit frappe-bench
refused deploy root "$W" deploy
refused deploy root sudoedit /etc/hosts
refused deploy frappe /bin/bash
refused deploy frappe /usr/bin/bash -c id
refused deploy frappe /usr/bin/git status
refused deploy frappe "$W"
refused deploy frappe "$W" deploy now
refused deploy frappe "$W" clear-mark
refused deploy nik /bin/bash
refused frappe root /bin/bash
refused frappe root /usr/bin/systemctl restart frappe-bench
refused frappe deploy /bin/bash
allowed nik root /bin/bash
allowed nik frappe /bin/bash
allowed root root /bin/bash

# --- The same, run for real as the deploy account -----------------------------------------
expect nonzero "deploy: sudo -n -s is refused" as deploy "sudo -n -s true"
expect nonzero "deploy: sudo -n -i is refused" as deploy "sudo -n -i true"
expect nonzero "deploy: sudo -n bash is refused" as deploy "sudo -n bash -c true"
expect nonzero "deploy: sudo -n -u frappe bash is refused" as deploy "sudo -n -u frappe bash -c true"
expect nonzero "deploy: sudo -n -E keeps nothing" as deploy "sudo -n -E -u frappe $W state"
expect nonzero "deploy: bench-run as root is refused" as deploy "sudo -n $W state"
expect nonzero "frappe: sudo -n id is refused" as frappe "sudo -n id"
expect 0 "nik: sudo -n still reaches root" as nik "test \"\$(sudo -n id -u)\" = 0"
out=$(as deploy "sudo -n systemctl restart frappe-bench" 2>&1)
check "deploy: the restart runs as root ($out)" test "$out" = "systemctl restart frappe-bench as root"

out=$(as deploy "cd /tmp && ALLOW_DOWNGRADE=1 BENCH_DIR=/tmp PATH=/tmp/evil:\$PATH sudo -n -u frappe $W state" 2>&1)
case $out in
"stub user=frappe pwd=$BENCH args=[state] home=/home/frappe path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/home/frappe/.local/bin allow_downgrade=[] bench_dir=[] lock=free")
	ok "bench-run state runs bench_update.sh state as frappe, in the bench, with sudo's environment" ;;
*) bad "bench-run state runs as frappe with sudo's environment: $out" ;;
esac
out=$(as deploy "sudo -n -u frappe $W upstream v16.61.0 v16.61.1" 2>&1)
check "bench-run upstream passes two release tags" holds "$out" "args=[upstream v16.61.0 v16.61.1]"
for args in "upstream v16.61.0" "upstream v16.61.0 v16.61.1 v16.61.2" "upstream v16.61.0 'v16.61.1;id'" "upstream v16.61.0 \$'v16.61.1\\nid'" "upstream version-16 v16.61.1" "health 2026-12-01" "health 2026-12-01T02:45:00 'x;id'" "health 2026-12-01T02:45:00 2026-12-01T02:45:00 x"; do
	out=$(as deploy "sudo -n -u frappe $W $args" 2>&1)
	status=$?
	if [ "$status" -ne 0 ] && [[ $out != *stub* ]]; then ok "bench-run refuses: $args"; else bad "bench-run refuses: $args (exit $status): $out"; fi
done
out=$(as deploy "sudo -n -u frappe $W health 2026-12-01T02:45:00 2026-12-01T03:00:00" 2>&1)
check "bench-run health passes its two times" holds "$out" "args=[health 2026-12-01T02:45:00 2026-12-01T03:00:00]"
out=$(as deploy "printf '{\"a\": 1}' | sudo -n -u frappe $W record" 2>&1)
check "bench-run record passes standard input" holds "$out" 'stdin=[{"a": 1}]'

# deploy: a new commit upstream, then the fetch, the script from it, and its `deploy` under the lock.
as frappe "cd $APPDIR && sed -i 's/^# A stand-in/# The fetched stand-in/' infra/bench_update.sh && git commit -qam two && git push -q upstream main && git reset -q --hard HEAD~1"
out=$(as deploy "sudo -n -u frappe $W deploy" 2>&1)
status=$?
if [ "$status" -eq 0 ] && [[ $out == *"args=[deploy]"*"lock=held"* ]] && grep -q '^# The fetched stand-in' "$APPDIR/infra/bench_update.sh"; then
	ok "bench-run deploy fetches main, takes the script from it and runs its deploy under the bench's lock"
else
	bad "bench-run deploy fetches and runs the fetched script's deploy under the lock (exit $status): $out"
fi
exec 6>>"$BENCH/.deploy.lock"
check "the bench's lock is free once bench-run deploy has ended" flock -n 6
exec 6>&-
check "the fetched script belongs to frappe" test "$(stat -c %U "$APPDIR/infra/bench_update.sh")" = frappe

# The guest agent putting deploy back into its group changes nothing.
gpasswd -a deploy google-sudoers >/dev/null 2>&1
refused deploy root /bin/bash

# --- Refusals that change nothing -----------------------------------------------------------
cp /etc/sudoers.d/zz-sapphire-deploy /tmp/installed
BROKEN=$(mktemp -d)
cp -r "$INST/." "$BROKEN/"
printf 'deploy ALL=(ALL) NOPASSWD ALL\n' >>"$BROKEN/deploy_sudo/sudoers"
expect nonzero "an install refuses a sudoers file visudo refuses" bash "$BROKEN/install_deploy_sudo.sh" --admin nik
check "the refused install left the installed file alone" cmp -s /etc/sudoers.d/zz-sapphire-deploy /tmp/installed
WIDE=$(mktemp -d)
cp -r "$INST/." "$WIDE/"
sed -i 's/^deploy ALL=(ALL:ALL) !ALL$/# (removed)/' "$WIDE/deploy_sudo/sudoers"
expect nonzero "an install whose rules leave deploy root is undone" bash "$WIDE/install_deploy_sudo.sh" --admin nik
check "the undone install put the previous file back" cmp -s /etc/sudoers.d/zz-sapphire-deploy /tmp/installed
refused deploy root /bin/bash
printf 'deploy ALL=(ALL) NOPASSWD: ALL\n' >/etc/sudoers.d/zzz-later
chmod 0440 /etc/sudoers.d/zzz-later
expect nonzero "--check reports a file read after ours" bash "$INST/install_deploy_sudo.sh" --check --admin nik
expect nonzero "an install refuses while a file is read after ours" bash "$INST/install_deploy_sudo.sh" --admin nik
rm -f /etc/sudoers.d/zzz-later
expect 0 "an install over an installed one succeeds" bash "$INST/install_deploy_sudo.sh" --admin nik

# --- Rollback -------------------------------------------------------------------------------
expect 0 "the rollback succeeds" bash "$INST/install_deploy_sudo.sh" --rollback
check "the rollback removed both files" test ! -e /etc/sudoers.d/zz-sapphire-deploy -a ! -e /usr/local/lib/sapphire-deploy
check "the configuration parses after the rollback" visudo -c -q
allowed deploy root /bin/bash
allowed nik root /bin/bash

if [ "$FAILED" -eq 0 ]; then echo "ALL PASSED"; else echo "$FAILED FAILED"; fi
exit "$FAILED"
