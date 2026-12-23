# Minecraft Terraform

One-command Minecraft (Forge by default) server on **Google Cloud**, provisioned with Terraform.
It started as a winter-2023 project to learn Terraform; this version keeps the world on its own
persistent disk so it survives VM rebuilds, stop/start and image updates.

```
players ──TCP 25565──▶ static IP ──▶ firewall ──▶ GCE VM (Debian 12)
                                                   └─ Docker: itzg/minecraft-server
                                                        └─ /data ──▶ /mnt/world ──▶ PD "minecraft-world" (daily snapshots)
```

## What it creates

| Resource | Purpose |
|---|---|
| `google_compute_address.minecraft_server_ip` | Static IP, so the server address never changes |
| `google_compute_firewall.minecraft_firewall` | TCP 25565 open to players |
| `google_compute_firewall.minecraft_ssh_iap` | SSH only through Identity-Aware Proxy |
| `google_compute_disk.world` | **The world.** 20 GB pd-balanced, `prevent_destroy` |
| `google_compute_resource_policy.world_snapshots` | Daily snapshots, 7 kept (toggle with `enable_snapshots`) |
| `google_compute_instance.minecraft_server_instance` | e2-standard-2 VM; startup script mounts the disk, installs Docker, runs the server |

The startup script (`scripts/startup.sh.tftpl`) runs on **every boot** and is idempotent:

1. It mounts the world disk, formatting it only if it's blank.
2. It installs Docker on first boot.
3. It regenerates `compose.yml` from your Terraform variables.
4. It runs `docker compose up -d`.

A shutdown script stops the server cleanly so the world is saved before the VM powers off.

## Prerequisites

- [Terraform](https://developer.hashicorp.com/terraform/install) ≥ 1.5 and the [gcloud CLI](https://cloud.google.com/sdk/docs/install)
- A GCP project with billing enabled

## Quick start

```bash
gcloud auth login
gcloud auth application-default login        # credentials Terraform uses
gcloud config set project YOUR_PROJECT_ID
gcloud services enable compute.googleapis.com iap.googleapis.com

cp terraform.tfvars.example terraform.tfvars  # set gcp_project (and optionally whitelist, version...)
terraform init
terraform plan                                # review what will be created
terraform apply
terraform output server_address              # → Minecraft: Multiplayer › Add Server
```

The first boot takes about 3–6 minutes (Docker install, Forge install, world generation). Watch it:

```bash
$(terraform output -raw logs_cmd)
# or, without SSH:
gcloud compute instances get-serial-port-output minecraft-server-instance --zone us-west1-a
```

## Day-to-day

| Task | Command |
|---|---|
| **Stop** (stops compute billing; disk + IP still bill) | `$(terraform output -raw stop_cmd)` |
| **Start** | `$(terraform output -raw start_cmd)` |
| Shell on the VM | `$(terraform output -raw ssh_cmd)` |
| Server console (`/op`, `/say`, …) | on the VM: `sudo docker exec -it mc rcon-cli` |
| Add a mod | `gcloud compute scp --tunnel-through-iap mod.jar minecraft-server-instance:/tmp --zone us-west1-a`, then on the VM: `sudo mv /tmp/*.jar /mnt/world/mods/ && sudo docker restart mc` |
| Change settings (version, memory, whitelist) | edit `terraform.tfvars` → `terraform apply` → stop + start the VM (the startup script reruns) |
| Snapshot now | `gcloud compute disks snapshot minecraft-world --zone us-west1-a` |
| Remove the VM, keep the world | `terraform destroy -target=google_compute_instance.minecraft_server_instance` |
| Delete everything | snapshot first, remove `prevent_destroy` from `google_compute_disk.world`, then `terraform destroy` |

## Cost (rough, us-west1 list prices; check the [pricing calculator](https://cloud.google.com/products/calculator))

| | Always on | Stopped all month | ~40 h of play / month |
|---|---|---|---|
| e2-standard-2 VM (default) | ~$49 | $0 | ~$2.70 |
| e2-standard-2 Spot (`spot = true`) | ~$15–20 | $0 | ~$1 |
| 20 GB boot + 20 GB world disk (pd-balanced) | ~$4 | ~$4 | ~$4 |
| Static IP (in use / idle) | ~$3.65 | ~$7.30 | ~$7.20 |
| Snapshots + egress | ~$1–3 | <$1 | ~$1 |
| **Total** | **~$55–60** | **~$11** | **~$13–15** |

The cheapest pattern is to **start the VM only when you play**. `e2-medium` (4 GB) costs about half as much, but it's tight for Forge: set `mc_memory = "3G"` if you use it.

## Troubleshooting

- **Can't connect:**
  - Check the VM is `RUNNING`: `gcloud compute instances list`.
  - Check the container is up: `sudo docker ps` on the VM.
  - Check you're using `terraform output server_address`.
- **Container keeps restarting:** run `sudo docker logs mc`.
  - A Forge or Java mismatch means `mc_version`, `forge_version` and `mc_image` (the Java tag) need to agree.
  - OOM means you should lower `mc_memory` or raise `machine_type`.
- **Startup problems:** check `sudo cat /var/log/mc-startup.log` on the VM.
- **Disk full:** raise `world_disk_gb`, run `terraform apply`, then restart the VM. The startup script runs `resize2fs`.

## Upgrading from the original (pre-2026) version

The old version kept the world in a Docker volume **on the boot disk**, so applying this version **replaces the VM and deletes that disk**. If you have a world worth keeping, back it up **before** `terraform apply`:

```bash
gcloud compute ssh minecraft-server-instance --zone us-west1-a -- \
  'cd /minecraft && sudo docker-compose stop && sudo tar czf /tmp/world.tgz -C /var/lib/docker/volumes/minecraft_mc_forge/_data .'
gcloud compute scp minecraft-server-instance:/tmp/world.tgz . --zone us-west1-a
```

After the new stack is up:

1. Stop the container: `sudo docker compose -f /mnt/world/compose.yml stop`.
2. Copy `world.tgz` to the VM.
3. Run `sudo tar xzf world.tgz -C /mnt/world/data`.
4. Start the container again.

The static IP was also renamed (`my-static-ip` → `minecraft-ip`), so the server address changes once.

`terraform.tfvars` is no longer committed. After pulling, recreate it from `terraform.tfvars.example`.
