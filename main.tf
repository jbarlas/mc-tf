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
    // Only for Firebase Hosting (hosting.tf): those resources exist in the beta provider alone.
    google-beta = {
      source  = "hashicorp/google-beta"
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

// Credentials: ONLY the access token scripts/tf.sh takes from the `personal`
// gcloud configuration (TF_VAR_google_access_token). Setting access_token
// explicitly means the provider never falls back to application-default
// credentials, so a work/business ADC login can't be picked up by accident:
// plain `terraform plan` without the wrapper stops at the missing variable.
provider "google" {
  access_token = var.google_access_token
  project      = var.gcp_project
  region       = var.gcp_region
  zone         = var.gcp_zone

  // Bill API quota to this project. Required for the Billing Budgets API when
  // Terraform runs with user (not service account) credentials.
  user_project_override = true
  billing_project       = var.gcp_project
}

// Same credentials and project as above; used by hosting.tf only.
provider "google-beta" {
  access_token = var.google_access_token
  project      = var.gcp_project
  region       = var.gcp_region
  zone         = var.gcp_zone

  user_project_override = true
  billing_project       = var.gcp_project
}

// Wrong-project guard: the project these credentials resolve must be the one
// whose number you put in terraform.tfvars.
data "google_project" "this" {
  lifecycle {
    postcondition {
      condition     = self.number == var.expected_project_number
      error_message = "Project ${var.gcp_project} has number ${self.number}, not expected_project_number. Wrong project or wrong credentials: refusing to continue."
    }
  }
}

locals {
  network_tag = "minecraft-server"

  services = toset(concat(local.hosting ? ["firebasehosting.googleapis.com"] : [], local.chat_services, [
    "artifactregistry.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudfunctions.googleapis.com",
    "cloudscheduler.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "eventarc.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "iap.googleapis.com",
    "monitoring.googleapis.com",
    "pubsub.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
  ]))
}

// The README enables these once by hand too (so the first apply doesn't race
// API propagation); keeping them here documents what the stack depends on.
resource "google_project_service" "apis" {
  for_each           = local.services
  service            = each.value
  disable_on_destroy = false
}
