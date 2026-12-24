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
  description = "For you only: after Google sign-in as one of owner_emails it can also stop the server, override the budget lock and manage worlds and players. `terraform output -raw owner_link`"
  value       = "${google_cloudfunctions2_function.page.service_config[0].uri}/#k=${local.owner_token}"
  sensitive   = true
}

output "owner_signin" {
  description = "Whether Owner tools can be used at all (they need google_oauth_client_id and owner_emails)."
  // Only "is the list empty" leaves the sensitive variable, never an address.
  value = var.google_oauth_client_id != "" && nonsensitive(length(var.owner_emails) > 0) ? "on" : "OFF: set google_oauth_client_id and owner_emails (README \"Owner sign-in\")"
}

locals {
  gcloud_vm = "--zone ${var.gcp_zone} --project ${var.gcp_project} --configuration ${var.gcloud_configuration}"
  vm_name   = google_compute_instance.minecraft_server_instance.name
}

output "address_cmd" {
  description = "Prints the current (ephemeral) IP while the VM runs."
  value       = "gcloud compute instances describe ${local.vm_name} ${local.gcloud_vm} --format=get(networkInterfaces[0].accessConfigs[0].natIP)"
}

output "duckdns_token_cmd" {
  description = "One-time: store your DuckDNS token. Paste it at the silent prompt and press Enter; it stays out of shell history. Empty if duckdns_domains is empty."
  value       = length(var.duckdns_domains) == 0 ? "" : "bash -c 'read -rs -p \"DuckDNS token: \" T; echo; printf %s \"$T\" | gcloud secrets versions add mc-duckdns-token --data-file=- --project ${var.gcp_project} --configuration ${var.gcloud_configuration}'"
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
