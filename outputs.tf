output "server_address" {
  description = "Put this in Minecraft's Multiplayer > Add Server."
  value       = "${google_compute_address.minecraft_server_ip.address}:25565"
}

output "start_cmd" {
  value = "gcloud compute instances start ${google_compute_instance.minecraft_server_instance.name} --zone ${var.gcp_zone} --project ${var.gcp_project}"
}

output "stop_cmd" {
  value = "gcloud compute instances stop ${google_compute_instance.minecraft_server_instance.name} --zone ${var.gcp_zone} --project ${var.gcp_project}"
}

output "ssh_cmd" {
  value = "gcloud compute ssh ${google_compute_instance.minecraft_server_instance.name} --zone ${var.gcp_zone} --project ${var.gcp_project} --tunnel-through-iap"
}

output "logs_cmd" {
  value = "gcloud compute ssh ${google_compute_instance.minecraft_server_instance.name} --zone ${var.gcp_zone} --project ${var.gcp_project} --tunnel-through-iap -- sudo docker logs -f mc"
}
