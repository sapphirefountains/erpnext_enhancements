# Service Provisioning Playbook

This playbook is a reusable, modular Terraform configuration designed to provision various Google Cloud Platform (GCP) services dynamically. The playbook supports toggling services on/off via `terraform.tfvars`, and handles network configurations dynamically using a global public/private toggling variable (`ip_external`).

## Architecture & Design Principles

The playbook is built on top of Google Cloud Foundation Fabric (CFF) modules. It features:
* **Independent Enablement:** Every resource group is wrapped in conditional statements driven by `provision_*` toggles.
* **Unified Network Toggling**: The `ip_external` variable acts as a master toggle to switch resources between public-facing configurations (assigning public IPs, setting open ingress rules) and private-only configurations.
* **VPC Networking Options**: Allows choosing between a custom VPC network/subnetwork setup or reusing the pre-existing default VPC network and subnet via the `use_default_vpc` toggle.
* **Parameterizable Settings**: All configurable fields are mapped to variables that can be modified directly in the `terraform.tfvars` file, removing any hardcoded environment details.

## Detailed Service Configurations

### 1. Project Management
Manages Google Cloud Project creation or reuse via the `create_project` variable. 
* Enables required APIs dynamically based on the enabled provisioning toggles.
* Connects the project to a billing account if creating a new project.

### 2. IP Addresses (Static IP Allocations)
Allocates regional static IP addresses and global IP addresses.
* If `ip_external` is set to `true`, regional static IP addresses are provisioned as external (public) IPs.
* If `ip_external` is set to `false`, regional static IP addresses are provisioned as internal (private) IPs.

### 3. Managed SSL & Certificate Manager
Provisions managed and self-managed SSL certificates and maps them to a Certificate Map.
* Connects seamlessly with the Application Load Balancer to secure client traffic.

### 4. Cloud Run Services
Deploys Cloud Run (v2) services with customizable revision templates, environment variables, and secrets.
* Ingress settings are set dynamically: `INGRESS_TRAFFIC_ALL` if `ip_external` is true, and `INGRESS_TRAFFIC_INTERNAL_ONLY` if it is false (which can be overridden in `service_config`).

### 5. Cloud Functions (v2)
Provisions v2 Cloud Functions, including custom runtime configuration, memory, bucket sources, and IAM.
* Ingress settings default to `ALLOW_ALL` if `ip_external` is true, and `ALLOW_INTERNAL_ONLY` if false.

### 6. Standard Compute VMs
Provisions standard Compute Engine virtual machines.
* **External IP Control**: Uses `vm_ip_external` to control external IP assignment, falling back to the master `ip_external` toggle if not set.
* **Disk Configuration**: Boot disk is 50GB pd-balanced, sized by `vm_boot_disk_size`, controlled by `boot_disk_auto_delete`.
* **Disk Lifecycle**: Supports the same `reuse_existing_disks` toggle as Spot VMs. When `true`, the boot disk is promoted to an independent resource (named `<vm>-boot`) that persists across VM recreation.
* **Boot Disk Deletion**: `boot_disk_auto_delete` (default `false`) controls whether the boot disk is deleted when the instance is deleted. Set to `true` to clean up automatically.

### 7. Spot Compute VMs
Provisions ephemeral, cost-efficient Spot VMs. Supports two disk lifecycle strategies controlled by `reuse_existing_disks`.

* **External IP Control**: Integrates the same `vm_ip_external` (falling back to `ip_external`) public/private IP toggle logic.
* Supports customizable termination actions (`spot_vm_termination_action`: `STOP`, the default, or `DELETE`). `DELETE` is how the test VM disappeared in 2026: a preemption deleted the instance and nothing recreated it. `spot_vm_provisioning_model = "STANDARD"` makes the same VM non-preemptible.
* **Isolation for a copy of production** (`test_vm_isolation`, test state only): an EGRESS deny-all firewall rule the VM waits for, plus `bench-hold` metadata that `startup_script.sh` reads to keep the bench stopped at boot. Procedure: [docs/test-environment.md](docs/test-environment.md).
* **Load Balancer Backend**: Controlled by `provision_spot_vm_lb_backend`. When `true`, creates an unmanaged instance group and registers the VM as a backend in the Load Balancer. When `false` (default), the VM is standalone with no LB integration.
* **Disk Configuration**:
  * **Boot Disk**: 50GB pd-balanced, sized by `vm_boot_disk_size`, controlled by `boot_disk_auto_delete`.
  * **Data Disk**: 200GB pd-balanced, sized by `vm_data_disk_size`, created as an independent resource.
* **Disk Lifecycle** (`reuse_existing_disks` toggle):
  * `false` (default): Boot disk is inline — survives VM deletion (if `boot_disk_auto_delete = false`) but a new one is created on each replacement. Orphan disks accumulate.
  * `true`: Boot disk is promoted to an independent `google_compute_disk` resource (named `<vm>-boot`). Both boot and data disks persist fully independently and are reattached on VM recreation. No orphan accumulation.
* **Boot Disk Deletion**: `boot_disk_auto_delete` (default `false`) controls whether the boot disk is deleted when the instance is deleted. Set to `true` to clean up automatically.

### 8. Cloud SQL Database Instances
Deploys Cloud SQL database instances dynamically using the `cloudsql-instance` module.
* If `ip_external` is set to `true`, the instance is configured with public IP access (`public_ipv4 = true`).
* If `ip_external` is set to `false`, the instance is configured with private IP access via Private Services Access (PSA) on the specified VPC network.

### 9. External Application Load Balancers
Provisions Global External Application Load Balancers (HTTP/HTTPS) with custom URL maps, backend services, Network Endpoint Groups (NEGs), and SSL certificate map bindings.

* **Dynamic Backend Selection**: The `default_service` is automatically resolved from the first provisioned backend in priority order: Prod MIG → Test MIG → Standard VM → Spot VM → Cloud Run. The LB module is skipped entirely when no backends are provisioned (`default_service` is `null`).
* **Multiple Backend Support**: Backend types can be combined arbitrarily by enabling their respective `provision_*` toggles. Each backend type is defined as a conditional block in `configs/load_balancer.yaml`.
* **Spot VM Integration**: Use `provision_spot_vm_lb_backend` to toggle whether the Spot VM is included as a backend. When enabled, the module automatically creates an unmanaged instance group for the VM.
* **Access gate on the TEST load balancer (IAP)**: with `spot_lb_iap_enabled`, Identity-Aware Proxy guards the spot load balancer's backend service (`spot-glb-spot-vm-backend`) and nothing else, so beta's sign-in page is not public: a visitor signs in with Google and must be on `spot_lb_iap_members`. Health check probes and the IAP SSH tunnel are unaffected. The Google-managed OAuth client is used unless `spot_lb_iap_oauth2_client_id`/`_secret` name a custom one. All four values belong in `shared.tfvars`; procedure and checks in [docs/test-environment.md](docs/test-environment.md#close-beta-to-the-internet-iap-on-spot-glb).
* **Firewall**: `allow-lb-to-production-vm` ingress rule opens ports 80/443 to Google Cloud Load Balancer health checker ranges (`130.211.0.0/22`, `35.191.0.0/16`). Targets VMs tagged `web-frontend`.
* **Client address (`configs/nginx-realip.conf`)**: the load balancer connects from those same ranges and *appends* to `X-Forwarded-For`, so without help nginx — and therefore frappe's `request_ip` — sees a Google Front End as every visitor, and every IP-keyed rate limit becomes one global bucket (the state from 2026-07-18 to 2026-08-02). `startup_script.sh` installs this file as `/etc/nginx/conf.d/00-realip.conf` on every boot, testing it with `nginx -t` and rolling back on failure. It trusts both front-end ranges **and each load balancer's forwarding-rule address** — the latter is easy to miss and without it nginx records the load balancer itself. **If a forwarding-rule address changes, add the new one there and to `LB_FRONTEND_ADDRESSES` in `erpnext_enhancements/utils/client_ip.py`**; `tests/test_client_ip.py` fails the build if the two lists differ, and a daily check in the app writes an Error Log row if logins start arriving from the load balancer. **A rollback is silent from outside**, since nginx keeps the old copy. TEST's first boot as a copy of prod rolled back (2026-12-01) on a probe log format that only prod's hand-written copy defines, so prod would at every boot too, and probably has, until the probe is retired. A second daily check, `check_realip_install`, compares the VM's copy with the repo's. Steps and the finding: [docs/nginx-realip.md](docs/nginx-realip.md).

### 10. IAP SSH Tunnel Access (Secure VM Connectivity)
Enables secure SSH access to VM instances without public IPs via Identity-Aware Proxy (IAP) TCP forwarding.

* **Firewall Rule**: `allow-iap-ssh-to-vms` allows TCP port 22 from the IAP proxy range (`35.235.240.0/20`) to **all instances** in the VPC network (no tag restriction). Controlled by `enable_iap_ssh_firewall`.
* **IAM Binding**: Grants `roles/iap.tunnelResourceAccessor` to users listed in `iap_tunnel_members`, enabling them to tunnel through IAP.
* **Usage**: Connect with `gcloud compute ssh --tunnel-through-iap --project <PROJECT> --zone <ZONE> <VM_NAME>`.
* **Dependencies**: Requires `iap.googleapis.com` to be enabled (included in `base_apis`).

### 11. CI/CD Cloud Build Triggers
Deploys Cloud Build (v2) connections and 14 triggers securely, utilizing Google Secret Manager to store GitHub Personal Access Tokens (PATs) for repository mirroring and validation. Triggers include 9 manual infra triggers (`infra-{shared,test,prod}-{apply,destroy,refresh}`) and 5 app triggers (`app-deploy-{test,prod}`, `app-upstream-{test,prod}`, and the scheduled `app-upstream-auto`).

### 12. Artifact Registry
Provisions Google Cloud Artifact Registry Docker repositories dynamically using the `artifact-registry` module.
* Dynamically parses configurations from `configs/artifact_registry.yaml` to create repositories.
* Grants the `roles/artifactregistry.reader` role on the repository to the Cloud Run Service Agent (`service-${project_number}@serverless-robot-prod.iam.gserviceaccount.com`), enabling Cloud Run to fetch container images securely.

### 13. CI/CD — Cloud Build Deploy & Upstream Triggers

Automatically deploys Frappe app updates to test/production VMs when code is pushed to the repo.

**How it works:**
- **14 triggers** created in Cloud Build:
  - 9 manual infra triggers: `infra-{shared,test,prod}-{apply,destroy,refresh}`
  - 2 auto app deploy triggers: `app-deploy-test`, `app-deploy-prod` (prod waits for approval once the shared apply after v1.877.0 has run; [WORKFLOW.md](WORKFLOW.md), "Approving a prod deploy")
  - 2 manual upstream triggers: `app-upstream-test`, `app-upstream-prod`
  - 1 scheduled upstream trigger: `app-upstream-auto`, started through Pub/Sub by the Cloud Scheduler job, both in [`upstream_schedule.tf`](upstream_schedule.tf) (see "Automatic updates" below)
- Each app trigger SSHes into the target VM via IAP as the `deploy` user, runs bench commands, and restarts `frappe-bench.service`.
- **What `frappe-bench.service` is depends on the VM.** Cut over (v1.753.3, [`docs/production-web-tier.md`](docs/production-web-tier.md)): an umbrella over the production units in [`configs/systemd/`](configs/systemd/) — gunicorn, socketio, the RQ workers, the scheduler and both Redis instances, each `PartOf` it — installed by [`configs/install_bench_units.sh`](configs/install_bench_units.sh). Not yet: `honcho start` on the bench's development Procfile, whose web process is `bench serve`, the Werkzeug development server. The restart command is the same for both, so the triggers do not change at a cutover.
- The deploy SSH key pair is generated by Terraform (`tls_private_key`), the private key is stored in Secret Manager (`DEPLOY_SSH_KEY`), and the public key must be added to project metadata (one-time manual step after `terraform apply`).
- **Reading this repository once it is private** (December 10 or later). The VM's fetch of `main` needs a read-only GitHub deploy key per VM, installed as `frappe` in the app checkout's own git config; the prod pin reads `main`'s tip with a read token from the Cloud Build GitHub connection (v1.880.0). Inventory, key install, TEST rebuilds, Actions billing and the owner's steps in order: [`docs/private-repo.md`](docs/private-repo.md).
- **What `deploy` may run with sudo.** Google's guest agent gives the accounts with a key in the metadata a broad sudo grant through its `google-sudoers` group. Since v1.871.0, [`configs/install_deploy_sudo.sh`](configs/install_deploy_sudo.sh) installs a sudoers file read after the agent's, and the program `bench-run`. Together they limit `deploy`'s sudo to the restart as root and `bench-run`'s five verbs as `frappe`, and leave `frappe` no sudo rules. The triggers use `bench-run` where it is installed and their old chain where it is not. Installing it is a one-time step per VM, run from a copy fetched from GitHub into `/root`: [`docs/deploy-sudo.md`](docs/deploy-sudo.md).

**Manual one-time step after first apply:**
```bash
gcloud compute project-info add-metadata \
  --metadata="ssh-keys=deploy:$(terraform -chdir=infra output -raw deploy_ssh_public_key)"
```

**Cloud Build YAML files (set `cloudbuild_deploy_yaml_path` / `cloudbuild_upstream_yaml_path` if you move them):**
| File | Purpose |
|------|---------|
| `infra/cloudbuild-deploy.yaml` | Pulls only `erpnext_enhancements`, checks that Redis answers (`infra/bench_update.sh redis`), takes a pre-migrate database backup (`infra/bench_update.sh backup`), runs `bench migrate && bench build`, restarts service. Its one step runs `infra/deploy/cloudbuild_deploy.sh` from the build's own checkout (v1.881.1) |
| `infra/cloudbuild-upstream.yaml` | Moves `frappe` and `erpnext` to two named release tags (`infra/bench_update.sh upstream`), behind the same backup, restarts service |
| `infra/cloudbuild-upstream-auto.yaml` | Runs `infra/upstream_auto.py`: picks a soaked release pair, writes the pre-flight report, then updates and checks the test VM and the production VM with the same remote command as the upstream trigger |

**Substitutions used by the YAML files:**
| Substitution | Purpose |
|---|---|
| `_VM_NAME` | Target VM name |
| `_VM_ZONE` | Target VM zone |
| `_ALLOW_SKIP` | When `true`, skips gracefully if VM is not RUNNING (e.g. preempted spot VM) |
| `_FRAPPE_TAG`, `_ERPNEXT_TAG` | Upstream trigger only, both required: the release tags to install, like `v16.60.2`. Blank or anything else, and the run stops before it connects |
| `_PROD_VM_NAME`, `_PROD_VM_ZONE`, `_TEST_VM_NAME`, `_TEST_VM_ZONE` | Automatic trigger only: both VMs, since one run updates test and then production |
| `_DRY_RUN` | Automatic trigger only: `true` goes through every check, writes the report and the record, and installs nothing |

#### Runbook: pre-migrate backups and upstream updates

Since v1.839.0, nothing changes the production database without a backup first, and Frappe and
ERPNext move only to a release chosen on purpose. Both go through one script,
[`bench_update.sh`](bench_update.sh), run as the `frappe` user from the bench. Each deploy takes
a few minutes longer for the backup.

**Where the backups are.** `/home/frappe/frappe-bench/pre-migrate-backups/<UTC time>/`, one
directory per run (for example `20261119T201500Z`), readable only by `frappe`. Each holds one
`<time>-<site>-database.sql.gz` per site (`-database-enc.sql.gz` when backup encryption is on, as
it is on production) and bench's copy of the site config. The script keeps the newest three runs
and deletes older ones from that directory only; it never deletes the scheduled backups in
`sites/<site>/private/backups` or the offsite backup's files itself, but bench's own `backup`
command does delete some of the former on every run (see below). Before it starts, it checks that
the disk has free at least twice the newest kept backup plus a 5 GB margin
(`PRE_MIGRATE_MIN_FREE_MB`, default 5120), or the margin alone when no backup is kept yet.

**A site is a folder under `sites/` with a `site_config.json`.** That is bench's own rule
(`frappe.utils.get_sites`), and the script counts sites the same way. `sites/assets/` is not a
site, and neither is `sites/flow-server/`, which frappe 16.60 adds: neither is backed up, and the
script does not wait for a dump from either. Production has one site.

**How it was sized, and what to do when the disk runs short.** Measured on production on
2026-11-23, as `frappe` in the bench:

| | |
|---|---|
| One backup (the database, encrypted) | 681 MiB |
| Time for one backup | 2 min 50 s |
| Free on the bench's disk | 14 GB of 49 GB |
| The database before compression | about 5.8 GB |

- Three kept runs are about 2 GB.
- The check wants twice the newest backup plus the margin free before each backup: about 6.4 GB.
- That leaves about 5.6 GB of room before deploys begin to refuse. Free space fell by about 4 GB
  on the day of the 16.60 upgrade alone, so watch it.
- **When a deploy refuses for disk, grow the VM's disk or lower `KEEP` in the script. Never skip
  the backup** and never remove the step: the refusal is the backup doing its job. How to grow
  it: "Runbook: disk space on the production VM", below. A daily check warns before it comes to
  this.
- To measure again once the script is live: `time bash apps/erpnext_enhancements/infra/bench_update.sh backup`
  as `frappe` in the bench. It prints each file's size, keeps the backup among the three, and writes
  only into its own private directory. Do not point `bench backup` at `/tmp` or another shared
  directory to measure: see the next paragraph for what a backup holds.

**What a run holds, and why it is private.** Beside the dump bench puts a copy of
`site_config.json` (`<time>-<site>-site_config_backup.json`, with `-enc` in the name when
encryption is on). That copy is plain text in every case: bench encrypts the dump and the file
archives, not the config (`frappe/utils/backups.py:235` and `:371`-`:376` at v16.60.2). It holds
the database password and the backup encryption key the dump beside it was encrypted with, so a
run directory is as sensitive as `site_config.json` itself. Leave the runs where they are, owned by
`frappe`, and never copy one to a place more people can read.

**One run at a time.** Two locks, both `flock` (it ships in util-linux):

- **The bench's lock, `<bench>/.deploy.lock`.** An app deploy holds it as `frappe` for its whole
  chain, from before the fetch to after the redis flush, and `bench_update.sh upstream` holds it
  from before its first check until it ends. So one run's backup is never taken while another run
  is migrating, two migrates never overlap, and a deploy waits for an update a person is running
  by hand. It is taken before the fetch because the fetch replaces `bench_update.sh`, which a run
  already in progress is still reading.
- **The deploy user's lock, `~/.frappe-bench-deploy.lock` in the deploy user's home.** Both
  triggers' remote commands hold it from their first command until the restart has run, so two
  triggered runs never overlap anywhere. It is a second file because the `frappe` user cannot
  restart the bench, and the deploy user is not assumed able to open a file inside it.
- A run waits up to 900 seconds for each lock, and the build log says which way it went:
  `flock: getting lock took ... seconds`, or `flock: timeout while waiting to get lock`, after
  which the run stops with nothing changed. In a burst of merges a later deploy can time out
  this way. The run ahead of it fetches `main` when its own turn comes, so it has usually
  deployed that commit already: check the version on the site before you re-run. The build
  timeouts cover one wait (deploy 2100 s, upstream 3300 s).
- Nothing a run starts is handed either lock, so a process that outlives it (git's background
  gc, something a hook starts) cannot keep the next run waiting.
- A third lock, `pre-migrate-backups/.bench_update.lock`, lets one backup run at a time, also
  one taken by hand. `PRE_MIGRATE_LOCK_WAIT_S` (default 900) is the script's wait for it and for
  the bench's lock. No lock file is ever deleted.
- The restart a person runs after an update by hand is outside every lock. Hold merges until it
  is done.

**Who can read what.** The backups are readable by `frappe` only: the backup directory and each
run are 0700 and every file 0600. Everything else a run writes (the code it checks out, the
packages it installs, the assets it builds) is created under umask 022 whatever mask the caller
had, because nginx serves `/assets` and each app's public files from disk as `www-data`. A file
written 0600 there answers 403, and a later build overwrites it in place and keeps the mode.

**A backup gets its name only when it is whole.** bench writes into
`pre-migrate-backups/.partial-<UTC time>/`. The script renames that to `<UTC time>/` only after
bench has exited cleanly, every site has a database file, and each `.sql.gz` passes `gzip -t`
(an encrypted `-enc.sql.gz` is not gzip data and cannot be tested without its key, so on
production only its size is checked, and the log says so). So a run that
is stopped or killed partway (a build timeout, a dropped connection, Ctrl-C) never leaves a
cut-off dump under a name that looks like a backup. The script removes the unfinished directory
as it ends; when it was killed outright and could not, the next backup removes it. A directory
whose name starts with `.partial-` is never a restore source, and plain `ls` does not show it.

**What bench's own `backup` command deletes.** Verified in frappe v16.60.2. For each site,
`bench backup` (`frappe/commands/site.py:881`) calls `scheduled_backup()` and so `new_backup()`
(`frappe/utils/backups.py:569`, `:608`), whose first step (`:625`) is `delete_temp_backups()`
(`:651`-`:662`). That deletes every file in `sites/<site>/private/backups` whose ctime is at least
N hours old, where N is the site's `keep_backups_for_hours` config value, or **23** when it is
unset or 0 (`:655`). The folder is `get_backup_path()` (`:686`): `private/backups`, or the site's
`backup_path` config key. `--backup-path` does not change it, so the cleanup runs even though this
script writes elsewhere, and the CLI has no option to skip it. What that means:

- Every deploy now deletes the scheduled backups that are 23 hours old or older. Right after a
  deploy, only the last 23 hours of scheduled backups are left in `private/backups` (N hours when
  `keep_backups_for_hours` is set). Every scheduled `bench backup` already ran the same cleanup, so
  a deploy only brings it forward.
- Separately, Frappe's `hourly_maintenance` job `delete_downloadable_backups`
  (`frappe/hooks.py:327`, `frappe/desk/page/backups/backups.py:64`) keeps only the newest
  `backup_limit` sets there (System Settings, "Number of Backups", default 3).
- To keep scheduled backups longer, set `keep_backups_for_hours` in the site config, and copy any
  you want to keep out of `private/backups`. Do not make a folder inside `private/backups`: the
  cleanup tries to delete it like a file and fails, and that site's backup fails with it.
- The pre-migrate backups are outside `private/backups`, so neither cleanup touches them.

**What a failed backup looks like.** The deploy's build log ends with:

```
bench_update.sh: PRE-MIGRATE BACKUP FAILED: <reason>
bench_update.sh: this run migrated nothing and switched no app; stopping here.
```

and the build fails without the `✅ ... updated` line. Nothing after the backup ran: no code
reset, no migrate, no build, no redis flush, no restart. The deploy's order is fetch, Redis
check, backup, reset, so the site keeps running the release it had: the app's code, the database and the
running processes are unchanged, and only `infra/bench_update.sh` itself was taken from the new
commit. The reasons it names are not enough free disk, another backup still holding the lock
after the wait, `flock` not installed, `bench backup` exiting with an error, a site left
without a database file, and a dump that is not a whole gzip file. Fix the cause, then re-run the deploy
(`gcloud builds triggers run app-deploy-prod --branch=main`).

**Choosing the tags.** Pick a published release of each:
[frappe releases](https://github.com/frappe/frappe/releases) and
[erpnext releases](https://github.com/frappe/erpnext/releases), or
`git ls-remote --tags --refs https://github.com/frappe/frappe 'v16.*'`. Read the release notes
between the installed version and the new one. Production's current versions are in
`` SELECT app_name, app_version FROM `tabInstalled Application` ``, or on the VM in
`git -C apps/frappe describe --tags`. ERPNext declares the Frappe versions it supports in its
`pyproject.toml` (`[tool.bench.frappe-dependencies]`); a pair released the same week is the usual
choice. Only `v16.MINOR.PATCH` is accepted: no branch names, no betas, no other major version.

**Running the update.** Hold merges, update beta first, then production. The tags in these
examples are production's releases on 2026-11-23 (frappe v16.60.2, erpnext v16.60.0): name the
pair you chose above.

**A lower tag is refused.** The script installs exactly the pair it is given, so an example from
this page pasted after a later upgrade would take the apps back. It compares each tag with the
version the app declares now (`__version__` in `apps/<app>/<app>/__init__.py`), as versions and
not as text, and stops before anything changes when a tag is lower:
`<tag> is lower than the <app> that is installed (<version>); nothing was changed`.

- To go back on purpose, a person runs it in a shell on the VM with `ALLOW_DOWNGRADE=1` in front
  of the command. Neither trigger can allow it.
- The same version is not a downgrade, so the same command run again after a failure goes
  through.
- One thing the check cannot see: a bench on a branch head past its last release still declares
  that release's version, and installing that release's tag takes the later commits away. The
  run says so and goes on: `note: frappe declares 16.60.2, the same version as v16.60.2, but is
  at another commit (...); the checkout moves it to the tag`. Read that line before you let an
  update on such a bench continue.
- When the version cannot be read, the run stops and says how to go on without the check.

The two commands:

```bash
gcloud builds triggers run app-upstream-test --branch=main \
  --substitutions=_FRAPPE_TAG=v16.60.2,_ERPNEXT_TAG=v16.60.0
gcloud builds triggers run app-upstream-prod --branch=main \
  --substitutions=_FRAPPE_TAG=v16.60.2,_ERPNEXT_TAG=v16.60.0
```

By hand on the VM it is the same script, and this is the only supported way to update by hand
too (never `bench update`, `bench switch-to-branch` or a `git pull` in `apps/frappe`):

```bash
sudo -iu frappe
cd ~/frappe-bench
bash apps/erpnext_enhancements/infra/bench_update.sh upstream v16.60.2 v16.60.0
exit
sudo systemctl restart frappe-bench
```

It takes the bench's lock, checks both tags, that `apps/frappe` and `apps/erpnext` have no
changes to tracked files, fetches both tags, checks that neither is a downgrade and that both
Redis instances answer, all before it changes anything;
then it takes the backup, checks out the two tags (a detached checkout, so no later command
follows a branch), and runs `bench setup requirements`, the Redis check again, `bench --site all
migrate` and `bench build`. It prints each app's previous commit. If a step after the checkout
fails, it says so, names the backup directory and the previous commits, and leaves the bench
unrestarted.

**Redis must be running before a migrate.** Frappe reads a cache that is down as an empty one
instead of stopping, so a migrate started then fails partway through, after it has already changed
the database (on 2026-11-23 two migrates in a row stopped that way, at fixture sync). The script
therefore asks both instances the bench is configured for, `redis_cache` and `redis_queue`, the
way frappe finds them (`frappe/config.py:123`-`:129` at v16.60.2: an environment override, then
`sites/common_site_config.json`, then frappe's default), with the bench's own Python and Redis
client. To ask by hand, at any time, without changing anything:

```bash
sudo -iu frappe
cd ~/frappe-bench
bash apps/erpnext_enhancements/infra/bench_update.sh redis
```

It prints one line for each instance and exits non-zero when either is not ready:

```
bench_update.sh: redis_cache at redis://127.0.0.1:13000 did not answer: ConnectionError: ...
bench_update.sh: redis_queue at redis://127.0.0.1:11000 answers
bench_update.sh: Redis is not ready, and a migrate started now would stop partway; nothing was changed. Start Redis (sudo systemctl start frappe-bench starts both instances), then run the same command again
```

- **Do not stop the bench before an update or a migrate.** Stopping `frappe-bench` stops both
  Redis instances with it, on a VM cut over to gunicorn (they are `PartOf` the umbrella unit) and
  on one still on the development Procfile alike.
- When the check fails before the backup, nothing was changed. When it fails just before the
  migrate, the code is already at the new tags and nothing was migrated: start Redis and run the
  same `upstream` command again.
- **Every app deploy asks first too.** `infra/cloudbuild-deploy.yaml` runs the check after the
  fetch and before its backup, with the script it has just fetched. When it fails, the build
  log ends with the lines above and no `✅ ... updated` line, and nothing else ran: no backup,
  no code reset, no migrate, no build, no redis flush, no restart. Start Redis, then re-run
  the deploy (`gcloud builds triggers run app-deploy-prod --branch=main`).
- A queue instance that asks for a sign-in counts as up (frappe signs in to it with a user of
  its own); a cache instance that refuses the sign-in does not. An instance reached through
  Redis Sentinel is not checked, and the output says so.

**What an update installs and builds.** Read in frappe at v16.60.2, the release that added the
Studio and Flow frontends:

- `bench setup requirements` installs each app's Python packages and the JavaScript packages of
  each app's root `package.json`.
- `bench build` installs and builds everything else itself, on every run: frappe's
  `studio/frontend` and `flow` apps (`esbuild/esbuild.js:143`-`:149`, `:567`-`:581`) and its island
  toolchain (`frappe/commands/utils.py:100`, `ui/vite/island/toolchain.js`). No separate step is
  needed, and the first build after such a release takes longer than usual.
- Neither installs operating-system packages. A release that needs new ones lists them in its
  `pyproject.toml` under `[deploy.dependencies.apt]`: v16.60.2 lists `libgl1` and `libglib2.0-0`
  ([the file at that tag](https://github.com/frappe/frappe/blob/v16.60.2/pyproject.toml)). Read
  that list for the release you are moving to, and install anything new as root
  (`sudo apt-get install <package>`) before you run the update.

**The other apps on the bench (not moved by this path).** `upstream` moves only `frappe` and
`erpnext`. The bench's other apps that `bench update` used to move (`payments`, `telephony`,
`newsletter`, `frappe_assistant_core`) are not moved by either trigger. A person updates each one,
to a named tag or commit, with the pre-migrate backup first:

```bash
sudo -iu frappe
cd ~/frappe-bench
# Hold the bench's lock in this shell, so no deploy or update runs meanwhile. It is released
# when you leave the shell with `exit` below. If it times out, another run is going: stop here.
exec 9>>.deploy.lock && flock --verbose -w 900 9
# Both Redis instances must answer; if it says Redis is not ready, stop here.
bash apps/erpnext_enhancements/infra/bench_update.sh redis
# Take the pre-migrate backup; if it prints PRE-MIGRATE BACKUP FAILED, stop here.
bash apps/erpnext_enhancements/infra/bench_update.sh backup
# Note the commit the app is on now, to go back to.
git -C apps/<app> rev-parse HEAD
# Fetch from the app's remote (bench names it upstream; `git -C apps/<app> remote` lists them).
git -C apps/<app> fetch --tags upstream
# Check out exactly the named tag or commit, detached, so nothing follows a branch.
git -C apps/<app> checkout --detach <tag-or-commit>
# Install the app's Python and JavaScript requirements for that version.
bench setup requirements
# Apply the app's schema changes and patches to every site.
bench --site all migrate
# Rebuild the asset bundles.
bench build
exit
# Restart every bench process.
sudo systemctl restart frappe-bench
```

**Restoring a pre-migrate backup.** This replaces the whole database with the copy taken just
before that migrate: everything written since is lost. Hold merges first, and pause deploys.

```bash
sudo -iu frappe
cd ~/frappe-bench
ls pre-migrate-backups/                      # newest last; a .partial-* one is never a backup
ls -l pre-migrate-backups/<run>/
# Put the code back to what the backup was taken under, when it changed:
#   upstream update: git -C apps/frappe checkout <previous commit>   (and the same for erpnext:
#                    the record's "Commits Before the Update", which the failed run also
#                    printed; for a failed re-run, the first attempt's), then: bench setup requirements
#   app deploy:      git -C apps/erpnext_enhancements reset --hard <previous commit>
# The file name ends -database-enc.sql.gz when backup encryption is on (it is on production).
bench --site <site> restore /home/frappe/frappe-bench/pre-migrate-backups/<run>/<time>-<site>-database-enc.sql.gz
bench build
bench --site <site> clear-cache
exit
sudo systemctl restart frappe-bench
```

`restore` asks for the database root password. The next merge to `main` deploys again, so revert
the change on `main` before you lift the hold.

After restoring an **upstream** update, the automatic update sees the restore by itself when each app
is back on the commit its Platform Update names under *Commits Before the Update* and the database
agrees. Those are the first attempt's commits, and its *Backup Taken Before the Update* the first
attempt's backup, even after a failed re-run: a re-run starts from the switched commits, and its own
backup is of the half-migrated database (a failed re-run prints both the same way, and says which is
which). If you put the code anywhere
else, clear the update's mark, or every automatic run ends ATTENTION ("switched the code and never
finished"):

```bash
sudo -iu frappe bash -c 'cd ~/frappe-bench && bash apps/erpnext_enhancements/infra/bench_update.sh clear-mark'
```

It takes the bench's run lock, so it waits for a deploy, and it keeps the old line beside the mark as
`upstream-auto/upstream-state.cleared`.

**Restoring an encrypted backup.** Production's backups are encrypted, so a restore needs the
site's backup encryption key (read at frappe v16.60.2, `frappe/commands/site.py:257`-`:274`):

- **On the same site, nothing extra.** `restore` sees that the file is encrypted and reads the key
  from that site's `site_config.json` (`backup_encryption_key`). It says
  `Encrypted backup file detected. Decrypting using site config.` It needs `gpg` and `file`
  installed, and it decrypts beside the file, so the backup directory needs room for the file once
  more.
- **On another machine, or after the site's config was replaced,** pass the key:
  `bench --site <site> restore <file> --encryption-key <key>`. The key that fits a dump is the
  `backup_encryption_key` in the config copy that sits beside it in the same run directory.
- **A wrong or missing key** ends with `Decryption failed. Please provide a valid key and try
  again.` before the database is touched. When the site's config has no key at all, frappe makes a
  new one and writes it there, and that key does not fit: take the right one from the run's copy.
- **Never print the key, paste it into a ticket or a chat, or let it reach a build log.** Read it
  on the VM, as `frappe`, and type it where it is needed. A key typed on a command line stays in
  the shell's history: remove that line afterwards (`history -d <number>`).
- Without the key an encrypted dump cannot be read by anyone. The copies beside the dumps are the
  only ones on the VM, so the same holds for a copy of a backup kept elsewhere: keep its config
  copy with it, as protected as the dump.

#### Runbook: automatic updates

Since v1.864.0, Frappe and ERPNext can update themselves on a schedule. They use the same script
and the same remote command as the upstream trigger above. The operations manager picked the policy on 2026-11-30:

- **Schedule:** Monday to Thursday nights at 02:45 Mountain, which means Tuesday to Friday
  mornings. That is after the 02:00-02:15 offsite backup, with somebody at work the next morning.
- **Soak:** a 2-day wait after GitHub publishes a release.
- **Approval:** automatic, but a flagged release waits for his approval.
- **Test site:** production holds when the test VM cannot be updated first. Approving the held
  release sends it to production without test.

The design and its reasons are in [`docs/automatic-upstream-updates.md`](../docs/automatic-upstream-updates.md).

> **The test VM does not exist today.** App deploys have logged `test-erpnext-spot-vm` as
> `NOT_FOUND` since September 2026. Until it is back:
> - every release waits for **Approve**;
> - every approved release goes to production **untested**.
>
> Decide whether to bring a test VM back before switching this on.

| Piece | Where |
|---|---|
| The schedule | Cloud Scheduler job `app-upstream-auto` in `var.region`, cron `var.upstream_auto_schedule` (`45 2 * * 2-5`, `America/Denver`). It publishes to the Pub/Sub topic `app-upstream-auto` and never retries |
| The build | Trigger `app-upstream-auto`, started by that topic, on `main`; file [`cloudbuild-upstream-auto.yaml`](cloudbuild-upstream-auto.yaml). The topic, trigger and job are in [`upstream_schedule.tf`](upstream_schedule.tf) |
| The logic | [`upstream_auto.py`](upstream_auto.py), standard library only. The upstream files it watches beyond `hooks.py` are in [`upstream_watch.json`](upstream_watch.json) |
| On each VM | `bench_update.sh state`, `record` and `health`, beside `upstream` |
| In ERPNext | **Platform Update Settings**: the off switch, who is emailed, the soak, pins, the window. One **Platform Update** record per release pair ([module README](../erpnext_enhancements/platform_updates/README.md)) |
| The alert | A log-based alert policy that emails `var.upstream_auto_alert_email` when a build log says `UPSTREAM-AUTO: FAILED` or `ATTENTION`, when one of these builds fails before it can say why (its source, the deploy key, its account), or when Cloud Build stops one. Those are the nights a broken production cannot send its own email |
| The build's identity | `sa-upstream-auto-build`, defined in `upstream_schedule.tf`, unless `upstream_auto_build_sa = false` |

**The build's own service account.** By default (`upstream_auto_build_sa = true`) the build runs
as `sa-upstream-auto-build`, not as the Terraform provisioner every other trigger uses (which can
edit IAM and run `infra-prod-destroy`). It holds only:
- the deploy key secret;
- `roles/iap.tunnelResourceAccessor`;
- `roles/compute.viewer`, to describe the VMs and read the project's ssh keys;
- `roles/cloudbuild.builds.viewer`, for the builds gate and its own start time;
- `roles/logging.logWriter`;
- `roles/cloudbuild.readTokenAccessor` on the repository connection.

The Cloud Build service agent also gets `roles/iam.serviceAccountUser` on this one account, the grant
`iam.tf` gives it on the provisioner, so that it can start the trigger's builds as the account.
Neither that grant nor the read-token role has been proven necessary on a real build (fetching the
source from a 2nd-gen repository, for the role). If the dry run fails before the script starts, read the build log, and set
`upstream_auto_build_sa = false` to fall back to the provisioner meanwhile.

**pyarrow's allocator.** `ARROW_DEFAULT_MEMORY_POOL=system`, the setting that ended the 2026-12-01
crash loop, is in the repository now. While the VM runs honcho, the startup script keeps the operations manager's
hand-made drop-in on `frappe-bench.service` (the same path and the same two lines) on every boot.
Every production unit carries the setting itself (`infra/configs/systemd/`), so the gunicorn cutover
does not lose it: its step 6 removes the honcho-era drop-in, which `install_bench_units.sh` refuses,
and `--rollback` writes it back (`infra/docs/production-web-tier.md`). On a VM that is cut over, the
startup script removes a leftover drop-in before its refresh of the units.

**Why Pub/Sub.** Running a trigger through its API takes `cloudbuild.builds.editor` plus actAs on
the trigger's service account. That account is the Terraform provisioner, so the scheduler could have
started any trigger as it, `infra-prod-destroy` included. With Pub/Sub, the scheduler (Cloud
Scheduler's own service agent) only publishes to one topic, which starts this one trigger with its
fixed configuration.

**What a run does, in order.** Every check comes before anything changes, and a check it cannot
read counts as closed.

1. **Gates.** The run stops with nothing changed when one of these holds.
   - **SKIPPED:**
     - another Cloud Build build is running, or one finished in the last 30 minutes (a deploy
       started within about 30 minutes of another has failed before; a merge starts a deploy within
       seconds, so this covers a merge in flight too);
     - the automation is switched off;
     - a Platform Update is left **Failed** (the operations manager was emailed when it failed);
     - the bench's lock is held, or a migrate holds `sites/<site>/locks/bench_migrate.lock`, or a
       `bench migrate` process is running (a migrate VM-side work outlives its build);
     - the offsite backup is running;
     - it is outside the update window (02:30-05:00 site time by default);
     - a bench unit (`frappe-bench.service`, and `frappe-bench-frappe-web.service` once the VM is
       cut over) was restarted by a person or a deploy less than 30 minutes ago: it is left to settle;
     - prod does not run this build's commit of `erpnext_enhancements` (v1.877.0): a merge is waiting
       for its prod approval, and the pre-flight reads `main`'s fixtures and hooks, not prod's. The
       build's commit is its `$COMMIT_SHA`, or `main`'s tip read from GitHub when that is blank; prod's
       is `app_commit` from `bench_update.sh state`. It is checked after every ATTENTION gate below,
       so those still alert while prod is behind, and an approved Retry of an unfinished update is not
       held by it. Approving the waiting deploy clears it; rejecting it does not, until a fix or revert
       is merged and approved (`WORKFLOW.md`, "Approving a prod deploy").
   - **ATTENTION:**
     - a record is left **Running**: only a killed build leaves one;
     - a bench unit **restarted itself** in the last 30 minutes (systemd's `NRestarts` above 0), is
       not active, or cannot be read. Every unit is named, not only the first. The 30 minutes are
       `RECENT_RESTART_S`: a loop that stopped longer ago than that, on a unit up since, does not
       count, and a unit restarted by hand resets its count. That is the 2026-12-01 crash loop: the development server
       segfaulted fifteen times, each crash took both Redis instances down, and a migrate started then
       lost Redis partway. Read `journalctl -u <unit>` (the VM's journal is in UTC) first;
     - an app has changes to tracked files (`islands/yarn.lock`, which every build rewrites, does not
       count, and is put back before the checkout);
     - the last `bench_update.sh upstream` switched the code and never finished. `upstream` writes
       `upstream-auto/upstream-state` in the bench: `started <frappe> <erpnext> <time> <commits
       before> <backup>` before the switch, `finished ...` after the build. A started line alone
       means its migrate, an `after_migrate` hook or its build failed. That is seen even when frappe
       had already stamped the new versions, which it does before `after_migrate` and before the
       build. A started line does **not** count when the update was settled:
       - **restored:** the code is on the commits it names, and the database agrees with the code;
       - **finished:** its record is Succeeded, and code and database are at its tags (a `finished`
         line that could not be written).

       Settled any other way (finished with `bench migrate` and `bench build`, restored onto other
       commits), run `bash apps/erpnext_enhancements/infra/bench_update.sh clear-mark` as frappe on
       prod. The backup the mark names is never pruned while the mark stands;
     - prod's code and database disagree, for **any** installed app: `__version__` on disk against
       `tabInstalled Application`. For frappe and erpnext that is a half-finished update. For another
       app (on 2026-12-01, erpnext_enhancements at 1.851.0 on a database at 1.849.1) it is a deploy
       whose migrate stopped: re-run `app-deploy-prod`;
     - this build's commit of `erpnext_enhancements` cannot be read (`$COMMIT_SHA` blank and GitHub
       unreadable), or prod does not report its own (`bench_update.sh` older than v1.877.0);
     - a build list or prod's state cannot be read.

   For an unfinished frappe/erpnext update, the message names the button that settles it: **Retry**
   on a Failed or Running record, **Approve** on a waiting one. The next run then runs `upstream`
   again on prod with the same tags, **without the test stage**: that ran (or Approve waived it) when
   the update started, and the test VM cannot show what prod's half-finished state will do. The same
   version is not a downgrade, so the migrate and the build run again. It does so only on a person's
   Approve or Retry pressed after the mark, that is, with that update's failure known (this
   automation's own failure always leaves the record Failed or Running, so it always takes a Retry).
   An approval given before someone else's run failed (the manual trigger) is not one, and with no
   record for that pair, or no mark at all, there is no button: finish it by hand with the same
   `bench_update.sh upstream` command, or restore.
2. **The pair.** The newest published `v16.MINOR.PATCH` release of each app on GitHub (never a
   prerelease or a draft; the releases feed stands in when the API refuses). It must be at least
   `soak_days` old, not above a pin, and never lower than installed. ERPNext is chosen first. Frappe
   follows it up to ERPNext's minor version (or its own, when Frappe is already ahead). An ERPNext
   release whose Frappe partner is still soaking waits for it. Nothing new: `DONE up to date`.
3. **The pre-flight report.** A shallow fetch of both tags of each app that moves, and a diff. A
   flagged release waits for approval. It flags:
   - new or removed fields on a DocType whose field order we set (`property_setter.json`). This is
     how Project broke at 16.60 (`tests/test_project_budget_tab_layout.py`), and the report flags
     exactly that move when replayed;
   - a removed field our Custom Fields are placed after;
   - changed default permissions on a DocType we give Custom DocPerms;
   - a new patch that touches permissions (`DocPerm`, `permlevel`, `Role Profile`, the Role
     DocType, ...). erpnext 16.61.0 had two (`restrict_customer_group_permissions` and
     `restrict_employee_project_perms_to_select`);
   - a function we override (`override_whitelisted_methods`) or monkeypatch whose arguments
     changed, or that is gone. Any other change to such a file is a note;
   - new OS packages (`[deploy.dependencies.apt]`), which a person installs as root first.

   A changed controller of a DocType we override (Task, Quality Action, Address) is a note, not a
   flag. A Frappe outside the range ERPNext declares, or a range it cannot read, is **refused**: the
   run ends ATTENTION, and no approval overrides it.
4. **Test, then production.** The Running record is written on prod first; if it cannot be, nothing
   is touched. Then the test VM gets the update, a restart and the health check. Next every gate is
   read again from a fresh read of prod: the switch, a Skip pressed meanwhile, the window, the lock,
   a migrate, local changes, the bench's units, versions that moved. Each ends the run as it would
   at the start: local changes or a crash loop found now end it ATTENTION, not SKIPPED. Prod is not
   started unless an update, a health check and the records' writes still fit in the build's
   10800 s. Those hold a whole test stage and all of prod's, so a slow test stage does not leave prod
   SKIPPED for time (no alert fires on SKIPPED). Then production gets the same. When the test VM is
   not `RUNNING`, production holds for **Approve** (Platform Update Settings can say otherwise).
5. **The health check**, after each restart:
   - `/api/method/ping` answers 200 on the web workers, for up to three minutes. They are asked
     directly at 127.0.0.1:`webserver_port`, where gunicorn listens after the cutover and `bench serve`
     under honcho before it (prod still runs honcho);
   - then **a five-minute watch** of the bench's units (`UPSTREAM_HEALTH_WATCH_S`). It fails when one
     restarted itself, came up again, or is not active at the end. A crash loop answers between its
     crashes, so a single look passes it;
   - then the ping again, and `/login`, which must answer 200;
   - one hashed bundle named in `sites/assets/assets.json` is on disk and answers 200 through nginx
     (127.0.0.1:80). The 2026-11-23 outage answered the ping and read the database while every
     page errored;
   - `tabInstalled Application` shows both new versions;
   - no new **kind** of Error Log since the update began: a title not seen in the 7 days before.
     For a retry, that means before its first attempt. Recurring kinds are listed and do not fail it;
   - no DocType deleted since then (`bench migrate` force-deletes a DocType whose controller fails to
     import, and exits 0).
6. **The record and the email.** ERPNext emails the addresses in Platform Update Settings when a
   release waits for approval, installs, or fails.

Every run ends on one line in the build log: `UPSTREAM-AUTO: DONE`, `SKIPPED`, `FAILED` or
`ATTENTION`. The build fails on the last two, and the alert fires.

**Turning it on** (the steps are on the operations manager's Task in ERPNext, with the exact commands):

1. Merge the PR; the deploy installs the Platform Updates module.
2. Apply the shared state (`terraform apply -var-file=shared.tfvars` in `infra/`, with
   `upstream_auto_alert_email` set in the gitignored `shared.tfvars`). It adds the topic, the trigger,
   the scheduler job and the alert, and enables the Cloud Scheduler and Pub/Sub APIs. To stage it,
   apply with `upstream_auto_paused = true` and unpause after the checks below.
3. Dry run, then read the build log and the Platform Update it writes. A dry run proves the build,
   its service account, ssh to prod and the health check against prod as it stands. It does **not**
   prove the topic or the scheduler: `gcloud builds triggers run` starts the trigger directly. Step 4
   does that:
   ```bash
   gcloud builds triggers run app-upstream-auto --region=us-east1 --substitutions=_DRY_RUN=true
   ```
4. Run the scheduler job once, and check that a build starts. That is the only check of the
   scheduler, the topic and the trigger's Pub/Sub wiring. **It is a live run**, guarded only by the
   ERPNext switch, so first check that **Install Releases Automatically** is still unticked. A paused
   job may refuse a manual run: resume it first (`gcloud scheduler jobs resume app-upstream-auto
   --location=us-east1`) if it was applied paused.
   ```bash
   gcloud scheduler jobs run app-upstream-auto --location=us-east1
   ```
   Either last line proves the wiring: `UPSTREAM-AUTO: SKIPPED a build finished less than 30 minutes
   ago (...)` within half an hour of step 3's dry run, or `UPSTREAM-AUTO: SKIPPED automatic updates
   are switched off` after that.
5. In ERPNext, **Platform Update Settings**: add the email addresses, tick **Install Releases
   Automatically**, save.

**When a release waits.** Open its **Platform Update**. Read the pre-flight report and the release
notes it links, and check what it flagged (for a field-order flag: the form, in a local bench while
there is no test VM). Then either:
- **Approve:** it installs at the next scheduled run, without the test site if the test VM is down;
- **Skip This Release:** a newer release gets its own record. Skipped is final: a run already going
  never undoes it.

**When a run fails.** The record says **Failed**, and the email and the build log say why. Nothing
installs again until a person presses **Retry** (unlike Approve, it does not skip the test site,
except to finish prod's own interrupted update, below) or **Skip** on that record. An update that refused before it changed anything (local changes, a lock,
Redis down before the backup, no disk for the backup) is not a failure: the record goes back to
Queued or Approved, and the run ends ATTENTION. The update stopped where `bench_update.sh` stops:

- **Failed on the test VM:** production was not touched. Fix the cause, then Retry.
- **Failed on production after the code switch:** the database may be partly migrated, and the new
  code may already be serving. The bench was not restarted, but under gunicorn its workers recycle
  (`max_requests` 5000) and import from disk. **Do not wait.** While the record is Failed, later runs
  end SKIPPED ("... is Failed; nothing installs until it is retried or skipped"). Either:
  - **Retry**, once the cause is fixed. The next run in the window sees the unfinished update and
    runs `upstream` again on prod with the same tags, without the test stage, even while the test VM
    is down: one night, no Approve. The same version is not a downgrade, so the migrate runs again.
  - **Restore.** The record's *To Go Back* section has the pre-update backup directory and the commit
    each app was on; follow "Restoring a pre-migrate backup" above with them. After a failed
    re-run they are still the first attempt's: the re-run's own backup, of the half-migrated database,
    is only in the record's log. Only production's values are recorded there; a test VM's failure
    names its own backup in the log. Put each app back on exactly those commits, and the next run sees
    the update as restored. Then **Skip** the release,
    or **Retry** it once the cause is fixed.
- **Updated, but the health check failed:** read what it says first. A new kind of Error Log may be
  harmless. A page that errors, a missing bundle, wrong versions or a deleted DocType are not.
  Restore as above when in doubt, then Skip the release, or Retry once the cause is fixed.
- **A record left Running** means a build ended without finishing (a timeout, a cancel, a lost VM);
  every later run ends ATTENTION until it is settled. Read the build log and check prod's versions
  (`` SELECT app_name, app_version FROM `tabInstalled Application` `` against
  `git -C apps/<app> describe --tags`), then Retry or Skip.

**Off switches and pins.**
- **Install Releases Automatically:** untick it in Platform Update Settings. A run reads it at its
  start, and again before production. It never stops an update already running on a VM; that ends
  as it ends.
- **Pause the job:** `gcloud scheduler jobs pause app-upstream-auto --location=us-east1`. Set
  `upstream_auto_paused = true` to keep it paused across applies.
- **Remove it:** `upstream_auto_schedule = ""` removes the job, the topic and the trigger.
- **Pins:** **Never Install Frappe Above** and **Never Install ERPNext Above** take a tag such as
  `v16.60.2`, and hold that app at or below it.

The manual trigger and the script by hand keep working whatever these say.

**What it does not do.** It moves only frappe and erpnext; payments, telephony, newsletter and
frappe_assistant_core still go by hand, as above. It installs no OS packages (the report flags them).
And it never downgrades: going back is a restore.

**IAM**: Cloud Build SA is granted `iap.tunnelResourceAccessor` role for IAP SSH. The automatic update's scheduler holds no role of ours: Cloud Scheduler's own service agent publishes to the `app-upstream-auto` topic, which starts that one trigger. The automatic build runs as `sa-upstream-auto-build`, with the roles listed under "The build's own service account" above, and never as the provisioner unless `upstream_auto_build_sa = false`. Trigger configs reference YAML paths via `cloudbuild_deploy_yaml_path` / `cloudbuild_upstream_yaml_path` variables.

#### Runbook: disk space on the production VM

**The two disks.** Both are Balanced persistent disks in `us-east4-a`, on the snapshot schedule
`prod-vm-snapshots` (daily at 05:00 UTC, kept 7 days, stored in the `us` multi-region).

| Disk | Size (2026-11-30) | Mounted at | Holds |
|---|---|---|---|
| `prod-erpnext-boot-east4` | 50 GB | `/` | Debian, `/home/frappe/frappe-bench` (apps, `env/`, node_modules, built assets, `logs/`), the pre-migrate backups, `/tmp` (MariaDB's `tmpdir`), `/var/log`, apt's cache |
| `prod-erpnext-data-east4` | 200 GB | `/data` | MariaDB (`@@datadir` is `/data/mysql/`, about 5.8 GB on 2026-11-30), and `/data/frappe-sites`, which the bench's `sites/` links to: the site folder, its uploaded files, its scheduled backups and the built assets |

**The boot disk is the one that fills.** It had 14 GB free on 2026-11-23 and 9.7 GB on 2026-11-30,
after the 16.60 and 16.61 updates; each Frappe/ERPNext upgrade has cost it a few GB. Deploys refuse
once it falls below twice the newest pre-migrate backup plus 5 GB (about 6.4 GB; see the runbook
above). The data disk had about 178 GB free.

**Terraform does not own these disks or their snapshot schedule.** `prod.tfvars` attaches both by
self-link (`boot_disk_source_attach`, `data_disk_source_attach`), so the compute-vm module creates
no `google_compute_disk` for them, and `vm_boot_disk_size` / `vm_data_disk_size` never reach them.
Their size is a fact about GCP, not about this repository: growing one with `gcloud` makes no
Terraform drift, and no `.tf` change goes with it. `gcloud compute disks list --project
erpnext-465317` shows the current sizes. Update the table above and `docs/GCP_SETUP.md` when one
changes.

**Watching it.** `erpnext_enhancements.utils.disk_space.check_disk_space` runs daily. When a
filesystem the site needs has less than 15 GiB or 10% free, whichever is larger, or under 5% of
its inodes, it writes an Error Log row titled *Disk space low on the server*, and the `Error Log`
Notification emails it to the *Error Log Recipient* role. It repeats daily while the disk stays
low.
- **The disk that holds the pre-migrate backups has a second rule:** this script's own refusal
  point plus 5 GiB. The refusal point is twice the newest kept run plus `PRE_MIGRATE_MIN_FREE_MB`,
  read from the same directory, `PRE_MIGRATE_BACKUP_DIR` included. The alert names that point and
  says when deploys already refuse.
- **Why 15 GiB and not 10.** One upgrade took about 4 GB, so a 10 GiB alert could arrive on the
  same day deploys began refusing.
- **Changing the general rule,** live, with no deploy:
  `bench --site <site> set-config disk_space_alert_min_free_gib 20` (or
  `disk_space_alert_min_free_percent`). The deploy rule cannot be lowered. To see what it measures, as `frappe` in the bench:
`bench --site <site> execute erpnext_enhancements.utils.disk_space.check_disk_space`.

**The Ops Agent is installed but cannot send anything (found 2026-11-30).**
- **How it got there.** A console-made VM Manager policy installed it:
  `goog-ops-agent-v2-template-1-7-0`, which targets VMs labeled `goog-ops-agent-policy`.
- **Why it fails.** The VM's service account (`tf-vm-production-erpnext-stand@…`, made by the
  compute-vm module) holds no project roles. So every metric and log write is refused with
  `PermissionDenied`, and the agent logs each refusal, with a stack trace, to syslog and the
  journal. Those were the largest growing files on the boot disk.
- **The fix (the operations manager chose it on 2026-11-30: keep the agent, make it work, no per-process metrics).**
  - `iam.tf` (`compute_vm_observability`) grants that service account `roles/logging.logWriter` and
    `roles/monitoring.metricWriter`, the pair the Ops Agent documents and `mig.tf` grants the MIG's
    account. `prod.tfvars` turns it on (`grant_vm_observability_roles`). The VM already has the
    `cloud-platform` scope.
  - `configs/ops-agent.yaml` is installed as `/etc/google-cloud-ops-agent/config.yaml`. It
    redefines the built-in `metrics_filter` processor to exclude `agent.googleapis.com/processes/*`,
    one series per process per metric and by far the largest share of the billable volume.
    Everything else stays at the agent's defaults. `startup_script.sh` installs it on every boot
    when it differs, and rolls back if the agent won't start with it.
  - What you get: disk, memory and CPU figures in Cloud Monitoring that can alert even while the
    bench is down, and an off-VM copy of the syslog files in Cloud Logging. The agent reads
    `/var/log/syslog` and `/var/log/messages` by default, not the journal directly: the journal
    reaches it through rsyslog.
  - **What else it ships, once `logWriter` lands.** `/var/log/syslog` carries the stdout and
    stderr of the bench's units, the web tier and socketio included, so Python tracebacks, and
    whatever values they print, become readable in Cloud Logging. Anyone with log-viewer rights on
    the project can read them (`roles/logging.viewer`, and the basic Viewer, Editor and Owner
    roles). Review who holds those before the grant, or add a logging exclusion.
  - What it costs: metrics are billed by volume past a free 150 MiB a month per billing account, at
    $0.258 per MiB; logs past a free 50 GiB a month per project. Look at Billing a week after the
    change.
  - Applying it: only the two grants, with
    `terraform plan -var-file=prod.tfvars -target=google_project_iam_member.compute_vm_observability`
    first; it must say 2 to add, 0 to change, 0 to destroy. The startup-script change reaches the
    VM's metadata at the next full apply. Until then, the config is copied by hand (the ERPNext
    Task has the steps).
  - **A full apply replaces all of the VM's metadata.** The compute-vm module passes `metadata`
    to `google_compute_instance`, and that argument is authoritative. So a full apply does two
    things:
    - It pushes every startup-script change not yet applied.
    - It deletes every instance metadata key set outside Terraform. On 2026-11-30 that was
      `enable-osconfig`, which the console-made Ops Agent policy relies on, and `ssh-keys`.
    Before any full apply, list the keys:
    `gcloud compute instances describe production-erpnext-standard-vm --zone us-east4-a --project erpnext-465317 --format="value(metadata.items[].key)"`.
    Then read the plan's `metadata` diff line by line. To keep a key, add it to `compute_vm.yaml`
    first. The targeted apply of the two grants above touches no metadata.
  - The way back: remove the label `goog-ops-agent-policy` from the VM and
    `sudo apt-get remove google-cloud-ops-agent`.

**Finding where the space went.** All read-only, as any user with `sudo`:

```bash
df -h -x tmpfs -x devtmpfs
lsblk -f
sudo du -xh --max-depth=1 / 2>/dev/null | sort -rh | head -20
sudo du -xh --max-depth=2 /home/frappe 2>/dev/null | sort -rh | head -25
sudo du -xh --max-depth=1 /var /var/log /tmp 2>/dev/null | sort -rh | head -20
journalctl --disk-usage
```

`-x` keeps `du` on one filesystem, so `/data` is not counted under `/`.

**Freeing space without growing the disk.** Each of these is safe on its own. Look at what each
would remove before running it, and note that none can be undone:

- apt's downloaded packages: `sudo apt-get clean`.
- The systemd journal beyond a size: `sudo journalctl --vacuum-size=500M`. Nothing caps it on
  production; a drop-in `/etc/systemd/journald.conf.d/size.conf` with `[Journal]` and
  `SystemMaxUse=500M`, then `sudo systemctl restart systemd-journald`, keeps it there.
- The bench's `logs/worker.log`, which no logrotate rule covers: the workers open it with `>>`
  (`configs/systemd/`), so `sudo -u frappe truncate -s 0 /home/frappe/frappe-bench/logs/worker.log`
  empties it safely while they run.
- Old pre-migration copies of the site folder and database, left on the boot disk by the July 2026
  move to this VM (about 6.6 GB on 2026-11-30). Copies like these hold credentials. Where they are
  and how to handle them is on the ERPNext Task, not here, because this repository is public.
  Lock them down first (reversible); delete them only as a separate step, after checking that the
  offsite and pre-migrate backups cover them.
- Kernels and packages nothing needs any more: `sudo apt-get autoremove --dry-run` lists them, then
  `sudo apt-get autoremove`. Never remove the running kernel (`uname -r`).
- The frappe user's package caches (pip, yarn, npm): `sudo -iu frappe du -sh ~/.cache ~/.npm` first.
  They are rebuilt on demand, at the cost of slower installs during the next update.
- **Never delete a backup to make room** without first checking that a newer one exists and has
  reached the offsite copy. The pre-migrate backups are pruned to three by `bench_update.sh`
  itself; lower its `KEEP` instead of deleting runs by hand.

**Growing a disk: online, no downtime, and it cannot be shrunk afterwards.** Balanced PD in
`us-east4` costs **$0.11 per GiB-month** (Cloud Billing catalog, SKU "Balanced PD Capacity in
Virginia", read 2026-11-30): 50 GB more is $5.50 a month. Snapshots are charged on the data they
store ($0.065 per GiB-month in `us`), not on the disk's size, so growing a disk does not change
their cost by itself.

1. Optional, before you start: a snapshot now, beside the daily ones. It is kept until you delete
   it.
   `gcloud compute disks snapshot prod-erpnext-boot-east4 --zone=us-east4-a --project=erpnext-465317 --snapshot-names=prod-erpnext-boot-pre-resize-YYYYMMDD --storage-location=us`
2. Grow the disk, while the VM runs:
   `gcloud compute disks resize prod-erpnext-boot-east4 --size=100GB --zone=us-east4-a --project=erpnext-465317`
3. On the VM, grow the partition and the filesystem into the new space. `lsblk` shows the disk's
   new size and whether the root partition followed. If it did not, with the names `lsblk` shows:
   `sudo growpart /dev/<disk> <partition number>` (from the `cloud-guest-utils` package), then
   `sudo resize2fs /dev/<root partition>`. Read the names off `lsblk` every time and never copy
   them from here: which disk is `sda` and which is `sdb` depends on the order they were attached
   (`startup_script.sh` works the root disk out with `findmnt -n -o SOURCE /` for the same
   reason). The data disk carries its filesystem with no partition table (`startup_script.sh`
   formats the whole device), so it needs only `sudo resize2fs /dev/<data disk>`; `lsblk -f`
   confirms it.
4. `df -h /` (or `/data`) shows the new size. Update the table above.

**Adding a disk instead** is possible but not worth it here: it needs the compute-vm module's
`attached_disks` changed and applied, a new mount and fstab entry, the snapshot schedule attached
to it, and something moved onto it. Growing the existing disk does the same job with one command.

### 14. Spot VM Snapshot Schedule & Restore

**Automated daily snapshots** (`enable_spot_vm_snapshot_schedule`):
- Creates a `google_compute_resource_policy` with a daily schedule (default: 02:00 UTC).
- Attached to both the boot disk and data disk of the spot VM.
- Retention: `snapshot_schedule_retention_days` (default: 7).

**Restore from snapshot** (`restore_spot_vm_from_snapshot`):
- When `true`, Terraform queries GCP for the latest snapshot matching the spot VM's boot/data disk names using a regex filter.
- Creates **persistent "restored" disks** named `<vm>-boot-restored` and `<vm>-data-restored` from those snapshots.
- The spot VM always references these named "restored" disks — they are created once and stable via `lifecycle { ignore_changes = [snapshot] }`.
- Flipping `restore_spot_vm_from_snapshot` between `true`/`false` no longer destroys disks or recreates the VM.
- To rebuild the disks from a snapshot, a newer one of their own or a named one (prod's included, via `spot_vm_boot_snapshot` and `spot_vm_data_snapshot`): delete the VM with `--keep-disks=all`, delete the two `*-restored` disks with `gcloud compute disks delete`, then plan **without** `-replace`. **Don't `taint` or `-replace` them.** The plan comes out create-before-destroy (the compute-vm module declares `create_before_destroy`, and Terraform carries it to dependencies), and GCE refuses a second disk with the same name. A replace also strands the snapshot-policy attachments. The snapshot variables are read only when the disks are created. See [docs/test-environment.md](docs/test-environment.md) step 2.

**Persistent disks**: After the one-time migration, the spot VM boots from `test-erpnext-spot-vm-boot-restored` and stores data on `test-erpnext-spot-vm-data-restored`. These disks survive VM recreation.

### 15. Managed Instance Groups (MIG) & Autoscaling
Provisions regional and/or zonal Managed Instance Groups (MIGs) and Templates designed for ERPNext database consolidation.
* **Flexibility**: Supports provisioning zonal only, regional only, or both concurrently via `use_zonal_mig` and `use_regional_mig` toggles.
* **Cost Optimization Strategy**: Employs standard N2D AMD instances for the Production environment (eligible for 1-Year Committed Use Discounts) and Spot preemptible N2D AMD instances for the Testing environment to minimize compute charges.
* **Stateful Storage**: Implements `stateful_disk` rules (`delete_rule = "NEVER"`) ensuring the 200GB Balanced Persistent Disk (`pd-balanced`) carrying database records and Frappe user files is preserved and re-attached when instances are preempted or updated.
* **Local SSD Scratch Disks**: Configures high-performance NVMe Local SSDs (375GB) dynamically inside templates to optimize database IOPS for the self-managed MariaDB server.
* **Autoscaling & Cost Cap Toggles**: Configures optional CPU-based autoscalers constrained to a default maximum replica size of 1 instance to prevent unexpected billing.

> **Day-to-day operations** → see [WORKFLOW.md](WORKFLOW.md) (quick start, file map, daily workflow, troubleshooting)  
> **Project-specific values** → see [GCP_SETUP.md](docs/GCP_SETUP.md) (actual IPs, domains, VM names, architecture)

---

## Detailed Guide to Enabling and Configuring Services

Each service can be toggled independently via boolean variables in the appropriate `.tfvars` file. Set the toggle in the file matching the service's state:

| Service | Toggle | Set in |
|---------|--------|--------|
| Shared resources (project, VPC, NAT, IAM, IPs, SSL, LB, Cloud Build) | `provision_*` | `shared.tfvars` |
| Spot VM, test disks, snapshots | `provision_spot_vm` | `test.tfvars` |
| Standard VM, prod disks | `provision_compute_vm` | `prod.tfvars` |

Specific options are tailored via YAML files in the `configs/` directory.

### Enabling Services
Edit the relevant `.tfvars` file and set the following toggles to `true` or `false`:

| Toggle Variable | Target Service | Configuration File | Key Features Enabled |
|---|---|---|---|
| `provision_artifact_registry` | Artifact Registry | [configs/artifact_registry.yaml](configs/artifact_registry.yaml) | Docker repositories, automated reader IAM roles for Cloud Run |
| `provision_ips` | IP Addresses | [configs/ips.yaml](configs/ips.yaml) | Static public/private IP addresses allocation |
| `provision_ssl` | SSL Certificate Manager | [configs/ssl.yaml](configs/ssl.yaml) | SSL Certificates and Maps |
| `provision_cloud_run` | Cloud Run Services | [configs/cloud_run.yaml](configs/cloud_run.yaml) | Serverless containers, ingress routing, env vars |
| `provision_cloud_function` | Cloud Functions (v2) | [configs/cloud_function.yaml](configs/cloud_function.yaml) | Event-driven code deployment from Cloud Storage |
| `provision_compute_vm` | Standard Compute VMs | [configs/compute_vm.yaml](configs/compute_vm.yaml) | Compute Engine VMs, startup scripts, network interfaces |
| `provision_spot_vm` | Spot VMs | [configs/spot_vm.yaml](configs/spot_vm.yaml) | Cost-effective VM instances with termination actions |
| `provision_spot_vm_lb_backend` | Spot VM LB Backend | [configs/spot_vm.yaml](configs/spot_vm.yaml) | Registers Spot VM as LB backend (creates instance group) |
| `provision_sql` | Cloud SQL Instances | [configs/sql.yaml](configs/sql.yaml) | Managed databases, Private Services Access (PSA) |
| `provision_load_balancer` | Application Load Balancer | [configs/load_balancer.yaml](configs/load_balancer.yaml) | Global HTTP/HTTPS Load Balancer, routing rules, backend groups |
| `provision_cloud_build` | Cloud Build CI/CD | [configs/cloud_build.yaml](configs/cloud_build.yaml) | GitHub repository mirroring, webhook validation triggers |
| `provision_prod_mig` | Production MIG | - | Production environment MIG (N2D AMD family, stateful data disk, Local SSD) |
| `provision_test_mig` | Testing MIG | - | Testing environment MIG (N2D AMD Spot family, stateful data disk, Local SSD) |
| `reuse_existing_disks` | VM Disk Lifecycle | [configs/spot_vm.yaml](configs/spot_vm.yaml), [configs/compute_vm.yaml](configs/compute_vm.yaml) | Promotes boot disk to independent resource — persists across VM recreation for both Spot and Standard VMs |
| `boot_disk_auto_delete` | Boot Disk Deletion | [configs/spot_vm.yaml](configs/spot_vm.yaml), [configs/compute_vm.yaml](configs/compute_vm.yaml) | Controls `auto_delete` flag on boot disk — `false` (default) preserves the disk when the VM is deleted |
| `enable_iap_ssh_firewall` | IAP SSH Tunnel | - | Allows IAP SSH access to all VMs, no public IP required |
| `iap_tunnel_members` | IAP Tunnel Users | - | IAM members granted `roles/iap.tunnelResourceAccessor` |
| `spot_lb_iap_enabled` / `spot_lb_iap_members` | TEST access gate (IAP) | [load_balancer.tf](load_balancer.tf) | Google sign-in in front of the spot load balancer's backend; only the members (`roles/iap.httpsResourceAccessor` on that backend alone) get through. Shared state; values in `shared.tfvars`. Runbook: [docs/test-environment.md](docs/test-environment.md#close-beta-to-the-internet-iap-on-spot-glb) |
| `restore_spot_vm_from_snapshot` | Spot VM Restore | [compute.tf](compute.tf) | Creates spot VM disks from latest snapshot; stable via `ignore_changes` |
| `enable_spot_vm_snapshot_schedule` | Snapshot Schedule | [spot_vm.yaml](configs/spot_vm.yaml) / [compute.tf](compute.tf) | Automated daily snapshots for spot VM boot and data disks |
| `snapshot_schedule_*` | Snapshot Timing | [spot_vm.yaml](configs/spot_vm.yaml) | Start time, retention days, storage location for automated snapshots |
| `health_check_*` | Health Check Tuning | [compute.tf](compute.tf) | Timing, thresholds, and request path for LB health probes |
| `lb_firewall_ports` / `lb_source_ranges` | LB Firewall | [compute.tf](compute.tf) | Ports and source IP ranges for load balancer traffic |
| `iap_source_range` | IAP Firewall | [compute.tf](compute.tf) | Source IP range for IAP SSH tunneling |
| `disk_type` | Disk Configuration | [compute.tf](compute.tf) | Disk type for boot and data disks (pd-balanced, pd-ssd, etc.) |
| `local_ssd_size` | Disk Configuration | [compute.tf](compute.tf) | Size in GB for each local SSD scratch disk |
| `vm_labels` / `spot_vm_labels` | VM Labels | [compute_vm.yaml](configs/compute_vm.yaml) / [spot_vm.yaml](configs/spot_vm.yaml) | Custom labels applied to standard and spot VMs |
| `startup_script_packages` | Startup Script | [startup_script.sh](configs/startup_script.sh) | APT packages installed on first boot |
| `deploy_user` / `deploy_user_sudo_command` | CI/CD Deploy User | [startup_script.sh](configs/startup_script.sh) | Username and sudo command for CI/CD SSH access |
| `provision_cloud_build` | CI/CD Triggers | [cloud_build.tf](cloud_build.tf) | Creates deploy and upstream Cloud Build triggers with IAP SSH + SSH key |
| `cloudbuild_deploy_yaml_path` | CI/CD YAML Path | [cloud_build.tf](cloud_build.tf) | Path to `cloudbuild-deploy.yaml` in repo (default: `infra/cloudbuild-deploy.yaml`) |
| `cloudbuild_upstream_yaml_path` | CI/CD YAML Path | [cloud_build.tf](cloud_build.tf) | Path to `cloudbuild-upstream.yaml` in repo (default: `infra/cloudbuild-upstream.yaml`) |

---

### Step-by-Step Scenario: Building, Pushing, and Running a Container Image with Artifact Registry and Cloud Run

To configure Cloud Run to run an image built and stored in your own project's Artifact Registry, follow these steps:

#### 1. Enable Artifact Registry
In `shared.tfvars`, set the provisioning toggle:
```hcl
provision_artifact_registry = true
```
Ensure your repository configuration in `configs/artifact_registry.yaml` contains:
```yaml
app-images:
  format:
    docker:
      standard: {}
  description: "Docker repository for Cloud Run images"
```

#### 2. Run Terraform Apply
Deploy the project and the registry repository first:
```bash
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform apply -var-file=shared.tfvars
```

#### 3. Build & Push Your Container Image
Authenticate your local Docker client to your Artifact Registry:
```bash
gcloud auth configure-docker <REGION>-docker.pkg.dev
```
Build your container image:
```bash
docker build -t <REGION>-docker.pkg.dev/<PROJECT_ID>/app-images/my-app:v1 .
```
Push the container image:
```bash
docker push <REGION>-docker.pkg.dev/<PROJECT_ID>/app-images/my-app:v1
```

#### 4. Configure Cloud Run to Pull from the Registry
In `shared.tfvars`, enable Cloud Run and specify the container image path pointing to your newly created registry:
```hcl
provision_cloud_run = true
cloud_run_image     = "<REGION>-docker.pkg.dev/<PROJECT_ID>/app-images/my-app:v1"
```
During deployment, the playbook automatically:
1. Provisions the registry `app-images`.
2. Creates the Cloud Run service identity.
3. Grants `roles/artifactregistry.reader` permission on the registry to the Cloud Run service identity (`service-${project_number}@serverless-robot-prod.iam.gserviceaccount.com`).
4. Provisions the Cloud Run service pulling your image.

Run the final apply to deploy the Cloud Run service:
```bash
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform apply -var-file=shared.tfvars
```

### Step-by-Step Scenario: Spot VM with Persistent Disks and Load Balancer Backend

This scenario provisions a Spot VM with independent (reusable) disks and registers it as a backend behind the Application Load Balancer.

#### 1. Configure Shared Infrastructure

In `shared.tfvars`, enable the load balancer and spot VM LB backend:

```hcl
provision_load_balancer          = true
provision_spot_vm_lb_backend     = true
provision_standard_vm_lb_backend = false   # disable prod backend if not needed
```

Apply shared:
```bash
terraform init -backend-config=backend-shared.hcl -reconfigure
terraform apply -var-file=shared.tfvars
```

#### 2. Enable Services and Configure Disks in Test

In `test.tfvars`, set the provisioning toggles and disk settings:

```hcl
provision_spot_vm              = true
reuse_existing_disks           = true
vm_boot_disk_size              = 50
vm_data_disk_size              = 200
```

#### 3. Run Terraform Apply for Test

```bash
terraform init -backend-config=backend-test.hcl -reconfigure
terraform apply -var-file=test.tfvars
```

This creates the following resources:

| Resource | Name Pattern | Details |
|---|---|---|
| Spot VM | `<prefix>-spot-vm` | N2-standard-4, Spot provisioning, no public IP |
| Boot Disk | `<prefix>-spot-vm-boot` | 50GB pd-balanced, independent resource |
| Data Disk | `<prefix>-spot-vm-data-disk` | 200GB pd-balanced, independent resource |
| Instance Group | `<prefix>-spot-vm-ig` | Unmanaged, single VM |
| LB Backend Service | `<prefix>-l7-xlb-backend-default` | Points to the instance group |

Both disks have `auto_delete = false` and persist as standalone resources. If the Spot VM is preempted or you run `terraform destroy` and re-apply, the disks are reattached to the new VM — no data loss, no orphan accumulation.

#### 3. Connect via IAP

Since no public IP is assigned, use IAP SSH tunneling:

```bash
gcloud compute ssh --tunnel-through-iap --project <PROJECT> --zone <ZONE> <prefix>-spot-vm
```

#### 4. Switching Disk Lifecycle Strategies

To switch from independent disks back to inline disks (default behavior):

```hcl
reuse_existing_disks = false
```

**Important**: There is a one-time transition when switching from `false` → `true`:
- Terraform detaches the inline boot disk and creates a new independent disk.
- The old inline disk becomes an orphan — delete it manually via `gcloud compute disks delete`.
- All future applies reuse the independent disk cleanly.

---
<!-- BEGIN TFDOC -->
## Variables

| name | description | type | required | default |
|---|---|---|---|---|
| [deployment_mode](variables.tf#L17) | Controls which resources are managed by this state: 'shared', 'test', or 'prod'. | <code>string</code> |  | <code>&#34;shared&#34;</code> |
| [project_id](variables.tf#L133) | The ID of the project to create or reuse. | <code>string</code> | ✓ |  |
| [api_url](variables.tf#L17) | The API URL used by the frontend service container. | <code>string</code> |  | <code>&#34;https:&#47;&#47;api.example.com&#34;</code> |
| [billing_account_id](variables.tf#L23) | The billing account ID to associate with the created project. | <code>string</code> |  | <code>null</code> |
| [cloud_build_connection](variables.tf#L29) | The name of the Cloud Build connection. | <code>string</code> |  | <code>&#34;github-pipeline-connection&#34;</code> |
| [cloudbuild_deploy_yaml_path](variables.tf#L489) | The file path inside the repo pointing to cloudbuild-deploy.yaml. | <code>string</code> |  | <code>&#34;infra&#47;cloudbuild-deploy.yaml&#34;</code> |
| [cloudbuild_upstream_yaml_path](variables.tf#L495) | The file path inside the repo pointing to cloudbuild-upstream.yaml. | <code>string</code> |  | <code>&#34;infra&#47;cloudbuild-upstream.yaml&#34;</code> |
| [cloudbuild_yaml_path](variables.tf#L483) | The file path inside the repo pointing to the infra cloudbuild.yaml. | <code>string</code> |  | <code>&#34;infra&#47;cloudbuild.yaml&#34;</code> |
| [cloud_build_github_token](variables.tf#L35) | The GitHub Personal Access Token (PAT) for Cloud Build connection. The default is a placeholder (FAKE-DO-NOT-USE). | <code>string</code> |  | <code>&#34;ghp_1234567890abcdefghijklmnopqrstuvwxyz&#34;</code> |
| [cloud_build_installation_id](variables.tf#L41) | The GitHub App installation ID on the repo. | <code>number</code> |  | <code>12345678</code> |
| [cloud_build_repo_uri](variables.tf#L47) | The remote URI of the repository for Cloud Build connection. | <code>string</code> |  | <code>&#34;https:&#47;&#47;github.com&#47;example-org&#47;example-repo.git&#34;</code> |
| [cloud_function_bucket](variables.tf#L53) | Bucket name where Cloud Function source archives are uploaded. | <code>string</code> |  | <code>&#34;demo-function-deploy-bucket&#34;</code> |
| [cloud_run_image](variables.tf#L59) | The container image to deploy to Cloud Run. | <code>string</code> |  | <code>&#34;us-docker.pkg.dev&#47;cloudrun&#47;container&#47;hello&#34;</code> |
| [compute_machine_type](variables.tf#L65) | The machine type for standard Compute Engine VM instances. | <code>string</code> |  | <code>&#34;e2-medium&#34;</code> |
| [create_project](variables.tf#L71) | Whether to create a new project or reuse an existing one. | <code>bool</code> |  | <code>true</code> |
| [deploy_user](variables.tf#L680) | Username for the CI/CD deploy user created on VMs. | <code>string</code> |  | <code>&#34;deploy&#34;</code> |
| [deploy_user_sudo_command](variables.tf#L686) | The specific sudo command allowed for the deploy user without a password. | <code>string</code> |  | <code>&#34;&#47;usr&#47;bin&#47;systemctl restart frappe-bench&#34;</code> |
| [disk_type](variables.tf#L649) | Default disk type for VM boot and data disks (e.g. pd-balanced, pd-ssd, pd-standard). | <code>string</code> |  | <code>&#34;pd-balanced&#34;</code> |
| [domain_name](variables.tf#L77) | The domain name for the managed SSL certificate. | <code>string</code> |  | <code>&#34;app.example.com&#34;</code> |
| [enable_prod_autoscaling](variables.tf#L556) | Toggle to enable/disable autoscaling for the production MIG. | <code>bool</code> |  | <code>false</code> |
| [enable_test_autoscaling](variables.tf#L562) | Toggle to enable/disable autoscaling for the testing MIG. | <code>bool</code> |  | <code>false</code> |
| [enable_spot_vm_snapshot_schedule](variables.tf#L770) | If true, attaches a daily snapshot schedule to the spot VM's boot and data disks. | <code>bool</code> |  | <code>false</code> |
| [glb_ip_name](variables.tf#L83) | The name of the global external IP address for the load balancer. | <code>string</code> |  | <code>&#34;glb-ip&#34;</code> |
| [health_check_healthy_threshold](variables.tf#L615) | The number of consecutive successes to mark a VM as healthy. | <code>number</code> |  | <code>2</code> |
| [health_check_interval_sec](variables.tf#L603) | The interval in seconds between health check probes. | <code>number</code> |  | <code>10</code> |
| [health_check_request_path](variables.tf#L627) | The URL path used by health checks to probe VM readiness. | <code>string</code> |  | <code>&#34;&#47;&#34;</code> |
| [health_check_timeout_sec](variables.tf#L609) | The timeout in seconds for each health check probe. | <code>number</code> |  | <code>5</code> |
| [health_check_unhealthy_threshold](variables.tf#L621) | The number of consecutive failures to mark a VM as unhealthy. | <code>number</code> |  | <code>3</code> |
| [iap_source_range](variables.tf#L643) | Source IP range for IAP SSH tunneling. | <code>string</code> |  | <code>&#34;35.235.240.0&#47;20&#34;</code> |
| [iap_tunnel_members](variables.tf#L593) | List of members (users/groups/SAs) to grant IAP tunnel access for SSH. | <code>list(string)</code> |  | <code>[]</code> |
| [ip_external](variables.tf#L89) | Toggle static IPs, Cloud SQL, VMs, and Cloud Run to be external (true) or internal (false). | <code>bool</code> |  | <code>false</code> |
| [lb_firewall_ports](variables.tf#L633) | List of TCP ports opened to the load balancer probe source ranges. | <code>list(string)</code> |  | <code>[&#34;80&#34;, &#34;443&#34;, &#34;8000&#34;]</code> |
| [lb_source_ranges](variables.tf#L638) | Source IP ranges for Google Cloud Load Balancer health probes and traffic. | <code>list(string)</code> |  | <code>[&#34;130.211.0.0&#47;22&#34;, &#34;35.191.0.0&#47;16&#34;]</code> |
| [local_ssd_size](variables.tf#L654) | Size in GB for each local SSD scratch disk. | <code>number</code> |  | <code>375</code> |
| [mig_data_disk_size](variables.tf#L580) | The storage capacity in GB for the stateful Balanced Persistent Disk attached to MIG instances. | <code>number</code> |  | <code>200</code> |
| [mig_health_check_port](variables.tf#L592) | The application/health-check port for the ERPNext instances. | <code>number</code> |  | <code>8000</code> |
| [mig_local_ssd_count](variables.tf#L586) | Number of high-performance Local SSDs to attach to each MIG instance (each is 375 GB). | <code>number</code> |  | <code>1</code> |
| [network](variables.tf#L95) | The VPC network to deploy resources into. | <code>string</code> |  | <code>&#34;default&#34;</code> |
| [prefix](variables.tf#L101) | An optional prefix applied to created resources. | <code>string</code> |  | <code>null</code> |
| [prod_autoscaling_max_replicas](variables.tf#L568) | The maximum number of instances for the production MIG autoscaler. | <code>number</code> |  | <code>1</code> |
| [prod_mig_machine_type](variables.tf#L532) | Machine type for the production MIG instances (N2D AMD family recommended for Committed Use Discounts). | <code>string</code> |  | <code>&#34;n2d-standard-8&#34;</code> |
| [prod_mig_zone](variables.tf#L544) | The zone to provision the production MIG in. | <code>string</code> |  | <code>&#34;us-central1-a&#34;</code> |
| [provision_artifact_registry](variables.tf#L136) | Toggle to enable/disable Artifact Registry setup. | <code>bool</code> |  | <code>false</code> |
| [provision_cloud_build](variables.tf#L142) | Toggle to enable/disable Cloud Build setup. | <code>bool</code> |  | <code>false</code> |
| [provision_cloud_function](variables.tf#L148) | Toggle to enable/disable Cloud Function setup. | <code>bool</code> |  | <code>false</code> |
| [provision_cloud_run](variables.tf#L154) | Toggle to enable/disable Cloud Run setup. | <code>bool</code> |  | <code>false</code> |
| [provision_compute_vm](variables.tf#L160) | Toggle to enable/disable standard Compute Engine VM setup. | <code>bool</code> |  | <code>false</code> |
| [provision_iam](variables.tf#L334) | Toggle to enable/disable IAM permissions setup. | <code>bool</code> |  | <code>true</code> |
| [provision_iam_artifact_registry](variables.tf#L340) | Toggle to enable/disable Artifact Registry IAM permissions. | <code>bool</code> |  | <code>true</code> |
| [provision_iam_cloud_build](variables.tf#L346) | Toggle to enable/disable Cloud Build IAM permissions. | <code>bool</code> |  | <code>true</code> |
| [provision_iam_secret_manager](variables.tf#L352) | Toggle to enable/disable Secret Manager IAM permissions. | <code>bool</code> |  | <code>true</code> |
| [provision_iam_sql](variables.tf#L358) | Toggle to enable/disable Cloud SQL IAM client permissions. | <code>bool</code> |  | <code>true</code> |
| [provision_ips](variables.tf#L364) | Toggle to enable/disable static IP setup. | <code>bool</code> |  | <code>false</code> |
| [provision_load_balancer](variables.tf#L370) | Toggle to enable/disable Load Balancer setup. | <code>bool</code> |  | <code>false</code> |
| [provision_prod_mig](variables.tf#L508) | Toggle to enable/disable the Production Managed Instance Group. | <code>bool</code> |  | <code>false</code> |
| [provision_spot_vm](variables.tf#L376) | Toggle to enable/disable Spot VM setup. | <code>bool</code> |  | <code>false</code> |
| [provision_sql](variables.tf#L382) | Toggle to enable/disable Cloud SQL database setup. | <code>bool</code> |  | <code>false</code> |
| [provision_ssl](variables.tf#L388) | Toggle to enable/disable Managed SSL setup. | <code>bool</code> |  | <code>false</code> |
| [provision_test_mig](variables.tf#L514) | Toggle to enable/disable the Testing Managed Instance Group. | <code>bool</code> |  | <code>false</code> |
| [region](variables.tf#L394) | The default GCP region to deploy regional resources. | <code>string</code> |  | <code>&#34;us-central1&#34;</code> |
| [snapshot_schedule_retention_days](variables.tf#L770) | Number of days to retain automated snapshots. | <code>number</code> |  | <code>7</code> |
| [snapshot_schedule_start_time](variables.tf#L764) | The start time (HH:MM) in UTC for the daily snapshot schedule. | <code>string</code> |  | <code>&#34;02:00&#34;</code> |
| [snapshot_schedule_storage_location](variables.tf#L776) | The GCS storage location (region) for snapshot data. | <code>string</code> |  | <code>&#34;us&#34;</code> |
| [spot_lb_iap_enabled](variables.tf#L780) | Shared state only: put Identity-Aware Proxy (Google sign-in) in front of the TEST load balancer's backend service. Only spot_lb_iap_members get through. | <code>bool</code> |  | <code>false</code> |
| [spot_lb_iap_members](variables.tf#L791) | Who IAP lets through to TEST: 'user:...' or 'group:...' entries, granted roles/iap.httpsResourceAccessor on spot-glb's backend service only. Keep it in shared.tfvars. | <code>list(string)</code> |  | <code>[]</code> |
| [spot_lb_iap_oauth2_client_id](variables.tf#L821) | Custom OAuth client id for the TEST load balancer's IAP, or null for the Google-managed client. Keep it in shared.tfvars. | <code>string</code> |  | <code>null</code> |
| [spot_lb_iap_oauth2_client_secret](variables.tf#L832) | The custom OAuth client's secret, or null for the Google-managed client. Keep it in shared.tfvars and SECRET_TFVARS. | <code>string</code> |  | <code>null</code> |
| [spot_machine_type](variables.tf#L400) | The machine type for Spot VM instances. | <code>string</code> |  | <code>&#34;n2-standard-4&#34;</code> |
| [spot_vm_labels](variables.tf#L665) | Labels applied to the spot VM. | <code>map(string)</code> |  | <code>{role = &#34;batch-processor&#34;}</code> |
| [sql_db_version](variables.tf#L406) | The database version for Cloud SQL (e.g. POSTGRES_15). | <code>string</code> |  | <code>&#34;POSTGRES_15&#34;</code> |
| [sql_tier](variables.tf#L412) | The machine tier for the Cloud SQL instance. | <code>string</code> |  | <code>&#34;db-f1-micro&#34;</code> |
| [ssl_cert_name](variables.tf#L418) | The name of the SSL certificate resource. | <code>string</code> |  | <code>&#34;web-ssl-cert&#34;</code> |
| [ssl_map_name](variables.tf#L424) | The name of the Certificate Map. | <code>string</code> |  | <code>&#34;web-ssl-map&#34;</code> |
| [startup_script_packages](variables.tf#L674) | List of APT packages to install on first boot. | <code>list(string)</code> |  | <code>[&#34;curl&#34;, &#34;git&#34;, &#34;nginx&#34;, &#34;python3&#34;, &#34;python3-pip&#34;, &#34;python3-venv&#34;, &#34;pipx&#34;]</code> |
| [state_bucket_name](variables.tf#L456) | The globally unique name of the GCS bucket for remote state storage. | <code>string</code> | ✓ |  |
| [state_bucket_region](variables.tf#L461) | The GCP region/location where the state GCS bucket is located. | <code>string</code> |  | <code>&#34;us-central1&#34;</code> |
| [subnetwork](variables.tf#L430) | The subnetwork to deploy resources into. | <code>string</code> |  | <code>&#34;default&#34;</code> |
| [test_autoscaling_max_replicas](variables.tf#L574) | The maximum number of instances for the testing MIG autoscaler. | <code>number</code> |  | <code>1</code> |
| [test_mig_machine_type](variables.tf#L538) | Machine type for the testing MIG instances (N2D AMD family with SPOT pricing). | <code>string</code> |  | <code>&#34;n2d-standard-8&#34;</code> |
| [test_mig_zone](variables.tf#L550) | The zone to provision the testing MIG in. | <code>string</code> |  | <code>&#34;us-central1-b&#34;</code> |
| [use_default_vpc](variables.tf#L113) | Toggle to use the pre-existing default VPC and default subnet in the project instead of creating a custom VPC. | <code>bool</code> |  | <code>false</code> |
| [use_regional_mig](variables.tf#L526) | Toggle to use regional Managed Instance Groups (and regional autoscalers). | <code>bool</code> |  | <code>false</code> |
| [use_zonal_mig](variables.tf#L520) | Toggle to use zonal Managed Instance Groups (and zonal autoscalers). | <code>bool</code> |  | <code>true</code> |
| [vm_ip_external](variables.tf#L95) | Toggle to assign external (public) IPs to VMs. | <code>bool</code> |  | <code>null</code> |
| [vm_labels](variables.tf#L659) | Labels applied to the standard VM. | <code>map(string)</code> |  | <code>{role = &#34;web-frontend&#34;}</code> |
| [web_ip_name](variables.tf#L436) | The name of the regional external/internal static IP address. | <code>string</code> |  | <code>&#34;web-ip&#34;</code> |

## Outputs

| name | description | sensitive |
|---|---|:---:|
| [artifact_registries](outputs.tf#L17) | The outputs of the provisioned Artifact Registry repositories. |  |
| [cloud_functions](outputs.tf#L23) | The outputs of the provisioned Cloud Functions (v2). |  |
| [cloud_run_services](outputs.tf#L29) | The outputs of the provisioned Cloud Run services (v2). |  |
| [compute_vms](outputs.tf#L35) | The outputs of standard Compute VMs. |  |
| [ips](outputs.tf#L41) | The outputs of the provisioned IP addresses. |  |
| [load_balancers](outputs.tf#L47) | The outputs of the provisioned Load Balancers. |  |
| [prod_mig](outputs.tf#L79) | The outputs and details of the production zonal Managed Instance Group. |  |
| [prod_region_mig](outputs.tf#L84) | The outputs and details of the production regional Managed Instance Group. |  |
| [project_id](outputs.tf#L53) | The GCP Project ID where resources were provisioned. |  |
| [deploy_ssh_public_key](outputs.tf#L59) | Public key for the CI/CD deploy SSH key pair. Add to project metadata for Cloud Build IAP SSH access. |  |
| [deploy_ssh_private_key](outputs.tf#L59) | Private key for the CI/CD deploy SSH key pair. Stored in Secret Manager automatically. | ✓ |
| [deployment_mode](outputs.tf#L87) | The active deployment mode. |  |
| [network_id](outputs.tf#L72) | The VPC network self-link. |  |
| [network_name](outputs.tf#L67) | The VPC network name. |  |
| [project_number](outputs.tf#L61) | The numeric GCP Project number. |  |
| [spot_vms](outputs.tf#L100) | The outputs of provisioned Spot VMs. |  |
| [sql_instances](outputs.tf#L108) | The outputs of the provisioned Cloud SQL database instances. | ✓ |
| [ssl_certificates](outputs.tf#L116) | The outputs of the SSL Certificates Manager configuration. |  |
| [state_bucket_name](outputs.tf#L82) | The GCS bucket name for Terraform state. |  |
| [subnetwork_self_link](outputs.tf#L77) | The subnetwork self-link. |  |
| [test_mig](outputs.tf#L89) | The outputs and details of the testing zonal Managed Instance Group. |  |
| [test_region_mig](outputs.tf#L94) | The outputs and details of the testing regional Managed Instance Group. |  |
<!-- END TFDOC -->
