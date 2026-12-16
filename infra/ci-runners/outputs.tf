output "image_repository" {
  description = "Push the reconciler image here (README.md, owner step 9)."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.reconciler.repository_id}"
}

output "app_key_secret" {
  description = "Add the GitHub App's private key as a version of this secret (README.md, owner step 8)."
  value       = google_secret_manager_secret.github_app_key.secret_id
}

output "runner_label" {
  description = "The value for the CI_RUNNER_LABEL repository variable, set after the flip."
  value       = var.runner_label
}

output "reconciler_service_account" {
  value = google_service_account.reconciler.email
}

output "reconciler_running" {
  description = "false until reconciler_image is set: no schedule, no runners."
  value       = local.reconciler_on
}
