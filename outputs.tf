output "start_page" {
  description = "Base URL of the start page (useless without a #k=... token)."
  value       = google_cloudfunctions2_function.page.service_config[0].uri
}

output "start_link" {
  description = "Share with friends: shows status/address and can start the server. `terraform output -raw start_link`"
  value       = "${google_cloudfunctions2_function.page.service_config[0].uri}/#k=${local.start_token}"
  sensitive   = true
}

output "owner_link" {
  description = "For you only: can also stop the server and override the budget lock. `terraform output -raw owner_link`"
  value       = "${google_cloudfunctions2_function.page.service_config[0].uri}/#k=${local.owner_token}"
  sensitive   = true
}

locals {
  gcloud_vm = "--zone ${var.gcp_zone} --project ${var.gcp_project} --configuration ${var.gcloud_configuration}"
  vm_name   = google_compute_instance.minecraft_server_instance.name
}

output "address_cmd" {
  description = "Prints the current (ephemeral) IP while the VM runs."
  value       = "gcloud compute instances describe ${local.vm_name} ${local.gcloud_vm} --format=get(networkInterfaces[0].accessConfigs[0].natIP)"
}

output "start_cmd" {
  value = "gcloud compute instances start ${local.vm_name} ${local.gcloud_vm}"
}

output "stop_cmd" {
  value = "gcloud compute instances stop ${local.vm_name} ${local.gcloud_vm}"
}

output "ssh_cmd" {
  value = "gcloud compute ssh ${local.vm_name} ${local.gcloud_vm} --tunnel-through-iap"
}

output "logs_cmd" {
  value = "gcloud compute ssh ${local.vm_name} ${local.gcloud_vm} --tunnel-through-iap -- sudo docker logs -f mc"
}
