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

variable "show_positions_to_friends" {
  description = "World map: show friends (start link) WHERE the online players are. This only fills in the setting until the owner sets it on the page (Server settings > Map > Show player positions to friends); from then on the page's setting is the one used and this value is ignored. Off (the default): only the owner and moderators see player markers. Needs show_online_names_to_friends too; with that off neither does anything."
  type        = bool
  default     = false
}

variable "map_live_minutes" {
  description = "World map: how often, in minutes, the map is brought up to date while the server is running (only the parts that changed; see docs/ARCHITECTURE.md, World map). 0 = only when the server stops. 2 to 60 otherwise."
  type        = number
  default     = 5
  validation {
    condition     = var.map_live_minutes == 0 || (var.map_live_minutes >= 2 && var.map_live_minutes <= 60 && floor(var.map_live_minutes) == var.map_live_minutes)
    error_message = "map_live_minutes must be 0 (off) or a whole number from 2 to 60."
  }
}

variable "map_live_max_players" {
  description = "World map: no update while the server runs with more players online than this (the server is left every bit of the machine then). The map catches up when fewer are on, and when the server stops."
  type        = number
  default     = 8
  validation {
    condition     = var.map_live_max_players >= 1 && var.map_live_max_players <= 100 && floor(var.map_live_max_players) == var.map_live_max_players
    error_message = "map_live_max_players must be a whole number from 1 to 100."
  }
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
  description = "Minimum minutes between starts by friends (a signed-in owner or moderator is exempt)."
  type        = number
  default     = 5
}

variable "max_starts_per_hour" {
  description = "Maximum starts per hour by friends (a signed-in owner or moderator is exempt)."
  type        = number
  default     = 4
}

variable "start_token" {
  description = "Optional: your own secret for the start link (the one link everybody uses). Empty = generated by Terraform."
  type        = string
  default     = ""
  sensitive   = true

  validation {
    condition     = length(var.start_token) == 0 || length(var.start_token) >= 24
    error_message = "Use at least 24 random characters (or leave empty to generate one)."
  }
}

variable "owner_emails" {
  description = "Google account e-mail(s) allowed to use Server settings. Whoever signs in on the start link with one of these is the owner, so protect these accounts with 2-Step Verification (README \"Owner sign-in\"). Keep in terraform.tfvars; never commit it."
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
  description = "Google account e-mail(s) of moderators. With the normal start link plus a Google sign-in they can add and remove ordinary players (operators are owner-only), switch, create and rename worlds, start and stop, take a backup, download the current world, and read logs and activity; they can't delete worlds, restore a backup, touch the budget or see roles. This list is a starting point: the owner can add and remove more moderators on the page (Server settings, Roles) with no apply, but one listed here is removed only here. Needs owner_emails and google_oauth_client_id. Keep in terraform.tfvars; never commit it."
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
  description = "OAuth 2.0 Web client ID for Google sign-in on the start page (ends in .apps.googleusercontent.com). Created once in the console, with <page address>/signin as an authorized redirect URI: README \"Owner sign-in\". Not a secret, but keep it in terraform.tfvars."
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

variable "hosting_site_id" {
  description = "Optional: serve the start page at https://<this>.web.app through Firebase Hosting (README \"A shorter address\"). null = off. The project must already have Firebase added (console, once), the name must be free across all of Firebase and can't be the project ID (that is the default site), and Google sign-in needs the new address added to the OAuth client."
  type        = string
  default     = null

  validation {
    condition     = var.hosting_site_id == null || can(regex("^[a-z0-9][a-z0-9-]{4,28}[a-z0-9]$", var.hosting_site_id))
    error_message = "hosting_site_id is 6 to 30 lowercase letters, digits and hyphens (it becomes <id>.web.app), or null."
  }
}

variable "web_chat" {
  description = "Show the game chat on the start page, and let the signed-in owner and moderators send into the game (docs/WEB-CHAT.md). Off by default. On: a small Firestore database, a browser API key and a service account for the VM that can use that one database and nothing else. Turn Identity Platform on in the console first (once; it can't be undone). The apply stops and starts a running VM to attach the service account."
  type        = bool
  default     = false
}

variable "chat_database_id" {
  description = "Name of the Firestore database that holds the current session's chat (only used when web_chat = true). Changing it makes a new, empty database."
  type        = string
  default     = "mc-chat"

  validation {
    // "(default)" never matches: the project's default database is left alone.
    condition     = can(regex("^[a-z][a-z0-9-]{2,61}[a-z0-9]$", var.chat_database_id))
    error_message = "chat_database_id is 4 to 63 lowercase letters, digits and hyphens, starting with a letter and not ending in a hyphen. It can't be \"(default)\"."
  }
}

variable "chat_location" {
  description = "Firestore location for the chat database, e.g. \"us-west1\" or \"nam5\" (https://cloud.google.com/firestore/docs/locations). null = gcp_region. Set it only if Firestore has no location named like your region. It can't be changed afterwards without making a new database."
  type        = string
  default     = null
}
