#!/bin/bash
# The deploy account's sudo rules, tried for real (tests/test_deploy_sudo.py runs this).
#
# Runs as root inside a throwaway debian:12 container (the production VM's image family), with
# the repository mounted read-only at /repo. It sets sudo up as the VM has it: Google's guest
# agent's google-sudoers group (NOPASSWD: ALL) holding deploy, frappe and an admin, plus the
# startup script's old rule for deploy. Then it copies infra/configs/install_deploy_sudo.sh and its
# two files into a directory under /root, as the runbook does, runs the installer, and asks sudo,
# then runs as the deploy account, what each account may do: the restart and bench-run's five
# verbs, and nothing else; bad arguments refused by bench-run; only bench-run's own
# environment reaching bench_update.sh, even when sudo is told to keep more; the admin keeping
# root. Then the installer's refusals, an install cut off by a hangup, and its rollback.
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
# says <text> <description> <command...>: the command's output holds the text, whatever its exit.
says() {
	local text=$1 desc=$2 out
	shift 2
	out=$("$@" 2>&1)
	if [[ $out == *"$text"* ]]; then ok "$desc"; else bad "$desc: $(printf '%s' "$out" | tail -n 4 | tr '\n' ' ')"; fi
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
# A copy of the installer and its two files in a new root-only directory under /root.
copy_installer() {
	local dir
	dir=$(mktemp -d -p /root)
	cp -r "$REPO/infra/configs/install_deploy_sudo.sh" "$REPO/infra/configs/deploy_sudo" "$dir/"
	chmod -R go-w "$dir"
	printf '%s\n' "$dir"
}
# shellcheck disable=SC2317,SC2329  # called through check
neither_file() { [ ! -e /etc/sudoers.d/zz-sapphire-deploy ] && [ ! -e /usr/local/lib/sapphire-deploy ]; }
# Whether <account> is in every one of the given groups, and whether it is not in one.
# shellcheck disable=SC2317,SC2329  # called through check
in_groups() {
	local account=$1 group
	shift
	for group in "$@"; do id -nG "$account" | tr ' ' '\n' | grep -qx "$group" || return 1; done
}
# shellcheck disable=SC2317,SC2329  # called through check
not_in_group() { ! id -nG "$1" | tr ' ' '\n' | grep -qx "$2"; }

export DEBIAN_FRONTEND=noninteractive
if ! { apt-get update -qq && apt-get install -y -qq --no-install-recommends sudo git ca-certificates; } >/dev/null 2>&1; then
	bad "apt-get install sudo git"
	exit 1
fi
ok "$(sudo -V | head -n 1) on $(grep -m1 '^PRETTY_NAME=' /etc/os-release | cut -d= -f2- | tr -d '"')"

# --- The VM as it is: Google's guest agent's group and file, the startup script's old rule -----
useradd -m -s /bin/bash frappe
useradd -m -s /bin/bash deploy
useradd -m -s /bin/bash noah
groupadd google-sudoers
# All three in the agent's group; frappe in sudo as well ((ALL : ALL) ALL, with a password); deploy,
# as an account the agent created, in its default groups adm, docker and lxd too.
groupadd docker
groupadd lxd
for u in frappe deploy noah; do usermod -aG google-sudoers "$u"; done
usermod -aG sudo frappe
usermod -aG adm,docker,lxd deploy
printf '%%google-sudoers ALL=(ALL:ALL) NOPASSWD:ALL\n' >/etc/sudoers.d/google_sudoers
printf 'deploy ALL=(ALL) NOPASSWD: /usr/bin/systemctl restart frappe-bench\n' >/etc/sudoers.d/deploy
chmod 0440 /etc/sudoers.d/google_sudoers
# 0644, as the startup script wrote it before v1.871.0: sudo takes it, visudo -c does not.
chmod 0644 /etc/sudoers.d/deploy
# No systemd in a container: a systemctl that says what it was asked.
# shellcheck disable=SC2016  # the stand-in expands these when it runs, not now
printf '#!/bin/sh\necho "systemctl $* as $(id -un)"\n' >/usr/bin/systemctl
chmod 0755 /usr/bin/systemctl
check "C sudo's visudo accepts the sudoers file" visudo -c -q -f "$REPO/infra/configs/deploy_sudo/sudoers"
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
printf 'stub user=%s pwd=%s args=[%s] home=%s path=%s allow_downgrade=[%s] bench_dir=[%s] git_dir=[%s] bench_run=[%s] lock=%s\n' \
	"$(id -un)" "$PWD" "$*" "$HOME" "$PATH" "${ALLOW_DOWNGRADE:-}" "${BENCH_DIR:-}" "${GIT_DIR:-}" "${BENCH_RUN_VERSION:-}" "$lock"
if [ "${1:-}" = state ]; then
	touch /tmp/state-started
	[ ! -e /tmp/slow-state ] || sleep 5
	printf 'UPSTREAM-AUTO-JSON {"kind":"bench","site":"site1.test"}\n'
fi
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

# --- Where the installer may run from ------------------------------------------------------
INST=$(copy_installer)
READABLE=$(mktemp -d)
cp -r "$INST/." "$READABLE/"
chmod -R a+rX "$READABLE"
says "run it with sudo" "the installer refuses to run without root" as noah "bash $READABLE/install_deploy_sudo.sh --check"
NIKS=/home/noah/inst
cp -r "$INST" "$NIKS"
chown -R noah "$NIKS"
says "run this from a copy only root can change" "the installer refuses a copy another account can change" \
	bash "$NIKS/install_deploy_sudo.sh" --check --admin noah
expect nonzero "the installer refuses a copy another account can change" bash "$NIKS/install_deploy_sudo.sh" --check --admin noah
says "run this from a copy only root can change" "the installer refuses a copy in a world-writable directory" \
	bash "$READABLE/install_deploy_sudo.sh" --check --admin noah
expect nonzero "the installer refuses deploy as the admin to keep root for" bash "$INST/install_deploy_sudo.sh" --admin deploy
check "the refusals took deploy out of no group" in_groups deploy docker lxd

# --- A 0644 file in /etc/sudoers.d: sudo minds nothing, visudo -c (and so the install) does ---------
says "sudo chmod 0440 /etc/sudoers.d/deploy" "--check names the 0644 file and the chmod that fixes it" \
	bash "$INST/install_deploy_sudo.sh" --check --admin noah
expect nonzero "--check fails while that file is 0644" bash "$INST/install_deploy_sudo.sh" --check --admin noah
expect nonzero "an install refuses while that file is 0644" bash "$INST/install_deploy_sudo.sh" --admin noah
check "the refused install changed nothing" neither_file
check "and took deploy out of no group" in_groups deploy docker lxd
chmod 0440 /etc/sudoers.d/deploy # the runbook's one-time step
check "the VM's sudo configuration passes visudo -c once that file is 0440" visudo -c -q

# --- The install ---------------------------------------------------------------------------
expect 0 "--check passes on the VM as copied" bash "$INST/install_deploy_sudo.sh" --check --admin noah
says "will     take deploy out of the docker group" "--check says it will take deploy out of docker" \
	bash "$INST/install_deploy_sudo.sh" --check --admin noah
check "--check changes nothing" neither_file
check "--check takes deploy out of no group" in_groups deploy docker lxd
says "deploy ran bench-run state as frappe, with no password" "the install succeeds, proven by a real call as deploy" \
	bash "$INST/install_deploy_sudo.sh" --admin noah
check "the install took deploy out of docker" not_in_group deploy docker
check "the install took deploy out of lxd" not_in_group deploy lxd
check "the install left deploy in adm" in_groups deploy adm
check "the install wrote down what it took" test "$(sort /var/lib/sapphire-deploy/removed-groups | tr '\n' ' ')" = "deploy docker deploy lxd "
check "that record is root's alone" test "$(stat -c '%U %a' /var/lib/sapphire-deploy)" = "root 700"
check "the sudoers file is root:root 0440" test "$(stat -c '%U:%G %a' /etc/sudoers.d/zz-sapphire-deploy)" = "root:root 440"
check "bench-run is root:root 0755" test "$(stat -c '%U:%G %a' /usr/local/lib/sapphire-deploy/bench-run)" = "root:root 755"
check "no staged or saved copies are left in /etc/sudoers.d" test -z "$(find /etc/sudoers.d -mindepth 1 -maxdepth 1 -name '.*')"
says "version 2, the same as" "--check reports the installed bench-run's version" bash "$INST/install_deploy_sudo.sh" --check --admin noah

# --- What sudo says each account may run --------------------------------------------------
W=/usr/local/lib/sapphire-deploy/bench-run
# A full commit, as a prod build passes it to bench-run 2 (v1.878.0).
C40=0123456789abcdef0123456789abcdef01234567
allowed deploy root /usr/bin/systemctl restart frappe-bench
allowed deploy frappe "$W" deploy
allowed deploy frappe "$W" deploy "$C40"
allowed deploy frappe "$W" upstream v16.61.0 v16.61.1
allowed deploy frappe "$W" state
allowed deploy frappe "$W" record
allowed deploy frappe "$W" health 2026-12-01T02:45:00
allowed deploy frappe "$W" health 2026-12-01T02:45:00 2026-12-01T03:00:00
refused deploy root /bin/bash
refused deploy root /bin/sh
refused deploy root /usr/bin/id
refused deploy root /usr/bin/systemctl stop frappe-bench
refused deploy root /usr/bin/systemctl restart frappe-bench --no-block
refused deploy root /usr/bin/systemctl edit frappe-bench
refused deploy root "$W" deploy
refused deploy root "$W" deploy "$C40"
refused deploy root sudoedit /etc/hosts
refused deploy frappe /bin/bash
refused deploy frappe /usr/bin/bash -c id
refused deploy frappe /usr/bin/git status
refused deploy frappe "$W"
refused deploy frappe "$W" deploynow
refused deploy frappe "$W" clear-mark
refused deploy noah /bin/bash
# frappe is in sudo ((ALL : ALL) ALL, with a password) as well as google-sudoers: !ALL covers both.
check "frappe is in both sudo and google-sudoers here" in_groups frappe sudo google-sudoers
refused frappe root /bin/bash
refused frappe root /usr/bin/systemctl restart frappe-bench
refused frappe deploy /bin/bash
allowed noah root /bin/bash
allowed noah frappe /bin/bash
allowed root root /bin/bash

# --- The same, run for real as the deploy account -----------------------------------------
expect nonzero "deploy: sudo -n -s is refused" as deploy "sudo -n -s true"
expect nonzero "deploy: sudo -n -i is refused" as deploy "sudo -n -i true"
expect nonzero "deploy: sudo -n bash is refused" as deploy "sudo -n bash -c true"
expect nonzero "deploy: sudo -n -u frappe bash is refused" as deploy "sudo -n -u frappe bash -c true"
expect nonzero "deploy: sudo -n -E is refused" as deploy "sudo -n -E -u frappe $W state"
expect nonzero "deploy: bench-run as root is refused" as deploy "sudo -n $W state"
expect nonzero "deploy: sudo -n -l /bin/bash fails, so the triggers' warning stays quiet" as deploy "sudo -n -l /bin/bash"
expect nonzero "frappe: sudo -n id is refused" as frappe "sudo -n id"
expect 0 "noah: sudo -n still reaches root" as noah "test \"\$(sudo -n id -u)\" = 0"
out=$(as deploy "sudo -n systemctl restart frappe-bench" 2>&1)
check "deploy: the restart runs as root ($out)" test "$out" = "systemctl restart frappe-bench as root"

STATE_LINE="stub user=frappe pwd=$BENCH args=[state] home=/home/frappe path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/home/frappe/.local/bin allow_downgrade=[] bench_dir=[] git_dir=[] bench_run=[2] lock=free"
out=$(as deploy "cd /tmp && ALLOW_DOWNGRADE=1 BENCH_DIR=/tmp GIT_DIR=/tmp PATH=/tmp/evil:\$PATH sudo -n -u frappe $W state" 2>&1)
check "bench-run state runs bench_update.sh state as frappe, in the bench, in bench-run's own environment" holds "$out" "$STATE_LINE"
check "bench-run says its version" holds "$out" "bench-run 2: state"
# Even when sudo is told to keep the caller's variables, bench-run drops them.
printf 'Defaults:deploy env_keep += "ALLOW_DOWNGRADE BENCH_DIR GIT_DIR"\n' >/etc/sudoers.d/aa-keep
chmod 0440 /etc/sudoers.d/aa-keep
out=$(as deploy "cd /tmp && ALLOW_DOWNGRADE=1 BENCH_DIR=/tmp GIT_DIR=/tmp sudo -n -u frappe $W state" 2>&1)
check "bench-run drops variables sudo was told to keep" holds "$out" "$STATE_LINE"
rm -f /etc/sudoers.d/aa-keep
out=$(as deploy "sudo -n -u frappe $W upstream v16.61.0 v16.61.1" 2>&1)
check "bench-run upstream passes two release tags" holds "$out" "args=[upstream v16.61.0 v16.61.1]"
for args in "upstream v16.61.0" "upstream v16.61.0 v16.61.1 v16.61.2" "upstream v16.61.0 'v16.61.1;id'" "upstream v16.61.0 \$'v16.61.1\\nid'" "upstream version-16 v16.61.1" "upstream 'v16.61.0 v16.61.1'" "health 2026-12-01" "health 2026-12-01T02:45:00 'x;id'" "health 2026-12-01T02:45:00 2026-12-01T02:45:00 x" "deploy now" "deploy ${C40:1}" "deploy ${C40}0" "deploy ${C40^^}" "deploy $C40 $C40" "deploy '$C40;id'" "deploy \$'$C40\\nid'" "deploy ''"; do
	out=$(as deploy "sudo -n -u frappe $W $args" 2>&1)
	status=$?
	if [ "$status" -ne 0 ] && [[ $out != *stub* ]]; then ok "refused by bench-run: $args"; else bad "refused by bench-run: $args (exit $status): $out"; fi
done
# Past sudo (as root, the way only a person could), bench-run refuses the same shapes itself.
for args in "upstream v16.61.0 'v16.61.1;id'" "upstream 'v16.61.0 v16.61.1'" "health 'x;id'" "clear-mark" "deploy now" "deploy '$C40 '"; do
	out=$(su -s /bin/bash frappe -c "$W $args" 2>&1)
	status=$?
	if [ "$status" -eq 2 ] && [[ $out != *stub* ]]; then ok "bench-run itself refuses: $args"; else bad "bench-run itself refuses: $args (exit $status): $out"; fi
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

# deploy <commit> (bench-run 2): exactly that commit, and only while the fetched main is that commit.
# A third commit upstream, and the checkout back at the first, as a VM two deploys behind would be.
as frappe "cd $APPDIR && git fetch -q upstream main && git reset -q --hard FETCH_HEAD && sed -i 's/^# The fetched stand-in/# The pinned stand-in/' infra/bench_update.sh && git commit -qam three && git push -q upstream main && git reset -q --hard HEAD~2"
ONE=$(as frappe "git -C $APPDIR rev-parse HEAD")
TIP=$(as frappe "git -C /home/frappe/upstream.git rev-parse main")
out=$(as deploy "sudo -n -u frappe $W deploy $ONE" 2>&1)
status=$?
if [ "$status" -eq 3 ] && [[ $out == *"main is at $TIP, not $ONE"*"a newer commit is on main"* ]] && [[ $out != *stub* ]]; then
	ok "bench-run deploy <commit> refuses with exit 3 when main has moved past that commit"
else
	bad "bench-run deploy <commit> refuses with exit 3 when main has moved past that commit (exit $status): $out"
fi
check "and checks nothing out" grep -q '^# A stand-in' "$APPDIR/infra/bench_update.sh"
out=$(as deploy "sudo -n -u frappe $W deploy $TIP" 2>&1)
status=$?
if [ "$status" -eq 0 ] && [[ $out == *"bench-run 2: deploy"*"deploying exactly that commit"*"args=[deploy $TIP]"*"lock=held"* ]] && grep -q '^# The pinned stand-in' "$APPDIR/infra/bench_update.sh"; then
	ok "bench-run deploy <commit> takes the script from that commit and runs its deploy <commit> under the bench's lock"
else
	bad "bench-run deploy <commit> runs the commit's own script with the commit, under the lock (exit $status): $out"
fi
exec 6>>"$BENCH/.deploy.lock"
check "the bench's lock is free once bench-run deploy <commit> has ended" flock -n 6
exec 6>&-

# The guest agent putting deploy back into its group changes nothing.
gpasswd -a deploy google-sudoers >/dev/null 2>&1
refused deploy root /bin/bash

# --- Refusals that change nothing -----------------------------------------------------------
cp /etc/sudoers.d/zz-sapphire-deploy /tmp/installed
BROKEN=$(copy_installer)
printf 'deploy ALL=(ALL) NOPASSWD ALL\n' >>"$BROKEN/deploy_sudo/sudoers"
expect nonzero "an install refuses a sudoers file visudo refuses" bash "$BROKEN/install_deploy_sudo.sh" --admin noah
check "the refused install left the installed file alone" cmp -s /etc/sudoers.d/zz-sapphire-deploy /tmp/installed
WIDE=$(copy_installer)
sed -i 's/^deploy ALL=(ALL:ALL) !ALL$/# (removed)/' "$WIDE/deploy_sudo/sudoers"
usermod -aG docker deploy # as if someone had put it back since the first install
says "the install was undone" "an install whose rules leave deploy root is undone" bash "$WIDE/install_deploy_sudo.sh" --admin noah
check "the undone install put the previous file back" cmp -s /etc/sudoers.d/zz-sapphire-deploy /tmp/installed
check "the undone install put deploy back in docker, where it was before it" in_groups deploy docker
refused deploy root /bin/bash
printf 'deploy ALL=(ALL) NOPASSWD: ALL\n' >/etc/sudoers.d/zzz-later
chmod 0440 /etc/sudoers.d/zzz-later
expect nonzero "--check reports a file read after ours" bash "$INST/install_deploy_sudo.sh" --check --admin noah
expect nonzero "an install refuses while a file is read after ours" bash "$INST/install_deploy_sudo.sh" --admin noah
rm -f /etc/sudoers.d/zzz-later
expect 0 "an install over an installed one succeeds" bash "$INST/install_deploy_sudo.sh" --admin noah
check "and takes deploy out of docker again" not_in_group deploy docker

# --- Rollback -------------------------------------------------------------------------------
gpasswd -d deploy google-sudoers >/dev/null 2>&1
says "deploys will FAIL now" "a rollback says so when deploy can no longer sudo to frappe" bash "$INST/install_deploy_sudo.sh" --rollback
gpasswd -a deploy google-sudoers >/dev/null 2>&1
expect 0 "an install after that succeeds" bash "$INST/install_deploy_sudo.sh" --admin noah
# A file back at 0644 after a good install must not stop a rollback halfway.
chmod 0644 /etc/sudoers.d/deploy
says "Deploys now run as they did before the install" "the rollback succeeds with a 0644 file in /etc/sudoers.d" \
	bash "$INST/install_deploy_sudo.sh" --rollback
check "the rollback removed both files" neither_file
check "the rollback put deploy back in docker and lxd" in_groups deploy docker lxd
says "sudo chmod 0440 /etc/sudoers.d/deploy" "and it names the 0644 file to fix" bash "$INST/install_deploy_sudo.sh" --rollback
chmod 0440 /etc/sudoers.d/deploy
expect 0 "an install after that succeeds" bash "$INST/install_deploy_sudo.sh" --admin noah
says "Deploys now run as they did before the install" "the rollback succeeds" bash "$INST/install_deploy_sudo.sh" --rollback
check "the rollback removed both files" neither_file
check "the rollback put deploy back in docker and lxd, as before the install" in_groups deploy docker lxd
check "and dropped its record" test ! -e /var/lib/sapphire-deploy
check "the configuration parses after the rollback" visudo -c -q
allowed deploy root /bin/bash
allowed noah root /bin/bash

# --- An install cut off by a hangup (a closed SSH window) is undone ---------------------------
rm -f /tmp/state-started
touch /tmp/slow-state
bash "$INST/install_deploy_sudo.sh" --admin noah >/tmp/hup.log 2>&1 &
pid=$!
for _ in $(seq 1 100); do
	[ -e /tmp/state-started ] && break
	sleep 0.2
done
kill -HUP "$pid"
wait "$pid"
status=$?
rm -f /tmp/slow-state
check "a hangup during the install ends it (exit $status)" test "$status" -eq 129
check "a hangup during the install undoes it" neither_file
check "and puts deploy back in docker and lxd" in_groups deploy docker lxd
check "and says so" grep -q "the install was undone" /tmp/hup.log
allowed deploy root /bin/bash

if [ "$FAILED" -eq 0 ]; then echo "ALL PASSED"; else echo "$FAILED FAILED"; fi
exit "$FAILED"
