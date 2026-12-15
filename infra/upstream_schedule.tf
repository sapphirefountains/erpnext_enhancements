/**
 * Copyright 2026 Google LLC
 */

# ============================================================================
# AUTOMATIC FRAPPE/ERPNEXT UPDATES: THE TRIGGER, THE SCHEDULE AND THE ALERT
# ============================================================================
# A Cloud Scheduler job publishes to one Pub/Sub topic on var.upstream_auto_schedule (Monday to
# Thursday nights at 02:45 Mountain by default, the operations manager's pick of 2026-11-30), and the topic starts
# the app-upstream-auto Cloud Build trigger, which runs infra/upstream_auto.py on main. The
# script decides for itself whether there is anything to install; on most nights it ends "up to
# date" in under a minute. Runbook: infra/README.md, section 13, "Automatic updates".
#
# Why Pub/Sub, not the trigger's run API: running a trigger takes cloudbuild.builds.editor on the
# project plus actAs on the trigger's service account, and that account (local.cb_service_account)
# is the Terraform provisioner, which holds projectIamAdmin and Cloud Build admin. A scheduler
# identity with those two grants could start ANY trigger as the provisioner, infra-prod-destroy
# included (review of #1531, 2026-12-01). Here the scheduler only publishes, with Cloud Scheduler's
# own service agent, to a topic that starts this one trigger with its fixed configuration.
#
# Three off switches, from the everyday one to the hard one:
#   1. Platform Update Settings in ERPNext, "Install Releases Automatically" (ships unticked);
#      read at the start of a run and again before production.
#   2. `gcloud scheduler jobs pause app-upstream-auto --location=<region>`, at once; set
#      var.upstream_auto_paused = true to keep it paused across applies.
#   3. var.upstream_auto_schedule = "" removes the job, the topic and the trigger.
#
# The job never retries: a run that did not start is tried again on the next scheduled night, not
# blindly a minute later. That is Cloud Scheduler's default (retryCount 0), so the job below sets
# no retry_config, and no attempt_deadline either, which applies only to HTTP and App Engine
# targets. The API returns neither for a Pub/Sub job, so writing them out made every later plan
# show the job as changed although nothing was (found on the first shared apply, 2026-12-15).
#
# Shared state only, like the other triggers. The trigger is defined here rather than in the
# cloud-build-v2-connection module, whose triggers are push or pull-request triggers only.

locals {
  upstream_auto_enabled  = var.deployment_mode == "shared" && var.provision_cloud_build && var.upstream_auto_schedule != ""
  upstream_auto_alert    = local.upstream_auto_enabled && var.upstream_auto_alert_email != ""
  upstream_auto_ref      = "refs/heads/main"
  upstream_auto_build_sa = local.upstream_auto_enabled && var.upstream_auto_build_sa
}

# The build's own identity. Every other trigger runs as local.cb_service_account, the Terraform
# provisioner, which can edit IAM and run any trigger, infra-prod-destroy included. This build
# needs far less, so it gets far less: the deploy key, an IAP tunnel to the VMs, reading the VMs
# and the project's ssh keys, listing builds (the gate and its own start time), and writing its
# own log. Turn it off with var.upstream_auto_build_sa = false to fall back to the provisioner.
#
# Not yet proven on a real build: whether a user-specified account also needs the repository
# read-token role to fetch the source from the 2nd-gen connection. It is granted below, on this
# connection only. If the dry run still fails at the fetch, the build log names what is missing.
resource "google_service_account" "upstream_auto_builder" {
  count        = local.upstream_auto_build_sa ? 1 : 0
  project      = module.project.project_id
  account_id   = "sa-upstream-auto-build"
  display_name = "Runs the automatic Frappe/ERPNext update build (app-upstream-auto)"
}

resource "google_project_iam_member" "upstream_auto_builder" {
  for_each = local.upstream_auto_build_sa ? toset([
    "roles/iap.tunnelResourceAccessor", # gcloud compute ssh --tunnel-through-iap
    "roles/compute.viewer",             # describe the VMs; ssh reads the project's ssh keys
    "roles/cloudbuild.builds.viewer",   # the builds gate, this build's own start time, its trigger (main_tip)
    "roles/logging.logWriter",          # a user-specified account writes its build's log
  ]) : toset([])
  project = module.project.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.upstream_auto_builder[0].email}"
}

resource "google_secret_manager_secret_iam_member" "upstream_auto_builder_deploy_key" {
  count     = local.upstream_auto_build_sa ? 1 : 0
  project   = module.project.project_id
  secret_id = google_secret_manager_secret.deploy_ssh_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.upstream_auto_builder[0].email}"
}

# Also how upstream_auto.py main_tip reads main's tip once the repository is private: it asks this
# connection for a read token (v1.880.0, infra/docs/private-repo.md).
resource "google_cloudbuildv2_connection_iam_member" "upstream_auto_builder_read_token" {
  count    = local.upstream_auto_build_sa ? 1 : 0
  project  = module.project.project_id
  location = var.region
  name     = module.cloud_build_connection[0].id
  role     = "roles/cloudbuild.readTokenAccessor"
  member   = "serviceAccount:${google_service_account.upstream_auto_builder[0].email}"
}

# The Cloud Build service agent acting as this account, which it does to start the trigger's builds
# as it: the same grant iam.tf gives it on the provisioner (cloudbuild_service_agent_user), here on
# this one account only. Not yet proven necessary for a Pub/Sub-started build; without it, such a
# build would fail before its first step, which the alert's third condition reports.
resource "google_service_account_iam_member" "upstream_auto_builder_agent_user" {
  count              = local.upstream_auto_build_sa ? 1 : 0
  service_account_id = google_service_account.upstream_auto_builder[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:service-${module.project.number}@gcp-sa-cloudbuild.iam.gserviceaccount.com"
}

resource "google_pubsub_topic" "upstream_auto" {
  count   = local.upstream_auto_enabled ? 1 : 0
  project = module.project.project_id
  name    = "app-upstream-auto"
  labels  = { purpose = "automatic-upstream-update" }
}

resource "google_cloudbuild_trigger" "upstream_auto" {
  count           = local.upstream_auto_enabled ? 1 : 0
  project         = module.project.project_id
  location        = var.region
  name            = "app-upstream-auto"
  description     = "Automatic Frappe/ERPNext update: test VM, then production VM (scheduled, via Pub/Sub)"
  service_account = local.upstream_auto_build_sa ? google_service_account.upstream_auto_builder[0].id : local.cb_service_account
  tags            = ["app", "upstream", "automatic", "production"]

  pubsub_config {
    topic = google_pubsub_topic.upstream_auto[0].id
  }

  # Always main: the scheduled run takes whatever main holds, as a deploy does.
  source_to_build {
    repository = module.cloud_build_connection[0].repository_ids["infra-repo"]
    ref        = local.upstream_auto_ref
    repo_type  = "GITHUB"
  }

  git_file_source {
    path       = var.cloudbuild_upstream_auto_yaml_path
    repository = module.cloud_build_connection[0].repository_ids["infra-repo"]
    revision   = local.upstream_auto_ref
    repo_type  = "GITHUB"
  }

  # _DRY_RUN=true (on a manual run) goes through every check and installs nothing.
  substitutions = {
    _PROD_VM_NAME = var.standard_vm_name
    _PROD_VM_ZONE = local.standalone_vm_zone
    _TEST_VM_NAME = var.spot_vm_name
    _TEST_VM_ZONE = local.spot_vm_zone
    _DRY_RUN      = "false"
  }
}

resource "google_cloud_scheduler_job" "upstream_auto" {
  count       = local.upstream_auto_enabled ? 1 : 0
  project     = module.project.project_id
  region      = var.region
  name        = "app-upstream-auto"
  description = "Starts the app-upstream-auto trigger (via Pub/Sub): the automatic Frappe/ERPNext update"
  schedule    = var.upstream_auto_schedule
  time_zone   = var.upstream_auto_time_zone
  paused      = var.upstream_auto_paused

  pubsub_target {
    topic_name = google_pubsub_topic.upstream_auto[0].id
    data       = base64encode("scheduled")
  }
}

# The alert for the nights ERPNext cannot speak for itself: a prod that does not answer after an
# update cannot send its own email. infra/upstream_auto.py ends every run on one line, and the
# first condition fires on the two that need a person. The second covers a build that never gets
# to write that line because Cloud Build stopped it: the script keeps prod inside the build's
# budget, so this should not happen, and a record left Running also ends the next run ATTENTION.
resource "google_monitoring_notification_channel" "upstream_auto" {
  count        = local.upstream_auto_alert ? 1 : 0
  project      = module.project.project_id
  display_name = "Automatic Frappe/ERPNext update"
  type         = "email"
  labels = {
    email_address = var.upstream_auto_alert_email
  }
}

resource "google_monitoring_alert_policy" "upstream_auto" {
  count        = local.upstream_auto_alert ? 1 : 0
  project      = module.project.project_id
  display_name = "Automatic Frappe/ERPNext update needs a person"
  combiner     = "OR"

  conditions {
    display_name = "A build log says UPSTREAM-AUTO: FAILED or ATTENTION"
    condition_matched_log {
      filter = "resource.type=\"build\" AND (textPayload:\"UPSTREAM-AUTO: FAILED\" OR textPayload:\"UPSTREAM-AUTO: ATTENTION\")"
    }
  }

  # The lines Cloud Build itself writes at the end of a build it stopped (a timeout, a cancel), on
  # this trigger's builds only. Not yet seen on one of ours: check it the first time it fires.
  conditions {
    display_name = "Cloud Build stopped an app-upstream-auto build"
    condition_matched_log {
      filter = "resource.type=\"build\" AND resource.labels.build_trigger_id=\"${google_cloudbuild_trigger.upstream_auto[0].trigger_id}\" AND (textPayload:\"context deadline exceeded\" OR textPayload=\"TIMEOUT\" OR textPayload=\"CANCELLED\")"
    }
  }

  # Any build of this trigger that failed, whatever the reason: one that cannot fetch its source,
  # read the deploy key or act as its account fails before the script writes its line, and every
  # night would end so in silence. Cloud Build marks a failed build's last lines as errors; the
  # text match covers a log that carries no severity. A night that ended ATTENTION or FAILED fires
  # this too, inside the same 300 s notification window. Not yet seen on one of ours: check it the
  # first time it fires.
  conditions {
    display_name = "An app-upstream-auto build failed"
    condition_matched_log {
      filter = "resource.type=\"build\" AND resource.labels.build_trigger_id=\"${google_cloudbuild_trigger.upstream_auto[0].trigger_id}\" AND (severity>=ERROR OR textPayload=~\"^ERROR: \")"
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "300s"
    }
    auto_close = "604800s"
  }

  notification_channels = [google_monitoring_notification_channel.upstream_auto[0].id]

  documentation {
    mime_type = "text/markdown"
    content   = "The automatic Frappe/ERPNext update (Cloud Build trigger app-upstream-auto) ended FAILED or ATTENTION, failed before it could say why, or Cloud Build stopped it. Open the build log; the last line says why. On FAILED, the Platform Update record in ERPNext has the backup directory and the commits each app was on. infra/README.md, section 13, \"Automatic updates\", says what to do."
  }
}
