// Optional: a shorter address for the start page, https://<hosting_site_id>.web.app,
// through Firebase Hosting. Off unless hosting_site_id is set.
//
// Hosting holds no files. Its one rule sends every request to the page's Cloud
// Run service (the 2nd-gen function in page.tf), so the page, its API and its
// checks are exactly the ones behind the run.app address, which keeps working.
// What differs behind Hosting is handled in functions/main.py:
// - only a cookie named "__session" reaches the page (SESSION_COOKIE);
// - Hosting is a CDN, so only versioned static files are marked cacheable (NO_STORE);
// - the address the browser used arrives in X-Forwarded-Host (page_host / PAGE_HOSTS).
//
// The project must ALREADY have Firebase added (console, once). Terraform does
// not manage that (no google_firebase_project here): it only adds a site to it.

locals {
  hosting      = var.hosting_site_id != null
  hosting_host = local.hosting ? "${var.hosting_site_id}.web.app" : ""
  // The address in start_link and start_page.
  page_url = local.hosting ? "https://${local.hosting_host}" : google_cloudfunctions2_function.page.service_config[0].uri
  // service_config.service is projects/P/locations/R/services/NAME; Hosting wants NAME.
  page_service_name = reverse(split("/", google_cloudfunctions2_function.page.service_config[0].service))[0]
}

resource "google_firebase_hosting_site" "page" {
  count    = local.hosting ? 1 : 0
  provider = google-beta
  project  = var.gcp_project
  site_id  = var.hosting_site_id

  lifecycle {
    // <project id> is the project's DEFAULT Hosting site. Firebase makes that one itself, so
    // creating it here fails ("already exists"), and if it were imported, turning the feature
    // off would try to delete a site that can't be deleted.
    precondition {
      condition     = var.hosting_site_id != var.gcp_project
      error_message = "hosting_site_id can't be the project ID: that is the project's default Hosting site, which Firebase creates and Terraform can't. Pick another name (README \"A shorter address\")."
    }
  }

  depends_on = [google_project_service.apis]
}

// A version is immutable: any change here makes a new one, and the release
// below then points the site at it.
resource "google_firebase_hosting_version" "page" {
  count    = local.hosting ? 1 : 0
  provider = google-beta
  site_id  = google_firebase_hosting_site.page[0].site_id

  config {
    rewrites {
      glob = "**"
      run {
        service_id = local.page_service_name
        region     = var.gcp_region
      }
    }
  }
}

resource "google_firebase_hosting_release" "page" {
  count        = local.hosting ? 1 : 0
  provider     = google-beta
  site_id      = google_firebase_hosting_site.page[0].site_id
  version_name = google_firebase_hosting_version.page[0].name
  message      = "Everything goes to the start page's Cloud Run service"
}
