// ---- Waypoints on the world map ----------------------------------------------
// Players save places in the game chat (!save <name>); the owner and moderators
// also drop pins on the page. See functions/waypoints.py for the whole design.
//
// Three objects, one writer each (the VM still has no service account):
//   * the game's list: written by mc-agent on the world disk, published as a
//     guest attribute;
//   * maps/<world>/waypoints-game.json: a copy of that, written by the backup
//     function (it already reads guest attributes every minute for the logs),
//     so the map has it while the VM is off;
//   * maps/<world>/waypoints-page.json: the page's pins and removals.
// Each identity is granted its own object name only (IAM conditions below).

variable "waypoints_per_player" {
  description = "How many waypoints one player may save in a world with !save."
  type        = number
  default     = 100

  validation {
    condition     = var.waypoints_per_player >= 1 && var.waypoints_per_player <= 1000 && floor(var.waypoints_per_player) == var.waypoints_per_player
    error_message = "waypoints_per_player must be a whole number from 1 to 1000."
  }
}

variable "waypoints_per_world" {
  description = "How many waypoints one world may hold in all (saved in the game, plus pins dropped on the page)."
  type        = number
  default     = 1000

  validation {
    // 1500 waypoints with the longest names, icons and all, still fit in one guest attribute value (256 KiB).
    condition     = var.waypoints_per_world >= 1 && var.waypoints_per_world <= 1500 && floor(var.waypoints_per_world) == var.waypoints_per_world
    error_message = "waypoints_per_world must be a whole number from 1 to 1500."
  }
}

locals {
  // For mc-agent, in the VM's metadata (vm.tf); the page gets the same two numbers
  // as environment variables (page.tf).
  waypoint_limits = jsonencode({
    per_player = var.waypoints_per_player
    per_world  = var.waypoints_per_world
  })
  waypoint_objects = "projects/_/buckets/${google_storage_bucket.world_exports.name}/objects/maps/"
}

resource "google_project_iam_custom_role" "waypoint_objects" {
  role_id     = "minecraftWaypoints"
  title       = "Minecraft map waypoints"
  description = "Write, read and replace one waypoint object per world (granted per object name under maps/ in the exports bucket)."
  permissions = [
    "storage.objects.create",
    "storage.objects.get",
    "storage.objects.delete", // replacing an object needs delete
  ]
}

resource "google_project_iam_custom_role" "waypoint_objects_read" {
  role_id     = "minecraftWaypointsRead"
  title       = "Minecraft map waypoints (read)"
  description = "Read the saved copy of the game's waypoints (granted on that object name under maps/ in the exports bucket)."
  permissions = ["storage.objects.get"]
}

// The page: its own file, nothing else under maps/.
resource "google_storage_bucket_iam_member" "page_waypoints" {
  bucket = google_storage_bucket.world_exports.name
  role   = google_project_iam_custom_role.waypoint_objects.id
  member = "serviceAccount:${google_service_account.page.email}"

  condition {
    title       = "waypoints-page-file-only"
    description = "Only maps/<world>/waypoints-page.json."
    expression  = "resource.name.startsWith(\"${local.waypoint_objects}\") && resource.name.endsWith(\"/waypoints-page.json\")"
  }
}

// The page reads the copy of the game's list, and can't change it.
resource "google_storage_bucket_iam_member" "page_waypoints_game" {
  bucket = google_storage_bucket.world_exports.name
  role   = google_project_iam_custom_role.waypoint_objects_read.id
  member = "serviceAccount:${google_service_account.page.email}"

  condition {
    title       = "waypoints-game-copy-read"
    description = "Only maps/<world>/waypoints-game.json."
    expression  = "resource.name.startsWith(\"${local.waypoint_objects}\") && resource.name.endsWith(\"/waypoints-game.json\")"
  }
}

// The backup function writes that copy.
resource "google_storage_bucket_iam_member" "backup_waypoints_game" {
  bucket = google_storage_bucket.world_exports.name
  role   = google_project_iam_custom_role.waypoint_objects.id
  member = "serviceAccount:${google_service_account.backup.email}"

  condition {
    title       = "waypoints-game-copy-only"
    description = "Only maps/<world>/waypoints-game.json."
    expression  = "resource.name.startsWith(\"${local.waypoint_objects}\") && resource.name.endsWith(\"/waypoints-game.json\")"
  }
}
