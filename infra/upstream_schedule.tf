/**
 * Copyright 2026 Google LLC
 */

# ============================================================================
# AUTOMATIC FRAPPE/ERPNEXT UPDATES: THE SCHEDULE AND THE ALERT
# ============================================================================
# A Cloud Scheduler job runs the app-upstream-auto trigger (cloud_build.tf) on
# var.upstream_auto_schedule, Monday to Thursday nights at 02:45 Mountain by default (Nik,
# 2026-11-30). The build runs infra/upstream_auto.py, which decides for itself whether there is
# anything to install; on most nights it ends "up to date" in under a minute. Runbook:
# infra/README.md, section 13, "Automatic updates".
#
# Three off switches, from the everyday one to the hard one:
#   1. Platform Update Settings in ERPNext, "Install releases automatically" (ships unticked).
#   2. `gcloud scheduler jobs pause app-upstream-auto --location=<region>`, at once; set
#      var.upstream_auto_paused = true to keep it paused across applies.
#   3. var.upstream_auto_schedule = "" removes the job.
#
# The job never retries (retry_count = 0): a run that did not start is tried again on the next
# scheduled night, not blindly a minute later.
#
# Shared state only, like the triggers it runs.

locals {
  upstream_auto_enabled = var.deployment_mode == "shared" && var.provision_cloud_build && var.upstream_auto_schedule != ""
  upstream_auto_alert   = local.upstream_auto_enabled && var.upstream_auto_alert_email != ""
}

# The scheduler's own identity. It can start builds and act as the builds' service account,
# which running a trigger that names one requires, and nothing else.
resource "google_service_account" "upstream_scheduler" {
  count        = local.upstream_auto_enabled ? 1 : 0
  project      = module.project.project_id
  account_id   = "sa-upstream-scheduler"
  display_name = "Starts the automatic Frappe/ERPNext update build"
}

resource "google_project_iam_member" "upstream_scheduler_builds" {
  count   = local.upstream_auto_enabled ? 1 : 0
  project = module.project.project_id
  role    = "roles/cloudbuild.builds.editor"
  member  = "serviceAccount:${google_service_account.upstream_scheduler[0].email}"
}

resource "google_service_account_iam_member" "upstream_scheduler_act_as_builder" {
  count              = local.upstream_auto_enabled ? 1 : 0
  service_account_id = local.cb_service_account
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.upstream_scheduler[0].email}"
}

resource "google_cloud_scheduler_job" "upstream_auto" {
  count            = local.upstream_auto_enabled ? 1 : 0
  project          = module.project.project_id
  region           = var.region
  name             = "app-upstream-auto"
  description      = "Runs the app-upstream-auto trigger: the automatic Frappe/ERPNext update (infra/upstream_auto.py)"
  schedule         = var.upstream_auto_schedule
  time_zone        = var.upstream_auto_time_zone
  paused           = var.upstream_auto_paused
  attempt_deadline = "60s"

  retry_config {
    retry_count = 0
  }

  # The same request `gcloud builds triggers run app-upstream-auto --branch=main` sends.
  http_target {
    http_method = "POST"
    uri         = "https://cloudbuild.googleapis.com/v1/${module.cloud_build_connection[0].trigger_ids["app-upstream-auto"]}:run"
    headers     = { "Content-Type" = "application/json" }
    body        = base64encode(jsonencode({ source = { branchName = "main" } }))

    oauth_token {
      service_account_email = google_service_account.upstream_scheduler[0].email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_iam_member.upstream_scheduler_builds,
    google_service_account_iam_member.upstream_scheduler_act_as_builder,
  ]
}

# The alert for the nights ERPNext cannot speak for itself: a prod that does not answer after an
# update cannot send its own email. infra/upstream_auto.py ends every run on one line, and this
# fires on the two that need a person.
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

  alert_strategy {
    notification_rate_limit {
      period = "300s"
    }
    auto_close = "604800s"
  }

  notification_channels = [google_monitoring_notification_channel.upstream_auto[0].id]

  documentation {
    mime_type = "text/markdown"
    content   = "The automatic Frappe/ERPNext update (Cloud Build trigger app-upstream-auto) ended FAILED or ATTENTION. Open the build log; the last line says why. On FAILED, the Platform Update record in ERPNext has the backup directory and the commits each app was on. infra/README.md, section 13, \"Automatic updates\", says what to do."
  }
}
