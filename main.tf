terraform {
  required_version = ">= 1.5"

  // State lives in a private GCS bucket in your own project. The bucket name is
  // passed at init time (see README), never hardcoded here:
  //   ./scripts/tf.sh init -backend-config=backend.hcl
  // State contains the generated start/owner tokens: keep the bucket private.
  backend "gcs" {}

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.10"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
}

// Credentials come from GOOGLE_OAUTH_ACCESS_TOKEN, which scripts/tf.sh sets from
// the dedicated `personal` gcloud configuration. Nothing here reads
// application-default credentials on purpose (see README "Credentials").
provider "google" {
  project = var.gcp_project
  region  = var.gcp_region
  zone    = var.gcp_zone

  // Bill API quota to this project. Required for the Billing Budgets API when
  // Terraform runs with user (not service account) credentials.
  user_project_override = true
  billing_project       = var.gcp_project
}

data "google_project" "this" {}

locals {
  network_tag = "minecraft-server"

  services = toset([
    "artifactregistry.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudfunctions.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "eventarc.googleapis.com",
    "iam.googleapis.com",
    "iap.googleapis.com",
    "monitoring.googleapis.com",
    "pubsub.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
  ])
}

// The README enables these once by hand too (so the first apply doesn't race
// API propagation); keeping them here documents what the stack depends on.
resource "google_project_service" "apis" {
  for_each           = local.services
  service            = each.value
  disable_on_destroy = false
}
