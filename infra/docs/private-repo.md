# Making the repo private

This repository goes from public to private on **December 10, 2026 or later**. Nothing may break:
the prod and TEST deploys, CI, releases and the scheduled framework updates all keep working. This
page lists everything that reads the repository, says what each one needs, and gives the owner's
steps in order. Changing the visibility is the owner's step; nothing in this repository does it.

**The order matters more than the date.** The change that readies the repository (v1.880.0) merges
first, while the repository is still public. Then the shared Terraform apply, then one approved,
pinned prod deploy, and only then the flip. Until that apply no pin runs and no token is made, so
nothing has proved the token path. **The flip waits until the apply is done and one pinned prod
deploy has passed.** If they slip, the flip date moves; the order never does. There are no merges on
December 8 and 9, so the last day to merge the change is December 7.
([The owner's steps](#the-owners-steps-in-order).)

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
| Each VM's deploy fetch: `bench-run deploy` (version 1, and version 2's `deploy <commit>`), or the chain in the deploy script (`infra/deploy/cloudbuild_deploy.sh`, run by `cloudbuild-deploy.yaml`) | `git fetch upstream main` as `frappe`, over the anonymous HTTPS URL | Needs a credential on the VM | **Owner step:** a read-only deploy key per VM ([below](#install-a-deploy-key-on-a-vm)). No code changes: the fetch names the remote, and the remote's URL and `core.sshCommand` live in the checkout's own git config. bench-run clears every variable it is handed but sets `HOME=/home/frappe`, so git still reads that config |
| The prod pin's read of main's tip, in the build container | `git ls-remote` over the anonymous URL | Needs a credential | **Handled (v1.880.0):** a read token minted by the Cloud Build GitHub connection |
| The prod pin's second read, on the VM under the deploy lock | the same | Needs a credential | **Handled (v1.880.0):** the same token, handed over on the ssh session's standard input, and only to a VM whose bench-run is older than version 2 or missing. A VM on bench-run 2 makes no such read and gets no token: bench-run checks main itself after its fetch |
| The prod check after the restart (`bench-run state`) | reads the bench, not GitHub | Unchanged | Unaffected |
| Cloud Build fetching the build files for every trigger, and the app deploys' checkout of their own commit, whose `infra/deploy/cloudbuild_deploy.sh` is the script they run (v1.883.1) | the 2nd-gen GitHub connection (a GitHub App) | Works with private repositories | **Owner check:** the app's installation must include this repository, and is best limited to the repositories Cloud Build builds ([step 3](#the-owners-steps-in-order)) |
| `app-upstream-test`, `app-upstream-prod`, `app-upstream-auto` | fetch only frappe and erpnext release tags from the public `github.com/frappe` repositories | Unchanged | Unaffected. Their build files come through the connection |
| `app-upstream-auto`'s read of main's tip (`main_tip()` in `upstream_auto.py`), used only when the build's `$COMMIT_SHA` is blank | `git ls-remote` over the anonymous URL | Needs a credential | **Handled (v1.880.0):** the same connection read token, asked for by the build's own account |
| `startup_script.sh` | never clones the app | Unchanged | Unaffected |
| A VM built from scratch (`bench get-app`) | anonymous clone | Needs the deploy key | **Owner step**, when it happens: [below](#a-vm-built-from-scratch) |
| TEST rebuilt from prod's snapshots | carries prod's `frappe` home, so prod's deploy key | Works, but with prod's key | **Owner step** after each rebuild: [below](#test-rebuilt-from-prods-snapshots) |
| `deploy-sudo.md`, "Get the files" | `curl` from `raw.githubusercontent.com` | 404 | **Handled (v1.878.0, bench-run 2):** a second way reads the files from the VM's own checkout, which needs the deploy key |
| CI (`ci.yml`, `ci-suites.yml`) and Release (`release.yml`) | the job's `GITHUB_TOKEN` | Works | Unaffected. **Minutes become billed: owner step** ([below](#actions-minutes-and-billing)) |
| Approvers checking main's tip ([`../WORKFLOW.md`](../WORKFLOW.md)) | `git ls-remote` over HTTPS | Works for members signed in to GitHub | Unaffected for members |
| People's own clones, `gh`, agents | their own GitHub sign-in | Works for members | Unaffected for members; gone for anyone else |
| The running app | reads nothing from GitHub (`design_review/bundle.schema.json`'s `$id` is a name, never fetched) | Unchanged | Unaffected |
| Other repositories' docs, old PR and commit links | links | 404 for anyone outside the organization | Breaks for outsiders only. Nothing functional |
| GitHub Pages, wiki, branch protection, rulesets | none in use (the wiki is empty) | n/a | Nothing to lose |
| Secret scanning and push protection | on, free for a public repository | Need GitHub Secret Protection, paid | **Owner choice** ([below](#what-going-private-changes-for-good)) |

### Pre-flip checklist

Every anonymous read of this repository, with its fix. Tick each before step 7 of
[the owner's steps](#the-owners-steps-in-order). A read that is not on this list and not ticked
breaks on the day of the flip.

- [ ] **Prod VM's fetch:** prod's deploy key is installed, its `ls-remote upstream` printed main's
  tip, and one prod deploy fetched through it ([install](#install-a-deploy-key-on-a-vm)). Every
  fetch of the app on a VM goes through `frappe`'s `upstream` remote, so this one key covers all of
  them:
  - bench-run 2's `deploy <commit>` (`git -C apps/erpnext_enhancements fetch upstream main` inside
    `bench-run`, under the bench's lock);
  - bench-run 1's `deploy`, which makes the same fetch;
  - the chain in the deploy script (`infra/deploy/cloudbuild_deploy.sh`) on a VM without bench-run;
  - `deploy-sudo.md`'s private-repository "Get the files" fetch.
- [ ] **TEST VM's fetch:** the same on TEST, with TEST's own key, not a copy of prod's.
- [ ] **Hard precondition: the shared apply is done and one pinned prod deploy has passed**
  (steps 4 to 6). This PR (v1.880.0) is on main. The shared Terraform apply has given
  `app-deploy-prod` its approval gate and `_TARGET=prod`. One approved prod build has then run with
  the pin and passed: its log shows "📌 … is the tip of main" and ends "prod now runs <commit>, the
  commit that was approved". Without both, nothing has used the token, and the flip waits.
- [ ] **Automatic update's `main_tip`:** this PR is on main. A run whose log says "the build's
  COMMIT_SHA" never reads GitHub. One that says "main's tip, read from GitHub" has proved the
  signed-in read.
- [ ] **`deploy-sudo.md`, "Get the files":** use its "Once it is private" block (on main since
  v1.878.0), which reads the files from the VM's checkout, not from `raw.githubusercontent.com`.
  It fetches with the VM's deploy key, so it needs the item above first.
- [ ] **Cloud Build's connection:** the Google Cloud Build GitHub App's repository access includes
  `erpnext_enhancements`, and is limited to the repositories Cloud Build builds (step 3).
- [ ] **CI and Release:** v1.927.1 is on main. The owner picked [our own runners](#our-own-runners)
  (step 1). If they are not proven by the flip day, the owner knows what happens when the $12 runs
  out ([If the runners are not ready at the flip](#if-the-runners-are-not-ready-at-the-flip)).
- [ ] **Secret scanning:** buy Secret Protection, or accept that it switches off.
- [ ] **No new reader since this list was made.** On main, run:

  ```powershell
  git grep -nE "github\.com[/:]sapphirefountains/erpnext_enhancements|raw\.githubusercontent\.com/sapphirefountains|api\.github\.com/repos/sapphirefountains" -- ":!*.md"
  ```

  On December 4 it found six lines, all known:
  - `APP_REPO` in `infra/deploy/cloudbuild_deploy.sh` (in `cloudbuild-deploy.yaml` until v1.883.1)
    and in `upstream_auto.py` (both read signed in);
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
one line of the ssh session's standard input, but only to a VM that makes that check. A VM on
bench-run 2 does not: bench-run checks main against the commit itself, after its fetch and under
the bench's lock, which is later than the VM's check and makes it needless. So the build first asks
the VM which bench-run it has, in an ssh session of its own that sends nothing, and sends the token
only to a VM older than version 2 or without bench-run. An answer it cannot read is a refusal with
nothing changed. The token is never an argument of any program, never in the build log, never in
the ssh command:

- `curl` reads the OAuth header from standard input (`--config -`);
- git gets the token as an extra header through `GIT_CONFIG_COUNT`/`KEY_0`/`VALUE_0`, which are
  environment;
- `printf` is the shell's own, so building the header runs no program with the token in its
  arguments;
- the deploy user's shell reads the line with `read`, uses it for its one `git ls-remote` and
  `unset`s it before anything else runs.

Each step of getting the token names itself when it fails, with the tool's own error above that
line: reading the trigger's repository, the access token, the `accessReadToken` call, and reading
the token out of the answer. On the VM, a token that was refused or never arrived reads differently
from main having moved. The first means fix the token path, and approving another build would only
be refused the same way. The second means approve the newest build.

`tests/test_pre_migrate_backup.py` (`ProdPinTests`, `VmProbeTests`, `VmPinTests`,
`DeployChainRunTests`) runs both halves with stand-ins that log every program's arguments, and fails
if a token shows up in any.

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
step gives a blank tip, which the run reports as ATTENTION, and the run's log names the step:
"main's tip could not be read from GitHub: <step> exited 1", or "raised HTTPError (HTTP 403)". The
line carries an exit code or an exception's type, never a command's output, because the access
token step's output is the token.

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
amount. **On 2026-12-15 the owner decided the organization stays on GitHub Free** and will not pay
for Team. Everything below is measured against that.

### What GitHub Free gives a private repository

From GitHub's billing pages ("GitHub Actions billing", "Actions runner pricing", "GitHub-hosted
runners" and "Actions limits" on docs.github.com, read 2026-12-15):

- **$12 of included compute a month** for an organization on Free ($18 on Team). It is a dollar
  amount, not a count of minutes. Each minute deducts its runner's price:
  - `ubuntu-latest` (Linux 2-core, `actions_linux`): $0.006 a minute, so $12 is 2,000 minutes.
  - `ubuntu-slim` (Linux 1-core, `actions_linux_slim`): $0.002 a minute.
- **Each job is rounded up to whole minutes.** A 10-second job costs a full minute. The per-job
  ceiling reproduced the billed totals within 2% on 2026-12-08 and 12-09.
- **With no payment method on file, usage is blocked once the $12 is used.** It resets at the start
  of the next billing cycle. CI then stops for every PR until the month turns. Deploys do not stop:
  they run in Cloud Build, not Actions.
- `ubuntu-slim` jobs end at 15 minutes. Public repositories run standard runners free. A workflow
  file over 500 KB starts no runs.
- Branch protection, required reviewers, rulesets and code owners need Team on a private
  repository. On Free they stop being enforced at the flip.
- **Draft pull requests keep working.** GitHub made them available in every repository, private
  ones on Free included, on 2025-05-01
  ([changelog](https://blog.github.com/changelog/2025-05-01-draft-pull-requests-are-now-available-in-all-repositories/),
  read 2026-12-15). Until v1.929.1 this page said they needed Team.
  - Pull requests still open as drafts until reviewed, with `gh pr create --draft`, before and
    after the flip. The `[DRAFT] ` title prefix this page used to ask for after the flip is not
    needed.
  - **A pull request whose title starts with `[DRAFT]` is still never merged.** The merger checks
    it, in case one was opened that way.

### What CI uses (measured 2026-12-15)

Billed usage for this repository, from the organization's billing API:

| Period | `ubuntu-latest` | `ubuntu-slim` | Gross |
| --- | --- | --- | --- |
| November 2026 | 8,174 min | none | $49.04 |
| December 1-15 | 5,103 min | 1,877 min | $34.37 |

Every run since November 15, job by job (`gh api .../actions/runs/<id>/jobs`). Costs are for one
week, December 8-14, after v1.880.0 moved the small jobs to slim:

| Run | Runs that week | Cost per run | Biggest job |
| --- | --- | --- | --- |
| PR push | 160 (43 canceled as superseded) | $0.067 | unit tests, 8.8 billed min on `ubuntu-latest` = $0.053 |
| Merge to main | 49 | $0.077 | unit tests again, 10.3 min = $0.062 |
| Release | 49 | $0.006 | |
| Nightly secret walk | 6 | $0.006 | |

- **That week was $14.90, a pace of about $64 a month.** Weeks 47 to 50 averaged 118 PR runs and
  30 merges a week, about $45 a month.
- **Each PR branch got 3 runs on average.** Each push to a PR, including every renumber after main
  moves, runs every job.
- **`ubuntu-slim` is 3 to 4 times slower than public `ubuntu-latest`.** Lint took 12s there and 44s
  on slim; the secret scan's PR range took 38s and 121s. Slim saves money only on a job that stays
  under a minute or two. The unit tests on slim would cost about the same and hit the 15-minute
  cap.
- **The unit-test job is real work, not setup.** Of 573 seconds, setup takes 11. The 27 heaviest
  of its 611 steps take 319 seconds, and the 549 steps under two seconds take 138.
- **Main re-ran a test that had already passed.** In 88 of 91 merges (December 1-14), the PR's last
  run had been created after main's previous commit landed. That run had tested the very tree
  that merged.

### What v1.927.1 changes

- **A merge to main skips the unit tests, F821 and eslint when its PR's run already passed on the
  same tree.**
  - The PR's unit-test job prints the tree it checked out (a "Tested tree" notice).
  - On the push to main, the `merge-tested` job runs `scripts/ci_merge_tested.py`. The script
    reads that notice back and compares trees, byte for byte, never by timing.
  - Only the newest PR run that tested the merged tree counts, and any doubt runs the tests:
    - a different tree, or a newer run of the same tree that failed;
    - a failed or skipped job;
    - a direct push;
    - an API error, or an answer of an unexpected shape.
  - `ci-suites.yml` asks the same question of its own run, with its own `merge-tested` job.
  - Version-sync and the full-history secret scan still run on every push to main.
  - `tests/test_ci_merge_tested.py` holds the script and the wiring.
- **The advisory `ruff check` moved into the F821 job.** It is a step run with `--exit-zero`, so it
  can never fail that job, and its output goes to the log only. Before, it was its own job, one more billed minute a run.
- **Release runs on `ubuntu-slim`.** It checks out shallow and asks the remote for the tag
  (`git ls-remote`) instead of fetching all history.
- **Small jobs have a `timeout-minutes`** of 5 or 10, so a hung job costs minutes, not the
  15-minute cap.
- **Kept:** the concurrency rules, every check on every PR push, the secret scan as it was, and the
  unit tests and full secret walk on `ubuntu-latest`.
- **Not done, with the reason:**
  - A `paths-ignore` for docs-only changes. Every PR bumps `__init__.py` and `package.json`, so no
    PR is docs-only. A workflow skipped by a path filter would also leave the required checks
    pending while branch protection still applies.
  - Moving the unit tests to slim saves nothing; see above.
  - A delay before canceling superseded runs: one of two minutes would have saved $0.13 to $0.40
    in two weeks.

### The result, and why it still does not fit

**Since v1.926.1 the unit tests are two jobs.** `ci.yml`'s "Standalone unit tests" and
`ci-suites.yml`'s "part 2" were split to stay under GitHub's 500 KB limit. Each half is rounded up
on its own and repeats the setup. On the split's first four runs the two halves billed 10 to 13
minutes together, against about 9 for the single job: roughly 2 minutes, $0.012, more a run. That
is an estimate from four runs; the figures below include it.

A month at each pace, in dollars of compute:

| | December 8-14 pace (686 PR runs, 210 merges) | Weeks 47-50 average (505, 129) |
| --- | --- | --- |
| Measured, one unit-test job | $64 | $45 |
| On main today, two unit-test jobs | about $75 | about $52 |
| After v1.927.1 | **about $57**: the $12 runs out about day 6 | **about $41**: about day 9 |
| Plus unit tests on a PR only once it is labeled ready (about 1.2 runs a PR) | about $29 | about $19 |
| Plus unit tests off the PR path, nightly on main instead | about $14 | about $10 |

- **The PR runs are the cost.** After v1.927.1, a PR push costs about $0.077, and $0.065 of that
  is the unit tests. A merge costs about $0.017.
- **Per merged PR, about $0.27 to $0.32.** $12 covers about 37 to 44 merged PRs a month, or 28 to
  33 with a quarter in reserve. December ran 30 to 49 a week.
- **Even one unit-test run per merged PR, with nothing else, costs about $14 at December's pace.**
  No trim of the workflows keeps the bench-free suites on every PR within $12 at that volume.

The four ways the owner weighed first (the pick is [Our own runners](#our-own-runners), below):

1. **Keep the suites on every PR push and let CI stop when the $12 is used.** About day 6 at
   December's pace, later in a quiet month. Merges and deploys go on without CI until the month
   turns.
2. **Take the unit suites off the per-push PR path.** Run them nightly on main and on any merge
   its PR did not test. PRs keep version-sync, F821, eslint and the secret scan. About $10 to $14
   a month: it fits only at the average pace, without much room.
3. **Add a payment method on Free with a budget**, for example $50 with alerts. GitHub then bills
   use past $12, about $29 to $45 a month at these paces. That is about $6 a month less than
   Team, which charges $12 for three seats and gives only $6 more included compute.
4. **Make the suites cheaper.** A follow-up could, for example, have the repository-wide AST scans
   share one parse, or run independent heavy suites in parallel on the two cores. It would reduce
   every option above; nothing is estimated yet.

### Our own runners

**The owner's pick, 2026-12-15:** the heavy jobs run on the organization's own ephemeral runners,
in a Google Cloud project of their own, and the small jobs stay on GitHub's $12. Deploys stay on
Cloud Build with the approval gate. The runners themselves, their Terraform and their setup come
in their own pull request.

- **What moves:** the two unit-test jobs (`ci.yml` "Standalone unit tests" and `ci-suites.yml`
  "part 2") and the secret scan on pull requests and merges. The nightly full walk probably stays
  on GitHub's runners: a scheduled run's payload may carry no repository, and the guard then reads
  it as public. It costs about $0.006 a run, under $0.20 a month. What stays on GitHub, that walk
  included, costs about $6 to $8 a month at these paces, inside the $12. The $12 is shared by every
  private repository in the organization, though.
- **Self-hosted runner minutes are free today.** GitHub announced a platform charge of $0.002 a
  minute for self-hosted runners in private repositories, then postponed it with no new date (read
  2026-12-15). If it starts, it adds about $14 to $19 a month at these paces.
- **The switch is one repository variable, `CI_RUNNER_LABEL`**, in *Settings → Secrets and
  variables → Actions → Variables*. Absent or empty, the jobs run on GitHub's runners, as today.
  Set to the runners' label, the three jobs run there.
- **The variable does nothing while the repository is public.** Each job reads
  `(github.event.repository.private && vars.CI_RUNNER_LABEL) || ...`. GitHub says self-hosted
  runners "should almost never be used for public repositories", because anyone can open a pull
  request there and run code on the runner. This guard stops an **accident on `main`**: the
  variable set before the flip changes nothing.
- **The guard is not a control against a pull request.** A `pull_request` run uses the pull
  request's own copy of the workflow file, and of the test that holds the guard, so a pull request
  can write `runs-on:` with the runners' label outright. `github.event.repository` is the base
  repository and cannot be faked from a fork, but it does not need to be. What keeps other people's
  code off the runners is GitHub's settings and the runners' own checks
  (`infra/ci-runners/README.md`, "What keeps other people's code off these VMs"):
  - the Default runner group's *Allow public repositories* is off, so GitHub gives the runners no
    job from a public repository, whoever asks;
  - *Run workflows from fork pull requests* is off for private repositories;
  - the runners' reconciler makes VMs only for its `github_repos`, only while GitHub says each is
    private now, and only for jobs whose `runs-on` is exactly the label. This repository joins
    `github_repos` only after the flip.
- **Set it only after the flip,** once the runners have run a job for a scratch private repository
  in the organization. Never before.
- **To turn it off,** delete the variable or empty it. The next run uses GitHub's runners. A job
  that was already waiting for the label waits up to 24 hours and then fails: cancel it and re-run.
  Do the same if the runners are down and jobs sit queued.
- `tests/test_ci_runner_switch.py` holds the three jobs on `main` to that expression and evaluates
  it. It also checks that every other job stays on a GitHub-hosted runner, and that no workflow that
  can write (Release) reads the variable.

### If the runners are not ready at the flip

The flip is the owner's click, on December 17 or later. Until the variable is set, every job runs on
GitHub's runners, billed against the $12.

- **How long the $12 lasts.** At December 8-14's pace, CI costs about $1.90 a day, so $12 lasts
  about 6 days. At the weeks 47-50 average, it costs about $1.40 a day, so $12 lasts about 8½ days.
  From a flip on December 17, CI stops about December 23 at the busy pace, or about December 25 at
  the average.
- **That assumes the whole $12 is left.** Other private repositories in the organization draw on
  it too. Check what is left on the flip day: organization *Settings → Billing and licensing →
  Usage*.
- **Once it is used, every check on every PR stops** until the billing cycle turns, including
  version-sync and the small jobs. Merges still deploy: TEST at once, prod once approved. On Free
  nothing stops a merge without checks, so the merger has to.

What to do then, first choice first:

1. **Turn the runners on, if they are proven by then.** Set `CI_RUNNER_LABEL`; the unit tests and
   the secret scan leave the $12 at once. The small jobs stay stopped until the cycle turns.
   Before each merge, check by hand what version-sync checks: `__version__` in
   `erpnext_enhancements/__init__.py`, `"version"` in `package.json`, and the top CHANGELOG section
   agree.
2. **Or add a payment method with a budget, for the gap.** In organization *Settings → Billing and
   licensing*, add the card, then set a budget for Actions that stops usage when it is reached. At
   about $1.90 a day, $15 covers December 23 to 31. Once the runners take over, remove the card or
   set the budget to $0.
3. **Or merge only what was tested locally.** Run the suites for the files the PR touches
   (`python -m unittest erpnext_enhancements.tests.<suite>`, or the `run-tests` skill), plus the
   version check above. Check TEST before approving prod, as always.

Flipping back to public to get CI back is not one of these: that is the rollback for a broken
deploy path (step 10), and it exposes the repository again.

## The owner's steps, in order

Steps 1 to 6 happen while the repository is public, and each proves something before the flip
depends on it. Step 7 is the flip itself. It waits until steps 5 and 6 are done.

1. **Billing.** The organization stays on GitHub Free (the owner's decision, 2026-12-15), and the
   heavy CI jobs move to [our own runners](#our-own-runners) (the owner's pick, the same day).
   Without a payment method, Actions stops for the rest of the cycle once the $12 is used, so read
   [If the runners are not ready at the flip](#if-the-runners-are-not-ready-at-the-flip) before
   the flip. Nothing changes while the repository is public.
2. **Deploy keys, proved while public.** On prod and on TEST, follow
   [Install a deploy key on a VM](#install-a-deploy-key-on-a-vm). Then let one deploy run on each
   (any merge to main deploys TEST; prod deploys on each merge until the shared apply, and once
   approved after it) and check its log fetched without error. The remote now uses the key, so a
   deploy that works has proved it.
   **Optional proof of the build's read token**, from your own PC, printing no token:

   ```powershell
   $repo = gcloud builds triggers describe app-deploy-prod --region=us-east1 --project erpnext-465317 --format='value(repositoryEventConfig.repository)'
   curl.exe -sS -X POST -H "Authorization: Bearer $(gcloud auth print-access-token)" -H "Content-Type: application/json" -d '{}' "https://cloudbuild.googleapis.com/v2/${repo}:accessReadToken" | python -c "import json,sys; print('token received' if json.load(sys.stdin).get('token') else 'NO TOKEN')"
   ```

   It must print `token received`. For the automatic update's read, run the same two lines with
   `app-upstream-auto` in place of `app-deploy-prod` and `sourceToBuild.repository` in place of
   `repositoryEventConfig.repository`. That proves the connection, from your account, not the
   build account's roles. The build's first signed-in read proves those.
3. **Limit the Cloud Build GitHub App to selected repositories** (recommended). The builds' read
   token comes from the Google Cloud Build GitHub App's installation on the organization. Google's
   documentation does not say whether a token asked for one repository is limited to it. With the
   installation limited to the repositories Cloud Build builds, a token that leaked could read only
   those. In the organization's *Settings → GitHub Apps → Google Cloud Build → Configure*, set
   *Repository access* to *Only select repositories* and include `erpnext_enhancements`. First list
   what the triggers build, in every Google Cloud project with a connection to this organization:
   a repository left out stops building. For this project:

   ```powershell
   gcloud builds triggers list --region=us-east1 --project erpnext-465317 --format="value(name,repositoryEventConfig.repository,sourceToBuild.repository)"
   ```

4. **Merge this PR while the repository is public.** Any day before the flip. There are no merges
   on December 8 and 9, so December 7 is the last day. Merging changes nothing a person can see:
   until the shared apply, `_TARGET` is blank, no pin runs, no token is made, and prod deploys as
   before.
5. **The shared Terraform apply.** Run it the usual way ([`../WORKFLOW.md`](../WORKFLOW.md)). It
   gives `app-deploy-prod` its approval gate and `_TARGET=prod` (v1.877.0). From then on a merge
   deploys TEST at once and prod only once approved, and every prod build pins.
6. **One approved, pinned prod deploy.** After a merge, check TEST, then approve the newest waiting
   `app-deploy-prod` build ([`../WORKFLOW.md`](../WORKFLOW.md), "Approving a prod deploy"). Its log
   must show, in order:
   - "📌 <commit> is the tip of main": the build's own read with the token worked;
   - either "📌 <VM> has bench-run 2 or later, … this build sends the VM no token", or "📌 <VM> has
     no bench-run 2, so it checks main itself before the deploy, with the read token this build
     sends it" and then no refusal (the token also worked on the VM);
   - at the end, "prod now runs <commit>, the commit that was approved".

   That run proved the token path while the repository is still public. A refusal names the step
   that failed: fix it ([If the token path breaks](#if-the-token-path-breaks)) and repeat this step.
   **Do not go on to step 7 until steps 5 and 6 are done.**
7. **Flip the visibility.** *Settings → General → Danger Zone → Change repository visibility →
   Make private.* Read the one-way effects below first.
8. **Verify, the same day:**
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
   - **Our own runners, once proven** on a scratch private repository: add this repository to the
     runners' `github_repos` and to their GitHub App's installation, then set `CI_RUNNER_LABEL`
     ([Our own runners](#our-own-runners); `infra/ci-runners/README.md`, step 12). The next PR's
     unit tests and secret scan should show the runner's name in their log. Not before the flip.
9. **If a prod build cannot get or use the token** after the flip: see
   [If the token path breaks](#if-the-token-path-breaks).
10. **Rollback, if anything above fails:** flip the visibility back to public (same menu). Every
    reader works again at once, the anonymous ones included. Stars and watchers do not come back.
    If the runners are on, first, before the flip back:
    - delete the `CI_RUNNER_LABEL` repository variable;
    - pause the runners' schedule:
      `gcloud scheduler jobs pause ci-reconcile --location=us-east1 --project=<runners-project>`;
    - take this repository out of the runners' `github_repos` and apply, and out of their App's
      installation (`infra/ci-runners/README.md`, "If this repository is made public again").

    A run re-run after the flip back carries its old payload, which still says private.

## If the token path breaks

A prod build that cannot get or use the read token refuses with nothing changed, and names where it
stopped:

- in the build, "could not get a read token for this trigger's repository, so the tip of main
  cannot be read: <step>", or "could not read the tip of main from … with the read token". The
  tool's own error is just above that line;
- on a VM older than bench-run 2, "could not read the tip of main from GitHub on this VM with the
  read token this build sent".

Neither means main has moved, so approving another build is refused the same way. Run the trigger
once more, since a single request can fail. If it fails the same way, take one of these:

1. **Deploy unpinned for now: blank `_TARGET`.** In the Cloud console, *Cloud Build → Triggers →
   app-deploy-prod → Edit → Substitution variables*, clear `_TARGET`, save, and run the trigger. With
   `_TARGET` blank no pin runs and no token is made, so prod deploys main the way it did before the
   pin. The VM still fetches with its deploy key, which does not depend on the token. The approval
   gate is a setting of the trigger, not of `_TARGET`, so builds still wait for approval. What is
   lost is the check that the approved build is still main's tip, so compare the build's
   `SHORT_SHA` with main's tip by hand before you approve ([`../WORKFLOW.md`](../WORKFLOW.md)). The
   next shared Terraform apply sets `_TARGET=prod` again, so fix the token path before that.
2. **Flip the repository back to public** (step 10). Every reader works again at once, the pin's
   included.

Where to look, by the step the build names:

- **Reading the trigger's repository:** the trigger's account cannot read its own trigger, or the
  trigger no longer names a repository of the connection.
- **The access token:** the build's account has no credentials in the build.
- **The `accessReadToken` call:** curl's line gives the HTTP status. A 403 means the account lacks
  `cloudbuild.repositories.accessReadToken` on the connection. It can also mean the GitHub App's
  installation no longer includes this repository (step 3). A 404 means the repository resource is
  wrong.
- **On the VM:** the build read main with the same token moments earlier, so look first at the
  VM's own route to GitHub.

The automatic update (`app-upstream-auto`) reads main only when its `$COMMIT_SHA` is blank. A failed
read there ends the night ATTENTION, and its log names the step the same way
("main's tip could not be read from GitHub: …"). There is nothing to blank there: while it cannot
read main, it updates nothing.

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
