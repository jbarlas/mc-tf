// Web map (BlueMap). After a session the VM renders the map with the BlueMap
// CLI and uploads it here; the start page serves it to anyone with the friend
// or owner key, so the map works while the VM is off. See README > Web map.

locals {
  // Requests the page's one instance handles at once (see page.tf).
  page_concurrency = var.map_enabled ? 24 : 8

  // Read by scripts/mc-agent.py (metadata key mc-map), which validates it again.
  mc_map = jsonencode({
    enabled    = var.map_enabled
    bucket     = var.map_enabled ? google_storage_bucket.map[0].name : ""
    minutes    = var.map_render_minutes
    version    = var.bluemap_version
    sha256     = var.bluemap_cli_sha256
    max_gb     = var.map_max_gb
    image      = var.map_java_image
    mc_version = var.mc_version
  })
}

resource "random_id" "map" {
  byte_length = 4
}

// Private: no public access, ever. Only the two identities below can touch it.
// The tiles can always be rendered again from the world, so `terraform destroy`
// may delete them (force_destroy).
resource "google_storage_bucket" "map" {
  count                       = var.map_enabled ? 1 : 0
  name                        = "mc-map-${random_id.map.hex}"
  location                    = var.gcp_region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  depends_on = [google_project_service.apis]
}

// The VM's identity: it can do one thing, keep the map bucket's objects in
// step with what it rendered. Before the map the VM had no service account at
// all; with the map off it still has none.
resource "google_service_account" "vm" {
  count        = var.map_enabled ? 1 : 0
  account_id   = "minecraft-vm"
  display_name = "Minecraft VM (uploads the web map)"
  depends_on   = [google_project_service.apis]
}

// Not conditional on map_enabled: a deleted custom role keeps its id reserved
// for a week, so turning the map off and on again would otherwise fail. An
// unbound role grants nothing.
resource "google_project_iam_custom_role" "map_write" {
  role_id     = "minecraftMapWrite"
  title       = "Minecraft map upload"
  description = "List, write and delete objects (bound on the map bucket only)."
  permissions = [
    "storage.objects.create",
    "storage.objects.delete",
    "storage.objects.get",
    "storage.objects.list",
  ]
}

resource "google_storage_bucket_iam_member" "map_vm" {
  count  = var.map_enabled ? 1 : 0
  bucket = google_storage_bucket.map[0].name
  role   = google_project_iam_custom_role.map_write.id
  member = "serviceAccount:${google_service_account.vm[0].email}"
}

// Compute Engine lets an identity change a VM that runs as a service account
// only if it may act as that account. Three identities change this VM, each
// with its own narrow instance-level role, and each gets "act as" on the VM's
// account and on nothing else (the grant is on this one service account, not
// the project):
//   page    sets metadata (mc-config), starts and reschedules the VM. Needed
//           for certain: without it, saving settings answers 403.
//   backup  stops the VM and swaps its world disk during a restore.
//   budget  stops the VM and labels it (the kill switch).
// For the last two, Google's documentation doesn't say clearly whether those
// particular calls check it. A restore that fails between detaching and
// attaching the disk, or a kill switch that can't stop the VM, would be far
// worse than a grant that turns out not to be needed, so they get it too.
// Trim them after a live check if you like (README > Turning on the web map).
//
// What it adds: nothing usable. "Act as" matters only together with a
// permission that makes something run as the account. The page already has
// that (setMetadata covers startup-script, so it is root-equivalent on the VM;
// see page.tf), and root on the VM can use this account anyway; the other two
// have no such permission. And the account itself can only write map tiles.
//
// The alternative, no VM account and the page handing out signed upload URLs
// (as the world .zip does for its one file), would put write access to the map
// bucket on the internet-facing function, for tens of thousands of objects, at
// a moment (the VM shutting down) when nobody may have the page open.
resource "google_service_account_iam_member" "acts_as_vm" {
  for_each = var.map_enabled ? {
    page   = google_service_account.page.email
    backup = google_service_account.backup.email
    budget = google_service_account.budget.email
  } : {}
  service_account_id = google_service_account.vm[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${each.value}"
}

// The start page only reads it.
resource "google_storage_bucket_iam_member" "map_page" {
  count  = var.map_enabled ? 1 : 0
  bucket = google_storage_bucket.map[0].name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.page.email}"
}
