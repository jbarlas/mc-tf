variable "gcp_project" {
  description = "The GCP project ID"
  type        = string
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
  description = "Use a Spot VM (much cheaper, but GCP may stop it at any time)."
  type        = bool
  default     = false
}

variable "boot_disk_gb" {
  description = "Boot disk size (OS + Docker images only; the world is on its own disk)."
  type        = number
  default     = 20
}

variable "world_disk_gb" {
  description = "Size of the persistent world disk. Can be grown later, never shrunk."
  type        = number
  default     = 20
}

variable "enable_snapshots" {
  description = "Take daily snapshots of the world disk."
  type        = bool
  default     = true
}

variable "snapshot_retention_days" {
  description = "How many days of daily world snapshots to keep."
  type        = number
  default     = 7
}

variable "mc_image" {
  description = "Container image. Match the Java tag to mc_version: java17 for 1.17-1.20.4, java21 for 1.20.5+."
  type        = string
  default     = "itzg/minecraft-server:java17"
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
  description = "Minecraft usernames allowed to join. Empty list = anyone can join."
  type        = list(string)
  default     = []
}

variable "extra_env" {
  description = "Extra environment variables for the server container (see the itzg docs)."
  type        = map(string)
  default     = {}
}
