# The deploy account's sudo

Since v1.871.0 the repo carries narrow sudo rules for the `deploy` and `frappe` accounts on the VMs.
The Cloud Build triggers sign in to the VMs as `deploy`. Installing the rules on a VM is a person's
step, done once per VM with one script. This page is the runbook for that step, for checking it, and
for taking it back out.

## What changes

**Before.** On the VMs, Google's guest agent puts every account with a key in the project's (or the
instance's) `ssh-keys` metadata into its `google-sudoers` group. Its file
`/etc/sudoers.d/google_sudoers` gives that group `NOPASSWD: ALL`. `deploy` has a key there, because
the triggers sign in with it (the private half is the `DEPLOY_SSH_KEY` secret). So whoever holds
that key has root on the VM. `frappe` has the same grant. The startup script's narrow line for
`deploy` (`systemctl restart frappe-bench`, from `deploy_user_sudo_command`) never limited anything.
Every deploy also ran `sudo -u frappe bash -c '…'`, which only that broad grant allowed.

**After.** Two files go onto the VM:

| File on the VM | From the repo | What it is |
|---|---|---|
| `/etc/sudoers.d/zz-sapphire-deploy` (root, 0440) | [`configs/deploy_sudo/sudoers`](../configs/deploy_sudo/sudoers) | What `deploy` and `frappe` may run with sudo |
| `/usr/local/lib/sapphire-deploy/bench-run` (root, 0755) | [`configs/deploy_sudo/bench-run`](../configs/deploy_sudo/bench-run) | The one program `deploy` may run as `frappe` |

With them in place:

- `deploy` may run `/usr/bin/systemctl restart frappe-bench` as root.
- `deploy` may run `bench-run deploy`, `bench-run upstream <frappe-tag> <erpnext-tag>`,
  `bench-run state`, `bench-run record` and `bench-run health <since> [<until>]` as `frappe`.
  Nothing else, as anyone.
- `frappe` may run nothing with sudo. People who work on the bench use their own account and
  `sudo -iu frappe`, as the other runbooks already say.
- **Every other account's sudo, yours included, is unchanged.** The file names only `deploy` and
  `frappe`.

**How it overrides the guest agent.** The agent has no per-account switch for `google-sudoers`.
It adds an account back whenever that account's key is added to the metadata again, so taking
`deploy` out of the group by hand does not last. Instead, the new file overrides the group:

- sudo reads `/etc/sudoers` first, then the files in `/etc/sudoers.d` in name order, and uses the
  **last** rule that matches a command;
- `zz-sapphire-deploy` sorts after `google_sudoers`, so its `deploy ALL=(ALL:ALL) !ALL` and
  `frappe ALL=(ALL:ALL) !ALL` lines cancel every earlier grant to those two accounts;
- the lines after them allow the deploy's commands again.

This works whatever groups the agent puts the accounts in.

**bench-run.** Every verb ends in `infra/bench_update.sh`, run from the bench's checkout, just as the
triggers ran it before. bench-run itself checks only the parts `deploy` could otherwise steer:

- which verb it is;
- that tags look like `v16.61.0` and times like `2026-12-01T02:45:00`;
- which bench it runs in, and that it runs as `frappe`.

sudo gives it a reset environment with a fixed `PATH`, so the deploy account cannot pass in
`ALLOW_DOWNGRADE` or its own `git`. `bench-run deploy` takes the bench's lock, fetches `main`,
checks `bench_update.sh` out of the fetched commit and runs its new `deploy` subcommand. That
subcommand does the steps the triggers' chain did, in the same order and with the same stops:
Redis check, backup, code, migrate, build, Redis flushes.

**The triggers need no change on the day.** `cloudbuild-deploy.yaml`, `cloudbuild-upstream.yaml` and
`upstream_auto.py` check on the VM whether bench-run is installed:

- if it is, they use it;
- if not, they run their old chain, which works only while `deploy` still has the broad grant.

So the PR can merge before anything is installed, and the install takes effect on the next run.

## Before you start

1. The PR is merged and **one deploy has run since**. bench-run's `deploy` needs the `deploy`
   subcommand in the bench's `bench_update.sh`, and the installer checks for it.
2. Open a browser SSH window on the VM as **your own account**.
3. **Open a second window and run `sudo -i` in it. Leave that root shell open** until step 3 has
   passed. If anything goes wrong with sudo, you fix it from there. The installer checks every
   step and undoes itself on a wrong answer, so you should not need it, but sudo is the tool you
   would fix sudo with.

## Step 0: read-only checks (optional, recommended once)

This block changes nothing and prints no keys or passwords. It shows:

- who is in `google-sudoers`;
- which usernames have a key in the metadata (names only);
- every rule in `/etc/sudoers.d`;
- and, from the last 60 days of the sudo log, every program `deploy` and `frappe` actually ran
  with sudo. Only the program and its first plain word are printed, never the rest of a command
  line.

```bash
echo "== groups"; id deploy; id frappe; id; getent group google-sudoers sudo
echo "== usernames with a key in metadata (names only)"
for s in project instance; do echo "-- $s"; curl -s -H 'Metadata-Flavor: Google' "http://metadata.google.internal/computeMetadata/v1/$s/attributes/ssh-keys" | cut -d: -f1 | sort | uniq -c; done
echo "== sudoers files and rules"; sudo ls -la /etc/sudoers.d; sudo grep -n includedir /etc/sudoers
sudo grep -rnEv '^[[:space:]]*(#|$)' /etc/sudoers /etc/sudoers.d
echo "== what deploy and frappe ran with sudo, last 60 days (program and first word only)"
sudo journalctl _COMM=sudo --since '-60 days' -o cat --no-pager 2>/dev/null | awk -F' ; ' '/^ *(deploy|frappe) : /{u=$1; sub(/^ */,"",u); sub(/ :.*/,"",u); r="?"; c="?"; for(i=1;i<=NF;i++){ if($i ~ /^USER=/) r=substr($i,6); if($i ~ /^COMMAND=/){ split(substr($i,9),w," "); c=w[1]; if(w[2] ~ /^[a-z][a-z0-9-]*$/) c=c" "w[2] } } bad=($0 ~ /not allowed|incorrect password|NOT in sudoers/)?"   (REFUSED)":""; print u" as "r": "c bad}' | sort | uniq -c | sort -rn | head -30
echo "== sudo in crontabs"; for u in frappe deploy; do printf '%s: ' "$u"; sudo crontab -l -u "$u" 2>/dev/null | grep -v '^#' | grep -c sudo; done
```

What to look for:

- **Sudo log.** The only lines should be `deploy as frappe: /usr/bin/bash` (the triggers' old chain)
  and `deploy as root: /usr/bin/systemctl restart`. Anything else, especially anything run by
  `frappe`, is something that relies on sudo the new rules take away. Find out what it is first.
- **Metadata usernames.** If someone signs in *as* `frappe` (a `frappe` key in the metadata), they
  lose root through sudo after this. They should sign in as themselves, and the key can go.
- **Crontabs.** Both counts should be 0.

## Step 1: check

```bash
sudo bash /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_deploy_sudo.sh --check
```

It shows what is installed now and whether `deploy` and `frappe` can get a root shell today (both
`YES` before the install). It also shows the commit the bench's checkout is at, which should be
`main`, and warns if `infra/configs` there has local changes. Then it runs the checks an install
runs. Every line must say `ok`. A `PROBLEM` line says what to fix, and the install refuses to run
until it is fixed. The checks:

- visudo accepts the new file;
- `/etc/sudoers` reads `/etc/sudoers.d` last;
- nothing in `/etc/sudoers.d` sorts after `zz-sapphire-deploy`;
- only root can write the directories above bench-run;
- the bench's script has the `deploy` subcommand;
- your own account can reach root through sudo now, so the install can prove it still can.

## Step 2: install

```bash
sudo bash /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_deploy_sudo.sh
```

It does these steps in order:

1. Runs the step 1 checks again.
2. Copies both files out of the checkout without following links.
3. Installs bench-run.
4. Stages the sudoers file under a name sudo ignores and renames it into place.
5. Runs `visudo -c` over the whole configuration.
6. Asks sudo, one command at a time, what each account may run now. This uses
   `sudo -l -U <account> <command>`, which only answers and runs nothing.

Each answer prints as `ok` or `WRONG`. There are 18 of them: the restart and the five verbs for
`deploy`, the refusals for `deploy` and `frappe`, and your own account still reaching root. **One
`WRONG` and it puts both files back as they were and stops.** A good run ends with
`sudo -l -U deploy` and the next step.

## Step 3: look for yourself

```bash
sudo -l -U deploy
sudo -l -U deploy /bin/bash; echo "exit $?"                # exit 1: refused
sudo -l -U deploy -u frappe /bin/bash; echo "exit $?"      # exit 1: refused
sudo -l -U frappe /bin/bash; echo "exit $?"                # exit 1: refused
sudo -l -U deploy -u frappe /usr/local/lib/sapphire-deploy/bench-run state; echo "exit $?"   # exit 0
sudo -n true && echo "my own sudo still works"
```

**Reading `sudo -l -U deploy`.** The list still shows `(ALL : ALL) NOPASSWD: ALL` from
`google-sudoers`, and then, after it:

- `(ALL : ALL) !ALL`
- the restart
- bench-run's verbs

That is expected. sudo uses the last rule that matches, so the `!ALL` cancels the line above it.
The `sudo -l -U deploy <command>` lines are the real answer for any one command: exit 0 means
allowed, 1 means refused, and nothing runs either way.

When these pass, close the root shell from "Before you start".

## Step 4: prove a deploy still works

From Cloud Shell or your PC:

```powershell
gcloud builds triggers run app-deploy-prod --branch=main --project erpnext-465317 --region us-east1
```

Watch the build to the end (`✅ … updated`). It takes a few minutes longer than the restart alone,
because of the pre-migrate backup. Then, on the VM:

```bash
sudo journalctl _COMM=sudo --since '-30 min' -o cat --no-pager | grep -E '^ *(deploy|frappe) :'
```

You should see:

- `deploy : … USER=frappe ; COMMAND=/usr/local/lib/sapphire-deploy/bench-run deploy`;
- `deploy : … USER=root ; COMMAND=/usr/bin/systemctl restart frappe-bench`;
- no `command not allowed`.

The site should answer as usual.

**The nightly automatic update** uses `bench-run state`, `record`, `health` and `upstream`. A dry
run goes through `state`, `record` and `health` against prod and installs nothing:

```powershell
gcloud builds triggers run app-upstream-auto --project erpnext-465317 --region us-east1 --substitutions=_DRY_RUN=true
```

It should end `UPSTREAM-AUTO: DONE` or `SKIPPED` (for example, nothing new to install). It must
not end `ATTENTION` with a `bench-run:` or `sudo:` line in the log.

## The test VM

Do the same on `test-erpnext-spot-vm` when it is running. The automatic update updates the test
VM first, with the same commands. Until the test VM has the rules, it keeps using the old chain,
which works there because `deploy` still has the broad grant.

## Rollback

```bash
sudo bash /home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_deploy_sudo.sh --rollback
```

This removes both files. The triggers then find no bench-run and run their old chain, and `deploy`
is back on the guest agent's `NOPASSWD: ALL`: exactly the state before the install. Nothing else
needs undoing.

If sudo itself is refusing everything (it should not; the installer runs `visudo -c` and undoes a
failure), use the root shell you kept open:

```bash
rm /etc/sudoers.d/zz-sapphire-deploy
visudo -c
```

## Later

- **A VM rebuilt from prod's snapshots** (the test VM, a restore) has both files already.
- **A VM built from scratch** has neither, and deploys the old way until someone runs the
  installer. Run it after the VM's first deploy.
- **Changing the rules.**
  - Edit [`configs/deploy_sudo/`](../configs/deploy_sudo/). `tests/test_deploy_sudo.py` keeps the
    verbs, the bench-run path and the restart the same across the sudoers file, bench-run, the
    installer, both Cloud Build files and `upstream_auto.py`. It also runs the installer for real in
    a debian:12 container in CI.
  - Then run the installer again on each VM. It replaces both files and asks sudo again.
  - A change to bench-run changes what a stolen deploy key could do as `frappe`. Review it like a
    change to the sudoers file.
- **A cleaner `sudo -l` listing (optional).** `sudo gpasswd -d deploy google-sudoers` takes `deploy`
  out of the group, and the `NOPASSWD: ALL` line disappears from its listing. The agent puts it back
  only if `deploy`'s key is removed from the metadata and added again. The rules hold either way, so
  this is cosmetic.
- **Why not OS Login, or the agent's own settings?**
  - Turning off the agent's account handling would also stop it managing the keys your browser SSH
    window uses.
  - OS Login replaces both the metadata key and the `deploy` username, which changes every trigger
    and `upstream_auto.py`. That is a bigger change than this, and it can still be done later on top
    of it.
