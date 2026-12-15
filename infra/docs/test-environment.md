# TEST environment: rebuild it as an isolated copy of production

TEST (`beta.erp.sapphirefountains.com`) is the VM `test-erpnext-spot-vm` in `us-central1-a`,
managed by the **test** Terraform state (`test.tfvars`), behind the shared state's `spot-glb` load
balancer. This page rebuilds it from **prod's own disk snapshots** and isolates it before anyone
uses it. The cutover runbook's section 2 (`docs/migration/wi051-cutover-runbook.md`) is the
reason it exists: the December finance UAT (WI-022) runs on a TEST copy of prod.

## What happened to the old one

`infra/configs/spot_vm.yaml` gave the Spot VM `termination_action: "DELETE"`. When GCP preempts a
Spot VM with that setting, it **deletes** the instance. The disks survived (they are separate
Terraform resources), but the instance was gone, and nothing recreates it except an apply. Every
deploy since September logged `test-erpnext-spot-vm is NOT_FOUND` and skipped it, because
`app-deploy-test` runs with `_ALLOW_SKIP=true`, so nobody was told. On 2026-11-25 beta answered
503: the load balancer, its certificate and DNS were all fine, with no backend behind them. Step 0
below reads the audit log entry that dates the deletion.

The default is now `STOP`: a preempted VM stays, TERMINATED, and one `gcloud compute instances
start` brings it back. While the UAT runs, TEST is not Spot at all (`STANDARD`).

## Why a copy of prod's snapshots, not a fresh install and a backup restore

- **Exact versions for free.** The copy runs prod's bench: frappe 16.61.0, erpnext 16.61.0,
  erpnext_enhancements as deployed, frappe_assistant_core, payments, newsletter, telephony, on
  prod's Debian 12 and MariaDB 10.11. A fresh install means matching all of that by hand.
- **No transfer.** The data disk holds the database (`/data/mysql`) and the site's files, so there
  is no backup to download and restore.
- **It doubles as a restore test of prod's snapshots.** Runbook item 1.3 asks for exactly that.
- **The cost:** a copy boots with prod's live configuration, so it must be isolated **before** it
  boots, not after. That is what `test_vm_isolation` and `infra/isolate_test_copy.py` are for.

A fresh install cannot run under the egress lockdown (pip, npm and git need the internet), and
takes hours rather than minutes.

## Why isolation comes first

A copy left as it is would, within the hour:

| What | Why it matters |
|---|---|
| QuickBooks hourly token refresh | It checks only `realm_id`, not `sync_enabled`. Refreshing **rotates prod's Intuit refresh token** and leaves prod holding a stale one. |
| Stripe hourly autopay sweep | **Charges saved cards.** The copy does not know about prod's later charges. |
| Calendar sync | Events are keyed on the site name, and the copy keeps prod's, so it **rewrites or deletes prod's events**. |
| Offsite backup | Uploads into prod's backup folder and **trashes prod's older backups** by age. |
| Accounting Intake | **Moves files out of prod's watched Drive folder**, so prod never sees them. |
| Triton gateway | Texts staff (digests, leave-by pings). `mute_emails` does not stop SMS. |
| Marketing | Publishes due posts to the public social accounts a second time. |
| Email | About 40 digests and reminders, plus IMAP pulls that race prod for the same mail. |

So the order is: the lockdown exists before the VM; the startup script stops the bench first thing
on every boot (on the copy's first boot, systemd has already started prod's unit, so the bench gets
those few seconds: it can reach nothing, and whatever it changes stays on the copy); the VM moves to
the production units (gunicorn) while nothing runs; the script switches everything off and takes
away every credential; only then does the bench start.

The script also takes away what would let someone act **as prod's users or prod's integrations**
from the copy: every encrypted secret (Connected Apps, Social Login Keys, the payments app's Stripe
Settings, every user's API secret), the sessions and OAuth tokens and codes that came over with the
database, and every API key. Then it replaces the site's `encryption_key`. That key decrypts every
one of those secrets and also encrypts prod's backups, so after the script prod's key is not on
TEST at all.

## Cost (us-central1, list prices, December 2026)

| | Monthly |
|---|---|
| VM `e2-highmem-2` (2 vCPU, 16 GB), STANDARD, running all month | about **$66** |
| Disks: 50 GB boot + 200 GB data, pd-balanced at $0.10/GiB | **$25** |
| Daily snapshots of the test disks, 7 kept (incremental) | about $3-8 |
| **TEST while the UAT runs** | **about $95-100** |
| Same VM as Spot (after the UAT), STOP on preemption | about $40 VM, so **about $70** in all |
| VM stopped when nobody is testing (disks and snapshots only) | **about $30** |

The `spot-glb` load balancer is billed whether or not a VM is behind it, so it is not a new cost.
The cheaper `n2d-standard-2` (8 GB) is about $49 after the sustained-use discount, but 8 GB is
tight for a copy of prod running MariaDB, two Redis instances, gunicorn and the workers, and a
deploy's `bench build` on top of that. Prod's `n2d-standard-8` would be about $250.

## The operations manager's steps

Every bench command runs as `sudo -iu frappe`, never `sudo bench`. Where each block runs:

- **PowerShell** blocks: your PC, from the repo checkout. Terraform has to run there: it needs
  1.12.2 or later, and Cloud Shell's is frozen at 1.5.7.
- **bash** blocks: the test VM. The console's SSH button (Compute Engine, VM instances,
  `test-erpnext-spot-vm`, SSH) is the easy way in. It goes through IAP, because the VM has no
  public address.
- **Logs Explorer** queries: the console's Logging page. Windows' `gcloud.cmd` mangles quoted
  log filters.

Each step ends with a check. Stop at the first check that does not match, and tell Claude what
it printed.

### 0. Look before changing anything (read-only, 5 minutes)

```powershell
$A = "--account=<your Sapphire Google account>"; $P = "--project=erpnext-465317"
gcloud compute instances list $A $P --filter=name~test-erpnext
gcloud compute disks list $A $P --filter=name~test-erpnext --format="table(name,zone.basename(),sizeGb,users.basename())"
gcloud compute instance-groups unmanaged list $A $P --filter=name~test-erpnext --format="table(name,zone.basename(),size)"
gcloud compute snapshots list $A $P --filter=sourceDisk~prod-erpnext --sort-by=~creationTimestamp --limit=4 --format="table(name,sourceDisk.basename(),creationTimestamp)"
```

Logs Explorer, time range "Last 365 days":

```text
protoPayload.resourceName:"instances/test-erpnext-spot-vm"
protoPayload.methodName:("delete" OR "preempted" OR "insert" OR "stop")
```

**Check:**
- No instance named `test-erpnext-spot-vm`.
- The instance group exists in `us-central1-a`, with size 0. If it is in another zone, stop:
  `spot_vm_zone` in `test.tfvars` must name that zone instead.
- Four prod snapshots: two `prod-erpnext-boot-east4` and two `prod-erpnext-data-east4`, from the
  05:00 UTC schedule. Pick the newest **pair taken the same morning**, from a time prod was
  healthy. Note both names.
- The log shows how the VM went: a `compute.instances.preempted` from the system, then the
  delete, versus a person or Terraform deleting it. Send Claude the dates and the principal for
  the record.

### 1. Get the Terraform change

It is on `main` since v1.862.0 (PR #1537). Apply from an up-to-date `main`:

```powershell
git fetch origin
git switch --detach origin/main
```

**Don't build TEST with the `infra-test-apply` Cloud Build trigger.** It runs a plain
`terraform apply -var-file=test.tfvars`. It cannot pass prod's snapshot names (step 2), so it
would reattach whatever test disks exist (the old July copy), or fail looking up a snapshot,
instead of building from prod's snapshots. Run steps 2 and 3 on your PC.

### 2. Delete the old test disks, then plan

If step 0 listed `test-erpnext-spot-vm-boot-restored` and `test-erpnext-spot-vm-data-restored`,
delete them first. Their `users` column must be empty: no instance uses them. They hold the old July
test copy, including the database whose passwords are in the repo's public history. Nothing needs
it.

```powershell
gcloud compute disks delete test-erpnext-spot-vm-boot-restored test-erpnext-spot-vm-data-restored --zone=us-central1-a $A $P
```

If step 0 showed no `*-restored` disks, they are already gone: skip the delete.

**Why delete first, not `-replace`.** In the operations manager's real plan on 2026-12-01, `-replace` on the two disks
came out as `+/- create replacement and then destroy`. The compute-vm module declares
`create_before_destroy` (`modules/compute-vm/template.tf`), and Terraform carries that to the
resources it depends on. But the replacement has the same name as the old disk
(`…-boot-restored`, `…-data-restored`), so GCE refuses to create it ("already exists"), and the
apply stops partway, after creating the firewall rule. A replace also strands the disks' snapshot
schedule: GCE drops the policy attachment along with the old disk, while Terraform's state still
lists it, so the new disks get no daily snapshots until a later plan notices. Deleting first
avoids both: the plan's refresh sees the disks and their attachments gone, and creates them fresh.

```powershell
gcloud auth application-default login
cd infra
terraform init "-backend-config=backend-test.hcl" -reconfigure
$BOOT = "<newest prod-erpnext-boot-east4 snapshot>"; $DATA = "<the data snapshot from the same morning>"
terraform plan "-var-file=test.tfvars" "-var=spot_vm_boot_snapshot=$BOOT" "-var=spot_vm_data_snapshot=$DATA" "-out=test.plan"
```

**Check, in the plan:**
- The summary reads `Plan: 6 to add, 1 to change, 0 to destroy.`
- **Added:**
  - `google_compute_firewall.test_vm_egress_lockdown[0]`;
  - the two `*-restored` disks, with `snapshot` naming prod's snapshots;
  - the instance: `e2-highmem-2`, `provisioning_model = "STANDARD"`, tags including
    `test-erpnext-spot-vm-isolated`, metadata including `bench-hold = "true"`;
  - the two snapshot-policy attachments.
- **Changed:** the instance group, in place (its member list).
- **Nothing to destroy or replace.** This is the test state, so nothing in it is prod's.
- If the disks are not in the "add" list, the old ones still exist: go back and delete them.
- If the numbers differ for any other reason, send Claude the plan summary before applying.

### 3. Apply

```powershell
terraform apply test.plan
gcloud compute instances describe test-erpnext-spot-vm --zone=us-central1-a $A $P --format="value(status,machineType.basename(),scheduling.provisioningModel,tags.items)"
gcloud compute firewall-rules describe test-erpnext-spot-vm-egress-lockdown $A $P --format="value(direction,priority,denied,targetTags,disabled)"
```

**Check:**
- The instance reads `RUNNING  e2-highmem-2  STANDARD`, with `test-erpnext-spot-vm-isolated` among
  its tags.
- The rule reads `EGRESS  100  [{'IPProtocol': 'all'}]  ['test-erpnext-spot-vm-isolated']  False`.

**To stop at any point from here on:** `gcloud compute instances stop test-erpnext-spot-vm
--zone=us-central1-a`. Never `infra-test-destroy`: it deletes the disks.

### 4. On the VM: the hold, the lockdown, the database

Open an SSH session (the console's SSH button, or
`gcloud compute ssh test-erpnext-spot-vm --zone=us-central1-a --tunnel-through-iap` from your PC).

```bash
hostname
sudo tail -n 15 /var/log/startup-script.log
systemctl is-active mariadb frappe-bench
systemctl is-enabled frappe-bench
sudo pgrep -lf '[h]oncho|[f]rappe serve|[b]ench serve|[g]unicorn|[b]ench schedule|[b]ench worker|[r]edis-server' || echo "nothing of the bench is running"
curl -sS -m 5 -o /dev/null https://www.google.com; echo "curl exit $?"
sudo journalctl -u mariadb -b --no-pager | grep -iE "crash recovery|\[ERROR\]" | tail -5
ls /home/frappe/frappe-bench/sites/
sudo -iu frappe bash -c 'cd ~/frappe-bench && bench version'
systemctl cat frappe-bench | grep -E 'ExecStart|production process units'
for u in root frappe deploy; do echo "== crontab: $u"; sudo crontab -u "$u" -l 2>&1; done
systemctl list-timers --all --no-pager
```

**Check:**
- `hostname` prints `test-erpnext-spot-vm`.
- The startup log says `bench-hold=true: stopping the bench and keeping it from starting at boot`.
  The startup script runs a minute or so after boot, so wait and look again if it doesn't yet.
- `active inactive`, then `disabled`, then `nothing of the bench is running`.
- `curl exit 28` (timed out). That is the lockdown working.
- MariaDB may log a crash recovery, because the snapshot was taken from a running database. No
  `[ERROR]` lines should follow it.
- The sites list shows `erp.sapphirefountains.com`: **the copy keeps prod's site name.**
- `bench version` lists prod's versions.
- The `systemctl cat` line shows whether the copy runs prod's old `honcho start` unit (the
  development server) or the production units. Prod still ran honcho on 2026-12-01, so expect
  `honcho`.
- **The crontabs and timers came over with prod's boot disk.** Expect `no crontab for ...` for all
  three, and only the operating system's timers (apt, logrotate, man-db, e2scrub, fstrim and the
  like). A job that runs `bench`, a backup, `rsync`, `gsutil` or `rclone` would run prod's chores
  from TEST. Remove that user's crontab with `sudo crontab -u <user> -r` after pasting it into
  the Task, and send Claude anything you don't recognize.

### 5. Move TEST to the production web tier (gunicorn)

The development server segfaulted in pyarrow on prod on 2026-12-01, and each crash restarted the
whole bench. TEST runs the production units instead (`infra/docs/production-web-tier.md`), with
the same pyarrow setting, `ARROW_DEFAULT_MEMORY_POOL=system`. The bench is already stopped (the
hold), so this is that runbook's steps 3, 6 and 7, minus the downtime. Skip the install if step 4's
last line already showed `production process units`, but still add the drop-ins below.

```bash
sudo -iu frappe bash -c 'cd ~/frappe-bench && bench set-config -g gunicorn_workers 5 -p'
sudo bash /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_bench_units.sh --check
```

**Check:** every line reads `ok`, and the `gunicorn:` line shows 5 workers.
- **A `BLOCKER` naming only `ARROW_DEFAULT_MEMORY_POOL`** is prod's honcho-era fix, in `.env`, a
  Procfile line or a drop-in on `frappe-bench.service`. The drop-ins below carry it to the units
  instead. Remove it from the place the line names, then run `--check` again.
- **Any other `BLOCKER` or `WARNING`:** send Claude the output, and stop here.

```bash
sudo bash /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_bench_units.sh
for u in frappe-bench-frappe-web frappe-bench-frappe-schedule frappe-bench-frappe-short-worker@ frappe-bench-frappe-long-worker@; do
  sudo mkdir -p "/etc/systemd/system/$u.service.d"
  printf '[Service]\nEnvironment=ARROW_DEFAULT_MEMORY_POOL=system\n' | sudo tee "/etc/systemd/system/$u.service.d/arrow-memory-pool.conf" >/dev/null
done
sudo systemctl daemon-reload
systemctl show frappe-bench-frappe-web -p Environment
sudo systemctl start frappe-bench-redis-cache frappe-bench-redis-queue
systemctl is-active frappe-bench-redis-cache frappe-bench-redis-queue frappe-bench-frappe-web frappe-bench-frappe-schedule
```

**Check:**
- The install ends with `next: sudo systemctl start frappe-bench`. **Don't start it yet.**
- `Environment=` lists `ARROW_DEFAULT_MEMORY_POOL=system` beside `PATH`.
- `active active inactive inactive`: only the two Redis instances run.

These drop-ins sit beside the units, so the startup script's refresh of the units on every boot
leaves them alone. Since v1.868.0 every unit in `infra/configs/systemd/` carries the same setting
itself, so on a VM installed from that release or later the drop-ins only repeat it: harmless, and
not needed.

Then empty both Redis instances. The queue may hold prod's jobs from the moment of the snapshot:

```bash
redis-cli -p 11000 FLUSHALL && redis-cli -p 13000 FLUSHALL
```

### 6. Isolate

Put `infra/isolate_test_copy.py` from your checkout of `main` in your home directory on
the VM. The VM cannot download it, because of the lockdown. Either use the SSH window's
**Upload file** button (it lands in your home directory), or run this from your PC at the repo
root:

```powershell
gcloud compute scp infra/isolate_test_copy.py test-erpnext-spot-vm:~/ --zone=us-central1-a --tunnel-through-iap $A $P
```

On the VM:

On prod and every copy of it, `~/frappe-bench/sites` is a symlink to `/data/frappe-sites` on the
data disk. So `..` from inside it is `/data`, not the bench, and `../env/bin/python` does not
exist ("No such file or directory", seen on the first rebuild). Call the bench's Python by its
full path, as below. The `cd` into `sites` is still needed: the script opens the site from the
current directory.

```bash
sudo install -o frappe -g frappe -m 0644 ~/isolate_test_copy.py /home/frappe/isolate_test_copy.py
sudo -iu frappe bash -c 'cd ~/frappe-bench/sites && ARROW_DEFAULT_MEMORY_POOL=system ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com'
sudo -iu frappe bash -c 'cd ~/frappe-bench/sites && ARROW_DEFAULT_MEMORY_POOL=system ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com --apply --allow-users <the UAT ids on TASK-2026-03320> | tee ~/isolation-$(date +%F).txt'
```

`--allow-users` takes the UAT people's user ids, comma-separated with no spaces. They are listed
on TASK-2026-03320, not here, because this repository is public. It disables every other user on
the copy (Administrator stays), and every later `--check` holds TEST to that list.

**Check:**
- The first run (read-only) ends with many `FAIL` lines. That is the copy as prod left it.
- The second run ends `N OK, 0 FAIL`, exit 0. It has:
  - set `maintenance_mode`, `pause_scheduler`, `mute_emails` and `host_name`;
  - switched off the scheduler and every integration;
  - turned off every Email Account and Webhook;
  - emptied the Email Queue's unsent rows and the OAuth Token Cache;
  - deleted prod's sessions, OAuth bearer tokens and authorization codes, and every user's API key;
  - deleted **every** encrypted secret, then replaced `encryption_key`. The line `Encrypted
    secrets and prod's encryption_key` reads `key replaced <time>`;
  - disabled every user but the allow-list, and Administrator;
  - turned password sign-in back on (`System Settings.disable_user_pass_login = 0`). Staff sign in
    to prod with Google only, and Google sign-in has no client secret on the copy;
  - deleted the two-factor seeds copied from prod (`Two-factor seeds copied from prod`). They were
    encrypted with prod's key, which the copy no longer has, so frappe could not have read them;
  - cleared frappe's cache, so none of this waits for a restart.
- **Sign-in on TEST is a TEST password plus an authenticator code.** Steps 7b and 7c set both up for
  each UAT person. Two-factor sign-in stays on: beta is public until the
  [IAP gate](#close-beta-to-the-internet-iap-on-spot-glb) is applied.
- Public forms protected by Turnstile (the fountain-move intake, contract e-signing) and the rental
  calendar feed need test keys entered on TEST before they work there.
- A `FIELD MISSING` or `ERROR` line means the copy differs from what the script expects. Send
  Claude the output, and don't start the bench.

The script refuses (exit 2) on any machine but `test-erpnext-spot-vm`. It never calls QuickBooks'
Disconnect, which would revoke **prod's** grant at Intuit.

**Who can reach TEST.** Beta is on the internet behind its load balancer, and the copy holds all of
prod's data. Left alone, every prod user could sign in to it. The operations manager decided on
2026-12-01 to do both of these:
- **Now:** the allow-list above, so only the UAT people can sign in.
- **Next:** IAP (Google sign-in) on beta's backend, so the sign-in page itself is not public. That
  is a shared-state change the operations manager applies: [Close beta to the internet](#close-beta-to-the-internet-iap-on-spot-glb)
  below.

### 7. Start the bench on gunicorn, open the site

```bash
sudo systemctl start frappe-bench
sleep 15
systemctl list-units 'frappe-bench*' --no-pager
sudo ss -ltnp | grep -E ':(8000|9000|11000|13000)\b'
sudo pgrep -lf '[f]rappe serve|[b]ench serve|[h]oncho' || echo "no development server: good"
sudo -iu frappe bash -c 'cd ~/frappe-bench && bench --site erp.sapphirefountains.com set-config maintenance_mode 0'
curl -s -H "Host: beta.erp.sapphirefountains.com" http://127.0.0.1/api/method/ping; echo
sudo -iu frappe bash -c 'cd ~/frappe-bench/sites && ARROW_DEFAULT_MEMORY_POOL=system ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com'
sudo journalctl -u 'frappe-bench-*' --since '-10 min' -p warning --no-pager | tail -n 40
```

**Check:**
- Every unit is `active running`, except `frappe-bench.service`, which is `active exited`.
- Port 8000 belongs to gunicorn, 9000 to node, and 11000 and 13000 to redis-server.
- `no development server: good`.
- The ping prints `{"message":"pong"}`. A "not found" page instead means nginx or Frappe did not
  map the beta host name to the site. Send Claude the output; don't guess at nginx.
- The check still ends `0 FAIL`, and its header reads `maintenance_mode = 0`.
- The journal is quiet, apart from startup noise.

Then point realtime's session check at the VM itself. Frappe's realtime server checks every new
socket by calling the site, and with `webserver_host` unset it calls the address the browser used,
`https://beta.erp.sapphirefountains.com` (frappe v16.61.0, `realtime/utils.js` `get_url`). That
call leaves the VM, the lockdown blocks it, and no socket is ever authorized. Prod keeps the key
unset on purpose (`production-web-tier.md`, Step 0): the development server's debugger trusts a
request whose Host is `127.0.0.1`, and with the key set, this check would send exactly that
straight to port 8000, past nginx's guard. TEST now runs gunicorn, which has no debugger and
listens only on `127.0.0.1:8000` (`configs/gunicorn.conf.py`). The block below refuses to run
anywhere else, or while a development server runs:

```bash
(
  set -e
  [ "$(hostname)" = test-erpnext-spot-vm ] || { echo "STOP: this is not the test VM"; exit 1; }
  if sudo pgrep -lf '[b]ench serve|[f]rappe serve|[h]oncho'; then echo "STOP: a development server is running"; exit 1; fi
  sudo ss -ltnp | grep ':8000\b' || { echo "STOP: nothing listens on port 8000"; exit 1; }
  sudo -iu frappe bash -c 'cd ~/frappe-bench && bench set-config -g webserver_host 127.0.0.1 && bench set-config -g webserver_port 8000 -p'
  sudo systemctl restart frappe-bench-node-socketio
  sudo -iu frappe python3 -c 'import json; c = json.load(open("frappe-bench/sites/common_site_config.json")); print(c.get("webserver_host"), c.get("webserver_port"))'
)
```

**Check:** no `STOP` line; the `ss` line shows gunicorn on `127.0.0.1:8000`; the last line prints
`127.0.0.1 8000`. **Never run this on prod while prod runs the development server.**

From your PC:

```powershell
gcloud compute backend-services get-health spot-glb-spot-vm-backend --global $A $P
curl.exe -s https://beta.erp.sapphirefountains.com/api/method/ping
curl.exe -sI https://beta.erp.sapphirefountains.com/assets/frappe/images/frappe-framework-logo.svg
```

**Check:**
- The backend shows `HEALTHY` (give it about a minute).
- The ping prints `{"message":"pong"}`.
- The headers include `cache-control: max-age=31536000`, which means nginx still serves `/assets`.
- Once [the gate](#close-beta-to-the-internet-iap-on-spot-glb) is on, the two `curl.exe` lines get
  Google's sign-in redirect instead, because they carry no Google session. That is the gate
  working; the health check is unaffected.

Don't sign in yet: nobody has a TEST password or an authenticator set up until steps 7b and 7c.
Background jobs stay quiet on purpose: the scheduler is paused for good on a copy.

**While `test_vm_isolation` is on, every boot holds the bench again**: a reboot, a stop and start,
or a maintenance event leaves TEST answering 503. Release it each time with
`sudo systemctl start frappe-bench` (it stays disabled at boot until step 9 lifts the isolation).

**TEST's client addresses come from prod's hand-written nginx realip file until you install the
repo's.** On the first boot (2026-12-01) the startup script's install of
`infra/configs/nginx-realip.conf` failed `nginx -t`, because prod's server block writes a probe log
in a format only prod's own copy defines. The script put prod's copy back, and that copy probably
does not list TEST's load-balancer address. [nginx-realip.md](nginx-realip.md) has the steps: TEST
first, then prod.

### 7b. Give each UAT person a TEST password

Prod's users sign in with Google only, so their prod passwords are of no use here; each person gets
a password that exists only on TEST. On the VM, once per user id on the allow-list (the ids are on
TASK-2026-03320):

```bash
sudo -iu frappe bash -c 'cd ~/frappe-bench && bench --site erp.sapphirefountains.com set-password <user id>'
```

`set-password` asks for the password at a prompt. **Never put it on the command line**, where it
would land in the shell history, and never paste it into a chat or a Task. Hand it to the person
yourself, or through the password manager.

**Check:** the command ends without an error for each user.

### 7c. Set up each person's authenticator app

Two-factor sign-in uses an authenticator app (`two_factor_method = OTP App`). On a person's first
sign-in, frappe emails them the set-up QR code, and the copy cannot send email. So the isolation
script shows it in the terminal instead, once per user, while that person is with you:

```bash
sudo -iu frappe bash -c 'cd ~/frappe-bench/sites && ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com --otp-enroll <user id>'
```

- It refuses before step 6's `--apply`, and for anyone not on the allow-list.
- It gives the person a **new, TEST-only** seed. It never shows one copied from prod, and those are
  gone after `--apply` anyway. Your own authenticator entry from prod won't work on TEST either:
  enroll yourself too.
- The person scans the QR code in Google Authenticator or Microsoft Authenticator (the key below
  the code is for typing in by hand if the scan fails). **Never screenshot it, paste it, or send
  it.** Run `clear` once they have scanned it.

**Check:** each person signs in at https://beta.erp.sapphirefountains.com with their TEST password,
then the 6-digit code from the app. The Desk should load with its styles, and in DevTools
`frappe.realtime.socket.connected` should print `true`.

### 8. Record it

Post the final `--check` output on TASK-2026-00915 (WI-022), or tell Claude "TEST is up" and paste
it. Claude then:
- checks every section 2 line of the cutover runbook;
- confirms prod's next hourly QuickBooks sync row is `Completed`, which shows prod's grant was not
  touched;
- notes that beta passed production-web-tier.md's step 9 checks, which is the go-ahead for prod's
  own cutover.

### 9. Lift the lockdown, when TEST should take deploys again

While `test_vm_isolation` is on, the UAT works (all inbound traffic does). But deploys to TEST
fail at their first step (`git fetch`), and so would the automatic-update work's test stage.

**Lift it only after a fresh `--check` ends `0 FAIL`**, and in particular reads `0` on the lines for
prod's sessions, OAuth bearer tokens, OAuth authorization codes and API keys, and `key replaced` on
`Encrypted secrets and prod's encryption_key`. Those lines count only what came over from prod
(sessions, tokens and secrets TEST makes for itself afterwards don't count), so a check run during
the UAT is as meaningful as the first one. Once the lockdown is gone, a prod credential left on the
copy would work against prod.

**Replace the GitHub deploy key too.** The copy carries prod's `frappe` home, so it holds prod's
read-only deploy key for this repository. Give TEST its own before lifting the lockdown, as in
[`private-repo.md`](private-repo.md), "TEST rebuilt from prod's snapshots". Once the repository is
private, TEST cannot fetch at all without one.

Then look at what the copy tried to reach. Logs Explorer, last 24 hours, with
`jsonPayload.connection.dest_ip` and `jsonPayload.connection.dest_port` added as summary fields:

```text
jsonPayload.rule_details.reference:"test-erpnext-spot-vm-egress-lockdown"
```

**Check:** after step 7, the attempts should be only the OS and Google's agents (Debian mirrors,
Google APIs on 443). Nothing should repeat on the hour the way a sync would.

```powershell
terraform plan "-var-file=test.tfvars" "-var=test_vm_isolation=false" "-out=lift.plan"
terraform apply lift.plan
```

**Check:** the plan only destroys the firewall rule and updates the instance in place (the
`bench-hold` metadata and the isolation tag go). From the next boot on, the startup script enables
and starts the bench again. Then tell Claude: a one-line PR sets
`test_vm_isolation = false` in `test.tfvars`, so a later `infra-test-apply` does not put the
lockdown back.

## Close beta to the internet: IAP on spot-glb

The allow-list in rebuild step 6 decides who can sign in to Frappe. This decides who can reach
Frappe at all. With `spot_lb_iap_enabled`, Identity-Aware Proxy sits on `spot-glb-spot-vm-backend`:
every request to beta, the sign-in page, `/api`, `/files` and the public forms included, first needs
a Google sign-in by someone on `spot_lb_iap_members`. Everyone else gets Google's "You don't have
access" page and never reaches the VM. The allowed people then sign in to Frappe with their password
as before.

It is a **shared-state** change, and production's `production-glb` is not part of it:
`load_balancer.tf` attaches IAP to the spot load balancer's backend by name, and a variable check
refuses the configuration if the two load balancer names are ever the same. The members and any
OAuth client live in `shared.tfvars` (and `SECRET_TFVARS`), not in this public repository. Cost:
nothing; IAP for Google accounts is free.

Why IAP and not a Cloud Armor allowlist of office addresses: the UAT people are a handful of named
people (rebuild step 6's allow-list), not one network. The outside accountant works from another
firm, and anyone may work from home or a phone, so an address list would need every place each of
them works, and every change would be a Terraform apply. An allowlist also opens the whole site to
everyone on an allowed network. IAP keys on the person, wherever they are.

### What it changes, and what it doesn't

- **Frappe's sign-in:** unchanged, one step later. Google sign-in to Frappe is off on the copy
  (rebuild step 6), so it is the password.
- **Realtime (socket.io):** the browser's WebSocket upgrade carries IAP's cookie like any other
  request, and IAP checks it once per connection. But Frappe's realtime server checks each new
  socket by calling the site, and with `webserver_host` unset it calls the address the browser
  used, `https://beta.erp.sapphirefountains.com`. That call leaves the VM, which the egress
  lockdown blocks, and after the lockdown it would come back through the load balancer with no
  Google session, which IAP refuses. Rebuild step 7 points it at the VM itself, and gate step 1
  below checks that it still does.
- **Health checks:** unaffected. The probes go from Google's checkers (`35.191.0.0/16`,
  `130.211.0.0/22`) straight to the VM; they never pass through IAP.
- **Deploys and SSH:** unaffected. They use IAP's TCP tunnel to port 22
  (`roles/iap.tunnelResourceAccessor`), a different IAP feature from this one. The automatic
  updates' checks run `curl` against `127.0.0.1` on the VM.
- **Anything without a browser** (an API key, a webhook, an outside uptime check) is turned away
  too. Nothing uses beta that way today.
- **PDFs:** Frappe inlines private images, but the PDF renderer fetches public ones (a public
  letterhead image, for example) from the site's own address, so they come out blank. The egress
  lockdown already does the same.
- **A save can fail without a message.** IAP refreshes its session from time to time (and at once
  after a Google sign-out), and a Desk call that lands then gets a `401` from IAP instead of
  reaching Frappe. Frappe shows its "session expired" dialog only for its own `401`
  (frappe v16.61.0, `request.js` `handle_session_expiry`), so the call just fails. **Tell the UAT
  testers: if a save or an action does nothing and shows no message, reload the page** (it signs
  them in again without asking, while their Google session lasts) **and do it again.**

### The operations manager's steps

Same rules as above: PowerShell on your PC from the repo checkout, bash on the test VM.

#### 0. Who, and which OAuth client (read-only)

```powershell
$A = "--account=<your Sapphire Google account>"; $P = "--project=erpnext-465317"
gcloud projects describe erpnext-465317 $A --format="value(parent.type,parent.id)"
gcloud compute instances describe test-erpnext-spot-vm --zone=us-central1-a $A $P --format="value(networkInterfaces[0].network.basename(),tags.items)"
gcloud compute firewall-rules list $A $P --filter="direction=INGRESS AND disabled=false" --format="table(name,network.basename(),priority,sourceRanges.list(),allowed[].map().firewall_rule().list(),targetTags.list())"
```

- **Who:** the same people as `--allow-users` on TASK-2026-03320, each as the Google account they
  will sign in with, and yourself. A Google Group works too (`group:...`), and lets you add or
  remove people in the Google Admin console without an apply.
- **Which client:**
  - The line reads `organization ...` **and** everyone signs in with a sapphirefountains.com
    account: use the **Google-managed client**. Skip step 2, and leave the two client lines out of
    `shared.tfvars`.
  - No organization, or anyone signs in with an outside Google account (the outside accountant
    may): use a **custom client**, step 2. The managed client admits only the organization's own
    accounts.
- **The one path IAP does not cover:** look in the firewall list for a rule on TEST's network
  (the first value of the `describe` line) whose source is an internal range, `10.128.0.0/9` being
  `default-allow-internal`, that allows `all` or `tcp:80` and has no target tags or one of TEST's
  tags. With one, any other VM on that network, prod included, can reach TEST's nginx on its
  internal address without IAP (and socketio on 9000, which still wants a Frappe session). TEST has
  no external address and the load balancer is its only public way in, so the gate still closes
  beta to the internet; this is a smaller, internal gap. Don't delete the rule: other things on the
  network may rely on it. Tell Claude what the list shows. The fix is a test-state deny rule for
  TEST's web ports from the internal ranges, at a priority below 1000, which leaves the load
  balancer, the health checks and IAP SSH (all from Google's ranges) alone.

#### 1. On the VM: realtime calls the VM itself (read-only)

Rebuild step 7 sets `webserver_host` to `127.0.0.1`, guarded so it runs only on the test VM on
gunicorn. Without it no socket is ever authorized, and IAP would refuse the call too. Check it is
still there:

```bash
sudo -iu frappe python3 -c 'import json; c = json.load(open("frappe-bench/sites/common_site_config.json")); print(c.get("webserver_host"), c.get("webserver_port"))'
```

**Check:** it prints `127.0.0.1 8000`. If not, run rebuild step 7's guarded block, never a bare
`set-config`: prod keeps the key unset because of its development server.

#### 2. A custom OAuth client (only if step 0 said so)

In the console for project `erpnext-465317`: **Google Auth Platform**, then **Clients**.

1. If it asks for **Branding** first, there is none yet: app name `Sapphire TEST`, your address as
   the support contact, and **Audience** Internal if everyone is in the organization, External
   otherwise. If Branding already exists, **don't change its Audience**. Other Google sign-ins in
   this project may use it, and an External audience still in Testing admits only its listed test
   users, to every client in the project. If it reads Internal and someone needs an outside
   account, stop and tell Claude: the choice is then a sapphirefountains.com account for that
   person, or a change that affects every client in the project.
2. **Create client**, type **Web application**, name `beta IAP`, no origins. Create. Copy the
   **client id** and the **client secret** now; the console may not show the secret again.
3. Open the new client, add the authorized redirect URI
   `https://iap.googleapis.com/v1/oauth/clientIds/<the client id>:handleRedirect`, and save.

Terraform cannot create this client: Google shut down the API behind `google_iap_client` in
2026.

#### 3. `shared.tfvars`

Add, with your values (the template has the same block):

```hcl
spot_lb_iap_enabled = true
spot_lb_iap_members = ["user:<your account>", "user:<each UAT person's account>"]
# Custom client only:
spot_lb_iap_oauth2_client_id     = "<client id>"
spot_lb_iap_oauth2_client_secret = "<client secret>"
```

#### 4. Plan

**Apply only from an up-to-date `main`, after PR #1540 has merged** (v1.865.0), the way rebuild
step 1 does. Never from a branch: the shared state also holds what other merged PRs added, and a
plan from a branch that lacks one of them plans those resources away (from a branch without
PR #1531: the automatic updates' Pub/Sub topic, trigger, scheduler and alert). `shared.tfvars`
is gitignored, so it stays in `infra/` across the switch.

```powershell
git fetch origin
git switch --detach origin/main
gcloud auth application-default login
cd infra
terraform init "-backend-config=backend-shared.hcl" -reconfigure
terraform plan "-var-file=shared.tfvars" "-out=gate.plan"
```

**Check, in the plan:**
- `module.load_balancer["spot-glb"].google_compute_backend_service.default["spot-vm-backend"]`
  **updated in place**, gaining only an `iap` block with `enabled = true`. With a custom client it
  shows the client id, and the secret as `(sensitive value)`.
- `google_iap_web_backend_service_iam_member.spot_lb_iap_accessor[...]` **created**, one per member,
  each with `role = "roles/iap.httpsResourceAccessor"`.
- The summary reads `<members> to add, 1 to change, 0 to destroy`.
- **Nothing under `module.load_balancer["production-glb"]`**, and no forwarding rule, certificate,
  URL map, health check or firewall. Any other line is drift from before this change, and apply
  would carry it out too. Stop and send Claude the plan; it can be narrowed to these resources.

A plan that stops on a variable check names the problem: no members, a client id without its
secret, or the two load balancer names being the same.

#### 5. Apply

```powershell
terraform apply gate.plan
gcloud compute backend-services describe spot-glb-spot-vm-backend --global $A $P --format="yaml(iap.enabled,timeoutSec,securityPolicy)"
gcloud compute backend-services get-health spot-glb-spot-vm-backend --global $A $P
gcloud iap web get-iam-policy --resource-type=backend-services --service=spot-glb-spot-vm-backend $A $P
curl.exe -sI -H "Accept: text/html" https://beta.erp.sapphirefountains.com/login
terraform plan "-var-file=shared.tfvars"
```

**Check:**
- `iap: enabled: true` and `timeoutSec: 3600`.
- The backend is still `HEALTHY`. If it is not, the cause is on the VM, not the gate.
- The policy lists `roles/iap.httpsResourceAccessor` with exactly your members.
- `curl` gets a `302` whose `location` is `https://accounts.google.com/...` (or a `401`): the
  sign-in page is no longer public. A `200` means IAP is not on yet; give it a minute.
- The second plan says `No changes`. If it shows the `iap` block again, tell Claude: the API
  answered with a value Terraform does not hold, and the next applies would keep rewriting it.

#### 6. Sign in through it

In a private browser window, open `https://beta.erp.sapphirefountains.com`:
- Google asks for an account. Pick one on the list. Frappe's sign-in page follows; sign in with
  the TEST password and the authenticator code (rebuild steps 7b and 7c). The Desk loads with its
  styles.
- In DevTools, `frappe.realtime.socket.connected` prints `true`.
- In another private window, a Google account that is **not** on the list gets Google's "You don't
  have access" page, not Frappe's.

New members can take a few minutes to get through.

#### 7. Keep the next shared apply from undoing it

The `infra-shared-apply` trigger writes `SECRET_TFVARS` out as its whole `shared.tfvars`, so the new
version replaces everything in it. Compare first:

```powershell
Compare-Object (gcloud secrets versions access latest --secret=SECRET_TFVARS $A $P) (Get-Content shared.tfvars)
```

**Check:** only the `spot_lb_iap_` lines, all marked `=>` (in your file, not yet in the secret). A
`<=` line is something the secret holds that your file doesn't: stop and bring it into your file
first. The output prints values, the client secret included; don't paste it anywhere. Then:

```powershell
gcloud secrets versions add SECRET_TFVARS --data-file=shared.tfvars $A $P
gcloud builds triggers describe infra-shared-apply --region=us-east1 $A $P --format="value(serviceAccount)"
```

Without the new version, that trigger would plan IAP off again. What happens then depends on the
account it runs as, which the last line prints:
- `sa-terraform-provisioner`: `iam.tf` grants it no IAP role, so its plan stops with a `403` on the
  IAP members before changing anything.
- The Compute Engine default account (`...-compute@developer.gserviceaccount.com`, which
  `cloud_build.tf` falls back to when `provision_iam` is false, and which often holds Editor): it
  may get as far as turning IAP **off** before it fails, and beta is public again.

So don't run that trigger until `main` has the gate and `SECRET_TFVARS` holds the new version.
Keep applying the shared state from your PC, as now, or grant the provisioner account
`roles/iap.admin` if you want the trigger back.

Then post on TASK-2026-03348 that it is on, with gate step 5's output.

### Later

- **Add or remove someone:** edit `spot_lb_iap_members`, plan (only the `spot_lb_iap_accessor`
  lines change), apply, then gate step 7. With a Google Group, change the group instead.
- **Turn it off:** `spot_lb_iap_enabled = false`. The plan removes the `iap` block and destroys the
  members. In an emergency, without Terraform:
  `gcloud compute backend-services update spot-glb-spot-vm-backend --global --iap=disabled $A $P`,
  then set the variable to false so the next apply agrees.
- **A custom client** stays in the console after it is turned off. Delete it there when beta no
  longer needs it.
- **Later hardening, not needed for the UAT:** nothing on TEST checks IAP's signed header
  (`x-goog-iap-jwt-assertion`). Checking it in nginx or Frappe would refuse any request that did
  not come through IAP, the internal path in gate step 0 included.

## Afterwards

- **After the UAT** (late January): set `spot_vm_provisioning_model = "SPOT"` in `test.tfvars`
  (keep `STOP`) and apply. That saves about $26 a month. To pay only for disks, stop the VM when
  nobody is testing: `gcloud compute instances stop test-erpnext-spot-vm --zone=us-central1-a`.
- **Refreshing TEST from prod again** (for example before a later rehearsal): set
  `test_vm_isolation = true`. GCE will not delete a disk an instance is using, so first delete the
  VM but keep its disks:
  `gcloud compute instances delete test-erpnext-spot-vm --zone=us-central1-a --keep-disks=all`.
  Then repeat steps 0-8 with newer snapshots: step 2 deletes the disks, and the plan creates the
  instance again too. Redo step 7's `webserver_host` block too: prod's settings come back with the
  snapshots. The data on TEST is replaced; anything people entered on TEST is lost.
- **Delete TEST's snapshots after the UAT.** The test disks' daily snapshots are copies of prod's
  data, personal data included, and they outlive the VM. Once the UAT and the January tie-out are
  done, set `enable_spot_vm_snapshot_schedule = false` in `test.tfvars` and apply, then delete
  what is left:
  `gcloud compute snapshots list --filter=sourceDisk~test-erpnext` and
  `gcloud compute snapshots delete <names>`. Keep the disks or delete them too, as you decide then.
- **New integrations:** a new settings Single with a Password field fails
  `tests/test_isolate_test_copy.py` until it is added to the script's `SECRET_SINGLES` (the
  blanket wipe deletes its secret either way; the list is what names it in the report). Give a new
  outbound switch a line in `SWITCHES` too.
