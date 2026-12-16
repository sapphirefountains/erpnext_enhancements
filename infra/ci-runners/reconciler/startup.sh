#!/bin/bash
# The startup script of every CI runner VM. Google's guest agent runs it once, as root, at boot.
#
# The reconciler (reconciler.py) puts it in the VM's metadata with three values beside it:
# - runner-version and runner-sha256, the runner release pinned in ../variables.tf;
# - jit-config, the single-use registration GitHub minted for this VM's name alone.
#
# The VM has no service account, so nothing on it can reach a Google Cloud API. Its only credential
# is the JIT config, and the runner spends it registering, before the job starts. This script never
# prints the JIT config and never runs with `set -x`: the guest agent copies its output to Cloud
# Logging.
#
# However it ends, the VM powers off. The reconciler deletes a stopped VM on its next pass, and
# Compute deletes any VM after max_run_minutes regardless.
set -euo pipefail
trap 'shutdown -h now' EXIT

attr() {
  curl -sSf -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"
}

VERSION="$(attr runner-version)"
SHA256="$(attr runner-sha256)"
if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || [[ ! "$SHA256" =~ ^[0-9a-f]{64}$ ]]; then
  echo "runner-version or runner-sha256 is malformed; not starting a runner" >&2
  exit 1
fi

# Ubuntu's daily apt jobs start at boot and hold the dpkg lock. Stop them, and let apt wait for the
# lock rather than fail on it.
systemctl stop apt-daily.timer apt-daily-upgrade.timer apt-daily.service \
  apt-daily-upgrade.service unattended-upgrades.service 2>/dev/null || true
export DEBIAN_FRONTEND=noninteractive
APT=(apt-get -o DPkg::Lock::Timeout=300 -y -qq)
"${APT[@]}" update
# What GitHub's ubuntu-latest has that the CI steps use: docker (the deploy-sudo test starts a
# debian:12 container), git, jq, curl, zstd (actions/cache), shellcheck, sudo; and libicu, which the
# runner itself needs.
"${APT[@]}" install --no-install-recommends \
  docker.io git jq curl ca-certificates zstd unzip shellcheck sudo libicu-dev

id runner >/dev/null 2>&1 || useradd -m -s /bin/bash runner
usermod -aG docker runner
# Passwordless sudo, as on GitHub's own runners: steps run `sudo apt-get install`. The VM runs one job
# and holds no credential, so root on it reaches nothing the job could not reach already.
printf 'runner ALL=(ALL) NOPASSWD:ALL\n' >/etc/sudoers.d/runner
chmod 0440 /etc/sudoers.d/runner

cd /home/runner
curl -sSfL -o runner.tar.gz \
  "https://github.com/actions/runner/releases/download/v${VERSION}/actions-runner-linux-x64-${VERSION}.tar.gz"
# The pinned checksum, before anything from the download runs.
echo "${SHA256}  runner.tar.gz" | sha256sum --check --strict --quiet
tar -xzf runner.tar.gz
rm runner.tar.gz
chown -R runner:runner /home/runner

# GitHub's image has `node` on PATH, and several steps run scripts with it. The runner ships its own
# Node for actions; put the newest one it ships on PATH.
NODE_DIR="$(find /home/runner/externals -maxdepth 1 -type d -name 'node*' | sort -V | tail -n 1)"
ln -sf "$NODE_DIR/bin/node" /usr/local/bin/node

# One job, then run.sh exits and the trap powers the VM off.
JIT="$(attr jit-config)"
sudo -u runner -H ./run.sh --jitconfig "$JIT"
