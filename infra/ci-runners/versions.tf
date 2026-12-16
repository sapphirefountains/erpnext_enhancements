# ============================================================================
# CI RUNNERS: A TERRAFORM ROOT OF ITS OWN
# ============================================================================
# This directory is NOT part of the root module in infra/. It has its own state, in a bucket in the
# runners' own Google Cloud project, and it is applied by hand by the project's owner, never by
# Cloud Build. Nothing here can see or change the ERPNext project: the provider below is pinned to
# var.project_id, and variables.tf refuses the ERPNext project's ID.
#
#   terraform init -backend-config=backend.hcl
#   terraform apply -var-file=ci-runners.tfvars
#
# README.md has the owner's steps, the design and the reasons for it.

terraform {
  required_version = ">= 1.12.2"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 7.27.0, < 8.0.0"
    }
  }
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}
