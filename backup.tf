// Backups of the world disk (snapshots), taken only when the world changed.
//
//   Cloud Scheduler ──every 5 min, OIDC──▶ mc-backup function ──▶ snapshot / prune / restore
//   start page (owner) ──IAM-authenticated call──▶      "
//   VM agent ──guest attribute mc/backup (change marker, !backup)──▶ read by the function
//   VM agent ──signed URL (made by the page)──▶ exports bucket ──signed URL──▶ owner's browser
//
// The VM has no service account. See functions/main.py ("Backup function"),
// functions/backups.py (the rules) and the README ("Backups").

// ---- Identity and permissions of the backup function -----------------------

resource "google_service_account" "backup" {
  account_id   = "mc-backup"
  display_name = "Minecraft world backups"
  depends_on   = [google_project_service.apis]
}

// On the one VM only. stop/detachDisk/attachDisk are used by a restore.
resource "google_project_iam_custom_role" "backup_instance" {
  role_id     = "minecraftBackupInstance"
  title       = "Minecraft backup: VM"
  description = "Read the Minecraft VM and its guest attributes; stop it and swap its world disk for a restore (bound on that instance only)."
  permissions = [
    "compute.instances.get",
    "compute.instances.getGuestAttributes",
    "compute.instances.stop",
    "compute.instances.attachDisk",
    "compute.instances.detachDisk",
  ]
}

resource "google_compute_instance_iam_member" "backup" {
  instance_name = google_compute_instance.minecraft_server_instance.name
  zone          = var.gcp_zone
  role          = google_project_iam_custom_role.backup_instance.id
  member        = "serviceAccount:${google_service_account.backup.email}"
}

locals {
  world_disk_resource = "projects/${var.gcp_project}/zones/${var.gcp_zone}/disks/${google_compute_disk.world.name}"
  backup_snapshots    = "projects/${var.gcp_project}/global/snapshots/mc-world-"
}

// The world disk, by NAME (an IAM condition on a project-level binding), not a
// policy on the disk itself: a restore deletes and recreates the disk, and a
// policy set on the disk would be deleted with it.
// setLabels: remember the agent's change marker. delete/use: a restore.
resource "google_project_iam_custom_role" "backup_disk" {
  role_id     = "minecraftBackupDisk"
  title       = "Minecraft backup: world disk"
  description = "Snapshot, label, delete and re-attach the Minecraft world disk (granted for that disk's name only)."
  permissions = [
    "compute.disks.get",
    "compute.disks.createSnapshot",
    "compute.disks.setLabels",
    "compute.disks.use",
    "compute.disks.delete",
  ]
}

resource "google_project_iam_member" "backup_disk" {
  project = var.gcp_project
  role    = google_project_iam_custom_role.backup_disk.id
  member  = "serviceAccount:${google_service_account.backup.email}"

  condition {
    title       = "minecraft-world-disk-only"
    description = "Only the disk named ${google_compute_disk.world.name} in ${var.gcp_zone}."
    expression  = "resource.name == \"${local.world_disk_resource}\""
  }
}

// Snapshots whose name starts with mc-world- only: read, label (restore
// progress), delete (retention) and use as the source of the restored disk.
resource "google_project_iam_custom_role" "backup_snapshots" {
  role_id     = "minecraftBackupSnapshots"
  title       = "Minecraft backup: its snapshots"
  description = "Read, label, delete and restore from snapshots named mc-world-* (granted for that name prefix only)."
  permissions = [
    "compute.snapshots.get",
    "compute.snapshots.setLabels",
    "compute.snapshots.delete",
    "compute.snapshots.useReadOnly",
  ]
}

resource "google_project_iam_member" "backup_snapshots" {
  project = var.gcp_project
  role    = google_project_iam_custom_role.backup_snapshots.id
  member  = "serviceAccount:${google_service_account.backup.email}"

  condition {
    title       = "mc-world-snapshots-only"
    description = "Only snapshots whose name starts with mc-world-."
    expression  = "resource.name.startsWith(\"${local.backup_snapshots}\")"
  }
}

// What can't be narrowed to one resource, because Compute Engine checks it on
// the project: listing snapshots, and CREATING a snapshot or a disk (the new
// resource doesn't exist yet). Create-only: nothing here can read, change or
// delete anything that exists. zoneOperations.get: wait for its own operations.
resource "google_project_iam_custom_role" "backup_project" {
  role_id     = "minecraftBackupCreate"
  title       = "Minecraft backup: list and create"
  description = "List snapshots; create snapshots and the restored world disk; read zonal operations."
  permissions = [
    "compute.snapshots.list",
    "compute.snapshots.create",
    "compute.disks.create",
    "compute.zoneOperations.get",
  ]
}

resource "google_project_iam_member" "backup_project" {
  project = var.gcp_project
  role    = google_project_iam_custom_role.backup_project.id
  member  = "serviceAccount:${google_service_account.backup.email}"
}

// ---- The function -----------------------------------------------------------

resource "google_cloudfunctions2_function" "backup" {
  name     = "mc-backup"
  location = var.gcp_region

  build_config {
    runtime           = "python312"
    entry_point       = "backup"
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
    min_instance_count = 0
    // One instance, so its in-memory lock makes snapshot/restore steps one at a
    // time; a few concurrent requests so the owner's list isn't stuck behind a
    // running restore.
    max_instance_count               = 1
    max_instance_request_concurrency = 4
    available_cpu                    = "1"
    available_memory                 = "256M"
    timeout_seconds                  = 540
    // Reachable from the internet but NOT public: there is no allUsers
    // invoker, so Cloud Run rejects every caller except the two service
    // accounts granted roles/run.invoker below.
    ingress_settings               = "ALLOW_ALL"
    all_traffic_on_latest_revision = true
    service_account_email          = google_service_account.backup.email

    environment_variables = {
      PROJECT                 = var.gcp_project
      ZONE                    = var.gcp_zone
      INSTANCE                = google_compute_instance.minecraft_server_instance.name
      DISK                    = google_compute_disk.world.name
      DISK_TYPE               = google_compute_disk.world.type
      DISK_GB                 = tostring(var.world_disk_gb)
      BACKUP_INTERVAL_MINUTES = tostring(var.backup_interval_minutes)
      BACKUP_KEEP_HOURS       = tostring(var.backup_keep_hours)
      BACKUP_KEEP_DAYS        = tostring(var.backup_keep_days)
      BACKUP_KEEP_WEEKS       = tostring(var.backup_keep_weeks)
      LOGS_BUCKET             = google_storage_bucket.world_exports.name
    }
  }

  depends_on = [
    google_project_iam_member.build_logs,
    google_artifact_registry_repository_iam_member.build_push,
    google_project_iam_member.build_source,
  ]
}

// ---- Who may call it: Cloud Scheduler and the start page --------------------

resource "google_service_account" "backup_scheduler" {
  account_id   = "mc-backup-scheduler"
  display_name = "Minecraft backup schedule (invokes the backup function)"
  depends_on   = [google_project_service.apis]
}

resource "google_cloud_run_v2_service_iam_member" "backup_scheduler" {
  project  = var.gcp_project
  location = var.gcp_region
  name     = google_cloudfunctions2_function.backup.service_config[0].service
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.backup_scheduler.email}"
}

// The page's only new power over backups: asking this function (list, back up
// now, restore). The function checks every request and always backs the
// current disk up before a restore.
resource "google_cloud_run_v2_service_iam_member" "backup_page" {
  project  = var.gcp_project
  location = var.gcp_region
  name     = google_cloudfunctions2_function.backup.service_config[0].service
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.page.email}"
}

// A check every few minutes (not a snapshot every few minutes: the function
// snapshots at most once per backup_interval_minutes, and only if the world
// changed). The short period is what lets it catch a shutdown's last change
// marker and answer !backup promptly, with a VM that can't call anything itself.
resource "google_cloud_scheduler_job" "backup" {
  name             = "mc-backup-check"
  region           = var.gcp_region
  schedule         = var.backup_check_schedule
  time_zone        = "Etc/UTC"
  attempt_deadline = "540s"

  retry_config {
    retry_count = 0 // the next run is minutes away
  }

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.backup.service_config[0].uri
    body        = base64encode(jsonencode({ action = "tick" }))
    headers     = { "Content-Type" = "application/json" }

    oidc_token {
      service_account_email = google_service_account.backup_scheduler.email
      audience              = google_cloudfunctions2_function.backup.service_config[0].uri
    }
  }

  depends_on = [google_project_service.apis, google_cloud_run_v2_service_iam_member.backup_scheduler]
}

// ---- The last sessions' logs ---------------------------------------------------
// Guest attributes (where the log viewer reads from) are gone once the VM stops.
// Every minute the backup function copies the running VM's log tail, cleaned,
// to logs/ in the private bucket below; when the VM is off the call does one
// instances.get and nothing else. The VM itself gets no credentials.

resource "google_cloud_scheduler_job" "save_logs" {
  name             = "mc-save-logs"
  region           = var.gcp_region
  schedule         = "* * * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "30s"

  retry_config {
    retry_count = 0 // the next run is a minute away
  }

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.backup.service_config[0].uri
    body        = base64encode(jsonencode({ action = "savelogs" }))
    headers     = { "Content-Type" = "application/json" }

    oidc_token {
      service_account_email = google_service_account.backup_scheduler.email
      audience              = google_cloudfunctions2_function.backup.service_config[0].uri
    }
  }

  depends_on = [google_project_service.apis, google_cloud_run_v2_service_iam_member.backup_scheduler]
}

resource "google_project_iam_custom_role" "log_objects" {
  role_id     = "minecraftSessionLogs"
  title       = "Minecraft saved session logs"
  description = "Write, read and replace the saved log objects (granted on the logs/ prefix of the exports bucket only)."
  permissions = [
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.delete", // replacing an object needs delete
  ]
}

resource "google_storage_bucket_iam_member" "backup_logs" {
  bucket = google_storage_bucket.world_exports.name
  role   = google_project_iam_custom_role.log_objects.id
  member = "serviceAccount:${google_service_account.backup.email}"

  condition {
    title       = "logs-prefix-only"
    description = "Only objects under logs/."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.world_exports.name}/objects/logs/\")"
  }
}

// ---- World downloads (.zip) --------------------------------------------------

resource "random_id" "world_exports" {
  byte_length = 4
}

// Private bucket for the .zip the VM agent makes on request. Nobody has
// standing access except the page's service account (below); the VM uploads
// and the owner downloads through short-lived signed URLs for one object.
resource "google_storage_bucket" "world_exports" {
  name                        = "mc-world-exports-${random_id.world_exports.hex}"
  location                    = var.gcp_region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  lifecycle_rule {
    condition {
      age = 1 // days. Cloud Storage acts on it within about a day more, so a .zip lives 24-48 h;
      // the page stops giving links for it after 24 h.
      matches_prefix = ["exports/"]
    }
    action {
      type = "Delete"
    }
  }
  lifecycle_rule {
    condition {
      age            = 14 // days: saved session logs (the function keeps only the last 3 anyway)
      matches_prefix = ["logs/"]
    }
    action {
      type = "Delete"
    }
  }
  lifecycle_rule {
    condition {
      age = 1
    }
    action {
      type = "AbortIncompleteMultipartUpload"
    }
  }

  depends_on = [google_project_service.apis]
}

// The signed URLs act as the page's service account, so it needs create (the
// VM's upload) and get (the owner's download, and the "is it there?" check),
// on the exports/ prefix only. No list, no delete, no overwrite.
resource "google_project_iam_custom_role" "export_objects" {
  role_id     = "minecraftWorldExport"
  title       = "Minecraft world export objects"
  description = "Create and read world .zip objects (granted on the exports/ prefix of the exports bucket only)."
  permissions = [
    "storage.objects.create",
    "storage.objects.get",
  ]
}

resource "google_storage_bucket_iam_member" "page_exports" {
  bucket = google_storage_bucket.world_exports.name
  role   = google_project_iam_custom_role.export_objects.id
  member = "serviceAccount:${google_service_account.page.email}"

  condition {
    title       = "exports-prefix-only"
    description = "Only objects under exports/."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.world_exports.name}/objects/exports/\")"
  }
}

// ---- World map tiles -----------------------------------------------------------
// The VM draws the map after a session and uploads it under maptiles/ with a signed POST
// policy the page makes at Start (functions/maps.py). Like the signed URLs above, the
// policy acts as the page's service account, so that account needs create (the upload),
// delete (replacing a redrawn tile: an overwrite needs delete) and get (the page reads
// the tiles back to serve them behind the key), on the maptiles/ prefix only. No list.
// Nothing under maptiles/ expires: the lifecycle rules above name exports/ and logs/.
resource "google_project_iam_custom_role" "map_objects" {
  role_id     = "minecraftWorldMap"
  title       = "Minecraft world map objects"
  description = "Create, replace and read map tiles (granted on the maptiles/ prefix of the exports bucket only)."
  permissions = [
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.delete", // replacing an object needs delete
  ]
}

resource "google_storage_bucket_iam_member" "page_maps" {
  bucket = google_storage_bucket.world_exports.name
  role   = google_project_iam_custom_role.map_objects.id
  member = "serviceAccount:${google_service_account.page.email}"

  condition {
    title       = "maps-prefix-only"
    description = "Only objects under maptiles/."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.world_exports.name}/objects/maptiles/\")"
  }
}

// Signing those URLs: the page signs with its OWN service account through IAM
// (signBlob), so there is no key file. Granted on that one account only.
resource "google_project_iam_custom_role" "sign_self" {
  role_id     = "minecraftSignBlob"
  title       = "Sign as the start page"
  description = "Lets the Minecraft start page sign download links as itself (bound on its own service account only)."
  permissions = ["iam.serviceAccounts.signBlob"]
}

resource "google_service_account_iam_member" "page_sign_self" {
  service_account_id = google_service_account.page.name
  role               = google_project_iam_custom_role.sign_self.id
  member             = "serviceAccount:${google_service_account.page.email}"
}
