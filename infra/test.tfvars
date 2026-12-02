# ============================================================================
# TEST ENVIRONMENT — terraform apply -var-file=test.tfvars
# Manages: the test VM, its disks, disk snapshots, and (test_vm_isolation) its egress lockdown
# Rebuilding TEST as a copy of production: infra/docs/test-environment.md
# ============================================================================

deployment_mode = "test"
project_id      = "erpnext-465317"
create_project  = false
region          = "us-east1"
ip_external     = true
use_default_vpc = true

provision_spot_vm = true
spot_vm_name      = "test-erpnext-spot-vm"
spot_vm_region    = "us-central1"
# Pinned: the shared state's load balancer names the VM's instance group in this zone, and
# the test disks live here. Left to auto-selection it is "the first zone that is UP", which
# can move the VM away from both.
spot_vm_zone         = "us-central1-a"
spot_vm_network_tags = ["web-frontend", "test-loadbalancer-target"]

# 2 vCPU / 16 GB. A copy of prod runs MariaDB with a 5.6 GB database, two Redis instances,
# gunicorn, the workers and, on every deploy, `bench build`; 8 GB is tight for that.
spot_machine_type = "e2-highmem-2"
# STANDARD while finance runs its UAT on TEST (December 2026 to the January tie-out): a Spot
# preemption mid-session stops the VM until someone starts it again. Back to SPOT afterwards.
spot_vm_provisioning_model = "STANDARD"
# Only read for SPOT. STOP keeps a preempted VM; DELETE is how the test VM disappeared.
spot_vm_termination_action = "STOP"

# Off since 2026-12-02: the copy built on 2026-12-01 was isolated (isolate_test_copy.py --check,
# 0 FAIL) and its lockdown lifted (infra/docs/test-environment.md, step 9), so TEST takes deploys.
# Set it back to true BEFORE building TEST from prod's snapshots again (the procedure's
# "Refreshing TEST" note): a fresh copy must never boot with outbound traffic or a running bench.
test_vm_isolation = false

enable_vm_persistence         = true
reuse_existing_disks          = true
vm_local_ssd_count            = 0
enable_startup_script         = true
restore_spot_vm_from_snapshot = true
# spot_vm_boot_snapshot / spot_vm_data_snapshot: pass on the command line for the apply that
# builds the disks (prod's snapshots); they are not read again after that.

enable_spot_vm_snapshot_schedule = true

spot_vm_labels = { role = "batch-processor" }
