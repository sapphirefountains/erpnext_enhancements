"""Bench-free tests for process privacy on the VMs (v1.921.0).

Hardening: on a stock Debian VM every account can read every other account's processes, command
lines included. infra/configs/proc_hidepid.sh mounts /proc with hidepid=invisible, so each process
is visible only to its own account, root and the group procview. systemd-logind (and polkit, where installed) get
that group first, because both must see other accounts' processes. Nothing runs the script before a
person does on a VM, so this runs it here against stand-ins for systemctl, mount, findmnt, getent and
groupadd, and a scratch /proc and /etc/systemd/system:

* the order that keeps a VM's sign-ins working: group, drop-ins, restart, then a check that every
  running service carries the group, and only then the remount;
* a refusal leaves /proc alone, and a second run changes nothing but the (idempotent) mount;
* --check changes nothing and --off undoes it;
* the startup script's block: run at every boot, skipped when the instance metadata says
  proc-hidepid=off, never fatal to the rest of the boot, and never /etc/fstab;
* the runbooks: no command prints another process's arguments, and every pgrep runs as root;
* the CI wiring.

`bench_update.sh state` reports whether /proc is hidden; that is tested with the rest of `state` in
test_upstream_auto.py.

Run: python -m unittest erpnext_enhancements.tests.test_proc_hidepid -v
"""

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "configs" / "proc_hidepid.sh"
STARTUP_SCRIPT = REPO_ROOT / "infra" / "configs" / "startup_script.sh"
RUNBOOK = REPO_ROOT / "infra" / "docs" / "process-privacy.md"
BENCH_UPDATE = REPO_ROOT / "infra" / "bench_update.sh"
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"

BLOCK_START = "# ── Each account sees only its own processes"
BLOCK_END = "# ── pyarrow's allocator"
CHECKOUT_PATH = "/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/proc_hidepid.sh"
LOGIND = "systemd-logind.service"
POLKIT = "polkit.service"
GID = "997"
PLAIN = "rw,nosuid,nodev,noexec,relatime"
DROPIN = (
	"# erpnext_enhancements: infra/configs/proc_hidepid.sh. This service must see other accounts'\n"
	"# processes while /proc is mounted with hidepid=invisible; the group exempts it.\n"
	"[Service]\n"
	"SupplementaryGroups=procview\n"
)

REQUIRE_TOOLS = os.environ.get("REQUIRE_PROC_HIDEPID_TOOLS") == "1"

# The stand-ins keep their state in $STATE: which units are installed, each unit's main process,
# the group's id once it exists, its members, the accounts that exist, and what /proc is mounted
# with. A unit with an `initgroups.<unit>` file switches to that account and resets its groups from
# /etc/group as it restarts, as polkitd does: it then carries the group only as a member.
STUB_SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >> "$STATE/calls"
case "$1" in
cat) grep -qxF "$3" "$STATE/installed" 2>/dev/null; exit $? ;;
show) cat "$STATE/pid.$6" 2>/dev/null || echo 0; exit 0 ;;
daemon-reload) [ ! -f "$STATE/reload-fails" ]; exit $? ;;
reload)
	[ -f "$STATE/dbus-reload-fails" ] && exit 1
	touch "$STATE/dbus-reloaded"
	exit 0 ;;
try-restart)
	[ -f "$STATE/restart-fails" ] && exit 1
	[ -f "$STATE/pid.$3" ] || exit 0
	pid=$(cat "$STATE/pid.$3")
	if [ -f "$STATE/initgroups.$3" ]; then
		if grep -qxF "$(cat "$STATE/initgroups.$3")" "$STATE/members" 2>/dev/null; then
			printf 'Name:\tx\nGroups:\t4 24 %s\n' "$(cat "$STATE/gid")" > "$PROC/$pid/status"
		else
			printf 'Name:\tx\nGroups:\t4 24\n' > "$PROC/$pid/status"
		fi
	elif [ -f "$STATE/restart-gives-group" ]; then
		printf 'Name:\tx\nGroups:\t4 24 %s\n' "$(cat "$STATE/gid")" > "$PROC/$pid/status"
	fi
	exit 0 ;;
esac
exit 0
"""
STUB_GETENT = r"""#!/bin/sh
if [ "$1" = passwd ]; then
	[ -f "$STATE/account.$2" ] || exit 2
	printf '%s:x:990:990::/nonexistent:/usr/sbin/nologin\n' "$2"
	exit 0
fi
[ "$1" = group ] && [ "$2" = procview ] && [ -f "$STATE/gid" ] || exit 2
members=$(paste -sd, "$STATE/members" 2>/dev/null)
printf 'procview:x:%s:%s\n' "$(cat "$STATE/gid")" "$members"
"""
# The bus as systemd 252 runs it: root is always answered; any other account is refused once this
# script's policy is in DBUS_DIR and the bus has reloaded, unless the test says the bus ignores it.
STUB_BUSCTL = r"""#!/bin/sh
echo "busctl-as-${STUB_USER:-root} $*" >> "$STATE/calls"
if [ -f "$STATE/bus-broken" ]; then echo "Failed to connect to bus: No such file or directory" >&2; exit 1; fi
if [ "${STUB_USER:-root}" != root ] && [ -f "$DBUS_DIR/procview-systemd1.conf" ] \
	&& [ -f "$STATE/dbus-reloaded" ] && [ ! -f "$STATE/bus-ignores-policy" ]; then
	echo 'Call failed: Rejected send message, 2 matched rules; type="method_call", member="GetUnitProcesses"' >&2
	exit 1
fi
echo 'a(sus) 1 "/init.scope" 1 "/sbin/init"'
"""
STUB_RUNUSER = r"""#!/bin/sh
[ "$1" = -u ] || exit 1
user=$2
shift 2
[ "$1" = -- ] && shift
STUB_USER=$user exec "$@"
"""
STUB_GPASSWD = r"""#!/bin/sh
echo "gpasswd $*" >> "$STATE/calls"
[ -f "$STATE/gpasswd-fails" ] && exit 1
echo "$2" >> "$STATE/members"
echo "Adding user $2 to group $3"
"""
STUB_GROUPADD = r"""#!/bin/sh
echo "groupadd $*" >> "$STATE/calls"
echo 997 > "$STATE/gid"
"""
STUB_MOUNT = r"""#!/bin/sh
echo "mount $*" >> "$STATE/calls"
[ -f "$STATE/mount-fails" ] && exit 32
[ -f "$STATE/mount-ignored" ] && exit 0
case "$2" in
remount,hidepid=off) echo "rw,nosuid,nodev,noexec,relatime" > "$STATE/opts" ;;
remount,hidepid=invisible,gid=*) echo "rw,nosuid,nodev,noexec,relatime,gid=${2#*gid=},hidepid=invisible" > "$STATE/opts" ;;
esac
"""
STUB_FINDMNT = r"""#!/bin/sh
cat "$STATE/opts" 2>/dev/null || echo "rw,nosuid,nodev,noexec,relatime"
"""


def _code(text):
	"""The script without its comment lines, so an absence check is not fooled by prose."""
	return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _linux_bash_or_skip(case):
	if not (sys.platform.startswith("linux") and shutil.which("bash")):
		case.skipTest("needs Linux with bash")


class _Scratch(unittest.TestCase):
	def setUp(self):
		_linux_bash_or_skip(self)
		self.tmp = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.bin = self.tmp / "bin"
		self.bin.mkdir()
		self.state = self.tmp / "state"
		self.state.mkdir()
		self.proc = self.tmp / "proc"
		self.proc.mkdir()
		self.systemd = self.tmp / "etc" / "systemd" / "system"
		self.systemd.mkdir(parents=True)
		self.dbus = self.tmp / "etc" / "dbus-1" / "system.d"
		for name, body in (
			("systemctl", STUB_SYSTEMCTL),
			("getent", STUB_GETENT),
			("groupadd", STUB_GROUPADD),
			("gpasswd", STUB_GPASSWD),
			("busctl", STUB_BUSCTL),
			("runuser", STUB_RUNUSER),
			("mount", STUB_MOUNT),
			("findmnt", STUB_FINDMNT),
		):
			self.exe(name, body)

	def exe(self, name, body):
		path = self.bin / name
		path.write_text(body, encoding="utf-8")
		path.chmod(path.stat().st_mode | stat.S_IXUSR)
		return path

	def touch(self, name, text=""):
		(self.state / name).write_text(text, encoding="utf-8")

	def install(self, unit, pid=None, groups="4 24"):
		with open(self.state / "installed", "a", encoding="utf-8") as f:
			f.write(unit + "\n")
		if pid is not None:
			self.touch(f"pid.{unit}", f"{pid}\n")
			(self.proc / str(pid)).mkdir()
			(self.proc / str(pid) / "status").write_text(f"Name:\tx\nGroups:\t{groups}\n", encoding="utf-8")

	def calls(self):
		path = self.state / "calls"
		return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

	def changes(self):
		"""Every call that changes something: not the reads (cat, show, the bus questions)."""
		return [c for c in self.calls() if not c.startswith(("systemctl cat ", "systemctl show ", "busctl-as-"))]

	def bus_questions(self):
		return [c for c in self.calls() if c.startswith("busctl-as-")]

	def policy(self):
		return self.dbus / "procview-systemd1.conf"

	def opts(self):
		path = self.state / "opts"
		return path.read_text(encoding="utf-8").strip() if path.exists() else PLAIN

	def env(self, **extra):
		env = {
			"PATH": f"{self.bin}:/usr/bin:/bin",
			"STATE": str(self.state),
			"PROC": str(self.proc),
			"PROC_DIR": str(self.proc),
			"SYSTEMD_DIR": str(self.systemd),
			"DBUS_DIR": str(self.dbus),
			"BUSCTL": str(self.bin / "busctl"),
			"RUNUSER": str(self.bin / "runuser"),
			"SYSTEMCTL": str(self.bin / "systemctl"),
			"MOUNT": str(self.bin / "mount"),
			"FINDMNT": str(self.bin / "findmnt"),
			"GETENT": str(self.bin / "getent"),
			"GROUPADD": str(self.bin / "groupadd"),
			"GPASSWD": str(self.bin / "gpasswd"),
			"REQUIRE_ROOT": "0",
		}
		env.update(extra)
		return env

	def run_script(self, *args, **extra):
		return subprocess.run(
			["bash", str(SCRIPT), *args], env=self.env(**extra), capture_output=True, text=True, timeout=30
		)

	def dropin(self, unit):
		return self.systemd / f"{unit}.d" / "procview.conf"


class HideTests(_Scratch):
	def test_a_fresh_vm_gets_the_group_the_dropin_a_restart_and_then_the_mount(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(
			self.changes(),
			[
				"groupadd --system procview",
				"systemctl daemon-reload",
				f"systemctl try-restart -- {LOGIND}",
				f"mount -o remount,hidepid=invisible,gid={GID} /proc",
				"systemctl reload dbus.service",
			],
		)
		self.assertEqual(self.dropin(LOGIND).read_text(encoding="utf-8"), DROPIN)
		self.assertEqual(stat.S_IMODE(self.dropin(LOGIND).stat().st_mode), 0o644)
		self.assertEqual(self.opts(), f"{PLAIN},gid={GID},hidepid=invisible")
		self.assertIn("hidden: each process is visible only to its own account", result.stdout)

	def test_polkit_gets_the_group_too_where_it_is_installed(self):
		self.install(LOGIND, pid=101)
		self.install(POLKIT, pid=202)
		self.touch("restart-gives-group")
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.dropin(POLKIT).read_text(encoding="utf-8"), DROPIN)
		self.assertIn(f"systemctl try-restart -- {POLKIT}", self.changes())

	def test_polkitd_joins_the_group_because_it_resets_its_own_groups(self):
		"""polkitd starts as root and switches to its own account with initgroups (polkit 122,
		become_user), so the drop-in's SupplementaryGroups= is gone by the time it serves anyone.
		Only a membership in /etc/group survives that."""
		self.install(LOGIND, pid=101)
		self.install(POLKIT, pid=202)
		self.touch("restart-gives-group")
		self.touch("account.polkitd")
		self.touch("initgroups." + POLKIT, "polkitd\n")
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(
			self.changes(),
			[
				"groupadd --system procview",
				"gpasswd -a polkitd procview",
				"systemctl daemon-reload",
				f"systemctl try-restart -- {LOGIND}",
				f"systemctl try-restart -- {POLKIT}",
				f"mount -o remount,hidepid=invisible,gid={GID} /proc",
				"systemctl reload dbus.service",
			],
		)
		self.assertIn("added polkitd to the group procview", result.stdout)
		self.assertNotIn("Adding user", result.stdout)

	def test_without_the_membership_polkitd_would_lack_the_group_and_nothing_is_mounted(self):
		"""What the membership is for: the drop-in alone leaves polkitd without the group, and the
		gate then refuses to hide anything."""
		self.install(LOGIND, pid=101)
		self.install(POLKIT, pid=202)
		self.touch("restart-gives-group")
		self.touch("initgroups." + POLKIT, "polkitd\n")  # its account is not in passwd here
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"{POLKIT} (process 202) does not carry the group procview", result.stderr)
		self.assertEqual(self.opts(), PLAIN)

	def test_a_failed_membership_leaves_proc_alone(self):
		self.install(LOGIND, pid=101)
		self.install(POLKIT, pid=202)
		self.touch("restart-gives-group")
		self.touch("account.polkitd")
		self.touch("gpasswd-fails")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn("could not add polkitd to the group procview", result.stderr)
		self.assertFalse(any(c.startswith("mount ") for c in self.calls()))

	def test_a_member_already_is_not_added_or_restarted_again(self):
		self.install(LOGIND, pid=101)
		self.install(POLKIT, pid=202)
		self.touch("restart-gives-group")
		self.touch("account.polkitd")
		self.touch("initgroups." + POLKIT, "polkitd\n")
		self.assertEqual(self.run_script().returncode, 0)
		(self.state / "calls").unlink()
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.changes(), [f"mount -o remount,hidepid=invisible,gid={GID} /proc"])

	def test_the_account_joins_even_where_its_service_is_not_installed(self):
		"""A later install of polkit then starts with the group already its own."""
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.touch("account.polkitd")
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn("gpasswd -a polkitd procview", self.changes())
		self.assertNotIn(f"systemctl try-restart -- {POLKIT}", self.changes())

	def test_a_service_that_is_not_installed_gets_nothing(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.assertEqual(self.run_script().returncode, 0)
		self.assertFalse((self.systemd / f"{POLKIT}.d").exists())
		self.assertNotIn(f"systemctl try-restart -- {POLKIT}", self.changes())

	def test_no_mount_while_a_running_service_lacks_the_group(self):
		self.install(LOGIND, pid=101)  # the restart does not bring the group
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"{LOGIND} (process 101) does not carry the group procview ({GID})", result.stderr)
		self.assertIn("/proc was left as it was", result.stderr)
		self.assertFalse(any(c.startswith("mount ") for c in self.calls()))
		self.assertEqual(self.opts(), PLAIN)

	def test_a_failed_restart_leaves_proc_alone(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-fails")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"could not restart {LOGIND}", result.stderr)
		self.assertFalse(any(c.startswith("mount ") for c in self.calls()))

	def test_a_service_that_is_not_running_is_not_waited_for(self):
		# It reads its drop-in, and so its group, when it starts.
		self.install(LOGIND)
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.opts(), f"{PLAIN},gid={GID},hidepid=invisible")

	def test_the_second_run_changes_nothing_but_the_mount(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.assertEqual(self.run_script().returncode, 0)
		(self.state / "calls").unlink()
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.changes(), [f"mount -o remount,hidepid=invisible,gid={GID} /proc"])

	def test_a_changed_dropin_is_rewritten_and_the_service_restarted(self):
		self.touch("gid", GID + "\n")
		self.install(LOGIND, pid=101, groups=f"4 24 {GID}")
		self.dropin(LOGIND).parent.mkdir(parents=True)
		self.dropin(LOGIND).write_text("[Service]\nSupplementaryGroups=other\n", encoding="utf-8")
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.dropin(LOGIND).read_text(encoding="utf-8"), DROPIN)
		self.assertEqual(
			self.changes(),
			[
				"systemctl daemon-reload",
				f"systemctl try-restart -- {LOGIND}",
				f"mount -o remount,hidepid=invisible,gid={GID} /proc",
				"systemctl reload dbus.service",
			],
		)

	def test_a_main_process_systemd_cannot_report_refuses_rather_than_skips(self):
		"""An unanswered question is not a stopped service: the gate refuses."""
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.touch(f"pid.{LOGIND}", "\n")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"could not read the main process of {LOGIND}; /proc was left as it was", result.stderr)
		self.assertEqual(self.opts(), PLAIN)

	def test_a_failed_write_leaves_no_temporary_file(self):
		self.install(LOGIND, pid=101)
		(self.systemd / f"{LOGIND}.d").mkdir(parents=True)
		self.exe("chmod", "#!/bin/sh\nexit 1\n")
		result = self.run_script(PATH=f"{self.bin}:/usr/bin:/bin")
		self.assertEqual(result.returncode, 1)
		self.assertIn("could not write", result.stderr)
		self.assertEqual(list((self.systemd / f"{LOGIND}.d").iterdir()), [])
		self.assertFalse(any(c.startswith("mount ") for c in self.calls()))

	def test_a_mount_that_does_not_take_is_a_failure(self):
		self.install(LOGIND)
		self.touch("mount-ignored")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn("the remount did not take", result.stderr)

	def test_a_failed_mount_is_a_failure(self):
		self.install(LOGIND)
		self.touch("mount-fails")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn("could not remount /proc with hidepid=invisible", result.stderr)

	def test_systemds_process_lists_go_to_root_alone(self):
		"""PID 1 lists any unit's processes, command lines included, to any account that asks over
		D-Bus, which hidepid cannot reach. The policy refuses that to everyone but root; the script
		then asks as nobody (refused) and as root (answered)."""
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		result = self.run_script()
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		import xml.etree.ElementTree as ET

		root = ET.parse(self.policy()).getroot()
		self.assertEqual(root.tag, "busconfig")
		(policy,) = root.findall("policy")
		self.assertEqual(policy.attrib, {"context": "default"})
		self.assertEqual(
			[(r.tag, r.attrib) for r in policy],
			[
				("deny", {"send_destination": "org.freedesktop.systemd1", "send_member": "GetUnitProcesses"}),
				("deny", {"send_destination": "org.freedesktop.systemd1", "send_member": "GetProcesses"}),
			],
		)
		self.assertEqual(stat.S_IMODE(self.policy().stat().st_mode), 0o644)
		question = (
			"call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager "
			"GetUnitProcesses s init.scope"
		)
		self.assertEqual(self.bus_questions(), [f"busctl-as-root {question}", f"busctl-as-nobody {question}"])
		self.assertIn("systemd lists processes to root alone", result.stdout)

	def test_a_policy_the_bus_does_not_apply_is_a_failure_after_the_mount(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.touch("bus-ignores-policy")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn("systemd still lists them to an account other than root", result.stderr)
		# /proc is hidden all the same: the bus does not take that back.
		self.assertEqual(self.opts(), f"{PLAIN},gid={GID},hidepid=invisible")

	def test_a_bus_that_answers_nobody_proves_nothing(self):
		"""A refusal from a bus that cannot be reached at all is not the policy at work."""
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.touch("bus-broken")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn("did not take", result.stderr)

	def test_a_failed_bus_reload_is_a_failure(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.touch("dbus-reload-fails")
		result = self.run_script()
		self.assertEqual(result.returncode, 1)
		self.assertIn("the bus did not reload", result.stderr)

	def test_it_refuses_without_root_and_changes_nothing(self):
		if os.geteuid() == 0:
			self.skipTest("running as root")
		self.install(LOGIND, pid=101)
		result = self.run_script(REQUIRE_ROOT="1")
		self.assertEqual(result.returncode, 1)
		self.assertIn("run this as root", result.stderr)
		self.assertEqual(self.changes(), [])

	def test_an_unknown_argument_is_a_usage_error(self):
		for args in (("--on",), ("--check", "--off"), ("",)):
			result = self.run_script(*args)
			self.assertEqual(result.returncode, 2, args)
			self.assertIn("usage:", result.stderr)
		self.assertEqual(self.changes(), [])


class CheckAndOffTests(_Scratch):
	def test_check_says_not_hidden_and_changes_nothing(self):
		self.install(LOGIND, pid=101)
		result = self.run_script("--check", REQUIRE_ROOT="1")
		self.assertEqual(result.returncode, 1)
		self.assertIn("not hidden", result.stdout)
		self.assertEqual(self.changes(), [])

	def test_check_says_hidden_once_hidden(self):
		self.install(LOGIND, pid=101)
		self.touch("restart-gives-group")
		self.assertEqual(self.run_script().returncode, 0)
		(self.state / "calls").unlink()
		result = self.run_script("--check", REQUIRE_ROOT="1")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn(f"hidden: /proc is mounted {PLAIN},gid={GID},hidepid=invisible", result.stdout)
		self.assertEqual(self.changes(), [])

	def test_check_does_not_pass_a_hidepid_without_the_group(self):
		self.touch("gid", GID + "\n")
		self.touch("opts", f"{PLAIN},hidepid=invisible\n")
		result = self.run_script("--check")
		self.assertEqual(result.returncode, 1)
		self.assertIn("hidden, but not with the procview group exempt", result.stdout)

	def test_the_old_spelling_counts(self):
		self.install(LOGIND)
		self.assertEqual(self.run_script().returncode, 0)
		self.touch("opts", f"{PLAIN},gid={GID},hidepid=2\n")
		self.assertEqual(self.run_script("--check").returncode, 0)

	def test_check_does_not_pass_without_the_bus_policy(self):
		self.install(LOGIND)
		self.assertEqual(self.run_script().returncode, 0)
		self.policy().unlink()
		result = self.run_script("--check")
		self.assertEqual(result.returncode, 1)
		self.assertIn("but systemd still lists every process to every account", result.stdout)

	def test_off_takes_the_bus_policy_away_too(self):
		self.install(LOGIND)
		self.assertEqual(self.run_script().returncode, 0)
		(self.state / "calls").unlink()
		result = self.run_script("--off")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.changes(), ["mount -o remount,hidepid=off /proc", "systemctl reload dbus.service"])
		self.assertFalse(self.policy().exists())
		self.assertEqual(self.opts(), PLAIN)

	def test_off_shows_every_process_again(self):
		self.touch("opts", f"{PLAIN},gid={GID},hidepid=invisible\n")
		result = self.run_script("--off")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.changes(), ["mount -o remount,hidepid=off /proc"])
		self.assertEqual(self.opts(), PLAIN)
		self.assertIn("until the next boot", result.stdout)

	def test_off_refuses_without_root(self):
		if os.geteuid() == 0:
			self.skipTest("running as root")
		result = self.run_script("--off", REQUIRE_ROOT="1")
		self.assertEqual(result.returncode, 1)
		self.assertEqual(self.changes(), [])


class StartupBlockTests(_Scratch):
	"""The startup script's block, cut out and run with a stand-in curl and script."""

	def setUp(self):
		super().setUp()
		self.stub_script = self.tmp / "proc_hidepid.sh"
		self.stub_script.write_text('echo "hidepid $*" >> "$STATE/calls"\nexit "$(cat "$STATE/exit" 2>/dev/null || echo 0)"\n')

	def block(self):
		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		start = script.index(BLOCK_START)
		return script[start : script.index(BLOCK_END, start)]

	def run_block(self, status=None, body="", script_path=None):
		"""Runs the block with a curl that answers like `curl -i` from the metadata server: the
		status line, then the body. status None is a curl that gets no answer at all."""
		if status is None:
			curl = '#!/bin/sh\necho curl >> "$STATE/curl-calls"\nexit 28\n'
		else:
			curl = (
				'#!/bin/sh\necho curl >> "$STATE/curl-calls"\n'
				f"printf 'HTTP/1.1 {status} X\\r\\nMetadata-Flavor: Google\\r\\n\\r\\n%s' '{body}'\n"
			)
		self.exe("curl", curl)
		self.exe("sleep", '#!/bin/sh\necho "sleep $*" >> "$STATE/sleeps"\n')
		block = self.block().replace(CHECKOUT_PATH, str(script_path or self.stub_script))
		path = self.tmp / "block.sh"
		path.write_text(block, encoding="utf-8")
		result = subprocess.run(
			["bash", str(path)], env=self.env(), capture_output=True, text=True, timeout=30
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		return result.stdout, self.calls()

	def tries(self):
		path = self.state / "curl-calls"
		return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

	def test_the_block_sits_after_mariadb_and_before_the_bench_units(self):
		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		self.assertLess(script.index("# ── Start MariaDB"), script.index(BLOCK_START))
		self.assertLess(script.index(BLOCK_START), script.index(BLOCK_END))
		self.assertIn(f"PROC_HIDEPID={CHECKOUT_PATH}\n", self.block())

	def test_no_template_syntax_of_its_own(self):
		# compute.tf renders the startup script through templatefile().
		self.assertNotIn("${", self.block())
		self.assertNotIn("%{", self.block())

	def test_it_runs_the_script_when_the_metadata_has_no_switch(self):
		out, calls = self.run_block(status=404)
		self.assertEqual(calls, ["hidepid "])
		self.assertNotIn("WARNING", out)
		self.assertEqual(self.tries(), 1)

	def test_it_runs_the_script_when_the_switch_says_anything_but_off(self):
		_, calls = self.run_block(status=200, body="on")
		self.assertEqual(calls, ["hidepid "])

	def test_proc_hidepid_off_in_the_metadata_skips_it(self):
		out, calls = self.run_block(status=200, body="off")
		self.assertEqual(calls, [])
		self.assertIn("proc-hidepid=off in the instance metadata", out)

	def test_no_answer_leaves_processes_visible(self):
		"""The switch is the way back, so an unreadable switch must not hide anything: three tries,
		then every process stays visible for this boot, and the log says so."""
		out, calls = self.run_block(status=None)
		self.assertEqual(calls, [])
		self.assertEqual(self.tries(), 3)
		self.assertEqual((self.state / "sleeps").read_text(encoding="utf-8").splitlines(), ["sleep 2", "sleep 2"])
		self.assertIn("WARNING: could not read proc-hidepid from the metadata server after 3 tries", out)

	def test_a_server_error_is_no_answer(self):
		out, calls = self.run_block(status=503)
		self.assertEqual(calls, [])
		self.assertEqual(self.tries(), 3)
		self.assertIn("every process stays visible to every account this boot", out)

	def test_a_failure_is_a_warning_and_the_boot_goes_on(self):
		self.touch("exit", "1")
		out, calls = self.run_block(status=404)
		self.assertEqual(calls, ["hidepid "])
		self.assertIn("WARNING: processes are not hidden from other accounts", out)

	def test_a_missing_script_is_a_warning(self):
		out, calls = self.run_block(status=404, script_path=self.tmp / "absent.sh")
		self.assertEqual(calls, [])
		self.assertIn("is missing; processes are not hidden", out)


class StaticTests(unittest.TestCase):
	def setUp(self):
		self.script = SCRIPT.read_text(encoding="utf-8")

	def test_bash_n(self):
		if not shutil.which("bash") or sys.platform == "win32":
			if REQUIRE_TOOLS:
				self.fail("bash is required")
			self.skipTest("bash")
		result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)

	def test_shellcheck(self):
		if not shutil.which("shellcheck"):
			if REQUIRE_TOOLS:
				self.fail("shellcheck is required")
			self.skipTest("shellcheck")
		result = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stdout)

	def test_strict_mode(self):
		self.assertIn("\nset -euo pipefail\n", self.script)

	def test_never_fstab(self):
		"""A boot that went wrong with it must not keep going wrong: the startup script applies it,
		and the metadata switch plus a reset always undo it."""
		self.assertNotIn("fstab", _code(self.script))
		block = STARTUP_SCRIPT.read_text(encoding="utf-8")
		block = block[block.index(BLOCK_START) : block.index(BLOCK_END)]
		self.assertNotIn("fstab", _code(block))

	def test_the_exempt_services_are_logind_and_polkit(self):
		self.assertIn(f'readonly UNITS="{LOGIND} {POLKIT}"', self.script)
		self.assertIn(f'readonly MEMBERS="polkitd:{POLKIT}"', self.script)
		self.assertIn("readonly GROUP=procview", self.script)

	def test_the_gate_comes_before_the_mount(self):
		code = _code(self.script)
		hide = code[code.index("hide() {") :]
		self.assertLess(hide.index('carries_group "$pid" "$gid" ||'), hide.index('"$MOUNT" -o "remount,hidepid=invisible'))
		self.assertLess(hide.index("try-restart"), hide.index("carries_group"))

	def test_the_runbook_and_the_script_name_each_other(self):
		runbook = RUNBOOK.read_text(encoding="utf-8")
		self.assertIn("infra/docs/process-privacy.md", self.script)
		self.assertIn("../configs/proc_hidepid.sh", runbook)
		self.assertIn("proc-hidepid=off", runbook)
		self.assertIn("--off", runbook)
		self.assertIn("infra/docs/process-privacy.md", STARTUP_SCRIPT.read_text(encoding="utf-8"))
		self.assertIn("infra/docs/process-privacy.md", BENCH_UPDATE.read_text(encoding="utf-8"))

	def test_the_runbooks_never_list_arguments_and_look_as_root(self):
		"""Every runbook under infra/docs and docs. Root still sees every process on a hidden /proc,
		so no command there prints another process's arguments (`ps aux`, `ps -ef`, `pgrep -a`). A
		`pgrep` run as a plain account sees only that account's processes once /proc is hidden, so a
		"nothing is running: good" check, or the error-log runbook's "no process holds this lock,
		delete it", would pass on a VM where something is running: each one runs under sudo. And a
		`-f` pattern must not match sudo's own command line, which carries the pattern: otherwise the
		check always finds something and a guard never lets anyone through."""
		checked = 0
		paths = sorted((REPO_ROOT / "infra" / "docs").glob("*.md")) + sorted((REPO_ROOT / "docs").glob("*.md"))
		for path in paths:
			text = path.read_text(encoding="utf-8")
			for block in re.findall(r"```(?:bash|sh|powershell)\n(.*?)```", text, re.S):
				for line in block.splitlines():
					command = line.split(" #", 1)[0]
					self.assertNotRegex(
						command, r"\bps\s+(aux|-ef|-o\s+args)|\bpgrep\s+(-\w*a|--list-full)|/cmdline", path.name
					)
					for match in re.finditer(r"(\S+\s+)?\bpgrep\s+(-\w+)\s+'([^']+)'", command):
						checked += 1
						self.assertEqual(
							(match.group(1) or "").strip().strip("\"'"), "sudo", f"{path.name}: {line.strip()}"
						)
						if "f" in match.group(2):
							pattern = match.group(3)
							own = f"sudo pgrep {match.group(2)} {pattern}"
							self.assertIsNone(re.search(pattern, own), f"{path.name}: {pattern} matches sudo itself")
		self.assertGreaterEqual(checked, 7)

	def test_state_reports_it_and_nothing_else_reads_it(self):
		"""`bench_update.sh state` says whether processes are hidden (tested with the rest of `state`
		in test_upstream_auto.py). It is a report: nothing else in the script reads it, so nothing
		can refuse on it."""
		code = _code(BENCH_UPDATE.read_text(encoding="utf-8"))
		state = code[code.index("\nstate() {") : code.index("\nrecord() {")]
		self.assertIn('"$(proc_privacy)"', state)
		# The definition and that one call.
		self.assertEqual(code.count("proc_privacy"), 2)

	def test_ci_runs_this_suite(self):
		ci = CI.read_text(encoding="utf-8")
		self.assertIn("python -m unittest erpnext_enhancements.tests.test_proc_hidepid -v", ci)


if __name__ == "__main__":
	unittest.main()
