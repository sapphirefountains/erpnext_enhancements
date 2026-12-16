# CI runners: one-job VMs in a Google Cloud project of their own

The owner's pick on 2026-12-15: when this repository is private, its heavy CI jobs run on the
organization's own ephemeral runners instead of GitHub's metered ones. Those jobs are the two unit-test
jobs and the secret scan. The small jobs stay on GitHub Free's $12, and deploys stay on Cloud Build with
the approval gate.

This directory is the runners: Terraform for their project, and a small reconciler that starts a VM for
each queued job. The switch that points CI at them is the `CI_RUNNER_LABEL` repository variable
(v1.929.1). It is set **after the flip**, once the runners are proven on a scratch private repository,
and this repository joins `github_repos` at the same time, not before.
[`../docs/private-repo.md`](../docs/private-repo.md), "Our own runners", has the switch and what to do
if the runners are not ready at the flip.

**Status: never applied.** Nothing here has run against Google Cloud or GitHub. The tests check the
code's logic and the Terraform's shape (`tests/test_ci_runners.py`), and `terraform validate` passes.
The [owner's steps](#the-owners-steps-in-order) end with a proof on a scratch private repository
before the switch.

## How it works

```
GitHub: a PR push queues "Standalone unit tests" for runs-on: gcp-ci
   │
Cloud Scheduler, every minute ──OIDC──▶ Cloud Run: ci-reconciler (internal only, one at a time)
   │  1. reads the GitHub App key from Secret Manager, gets a 1-hour token (Actions and Metadata
   │     read, runners write)
   │  2. asks GitHub whether each watched repository is private NOW; skips (and alerts on) any that
   │     is not; counts jobs queued for exactly gcp-ci; lists our runners and our VMs
   │  3. asks the circuit breaker whether VMs may be made (see "When it alerts")
   │  4. for each job nobody is booting for: asks GitHub for a single-use JIT config, then creates a VM
   ▼
Spot VM ci-runner-…: Ubuntu 26.04, no service account, no SSH, nothing allowed in
   │  startup.sh installs docker, git and the pinned runner (checksum checked), runs ONE job,
   │  then powers off
   ▼
the next pass deletes the stopped VM; Compute deletes any VM after 75 minutes regardless
```

With nothing queued there is nothing running: it scales to zero. A job waits about 2 to 3 minutes for
its VM: up to a minute for the next pass, then boot, packages and the runner download.

## Why Spot VMs, not Cloud Run worker pools

Google's tutorial runs GitHub runners on Cloud Run worker pools. It does not fit these jobs:

- **The unit tests need Docker and root.** The "Deploy account sudo rules" step starts a `debian:12`
  container, and with `REQUIRE_DEPLOY_SUDO_TOOLS=1` a missing docker is a failure, not a skip. Several
  steps run `sudo apt-get install`. Cloud Run has no Docker daemon, and the runner image runs as a
  non-root user.
- **The tutorial's registration is weak.** It hands the runner container a classic token with `repo`
  scope as an environment variable, so any job could read it. Its autoscaler can scale a worker down
  in the middle of a job.

A Spot VM is a whole machine, like GitHub's own runner: Docker, root, `apt-get`. It costs about 40% of
an on-demand VM, and Google may take it back mid-job, which fails that job and needs a re-run. Set
`provisioning_model = "STANDARD"` if that happens often.

## Security

- **A project of its own.** The ERPNext project holds production; these VMs run code from every pull
  request. The runners' project has no role in the ERPNext project and the ERPNext project has none in
  it. `variables.tf` refuses the ERPNext project's ID, and the state lives in a bucket in the runners'
  project.
- **The VMs have no service account.** A job can reach no Google Cloud API, so the worst a job can do
  on its VM is what it could do on GitHub's runner. Each VM runs one job and is deleted, so nothing
  carries from one job to the next.
- **Nothing reaches the VMs.** Their network allows no ingress. Project-wide SSH keys are blocked, and
  OS Login is on with nobody granted it. A runner opens its own connection out to GitHub.
- **The reconciler's role is narrow.** It can create, list and delete VMs in this project, use the
  runners' subnet, read one secret and keep one object in its own bucket. It cannot attach a service
  account to a VM, change a firewall or grant a role. Cloud Run takes calls only from inside the
  project and only from Cloud Scheduler's identity.

### What keeps other people's code off these VMs

GitHub says self-hosted runners "should almost never be used for public repositories". A runner takes
**any** queued job its runner group serves whose labels match; nothing on our side picks the job. So
the controls are GitHub's settings, and the owner checks them in [step 6](#the-owners-steps-in-order):

1. **The Default runner group does not serve public repositories.** *Organization settings → Actions →
   Runner groups → Default*: *Allow public repositories* is off. That is GitHub's default. With it
   off, GitHub never gives these runners a job from a public repository, whoever writes
   `runs-on: gcp-ci`. GitHub Free has only this group and cannot narrow it to one repository, so any
   private repository of the organization could ask for `gcp-ci`.
2. **Fork pull requests run nothing in private repositories.** *Organization settings → Actions →
   General → Fork pull request workflows in private repositories*: *Run workflows from fork pull
   requests* is off, and the same on this repository's own Actions settings. If the plan does not
   show that setting, turn off forking of private repositories instead (*Organization settings →
   Member privileges → Repository forking*).
3. **The reconciler makes VMs only for what it should.** Only for `github_repos`; only while GitHub
   says each is private, read from the repository on every pass and never from a run's payload, which
   a re-run carries over from the day it ran; and only for jobs whose `runs-on` is exactly `gcp-ci`.
   A repository that is not private is skipped and raises the alert. This limits cost and noise. It
   is not access control: a VM made for one job can be taken by another job that matches.
4. **This repository joins `github_repos`, and `CI_RUNNER_LABEL` is set, only after the flip**
   (step 12). If it is ever made public again, both are undone first
   ([Turning it off](#turning-it-off)).

The guard in the workflows, `github.event.repository.private && vars.CI_RUNNER_LABEL`, and the test
that holds it (`tests/test_ci_runner_switch.py`) stop an **accident on `main`**: the variable set
while the repository is public does nothing. They are not a control against a pull request. A
`pull_request` run uses the pull request's own copy of the workflow file, and of the test, so a pull
request can write `runs-on: gcp-ci` outright. `github.event.repository` itself is the base repository
and cannot be faked from a fork, but it does not need to be. Items 1 to 3 are what hold then.

## The registration secret

The long-lived secret is the **GitHub App's private key**:

- It lives in one Secret Manager secret, `github-app-private-key`, in the runners' project.
- Terraform creates the secret empty. The owner adds the key from the `.pem` file GitHub downloads,
  then deletes the file.
- It is never in this repository (`.gitignore` covers `*.private-key.pem`), in Terraform state, in a
  chat or in a log.
- Only the reconciler's service account can read it.

From the key the reconciler makes shorter credentials:

- **A JWT**, valid nine minutes.
- **An installation token**, valid an hour and narrowed to three permissions: Actions read, Metadata
  read (to see whether a repository is private) and the organization's self-hosted runners.
- **A JIT config for each VM**, single-use, made for that VM's name alone. It sits in the VM's metadata
  until the runner spends it at registration, minutes later. It may also appear in this project's own
  audit log of the VM's creation; only the project's owners can read that.

The reconciler logs counts, VM names and repository names only. The tests run whole passes with
marked fakes, one where Compute echoes the JIT config back in an error, and check nothing printed
contains them. `startup.sh` never prints the JIT config and never runs with `set -x`.

**Rotating the key:**

1. In the App's settings, generate a new private key.
2. Add it as a new secret version.
3. Delete the old key in GitHub.
4. Disable the old version: `gcloud secrets versions disable <n> --secret=github-app-private-key`.

The reconciler takes the newest version the next time it needs a token, within the hour.

## Patching and runner versions

- **The VMs need no patching in place.** Each boots the newest image in the `ubuntu-2604-lts-amd64`
  family, which Canonical republishes with security fixes. It installs today's packages, runs one job
  and is deleted within 75 minutes.
- **The runner version is pinned**: `runner_version` and `runner_sha256` in `variables.tf`. The VM
  refuses a download whose checksum differs. Bump both monthly in a PR, from the release notes at
  https://github.com/actions/runner/releases, which list each file's SHA-256, then apply.
- **The pin cannot stop a forced update, so keep it current.** If GitHub requires a newer runner
  than the pinned one, the runner downloads GitHub's release itself before its job, over TLS from
  GitHub, without our checksum. The runner's `--disableupdate` cannot prevent that here: it is a
  flag of `config.sh`, which a JIT runner never runs, and `run.sh` accepts only `--jitconfig`,
  `--once` and `--startuptype` (actions/runner v2.339.0, `src/Runner.Listener/CommandSettings.cs`).
  GitHub's API for JIT configs has no such field either.
- **The reconciler image**: rebuild and push it monthly (owner step 9). Its base is pinned by digest
  in `reconciler/Dockerfile`, and `reconciler/requirements.txt` pins cryptography and its two
  dependencies by hash; bump both in the same PR, then apply with the new image's digest.

## Cost

These figures use the paces in [`../docs/private-repo.md`](../docs/private-repo.md):

| | Dec 8-14 pace | Weeks 47-50 average |
| --- | --- | --- |
| Jobs a month on these runners | about 2,300 | about 1,700 |
| VM hours (job plus about 2.5 minutes of boot) | about 225 | about 165 |
| Spot e2-standard-2 at $0.0402/hour (us-east1, read 2026-12-15) | about $9.00 | about $6.60 |
| Ephemeral IPs and 30 GB boot disks | about $1.50 | about $1.10 |
| Reconciler: Cloud Run, Scheduler, Secret Manager, Artifact Registry, its state bucket, the alert | under $0.50 | under $0.50 |
| **Total** | **about $11** | **about $8** |

- `provisioning_model = "STANDARD"` makes it about $18 and $13.
- These jobs cost about $50 a month at the busy pace on GitHub's metered runners.
- **GitHub postponed its $0.002 a minute charge for self-hosted runners, with no new date.** If it
  starts, add about $14 to $19 a month: the minutes GitHub bills these jobs today, at $0.002.
- `max_runners` caps how many VMs run at once. The budget alert (owner step 3) only warns; it does not
  stop spending. The circuit breaker does stop the one runaway this design has: VMs that boot and
  never take a job ([When it alerts](#when-it-alerts)).

## The owner's steps, in order

All of these are the owner's. Nothing in this repository makes them.

1. **Create the project.** Console → *New project*, for example `sf-ci-runners`. Use a new project,
   not the ERPNext project.
2. **Link billing.** *Billing → Link a billing account*, the same account as the ERPNext project.
3. **Set a budget alert.** *Billing → Budgets & alerts → Create budget*:
   - scope: this project only;
   - $25 a month;
   - alerts at 50%, 90% and 100%.
4. **Create the state bucket**, in the new project:

   ```powershell
   gcloud storage buckets create gs://<project>-tfstate --project=<project> --location=us-east1 --uniform-bucket-level-access --public-access-prevention
   ```

   ```powershell
   gcloud storage buckets update gs://<project>-tfstate --versioning
   ```

5. **IAM and policies.**
   - As the project's creator you are its Owner, and nobody else needs a role.
   - Check the organization policies on the new project:
     `gcloud resource-manager org-policies list --project=<project>`.
   - If `compute.vmExternalIpAccess` is enforced, set `use_cloud_nat = true`.
   - Optional: disable the Compute Engine default service account once it exists. This design never
     uses it.
6. **Check GitHub's settings: these are the controls** ([What keeps other people's code off these
   VMs](#what-keeps-other-peoples-code-off-these-vms)).
   - *Organization settings → Actions → Runner groups → Default*: **Allow public repositories is off.**
   - *Organization settings → Actions → General → Fork pull request workflows in private
     repositories*: **Run workflows from fork pull requests is off.** The same on this repository's
     *Settings → Actions → General*. If the plan does not show the setting, turn off forking of
     private repositories (*Organization settings → Member privileges → Repository forking*).
7. **Create the GitHub App.** *Organization settings → Developer settings → GitHub Apps → New GitHub
   App*:
   - **Webhook:** untick *Active*.
   - **Permissions:** Repository → *Actions: Read-only*, and *Metadata: Read-only*, which GitHub adds
     by itself; Organization → *Self-hosted runners: Read and write*. Nothing else.
   - **Where can this GitHub App be installed:** *Only on this account*.
   - After creating it, note its **Client ID** and choose **Generate a private key**. The browser
     downloads a `.pem` file.
   - **Install** it on the organization, with *Only select repositories*: **the scratch repository
     for step 11 only.** This repository is added in step 12, after the flip.
8. **First apply, then the key.**
   - Copy `backend.hcl.template` to `backend.hcl` and `ci-runners.tfvars.template` to
     `ci-runners.tfvars`, and fill both in. `github_repos` names **only the scratch repository**;
     `reconciler_image` stays empty for now; set `alert_email` to where the alert should go.
   - In `infra/ci-runners`, run `terraform init -backend-config=backend.hcl` and then
     `terraform apply -var-file=ci-runners.tfvars`.
   - Add the key, then delete the `.pem` file and empty the Recycle Bin:

     ```powershell
     gcloud secrets versions add github-app-private-key --project=<project> --data-file=<path-to-the-.pem>
     ```

   - The alert's email channel sends a confirmation message; nothing needs clicking.
9. **Build and push the reconciler image**, from the repository root:

   ```powershell
   gcloud auth configure-docker us-east1-docker.pkg.dev
   ```

   ```powershell
   docker build --platform linux/amd64 -t us-east1-docker.pkg.dev/<project>/ci-reconciler/reconciler:<yyyy-mm-dd> infra/ci-runners/reconciler
   ```

   ```powershell
   docker push us-east1-docker.pkg.dev/<project>/ci-reconciler/reconciler:<yyyy-mm-dd>
   ```

   The push prints a `sha256:` digest.
10. **Second apply.** Set `reconciler_image = "us-east1-docker.pkg.dev/<project>/ci-reconciler/reconciler@sha256:<digest>"`
    and apply again. That creates the reconciler and its schedule.
11. **Prove it on the scratch private repository.**
    - Push a workflow with `runs-on: gcp-ci`. Its steps run `docker run --rm debian:12 true`,
      `sudo apt-get install -y nginx`, `node --version` and `actions/setup-python` with 3.12.
    - Within about three minutes a `ci-runner-…` VM appears in Compute Engine and the job runs green.
    - A minute or two after the job, the VM is gone.
    - Optional, to see the alert work: apply with `runner_sha256` set to 64 zeros and queue three jobs.
      Each VM powers off at the checksum; after the third, the reconciler logs "circuit breaker
      opened" and the email arrives. Put the right value back and apply; the next VM is a probe.
12. **After the flip, not before:**
    - Check the repository shows *Private*.
    - Add this repository to the App's installation (*Only select repositories*), and take the
      scratch repository off it.
    - Set `github_repos = ["<this-repository>"]`, without the scratch repository, and apply.
    - Set the `CI_RUNNER_LABEL` repository variable to `gcp-ci` (*Settings → Secrets and variables →
      Actions → Variables*). The next PR's unit tests and secret scan run on `ci-runner-…` runners.

## When it alerts

The alert policy "CI runners need attention" emails `alert_email`, at most once an hour, on either
of two lines from the reconciler:

- **"circuit breaker opened".** VMs kept coming up without their runner ever taking a job:
  `breaker_failures` (3) in a row, counting both VMs that powered off early (a failed checksum, a
  failed `apt-get`) and VMs whose runner was not online after `boot_timeout_seconds`. A runner seen
  online resets the count. Open, the reconciler makes no VM for `breaker_cooloff_minutes` (60), so
  jobs waiting for `gcp-ci` wait. After that it makes one VM at a time, as a probe, until a runner
  comes online; a failed probe opens it again. The usual causes are a `runner_sha256` that does not
  match `runner_version`, an outage at GitHub or Ubuntu's mirrors, or a change in the image family.
  To watch a boot, read a VM's serial console while it runs:

  ```powershell
  gcloud compute instances get-serial-port-output <vm> --zone=<zone> --project=<project>
  ```

  To have CI run meanwhile, delete `CI_RUNNER_LABEL`: the jobs go back to GitHub's runners.
- **"skipped repositories that are not private".** A repository in `github_repos` is public, so its
  jobs get no VM. If this repository went public again, follow "If this repository is made public
  again" below. If it was added before its flip, take it out until then.

The breaker's count is one object, `breaker.json`, in the `<project>-ci-reconciler-state` bucket.
Deleting it closes the breaker at once.

## Turning it off

- **CI back on GitHub's runners at once:** delete the `CI_RUNNER_LABEL` variable. A job already
  waiting for `gcp-ci` waits up to 24 hours and then fails: cancel it and re-run it.
- **Stop making VMs:**

  ```powershell
  gcloud scheduler jobs pause ci-reconcile --location=us-east1 --project=<project>
  ```

  Running VMs finish their job or reach 75 minutes.
- **Remove the reconciler and its schedule:** set `reconciler_image = ""` and apply.
- **Everything:** `terraform destroy`, then delete the project. The GitHub App is deleted in its own
  settings.

### If this repository is made public again

Before the visibility changes, in this order:

1. Delete the `CI_RUNNER_LABEL` repository variable.
2. Pause the schedule (the command above).
3. Take this repository out of `github_repos` and apply, and out of the App's installation.

The reconciler would skip a public repository anyway, and alert. Do not rely on that alone: a job
queued for `gcp-ci` before the change can still take a VM that was already up for it.

## Not verified yet

These hold on paper and in the tests. The proof in step 11 is where each is checked:

- **The custom role's permission list** follows Google's list for creating a VM. If a create fails
  with a permission error, the error names the missing permission; add it to `main.tf`.
- **The alert's log filter** matches the lines Cloud Run writes from the reconciler's JSON output
  (the optional part of step 11 shows it).
- **The installation token's Metadata permission** reading a private repository's visibility.
- **`actions/setup-python` on a self-hosted Ubuntu 26.04 runner.**
- **The runner's own Node on `PATH`** standing in for the one in GitHub's image.
- **The 2 to 3 minute boot,** and how often Spot capacity or preemption gets in the way.
