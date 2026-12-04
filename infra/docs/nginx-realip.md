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
- **It compares this file only, not nginx's whole configuration.** A `set_real_ip_from` or
  `real_ip_header` inside a server block would override it for that server and pass the check. The
  next check is the backstop for what nginx actually does.
- **`client_ip.check_client_ip_derivation`**, daily since v1.500.0. It writes **Client IP derivation
  regressed** when recent logins were recorded from a Google address.
- **By hand**, on the VM. This is the same comparison, read-only, with no Error Log row. Running
  `check_realip_install` by hand would write one, and Error Log rows reach their alert recipients.

  ```bash
  sudo -iu frappe bash -c 'cd ~/frappe-bench && bench --site erp.sapphirefountains.com execute erpnext_enhancements.utils.client_ip.realip_install_status'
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
- **Every boot.** With the repo's file in place, nginx stops at "unknown log format", and the startup
  script puts the hand-written copy back. TEST will repeat that on every boot. Prod would do the same
  at every boot, and probably has since the install block reached its startup script.

What that means today:

- **Prod: nothing visible.** It runs on its hand-written copy, which trusts prod's load balancer, so
  prod's client addresses are right. But the repo's file has probably never been live there.
- **TEST: running on prod's copy.** That copy was written before TEST's forwarding-rule address was
  added to the repo's file (v1.500.0), so it probably does not list TEST's load balancer. Step 0's
  `diff` shows it.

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

## The operations manager's steps

Do TEST first, then prod. Run each VM's steps in one SSH session: the first lines set shell
variables that later commands use. Nothing here restarts the bench or nginx.
`systemctl reload nginx` keeps open connections, and each change is checked with `nginx -t` before
nginx loads it.

### 0. Look (read-only)

Set the host first: `H=beta.erp.sapphirefountains.com` on TEST, `H=erp.sapphirefountains.com` on
prod. Then:

```bash
R=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/nginx-realip.conf
ls -l /etc/nginx/conf.d/ /etc/nginx/sites-enabled/
sudo cat /etc/nginx/conf.d/00-realip.conf
sudo grep -Rn 'xffprobe' /etc/nginx/
diff -w <(sudo sed -e 's/#.*//' -e '/^[[:space:]]*$/d' /etc/nginx/conf.d/00-realip.conf | sort) <(sudo sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$R" | sort)
getent hosts "$H"
sudo grep -n 'set_real_ip_from' "$R"
sudo grep -n -B4 -A1 '00-realip' /var/log/startup-script.log
sudo ls -l /root/frappe-nginx.pre-guard
sudo grep -n 'xffprobe' /root/frappe-nginx.pre-guard
```

What each shows:

- **`cat`.** The hand-written file, whole; it is a few lines, so read all of it. The `diff` below
  sorts lines, which scatters a `log_format` written over several lines, and it treats any `#` as a
  comment, even one inside a quoted format. Reading the file whole covers both.
- **`grep -Rn`.** One or more `log_format xffprobe ...` lines in `conf.d/00-realip.conf`, and
  exactly one `access_log /var/log/nginx/xff-probe.log xffprobe;` in the server block, usually
  `conf.d/frappe.conf`. Note that file's path.
- **`diff`.** It compares the code lines of the two files, ignoring comments, order and spacing.
  `<` lines are only on this VM, and `>` lines only in the repo's file. Expected: `<` lines that are
  all part of the `log_format xffprobe` statement, and at most one `>` line,
  `set_real_ip_from 34.149.67.36;` (TEST's load balancer, added after prod's copy was written).
- **`getent hosts`.** The address the site's name points at, which is its load balancer's
  forwarding-rule address. It must be one of the `set_real_ip_from` addresses in the next command's
  output. On prod that is `136.68.113.208`, and on TEST it is `34.149.67.36` unless the rebuild gave
  TEST's load balancer a new address. If `getent` prints nothing, run
  `Resolve-DnsName beta.erp.sapphirefountains.com` (or the prod name) from your own PC instead.
- **The startup log.** The `WARNING ... failed nginx -t` line after an `unknown log format
  "xffprobe"` line. On prod the log may be older than the realip install block; that's fine.
- **The last two commands.** Whether `nginx_webserver_guard.sh` (production-web-tier.md, Step 0) ever
  ran. "No such file" means it didn't.

**Stop and send Claude the output if any of these holds.** Each one means step 2 would change more
than the probe, and `nginx -t` would not notice.
- `diff` shows a `<` line that is not part of `log_format xffprobe`: this VM's copy holds something
  the repo's file would drop.
- `diff` shows a `>` line other than `set_real_ip_from 34.149.67.36;`.
- The `getent` address is not in the repo's `set_real_ip_from` list. On TEST that probably means a
  new load-balancer address, which goes into the repo's file (and `utils/client_ip.py`) first.
- `xffprobe` appears in any other file, more than one `access_log` uses it, or anything follows
  `xffprobe` before the `;`.

### 1. Retire the probe line

Set `F` to the server block's file, resolved (`sed -i` on a symlink would replace the link with a
copy). **Edit the path if step 0 named a file other than `conf.d/frappe.conf`.** Then back it up
(the first time only) and delete the one line:

```bash
F=$(sudo readlink -f /etc/nginx/conf.d/frappe.conf)
sudo test -e /root/frappe.conf.before-probe-removal || sudo cp -p "$F" /root/frappe.conf.before-probe-removal
sudo sed -i '/^[[:space:]]*access_log[[:space:]][^;]*[[:space:]]xffprobe[[:space:]]*;[[:space:]]*$/d' "$F"
sudo diff /root/frappe.conf.before-probe-removal "$F"
sudo nginx -t && sudo systemctl reload nginx
```

- `diff` must show exactly one line removed, the `access_log ... xffprobe;` line. If it shows
  nothing, the line didn't match: send Claude step 0's output.
- `nginx -t` passes, because the hand-written copy still defines the format; nothing uses it now.
- **Undo, only before step 2:**
  `sudo cp -p /root/frappe.conf.before-probe-removal "$F" && sudo nginx -t && sudo systemctl reload nginx`.
  After step 2 the format is gone, so this alone would put back a line nginx can't load. Use "Undo
  everything" below instead.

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

The backup is taken the first time only, so running this again cannot overwrite the only copy of
the hand-written file.

```bash
sudo test -e /root/00-realip.conf.hand-written || sudo cp -p /etc/nginx/conf.d/00-realip.conf /root/00-realip.conf.hand-written
sudo install -m 0644 "$R" /etc/nginx/conf.d/00-realip.conf
sudo nginx -t && sudo systemctl reload nginx
```

If `nginx -t` fails, put the copy back and send Claude its output:
`sudo cp -p /root/00-realip.conf.hand-written /etc/nginx/conf.d/00-realip.conf && sudo nginx -t`.

### Undo everything (any time after step 2)

Reverse order: the hand-written realip file first, because it defines the format the old server
block uses. In a new session, set `F` as in step 1 first.

1. **Put the hand-written realip file back.** This alone restores prod's old trust settings. The
   server block is valid with or without the probe line, so you can stop here.

   ```bash
   sudo cp -p /root/00-realip.conf.hand-written /etc/nginx/conf.d/00-realip.conf
   sudo nginx -t && sudo systemctl reload nginx
   ```

2. **Only if you want the probe log back**, see what has changed in the server block since step 1:

   ```bash
   sudo diff /root/frappe.conf.before-probe-removal "$F"
   ```

   - If it prints exactly two lines, a line number like `12d11` and the
     `< access_log ... xffprobe;` line, nothing else has changed. Put the whole backup back:

     ```bash
     sudo cp -p /root/frappe.conf.before-probe-removal "$F"
     sudo nginx -t && sudo systemctl reload nginx
     ```

   - If it prints anything more, the file was edited since step 1 (the guard, for example), and
     restoring the backup would undo that edit too. Leave the file as it is and send Claude the
     output.

The cleaned guard backup can stay as it is: without the probe line it restores cleanly either way.

### 3. Check

These use `R` from step 0. In a new session, set it again first.

```bash
sudo grep -Rl 'xffprobe' /etc/nginx/
sudo cmp /etc/nginx/conf.d/00-realip.conf "$R" && echo same
```

The first prints nothing, and the second prints `same`.

Then prove the file is doing its job. This is the first time the repo's file is live on prod. The
request carries a one-off marker, so the log line you read is yours, not a health check's, a
monitor's or another visitor's.

1. **On the VM**, make the marker:

   ```bash
   M=realip-$(date +%s); echo "$M"
   ```

2. **From your own PC**, send one request with a forged header. Put the marker the VM printed in
   place of `MARKER`:

   ```powershell
   curl.exe -s -H "X-Forwarded-For: 203.0.113.77" "https://erp.sapphirefountains.com/api/method/ping?realip=MARKER"
   ```

   - Use the beta name on TEST.
   - Expect `{"message":"pong"}`.
   - On TEST, a Google sign-in page means IAP is in front of it. Open the same URL in your
     signed-in browser instead. There is no forged header that way, but the address check below
     still holds.
3. **On the VM**, read that request's line:

   ```bash
   sudo grep -h "realip=$M" /var/log/nginx/access.log | tail -n 1
   ```

   - The first field must be your own public address. Search "what is my IP" if unsure.
   - **Stop and send Claude the line if it shows:**
     - `203.0.113.77`: nginx believed the forged header;
     - `136.68.113.208` or `34.149.67.36`: the load balancer is not trusted;
     - a Google address (`35.191.x.x`, `130.211.x.x`): the front-end ranges are not trusted;
     - any address you don't recognize.
   - If nothing prints, `sudo nginx -T 2>/dev/null | grep access_log` names the file to read instead.
4. **Once this PR's code is on that VM**, the by-hand check above prints `"status": "ok"`.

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
