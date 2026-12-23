terraform {
  required_version = ">= 1.5"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.10"
    }
  }
}

provider "google" {
  project = var.gcp_project
  region  = var.gcp_region
  zone    = var.gcp_zone
}

locals {
  network_tag = "minecraft-server"

  // Environment for the itzg/minecraft-server container.
  // See https://docker-minecraft-server.readthedocs.io/
  mc_env = merge(
    {
      EULA                       = "TRUE"
      TYPE                       = var.mc_type
      VERSION                    = var.mc_version
      MEMORY                     = var.mc_memory
      DIFFICULTY                 = var.mc_difficulty
      OVERRIDE_SERVER_PROPERTIES = "true"
      MAX_TICK_TIME              = "-1"
      ALLOW_FLIGHT               = "true"
      ENABLE_COMMAND_BLOCK       = "true"
    },
    var.mc_type == "FORGE" && var.forge_version != "" ? { FORGE_VERSION = var.forge_version } : {},
    length(var.whitelist) > 0 ? {
      ENABLE_WHITELIST  = "true"
      ENFORCE_WHITELIST = "true"
      WHITELIST         = join(",", var.whitelist)
    } : {},
    var.extra_env,
  )
}

// Static external IP so the server address never changes between stop/start.
resource "google_compute_address" "minecraft_server_ip" {
  name   = "minecraft-ip"
  region = var.gcp_region
}

// Minecraft traffic on 25565 from anywhere (use var.whitelist to restrict players).
resource "google_compute_firewall" "minecraft_firewall" {
  name    = "minecraft-firewall"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["25565"]
  }

  target_tags   = [local.network_tag]
  source_ranges = ["0.0.0.0/0"]
}

// SSH only through Identity-Aware Proxy (`gcloud compute ssh --tunnel-through-iap`).
resource "google_compute_firewall" "minecraft_ssh_iap" {
  name    = "minecraft-ssh-iap"
  network = "default"

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  target_tags   = [local.network_tag]
  source_ranges = ["35.235.240.0/20"]
}

// The world lives on its own persistent disk, NOT the boot disk, so it survives
// VM replacement, `terraform destroy -target` of the VM, and stop/start.
resource "google_compute_disk" "world" {
  name = "minecraft-world"
  type = "pd-balanced"
  size = var.world_disk_gb
  zone = var.gcp_zone

  lifecycle {
    // Deleting this disk deletes the world. Remove this line deliberately if you
    // really want `terraform destroy` to take it (snapshot first).
    prevent_destroy = true
  }
}

// Daily snapshots of the world disk, kept for var.snapshot_retention_days.
resource "google_compute_resource_policy" "world_snapshots" {
  count  = var.enable_snapshots ? 1 : 0
  name   = "minecraft-world-daily"
  region = var.gcp_region

  snapshot_schedule_policy {
    schedule {
      daily_schedule {
        days_in_cycle = 1
        start_time    = "10:00" // UTC
      }
    }
    retention_policy {
      max_retention_days    = var.snapshot_retention_days
      on_source_disk_delete = "KEEP_AUTO_SNAPSHOTS"
    }
  }
}

resource "google_compute_disk_resource_policy_attachment" "world_snapshots" {
  count = var.enable_snapshots ? 1 : 0
  name  = google_compute_resource_policy.world_snapshots[0].name
  disk  = google_compute_disk.world.name
  zone  = var.gcp_zone
}

resource "google_compute_instance" "minecraft_server_instance" {
  name         = "minecraft-server-instance"
  machine_type = var.machine_type
  zone         = var.gcp_zone

  // Lets terraform change machine_type by stopping the VM instead of failing.
  allow_stopping_for_update = true

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = var.boot_disk_gb
      type  = "pd-balanced"
    }
  }

  attached_disk {
    source      = google_compute_disk.world.id
    device_name = "world" // appears in the VM as /dev/disk/by-id/google-world
  }

  network_interface {
    network = "default"
    access_config {
      nat_ip = google_compute_address.minecraft_server_ip.address
    }
  }

  tags = [local.network_tag]

  // `metadata.startup-script` (unlike `metadata_startup_script`) updates in place:
  // editing the script does not destroy and recreate the VM. Changes apply on next boot.
  metadata = {
    enable-oslogin = "TRUE"
    startup-script = templatefile("${path.module}/scripts/startup.sh.tftpl", {
      mc_image = var.mc_image
      mc_env   = local.mc_env
    })
    shutdown-script = file("${path.module}/scripts/shutdown.sh")
  }

  scheduling {
    provisioning_model          = var.spot ? "SPOT" : "STANDARD"
    preemptible                 = var.spot
    automatic_restart           = !var.spot
    on_host_maintenance         = var.spot ? "TERMINATE" : "MIGRATE"
    instance_termination_action = var.spot ? "STOP" : null
  }
}
