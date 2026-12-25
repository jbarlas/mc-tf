// The record of the owner's settings (functions/state.py).
//
// settings.json holds what the VM's mc-config metadata key used to be the only copy
// of: the worlds and their settings, the current world, players and operators, and
// the delete queue. The page writes it (conditional on the generation it read) and
// pushes an exact copy into mc-config for the VM agent, so replacing the VM, resetting
// its metadata or restoring the world disk loses no settings: the page restores
// mc-config from here, never from the terraform.tfvars seeds.
// roles.json holds the moderators the owner added on the page; the VM never sees it.
//
// Only the page's service account can read or write these objects. The VM has no
// service account and gets nothing here.

resource "random_id" "state" {
  byte_length = 4
}

resource "google_storage_bucket" "state" {
  // Random suffix: the bucket name doesn't reveal the project ID.
  name                        = "mc-state-${random_id.state.hex}"
  location                    = var.gcp_region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  // Every save keeps the one before it, so a bad change can be rolled back
  // (docs/OPERATIONS.md, "Rolling settings back").
  versioning {
    enabled = true
  }

  // Earlier versions: at most the last 50, and none older than 90 days except
  // the last 5, which are always kept. A version is a few KB.
  lifecycle_rule {
    condition {
      with_state         = "ARCHIVED"
      num_newer_versions = 50
    }
    action {
      type = "Delete"
    }
  }
  lifecycle_rule {
    condition {
      with_state                 = "ARCHIVED"
      num_newer_versions         = 5
      days_since_noncurrent_time = 90
    }
    action {
      type = "Delete"
    }
  }

  // Anything deleted (a version pruned above, or one the page's account deletes: see the
  // role below) can still be restored for 30 days.
  soft_delete_policy {
    retention_duration_seconds = 2592000
  }

  // The settings outlive everything else here, including a `terraform destroy`
  // (take this out by hand first if you really mean to delete them).
  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis]
}

// Read and replace the page's own records: get, create, and delete (replacing an
// object needs delete; with versioning on, the replaced version is kept anyway),
// and list: without it Cloud Storage may answer 403 rather than 404 for an object
// that isn't there, and the page could never tell "no record yet" (make it) from
// "can't read it" (refuse). The bucket holds only these records. No IAM, nothing
// on any other bucket.
// Accepted: delete also lets this account delete an earlier version by its
// generation, so a compromised page could erase the rollback history (it can
// already rewrite the live settings, and is root on the VM through setMetadata).
// Soft delete above keeps anything deleted restorable for 30 days by the owner.
resource "google_project_iam_custom_role" "state_objects" {
  role_id     = "minecraftStateObjects"
  title       = "Minecraft settings record"
  description = "Read and replace the start page's settings objects (granted on the state bucket only)."
  permissions = [
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.delete", // replacing an object needs delete
    "storage.objects.list",   // a missing object is a 404, not a 403
  ]
}

resource "google_storage_bucket_iam_member" "page_state" {
  bucket = google_storage_bucket.state.name
  role   = google_project_iam_custom_role.state_objects.id
  member = "serviceAccount:${google_service_account.page.email}"
}
