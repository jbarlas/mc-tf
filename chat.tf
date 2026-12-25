// ---- Web chat (optional, off by default) -------------------------------------
// The game chat on the start page: joins, leaves, deaths, advancements and what
// players say, pushed to the pages of the signed-in owner and moderators, and
// their messages sent into the game. Nobody else reads it. Everything here is behind var.web_chat; with
// it off this file creates nothing. The whole design is in docs/WEB-CHAT.md.
//
// One small Firestore database (a named one, never "(default)"), three users:
//   * mc-agent on the VM writes the lines, keeps the newest 200, picks up the
//     outgoing web messages once a second and wipes everything when the server
//     stops. It uses the VM's own service account (below).
//   * the page function writes outgoing web messages, signs a token for the
//     signed-in owner and moderators and for nobody else, and reads the new
//     lines for them while their push is down (at most once a second, one
//     answer shared by all). It uses the page's service account.
//   * the owner's and moderators' browsers read straight from Firestore, under
//     firestore.rules. Nobody writes from a browser.
//   * friends (the page link only) get no chat at all: no token, no lines,
//     every chat route refuses them. The owner decided the chat is for the
//     owner and moderators; it also means the link alone can't cause a single
//     Firestore read (a token can be used to query the database directly
//     without limit, and neither rules nor the page could slow that down).
//
// THE TRADE-OFF: THE VM GETS AN IDENTITY. Until now the VM had no credentials
// of any kind (docs/DECISIONS.md, 7). With web_chat on it runs as mc-vm-chat.
// Anything running as root on the VM, and anything that can reach its metadata
// server (169.254.169.254), can get a token for that account and with it read
// and write THIS ONE DATABASE: forge lines in the feed, read or drop outgoing
// web messages, delete the chat. It can't touch Compute, storage, secrets or
// IAM, and it can't sign anything (so it can't mint sign-in tokens either):
//   * the token's scope is Datastore/Firestore only (vm.tf);
//   * the account's only grant is five Firestore data permissions, limited to
//     this database by an IAM condition; no logging, no signBlob, no token
//     creator role;
//   * the startup script keeps containers away from the metadata server, so
//     a mod in the Minecraft container has to break out of Docker first. It
//     drops everything a container sends to that address except DNS (the
//     VM's resolver is the same address), in the raw table and again in
//     DOCKER-USER, tests both from a container, and on a VM with a service
//     account won't start the server if the metadata server answers. The
//     subnet is IPv4-only (vm.tf), so there is no IPv6 path to it;
//   * nobody trusts what is in the database: browsers show every line as plain
//     text and check kinds and lengths again, the page checks the sender's
//     linked name and the limits before writing anything for the game, and the
//     agent checks again before it runs tellraw;
//   * nothing in it outlives the session.
//
// ALSO NEW WITH THIS FEATURE:
//   * Identity Platform is on for the project (by hand, see below) and can
//     never be turned off again.
//   * A browser API key exists (public by design, see the key below).
//   * A moderator's token is good for up to 20 minutes after they are removed
//     (the `until` claim in firestore.rules), and while it is good it can be
//     misused to read without limit (docs/WEB-CHAT.md, Cost, worst case). To
//     cut every token off at once: set web_chat = false and apply, or deploy
//     rules that allow nothing.
//   * Every token signs in as one shared Identity Platform user
//     (mc-chat-viewer). Any token holder could change or delete that record;
//     nothing depends on it.
//
// NOT TRIED IN A REAL PROJECT YET. This file validates, and the tests read it
// and firestore.rules as text. The IAM condition, the rules and the metadata
// block need the live checks in docs/WEB-CHAT.md after the first apply.
//
// BY HAND, ONCE, BEFORE web_chat = true: turn on Identity Platform for the
// project (console: Identity Platform > Enable). Staff browsers sign in to Firestore
// with a custom token and Identity Platform is what accepts it. Terraform does
// not manage that switch (no google_identity_platform_config here), like
// Firebase itself in hosting.tf, because:
//   * it is the one thing here that can't be undone. The provider's "destroy"
//     only forgets the resource, so web_chat = false would look like it had
//     removed something that is still there;
//   * the provider creates it by calling initializeAuth and has no handling
//     for a project where that was already done (Firebase Authentication ever
//     started, or web_chat turned off and on again): that would need a
//     `terraform import` by hand. A console step can be repeated safely;
//   * its api_key would be one more value in state for nothing.
// No sign-in provider needs enabling: custom tokens work with every provider
// off (the default), and "authorized domains" only matter for redirect and
// pop-up sign-in, which the chat never uses. Leave both alone.
// If the step is skipped nothing breaks: nobody can sign in to Firestore, so
// the owner and moderators stay on the fallback through the page function
// (their bar says "reconnecting").

locals {
  chat = var.web_chat
  // "" = off. The page (CHAT_DATABASE) and outputs use this.
  chat_database = local.chat ? var.chat_database_id : ""
  chat_location = var.chat_location != null ? var.chat_location : var.gcp_region
  // The name IAM conditions compare with: the documented per-database form.
  chat_database_resource = "projects/${var.gcp_project}/databases/${var.chat_database_id}"

  // Enabled only with the feature (main.tf adds them to local.services). They
  // stay enabled when it is turned off again, like every API here
  // (disable_on_destroy = false); an enabled API with nothing in it costs nothing.
  chat_services = local.chat ? [
    "apikeys.googleapis.com",         // the browser key below
    "firebaserules.googleapis.com",   // firestore.rules
    "firestore.googleapis.com",       // the database
    "identitytoolkit.googleapis.com", // browsers trade the page's token for a sign-in
  ] : []

  // For vm.tf. The scope caps what the VM's token is good for, whatever roles
  // the account might be given by mistake later.
  chat_vm_scopes = ["https://www.googleapis.com/auth/datastore"]
  // mc-agent turns its relay on when it finds this key, and off without it.
  chat_vm_metadata = local.chat ? {
    mc-chat = jsonencode({
      v        = 1
      project  = var.gcp_project
      database = var.chat_database_id
    })
  } : {}

  // Not a secret (see google_apikeys_key.chat), so it is unmarked here:
  // otherwise Terraform would hide every environment variable of the page in
  // each plan.
  chat_api_key = local.chat ? nonsensitive(google_apikeys_key.chat[0].key_string) : ""
}

// ---- The database --------------------------------------------------------------
// Holds the current session only (at most 200 lines and a few waiting web
// messages), so there is nothing in it worth protecting from deletion or
// recovering: no delete protection, no point-in-time recovery, and
// `terraform destroy` or web_chat = false really deletes it (the provider's
// default would leave it behind). After deleting it, wait about five minutes
// before turning the feature on again: Firestore keeps the name that long.
//
// Billing: Firestore's free daily quota goes to ONE database per project, the
// first one created. If the project has no other Firestore database this is
// that one; otherwise every read and write here is billed (docs/WEB-CHAT.md,
// Cost: small either way).
resource "google_firestore_database" "chat" {
  count       = local.chat ? 1 : 0
  project     = var.gcp_project
  name        = var.chat_database_id
  location_id = local.chat_location
  type        = "FIRESTORE_NATIVE"

  app_engine_integration_mode       = "DISABLED"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_DISABLED"
  delete_protection_state           = "DELETE_PROTECTION_DISABLED"
  deletion_policy                   = "DELETE"

  depends_on = [google_project_service.apis]
}

// A backstop only: mc-agent deletes old lines itself and wipes the session
// when the server stops. If it never gets the chance (a crash, a Spot
// preemption nobody cleans up after), Firestore deletes documents whose
// expireAt has passed, usually within a day. `collection` is a collection
// group: every sessions/<sid>/lines and sessions/<sid>/out.
resource "google_firestore_field" "chat_ttl" {
  for_each   = local.chat ? toset(["lines", "out"]) : toset([])
  project    = var.gcp_project
  database   = google_firestore_database.chat[0].name
  collection = each.key
  field      = "expireAt"

  ttl_config {}
}

// ---- What browsers may read: firestore.rules ---------------------------------
// A ruleset can't be edited: changing the file makes a new one, and the release
// (the pointer from this database to its rules) is replaced to follow it. New
// rules take a few minutes to reach everything. Between the old release and the
// new one browsers may be refused for a moment; the page then falls back to
// asking the page function, and reconnects by itself.
resource "google_firebaserules_ruleset" "chat" {
  count   = local.chat ? 1 : 0
  project = var.gcp_project

  source {
    files {
      name    = "firestore.rules"
      content = file("${path.module}/firestore.rules")
    }
  }

  depends_on = [google_firestore_database.chat]
}

resource "google_firebaserules_release" "chat" {
  count = local.chat ? 1 : 0
  // "cloud.firestore/<database>" is how a release names a database other than "(default)".
  name         = "cloud.firestore/${google_firestore_database.chat[0].name}"
  project      = var.gcp_project
  ruleset_name = "projects/${var.gcp_project}/rulesets/${google_firebaserules_ruleset.chat[0].name}"

  lifecycle {
    replace_triggered_by = [google_firebaserules_ruleset.chat]
  }
}

// ---- The browser API key -------------------------------------------------------
// The Firebase SDK in the browser needs an API key to sign in and to open its
// Firestore connection. The key is PUBLIC BY DESIGN: the page hands it out with
// the token (GET /api/chat/token, owner and moderators), and it is not treated
// as a secret anywhere. It only says which project a request is for.
// What protects the chat is the token the page signs and firestore.rules; the
// key alone reads nothing. It is in Terraform state and in the page's
// environment like other values, and needs no more care than the page's address.
//
// Restricted to the two APIs the browser calls, so it is useless for any other
// API in the project.
//
// NO website (HTTP referrer) restriction, on purpose. That restriction is
// matched against the Referer header, and the page sends
// `Referrer-Policy: no-referrer`, so the SDK's requests carry none. Google's
// documentation doesn't say that the Origin header is accepted instead, and
// this stack can't test it without a real project: a restriction that silently
// refused every sign-in would be worse than none, for a key that protects
// nothing by itself. (It would also have needed the page's ...a.run.app
// address, which doesn't exist before the function does, while the function
// needs this key: a cycle, or a wildcard wide enough to mean little.)
resource "random_id" "chat_key" {
  count       = local.chat ? 1 : 0
  byte_length = 4
}

resource "google_apikeys_key" "chat" {
  count   = local.chat ? 1 : 0
  project = var.gcp_project
  // A deleted key keeps its ID for 30 days, so a fixed one would fail when the
  // feature is turned off and on again. The suffix is new each time.
  name         = "mc-chat-web-${random_id.chat_key[0].hex}"
  display_name = "Minecraft web chat (browser key, public)"

  restrictions {
    api_targets {
      service = "identitytoolkit.googleapis.com"
    }
    api_targets {
      service = "firestore.googleapis.com"
    }
  }

  depends_on = [google_project_service.apis]
}

// ---- Who may use the database (IAM) ---------------------------------------------
// The VM's identity. It exists for this one purpose and gets the one grant
// below. Never give it anything else: whatever it can do, a compromised server
// can do.
resource "google_service_account" "vm_chat" {
  count        = local.chat ? 1 : 0
  account_id   = "mc-vm-chat"
  display_name = "Minecraft VM (web chat only)"
  description  = "Attached to the game VM when web_chat is on. Reads and writes the chat database, nothing else."
  depends_on   = [google_project_service.apis]
}

// Exactly what the two REST calls in use need (Firestore's IAM reference):
//   documents:commit  update without a precondition = create + update; delete = delete
//   documents:runQuery and documents.get            = get + list
// No transactions (they would need datastore.databases.get), no index or
// database administration, no import/export. That is why this is a custom role
// and not roles/datastore.user, which also carries those.
resource "google_project_iam_custom_role" "chat_data" {
  count       = local.chat ? 1 : 0
  role_id     = "minecraftChatData"
  title       = "Minecraft web chat data"
  description = "Read, write and delete documents (granted for the chat database only, by an IAM condition)."
  permissions = [
    "datastore.entities.create",
    "datastore.entities.delete",
    "datastore.entities.get",
    "datastore.entities.list",
    "datastore.entities.update",
  ]
}

// Firestore databases carry no IAM policy of their own, so the grant sits on
// the project and the condition narrows it to this database. (The console
// ignores such a condition; the API, which is all these two use, enforces it.)
resource "google_project_iam_member" "vm_chat" {
  count   = local.chat ? 1 : 0
  project = var.gcp_project
  role    = google_project_iam_custom_role.chat_data[0].id
  member  = "serviceAccount:${google_service_account.vm_chat[0].email}"

  condition {
    title       = "chat-database-only"
    description = "Only the web chat database."
    expression  = "resource.name == \"${local.chat_database_resource}\""
  }
}

// The page: the same access to the same database.
resource "google_project_iam_member" "page_chat" {
  count   = local.chat ? 1 : 0
  project = var.gcp_project
  role    = google_project_iam_custom_role.chat_data[0].id
  member  = "serviceAccount:${google_service_account.page.email}"

  condition {
    title       = "chat-database-only"
    description = "Only the web chat database."
    expression  = "resource.name == \"${local.chat_database_resource}\""
  }
}

// The page saves settings by writing the VM's metadata (page.tf). Once a VM
// runs as a service account, Compute Engine only lets a caller set its metadata
// if the caller may act as that account, because a startup script would run
// with it. Without this grant every save on the page would fail as soon as
// web_chat is on. It gives the page nothing new: the page already has the same
// access to the database, and is already root on the VM through setMetadata.
// Granted on this one account only, never on the project.
resource "google_project_iam_custom_role" "chat_vm_act_as" {
  count       = local.chat ? 1 : 0
  role_id     = "minecraftChatVmActAs"
  title       = "Act as the Minecraft VM's chat account"
  description = "Lets the start page keep setting metadata on a VM that runs as mc-vm-chat (bound on that service account only)."
  permissions = ["iam.serviceAccounts.actAs"]
}

resource "google_service_account_iam_member" "page_act_as_vm_chat" {
  count              = local.chat ? 1 : 0
  service_account_id = google_service_account.vm_chat[0].name
  role               = google_project_iam_custom_role.chat_vm_act_as[0].id
  member             = "serviceAccount:${google_service_account.page.email}"
}

// Minting the sign-in token needs nothing new: the page signs it as itself
// with the signBlob grant it already has for download links (backup.tf,
// minecraftSignBlob, on its own account only). mc-vm-chat has no such grant.
// Mind that the rules can't tell which account signed: ANY service account of
// this project that may sign as itself (or has a key file) can make a token
// they accept. Today that is the page's account alone. Granting signBlob or
// creating a key for another account here is granting chat access.
