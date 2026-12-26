// Start page: a tiny 2nd-gen Cloud Function (a Cloud Run service underneath)
// that shows the VM's status and address and can start it. See functions/main.py.

// ---- The page key (Secret Manager) ------------------------------------------
// One key, in the one link everybody uses. Generated here unless you supply your
// own. It ends up in Terraform state, which is why state lives in a private
// bucket (README "Security model"). There is no owner key: who is the owner or a
// moderator is decided by Google sign-in (owner_emails, moderator_emails).

resource "random_password" "start_token" {
  length  = 32
  special = false
}

locals {
  start_token = var.start_token != "" ? var.start_token : random_password.start_token.result
}

resource "google_secret_manager_secret" "start_token" {
  secret_id = "mc-start-token"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "start_token" {
  secret      = google_secret_manager_secret.start_token.id
  secret_data = local.start_token
}

// Optional DuckDNS token for the fixed server name. Terraform creates the secret
// EMPTY: the owner adds its value by hand (README, Fixed server name), so the
// token is never in tfvars or state. The page reads it at runtime.
resource "google_secret_manager_secret" "duckdns_token" {
  count     = length(var.duckdns_domains) > 0 ? 1 : 0
  secret_id = "mc-duckdns-token"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

// Key for the page's own 24-hour sign-in sessions (functions/main.py, make_session).
// Terraform creates the secret EMPTY and grants the page read access to this one
// secret: the value (32 random bytes) is made and stored by scripts/session-key.sh,
// which the owner runs once after apply (output session_key_cmd), so it never
// passes through tfvars, a plan or state, and nobody ever sees it. Running the
// script again replaces it, which signs everybody out. Until it has run, sign-in
// keeps working the old way (Google's own token, one hour). Only with sign-in set up.
resource "google_secret_manager_secret" "session_key" {
  count     = var.google_oauth_client_id != "" ? 1 : 0
  secret_id = "mc-session-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

// ---- Least-privilege identity ----------------------------------------------

resource "google_service_account" "page" {
  account_id   = "mc-start-page"
  display_name = "Minecraft start page"
  depends_on   = [google_project_service.apis]
}

// Granted on the one VM only (instance-level IAM), not the project.
// setScheduling: switch Spot/standard before a start (Spot fallback).
// setLabels: clear the budget lock when the owner starts the server.
// setMetadata: push the copy of the world/player settings (the mc-config key)
//   that mc-agent reads; the record itself is settings.json in the state bucket
//   (state.tf).
//   NOTE: setMetadata can change any metadata key, including startup-script
//   and mc-agent-py (the agent it runs), so this service account can effectively run code as root on the VM. The VM
//   has no service account (no Google API access) unless web_chat is on, and
//   then only one that reaches the chat database the page can reach anyway
//   (chat.tf). The page only ever rewrites its own keys, but treat the page
//   identity as VM-admin. See README.
//   The same key space carries mc-export (the request for a world .zip). The
//   moderators (mc-roles before) now live in the state bucket: the page reads
//   mc-roles once to move them, then removes the key.
// getGuestAttributes: read mc-agent's progress report (mc/state).
resource "google_project_iam_custom_role" "instance_control" {
  role_id     = "minecraftInstanceControl"
  title       = "Minecraft VM start/stop"
  description = "Get, start, stop, reschedule and configure the Minecraft VM (bound on that instance only)."
  permissions = [
    "compute.instances.get",
    "compute.instances.getGuestAttributes",
    "compute.instances.setLabels",
    "compute.instances.setMetadata",
    "compute.instances.setScheduling",
    "compute.instances.start",
    "compute.instances.stop",
  ]
}

resource "google_compute_instance_iam_member" "page" {
  instance_name = google_compute_instance.minecraft_server_instance.name
  zone          = var.gcp_zone
  role          = google_project_iam_custom_role.instance_control.id
  member        = "serviceAccount:${google_service_account.page.email}"
}

// Operations cannot carry their own IAM policy, so reading them is the one
// project-level grant: it lets the page wait for a start to finish and see
// whether it failed for lack of Spot capacity. It reveals operation status only.
resource "google_project_iam_custom_role" "operations_read" {
  role_id     = "minecraftOperationsRead"
  title       = "Read zonal operations"
  description = "Lets the Minecraft start page poll the result of its own start/stop requests."
  permissions = ["compute.zoneOperations.get"]
}

resource "google_project_iam_member" "page_operations" {
  project = var.gcp_project
  role    = google_project_iam_custom_role.operations_read.id
  member  = "serviceAccount:${google_service_account.page.email}"
}

resource "google_secret_manager_secret_iam_member" "page_start_token" {
  secret_id = google_secret_manager_secret.start_token.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.page.email}"
}

// Read only: the page can use the key but can never add or replace one.
resource "google_secret_manager_secret_iam_member" "page_session_key" {
  count     = var.google_oauth_client_id != "" ? 1 : 0
  secret_id = google_secret_manager_secret.session_key[0].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.page.email}"
}

resource "google_secret_manager_secret_iam_member" "page_duckdns_token" {
  count     = length(var.duckdns_domains) > 0 ? 1 : 0
  secret_id = google_secret_manager_secret.duckdns_token[0].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.page.email}"
}

// ---- Function source (shared with budget.tf) -------------------------------

data "archive_file" "functions" {
  type        = "zip"
  source_dir  = "${path.module}/functions"
  output_path = "${path.module}/.build/functions.zip" // gitignored
  excludes    = ["__pycache__", ".venv", "static/__pycache__"]
}

resource "random_id" "functions_src" {
  byte_length = 4
}

resource "google_storage_bucket" "functions_src" {
  // Random suffix: the bucket name doesn't reveal the project ID.
  name                        = "mc-functions-src-${random_id.functions_src.hex}"
  location                    = var.gcp_region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_object" "functions" {
  // Content-addressed, so a code change redeploys the functions.
  name   = "functions-${data.archive_file.functions.output_md5}.zip"
  bucket = google_storage_bucket.functions_src.name
  source = data.archive_file.functions.output_path
}

// Our own image repository for the two functions, with a cleanup policy, so
// old builds don't pile up past the 0.5 GB free tier (the auto-created
// gcf-artifacts repository has none).
resource "google_artifact_registry_repository" "functions" {
  repository_id = "mc-functions"
  location      = var.gcp_region
  format        = "DOCKER"
  description   = "Images built for the Minecraft start page and budget functions"

  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-latest"
    action = "KEEP"
    most_recent_versions {
      keep_count = 2
    }
  }
  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"
    condition {
      older_than = "604800s" // 7 days; the KEEP rule always protects the newest 2
    }
  }

  depends_on = [google_project_service.apis]
}

// Dedicated build identity for both functions instead of the default compute
// service account (which has Editor in a project without an organization).
// It can write build logs, push to our repository, and read function source:
// our source bucket and the gcf-v2-sources-* bucket Cloud Functions copies it
// into. It cannot read any other bucket (such as the Terraform state bucket).
resource "google_service_account" "build" {
  account_id   = "mc-functions-build"
  display_name = "Minecraft functions build"
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "build_logs" {
  project = var.gcp_project
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.build.email}"
}

resource "google_artifact_registry_repository_iam_member" "build_push" {
  project    = var.gcp_project
  location   = var.gcp_region
  repository = google_artifact_registry_repository.functions.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.build.email}"
}

resource "google_project_iam_member" "build_source" {
  project = var.gcp_project
  role    = "roles/storage.objectViewer"
  member  = "serviceAccount:${google_service_account.build.email}"

  condition {
    title       = "function-source-buckets-only"
    description = "Only the function source bucket and Cloud Functions' gcf-v2-sources-* buckets."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.functions_src.name}\") || resource.name.startsWith(\"projects/_/buckets/gcf-v2-sources-\")"
  }
}

// ---- The page itself -------------------------------------------------------

locals {
  page_function_name = "mc-start-page"
  // Cloud Run's other address for the same service: <name>-<project number>.<region>.run.app
  page_regional_host = "${local.page_function_name}-${data.google_project.this.number}.${var.gcp_region}.run.app"
}

resource "google_cloudfunctions2_function" "page" {
  name     = local.page_function_name
  location = var.gcp_region

  build_config {
    runtime           = "python312"
    entry_point       = "page"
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
    // One instance keeps the in-memory start limiter global; the VM's own
    // lastStartTimestamp provides the cooldown across cold starts.
    min_instance_count = 0
    max_instance_count = 1
    // Concurrency > 1 (needs a full vCPU) so status polls and a flood of 404s
    // can't block each other or a running start. Still $0 idle at 0 instances.
    max_instance_request_concurrency = 8
    available_cpu                    = "1"
    available_memory                 = "512M"
    // Worst-case start chain in main.py is a backup plus ~6 min of operation polling.
    timeout_seconds                = 600
    ingress_settings               = "ALLOW_ALL"
    all_traffic_on_latest_revision = true
    service_account_email          = google_service_account.page.email

    environment_variables = {
      PROJECT                      = var.gcp_project
      ZONE                         = var.gcp_zone
      INSTANCE                     = google_compute_instance.minecraft_server_instance.name
      SPOT                         = tostring(var.spot)
      MC_PORT                      = tostring(var.mc_port)
      START_COOLDOWN_SECONDS       = tostring(var.start_cooldown_minutes * 60)
      MAX_STARTS_PER_HOUR          = tostring(var.max_starts_per_hour)
      FRIENDS_CAN_SWITCH           = tostring(var.friends_can_switch_worlds)
      SHOW_ONLINE_NAMES_TO_FRIENDS = tostring(var.show_online_names_to_friends)
      SHOW_POSITIONS_TO_FRIENDS    = tostring(var.show_positions_to_friends)
      MAP_LIVE_MINUTES             = tostring(var.map_live_minutes)
      MC_TYPE                      = var.mc_type
      MC_VERSION                   = var.mc_version
      AUTOSTOP_MINUTES             = tostring(var.autostop_idle_minutes)
      BUDGET_AMOUNT                = tostring(var.budget_amount)
      BUDGET_CURRENCY              = var.budget_currency
      // Owner sign-in: both empty = no one is the owner (Server settings off).
      GOOGLE_CLIENT_ID = var.google_oauth_client_id
      OWNER_EMAILS     = join(",", [for e in var.owner_emails : lower(e)])
      BACKUP_URL       = google_cloudfunctions2_function.backup.service_config[0].uri
      EXPORT_BUCKET    = google_storage_bucket.world_exports.name
      // The record of the owner's settings and moderators (state.tf).
      STATE_BUCKET     = google_storage_bucket.state.name
      EXPORT_MAX_GB    = tostring(var.export_max_gb)
      PAGE_SA          = google_service_account.page.email
      MODERATOR_EMAILS = join(",", [for e in var.moderator_emails : lower(e)])
      // The 24-hour session key: read at runtime (latest version, re-read every
      // few minutes), so a rotation needs no new revision and the page works
      // before the owner has stored it.
      SESSION_KEY_SECRET = var.google_oauth_client_id != "" ? google_secret_manager_secret.session_key[0].secret_id : ""
      // The owner's own allowlist entry, which moderators can't remove.
      OWNER_MINECRAFT_NAME = var.owner_minecraft_name
      // Fixed name: read at runtime (not secret_environment_variables), so the
      // page deploys and works before the owner has added the token.
      DUCKDNS_DOMAINS = join(",", var.duckdns_domains)
      DUCKDNS_SECRET  = length(var.duckdns_domains) > 0 ? google_secret_manager_secret.duckdns_token[0].secret_id : ""
      // The addresses the page answers on, exactly: the Hosting one (if any) and
      // its regional run.app one. The ...a.run.app address Terraform prints can't
      // be listed here (it isn't known before the function exists); main.py
      // recognises that one by its shape and the service's name.
      PAGE_HOSTS = join(",", compact([local.hosting_host, local.page_regional_host]))
      // Waypoints on the map (waypoints.tf): the same limits the VM agent gets.
      WAYPOINTS_PER_PLAYER = tostring(var.waypoints_per_player)
      WAYPOINTS_PER_WORLD  = tostring(var.waypoints_per_world)
      // Web chat (chat.tf). Both empty = the feature is off and the page says
      // nothing about chat. The key is public by design: every reader's browser
      // gets it (see chat.tf for what it can and can't do).
      CHAT_DATABASE = local.chat_database
      CHAT_API_KEY  = local.chat_api_key
    }

    // Read from Secret Manager when an instance starts; never in plain env.
    // Pinned to the current version so rotating a token rolls out a new revision.
    secret_environment_variables {
      key        = "START_TOKEN"
      project_id = var.gcp_project
      secret     = google_secret_manager_secret.start_token.secret_id
      version    = google_secret_manager_secret_version.start_token.version // new token => new revision
    }
  }

  lifecycle {
    precondition {
      condition     = (var.google_oauth_client_id == "") == (length(var.owner_emails) == 0)
      error_message = "Set google_oauth_client_id and owner_emails together (README \"Owner sign-in\"), or leave both empty (Server settings stay off)."
    }
    precondition {
      condition     = length(var.moderator_emails) == 0 || (var.google_oauth_client_id != "" && length(var.owner_emails) > 0)
      error_message = "moderator_emails needs owner sign-in to be set up first: set google_oauth_client_id and owner_emails (README \"Owner sign-in\")."
    }
  }

  depends_on = [
    google_project_iam_member.build_logs,
    google_artifact_registry_repository_iam_member.build_push,
    google_project_iam_member.build_source,
    google_secret_manager_secret_version.start_token,
    google_secret_manager_secret_iam_member.page_start_token,
    google_secret_manager_secret_iam_member.page_session_key,
    google_storage_bucket_iam_member.page_state,
    // Web chat (nothing when web_chat = false): the page can use the database
    // and still set the VM's metadata before a revision asks for either.
    google_project_iam_member.page_chat,
    google_service_account_iam_member.page_act_as_vm_chat,
  ]
}

// Anyone may load the page; the API answers only to a valid token.
resource "google_cloud_run_v2_service_iam_member" "page_public" {
  project  = var.gcp_project
  location = var.gcp_region
  name     = google_cloudfunctions2_function.page.service_config[0].service
  role     = "roles/run.invoker"
  member   = "allUsers"
}
