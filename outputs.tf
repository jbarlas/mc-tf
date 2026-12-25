output "start_page" {
  description = "Base URL of the start page (useless without a #k=... token)."
  value       = local.page_url
}

output "start_page_run_app" {
  description = "The page's own Cloud Run address. It keeps working when hosting_site_id is set (it is where the web.app address sends its requests) and is the one to use if Firebase Hosting is ever down."
  value       = google_cloudfunctions2_function.page.service_config[0].uri
}

output "start_link" {
  description = "The one link, for you and your friends: shows status/address and can start the server. Owners and moderators sign in with Google on it (README \"Owner sign-in\"). `terraform output -raw start_link`"
  value       = "${local.page_url}/#k=${local.start_token}"
  sensitive   = true
}

output "owner_signin" {
  description = "Whether Server settings can be used at all (they need google_oauth_client_id and owner_emails)."
  // Only "is the list empty" leaves the sensitive variable, never an address.
  value = var.google_oauth_client_id != "" && nonsensitive(length(var.owner_emails) > 0) ? "on" : "OFF: set google_oauth_client_id and owner_emails (README \"Owner sign-in\")"
}

output "web_chat" {
  description = "The Firestore database the web chat uses, or OFF (docs/WEB-CHAT.md)."
  value       = local.chat ? "on: database ${local.chat_database}" : "OFF: set web_chat = true (docs/WEB-CHAT.md)"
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

output "session_key_cmd" {
  description = "Store a new random key for the page's 24-hour sign-in sessions: once after setting up sign-in, and again to sign everybody out. The key is never printed. Empty if sign-in isn't set up."
  value       = var.google_oauth_client_id == "" ? "" : "./scripts/session-key.sh --project ${var.gcp_project} --configuration ${var.gcloud_configuration}"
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

output "state_bucket" {
  description = "The bucket holding the page's settings record (settings.json) and moderators (roles.json), with earlier versions: docs/OPERATIONS.md \"Settings: where they live, recovery and rollback\"."
  value       = google_storage_bucket.state.name
}
