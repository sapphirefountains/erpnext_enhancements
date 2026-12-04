# The deploy account's sudo

Since v1.871.0 the repo carries narrow sudo rules for the `deploy` and `frappe` accounts on the VMs.
The Cloud Build triggers sign in to the VMs as `deploy`. Installing the rules on a VM is a person's
step, done once per VM with one script. This page is the runbook for that step, for checking it, and
for taking it back out.

## What changes

**Before.** On these VMs, Google's guest agent manages the accounts that have a key in the
instance's or project's `ssh-keys` metadata. It also puts them in its `google-sudoers` group, which
its `/etc/sudoers.d/google_sudoers` lets run anything with sudo. The deploy needs much less than
that. The startup script's own line for `deploy` (`systemctl restart frappe-bench`, from
`deploy_user_sudo_command`) only ever added to the group's grant; it never limited it.

**After.** Two files go onto the VM:

| File on the VM | From the repo | What it is |
|---|---|---|
| `/etc/sudoers.d/zz-sapphire-deploy` (root, 0440) | [`configs/deploy_sudo/sudoers`](../configs/deploy_sudo/sudoers) | What `deploy` and `frappe` may run with sudo |
| `/usr/local/lib/sapphire-deploy/bench-run` (root, 0755) | [`configs/deploy_sudo/bench-run`](../configs/deploy_sudo/bench-run) | The one program `deploy` may run as `frappe` |

With them in place, as far as sudo goes:

- `deploy` may run `/usr/bin/systemctl restart frappe-bench` as root.
- `deploy` may run five bench-run verbs as `frappe`:
  - `bench-run deploy`, and from bench-run 2 `bench-run deploy <commit>`;
  - `bench-run upstream <frappe-tag> <erpnext-tag>`;
  - `bench-run state`;
  - `bench-run record`;
  - `bench-run health <since> [<until>]`.
- bench-run checks the tags, times and commit itself; sudo leaves them to it.
- `frappe` has no sudo rules, including the `%sudo` rule it had through the `sudo` group.
- **Every other account's sudo, yours included, is unchanged.** The file names only `deploy` and
  `frappe`.
- **The installer takes `deploy` and `frappe` out of `docker`, `lxd` and `disk`, where they are
  in them.** Those groups reach root without sudo, and the guest agent can put an account it creates
  into the first two. The installer writes each membership it removes to
  `/var/lib/sapphire-deploy/removed-groups`, and `--rollback` puts back exactly those. The agent adds
  such groups only when it creates an account, so they stay out. If they ever come back, every
  deploy warns in its build log.

**Restart or reboot from your own account, never from a `frappe` shell.** After the install,
`frappe` gets "not allowed" for both. Leave the `frappe` shell (`exit`) and run, as yourself:

```bash
sudo systemctl restart frappe-bench
sudo reboot
```

Everything else you do as `frappe`, through `sudo -iu frappe`, is unchanged. Sign in as yourself,
never *as* `frappe`: a `frappe` key in the metadata would give a login with no root.

This narrows sudo and those three groups. It is not by itself a complete wall around either account.

**How it overrides the guest agent.** The agent has no per-account switch for `google-sudoers`, and
it adds an account back whenever that account's key is added again. So the new file overrides the
group instead:

- sudo reads `/etc/sudoers` first, then the files in `/etc/sudoers.d` in name order, and uses the
  **last** rule that matches a command;
- `zz-sapphire-deploy` sorts after `google_sudoers`, so its `deploy ALL=(ALL:ALL) !ALL` and
  `frappe ALL=(ALL:ALL) !ALL` lines cancel every earlier sudo grant to those two accounts;
- the lines after them allow the deploy's commands again.

This holds whatever sudo group the agent puts the accounts in. Groups that reach root without sudo
are a separate matter, which is why the installer takes the two accounts out of them.

**Why not change the agent's default groups instead?** The agent's `[Accounts] groups` setting in
`/etc/default/instance_configs.cfg` would stop it adding `docker` and `lxd` to any account it creates
from now on. That includes your next admin's account, so it is left alone here. The agent never adds
groups to an account that already exists, so removing the two memberships is enough. It can be set
later if you decide that no new account should get those groups.

**bench-run.** Every verb ends in `infra/bench_update.sh`, run from the bench's checkout, just as the
triggers ran it before. bench-run itself checks only the parts `deploy` could otherwise steer:

- which verb it is;
- that tags look like `v16.61.0` and times like `2026-12-01T02:45:00`;
- which bench it runs in, and that it runs as `frappe`.

It throws away every environment variable it is handed and sets its own few, so the deploy account
cannot pass in `ALLOW_DOWNGRADE`, `BENCH_DIR`, its own `git` or a `GIT_*` setting, even if sudo were
told to keep them. It prints `bench-run <version>: <verb>` on every run, and `state` reports that
version as `bench_run`.

`bench-run deploy` takes the bench's lock, fetches `main`, checks `bench_update.sh` out of the
fetched commit and runs its new `deploy` subcommand. That subcommand does the steps the triggers'
chain did, in the same order and with the same stops: Redis check, backup, code, migrate, build,
Redis flushes.

**`bench-run deploy <commit>` (bench-run 2, v1.878.0).** A prod build waits for approval
([`WORKFLOW.md`](../WORKFLOW.md), "Approving a prod deploy") and installs exactly its own commit.
Its trigger checks twice that the commit is still the tip of `main`. But bench-run 1 then waits up
to 900s for the bench's lock and fetches `main` itself, so a commit merged between the last check and
that fetch would still be installed. The build's check after the restart only sees that afterwards,
with exit 4. bench-run 2 closes that gap:

1. It checks the argument before anything else: exactly one, matching `^[0123456789abcdef]{40}$`
   (forty lowercase hex digits, spelled out so no locale can widen the range). Anything else exits
   2 with "nothing was run", before the lock and before any git command.
2. It takes the bench's lock and fetches `main`, as version 1 does.
3. It compares `FETCH_HEAD` with the commit. If they differ, or `FETCH_HEAD` cannot be read, it exits
   3 with "a newer commit is on main; approve the newest waiting build instead". Nothing is checked
   out.
4. It checks `bench_update.sh` out of that commit and runs `bench_update.sh deploy <commit>`. That
   checks the shape again and that the commit is in the checkout, both before the Redis check, and
   then resets the code to the commit itself, never to `FETCH_HEAD`, which any other fetch in the
   checkout would rewrite.

`deploy` with no commit works as in version 1: TEST builds send none, and neither do prod builds
until the shared terraform apply sets `_TARGET=prod`. After that, `cloudbuild-deploy.yaml` sends the
commit only when the VM's bench-run declares version 2 or later in its `BENCH_RUN_VERSION` line. A
VM still on version 1 then gets `deploy` alone and a `NOTE:` line in the build log. It keeps the two
checks of `main` before the deploy and the one after the restart.

**Why sudo allows `deploy *`, not the commit's exact shape.** C sudo could match forty `[0-9a-f]`
classes, but sudo-rs, which newer Ubuntu releases ship, forbids every wildcard in arguments except
one `*` at the end. The file already avoids sudoers regular expressions for the same reason. So
`deploy *` is the narrowest rule both read. C sudo matches it against `deploy ` followed by anything,
any number of words, and bench-run's step 1 is the check that counts. `deploy` alone keeps its own
line, because C sudo's `*` does not match an empty rest.

**What a stolen deploy key can still do.** These are not shells, but they are real:

- **Deploys.** It can deploy `main` as it is on GitHub, as often as it likes. Each deploy takes a
  backup, runs migrate and build, and restarts the bench, so repeated deploys mean load and short
  outages. A commit (bench-run 2) narrows a deploy, never widens it: bench-run deploys only the
  commit that `main` is when it fetches.
- **Upstream updates.** It can install any v16 release pair at once, as long as it is no older than
  what is installed. That skips the automatic update's soak and approval. A downgrade still needs
  a person in a shell.
- **Records.** It can write Platform Update records, with any status and any text in their result
  and log fields, and ERPNext emails some of them. The record's link must be a Cloud Build console
  page; anything else is dropped (`platform_updates/rules.py`).
- **Reads.** It can read the bench's state and health output.
- **Restarts.** It can restart the bench.

**The triggers need no change on the day.** `cloudbuild-deploy.yaml`, `cloudbuild-upstream.yaml` and
`upstream_auto.py` check on the VM whether bench-run is installed:

- **If it is,** they use it. They also first ask sudo whether `deploy` could still get a root
  shell, and check whether `deploy` is back in `docker`, `lxd` or `disk`. Either one prints a
  `WARNING:` line in the build log. They go on either way.
- **If not,** they run their old chain, which works only while `deploy` still has the broad grant.

So the PR can merge before anything is installed, and the install takes effect on the next run.

## Before you start

1. The PR is merged and **one deploy has run since**. bench-run's `deploy` needs the `deploy`
   subcommand in the bench's `bench_update.sh`, and the installer checks for it.
2. Open a browser SSH window on the VM as **your own account**.
3. **Open a second window and run `sudo -i` in it. Leave that root shell open** until step 3 has
   passed. If anything goes wrong with sudo, you fix it from there. The installer checks every
   step and undoes itself on a wrong answer, an error, or the window closing, so you should not
   need it, but sudo is the tool you would fix sudo with.
4. **Once per VM: make the startup script's sudoers file 0440.** Before v1.871.0 the startup script
   wrote `/etc/sudoers.d/deploy` with mode 0644. sudo itself accepts that, but `visudo -c` does not,
   and the install runs `visudo -c` over the whole configuration, so every install would undo itself.

   ```bash
   sudo chmod 0440 /etc/sudoers.d/deploy
   ```

   The startup script's `>` keeps that mode on every boot, and from v1.871.0 it sets 0440 itself.
   Step 1 names any file in `/etc/sudoers.d` that still needs this.

## Step 0: read-only checks (optional, recommended once)

This block changes nothing and prints no keys or passwords. It shows:

- each account's groups;
- which usernames have a key in the metadata (names only);
- every rule in `/etc/sudoers.d`;
- and, from the last 60 days of the sudo log, every program `deploy` and `frappe` actually ran
  with sudo. Only the program and its first plain word are printed, never the rest of a command
  line.

```bash
echo "== groups"; id deploy; id frappe; id; getent group google-sudoers sudo docker lxd disk
echo "== usernames with a key in metadata (names only)"
for s in project instance; do echo "-- $s"; curl -s -H 'Metadata-Flavor: Google' "http://metadata.google.internal/computeMetadata/v1/$s/attributes/ssh-keys" | cut -d: -f1 | sort | uniq -c; done
echo "== sudoers files and rules"; sudo ls -la /etc/sudoers.d; sudo grep -n includedir /etc/sudoers
sudo grep -rnEv '^[[:space:]]*(#|$)' /etc/sudoers /etc/sudoers.d
echo "== what deploy and frappe ran with sudo, last 60 days (program and first word only)"
sudo journalctl _COMM=sudo --since '-60 days' -o cat --no-pager 2>/dev/null | awk -F' ; ' '/^ *(deploy|frappe) : /{u=$1; sub(/^ */,"",u); sub(/ :.*/,"",u); r="?"; c="?"; for(i=1;i<=NF;i++){ if($i ~ /^USER=/) r=substr($i,6); if($i ~ /^COMMAND=/){ split(substr($i,9),w," "); c=w[1]; if(w[2] ~ /^[a-z][a-z0-9-]*$/) c=c" "w[2] } } bad=($0 ~ /not allowed|incorrect password|NOT in sudoers/)?"   (REFUSED)":""; print u" as "r": "c bad}' | sort | uniq -c | sort -rn | head -30
echo "== sudo in crontabs"; for u in frappe deploy; do printf '%s: ' "$u"; sudo crontab -l -u "$u" 2>/dev/null | grep -v '^#' | grep -c sudo; done
```

What to look for:

- **Groups.** Note whether `deploy` or `frappe` is in `docker`, `lxd` or `disk`. Each of those
  reaches root without sudo. The installer takes the two accounts out of them and writes down what it
  took. `adm` (reading the system logs) is not root; the installer notes it.
- **Sudo log.** `deploy` should show only `deploy as frappe: /usr/bin/bash` (the triggers' old chain)
  and `deploy as root: /usr/bin/systemctl restart`. Anything `frappe` ran as root was a person in a
  `frappe` shell; after the install, do it from your own account instead (see "What changes").
  Anything else is something that relies on sudo the new rules take away. Find out what it is first.
- **Metadata usernames.** Only one `deploy` key (the one the triggers hold) and the admins' own
  keys. There should be no `frappe` key: nobody needs to sign in as `frappe`.
- **Crontabs.** Both counts should be 0.

## Get the files

**Run the installer from a copy only root can change, never from the bench's checkout.** `frappe`
owns that checkout, and the installer runs as root. The installer refuses to run from anywhere
another account could write.

Copy the three files at the PR's merge commit into a directory under `/root`, then check them
against the sha256 values below. Set `C` to the full merge commit SHA from the PR page, and make the
directory:

```bash
C=<the merge commit's full SHA>
D=/root/deploy-sudo-$C
sudo install -d -m 0700 "$D" "$D/deploy_sudo"
```

**While the repository is public,** fetch them from GitHub:

```bash
for f in install_deploy_sudo.sh deploy_sudo/sudoers deploy_sudo/bench-run; do
  sudo curl -fsSL -o "$D/$f" "https://raw.githubusercontent.com/sapphirefountains/erpnext_enhancements/$C/infra/configs/$f"
done
```

**Once it is private,** that address answers 404 without a credential. Read the files out of the
VM's own checkout instead. That works once the VM has fetched the merge commit, which every deploy
does:

```bash
A=/home/frappe/frappe-bench/apps/erpnext_enhancements
sudo -u frappe git -C "$A" cat-file -e "$C^{commit}" && echo "commit present" ||
  sudo -u frappe flock /home/frappe/frappe-bench/.deploy.lock git -C "$A" fetch upstream main
for f in install_deploy_sudo.sh deploy_sudo/sudoers deploy_sudo/bench-run; do
  sudo -u frappe git -C "$A" cat-file blob "$C:infra/configs/$f" | sudo tee "$D/$f" >/dev/null
done
```

- **Git runs as `frappe`,** because root never runs git in a checkout another account owns: that
  account's hooks and config would run as root. `frappe` only reads; the copy is written by root
  into the root-only directory.
- **`cat-file blob` hands over the stored bytes as they are,** with no filter or line-ending
  conversion.
- **A missing commit is fetched** under the bench's lock, the same fetch a deploy makes, so it
  cannot land in the middle of one. Nothing else in the checkout changes.
- **The check below catches any difference.** `frappe` can write that checkout, so read a copy from
  it only together with the check.
- **Take the sha256 values from GitHub** (this page at the merge commit, signed in) **or a clone you
  trust, never from the VM's checkout.** `frappe` could change this page there as easily as the
  files, and a check against values from the same place proves nothing.

Then, whichever way you fetched them:

```bash
sudo sh -c "cd '$D' && sha256sum -c" <<'SUMS'
f44b0be4a95cf4b6edbb14041c6c7a1b58fc5d225e739706e0af5c9488026df6  install_deploy_sudo.sh
8c11888110b79cd30b832457fe1d2b62da580787af9effe7965b3d31ce454ade  deploy_sudo/sudoers
c76b69fd8346bc5a22f93f6d2bf28223c7ed1cab1537721b05f659d32f8825ef  deploy_sudo/bench-run
SUMS
```

Every line must end `OK`. If one does not, stop: the copy is not the one this runbook describes.

Keep the directory. Steps 1 and 2 and any rollback run the installer from it. `tests/test_deploy_sudo.py`
keeps the values above equal to the files in the same commit.

## Step 1: check

```bash
sudo bash "$D/install_deploy_sudo.sh" --check
```

It shows:

- what is installed now, including the installed bench-run's version against the copy's;
- whether `deploy` and `frappe` can get a root shell today (both `YES` before the install);
- the sha256 of each file;
- then the checks an install runs.

Every check line must say `ok`. A `PROBLEM` line says what to fix, and the install refuses to run
until it is fixed. The checks:

- visudo accepts the new file;
- `visudo -c` accepts the whole configuration as it is now. A file with the wrong mode or owner
  shows up here with the exact `chmod` or `chown` that fixes it;
- `/etc/sudoers` reads `/etc/sudoers.d` last;
- nothing in `/etc/sudoers.d` sorts after `zz-sapphire-deploy`;
- only root can write the directories above bench-run;
- which of `docker`, `lxd` and `disk` it will take each account out of (a `will` line, not a
  problem);
- the bench's script has the `deploy` subcommand;
- your own account can reach root through sudo now, so the install can prove it still can.

## Step 2: install

```bash
sudo bash "$D/install_deploy_sudo.sh"
```

It does these steps in order:

1. Runs the step 1 checks again.
2. Takes `deploy` and `frappe` out of `docker`, `lxd` and `disk`, writing down each membership
   first (`took deploy out of the docker group …`).
3. Installs bench-run.
4. Stages the sudoers file under a name sudo ignores and renames it into place.
5. Runs `visudo -c` over the whole configuration.
6. Asks sudo, one command at a time, what each account may run now. This uses
   `sudo -l -U <account> <command>`, which only answers and runs nothing.
7. Checks that neither account is left in those three groups.
8. Has `deploy` run one real, read-only `bench-run state`. That is the only way to show that
   sudo needs no password for it.

Each answer prints as `ok` or `WRONG`. There are 21 sudo answers:

- the restart and the five verbs for `deploy`, with `deploy` both alone and with a commit;
- refusals for `deploy`. `deploy now` is not one of them: sudo lets any `deploy <...>` through and
  bench-run refuses it;
- refusals for `frappe`;
- your own account still reaching root.

Then come the group check and the real call. **One `WRONG`, an error, or the window closing, and it
puts both files and the groups back as they were and stops.** A good run ends with
`sudo -l -U deploy` and the next step.

## Step 3: look for yourself

```bash
sudo -l -U deploy
sudo -l -U deploy /bin/bash; echo "exit $?"                # exit 1: refused
sudo -l -U deploy -u frappe /bin/bash; echo "exit $?"      # exit 1: refused
sudo -l -U frappe /bin/bash; echo "exit $?"                # exit 1: refused
sudo -l -U deploy -u frappe /usr/local/lib/sapphire-deploy/bench-run state; echo "exit $?"   # exit 0
sudo -l -U deploy -u frappe /usr/local/lib/sapphire-deploy/bench-run deploy 0123456789abcdef0123456789abcdef01234567; echo "exit $?"   # exit 0
id deploy; id frappe                                        # no docker, lxd or disk
sudo -n true && echo "my own sudo still works"
```

**Reading `sudo -l -U deploy`.** The list still shows `(ALL : ALL) NOPASSWD: ALL` from
`google-sudoers`, and then, after it:

- `(ALL : ALL) !ALL`
- the restart
- bench-run's verbs (`deploy`, `upstream` and `health` with a `*`; `deploy` also without)

That is expected. sudo uses the last rule that matches, so the `!ALL` cancels the line above it.
The `sudo -l -U deploy <command>` lines are the real answer for any one command: exit 0 means
allowed, 1 means refused, and nothing runs either way.

When these pass, close the root shell from "Before you start".

## Step 4: prove a deploy still works

From Cloud Shell or your PC:

```powershell
gcloud builds triggers run app-deploy-prod --branch=main --project erpnext-465317 --region us-east1
```

What that build does depends on whether the shared terraform apply has given `app-deploy-prod` its
approval gate and `_TARGET=prod` ([`WORKFLOW.md`](../WORKFLOW.md), "Approving a prod deploy"):

- **After the apply,** the build waits for approval: approve it as that section says. The log shows
  `bench-run 2: deploy` and "main is at <commit>, the commit this deploy is for; deploying exactly
  that commit". There must be **no** `NOTE:` line, which would mean the VM's bench-run is still
  version 1.
- **Before the apply,** `PIN` is blank, so a prod build sends no commit, exactly like a TEST build.
  It runs at once with no approval. The log shows `bench-run 2: deploy` with no "deploying exactly"
  line and no `NOTE:` line. That is the expected result, not a failed install: the commit goes to
  bench-run from the first prod build after the apply.

Either way, watch the build to the end (`✅ … updated`). There must be **no** `WARNING:` line about a
root shell or about `docker`, `lxd` or `disk`. Then, on the VM:

```bash
sudo journalctl _COMM=sudo --since '-30 min' -o cat --no-pager | grep -E '^ *(deploy|frappe) :'
```

You should see:

- `deploy : … USER=frappe ; COMMAND=/usr/local/lib/sapphire-deploy/bench-run deploy <commit>`. A TEST
  deploy, or a prod deploy before the apply, shows `deploy` alone;
- `deploy : … USER=root ; COMMAND=/usr/bin/systemctl restart frappe-bench`;
- no `command not allowed`.

The build-log warning check (`sudo -n -l /bin/bash` as `deploy`) adds no line of its own. On
Debian 12's sudo, only a command that actually runs is logged, not a `-l` question.

The site should answer as usual.

**The nightly automatic update** uses `bench-run state`, `record`, `health` and `upstream`. If prod's
`state` carries either `WARNING:` line, the run ends `ATTENTION` before anything installs, so it
reaches the alert and the email, not only the build log. A dry run goes through `state`, `record`
and `health` against prod and installs nothing:

```powershell
gcloud builds triggers run app-upstream-auto --project erpnext-465317 --region us-east1 --substitutions=_DRY_RUN=true
```

It should end `UPSTREAM-AUTO: DONE` or `SKIPPED` (for example, nothing new to install). It must
not end `ATTENTION` with a `bench-run:` or `sudo:` line in the log.

## The test VM

Do the same on `test-erpnext-spot-vm` when it is running. The automatic update updates the test
VM first, with the same commands. Until the test VM has the rules, it keeps using the old chain,
which works there because `deploy` still has the broad grant.

## Installing bench-run 2 (v1.878.0)

This is a reinstall over the version 1 install of 2026-12-02. The steps are the ones above, with the
new commit's files. Do it on prod, then on `test-erpnext-spot-vm` when it is running. Nothing on a VM
changes until you do: until then a prod build gets `deploy` alone, as before. After the shared
terraform apply (which sets `_TARGET=prod`), it also prints a `NOTE:` line. Before that apply, prod
builds send no commit, like TEST, so no `NOTE:` line appears on either version.

1. **Wait for the merge.** Merging deploys only the code. The installer's check that the bench's
   `bench_update.sh` has the `deploy` subcommand already passes on a VM that has version 1.
2. **Get the files** at the PR's merge commit, as in "Get the files": set `C`, copy the three
   files into `/root/deploy-sudo-$C`, and check the sha256 values (every line `OK`). If the
   repository has gone private by then (planned for December 10 or later), use that section's
   "Once it is private" block, which reads them from the VM's own checkout. Keep the version 1
   directory as well: re-running its installer is the way back ("Going back to version 1" below).
3. **Keep a root shell open** in a second window (`sudo -i`), as in "Before you start".
4. **Check:** `sudo bash "$D/install_deploy_sudo.sh" --check`. It reports the installed bench-run as
   version 1 against the copy's 2. Every check line must say `ok`.
5. **Install:** `sudo bash "$D/install_deploy_sudo.sh"`. It replaces both files, asks sudo its 21
   questions and runs `bench-run state` as `deploy`. One `WRONG` and it puts version 1 back.
6. **Look:**

   ```bash
   sudo -l -U deploy -u frappe /usr/local/lib/sapphire-deploy/bench-run deploy 0123456789abcdef0123456789abcdef01234567; echo "exit $?"   # exit 0
   sudo -l -U deploy -u frappe /usr/local/lib/sapphire-deploy/bench-run deploy; echo "exit $?"      # exit 0
   sudo -l -U deploy /usr/local/lib/sapphire-deploy/bench-run deploy 0123456789abcdef0123456789abcdef01234567; echo "exit $?"   # exit 1: not as root
   sudo grep -x 'readonly BENCH_RUN_VERSION=2' /usr/local/lib/sapphire-deploy/bench-run
   ```

   Then close the root shell.
7. **Prove it on the next prod deploy** (Step 4 above). After the shared terraform apply, the log
   shows `bench-run 2: deploy` and "deploying exactly that commit", and no `NOTE:` line. Before the
   apply, prod builds send no commit, like TEST, so the log shows `bench-run 2: deploy` alone; that
   is expected. The TEST VM shows `bench-run 2: deploy` with no commit; TEST builds never send one.

**Going back to version 1** without dropping the rules: run the installer from the version 1
directory kept from 2026-12-02 (`sudo bash /root/deploy-sudo-<v1 commit>/install_deploy_sudo.sh`),
or fetch that commit's three files again and check them against that commit's copy of this page. It
replaces both files with version 1's, and the next prod build finds version 1 and sends no commit.
`--rollback` removes the rules altogether, as below.

## Rollback

```bash
sudo bash "$D/install_deploy_sudo.sh" --rollback
```

This removes both files, and puts `deploy` and `frappe` back in each group the install took them
out of (from `/var/lib/sapphire-deploy/removed-groups`). That is the state before the install,
including the root those groups give. The triggers then find no bench-run and run their old chain.
That chain needs `deploy` to sudo to `frappe`, which the guest agent's `google-sudoers` group gives it.

The rollback then asks sudo whether `deploy` still can. If not, for example because someone took
`deploy` out of the group, it says **deploys will FAIL** and how to put that back. Otherwise it says
deploys run as they did before the install.

If sudo itself is refusing everything (it should not; the installer runs `visudo -c` and undoes a
failure), use the root shell you kept open:

```bash
rm /etc/sudoers.d/zz-sapphire-deploy
visudo -c
```

**Reverting the PR.** Roll back on each VM first, then revert. A revert while the files are
installed breaks every deploy, two ways:

- bench-run's `deploy` would run a `bench_update.sh` that no longer has that subcommand;
- the reverted triggers' old chain is exactly what the rules refuse.

## Later

- **A VM rebuilt from prod's snapshots** (the test VM, a restore) has both files already.
- **A VM built from scratch** has neither, and deploys the old way until someone runs the
  installer. Run it after the VM's first deploy.
- **A re-created `deploy` account** (deleted and added again, or a new VM) is back in the agent's
  default groups, `docker` and `lxd` among them. The current agent creates those groups even where
  nothing uses them. Run the installer again: it takes them away and records them for the rollback.
  Until then the build log warns on every deploy, and the nightly update stops at `ATTENTION`.
- **Changing the rules.**
  - Edit [`configs/deploy_sudo/`](../configs/deploy_sudo/) and raise `BENCH_RUN_VERSION` in
    bench-run whenever bench-run changes.
  - Update the sha256 values above. `tests/test_deploy_sudo.py` fails until they match.
  - The same test keeps the verbs, the bench-run path and the restart the same across the sudoers
    file, bench-run, the installer, both Cloud Build files and `upstream_auto.py`. It also runs the
    installer for real in a debian:12 container in CI.
  - After the merge, fetch the new commit's files as above and run the installer again on each VM.
    It replaces both files and asks sudo again. `--check` shows when a VM's bench-run is older than
    the copy.
  - A change to bench-run changes what a stolen deploy key could do as `frappe`. Review it like a
    change to the sudoers file.
- **Leave `deploy` in `google-sudoers`.** Taking it out would make the `sudo -l` listing tidier, but
  it would also break the rollback: the old chain needs that group.
- **Why not OS Login, or the agent's own settings?**
  - Turning off the agent's account handling would also stop it managing the keys your browser SSH
    window uses.
  - OS Login replaces both the metadata key and the `deploy` username, which changes every trigger
    and `upstream_auto.py`. That is a bigger change than this, and it can still be done later on top
    of it.
