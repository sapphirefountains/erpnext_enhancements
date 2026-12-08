# Workflow Guide — Three-State Terraform

> **Service toggle documentation** → see [README.md](README.md) (architecture, toggles, scenarios, variable reference)  
> **Project-specific values** → see [GCP_SETUP.md](docs/GCP_SETUP.md) (actual IPs, domains, VM names)

- [Quick Start](#quick-start)
- [File Map](#file-map)
- [Three-State Model](#three-state-model)
- [State Boundaries & Dependencies](#state-boundaries)
- [Daily Workflow](#daily-workflow)
- [Common Tasks](#common-tasks)
- [Warnings & Notes](#warnings)
- [Troubleshooting](#troubleshooting)

---

<a name="quick-start"></a>
## Quick Start

```bash
cd infra

# 1. Initialize each backend (one-time per state, or after backend changes)
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform init -backend-config=backend-test.hcl -reconfigure
terraform init -backend-config=backend-prod.hcl -reconfigure

# 2. Apply by environment (switch backends between applies)
terraform apply -var-file=shared.tfvars   # project, VPC, NAT, IAM, LB, SSL, Cloud Build
terraform apply -var-file=test.tfvars     # spot VM, test disks
terraform apply -var-file=prod.tfvars     # standard VM, prod disks

# 3. See outputs for the active backend
terraform output
```

---

<a name="file-map"></a>
## File Map — What Each `.tf` Does

Every file is evaluated in **all three modes**, but resources are gated by `deployment_mode` (structural) and `provision_*` toggles (feature-level).

| File | What it manages | Active in |
|------|----------------|-----------|
| `providers.tf` | Google provider + GCS backend (`backend-{mode}.hcl`) | always |
| `variables.tf` | All input variables with types + defaults | always |
| `outputs.tf` | Post-apply outputs (IPs, VM names, SSH keys) | always |
| `project.tf` | Project reuse, API enablement | always (reads existing project) |
| `network.tf` | VPC lookup/creation, subnet, locals for network IDs | always |
| `compute.tf` | Standard VM, spot VM, instance groups, health checks, firewalls | `provision_compute_vm` / `provision_spot_vm` / shared |
| `nat.tf` | Cloud NAT routers + gateways | shared only |
| `iam.tf` | Service accounts, project IAM bindings | shared only |
| `ips.tf` | Static IP reservations (regional + global) | shared only |
| `ssl.tf` | SSL certs via Certificate Manager | shared or prod |
| `load_balancer.tf` | Global HTTP(S) LBs, backend services, URL maps | shared only |
| `cloud_build.tf` | State bucket, secrets, Cloud Build v2 connection, triggers, deploy SSH key | shared only |
| `mig.tf` | MIG SA + IAM (shared), MIG templates + autoscalers (test/prod) | depends |
| `sql.tf` | Cloud SQL instances, PSA ranges | `provision_sql` |
| `cloud_run.tf` | Cloud Run services | `provision_cloud_run` |
| `cloud_function.tf` | Cloud Functions v2 | `provision_cloud_function` |
| `artifact_registry.tf` | Artifact Registry Docker repos | `provision_artifact_registry` |

> Config files in `configs/` are documented in [README.md](README.md#detailed-service-configurations) with their toggles and purpose.

### Backend + variable files

| File | Purpose |
|------|---------|
| `backend-shared.hcl` | GCS prefix `terraform/shared` |
| `backend-test.hcl` | GCS prefix `terraform/test` |
| `backend-prod.hcl` | GCS prefix `terraform/prod` |
| `shared.tfvars` | Variables for shared infra (project, VPC, IAM, LB, Cloud Build, SSL, IPs) |
| `test.tfvars` | Variables for test env (spot VM, disks, snapshots) |
| `prod.tfvars` | Variables for prod env (standard VM, disk attaches) |

**`shared.tfvars` is gitignored** (contains GitHub token). It must be kept locally and in Secret Manager. `test.tfvars` and `prod.tfvars` are committed to the repo.

### How variables flow

```
.tfvars files ──► variables.tf ──► *.tf ──► modules/*/
                     │
               (types + defaults)
```

Each `.tf` file reads `var.*` values. Resources are conditionally created via:
- `count = var.deployment_mode == "shared" && var.provision_* ? 1 : 0` (structural + feature gate)
- `count = var.provision_compute_vm ? 1 : 0` (feature-only gate, no mode restriction)

---

<a name="three-state-model"></a>
## Three-State Model

Infrastructure is split into **three isolated Terraform states** so each environment can be planned/applied independently without affecting others.

| State | Backend prefix | Variable file | Manages |
|-------|---------------|---------------|---------|
| **shared** | `terraform/shared` | `shared.tfvars` | Project, VPC, NAT, IAM, Cloud Build connection, IPs, SSL, Load Balancers, firewalls, health checks, state bucket, MIG service account |
| **test** | `terraform/test` | `test.tfvars` | Spot VM, test disks, snapshot schedules, snapshots |
| **prod** | `terraform/prod` | `prod.tfvars` | Standard VM, prod boot/data disks |

### Why three states?

1. **Isolation** — a `terraform destroy` in test can't accidentally wipe the shared LB or the prod VM.
2. **Independent RBAC** — different operators or CI/CD pipelines can manage different scopes.
3. **Faster plans** — each state has fewer resources, so `terraform plan` is faster.
4. **Lower risk** — changes to the test VM don't require planning through the entire shared infrastructure.

### How the `deployment_mode` gate works

Every resource file uses `var.deployment_mode` to decide whether it's active:

```
shared resources → gated by count = var.deployment_mode == "shared" && var.provision_*
test resources  → gated by count = var.provision_spot_vm (no mode gate, but toggle only active in test)
prod resources  → gated by count = var.provision_compute_vm (same)
```

The `project.tf` and `network.tf` modules **always run** (no mode gate) — they read the existing project and VPC in all modes.

---

<a name="state-boundaries"></a>
## State Boundaries & Dependencies

### What depends on what

```
shared (project, VPC, LB, SSL, Cloud Build)
  │
  ├── test (spot VM) — uses shared VPC, registers in shared LB backend
  │                     uses shared Cloud Build deploy trigger
  │
  └── prod (standard VM) — uses shared VPC, registers in shared LB backend
                           uses shared Cloud Build deploy trigger
```

**Key rule**: Shared must be applied **before** test/prod, because VMs need the VPC and the LB backend configuration creates instance groups that the LB references.

### Resources that cross state boundaries

| Resource | Created in | Consumed by |
|----------|-----------|-------------|
| VPC + subnet | shared | test (VM network), prod (VM network) |
| Load balancer + backend service | shared | test (spot VM instance group), prod (standard VM instance group) |
| Instance group (unmanaged) | test/prod (in `compute.tf`) | shared (LB backend config in `load_balancer.tf`) |
| Cloud Build triggers | shared | test and prod VMs (deploy pipelines) |
| Static IPs | shared | test and prod LBs |
| SSL cert + map | shared | LB HTTPS |

### The instance group handoff (critical)

The LB lives in **shared** state, but the **instance group** that routes traffic to the VM is created alongside the VM in **test** or **prod** state.

- In `load_balancer.yaml`, the backend NEG references an instance group name. In shared mode, Terraform validates plan output but cannot resolve the actual instance group ID (it's in another state).
- This is handled by the `backend_type` config in `load_balancer.yaml` — it creates the LB backend targeting a named instance group, and the group must already exist (created by test/prod apply).
- **Order of first-time provisioning**: shared → test → prod. Shared creates the VPC and LB skeleton (without backends if the VMs aren't there yet), then test/prod create VMs with instance groups, then you re-run shared to attach the backend.

---

<a name="daily-workflow"></a>
## Daily Workflow

### Making a change

1. Edit the appropriate `.tfvars` file:
   - Shared resource change → `shared.tfvars`
   - Spot VM or test change → `test.tfvars`
   - Standard VM or prod change → `prod.tfvars`
   - Infrastructure code change → the relevant `.tf` file (works for all modes)

2. Initialize the correct backend:
   ```bash
   terraform init -backend-config=backend-shared.hcl -reconfigure
   ```

3. Plan and apply:
   ```bash
   terraform plan -var-file=shared.tfvars
   terraform apply -var-file=shared.tfvars
   ```

### Adding a new service

1. Set the `provision_*` toggle to `true` in the appropriate `.tfvars` file:
   ```hcl
   # In shared.tfvars (for shared services like Cloud NAT, IPs, SSL)
   provision_ips = true

   # In test.tfvars (for test-only services like spot VM features)
   enable_spot_vm_snapshot_schedule = true
   ```

2. If the toggle defaults to `false`, you may also need to update the API list in `project.tf` (some services require specific APIs).

3. Plan and apply the relevant state.

### Changing a VM type or disk size

Edit the relevant `.tfvars` file:

```hcl
# In test.tfvars
spot_machine_type = "n2d-standard-16"    # upgrade test VM

# In prod.tfvars
compute_machine_type = "n2d-standard-16" # upgrade prod VM
vm_data_disk_size = 500                   # resize data disk
```

Then apply that state only:
```bash
terraform init -backend-config=backend-test.hcl -reconfigure
terraform apply -var-file=test.tfvars
```

### Adding a new IAP user

Edit `shared.tfvars`:
```hcl
iap_tunnel_members = [
  "user:alice@example.com",
  "user:bob@example.com",
]
```

Apply shared state:
```bash
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform apply -var-file=shared.tfvars
```

### Running CI/CD triggers

Triggers are managed in **shared** state but target VMs in test/prod:

```bash
# Deploy app to test VM
gcloud builds triggers run app-deploy-test --region=us-east1 --branch=main

# Update Frappe and ERPNext on the prod VM: both release tags are required
gcloud builds triggers run app-upstream-prod --region=us-east1 --branch=main \
  --substitutions=_FRAPPE_TAG=v16.60.2,_ERPNEXT_TAG=v16.60.0
```

Every app deploy checks that both Redis instances answer and takes a database backup before
`bench migrate`, and an upstream update moves
Frappe and ERPNext only to the two release tags it is given, after it has checked that both
Redis instances answer. One run at a time holds the bench's lock, so a burst of merges deploys
one after the other. The tags above are production's releases on 2026-11-23: name the pair you
mean to install. A lower one is refused unless a person sets `ALLOW_DOWNGRADE=1` in a shell on
the VM. How to choose the tags, run the update by hand, find the backups and restore one: [README.md, section 13](README.md#13-cicd--cloud-build-deploy--upstream-triggers),
"Runbook: pre-migrate backups and upstream updates".

### Approving a prod deploy

From the shared `terraform apply` that follows v1.877.0's merge, a merge to `main` deploys TEST at
once and **prod waits**. That apply gives `app-deploy-prod` `approval_required = true` and
`_TARGET=prod` ([`cloud_build.tf`](cloud_build.tf)), so its build sits in Cloud Build as Pending until
someone approves or rejects it. Nothing reaches prod before that. Until the apply has run, prod still
deploys `main` on every merge, unpinned.

**The flow.**
1. A PR merges, on the owner's OK.
2. `app-deploy-test` deploys the TEST spot VM within minutes.
3. The manager session checks TEST through the TEST ERPNext MCP:
   - the version in `tabInstalled Application`;
   - Error Log rows since the deploy;
   - any `Deleted Document` row with `deleted_doctype = 'DocType'` (the silent force-delete in the
     repo's `CLAUDE.md`);
   - the change's own checks.
4. The owner approves the waiting prod build, in the console or by telling the manager session to
   run the approve command below.
5. If TEST looks wrong, reject the prod build. The fix (or a revert) goes through the same flow.
   Rejecting is not enough on its own: `main` is cumulative, so the next build approved installs
   the bad commit too unless the fix is on `main` first.

**Where waiting builds appear.**
- Console: Cloud Build, History, region `us-east1`
  (`https://console.cloud.google.com/cloud-build/builds;region=us-east1?project=erpnext-465317`).
  Open the Pending build for Approve and Reject.
- gcloud (the builds are regional; without `--region` the list is empty):

  ```bash
  gcloud builds list --project=erpnext-465317 --region=us-east1 --filter="status=PENDING" \
    --format="table(id,createTime,substitutions.TRIGGER_NAME,substitutions.SHORT_SHA)"
  ```
- GitHub: the merge commit's `app-deploy-prod (erpnext-465317)` check run. What it shows while
  the build waits is still to be seen on the first live run.
- Cloud Build sends no notice of a waiting build. A Pub/Sub notifier filtered on PENDING would; none
  is built yet.

**What the waiting build will run.** Since v1.881.1, a pending build's configuration shows only
`sh /workspace/infra/deploy/cloudbuild_deploy.sh`, not the script itself. The build runs the copy in
its own commit. To read it, open that commit, the build's `SHORT_SHA`:
`git show <SHORT_SHA>:infra/deploy/cloudbuild_deploy.sh`, or the file at that commit on GitHub.

**Approve.** Only the alpha track can approve a regional build (checked in SDK 594.0.1's own command
definitions, 2026-12-04). GA has no `builds approve`. Beta's takes only a global
`projects/<p>/builds/<id>` name, and a bare ID is looked up there too, where these builds are not.
`gcloud components install alpha` once, if `gcloud alpha` is missing.

```bash
gcloud alpha builds approve projects/erpnext-465317/locations/us-east1/builds/BUILD_ID \
  --comment="TEST checked at <short sha>: version, Error Log, no deleted DocTypes"
```

**Reject.** No gcloud command can reject a us-east1 build: `builds reject` is global-only on both
the alpha and beta tracks. Reject it in the console (above), or call the API, whose approve method
takes the decision:

```bash
curl -sS -X POST \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "Content-Type: application/json" \
  -d '{"approvalResult":{"decision":"REJECTED","comment":"TEST shows <what>; fix to follow"}}' \
  "https://cloudbuild.googleapis.com/v1/projects/erpnext-465317/locations/us-east1/builds/BUILD_ID:approve"
```

The approver needs `roles/cloudbuild.builds.approver` (given through `cloud_build_approvers` in the
gitignored `shared.tfvars`) or a project Owner or Editor role, which also hold the permission.

**Approve only the newest waiting build, by its commit.** Every merge makes its own waiting build,
and the newest installs everything merged since the last prod deploy. Before approving, check that
the build's `SHORT_SHA` (the list above shows it) is the start of `main`'s tip, and that TEST runs
that commit:

```bash
git ls-remote https://github.com/sapphirefountains/erpnext_enhancements.git refs/heads/main
```

Once the repository is private this needs your own GitHub sign-in (Git asks for it, or uses the one
it has saved); `gh api repos/sapphirefountains/erpnext_enhancements/commits/main --jq .sha` gives the
same answer ([`docs/private-repo.md`](docs/private-repo.md)).

A prod build deploys only while its own commit (`$COMMIT_SHA`) is still the tip of `main`. On a VM
with bench-run 2 it then installs exactly that commit. On a VM still on bench-run 1 it installs what
bench-run fetches, which is `main` after a wait of up to 900s for the bench's lock, and the check after
the restart tells you if that moved (below). An older build refuses before it touches the VM with "a newer commit is on main;
approve the newest waiting build instead", followed by the SHORT_SHA to approve. It refuses again on
the VM if `main` moves while it waits for the deploy user's lock, and, where the VM has bench-run 2,
a third time inside bench-run, after its fetch, with exit 3. So approving the wrong one usually only
fails, but don't rely on that. Reject the older builds with a comment such as "superseded by
<short sha>". If the build you approved refuses, a newer commit merged in the meantime: check TEST at
that commit and approve its build.

**If a prod build ends "DEPLOYED THE WRONG COMMIT" (exit 4).** After the restart, a prod build reads
back the commit the bench runs (`bench-run state`) and fails loudly when it is not the approved one.
If it cannot read it at all, it ends "COULD NOT CHECK THE DEPLOYED COMMIT", also exit 4: read
`tabInstalled Application` and the bench's checkout by hand. Prod then runs a commit nobody checked on
TEST: most likely one that merged while the build waited up to 900s for the bench's lock, on a VM
still on bench-run 1 (see below; bench-run 2 refuses that case with exit 3 instead). Check TEST at the
commit the message names, at once. If
it is good, there is nothing to undo. If it is not, merge the fix or revert and approve its build as a
hotfix.

**When the TEST spot VM is stopped**, `app-deploy-test` skips ("… is TERMINATED — skipping") and
goes green anyway. Nothing was checked. Do not approve on the strength of that check. Either:
- start TEST ([`docs/test-environment.md`](docs/test-environment.md)), run
  `gcloud builds triggers run app-deploy-test --region=us-east1 --branch=main`, check it, then
  approve; or
- approve without a TEST check only on the owner's **explicit** OK for this build, and say so in the
  comment ("TEST stopped; approved unchecked on the owner's OK").

**Hotfix.** The same path, done quickly. The pin means prod installs only the tip of `main`, so
there is no side door: merge the fix (or the revert) to `main`. Check it on TEST, or skip that only
on the owner's explicit OK as above. Then approve its build.

**Re-running a prod deploy** (a migrate that stopped, a Redis check that failed):
`gcloud builds triggers run app-deploy-prod --region=us-east1 --branch=main` makes a new build for
`main`'s tip. Expect it to wait for approval like any other; the first live run confirms it.

**The automatic Frappe/ERPNext update holds while prod is behind `main`.** Its pre-flight judges a
release against `main`'s fixtures and hooks, so `upstream_auto.py` ends SKIPPED, installing nothing
on TEST or prod, while prod's commit of this app (`bench-run state`, `app_commit`) is not the commit
its build checked out. Approving the waiting prod deploy lets the next night's run go on. Rejecting it
does not: `main` still differs from prod, so the hold stays until a fix or a revert is merged and its
deploy approved. While it holds, the checks that need a person still come first and still alert (a
crash loop, sudo rules wider than allowed, a dirty tree, drift, an unreadable or unfinished update),
and an approved Retry of an unfinished update still runs. The hold is read again before prod.
The build's commit is its `$COMMIT_SHA`. If Cloud Build leaves that blank for the Pub/Sub trigger,
the script reads `main`'s tip from GitHub instead (`main_tip()` in `upstream_auto.py`, signed in
with the Cloud Build connection's read token since v1.880.0, so it works once the repository is
private), and ends ATTENTION only if that read fails too. Each run logs the line `this build's commit of
erpnext_enhancements: <sha> (<where it came from>)`; **read it on the first scheduled run** to learn
which path Cloud Build gives, and note it here.

**What the gate does not cover.**
- **Files that run from `main` without an approval.** Treat a PR that touches any of these as a prod
  change and review it harder before merging; the approval gate will not stop it:
  - `cloudbuild-deploy.yaml` and the script its one step runs, `deploy/cloudbuild_deploy.sh`
    (v1.881.1): `app-deploy-test` runs `main`'s copies at once on every merge, as
    `sa-terraform-provisioner`, which holds `roles/cloudbuild.admin`. A change there could approve its
    own prod build or take the gate off the trigger before anyone looks at TEST;
  - `cloudbuild-upstream.yaml`, `cloudbuild-upstream-auto.yaml` and `upstream_auto.py`: the
    automatic update runs `main`'s copies on its next weeknight, with the deploy key, and the deploy
    account's sudo rules let that key run `bench-run deploy` as well as `upstream` (`configs/deploy_sudo/sudoers`);
  - `cloudbuild.yaml`: the `infra-*` triggers run `main`'s copy, as the same service account,
    whenever a person runs one.
- **The pin guards against approving the wrong build, not against a person.** Anyone who can run the
  trigger can also blank `_TARGET`. A `gcloud builds submit` of the deploy file skips the trigger, and
  so the approval, altogether; that takes Cloud Build edit rights plus the deploy key.
  Since v1.881.1, such a submit runs the deploy script out of the source it uploads:
  - from the repository's root, the copy in that working tree;
  - with `--no-source`, or from a subdirectory, nothing at all. `sh` cannot open
    `/workspace/infra/deploy/cloudbuild_deploy.sh`, so the build fails (exit 2) before any command runs.
- **On a VM still on bench-run 1, the pin is two checks, not the fetch.** After the VM's check,
  `bench-run deploy` (or the old chain) can still wait up to 900s for the bench's lock before it
  fetches `main`, and a commit merged during that wait is installed. The check after the restart
  catches that, but only afterwards. bench-run 2 (v1.878.0) closes it:
  - a prod build passes its commit to a bench-run of version 2 or later (`bench-run deploy <commit>`);
  - bench-run then fetches under the bench's lock and exits 3 with nothing changed unless the fetched
    `main` is that commit, then deploys exactly it;
  - the build log shows `bench-run 2: deploy` and "deploying exactly that commit". A VM still on
    version 1 prints a `NOTE:` line instead. All of this needs `_TARGET=prod` from the shared apply:
    before it, prod builds send no commit, like TEST.

  Installing version 2 is a root step on each VM
  ([`docs/deploy-sudo.md`](docs/deploy-sudo.md), "Installing bench-run 2").
- **Upstream updates move frappe and erpnext only.** `app-upstream-prod` and `app-upstream-auto` do
  not wait for this approval. This app stays at the commit last deployed, and they run the VM's own
  deployed `bench_update.sh`. Their driver files are the exception above.

**Rolling it out, and what to watch on the first run.** Merge the deploy file first, then run the
shared `terraform apply`. The other order turns the gate on while `main`'s deploy file has no pin, and
approving an older waiting build would then install newer commits nobody checked on TEST. (It would
not fail the build: a trigger's builds run with ALLOW_LOOSE, so a substitution the file does not use is
ignored.) Watch the first merge after the apply end to end, and **approve its build more than an hour
after the merge** at least once: that shows whether `queueTtl` counts the wait for approval. The file
sets 7 days; Cloud Build's default is one hour from creation. Also still to see:
- whether a manual trigger run also waits;
- what the GitHub check shows while the build waits;
- that `git` is installed for the `deploy` account on the VM, where the second check runs. (The first
  check runs in the build container, whose `google/cloud-sdk:latest` image has `git`.) If the VM has
  none, every prod build refuses there with exit 3: safely, but the gate is then a stop.

The build's `timeout` (2100s) counts from `startTime`, which is after the approval, so a long wait
does not eat into it.

**When the repository goes private** (planned after Dec 9), three reads of `main` that this gate
relies on were anonymous and would fail:
- `infra/cloudbuild-deploy.yaml` (since v1.881.1 its deploy script, `infra/deploy/cloudbuild_deploy.sh`):
  the `git ls-remote https://github.com/...` in the build container
  (the first check) and the same read on the VM (the second check). Against a private repository
  both come back empty, so **every gated prod build refuses**: nothing breaks, but no prod deploy
  goes through;
- `main_tip()` in `infra/upstream_auto.py`, read only when the automatic update's `$COMMIT_SHA` is
  blank. It would then end ATTENTION every night.

All three read signed in since v1.880.0, with the Cloud Build GitHub connection's read token, and
none falls back to an anonymous read. The VMs' own fetch needs a deploy key each, which is an
owner step. Both are in [`docs/private-repo.md`](docs/private-repo.md), with the checklist to run
before the switch.

### One-time: adding deploy SSH key to project metadata

After first `terraform apply` of shared state:
```bash
gcloud compute project-info add-metadata \
  --metadata="ssh-keys=deploy:$(terraform -chdir=infra output -raw deploy_ssh_public_key)"
```

---

<a name="common-tasks"></a>
## Common Tasks

### "I only want a test VM with no load balancer"

```hcl
# In test.tfvars (spot VM already disabled in shared LB by default)
provision_spot_vm = true

# In shared.tfvars — disable the LB backends for spot VM
provision_spot_vm_lb_backend     = false
provision_standard_vm_lb_backend = true   # keep prod LB if you need it
```

### "I want to change the test VM zone"

```hcl
# In test.tfvars
spot_vm_region = "us-west1"
restore_spot_vm_from_snapshot = true
```

Apply test state. The VM is recreated in the new zone from the latest snapshot.

### "I want to attach existing disks to the prod VM"

```hcl
# In prod.tfvars
boot_disk_source_attach = "projects/my-project/zones/us-east4-a/disks/prod-boot"
data_disk_source_attach = "projects/my-project/zones/us-east4-a/disks/prod-data"
reuse_existing_disks    = true
```

Apply prod state.

### "I want to destroy the test VM but keep everything else"

```bash
terraform init -backend-config=backend-test.hcl -reconfigure
terraform destroy -var-file=test.tfvars
```

The shared LB and prod VM are unaffected.

### "I want to SSH into a private VM"

```bash
gcloud compute ssh test-erpnext-spot-vm --zone us-central1-a --tunnel-through-iap
gcloud compute ssh production-erpnext-standard-vm --zone us-east4-a --tunnel-through-iap
```

Requires your user to be in `iap_tunnel_members` (managed in shared state).

### "I want to see all resources across all states"

```bash
# Shared
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform state list

# Test
terraform init -backend-config=backend-test.hcl -reconfigure
terraform state list

# Prod
terraform init -backend-config=backend-prod.hcl -reconfigure
terraform state list
```

---

<a name="warnings"></a>
## Warnings & Notes

### Data Loss Risks

- **`terraform destroy` without backend switching** destroys only the current state's resources. Always verify you're on the right backend before destroy.
- **`reuse_existing_disks = false`** + destroy = data loss on the next VM recreate. Boot disk is inline and replaced.
- **Switching `reuse_existing_disks` from `true` to `false`** destroys the independent boot disk. Data is lost.
- **Disk resize** (`vm_data_disk_size`, `vm_boot_disk_size`): Terraform expands the disk in-place, but you must run `resize2fs` inside the VM to use the new space.

### Cross-State Pitfalls

- **Shared → test → prod apply order**: If you destroy and recreate shared (VPC), all VMs lose their network. Reapply test/prod after.
- **Instance group + LB mismatch**: If you delete a VM in test/prod, the shared LB still references its instance group. The LB will return 502s until you reapply shared to update the backend config (or remove the dead backend).
- **State drift**: If someone applies shared with `provision_spot_vm_lb_backend = false`, the LB stops routing to the test VM. The test VM and its instance group still exist in test state, creating an orphaned instance group.
- **`terraform refresh` in one state does not see resources in other states**: The load balancer's backend status won't show health from VMs managed in other states.

### Security

- **`shared.tfvars` contains the GitHub token** — never commit it. It's gitignored and stored in Secret Manager.
- **Secret Manager `SECRET_TFVARS`** must be manually updated when `shared.tfvars` changes, or CI/CD shared apply will use stale values.
- **Deploy SSH key** (`DEPLOY_SSH_KEY`) is auto-generated and stored in Secret Manager. The public key must be added to project metadata manually (see One-time step above).
- **IAP tunnel access** is controlled by `iap_tunnel_members` in shared state. Adding users there grants them SSH access to all VMs.

### CI/CD

- **Automatic triggers** (`app-deploy-test`, `app-deploy-prod`) run on push to the branch specified by `cloud_build_deploy_branch` (default: `main`).
- **Manual triggers** (`infra-*-{apply,destroy,refresh}`, `app-upstream-*`) are manual-only. They push with branch `manual-trigger-only` which never matches any real branch.
- **`app-deploy-prod` waits for approval** (`approval_required = true`, v1.877.0): TEST deploys on every merge, prod only once someone approves the waiting build. See "Approving a prod deploy" above.
- **`shared.tfvars` in CI/CD**: The pipeline writes `SECRET_TFVARS` from Secret Manager to `shared.tfvars` before running. You must update the secret whenever `shared.tfvars` contents change. This only affects shared runs — test and prod tfvars are read from the repo directly (no secrets).

### `terraform.tfvars` (legacy)

The old monolithic `terraform.tfvars` file is kept for reference but **not used** by the three-state workflow. All active configuration is in `{shared,test,prod}.tfvars`. Remove `terraform.tfvars` once you're confident the migration is stable.

---

<a name="troubleshooting"></a>
## Troubleshooting

### "terraform plan shows resources I don't own in this state"

The `deployment_mode` gate should prevent this. Check that:
- `count` expressions on resources include `var.deployment_mode == "shared"`
- You've initialized the correct backend and loaded the correct tfvars

### "Error acquiring the state lock"

Another process is applying the same state. Wait or force-unlock:
```bash
terraform force-unlock <LOCK_ID>
```

### "Backend GCS bucket doesn't exist"

Only happens if the state bucket itself is missing. The bucket is managed by shared state. Run shared apply first:
```bash
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform apply -var-file=shared.tfvars
```

### "Error 403: Required 'compute.instances.create' permission"

The account running Terraform needs appropriate roles. If using a service account, ensure it has `roles/compute.admin` at project level.

### "Load balancer shows 502 / unhealthy backends"

1. Verify the VM is running: `gcloud compute instances list`
2. Verify the instance group exists: `gcloud compute instance-groups list`
3. Reapply shared state to refresh the backend config: `terraform apply -var-file=shared.tfvars`
4. Check firewall rules allow LB probes on ports 80/443/8000

### "terraform apply says no changes but I edited tfvars"

Run `terraform plan` first to see what changed. If it still says no changes, check that:
- Your variable is actually referenced by a resource (e.g., `count = var.provision_spot_vm ? 1 : 0`)
- You're using the correct backend + var-file for the variable you changed
- The resource already exists in the desired state

### "I want to see what exists without changing anything"

```bash
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform show          # show full state
terraform state list    # list all resources
terraform output        # show outputs only
```
