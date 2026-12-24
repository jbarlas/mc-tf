variable "gcp_project" {
  description = "ID of the dedicated personal GCP project for this server."
  type        = string
}

variable "expected_project_number" {
  description = "Numeric project number of gcp_project (`gcloud projects describe ID --format='value(projectNumber)'`). Terraform refuses to run if the credentials resolve a different project."
  type        = string

  validation {
    condition     = can(regex("^[0-9]+$", var.expected_project_number))
    error_message = "expected_project_number is the numeric project number, not the ID."
  }
}

variable "google_access_token" {
  description = "OAuth access token from the `personal` gcloud configuration. Set by scripts/tf.sh (TF_VAR_google_access_token); never put it in a file."
  type        = string
  sensitive   = true
  nullable    = false

  validation {
    condition     = length(var.google_access_token) > 0
    error_message = "Run Terraform through ./scripts/tf.sh so it uses the `personal` gcloud configuration."
  }
}

variable "billing_account" {
  description = "Billing account ID the budget is attached to (XXXXXX-XXXXXX-XXXXXX). Keep it in terraform.tfvars."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6}-[0-9A-Fa-f]{6}$", var.billing_account))
    error_message = "billing_account looks like 012345-6789AB-CDEF01."
  }
}

variable "gcloud_configuration" {
  description = "gcloud configuration name used in the helper command outputs."
  type        = string
  default     = "personal"
}

variable "gcp_region" {
  description = "The GCP region"
  type        = string
  default     = "us-west1"
}

variable "gcp_zone" {
  description = "The GCP zone (must be in gcp_region)"
  type        = string
  default     = "us-west1-a"
}

variable "machine_type" {
  description = "VM size. e2-standard-2 (8 GB) is comfortable for Forge; e2-medium (4 GB) is tight."
  type        = string
  default     = "e2-standard-2"
}

variable "spot" {
  description = "Run as a Spot VM (about 60-70% cheaper; GCP may stop it). The start page falls back to standard for a session when Spot capacity is unavailable."
  type        = bool
  default     = true
}

variable "boot_disk_gb" {
  description = "Boot disk size (OS + Docker images only; the world is on its own disk)."
  type        = number
  default     = 10
}

variable "boot_disk_type" {
  description = "Boot disk type. pd-standard is cheapest; it only holds the OS and Docker images."
  type        = string
  default     = "pd-standard"
}

variable "world_disk_gb" {
  description = "Size of the persistent world disk. Can be grown later, never shrunk."
  type        = number
  default     = 20
}

variable "enable_snapshots" {
  description = "Also keep the old fixed daily snapshot schedule (taken whether or not the world changed). Off by default: backup.tf's change-only backups replace it."
  type        = bool
  default     = false
}

variable "snapshot_retention_days" {
  description = "With enable_snapshots: how many days of the fixed daily snapshots to keep."
  type        = number
  default     = 3
}

variable "mc_image" {
  description = "Container image, pinned to an exact release and digest (mc-monitor ships inside it). Match the Java tag to mc_version: java17 for 1.17-1.20.4, java21 for 1.20.5+. To upgrade, pick a dated tag from Docker Hub and its digest."
  type        = string
  default     = "itzg/minecraft-server:2026.12.1-java17@sha256:62c1dec57d1f530ba0974ca60ee621e9e6a56137fe8aef02deee7399ccfd12e1"
}

variable "mc_type" {
  description = "Server type for itzg/minecraft-server (VANILLA, FORGE, FABRIC, PAPER, ...)."
  type        = string
  default     = "FORGE"
}

variable "mc_version" {
  description = "Minecraft version. Pin it so image updates never silently upgrade the world."
  type        = string
  default     = "1.20.1"
}

variable "forge_version" {
  description = "Forge version for mc_version; empty means the recommended build for that version."
  type        = string
  default     = ""
}

variable "mc_memory" {
  description = "JVM heap. Keep it at about 70-75% of the VM's RAM (e.g. 6G on e2-standard-2)."
  type        = string
  default     = "6G"
}

variable "mc_difficulty" {
  description = "peaceful, easy, normal or hard."
  type        = string
  default     = "hard"
}

variable "whitelist" {
  description = "Minecraft usernames allowed to join at first (enforced). After the first apply the owner manages the list on the start page; this seeds it. Keep real names in terraform.tfvars only."
  type        = list(string)

  validation {
    condition     = length(var.whitelist) > 0
    error_message = "Set at least one username: the server always enforces its whitelist."
  }

  validation {
    condition     = alltrue([for u in var.whitelist : can(regex("^[A-Za-z0-9_]{3,16}$", u))])
    error_message = "Minecraft usernames are 3-16 characters of letters, digits and underscores."
  }
}

variable "ops" {
  description = "Usernames from whitelist to make operators at first. After the first apply the owner manages players (and ops) on the start page; changing this later does not override that."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for u in var.ops : contains(var.whitelist, u)])
    error_message = "Every operator must also be in whitelist."
  }
}

variable "friends_can_switch_worlds" {
  description = "Let friends (start link) switch between existing worlds. Creating and deleting worlds stays owner-only."
  type        = bool
  default     = false
}

variable "show_online_names_to_friends" {
  description = "Show friends (start link) the heads and names of who is online now. Off: friends see only the count. Someone who keeps the page open could note when each name comes and goes."
  type        = bool
  default     = true
}

variable "duckdns_domains" {
  description = "Optional fixed server name(s): subdomains you claimed at duckdns.org, without .duckdns.org, e.g. [\"myserver\", \"my-server\"]. All are pointed at the VM in one update; the first is the name shown on the page. Empty = off. The token goes in Secret Manager by hand (README, Fixed server name)."
  type        = list(string)
  default     = []

  validation {
    condition     = length(var.duckdns_domains) <= 5 && alltrue([for d in var.duckdns_domains : can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", d))])
    error_message = "Use up to 5 DuckDNS subdomains (lowercase letters, digits, dashes), each without .duckdns.org."
  }
}

variable "subnet_cidr" {
  description = "IP range of the dedicated minecraft-subnet."
  type        = string
  default     = "10.10.0.0/24"
}

variable "mc_port" {
  description = "Public game port. 25565 is the default; a random high port dodges most internet-wide scanners."
  type        = number
  default     = 25565

  validation {
    condition     = var.mc_port >= 1024 && var.mc_port <= 65535 && var.mc_port != 25575
    error_message = "Use a port in 1024-65535 other than 25575 (RCON)."
  }
}

variable "autostop_idle_minutes" {
  description = "Stop the server (and power the VM off) after this many minutes with nobody online."
  type        = number
  default     = 15
}

variable "autostop_init_minutes" {
  description = "After a start, how long to wait for the first player before stopping. Counted from when the server is listening, so Forge installs don't eat into it."
  type        = number
  default     = 30
}

variable "start_cooldown_minutes" {
  description = "Minimum minutes between starts from the friend link."
  type        = number
  default     = 5
}

variable "max_starts_per_hour" {
  description = "Maximum starts per hour from the friend link (the owner link is exempt)."
  type        = number
  default     = 4
}

variable "map_enabled" {
  description = "Web map: after a session the VM renders the world with the BlueMap CLI and uploads it to a private bucket; the start page shows it behind the friend/owner key. Turning this on gives the VM a service account that can only write that bucket, and means you accept that BlueMap downloads the Minecraft client jar from Mojang (their EULA) to draw blocks. See README > Web map."
  type        = bool
  default     = true
}

variable "map_render_minutes" {
  description = "Time box for the map update after the server stops. The VM powers off this many minutes later at the latest (plus about a minute of clean-up), finished or not; an unfinished render carries on after the next session."
  type        = number
  default     = 10

  validation {
    condition     = var.map_render_minutes >= 3 && var.map_render_minutes <= 60 && floor(var.map_render_minutes) == var.map_render_minutes
    error_message = "Use a whole number of minutes from 3 to 60."
  }
}

variable "bluemap_version" {
  description = "BlueMap CLI release the VM downloads from github.com/BlueMap-Minecraft/BlueMap (5.31 needs Java 25, see map_java_image, and supports Minecraft 1.13.2-26.4.1). Keep it equal to the vendored web app (functions/map/VERSION); see scripts/vendor-bluemap.py to upgrade."
  type        = string
  default     = "5.31"

  validation {
    condition     = can(regex("^[0-9]{1,3}(\\.[0-9]{1,3}){1,2}$", var.bluemap_version))
    error_message = "bluemap_version looks like 5.31."
  }
}

variable "bluemap_cli_sha256" {
  description = "SHA-256 of bluemap-<bluemap_version>-cli.jar. The VM refuses a download that doesn't match."
  type        = string
  default     = "e9aae0fbd58ab739e1e4e1f3f80fd26034d49ea5e807eddf5626cbe14651fa67"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.bluemap_cli_sha256))
    error_message = "bluemap_cli_sha256 is 64 lowercase hex characters."
  }
}

variable "map_java_image" {
  description = "Java runtime image that runs the BlueMap CLI, pinned by digest. It is separate from mc_image on purpose: BlueMap 5.31 needs Java 25 whatever Java your Minecraft version uses. The VM pulls it once (about 100 MB)."
  type        = string
  // eclipse-temurin 25.0.5.1_2-jre (Ubuntu 26.04), multi-arch index, 2026-12-02.
  default = "eclipse-temurin:25-jre@sha256:daac5882d913911e9e6a8636545b89fa774963a97a2f18f57825d288246ff15a"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9._/-]{0,127}(:[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?@sha256:[0-9a-f]{64}$", var.map_java_image))
    error_message = "map_java_image must be pinned by digest: name[:tag]@sha256:<64 hex>."
  }
}

variable "map_max_gb" {
  description = "Most space the map may take on the world disk (tiles plus BlueMap's working files). The render is stopped when it gets there, and always before the disk has less than 2 GB free, so the map can never fill the disk the worlds are on."
  type        = number
  default     = 5

  validation {
    condition     = var.map_max_gb >= 1 && var.map_max_gb <= 500 && floor(var.map_max_gb) == var.map_max_gb
    error_message = "Use a whole number of GB from 1 to 500."
  }
}

variable "start_token" {
  description = "Optional: your own secret for the start link. Empty = generated by Terraform."
  type        = string
  default     = ""
  sensitive   = true

  validation {
    condition     = length(var.start_token) == 0 || length(var.start_token) >= 24
    error_message = "Use at least 24 random characters (or leave empty to generate one)."
  }
}

variable "owner_token" {
  description = "Optional: your own secret for the owner link. Empty = generated by Terraform."
  type        = string
  default     = ""
  sensitive   = true

  validation {
    condition     = length(var.owner_token) == 0 || length(var.owner_token) >= 24
    error_message = "Use at least 24 random characters (or leave empty to generate one)."
  }
}

variable "owner_emails" {
  description = "Google account e-mail(s) allowed to use Owner tools. The owner link works as owner only after signing in with one of these (README \"Owner sign-in\"). Keep in terraform.tfvars; never commit it."
  type        = list(string)
  default     = []
  sensitive   = true

  validation {
    condition = length(var.owner_emails) <= 5 && alltrue([
      for e in var.owner_emails : can(regex("^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\\.[A-Za-z]{2,24}$", e))
    ])
    error_message = "Give at most 5 plain e-mail addresses, e.g. [\"you@gmail.com\"]."
  }
}

variable "moderator_emails" {
  description = "Google account e-mail(s) of moderators. With the normal start link plus a Google sign-in they can manage players and operators, switch worlds, start and stop, and read logs and activity; they can't delete or create worlds, touch the budget or see roles. Needs owner_emails and google_oauth_client_id. Keep in terraform.tfvars; never commit it."
  type        = list(string)
  default     = []
  sensitive   = true

  validation {
    condition = length(var.moderator_emails) <= 20 && alltrue([
      for e in var.moderator_emails : can(regex("^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\\.[A-Za-z]{2,24}$", e))
    ])
    error_message = "Give at most 20 plain e-mail addresses, e.g. [\"friend@gmail.com\"]."
  }
}

variable "owner_minecraft_name" {
  description = "Your own Minecraft username. Moderators can't remove it from the allowlist (operators are owner-only anyway). Optional; keep in terraform.tfvars."
  type        = string
  default     = ""

  validation {
    condition     = var.owner_minecraft_name == "" || can(regex("^[A-Za-z0-9_]{3,16}$", var.owner_minecraft_name))
    error_message = "A Minecraft username: 3-16 letters, digits or _."
  }
}

variable "google_oauth_client_id" {
  description = "OAuth 2.0 Web client ID for Google sign-in on the start page (ends in .apps.googleusercontent.com). Created once in the console: README \"Owner sign-in\". Not a secret, but keep it in terraform.tfvars."
  type        = string
  default     = ""

  validation {
    condition     = var.google_oauth_client_id == "" || can(regex("^[0-9]{6,30}-[a-z0-9]{16,64}\\.apps\\.googleusercontent\\.com$", var.google_oauth_client_id))
    error_message = "Paste the whole client ID, like 123456789012-abc...xyz.apps.googleusercontent.com (not the client secret)."
  }
}

variable "budget_amount" {
  description = "Monthly budget (whole units of budget_currency). Alerts at 50% and 90%; at 100% the VM is force-stopped."
  type        = number
  default     = 15
}

variable "budget_currency" {
  description = "Currency of the billing account."
  type        = string
  default     = "USD"
}

variable "budget_alert_emails" {
  description = "Extra e-mail addresses for budget alerts (billing account admins always get them). Keep in terraform.tfvars."
  type        = list(string)
  default     = []
}

variable "extra_env" {
  description = "Extra environment variables for the server container (see the itzg docs). The keys the start page manages (LEVEL, MODE, DIFFICULTY, HARDCORE, LEVEL_TYPE, SEED, WHITELIST, OPS) are ignored here."
  type        = map(string)
  default     = {}
}

variable "backup_check_schedule" {
  description = "How often Cloud Scheduler has the backup function look (cron, UTC). A look is not a backup: it reads the VM's change marker, takes a backup only if one is due, and prunes old ones."
  type        = string
  default     = "*/5 * * * *"
}

variable "backup_interval_minutes" {
  description = "While the server runs, back the world up at most this often, and only if it changed."
  type        = number
  default     = 60

  validation {
    condition     = var.backup_interval_minutes >= 10
    error_message = "Use at least 10 minutes."
  }
}

variable "backup_keep_hours" {
  description = "Keep every backup for this many hours."
  type        = number
  default     = 48
}

variable "backup_keep_days" {
  description = "Keep the last backup of each day for this many days."
  type        = number
  default     = 14
}

variable "backup_keep_weeks" {
  description = "Keep the last backup of each week for this many weeks. (The two newest backups are always kept, whatever their age.)"
  type        = number
  default     = 8
}

variable "export_max_gb" {
  description = "Largest world .zip the owner can download from the page."
  type        = number
  default     = 20

  validation {
    condition     = var.export_max_gb >= 1 && var.export_max_gb <= 500 && floor(var.export_max_gb) == var.export_max_gb
    error_message = "Use a whole number of GB between 1 and 500."
  }
}
