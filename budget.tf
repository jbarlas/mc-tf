// Monthly billing budget for this project: e-mail alerts at 50% and 90%, and at
// 100% a Pub/Sub message makes the budget-stop function force-stop the VM,
// close the start page to everyone (owner included) and label the VM locked.
// Under budget again (new month, or a raised budget + apply) it undoes that.

resource "google_pubsub_topic" "budget" {
  name       = "mc-budget-alerts"
  depends_on = [google_project_service.apis]
}

// Optional extra recipients. Billing account admins get the alerts by default.
resource "google_monitoring_notification_channel" "budget_email" {
  for_each     = toset(var.budget_alert_emails)
  display_name = "Minecraft budget: ${each.value}"
  type         = "email"
  labels = {
    email_address = each.value
  }
  depends_on = [google_project_service.apis]
}

resource "google_billing_budget" "minecraft" {
  billing_account = var.billing_account
  display_name    = "Minecraft (${var.gcp_project})"

  budget_filter {
    projects        = ["projects/${data.google_project.this.number}"]
    calendar_period = "MONTH"
  }

  amount {
    specified_amount {
      currency_code = var.budget_currency
      units         = tostring(var.budget_amount)
    }
  }

  threshold_rules {
    threshold_percent = 0.5
  }
  threshold_rules {
    threshold_percent = 0.9
  }
  threshold_rules {
    threshold_percent = 1.0
  }

  all_updates_rule {
    pubsub_topic                     = google_pubsub_topic.budget.id
    schema_version                   = "1.0"
    monitoring_notification_channels = [for c in google_monitoring_notification_channel.budget_email : c.id]
    disable_default_iam_recipients   = false
  }

  depends_on = [google_project_service.apis]
}

// ---- Kill switch -------------------------------------------------------------

resource "google_service_account" "budget" {
  account_id   = "mc-budget-stop"
  display_name = "Minecraft budget kill switch"
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_custom_role" "budget_stop" {
  role_id     = "minecraftBudgetStop"
  title       = "Minecraft VM budget stop"
  description = "Get, stop and label the Minecraft VM (bound on that instance only)."
  permissions = [
    "compute.instances.get",
    "compute.instances.setLabels",
    "compute.instances.stop",
  ]
}

resource "google_compute_instance_iam_member" "budget" {
  instance_name = google_compute_instance.minecraft_server_instance.name
  zone          = var.gcp_zone
  role          = google_project_iam_custom_role.budget_stop.id
  member        = "serviceAccount:${google_service_account.budget.email}"
}

// The function polls the setLabels operation, which needs this read-only grant.
resource "google_project_iam_member" "budget_operations" {
  project = var.gcp_project
  role    = google_project_iam_custom_role.operations_read.id
  member  = "serviceAccount:${google_service_account.budget.email}"
}

resource "google_cloudfunctions2_function" "budget_stop" {
  name     = "mc-budget-stop"
  location = var.gcp_region

  build_config {
    runtime           = "python312"
    entry_point       = "budget_stop"
    docker_repository = google_artifact_registry_repository.functions.id
    service_account   = google_service_account.build.id
    source {
      storage_source {
        bucket = google_storage_bucket.functions_src.name
        object = google_storage_bucket_object.functions.name
      }
    }
  }

  service_config {
    min_instance_count             = 0
    max_instance_count             = 1
    available_memory               = "256M"
    timeout_seconds                = 120
    ingress_settings               = "ALLOW_INTERNAL_ONLY"
    all_traffic_on_latest_revision = true
    service_account_email          = google_service_account.budget.email

    environment_variables = {
      PROJECT      = var.gcp_project
      ZONE         = var.gcp_zone
      INSTANCE     = google_compute_instance.minecraft_server_instance.name
      REGION       = var.gcp_region
      PAGE_SERVICE = google_cloudfunctions2_function.page.service_config[0].service
    }
  }

  event_trigger {
    trigger_region        = var.gcp_region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.budget.id
    retry_policy          = "RETRY_POLICY_DO_NOT_RETRY" // notifications repeat anyway
    service_account_email = google_service_account.budget.email
  }

  depends_on = [
    google_project_iam_member.build_logs,
    google_artifact_registry_repository_iam_member.build_push,
    google_project_iam_member.build_source,
  ]
}

// At 100% the kill switch also removes the page's public (allUsers) invoker
// binding, so anonymous traffic stops reaching the container; under budget it
// adds it back. Bound on the page's Cloud Run service only.
resource "google_project_iam_custom_role" "page_access" {
  role_id     = "minecraftPageAccess"
  title       = "Minecraft start page public access"
  description = "Read and change who may invoke the Minecraft start page (bound on that service only)."
  permissions = [
    "run.services.getIamPolicy",
    "run.services.setIamPolicy",
  ]
}

resource "google_cloud_run_v2_service_iam_member" "budget_page_access" {
  project  = var.gcp_project
  location = var.gcp_region
  name     = google_cloudfunctions2_function.page.service_config[0].service
  role     = google_project_iam_custom_role.page_access.id
  member   = "serviceAccount:${google_service_account.budget.email}"
}

// The trigger delivers events as the budget service account.
resource "google_cloud_run_v2_service_iam_member" "budget_invoker" {
  project  = var.gcp_project
  location = var.gcp_region
  name     = google_cloudfunctions2_function.budget_stop.service_config[0].service
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.budget.email}"
}
