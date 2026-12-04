# Making the repo private

This repository goes from public to private on **December 10, 2026 or later**. Nothing may break:
the prod and TEST deploys, CI, releases and the scheduled framework updates all keep working. This
page lists everything that reads the repository, says what each one needs, and gives the owner's
steps in order. Changing the visibility is the owner's step; nothing in this repository does it.

Written for v1.880.0. It builds on the prod approval gate (v1.877.0) and lands after bench-run 2
(v1.878.0); see [`../WORKFLOW.md`](../WORKFLOW.md), "Approving a prod deploy".

**Two different keys are called "deploy key" in this repository.** On this page it always means
a GitHub deploy key: an SSH key on a VM that lets that VM read this repository. The
`DEPLOY_SSH_KEY` secret, and "a stolen deploy key" in [`deploy-sudo.md`](deploy-sudo.md), are the
other one: the builds' key to the VMs' `deploy` account. Nothing here creates, reads or changes that
one.

## What reads the repository, and what each one needs

A public repository can be read by anyone without a credential. A private one answers
"Repository not found" to every anonymous read. So the question for each reader is whether it
signs in.

| Reader | How it reads today | Once private | Status |
| --- | --- | --- | --- |
| Each VM's deploy fetch: `bench-run deploy` (version 1, and version 2's `deploy <commit>`), or the chain in `cloudbuild-deploy.yaml` | `git fetch upstream main` as `frappe`, over the anonymous HTTPS URL | Needs a credential on the VM | **Owner step:** a read-only deploy key per VM ([below](#install-a-deploy-key-on-a-vm)). No code changes: the fetch names the remote, and the remote's URL and `core.sshCommand` live in the checkout's own git config. bench-run clears every variable it is handed but sets `HOME=/home/frappe`, so git still reads that config |
| The prod pin's read of main's tip, in the build container | `git ls-remote` over the anonymous URL | Needs a credential | **Handled (v1.880.0):** a read token minted by the Cloud Build GitHub connection |
| The prod pin's second read, on the VM under the deploy lock | the same | Needs a credential | **Handled (v1.880.0):** the same token, handed over on the ssh session's standard input |
| The prod check after the restart (`bench-run state`) | reads the bench, not GitHub | Unchanged | Unaffected |
| Cloud Build fetching the build files for every trigger | the 2nd-gen GitHub connection (a GitHub App) | Works with private repositories | **Owner check:** the app's installation must include this repository ([step 5](#the-owners-steps-in-order)) |
| `app-upstream-test`, `app-upstream-prod`, `app-upstream-auto` | fetch only frappe and erpnext release tags from the public `github.com/frappe` repositories | Unchanged | Unaffected. Their build files come through the connection |
| `app-upstream-auto`'s read of main's tip (`main_tip()` in `upstream_auto.py`), used only when the build's `$COMMIT_SHA` is blank | `git ls-remote` over the anonymous URL | Needs a credential | **Handled (v1.880.0):** the same connection read token, asked for by the build's own account |
| `startup_script.sh` | never clones the app | Unchanged | Unaffected |
| A VM built from scratch (`bench get-app`) | anonymous clone | Needs the deploy key | **Owner step**, when it happens: [below](#a-vm-built-from-scratch) |
| TEST rebuilt from prod's snapshots | carries prod's `frappe` home, so prod's deploy key | Works, but with prod's key | **Owner step** after each rebuild: [below](#test-rebuilt-from-prods-snapshots) |
| `deploy-sudo.md`, "Get the files" | `curl` from `raw.githubusercontent.com` | 404 | **Handled (v1.878.0, bench-run 2):** a second way reads the files from the VM's own checkout, which needs the deploy key |
| CI (`ci.yml`) and Release (`release.yml`) | the job's `GITHUB_TOKEN` | Works | Unaffected. **Minutes become billed: owner step** ([below](#actions-minutes-and-billing)) |
| Approvers checking main's tip ([`../WORKFLOW.md`](../WORKFLOW.md)) | `git ls-remote` over HTTPS | Works for members signed in to GitHub | Unaffected for members |
| People's own clones, `gh`, agents | their own GitHub sign-in | Works for members | Unaffected for members; gone for anyone else |
| The running app | reads nothing from GitHub (`design_review/bundle.schema.json`'s `$id` is a name, never fetched) | Unchanged | Unaffected |
| Other repositories' docs, old PR and commit links | links | 404 for anyone outside the organization | Breaks for outsiders only. Nothing functional |
| GitHub Pages, wiki, branch protection, rulesets | none in use (the wiki is empty) | n/a | Nothing to lose |
| Secret scanning and push protection | on, free for a public repository | Need GitHub Secret Protection, paid | **Owner choice** ([below](#what-going-private-changes-for-good)) |

### Pre-flip checklist

Every anonymous read of this repository, with its fix. Tick each before step 4 of
[the owner's steps](#the-owners-steps-in-order). A read that is not on this list and not ticked
breaks on the day of the flip.

- [ ] **Prod VM's fetch:** prod's deploy key is installed, its `ls-remote upstream` printed main's
  tip, and one prod deploy fetched through it ([install](#install-a-deploy-key-on-a-vm)). Every
  fetch of the app on a VM goes through `frappe`'s `upstream` remote, so this one key covers all of
  them:
  - bench-run 2's `deploy <commit>` (`git -C apps/erpnext_enhancements fetch upstream main` inside
    `bench-run`, under the bench's lock);
  - bench-run 1's `deploy`, which makes the same fetch;
  - the chain in `cloudbuild-deploy.yaml` on a VM without bench-run;
  - `deploy-sudo.md`'s private-repository "Get the files" fetch.
- [ ] **TEST VM's fetch:** the same on TEST, with TEST's own key, not a copy of prod's.
- [ ] **Prod pin, both reads:** this PR (v1.880.0) is on main. Once the approval gate is on, a
  pinned prod deploy has passed (step 3).
- [ ] **Automatic update's `main_tip`:** this PR is on main. A run whose log says "the build's
  COMMIT_SHA" never reads GitHub. One that says "main's tip, read from GitHub" has proved the
  signed-in read.
- [ ] **`deploy-sudo.md`, "Get the files":** use its "Once it is private" block (on main since
  v1.878.0), which reads the files from the VM's checkout, not from `raw.githubusercontent.com`.
  It fetches with the VM's deploy key, so it needs the item above first.
- [ ] **Cloud Build's connection:** the Google Cloud Build GitHub App's repository access includes
  `erpnext_enhancements` (step 5 says where to look; check it now too).
- [ ] **CI and Release:** the Team plan and the Actions budget are in place (step 1).
- [ ] **Secret scanning:** buy Secret Protection, or accept that it switches off.
- [ ] **No new reader since this list was made.** On main, run:

  ```powershell
  git grep -nE "github\.com[/:]sapphirefountains/erpnext_enhancements|raw\.githubusercontent\.com/sapphirefountains|api\.github\.com/repos/sapphirefountains" -- ":!*.md"
  ```

  On December 4 it found six lines, all known:
  - `APP_REPO` in `cloudbuild-deploy.yaml` and in `upstream_auto.py` (both read signed in);
  - the `$id` in `design_review/bundle.schema.json` (a name, never fetched);
  - three test files' copies of those URLs. `test_deploy_sudo.py`'s is the runbook's public download
    line, which `deploy-sudo.md` now pairs with one that reads the VM's checkout.

  Anything else is a new reader. It must sign in, through one of the two ways below, before the
  flip.

VMs built later, and TEST rebuilt from prod's snapshots, need nothing before the flip; their
procedures are below and apply when they happen.

## How the VMs and the builds sign in, and why

Two kinds of credential read GitHub once this lands: a deploy key on each VM, and the Cloud Build
connection's read token in the builds.

**The VMs fetch with a read-only deploy key each.** The other way considered was a short-lived
token minted in the deploy build from the Cloud Build GitHub connection and passed to the VM. The
key wins for the fetch:

- **The fetch runs where a token cannot easily go.** `bench-run` runs as `frappe` and drops every
  variable it is handed, and the deploy user's narrowed sudo lets it run `bench-run`'s verbs and
  nothing else. A token would have to reach `frappe`'s git through `bench-run`, which means a new
  `bench-run` installed as root on both VMs, and a token on `frappe`'s side of that boundary. A key
  needs no code change: `bench-run` already fetches the remote by name, as `frappe`, with
  `HOME=/home/frappe`, so the remote's URL and `core.sshCommand` in the checkout's own
  `.git/config` apply.
- **Not only the deploy build fetches.** The automatic upstream job may run `bench-run deploy`, a
  person may run an update by hand, and the "Get the files" step of `deploy-sudo.md` reads the
  checkout. None of those has a token to pass.
- **A deploy key reads one repository and writes nothing.** Revoking it is one click in the
  repository's settings, and a key per VM means TEST's can be revoked without touching prod's.
- **It can be proved before the flip.** A deploy key works on a public repository too, so the VM
  fetches through it for days before anyone changes the visibility.

**The prod pin reads main's tip with a token from the Cloud Build connection.** That check runs in
the build container, which has no SSH key to GitHub and needs none: the trigger's own service
account (`sa-terraform-provisioner`, holding `roles/cloudbuild.admin`, which carries
`cloudbuild.repositories.accessReadToken`) asks the connection for a read token for the trigger's
own repository:

```text
POST https://cloudbuild.googleapis.com/v2/<repository>:accessReadToken   (body {})
```

where `<repository>` is `gcloud builds triggers describe "$TRIGGER_NAME" --region="$LOCATION"
--format='value(repositoryEventConfig.repository)'`. (There is no `gcloud` command for this in
SDK 594; the build calls the API.) The same token then goes to the VM for its second check, as the
one line of the ssh session's standard input. It is never an argument of any program, never in the
build log, never in the ssh command:

- `curl` reads the OAuth header from standard input (`--config -`);
- git gets the token as an extra header through `GIT_CONFIG_COUNT`/`KEY_0`/`VALUE_0`, which are
  environment;
- `printf` is the shell's own, so building the header runs no program with the token in its
  arguments;
- the deploy user's shell reads the line with `read`, uses it for its one `git ls-remote` and
  `unset`s it before anything else runs.

`tests/test_pre_migrate_backup.py` (`ProdPinTests`, `VmPinTests`, `DeployChainRunTests`) runs both
halves with stand-ins that log every program's arguments, and fails if a token shows up in any.

**The automatic update reads main's tip the same way** (`main_tip()` in `upstream_auto.py`), when
its build's `$COMMIT_SHA` is blank. It runs as `sa-upstream-auto-build`, which holds
`roles/cloudbuild.readTokenAccessor` on the connection (`upstream_schedule.tf`), and reads its own
trigger's repository with `roles/cloudbuild.builds.viewer` (`cloudbuild.builds.get` covers a
trigger). Before that account exists the trigger runs as `sa-terraform-provisioner`, which has both.
In Python rather than shell:

- the repository comes from `gcloud builds triggers describe app-upstream-auto
  --format='value(sourceToBuild.repository)'` (a Pub/Sub trigger names its source there, not in
  `repositoryEventConfig`);
- the access token from `gcloud auth print-access-token` is read from its output, never echoed, and
  goes in the `Authorization` header of an in-process `urllib` POST;
- git gets the read token through the same three `GIT_CONFIG_*` variables, handed to that one
  process.

`tests/test_upstream_auto.py` checks every argument it passes and every step's failure. Any failed
step gives a blank tip, which the run reports as ATTENTION.

A failure to get or use the token is a refusal with nothing changed, never a fall-back to an
anonymous read. So a prod deploy that pins while the repository is still public has proved the
token path. Until the shared Terraform apply turns the approval gate on, `_TARGET` is blank, no pin
runs and no token is minted; prod deploys exactly as before, and the VM's fetch with its deploy key
is the only read.

## Install a deploy key on a VM

Once per VM, prod and TEST (the `_VM_NAME`s of `app-deploy-prod` and `app-deploy-test`), by an admin with an account on the VM. Nothing in
it changes the bench, the deploy or the sudo rules. Sign in with your own account:

```powershell
gcloud compute ssh <your-account>@<vm-name> --zone <zone> --tunnel-through-iap
```

Then, on the VM, as `frappe`:

```bash
sudo -iu frappe
A=/home/frappe/frappe-bench/apps/erpnext_enhancements
git -C "$A" remote get-url upstream          # write this down: it is the way back
install -d -m 0700 ~/.ssh
ssh-keygen -t ed25519 -N '' -C "erpnext_enhancements read-only, $(hostname)" -f ~/.ssh/erpnext_enhancements_deploy
cat ~/.ssh/erpnext_enhancements_deploy.pub
```

**Owner:** in GitHub, the repository's *Settings → Deploy keys → Add deploy key*. Title: the VM's
name. Key: the `.pub` line above. Leave **Allow write access unticked.**

Back on the VM, still as `frappe`, pin GitHub's host keys and check them against the fingerprints
GitHub publishes (*GitHub's SSH key fingerprints* in GitHub's docs, and the `ssh_keys` list at
`https://api.github.com/meta`):

```bash
ssh-keyscan -t ed25519,ecdsa,rsa github.com 2>/dev/null > ~/.ssh/known_hosts_github.new
ssh-keygen -lf ~/.ssh/known_hosts_github.new
```

The three lines must show exactly these (as of December 2026):

```text
SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU (ED25519)
SHA256:p2QAMXNIC1TJYWeIOttrVc98/R1BUFWu3/LiyKgUfQM (ECDSA)
SHA256:uNiVztksCsDhcc0u9e8BujQXVUpKZIDTMczCvj3tD2s (RSA)
```

If any differs, stop. Otherwise:

```bash
mv ~/.ssh/known_hosts_github.new ~/.ssh/known_hosts_github && chmod 600 ~/.ssh/known_hosts_github
ssh -i ~/.ssh/erpnext_enhancements_deploy -o IdentitiesOnly=yes \
  -o UserKnownHostsFile=/home/frappe/.ssh/known_hosts_github -o StrictHostKeyChecking=yes -T git@github.com
```

**Check:** it greets the repository by name ("Hi sapphirefountains/erpnext_enhancements! You've
successfully authenticated, but GitHub does not provide shell access."), and exits 1, which is
normal for this command. A greeting with a person's name means a personal key answered instead:
stop. Then point the remote at the key:

```bash
git -C "$A" config core.sshCommand "ssh -i /home/frappe/.ssh/erpnext_enhancements_deploy -o IdentitiesOnly=yes -o UserKnownHostsFile=/home/frappe/.ssh/known_hosts_github -o StrictHostKeyChecking=yes -o BatchMode=yes"
git -C "$A" remote set-url upstream git@github.com:sapphirefountains/erpnext_enhancements.git
git -C "$A" ls-remote upstream refs/heads/main
exit
```

**Check:** `ls-remote` prints main's tip, the same commit as the repository page. Nothing else
changed: no fetch, no checkout.

- **Port 22 blocked?** Prod's egress allows it today. If a VM cannot reach `github.com:22`, use
  GitHub's SSH over 443: add `-o HostName=ssh.github.com -o Port=443` to `core.sshCommand`, and pin
  `[ssh.github.com]:443`'s keys the same way (`ssh-keyscan -p 443 -t ed25519,ecdsa,rsa ssh.github.com`).
- **Way back:** `git -C "$A" remote set-url upstream <the URL you wrote down>` and
  `git -C "$A" config --unset core.sshCommand`. That works only while the repository is public.

### TEST rebuilt from prod's snapshots

A TEST rebuild ([`test-environment.md`](test-environment.md)) copies prod's disks, so TEST comes up
with prod's `frappe` home: prod's private key and prod's remote settings. It would fetch, but with
prod's key, and revoking TEST's access would then cut prod off too. Before step 9 lifts TEST's
lockdown, replace it with TEST's own:

```bash
sudo -iu frappe
rm -f ~/.ssh/erpnext_enhancements_deploy ~/.ssh/erpnext_enhancements_deploy.pub
ssh-keygen -t ed25519 -N '' -C "erpnext_enhancements read-only, $(hostname)" -f ~/.ssh/erpnext_enhancements_deploy
cat ~/.ssh/erpnext_enhancements_deploy.pub
```

**Owner:** add the new key under *Deploy keys* titled with TEST's VM name, and delete the old TEST
entry (its private half is gone). Prod's entry stays. After the lockdown is lifted, run the
`ssh -T` and `ls-remote` checks above on TEST. While the lockdown is on, TEST cannot reach GitHub at
all, so its deploys fail at the fetch either way.

### A VM built from scratch

`bench get-app` clones anonymously. Make the key and `known_hosts_github` first as above, then:

```bash
GIT_SSH_COMMAND="ssh -i /home/frappe/.ssh/erpnext_enhancements_deploy -o IdentitiesOnly=yes -o UserKnownHostsFile=/home/frappe/.ssh/known_hosts_github -o StrictHostKeyChecking=yes" \
  bench get-app git@github.com:sapphirefountains/erpnext_enhancements.git
```

and set `core.sshCommand` in the new checkout as above. Make sure its remote is named `upstream`,
which the deploy fetches.

## Actions minutes and billing

A public repository's Actions minutes are free. A private one's are billed past the plan's included
amount, and **GitHub stops the runs at the included amount when no payment method or budget is
set**, which would block CI on every PR until the month turns.

Figures (GitHub's list prices, December 2026):

- Free organization plan (today's): $12 of included compute a month (2,000 two-core minutes).
- Team plan: $4 per user a month, $18 of included compute (3,000 two-core minutes). Three members:
  $12 a month.
- Two-core Linux runner `ubuntu-latest`: $0.006 a minute. One-vCPU `ubuntu-slim`: $0.002 a
  minute, capped at 15 minutes a job.
- Draft pull requests, required reviewers, rulesets and code owners need Team on a private
  repository. Pull requests here open as drafts until reviewed, so **Free would break that
  workflow.**

What CI uses, measured from the last two weeks of runs (to December 4):

| | Busy week's rate | Two-week average |
| --- | --- | --- |
| Before v1.880.0, all on `ubuntu-latest` | about 10,650 minutes a month, **$64** | about 7,100, **$43** |
| After v1.880.0 (small jobs on `ubuntu-slim`) | about **$47.50** (7,900 two-core equivalent) | about **$31** (5,200) |
| On Team, after the $18 included | about $30 over | about $13 over |

So Team costs about **$25 to $42 a month** all in, for this repository's CI. Set an Actions budget
of $75 to $100 a month with alerts, so a busy month cannot stop CI.

What v1.880.0 changed, and what it did not:

- **Moved to `ubuntu-slim`:** lint, eslint, undefined-names, version-sync, and the secret scan's PR
  range. Each takes a minute or two.
- **Kept on `ubuntu-latest`:** the unit tests (6.5 to 7.5 minutes of steps plus GitHub's closing
  lag, timeout 20; the 15-minute cap would cancel them) and the secret scan's full walk on main and
  nightly (17 minutes after a rule change).
- **Kept:** the concurrency rules. Superseded PR runs are canceled; a run on main never is.
- **Not done, with the reason:**
  - A docs-only path filter: every PR changes `CHANGELOG.md`, which 14 tests read, so it
    would skip almost nothing.
  - Merging the small jobs into one: about $5 a month, against the separate red/green signal each
    gives (the reasons are in `ci.yml`).
  - Skipping the main-push unit tests when the tree equals the PR's tested merge ref: possible
    later, worth about a third of the unit-test minutes.

## The owner's steps, in order

1. **Billing.** Move the organization to Team (three seats) and set an Actions budget of $75 to
   $100 a month with alerts at 75% and 90%. Before the flip; it changes nothing while the repository
   is public.
2. **Deploy keys, proved while public.** On prod and on TEST, follow
   [Install a deploy key on a VM](#install-a-deploy-key-on-a-vm). Then let one deploy run on each
   (any merge to main deploys TEST; prod deploys once approved) and check its log fetched without
   error. The remote now uses the key, so a deploy that works has proved it.
   **Optional proof of the build's read token**, from your own PC, printing no token:

   ```powershell
   $repo = gcloud builds triggers describe app-deploy-prod --region=us-east1 --project erpnext-465317 --format='value(repositoryEventConfig.repository)'
   curl.exe -sS -X POST -H "Authorization: Bearer $(gcloud auth print-access-token)" -H "Content-Type: application/json" -d '{}' "https://cloudbuild.googleapis.com/v2/${repo}:accessReadToken" | python -c "import json,sys; print('token received' if json.load(sys.stdin).get('token') else 'NO TOKEN')"
   ```

   It must print `token received`. For the automatic update's read, run the same two lines with
   `app-upstream-auto` in place of `app-deploy-prod` and `sourceToBuild.repository` in place of
   `repositoryEventConfig.repository`. That proves the connection, from your account, not the
   build account's roles. The build's first signed-in read proves those.
3. **Merge this PR, and watch one prod deploy.** Not before December 10. Once the shared Terraform
   apply has turned the approval gate on, an approved prod build's log shows "📌 … is the tip of
   main", and the VM check passes (no "main has moved past"). That run proved the token path. Before
   that apply there is no pin and nothing to watch beyond a normal deploy.
4. **Flip the visibility.** *Settings → General → Danger Zone → Change repository visibility →
   Make private.* Read the one-way effects below first.
5. **Verify, the same day:**
   - **The connection still reads the repository.** In the organization's *Settings → GitHub Apps →
     Google Cloud Build → Configure*, *Repository access* is "All repositories" or lists
     `erpnext_enhancements`.
   - **A merge deploys both VMs.** Merge something small: TEST deploys at once; approve prod's build
     and check it ends "prod now runs <commit>, the commit that was approved".
   - **CI runs** on that PR, all jobs green, including the `ubuntu-slim` ones.
   - **A release is cut:** the merge's version shows under *Releases*.
   - **The next scheduled upstream run passes** (`app-upstream-auto`, 02:45 Mountain, Monday to
     Thursday): its build log in Cloud Build ends without an error, or with SKIPPED/ATTENTION for a
     reason that is not GitHub. `COMMIT_SHA is blank, and main's tip could not be read from GitHub`
     is GitHub: the signed-in read failed (see the account's roles above).
   - **Secret scanning:** decide whether to buy Secret Protection ([below](#what-going-private-changes-for-good)).
6. **Rollback, if anything above fails:** flip the visibility back to public (same menu). Every
   reader works again at once, the anonymous ones included. Stars and watchers do not come back.

## What going private changes for good

- **Stars and watchers are erased** (5 stars and 1 watcher on December 4) and do not return if the
  repository goes public again.
- **The 7 outside forks stay public** and are cut loose: they keep everything they copied, history
  included, and stop being linked to this repository. Nothing here can change them.
- **Secret scanning and push protection** are free only on public repositories. On a private one
  they need GitHub Secret Protection, $19 per active committer a month. Without it they switch off.
  The CI job "No committed secrets" stays as the gate either way: it covers this app's own
  credential shapes, but it cannot refuse a push before it reaches GitHub the way push protection
  does.
- **Links break for anyone outside the organization:** PRs, commits, files, releases, and links to
  them from other repositories and documents.
