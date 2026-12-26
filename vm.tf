locals {
  // Container settings the start page manages per world (see scripts/mc-agent.py).
  managed_env = ["LEVEL", "MODE", "DIFFICULTY", "HARDCORE", "LEVEL_TYPE", "SEED", "WHITELIST", "OPS"]

  // Starting point for the start page's settings: the first world and the
  // allowlist from terraform.tfvars. Used only to make the page's settings
  // record (settings.json in the state bucket, state.tf) the first time, when
  // there is none; after that the record wins and the page pushes its copy into
  // mc-config (which terraform ignores), even onto a replaced VM.
  mc_defaults = jsonencode({
    world      = "world"
    difficulty = var.mc_difficulty
    players    = [for u in var.whitelist : { name = u, op = contains(var.ops, u) }]
  })

  // Environment for the itzg/minecraft-server container.
  // See https://docker-minecraft-server.readthedocs.io/
  mc_env = merge(
    {
      EULA                       = "TRUE"
      TYPE                       = var.mc_type
      VERSION                    = var.mc_version
      MEMORY                     = var.mc_memory
      OVERRIDE_SERVER_PROPERTIES = "true"
      MAX_TICK_TIME              = "-1"
      ALLOW_FLIGHT               = "true"
      ENABLE_COMMAND_BLOCK       = "true"
      MOTD                       = "A Minecraft Server"
    },
    var.mc_type == "FORGE" && var.forge_version != "" ? { FORGE_VERSION = var.forge_version } : {},
    // The start page owns these (world.env, written by mc-agent).
    { for k, v in var.extra_env : k => v if !contains(local.managed_env, k) },
    // Merged last so extra_env cannot weaken them.
    {
      // Auto-off: the container exits after this long with nobody online; the
      // mc-autooff watcher on the VM then powers the VM off (scripts/autooff.sh).
      // The init timer only starts once the server is listening, so a long Forge
      // install does not count against it.
      SERVER_PORT           = "25565" // in-container port; mc_port maps to it, health checks use it
      ENABLE_AUTOSTOP       = "TRUE"
      AUTOSTOP_TIMEOUT_EST  = tostring(var.autostop_idle_minutes * 60)
      AUTOSTOP_TIMEOUT_INIT = tostring(var.autostop_init_minutes * 60)

      // Access control: Mojang-authenticated accounts on the whitelist only.
      ONLINE_MODE       = "TRUE"
      ENABLE_WHITELIST  = "TRUE"
      ENFORCE_WHITELIST = "TRUE"
      // The allowlist and ops come from the start page's settings (WHITELIST
      // and OPS in world.env); these make the server match them at each start.
      EXISTING_WHITELIST_FILE = "SYNCHRONIZE"
      EXISTING_OPS_FILE       = "SYNCHRONIZE"

      // Keep a low profile. The status ping itself stays on: autostop counts
      // players through it, so ENABLE_STATUS=false would stop auto-off working.
      HIDE_ONLINE_PLAYERS = "true"
      ENABLE_QUERY        = "false"
      // RCON stays enabled for `rcon-cli` inside the container (random password
      // each start). Its port is never published by Docker or opened in the firewall.
    },
  )
}

// Dedicated VPC: unlike the project's `default` network it has no pre-made
// default-allow-ssh/rdp/icmp rules, so the two rules below are the ONLY ingress.
// Everything else (including ping) is dropped by the implied deny-all ingress.
resource "google_compute_network" "minecraft" {
  name                    = "minecraft-vpc"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_subnetwork" "minecraft" {
  name          = "minecraft-subnet"
  region        = var.gcp_region
  network       = google_compute_network.minecraft.id
  ip_cidr_range = var.subnet_cidr
}

// Minecraft traffic on var.mc_port only. No RCON, no query port.
resource "google_compute_firewall" "minecraft_firewall" {
  name    = "minecraft-firewall"
  network = google_compute_network.minecraft.id

  allow {
    protocol = "tcp"
    ports    = [tostring(var.mc_port)]
  }

  target_tags   = [local.network_tag]
  source_ranges = ["0.0.0.0/0"]

  depends_on = [google_project_service.apis]
}

// SSH only through Identity-Aware Proxy (`gcloud compute ssh --tunnel-through-iap`).
resource "google_compute_firewall" "minecraft_ssh_iap" {
  name    = "minecraft-ssh-iap"
  network = google_compute_network.minecraft.id

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  target_tags   = [local.network_tag]
  source_ranges = ["35.235.240.0/20"]

  depends_on = [google_project_service.apis]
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
    // The backup function owns these: it records the agent's change marker as
    // a label, and a restore recreates this disk (same name, type and size)
    // from a snapshot. See backup.tf.
    ignore_changes = [labels, snapshot]
  }

  depends_on = [google_project_service.apis]
}

// Optional (off by default): a plain daily snapshot schedule, kept for
// var.snapshot_retention_days. backup.tf replaces it with backups that are only
// taken when the world changed. If you turn this on, re-apply after a restore
// (the restored disk comes back without the schedule attached).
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

  depends_on = [google_project_service.apis]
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
      type  = var.boot_disk_type
    }
  }

  attached_disk {
    source      = google_compute_disk.world.id
    device_name = "world" // appears in the VM as /dev/disk/by-id/google-world
  }

  network_interface {
    subnetwork = google_compute_subnetwork.minecraft.id
    // Ephemeral external IP: it changes on every start; the start page shows
    // the current one. (No reserved address, so nothing bills while stopped.)
    access_config {}
  }

  tags = [local.network_tag]

  // By default there is NO service account here: the VM needs no Google API
  // access at all, so nothing running on it can call a Google API.
  // web_chat = true gives that up in one narrow place (chat.tf): the VM then
  // runs as mc-vm-chat, whose token is scoped to Datastore/Firestore and whose
  // only grant is the chat database. Anything running as root on the VM, and
  // anything that can reach its metadata server, can get that token.
  // Adding or removing this block needs the VM stopped: an apply stops a
  // running server (players are dropped; the shutdown script saves the world)
  // and starts it again, and leaves a stopped one stopped.
  dynamic "service_account" {
    for_each = local.chat ? [google_service_account.vm_chat[0].email] : []
    content {
      email  = service_account.value
      scopes = local.chat_vm_scopes
    }
  }

  // `metadata.startup-script` (unlike `metadata_startup_script`) updates in place:
  // editing the script does not destroy and recreate the VM. Changes apply on next boot.
  // What is in it, and the size checks, are in locals below the resource.
  metadata = local.vm_metadata

  // Initial scheduling only. After creation the start page owns it: before each
  // start it sets Spot (or standard, if var.spot = false) and falls back to
  // standard for that session if Spot capacity is unavailable. Terraform ignores
  // the drift so an apply never stops a running VM just to flip it back.
  scheduling {
    provisioning_model          = var.spot ? "SPOT" : "STANDARD"
    preemptible                 = var.spot
    automatic_restart           = !var.spot
    on_host_maintenance         = var.spot ? "TERMINATE" : "MIGRATE"
    instance_termination_action = var.spot ? "STOP" : null
  }

  lifecycle {
    // mc-config holds the owner's world/player settings, written by the start
    // page: an apply must never reset them.
    // mc-export is the page's request for a world .zip (see backup.tf).
    // mc-roles held the moderators the owner added on the page; they are in the state bucket now (state.tf).
    // mc-map is the upload policy for the map tiles, signed by the page at each start; mc-wake is
    // the page asking the agent to start the server again while the VM is still on (see "World map").
    // mc-waypoints is what the page tells the agent about waypoints (functions/waypoints.py).
    // metadata["mc-roles"] stays listed for now: on a deployment from before the
    // state bucket, the page moves it into roles.json on its first read and then
    // removes the key; an apply must not remove it first.
    ignore_changes = [scheduling, metadata["mc-config"], metadata["mc-export"], metadata["mc-roles"], metadata["mc-map"], metadata["mc-wake"], metadata["mc-stop"], metadata["mc-waypoints"]]

    // GCE refuses a metadata value over 256 KiB, and all values together over 512 KiB, but only
    // at apply, part way through. These stop the plan instead (sizes in locals below).
    precondition {
      condition     = alltrue([for k, n in local.vm_metadata_bytes : n <= local.metadata_value_limit])
      error_message = "A VM metadata value is over GCE's 262,144-byte limit: ${jsonencode({ for k, n in local.vm_metadata_bytes : k => n if n > local.metadata_value_limit })}. Ship it smaller (gzipped, as mc-agent-py), or split it into another key."
    }
    precondition {
      condition     = local.vm_metadata_total <= local.metadata_terraform_budget
      error_message = "The VM metadata Terraform writes comes to ${local.vm_metadata_total} bytes; it may use at most ${local.metadata_terraform_budget} of GCE's 524,288, the rest is kept for the keys the start page writes (mc-config, mc-waypoints, mc-map, ...)."
    }
  }

  depends_on = [google_project_service.apis]
}

locals {
  // The agent and the map renderer are too big to ride inside the startup script (one metadata
  // value holds 256 KiB at most), so each is a metadata value of its own, gzipped and
  // base64-encoded. The startup script fetches them from the metadata server at boot and checks
  // each against the sha256 it carries (so a piece from another apply is refused too). A missing
  // or damaged agent: the server is not started that boot; a missing renderer: no map that boot.
  vm_pieces = {
    mc-agent-py = base64gzip(file("${path.module}/scripts/mc-agent.py"))
    mc-map-py   = base64gzip(file("${path.module}/scripts/mc-map/mc-map.py"))
  }

  vm_metadata = merge({
    enable-oslogin = "TRUE"
    // mc-agent reports progress to the start page here (guest attribute mc/state).
    enable-guest-attributes = "TRUE"
    mc-defaults             = local.mc_defaults
    // The start page keeps the settings record (state.tf) and pushes mc-config before every
    // start: a boot without mc-config waits for it instead of using mc-defaults, and powers off
    // if it doesn't come (mc-agent.py, RECORD_KEY). Covers a VM Terraform replaced and booted.
    mc-settings-record = "required"
    // How many waypoints a player and a world may have (waypoints.tf); read by mc-agent.
    mc-waypoint-limits = local.waypoint_limits
    // The map while the server runs: how often, and the most players online for a pass (read by mc-agent).
    mc-map-live = jsonencode({ v = 1, minutes = var.map_live_minutes, max_players = var.map_live_max_players })
    startup-script = templatefile("${path.module}/scripts/startup.sh.tftpl", {
      mc_image       = var.mc_image
      mc_env         = local.mc_env
      mc_port        = var.mc_port
      autooff_script = file("${path.module}/scripts/autooff.sh")
      // The agent and the map renderer are metadata values of their own (vm_pieces): the script
      // carries what each must unpack to.
      agent_sha256 = filesha256("${path.module}/scripts/mc-agent.py")
      map_sha256   = filesha256("${path.module}/scripts/mc-map/mc-map.py")
      // The recipe for the renderer's container image (scripts/mc-map).
      map_dockerfile   = file("${path.module}/scripts/mc-map/Dockerfile")
      map_requirements = file("${path.module}/scripts/mc-map/requirements.txt")
    })
    shutdown-script = file("${path.module}/scripts/shutdown.sh")
    // mc-chat (only when web_chat = true): which database mc-agent relays the chat to.
  }, local.vm_pieces, local.chat_vm_metadata)

  // Sizes in bytes. length() counts characters, not bytes, and Terraform has no byte count; the
  // base64 of n bytes is 4*ceil(n/3) characters, so 3/4 of that is n rounded up to a multiple of 3.
  vm_metadata_bytes = { for k, v in local.vm_metadata : k => floor(length(base64encode(v)) * 3 / 4) }
  vm_metadata_total = sum(concat([0], [for k, n in local.vm_metadata_bytes : n + length(k)]))
  // GCE: 262,144 bytes per value, 524,288 for all keys and values together. A quarter of the
  // total is left to the keys the start page writes (Terraform ignores those, see lifecycle).
  metadata_value_limit      = 262144
  metadata_terraform_budget = 393216
}
