#!/bin/bash
# shellcheck disable=SC2317
exec > /var/log/startup-script.log 2>&1
echo "[$(date)] Startup script started"

# ── Isolation hold, before anything else: a TEST copy of production ──
# A test VM built from prod's disk snapshots boots with prod's database: an enabled scheduler,
# the workers, and every stored credential. test.tfvars' test_vm_isolation sets the instance
# metadata attribute bench-hold=true (and blocks all outbound traffic). With it the bench is
# stopped here, first thing, and disabled so that later boots do not start it at all, until a
# person has run infra/isolate_test_copy.py and starts it by hand. On the copy's FIRST boot
# systemd has already started prod's unit by the time this runs, so the bench gets the seconds
# before this point; the egress lockdown keeps them from reaching anything, and whatever they
# change stays on the copy.
#
# What an unclear answer from the metadata server means depends on the VM, and compute.tf
# renders this file once for each (bench_hold_fail_closed):
#   - the isolated TEST copy fails closed: 10 tries, and only a 404 (attribute not set) means no
#     hold, because a copy that cannot be told it is a copy must not run;
#   - prod (and TEST once its isolation is lifted) fails open: one try, and only an explicit
#     bench-hold=true holds, because a slow metadata server at boot must not stop prod's bench.
# (No brace-style shell variables or percent-brace sequences of our own here: this file is a
# Terraform templatefile, hence curl -i and awk rather than curl's write-out.)
HOLD_FAIL_CLOSED=${bench_hold_fail_closed}
if [ "$HOLD_FAIL_CLOSED" = "true" ]; then HOLD_TRIES=10; else HOLD_TRIES=1; fi
BENCH_HOLD=""
HOLD_TRY=0
while [ "$HOLD_TRY" -lt "$HOLD_TRIES" ]; do
  HOLD_TRY=$((HOLD_TRY + 1))
  HOLD_RESP=$(curl -s -i -m 5 -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/bench-hold" 2>/dev/null || true)
  HOLD_CODE=$(printf '%s\n' "$HOLD_RESP" | head -n 1 | awk '{print $2}')
  if [ "$HOLD_CODE" = "200" ]; then
    BENCH_HOLD=$(printf '%s' "$HOLD_RESP" | tail -n 1 | tr -d '\r')
    break
  elif [ "$HOLD_CODE" = "404" ]; then
    BENCH_HOLD=none
    break
  fi
  echo "[$(date)] bench-hold: the metadata server answered '$HOLD_CODE' (try $HOLD_TRY of $HOLD_TRIES)"
  [ "$HOLD_TRY" -lt "$HOLD_TRIES" ] && sleep 3
done
if [ -z "$BENCH_HOLD" ] && [ "$HOLD_FAIL_CLOSED" = "true" ]; then
  echo "[$(date)] bench-hold: could not read the attribute after $HOLD_TRIES tries; holding the bench (fail closed)"
  BENCH_HOLD=true
elif [ -z "$BENCH_HOLD" ]; then
  echo "[$(date)] bench-hold: could not read the attribute; not holding (this VM fails open)"
  BENCH_HOLD=none
fi
if [ "$BENCH_HOLD" = "true" ]; then
  echo "[$(date)] bench-hold=true: stopping the bench and keeping it from starting at boot"
  systemctl disable frappe-bench 2>/dev/null || true
  systemctl stop frappe-bench 2>/dev/null || true
fi

# ── Is this a first-boot or a reboot? ────────────────────
if command -v bench &>/dev/null; then
  echo "[$(date)] Bench already installed — reboot path"
  SKIP_FIRST_BOOT=true
else
  SKIP_FIRST_BOOT=false
fi

# ── Mount data disk ──────────────────────────────────────
# Identify the root disk from the kernel device name
RDEV=$(findmnt -n -o SOURCE /)             # e.g. /dev/sdb1
ROOT_PKNAME=$(lsblk -ndo PKNAME "$RDEV")  # e.g. sdb

# Find the unmounted disk that is NOT the root disk
DATA_DEV=$(lsblk -dpno NAME,TYPE,MOUNTPOINT | awk -v root="/dev/$ROOT_PKNAME" '$2=="disk" && $3=="" && $1!=root {print $1; exit}')

# If none unmounted, try any non-root disk with ext4
if [ -z "$DATA_DEV" ]; then
  for dev in /dev/sd* /dev/nvme*n*; do
    [ -b "$dev" ] || continue
    [ "$dev" = "/dev/$ROOT_PKNAME" ] && continue
    if blkid "$dev" 2>/dev/null | grep -q ext4 && ! mount | grep -q "$dev"; then
      DATA_DEV=$dev
      break
    fi
  done
fi

# Try fstab first (if it has a UUID entry it may already be correct)
mount -a 2>&1 || true

if [ -n "$DATA_DEV" ] && ! mount | grep -q "$DATA_DEV"; then
  echo "[$(date)] Data disk $DATA_DEV not mounted — mounting"
  blkid "$DATA_DEV" | grep -q ext4 || mkfs.ext4 -F "$DATA_DEV"

  DATA_UUID=$(blkid -s UUID -o value "$DATA_DEV")
  # Try common mount points
  if [ -d /data ] && [ ! -L /data ]; then
    mount UUID="$DATA_UUID" /data || true
  elif [ -d /mnt/data ]; then
    mount UUID="$DATA_UUID" /mnt/data || true
  else
    mkdir -p /mnt/data
    mount UUID="$DATA_UUID" /mnt/data || true
  fi

  # Add to fstab with UUID (remove any stale device-name entry for the same disk first)
  sed -i "\|$DATA_DEV|d" /etc/fstab
  grep -q "$DATA_UUID" /etc/fstab || echo "UUID=$DATA_UUID /data ext4 defaults,nofail 0 2" >> /etc/fstab
fi

if [ -z "$DATA_DEV" ]; then
  echo "[$(date)] WARNING: Could not find a data disk to mount"
fi

# ── Create /data symlink if data disk is at /mnt/data ────
if mountpoint -q /mnt/data && [ ! -e /data ]; then
  ln -sf /mnt/data /data
fi

# ── First-boot: system packages & bench install ──────────
# Never while held: a copy of prod already has its bench, and under the lockdown apt and pipx
# cannot reach anything anyway.
if [ "$SKIP_FIRST_BOOT" = false ] && [ "$BENCH_HOLD" = "true" ]; then
  echo "[$(date)] bench-hold: skipping the first-boot install"
elif [ "$SKIP_FIRST_BOOT" = false ]; then
  echo "[$(date)] First boot — installing packages"

  apt-get update -qq
  apt-get install -y -qq ${packages}

  id -u frappe &>/dev/null || useradd -m -s /bin/bash frappe
  sudo -u frappe pipx install --system-site-packages frappe-bench
  echo 'export PATH="$HOME/.local/bin:$PATH"' >> /home/frappe/.bashrc

  # Add PATH to root too for safe sudo
  echo 'export PATH="$HOME/.local/bin:$PATH"' >> /home/frappe/.profile
fi

# ── Start MariaDB ─────────────────────────────────────────
if command -v mysqld &>/dev/null; then
  echo "[$(date)] Starting MariaDB"
  systemctl enable mariadb 2>/dev/null || true
  systemctl start mariadb 2>/dev/null || true
fi

# ── Each account sees only its own processes ─────────────
# Hardening: by default every account on the VM can read every other account's processes, command
# lines included. proc_hidepid.sh, from the app checkout like the files below, mounts /proc with
# hidepid=invisible once the services that must still see every process carry its exempt group,
# and keeps systemd's process lists to root. It runs at every boot and is deliberately not in
# /etc/fstab, so the instance metadata attribute proc-hidepid=off and a reset always undo the
# mount, with no sign-in needed. Since that attribute is the way back, only a clear answer hides
# anything: a 404 (no attribute) or a value other than off, within 3 tries. An unclear answer
# leaves every process visible for this boot, as before v1.921.0, and says so.
# Runbook: infra/docs/process-privacy.md. (No brace-style shell variables or percent-brace
# sequences here: this file is a Terraform templatefile, hence curl -i and awk, as for bench-hold.)
PROC_HIDEPID=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/proc_hidepid.sh
PROC_HIDEPID_SWITCH=""
PROC_HIDEPID_TRY=0
while [ "$PROC_HIDEPID_TRY" -lt 3 ]; do
  PROC_HIDEPID_TRY=$((PROC_HIDEPID_TRY + 1))
  PROC_HIDEPID_RESP=$(curl -s -i -m 5 -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/proc-hidepid" 2>/dev/null || true)
  PROC_HIDEPID_CODE=$(printf '%s\n' "$PROC_HIDEPID_RESP" | head -n 1 | awk '{print $2}')
  if [ "$PROC_HIDEPID_CODE" = "200" ]; then
    PROC_HIDEPID_SWITCH=$(printf '%s' "$PROC_HIDEPID_RESP" | tail -n 1 | tr -d '\r')
    break
  elif [ "$PROC_HIDEPID_CODE" = "404" ]; then
    PROC_HIDEPID_SWITCH=unset
    break
  fi
  [ "$PROC_HIDEPID_TRY" -lt 3 ] && sleep 2
done
if [ -z "$PROC_HIDEPID_SWITCH" ]; then
  echo "[$(date)] WARNING: could not read proc-hidepid from the metadata server after 3 tries; every process stays visible to every account this boot"
elif [ "$PROC_HIDEPID_SWITCH" = "off" ]; then
  echo "[$(date)] proc-hidepid=off in the instance metadata: every process stays visible to every account"
elif [ -f "$PROC_HIDEPID" ]; then
  bash "$PROC_HIDEPID" ||
    echo "[$(date)] WARNING: processes are not hidden from other accounts; see infra/docs/process-privacy.md"
else
  echo "[$(date)] WARNING: $PROC_HIDEPID is missing; processes are not hidden from other accounts"
fi

# ── pyarrow's allocator ──────────────────────────────────
# On 2026-12-01 pyarrow 25 segfaulted the development server fifteen times, and each crash took the
# whole bench and both Redis instances down. ARROW_DEFAULT_MEMORY_POOL=system stopped it. The operations manager set it
# by hand as a drop-in on frappe-bench.service. On a VM still on honcho this keeps that drop-in, on
# every boot and on a rebuilt VM: the same path and the same two lines, written only when the line
# is missing. The production units carry the setting themselves (the units' frappe-bench.service
# says why), so on a VM cut over to them the honcho-era drop-in is taken away, and before the units'
# refresh below, whose preflight refuses a drop-in on the umbrella. (No brace-style shell variables
# here: this file is a Terraform templatefile.)
UNITS_INSTALLER=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_bench_units.sh
UNITS_MARKER="# erpnext_enhancements: production process units"
ARROW_LINE="Environment=ARROW_DEFAULT_MEMORY_POOL=system"
ARROW_DROPIN=/etc/systemd/system/frappe-bench.service.d/arrow-memory-pool.conf
if [ -f /etc/systemd/system/frappe-bench.service ] && grep -qF "$UNITS_MARKER" /etc/systemd/system/frappe-bench.service; then
  if [ -f "$ARROW_DROPIN" ]; then
    rm -f "$ARROW_DROPIN"
    rmdir /etc/systemd/system/frappe-bench.service.d 2>/dev/null || true
    echo "[$(date)] Removed the honcho-era $ARROW_DROPIN: the production units carry the setting"
    systemctl daemon-reload || true
  fi
elif [ -f /etc/systemd/system/frappe-bench.service ] && ! grep -qxF "$ARROW_LINE" "$ARROW_DROPIN" 2>/dev/null; then
  mkdir -p /etc/systemd/system/frappe-bench.service.d
  printf '[Service]\n%s\n' "$ARROW_LINE" > "$ARROW_DROPIN"
  echo "[$(date)] Wrote $ARROW_DROPIN (pyarrow's allocator for honcho's processes)"
  systemctl daemon-reload || true
fi

# ── Bench processes (systemd) ─────────────────────────────
# frappe-bench.service is the bench's handle, and a deploy restarts it by that name. On a
# VM cut over to the production units (infra/docs/production-web-tier.md) it is an
# umbrella over gunicorn, socketio, the workers, the scheduler and both Redis instances,
# and the units are refreshed from the app checkout on every boot, so the repo stays the
# source of truth; a refreshed definition applies at the next restart. A VM still on the
# old `honcho start` unit -- whose Procfile runs `bench serve`, the Werkzeug development
# server -- is left on it: a cutover is a watched step, not something a reboot should do.
# A VM with no unit at all gets the production units, never the development server.
# (No brace-style shell variables here: this file is a Terraform templatefile.)
if [ -f /etc/systemd/system/frappe-bench.service ] && grep -qF "$UNITS_MARKER" /etc/systemd/system/frappe-bench.service; then
  echo "[$(date)] Refreshing the production bench units"
  bash "$UNITS_INSTALLER" || echo "[$(date)] WARNING: refreshing the bench units failed; the installed ones stay"
elif [ -f /etc/systemd/system/frappe-bench.service ]; then
  echo "[$(date)] frappe-bench.service still runs the development Procfile; see infra/docs/production-web-tier.md"
elif [ -f "$UNITS_INSTALLER" ]; then
  echo "[$(date)] frappe-bench.service not found — installing the production units"
  bash "$UNITS_INSTALLER" || echo "[$(date)] WARNING: could not install the production bench units"
elif [ -d /home/frappe/frappe-bench ]; then
  echo "[$(date)] WARNING: a bench but no frappe-bench.service and no erpnext_enhancements checkout ($UNITS_INSTALLER); no bench processes were set up"
fi

# ── Start the bench (while held: only its Redis) ─────────
# The refresh above runs install_bench_units.sh, which enables frappe-bench.service, so a held
# VM disables it again here, or its next boot would start the bench before the hold could run.
# Only the two Redis instances start, because `bench execute` needs the cache. A copy of a VM
# still on the old honcho unit has no Redis units yet: the procedure installs the production
# units while the bench is held, and starts Redis then.
if [ -f /etc/systemd/system/frappe-bench.service ]; then
  if [ "$BENCH_HOLD" = "true" ]; then
    systemctl disable frappe-bench 2>/dev/null || true
    systemctl start frappe-bench-redis-cache frappe-bench-redis-queue 2>/dev/null ||
      echo "[$(date)] bench-hold: no production Redis units yet (old honcho unit); see infra/docs/test-environment.md step 5"
  else
    echo "[$(date)] Enabling and starting frappe-bench service"
    systemctl enable frappe-bench 2>/dev/null || true
    systemctl start frappe-bench 2>/dev/null || true
  fi
fi

# ── Ensure deploy user exists for CI/CD SSH access ──────
id ${deploy_user} &>/dev/null || useradd -m -s /bin/bash ${deploy_user}
echo "${deploy_user} ALL=(ALL) NOPASSWD: ${deploy_user_sudo_command}" \
  > /etc/sudoers.d/${deploy_user}
# 0440, as visudo -c insists (sudo itself does not, so a 0644 file went unnoticed and would undo every
# install_deploy_sudo.sh run). The `>` above keeps an existing file's mode; this sets a new one's.
chmod 0440 /etc/sudoers.d/${deploy_user}

# ── Trust the load balancer for the client address ───────
# GCLB -> nginx -> bench. Without this file nginx sees a Google front end
# (35.191.x) as every visitor, frappe records that as request_ip, and every
# IP-keyed rate limit becomes one global bucket (TASK-2026-01478). Installed on
# every boot from the app checkout, so the repo stays the source of truth and a
# rebuilt VM gets it back. A candidate that fails `nginx -t` is rolled back
# rather than left to stop nginx. It lives in conf.d, not in bench's own
# nginx.conf, because `bench setup nginx` regenerates that file. The reload
# below picks it up.
# A rollback keeps the old copy and works, so nothing looks wrong. TEST's first boot
# as a copy of prod rolled back (2026-12-01): prod's frappe.conf uses a log format that
# only the hand-written copy defines, so prod would too at every boot, and probably
# has. client_ip.check_realip_install
# compares the two files daily and quotes the WARNING line below, so keep its wording.
# Steps: infra/docs/nginx-realip.md.
# (No brace-style shell variables here: this file is a Terraform templatefile.)
REALIP_SRC=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/nginx-realip.conf
REALIP_DST=/etc/nginx/conf.d/00-realip.conf
if [ -f "$REALIP_SRC" ] && command -v nginx &>/dev/null; then
  rm -f "$REALIP_DST.bak"
  [ -f "$REALIP_DST" ] && cp -p "$REALIP_DST" "$REALIP_DST.bak"
  install -m 0644 "$REALIP_SRC" "$REALIP_DST"
  if nginx -t; then
    echo "[$(date)] Installed $REALIP_DST"
    rm -f "$REALIP_DST.bak"
  else
    echo "[$(date)] WARNING: $REALIP_DST failed nginx -t; restoring the previous copy"
    if [ -f "$REALIP_DST.bak" ]; then mv -f "$REALIP_DST.bak" "$REALIP_DST"; else rm -f "$REALIP_DST"; fi
  fi
fi

# ── Ops Agent: no per-process metrics ────────────────────
# Only where the agent is installed (a VM Manager policy puts it on production). The file
# comes from the app checkout, like the realip file above, so a rebuilt VM gets it back. It
# is installed only when it differs, because installing means restarting the agent. A copy
# the agent will not start with is rolled back and the agent restarted on the previous one.
# TASK-2026-03326. (No brace-style shell variables here: this file is a Terraform templatefile.)
OPSAGENT_SRC=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/ops-agent.yaml
OPSAGENT_DST=/etc/google-cloud-ops-agent/config.yaml
if [ -f "$OPSAGENT_SRC" ] && [ -d /etc/google-cloud-ops-agent ] && ! cmp -s "$OPSAGENT_SRC" "$OPSAGENT_DST"; then
  rm -f "$OPSAGENT_DST.bak"
  [ -f "$OPSAGENT_DST" ] && cp -p "$OPSAGENT_DST" "$OPSAGENT_DST.bak"
  install -m 0644 "$OPSAGENT_SRC" "$OPSAGENT_DST"
  if systemctl restart google-cloud-ops-agent; then
    echo "[$(date)] Installed $OPSAGENT_DST"
    rm -f "$OPSAGENT_DST.bak"
  else
    echo "[$(date)] WARNING: the Ops Agent did not restart with $OPSAGENT_DST; restoring the previous copy"
    if [ -f "$OPSAGENT_DST.bak" ]; then mv -f "$OPSAGENT_DST.bak" "$OPSAGENT_DST"; else rm -f "$OPSAGENT_DST"; fi
    systemctl restart google-cloud-ops-agent || true
  fi
fi

# ── nginx server block for the bench ─────────────────────
# bench's generated block serves /assets and /files from disk and proxies the rest to
# 127.0.0.1:8000. gunicorn serves neither path (`bench serve` did), so without it the
# Desk loads with no CSS or JS. It is generated only on a VM whose LOADED nginx config
# has no frappe block: an existing one is never regenerated, so whatever was added to it
# by hand stays. The test asks nginx itself (`nginx -T`), not grep: bench links its block
# in (conf.d/frappe-bench.conf -> config/nginx.conf, as below; the test VM's notes show
# sites-enabled/frappe-bench), and `grep -r` does not follow a symlink it meets while
# recursing. It would miss the block, generate a second one, and leave nginx unable to
# start on the next boot with every upstream defined twice. A generated block that fails
# `nginx -t` is unlinked again, like the realip file above.
# This replaces `bench setup production frappe --yes`, which, whenever it got past its
# prerequisites, also installed supervisor and had it start a second copy of every bench
# process beside the systemd units.
NGINX_FRAPPE_LINK=/etc/nginx/conf.d/frappe-bench.conf
if [ -d /home/frappe/frappe-bench ] && command -v nginx &>/dev/null; then
  if ! nginx -t; then
    echo "[$(date)] WARNING: nginx -t fails before any change here; leaving the frappe block alone"
  elif ! nginx -T 2>/dev/null | grep -qE '127\.0\.0\.1:8000|@webserver'; then
    if [ -e "$NGINX_FRAPPE_LINK" ] || [ -L "$NGINX_FRAPPE_LINK" ]; then
      echo "[$(date)] WARNING: no frappe block is loaded, but $NGINX_FRAPPE_LINK exists; not touching it"
    elif sudo -u frappe PATH="/home/frappe/.local/bin:$PATH" bash -c 'cd /home/frappe/frappe-bench && bench setup nginx --yes' \
      && ln -s /home/frappe/frappe-bench/config/nginx.conf "$NGINX_FRAPPE_LINK"; then
      if nginx -t; then
        echo "[$(date)] Generated the frappe server block at $NGINX_FRAPPE_LINK"
        rm -f /etc/nginx/sites-enabled/default
      else
        echo "[$(date)] WARNING: the generated frappe block failed nginx -t; removing it"
        rm -f "$NGINX_FRAPPE_LINK"
      fi
    else
      echo "[$(date)] WARNING: could not generate the frappe server block"
    fi
  fi
  if nginx -t; then
    systemctl reload nginx 2>/dev/null || true
  else
    echo "[$(date)] WARNING: nginx -t failed; nginx was not reloaded"
  fi
fi

echo "[$(date)] Startup script completed"
