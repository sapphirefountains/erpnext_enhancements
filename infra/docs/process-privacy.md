# Process privacy on the VMs: hidepid

[`infra/configs/proc_hidepid.sh`](../configs/proc_hidepid.sh) does two things.

- **It mounts `/proc` with `hidepid=invisible`.** Each process on the VM, and its command line, is
  then visible only to:
  - its own account;
  - root, when it holds `CAP_SYS_PTRACE`;
  - members of the group `procview`.
- **It keeps systemd's process lists to root.** systemd itself lists any unit's processes, with their
  command lines, to any account that asks over D-Bus. At systemd 252 its own bus policy allows that
  for `GetUnitProcesses` and `GetProcesses`, and PID 1 reads the command lines as root, so hidepid
  cannot stop it. The policy file `/etc/dbus-1/system.d/procview-systemd1.conf` refuses both methods
  to every account but root.
  - dbus reads `/etc/dbus-1/system.d` after systemd's own policy in `/usr/share`, so the refusals win.
  - Root's own policy in systemd's file is applied after every default one, so root is still
    answered.
  - After the remount, the script asks systemd for a process list as `nobody` and as root. It fails
    unless `nobody` is refused and root is answered.

**Why.** Hardening. Out of the box, Debian lets every account on a VM see every other account's
processes, command lines included. That includes the deploy account and the service accounts of
nginx, Redis and MariaDB. A command line is not always meant for every account. With hidepid, an
account sees its own processes and nobody else's.

`bench_update.sh state` reports it since v1.921.0. Its bench line carries `"proc"` with one of these
values:
- `hidden`: both halves are in place;
- `partly`: `/proc` is hidden, but the bus policy is missing;
- `visible`;
- `unknown`.

It only reports. Nothing refuses on it.

## The group, and why it exists

systemd treats a system-wide `hidepid` as unsupported. Debian's release notes say so too. The reason
is that root alone is not enough to see past it: a root service without `CAP_SYS_PTRACE` is shut out
like any other account.

- **systemd-logind** is such a service. At systemd 252 (Debian 12) it runs as root without that
  capability. It must see the process an SSH sign-in comes from in order to register the session.
- **polkit**, where it is installed, runs as its own user and must see the process that asks it.

So the script:
- gives each of these services the group `procview` through a drop-in,
  `/etc/systemd/system/<unit>.d/procview.conf`;
- adds the account `polkitd`, where it exists, to the group as a member. polkitd starts as root and
  switches to that account itself, resetting its groups from `/etc/group` as it does (polkit 122),
  so the drop-in's group alone would not reach it;
- restarts a service whose drop-in or membership it just changed, if it is running;
- remounts `/proc` only once every one of these services that is running carries the group.

A service or account that does not exist is skipped. The mount is
`hidepid=invisible,gid=<procview's id>`.

## What else could it break: checked

Only logind and polkit need the `gid=` exception. Everything else was checked as below (v1.921.0,
against the unit files each project ships and frappe 16.63.2):

| What | Runs as | Effect |
|---|---|---|
| systemd-logind | root, without `CAP_SYS_PTRACE` | **Needs the group**: sign-ins register through it. |
| polkit (`polkitd`), where installed | its own account, switched to by itself | **Needs the group**, as a member of it. |
| Google guest agent and its manager, compat manager, workload-cert refresh; OS Config agent | root, no capability limit | None: root with every capability sees every process. |
| Ops Agent (Fluent Bit, OpenTelemetry collector) | root, no capability limit | None. Per-process metrics are off anyway ([`ops-agent.yaml`](../configs/ops-agent.yaml)). |
| systemd itself, journald, coredump | root, with `CAP_SYS_PTRACE` | None. |
| sshd, cron, `sudo` | root | None. The deploy account's `sudo -u frappe` and `sudo -iu frappe` run as root, and their PAM session reaches logind, which has the group. |
| fail2ban | not installed | Nothing in `infra/` installs it. It reads logs as root anyway. |
| The bench: honcho, gunicorn, workers, scheduler, socketio, Redis | `frappe` | None. Each reads only `frappe`'s own processes: frappe 16.63.2's PDF generator looks for its own Chrome, and its concurrency limiter for its own gunicorn. systemd does the restarts. `bench_update.sh` looks only for its own account's migrate (`pgrep -u`). |
| MariaDB, nginx | their own users | None: neither reads other accounts' processes. |
| **People** | their own accounts | `ps`, `pgrep` and `top` show only your own processes, and `systemctl status` and `loginctl` show no process list at all. Use `sudo`. The runbooks' `pgrep` checks run under `sudo` for this reason. Run as you, "no development server: good" would print whatever was running, and the error-log runbook's stale-lock check would call a live lock stale. |
| Anything else that asks systemd for a unit's processes over D-Bus | not root | Refused. On these VMs only people do (`systemctl status`, `loginctl`). Every agent above is root. |

## How it reaches a VM

- **By hand, without a restart.** See the steps below. This is the first time on each VM.
- **On every boot.** [`startup_script.sh`](../configs/startup_script.sh) runs the script from the app
  checkout. The startup script is VM metadata and changes only at a Terraform apply of the test and
  prod states. `terraform plan` should show the instance's startup script changed in place, and
  nothing else.

**Not in `/etc/fstab`, on purpose.** If a boot went wrong with it, an fstab entry would make every
later boot go wrong the same way, and only a sign-in could remove it. Through the startup script
instead, these two always undo it:
- **`--off`.** It shows processes again at once and removes the bus policy, until the next boot.
- **The instance metadata attribute `proc-hidepid=off`, then a reset.** This one needs no sign-in.
  - The startup script reads the attribute and leaves `/proc` alone.
  - Because this is the way back, only a clear answer hides anything: no attribute (a 404), or a
    value other than `off`, within 3 tries. An unclear answer leaves every process visible for that
    boot and logs a WARNING.
  - The bus policy stays in place: it refuses only a process list, never a sign-in.
  - Terraform manages this instance's metadata, so the attribute lasts only until the next apply of
    that state. After that apply, the next boot hides processes again.

## First time on a VM: TEST, then production

The operations manager runs these, one VM at a time. The VM must already run a deploy that includes
v1.921.0, so the script is in its checkout. Sign in the usual way:

```bash
gcloud compute ssh test-erpnext-spot-vm --zone=us-central1-a --project=erpnext-465317 --tunnel-through-iap
```

1. **Hide them. Keep this first session open until the end:** it is your way back if a new sign-in
   misbehaves.
   ```bash
   S=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/proc_hidepid.sh
   sudo bash "$S" --check # expect "not hidden: ..."
   sudo bash "$S"         # expect "hidden: ..." as its last line
   ```
   - The first run creates the group and writes the drop-in.
   - It restarts `systemd-logind`, which keeps the open sessions.
   - It writes the bus policy and reloads dbus, which keeps every connection.
   - If it stops with "does not carry the group", nothing was remounted. Send its output on.
   - If it stops with "systemd still lists them", `/proc` is hidden but the bus policy did not
     take. Send its output on. Undoing it is not needed for that.
2. **From your computer, open a second session with the same command.** It should sign in as fast as
   before. In it:
   ```bash
   loginctl list-sessions        # this new session is listed
   sudo -n true && echo sudo ok  # sudo still works
   ps -e -o comm= | wc -l        # a handful: only your own processes
   sudo ps -e -o comm= | wc -l   # every process (root still sees them all)
   systemctl status systemd-logind --no-pager -n 0       # warns "Failed to dump process list ... Access denied"
   sudo systemctl status systemd-logind --no-pager -n 0  # ends with logind's own process
   ```
   **Never run a process listing that prints arguments on these VMs, hidden or not:** no `ps aux`,
   `ps -ef` or `pgrep -a`. Root still sees every command line.
3. **Check the rest.**
   - The site loads.
   - The Ops Agent is active: `sudo systemctl status 'google-cloud-ops-agent*'`.
   - `sudo bash "$S" --check` says hidden.
   - `bench_update.sh state` says so too:
     ```bash
     sudo -iu frappe bash -c 'cd ~/frappe-bench && bash apps/erpnext_enhancements/infra/bench_update.sh state' | grep -o '"proc":"[a-z]*"'
     ```
     It prints `"proc":"hidden"`. `partly` means the bus policy is missing.
   - On TEST, the next deploy finishes as usual.
4. **Undo, if anything is wrong.** From the first session:
   ```bash
   sudo bash "$S" --off   # expect "every process is visible to every account again"
   ```
   - Write down what broke.
   - Leave the drop-in and the group: they change nothing while `/proc` is not hidden.
   - If no session works at all, use the metadata switch from your computer. The reset restarts
     the VM:
     ```bash
     gcloud compute instances add-metadata test-erpnext-spot-vm --zone=us-central1-a --project=erpnext-465317 --metadata=proc-hidepid=off
     gcloud compute instances reset test-erpnext-spot-vm --zone=us-central1-a --project=erpnext-465317
     ```
5. **Production.** Once TEST has been fine through a deploy, do steps 1-4 on production. Its sign-in:
   ```bash
   gcloud compute ssh production-erpnext-standard-vm --zone=us-east4-a --project=erpnext-465317 --tunnel-through-iap
   ```
   Its metadata switch, **only** for step 4's case where no session works. The reset restarts
   production:
   ```bash
   gcloud compute instances add-metadata production-erpnext-standard-vm --zone=us-east4-a --project=erpnext-465317 --metadata=proc-hidepid=off
   gcloud compute instances reset production-erpnext-standard-vm --zone=us-east4-a --project=erpnext-465317
   ```
6. **Keep it across reboots** with the Terraform apply of the test and prod states (the startup
   script). Until then, a reboot shows processes again. A later step 1 on that VM puts it back.

## Checking later

- `sudo bash proc_hidepid.sh --check` changes nothing. It needs no root itself, only read access to
  the app checkout. It exits 0 when `/proc` is hidden with the group exempt and the bus policy is in
  place.
- `bench_update.sh state` carries `"proc"` in its bench line.
- `/var/log/startup-script.log` holds the last boot's lines from the script. A boot that did not hide
  processes says `WARNING: processes are not hidden from other accounts` there.
