locals {
  reconciler_on = var.reconciler_image != ""
  services = [
    "artifactregistry.googleapis.com",
    "cloudscheduler.googleapis.com",
    "compute.googleapis.com",
    "iam.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
  ]
}

resource "google_project_service" "services" {
  for_each           = toset(local.services)
  service            = each.value
  disable_on_destroy = false
}

# ============================================================================
# NETWORK: a VPC of the runners' own, with nothing allowed in
# ============================================================================
# The VMs need to reach out (GitHub, Ubuntu's mirrors, PyPI, Docker Hub) and nothing needs to reach
# them: a runner opens the connection to GitHub and GitHub answers on it. So no rule allows any
# ingress, and the one rule below denies all of it explicitly, for anyone who later reads the
# firewall list. Egress is left open: the jobs download what they install.

resource "google_compute_network" "runners" {
  name                    = "ci-runners"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.services]
}

resource "google_compute_subnetwork" "runners" {
  name                     = "ci-runners-${var.region}"
  network                  = google_compute_network.runners.id
  region                   = var.region
  ip_cidr_range            = var.subnet_cidr
  private_ip_google_access = true
}

resource "google_compute_firewall" "deny_all_ingress" {
  name          = "ci-runners-deny-all-ingress"
  network       = google_compute_network.runners.id
  direction     = "INGRESS"
  priority      = 1000
  source_ranges = ["0.0.0.0/0"]
  deny {
    protocol = "all"
  }
}

# Only when an organization policy forbids external IPs. Cloud NAT bills for the data it carries, and
# each job downloads a few hundred MB, so the ephemeral IPs are the cheaper default.
resource "google_compute_router" "nat" {
  count   = var.use_cloud_nat ? 1 : 0
  name    = "ci-runners-nat"
  network = google_compute_network.runners.id
  region  = var.region
}

resource "google_compute_router_nat" "nat" {
  count                              = var.use_cloud_nat ? 1 : 0
  name                               = "ci-runners-nat"
  router                             = google_compute_router.nat[0].name
  region                             = var.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
}

# ============================================================================
# IDENTITIES: two service accounts, neither with any role on any other project
# ============================================================================
# - ci-reconciler: what the reconciler runs as. A custom role on THIS project lets it create, list
#   and delete VMs and use the runners' subnet; it reads one secret. It holds no
#   compute.instances.setServiceAccount and no iam.serviceAccounts.actAs, so it cannot give a VM an
#   identity even by mistake.
# - ci-reconcile-scheduler: the identity Cloud Scheduler signs its call with. It can invoke the
#   reconciler and nothing else.
# The runner VMs themselves get no service account at all (reconciler.py, instance_body).

resource "google_service_account" "reconciler" {
  account_id   = "ci-reconciler"
  display_name = "CI runner reconciler: creates and deletes runner VMs in this project only"
  depends_on   = [google_project_service.services]
}

resource "google_service_account" "scheduler" {
  account_id   = "ci-reconcile-scheduler"
  display_name = "Cloud Scheduler's identity for calling the CI runner reconciler"
  depends_on   = [google_project_service.services]
}

resource "google_project_iam_custom_role" "reconciler" {
  role_id     = "ciRunnerReconciler"
  title       = "CI runner reconciler"
  description = "Create, list and delete runner VMs on the runners' subnet. No service accounts."
  permissions = [
    "compute.disks.create",
    "compute.instances.create",
    "compute.instances.delete",
    "compute.instances.get",
    "compute.instances.list",
    "compute.instances.setLabels",
    "compute.instances.setMetadata",
    "compute.subnetworks.use",
    "compute.subnetworks.useExternalIp",
  ]
}

resource "google_project_iam_member" "reconciler" {
  project = var.project_id
  role    = google_project_iam_custom_role.reconciler.id
  member  = "serviceAccount:${google_service_account.reconciler.email}"
}

# ============================================================================
# THE GITHUB APP'S PRIVATE KEY: a secret with no value in Terraform
# ============================================================================
# Terraform makes the empty secret. The owner adds the key as a version, by hand, from the .pem file
# GitHub gives them (README.md, owner steps 7 and 8), and deletes the file. The key is never in this
# repository, in Terraform state, in a chat or in a log. Only the reconciler can read it.

resource "google_secret_manager_secret" "github_app_key" {
  secret_id = "github-app-private-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.services]
}

resource "google_secret_manager_secret_iam_member" "reconciler_reads_key" {
  secret_id = google_secret_manager_secret.github_app_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.reconciler.email}"
}

# ============================================================================
# THE CIRCUIT BREAKER'S STATE: one small object in a bucket of the reconciler's own
# ============================================================================
# reconciler.py (breaker) counts VMs in a row whose runner never took a job, and stops making VMs
# for a cool-off when the count reaches breaker_failures. The count has to outlive the Cloud Run
# instance, which may be replaced between passes, so it lives here. The reconciler's grant is on
# this bucket alone: it cannot read the Terraform state bucket or any other.

resource "google_storage_bucket" "reconciler_state" {
  name                        = "${var.project_id}-ci-reconciler-state"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  # Holds nothing worth keeping: a lost object is a closed breaker with nothing counted.
  force_destroy = true
  depends_on    = [google_project_service.services]
}

resource "google_storage_bucket_iam_member" "reconciler_state" {
  bucket = google_storage_bucket.reconciler_state.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.reconciler.email}"
}

# ============================================================================
# THE RECONCILER: an image repository, a Cloud Run service, a schedule
# ============================================================================

resource "google_artifact_registry_repository" "reconciler" {
  repository_id = "ci-reconciler"
  location      = var.region
  format        = "DOCKER"
  description   = "The CI runner reconciler's image (reconciler/Dockerfile)."
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 5
    }
  }
  depends_on = [google_project_service.services]
}

resource "google_cloud_run_v2_service" "reconciler" {
  count               = local.reconciler_on ? 1 : 0
  name                = "ci-reconciler"
  location            = var.region
  deletion_protection = false
  # Reachable only from inside the project: Cloud Scheduler counts as inside when it is in the same
  # project and calls the default run.app URL. IAM below still requires the scheduler's identity.
  ingress = "INGRESS_TRAFFIC_INTERNAL_ONLY"

  template {
    service_account                  = google_service_account.reconciler.email
    timeout                          = "80s"
    max_instance_request_concurrency = 1
    scaling {
      min_instance_count = 0
      # One pass at a time, so two passes never create VMs for the same queued job.
      max_instance_count = 1
    }
    containers {
      image = var.reconciler_image
      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true
      }
      # Every value Config.from_env reads (reconciler.py). None is a secret.
      env {
        name  = "PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "ZONES"
        value = join(",", var.zones)
      }
      env {
        name  = "SUBNETWORK"
        value = google_compute_subnetwork.runners.self_link
      }
      env {
        name  = "EXTERNAL_IP"
        value = var.use_cloud_nat ? "false" : "true"
      }
      env {
        name  = "MACHINE_TYPE"
        value = var.machine_type
      }
      env {
        name  = "IMAGE"
        value = var.image
      }
      env {
        name  = "DISK_GB"
        value = tostring(var.boot_disk_gb)
      }
      env {
        name  = "PROVISIONING_MODEL"
        value = var.provisioning_model
      }
      env {
        name  = "MAX_RUN_SECONDS"
        value = tostring(var.max_run_minutes * 60)
      }
      env {
        name  = "GITHUB_ORG"
        value = var.github_org
      }
      env {
        name  = "GITHUB_REPOS"
        value = join(",", var.github_repos)
      }
      env {
        name  = "GITHUB_APP_ID"
        value = var.github_app_id
      }
      env {
        name  = "APP_KEY_SECRET"
        value = "${google_secret_manager_secret.github_app_key.id}/versions/latest"
      }
      env {
        name  = "RUNNER_LABEL"
        value = var.runner_label
      }
      env {
        name  = "RUNNER_GROUP_ID"
        value = tostring(var.runner_group_id)
      }
      env {
        name  = "RUNNER_VERSION"
        value = var.runner_version
      }
      env {
        name  = "RUNNER_SHA256"
        value = var.runner_sha256
      }
      env {
        name  = "MAX_RUNNERS"
        value = tostring(var.max_runners)
      }
      env {
        name  = "MIN_IDLE_RUNNERS"
        value = tostring(var.min_idle_runners)
      }
      env {
        name  = "BOOT_TIMEOUT_SECONDS"
        value = tostring(var.boot_timeout_seconds)
      }
      env {
        name  = "IDLE_REAP_AFTER_SECONDS"
        value = tostring(var.idle_reap_after_seconds)
      }
      env {
        name  = "STATE_BUCKET"
        value = google_storage_bucket.reconciler_state.name
      }
      env {
        name  = "BREAKER_FAILURES"
        value = tostring(var.breaker_failures)
      }
      env {
        name  = "BREAKER_COOLOFF_SECONDS"
        value = tostring(var.breaker_cooloff_minutes * 60)
      }
    }
  }

  depends_on = [
    google_project_iam_member.reconciler,
    google_secret_manager_secret_iam_member.reconciler_reads_key,
    google_storage_bucket_iam_member.reconciler_state,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "scheduler_invokes" {
  count    = local.reconciler_on ? 1 : 0
  name     = google_cloud_run_v2_service.reconciler[0].name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.scheduler.email}"
}

# Never retries: a pass that failed is simply the next minute's pass.
resource "google_cloud_scheduler_job" "reconcile" {
  count            = local.reconciler_on ? 1 : 0
  name             = "ci-reconcile"
  region           = var.region
  schedule         = var.reconcile_schedule
  time_zone        = "Etc/UTC"
  attempt_deadline = "90s"
  http_target {
    http_method = "POST"
    uri         = "${google_cloud_run_v2_service.reconciler[0].uri}/reconcile"
    oidc_token {
      service_account_email = google_service_account.scheduler.email
      audience              = google_cloud_run_v2_service.reconciler[0].uri
    }
  }
  depends_on = [google_cloud_run_v2_service_iam_member.scheduler_invokes]
}

# ============================================================================
# ALERT: the breaker opened, or a watched repository is not private
# ============================================================================
# Two log lines from reconciler.py, both at ERROR (their text is BREAKER_OPENED and NOT_PRIVATE there;
# change both files together):
# - "circuit breaker opened": VM after VM came up without its runner ever taking a job, and the
#   reconciler has stopped making VMs for breaker_cooloff_minutes. A bad image, a bad runner pin or a
#   package mirror outage. CI jobs on these runners wait meanwhile.
# - "skipped repositories that are not private": a repository in github_repos is public, so its jobs
#   get no VM. Either it went public again (take it out of github_repos, delete CI_RUNNER_LABEL) or it
#   was added before its flip.
# The budget alert (owner step 3) warns on money; this warns on the reason. At most one email an hour.

resource "google_monitoring_notification_channel" "email" {
  count        = var.alert_email == "" ? 0 : 1
  display_name = "CI runners"
  type         = "email"
  labels = {
    email_address = var.alert_email
  }
  depends_on = [google_project_service.services]
}

resource "google_monitoring_alert_policy" "runners_need_attention" {
  display_name = "CI runners need attention"
  combiner     = "OR"
  conditions {
    display_name = "The reconciler stopped making VMs, or skipped a repository that is not private"
    condition_matched_log {
      filter = join(" AND ", [
        "resource.type=\"cloud_run_revision\"",
        "resource.labels.service_name=\"ci-reconciler\"",
        "severity=ERROR",
        "jsonPayload.message=(\"circuit breaker opened\" OR \"skipped repositories that are not private\")",
      ])
    }
  }
  alert_strategy {
    notification_rate_limit {
      period = "3600s"
    }
  }
  notification_channels = google_monitoring_notification_channel.email[*].id
  documentation {
    mime_type = "text/markdown"
    content   = "See infra/ci-runners/README.md, \"When it alerts\", in the repository."
  }
  depends_on = [google_project_service.services]
}
