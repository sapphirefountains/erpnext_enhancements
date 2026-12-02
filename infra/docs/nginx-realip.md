# nginx realip file: install, check, and the probe that blocked it

[`infra/configs/nginx-realip.conf`](../configs/nginx-realip.conf) tells nginx which proxies to trust,
so that the address frappe records is the visitor's and not a Google Front End's. Without it every
IP-keyed rate limit is one bucket shared by everybody, and login records name no client. The file's
header explains the chain (GCLB → nginx → bench) and why all three kinds of address must be trusted.

## How it reaches a VM

- **On every boot.** [`startup_script.sh`](../configs/startup_script.sh) copies it from the app
  checkout to `/etc/nginx/conf.d/00-realip.conf` and runs `nginx -t`. If the test fails, it puts the
  previous copy back and prints `WARNING: /etc/nginx/conf.d/00-realip.conf failed nginx -t; restoring
  the previous copy` in `/var/log/startup-script.log`. The log is rewritten on every boot.
- **By hand, at any time, without a reboot.** This is step 2 below.
- The file comes from the app checkout, which every deploy updates. The startup script itself is VM
  metadata and changes only at a Terraform apply.

A rollback keeps nginx running on the old copy, so nothing looks wrong from outside. That is why
there is a check.

## How you know it is live

- **`client_ip.check_realip_install`**, daily since v1.872.0. It compares the VM's copy with the
  repo's file and writes an Error Log row titled **nginx realip file on this VM is not the repo's**.
  The row lists:
  - addresses trusted on one side only;
  - lines found on one side only;
  - nginx's own complaint from the last boot, if that boot rolled the install back.

  Comments and order don't count. It skips a machine where the startup script never ran.
  A change to the repo's file is reported the day after it is deployed, until it is installed. That
  is on purpose: until then, nginx is not running the reviewed file.
- **`client_ip.check_client_ip_derivation`**, daily since v1.500.0. It writes **Client IP derivation
  regressed** when recent logins were recorded from a Google address.
- **On demand**, on the VM:

  ```bash
  sudo -iu frappe bash -c 'cd ~/frappe-bench && bench --site erp.sapphirefountains.com execute erpnext_enhancements.utils.client_ip.check_realip_install'
  ```

  `"status": "ok"` means the copy matches. Anything else comes with the differences.

## What happened on 2026-12-01

TEST was rebuilt as a copy of prod's disk snapshots (PRs #1537, #1542, #1544, #1545). On its first
boot the install failed `nginx -t` and was rolled back:

- **What prod's server block depends on.** Prod's `/etc/nginx/conf.d/frappe.conf` writes an access log,
  `/var/log/nginx/xff-probe.log`, in a `log_format xffprobe`. That probe was added during the
  2026-08-03 client-IP fix to record the raw forwarded chain.
- **Where the format lives.** Only prod's hand-written `00-realip.conf` defines that format. The
  repo's file is the only file the install replaces, and the install then failed. So the format
  must have been in the hand-written copy, but nobody has read that copy yet. Step 0 shows it.
- **Every boot.** With the repo's file in place, nginx stops at "unknown log format", the startup
  script puts the hand-written copy back, and this repeats on every boot. Prod will do the same on
  its next reboot.

What that means today:

- **Prod: nothing visible.** It runs on its hand-written copy, which trusts prod's load balancer, so
  prod's client addresses are right. But the repo's file has never been live there.
- **TEST: probably every visitor recorded as TEST's load balancer.** The copy TEST got back is prod's.
  That copy was written before TEST's forwarding-rule address was added to the repo's file (v1.500.0),
  so it most likely does not trust TEST's load balancer. Not verified; step 0's `diff` shows it.

## The decision: retire the probe

Two fixes were possible. This one is recommended:

- **(b) Remove the probe's `access_log` line from prod's (and TEST's) server block.** Then the repo's
  file installs as it is. The reasons:
  - **The probe's job is done.** It recorded the raw chain while the fix was proved. Since v1.500.0
    `check_client_ip_derivation` watches for a regression every day, and the 2026-09-22 spoof test
    used the rate limiter's keys, not the probe.
  - **It removes the hidden dependency.** A line nobody remembers, in a server block, depended on a
    file the boot replaces. Keeping that dependency means the repo's file must always carry a log
    format for a probe that exists on one VM and its copies.
  - **It stops keeping data nobody reads.** The probe log holds every visitor's raw forwarded chain,
    including whatever a caller writes into the header.
  - **The repo's file stays realip-only**, which `tests/test_client_ip.py` pins. That file is
    included at `http` level for every server block.

- **(a) The alternative: define `log_format xffprobe` in the repo's file.** It needs no host change.
  nginx only needs the name to exist; prod's exact format matters only to keep the probe log's
  layout. To go this way, paste the output of
  `sudo nginx -T 2>/dev/null | grep -A3 'log_format xffprobe'` from prod to Claude. The format then
  goes into `nginx-realip.conf`, and `test_nothing_but_realip_directives` allows `log_format`.

## Nik's steps

Do TEST first, then prod. Run each VM's steps in one SSH session: step 1 sets a shell variable that
later commands use. Nothing here restarts the bench or nginx. `systemctl reload nginx` keeps open
connections, and each change is checked with `nginx -t` before nginx loads it.

### 0. Look (read-only)

```bash
ls -l /etc/nginx/conf.d/ /etc/nginx/sites-enabled/
sudo grep -Rn 'xffprobe' /etc/nginx/
sudo diff /etc/nginx/conf.d/00-realip.conf /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/nginx-realip.conf
sudo grep -n -B4 -A1 '00-realip' /var/log/startup-script.log
sudo ls -l /root/frappe-nginx.pre-guard
sudo grep -n 'xffprobe' /root/frappe-nginx.pre-guard
```

Expected:

- `grep -Rn` prints two kinds of line. One or more `log_format xffprobe ...` lines are in
  `conf.d/00-realip.conf`. Exactly one `access_log /var/log/nginx/xff-probe.log xffprobe;` is in the
  server block, usually `conf.d/frappe.conf`. Note that file's path.
- `diff` shows the hand-written copy's `log_format` lines. On TEST it probably also shows
  `set_real_ip_from 34.149.67.36;` on the repo's side only.
- The startup log shows the `WARNING ... failed nginx -t` line after an `unknown log format
  "xffprobe"` line. On prod the log may be older than the realip install block; that's fine.
- The last two commands show whether `nginx_webserver_guard.sh` (production-web-tier.md, Step 0)
  ever ran. "No such file" means it didn't.

**Stop and send Claude the output if:**
- `xffprobe` appears in any other file;
- more than one `access_log` uses it;
- the `access_log` line holds anything after `xffprobe` but the `;`;
- the `log_format` is not in `00-realip.conf`.

### 1. Retire the probe line

Set `F` to the server block's file from step 0 (resolved, because `sed -i` on a symlink would replace
the link with a copy), back it up, and delete the one line:

```bash
F=$(sudo readlink -f /etc/nginx/conf.d/frappe.conf)
sudo cp -p "$F" /root/frappe.conf.before-probe-removal
sudo sed -i '/^[[:space:]]*access_log[[:space:]][^;]*[[:space:]]xffprobe[[:space:]]*;[[:space:]]*$/d' "$F"
sudo diff /root/frappe.conf.before-probe-removal "$F"
sudo nginx -t && sudo systemctl reload nginx
```

- `diff` must show exactly one line removed, the `access_log ... xffprobe;` line. If it shows
  nothing, the line didn't match: send Claude step 0's output.
- `nginx -t` passes, because the hand-written copy still defines the format; nothing uses it now.
- To undo: `sudo cp -p /root/frappe.conf.before-probe-removal "$F" && sudo nginx -t && sudo systemctl reload nginx`.

**If step 0 found `xffprobe` in `/root/frappe-nginx.pre-guard`**, take the line out of that backup
too, with the same expression:

```bash
sudo sed -i '/^[[:space:]]*access_log[[:space:]][^;]*[[:space:]]xffprobe[[:space:]]*;[[:space:]]*$/d' /root/frappe-nginx.pre-guard
sudo grep -c 'xffprobe' /root/frappe-nginx.pre-guard
```

The count must be `0`. Why: `nginx_webserver_guard.sh --undo` copies that backup over the server
block. With the probe line in it and no format defined after step 2, `nginx -t` fails and the guard
leaves the restored file in place, so nginx would not start at the next boot.

### 2. Install the repo's file

```bash
sudo cp -p /etc/nginx/conf.d/00-realip.conf /root/00-realip.conf.hand-written
sudo install -m 0644 /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/nginx-realip.conf /etc/nginx/conf.d/00-realip.conf
sudo nginx -t && sudo systemctl reload nginx
```

If `nginx -t` fails, put the copy back and send Claude its output:
`sudo cp -p /root/00-realip.conf.hand-written /etc/nginx/conf.d/00-realip.conf && sudo nginx -t`.

### 3. Check

```bash
sudo grep -Rl 'xffprobe' /etc/nginx/
sudo cmp /etc/nginx/conf.d/00-realip.conf /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/nginx-realip.conf && echo same
```

- The first prints nothing, and the second prints `same`.
- Then open the site in your own browser (TEST: `beta.erp.sapphirefountains.com`) and run
  `sudo tail -n 3 /var/log/nginx/access.log`. The first field of the newest line should be your own
  public address.
  - If that file shows nothing new, `sudo nginx -T 2>/dev/null | grep access_log` names the file to
    tail.
  - A `35.191.x.x` or `130.211.x.x` address, or one you don't recognize, means something is still
    wrong. Send Claude the line. TEST's load balancer may have a new address since the rebuild, and
    the file must list it.
- Once this PR's code is on that VM, the on-demand command above prints `"status": "ok"`.

### 4. Optional: delete the probe's old logs

```bash
sudo ls -l /var/log/nginx/xff-probe.log*
sudo rm /var/log/nginx/xff-probe.log*
```

They hold raw forwarded chains: visitors' addresses and whatever callers wrote into the header.
Nothing reads them. Once nothing writes to them, logrotate stops ageing them out, so they stay until
deleted. Your call.

### 5. Afterwards

The next reboot installs the same file and logs `Installed /etc/nginx/conf.d/00-realip.conf`. Paste
steps 0 and 3's output on the Task. The two hand-made backups in `/root` can go once both VMs have
run a week on the repo's file.

## Changing the file later

1. Change `nginx-realip.conf` and `GCLB_PROXY_NETWORKS` / `LB_FRONTEND_ADDRESSES` in
   `utils/client_ip.py` together. `tests/test_client_ip.py` fails the build if they disagree.
2. After the deploy, install it on each VM with step 2, or let the next boot do it.
3. Until then, `check_realip_install` reports the difference once a day.

Anything else that has to load before a server block belongs in its own `conf.d` file, not in this
one. This file is replaced on every boot.
