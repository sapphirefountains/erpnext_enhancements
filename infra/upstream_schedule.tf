/**
 * Copyright 2026 Google LLC
 */

# ============================================================================
# AUTOMATIC FRAPPE/ERPNEXT UPDATES: THE TRIGGER, THE SCHEDULE AND THE ALERT
# ============================================================================
# A Cloud Scheduler job publishes to one Pub/Sub topic on var.upstream_auto_schedule (Monday to
# Thursday nights at 02:45 Mountain by default, Nik's pick of 2026-11-30), and the topic starts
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
# The job never retries (retry_count = 0): a run that did not start is tried again on the next
# scheduled night, not blindly a minute later.
#
# Shared state only, like the other triggers. The trigger is defined here rather than in the
# cloud-build-v2-connection module, whose triggers are push or pull-request triggers only.

locals {
  upstream_auto_enabled = var.deployment_mode == "shared" && var.provision_cloud_build && var.upstream_auto_schedule != ""
  upstream_auto_alert   = local.upstream_auto_enabled && var.upstream_auto_alert_email != ""
  upstream_auto_ref     = "refs/heads/main"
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
  service_account = local.cb_service_account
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
  count            = local.upstream_auto_enabled ? 1 : 0
  project          = module.project.project_id
  region           = var.region
  name             = "app-upstream-auto"
  description      = "Starts the app-upstream-auto trigger (via Pub/Sub): the automatic Frappe/ERPNext update"
  schedule         = var.upstream_auto_schedule
  time_zone        = var.upstream_auto_time_zone
  paused           = var.upstream_auto_paused
  attempt_deadline = "60s"

  retry_config {
    retry_count = 0
  }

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

  alert_strategy {
    notification_rate_limit {
      period = "300s"
    }
    auto_close = "604800s"
  }

  notification_channels = [google_monitoring_notification_channel.upstream_auto[0].id]

  documentation {
    mime_type = "text/markdown"
    content   = "The automatic Frappe/ERPNext update (Cloud Build trigger app-upstream-auto) ended FAILED or ATTENTION, or Cloud Build stopped it. Open the build log; the last line says why. On FAILED, the Platform Update record in ERPNext has the backup directory and the commits each app was on. infra/README.md, section 13, \"Automatic updates\", says what to do."
  }
}
