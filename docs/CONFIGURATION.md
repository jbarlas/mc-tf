# Configuration

Every setting lives in `terraform.tfvars` (gitignored; copy `terraform.tfvars.example`) or, for the
two real secrets, in Secret Manager. This page has the full setup steps, the optional features, every
variable and where each secret lives. The short version is the [Quick start](../README.md#quick-start).

- [Setup in detail](#setup-in-detail)
- [Variables](#variables)
- [Secrets and private values](#secrets-and-private-values)

## Setup in detail

### 1. Credentials: a separate `personal` gcloud configuration

The stack lives in a **dedicated personal project**. Keep its credentials apart from any
work/business gcloud login. Terraform never reads application-default credentials here.
`scripts/tf.sh` takes a short-lived access token from the `personal` configuration. It passes the
token to the provider as `TF_VAR_google_access_token` (set as the provider's `access_token`, so it
never falls back to ADC) and to the state backend as `GOOGLE_OAUTH_ACCESS_TOKEN`. The two accounts
never mix:

```bash
gcloud config configurations create personal      # does not change other configurations' logins
gcloud auth login --configuration personal         # your personal Google account
```

After you create the project in step 2, set it on the configuration:

```bash
gcloud config set project YOUR_PROJECT_ID --configuration personal
```

Use `--configuration personal` (or `CLOUDSDK_ACTIVE_CONFIG_NAME=personal`) on every gcloud
command below. **Don't** run `gcloud auth application-default login` for this. Always run
Terraform as `./scripts/tf.sh …`.

**Wrong-project guards.** Three checks keep Terraform off any other project:
- **The wrapper:** `tf.sh` refuses to run unless the `personal` configuration exists and has an
  account and a project. That project must equal `gcp_project` in `terraform.tfvars`. It prints the
  account and project before every run.
- **The variable:** plain `terraform plan`, without the wrapper, has no `google_access_token`, so it
  stops before calling any API. It never silently uses business ADC.
- **The project number:** a postcondition checks that the project the credentials resolve has
  `expected_project_number`. A wrong project or wrong credentials fails the run.

Commands that only touch state, like plain `terraform init`, `state` or `output`, bypass these guards and
reach the GCS backend with whatever ADC is set. That can only read or write your personal state bucket,
and the business account normally has no access to it. Still, use the wrapper for those commands too.

Saved plan files (`*.tfplan`, gitignored) would contain the short-lived token, so don't share them.

### 2. A new project, APIs and the state bucket

```bash
export CLOUDSDK_ACTIVE_CONFIG_NAME=personal         # this shell only
gcloud projects create YOUR_PROJECT_ID
gcloud billing projects link YOUR_PROJECT_ID --billing-account=YOUR_BILLING_ACCOUNT_ID
gcloud config set project YOUR_PROJECT_ID

gcloud services enable compute.googleapis.com run.googleapis.com secretmanager.googleapis.com \
  cloudfunctions.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  cloudscheduler.googleapis.com iamcredentials.googleapis.com \
  eventarc.googleapis.com pubsub.googleapis.com billingbudgets.googleapis.com iap.googleapis.com \
  monitoring.googleapis.com cloudresourcemanager.googleapis.com storage.googleapis.com \
  iam.googleapis.com

# Private, versioned bucket for Terraform state (state contains the generated tokens!)
gcloud storage buckets create gs://YOUR_STATE_BUCKET --location=us-west1 \
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update gs://YOUR_STATE_BUCKET --versioning
```

`billingbudgets` needs you to be a billing account administrator. `gcloud billing accounts list`
shows the billing account ID. `gcloud projects describe YOUR_PROJECT_ID --format='value(projectNumber)'`
gives the `expected_project_number` for tfvars.

### 3. Configure and apply

```bash
cp terraform.tfvars.example terraform.tfvars   # gcp_project, expected_project_number, billing_account, whitelist (gitignored)
cp backend.hcl.example backend.hcl             # your state bucket name (gitignored)

./scripts/tf.sh init -backend-config=backend.hcl
./scripts/tf.sh plan
./scripts/tf.sh apply

./scripts/tf.sh output -raw start_link   # the one link: for you and your friends
```

`apply` creates the VM running, so the first boot (Docker and Forge install) starts right away.
Then **open the start link**: the page saves its settings (from `whitelist`, `ops` and
`mc_difficulty` the first time) and hands them to the VM, which waits for them before it starts the
server (and switches itself off after 20 minutes if nobody opens the page; press Start then). It
powers off by itself 30 minutes after the server is up if nobody joins. To watch it, run
`$(./scripts/tf.sh output -raw logs_cmd)`.

Nothing in this repo contains your project ID, billing account, usernames, e-mail addresses,
tokens or IPs. They live only in `terraform.tfvars`, `backend.hcl` (both gitignored), state and
Secret Manager.

### 4. Owner sign-in (Google)

There is **one link** for everybody. What someone may do is decided by the Google account they
sign in with: an account in `owner_emails` is the owner, one in `moderator_emails` is a
[moderator](./OPERATIONS.md#moderators), and everyone else (signed in or not) is a friend. Friends
never need a Google account. **Until this step is done, Server settings are off for everyone**
(`./scripts/tf.sh output owner_signin` says which). Nothing from Google is ever loaded into the
page: signing in takes the browser to Google's own sign-in page and back, so it doesn't depend on
pop-ups, third-party cookies or a browser's tracking protection.

**Your Google account is now the only thing between a friend and the owner role**, because every
friend has the link. Turn on [2-Step Verification](https://myaccount.google.com/signinoptions/two-step-verification)
for every account in `owner_emails` and `moderator_emails`, ideally with a passkey or a security
key. If an owner account is ever taken over, remove it from `owner_emails` and apply.

Google sign-in needs an OAuth client ID, which can only be created in the console (there is no
Terraform resource for it in a personal project). Do this once, in the same project, signed in to
the console with your personal account:

1. Get the page's own address: `./scripts/tf.sh output -raw start_page_run_app`
   (looks like `https://mc-start-page-xxxxxxxx-uw.a.run.app`).
2. Open **Google Auth Platform** (console menu › APIs & Services › OAuth consent screen). If it asks
   you to get started: app name (anything, e.g. "Minecraft start page"), your e-mail as support and
   contact address, audience **External**. Leave the app in **Testing** and add your own Google
   account under **Audience › Test users**. No logo, no extra scopes, no verification needed.
   If it asks for a privacy policy link (under **Branding**), use the page's address followed by
   `/privacy`: the page serves [PRIVACY.md](../PRIVACY.md) there, to anyone, no key needed. After
   changing PRIVACY.md, run `python3 scripts/make-privacy.py` (a test fails until you do).
3. **Clients › Create client**: application type **Web application**, any name. Under **Authorized
   redirect URIs** add the address from step 1 followed by `/signin`, exactly
   (for example `https://mc-start-page-xxxxxxxx-ue.a.run.app/signin`: no trailing slash, nothing
   after it). JavaScript origins can stay
   empty. Create it and copy the **Client ID** (it ends in `.apps.googleusercontent.com`). You don't
   need the client secret; don't download or save it.
4. In `terraform.tfvars` (gitignored; never commit these):
   ```hcl
   owner_emails           = ["you@gmail.com"]
   google_oauth_client_id = "123456789012-xxxxxxxx.apps.googleusercontent.com"
   ```
   then `./scripts/tf.sh apply`.
5. Open the start link. In the top-right corner there is now a small **Sign in** button (a G; just the G on a
   phone). It takes you to Google; pick the account from `owner_emails`, and you land back on the page
   with Server settings in the same corner.
   Google can take a few minutes (sometimes longer) to accept a new redirect URI; until then
   Google shows "Error 400: redirect_uri_mismatch" instead of the account list.
6. **Store the session key, once**, so a sign-in lasts 24 hours instead of one:
   ```bash
   $(./scripts/tf.sh output -raw session_key_cmd)
   ```
   It puts 64 random characters into the Secret Manager secret `mc-session-key` (Terraform made it
   empty) straight from Python's `secrets` module; the key is never shown, saved to a file or put
   in Terraform state. Running it again later [signs everybody out](./OPERATIONS.md#signing-in-and-out).
   Until it has run, signing in works as before and lasts an hour.

With a [shorter address](#a-shorter-address-optional-firebase-hosting) (`hosting_site_id`), the
client also needs that address: JavaScript origin `https://<name>.web.app` and redirect URI
`https://<name>.web.app/signin`, next to the `run.app` ones.

Signing in and out, and how long a sign-in lasts: [OPERATIONS.md](./OPERATIONS.md#signing-in-and-out).
Upgrading from the older pop-up sign-in: [UPGRADING.md](./UPGRADING.md#upgrading-from-the-pop-up-sign-in).

### 5. Moderators (optional)

Moderators are helpers who sign in with their own Google account. Adding and removing them, and what
each role may do: [OPERATIONS.md › Moderators](./OPERATIONS.md#moderators).

### A shorter address (optional, Firebase Hosting)

The page's own address is long (`https://mc-start-page-xxxxxxxx-ue.a.run.app`). With
`hosting_site_id = "myserver"` it is also at **`https://myserver.web.app`**, and `start_link` uses
that. Firebase Hosting stores nothing: its one rule passes every request to the same Cloud Run
service, so the page, the key, the roles and every check are the same on both addresses. The
`run.app` address keeps working (`./scripts/tf.sh output -raw start_page_run_app`).

1. **Add Firebase to the project, once, in the console**: <https://console.firebase.google.com> ›
   **Add project** › pick your existing Google Cloud project (no Analytics needed). Terraform
   doesn't do this step and never manages the Firebase project itself; it only adds a Hosting site.
2. In `terraform.tfvars`: `hosting_site_id = "myserver"` (6–30 lowercase letters, digits, hyphens;
   not your project ID, which is the project's default site and can't be managed here).
   The name must be free across all of Firebase; if it is taken, the apply fails on the site and
   you pick another.
3. **Tell Google sign-in about the new address** (only if you use [Owner sign-in](#4-owner-sign-in-google)).
   In the console, open your OAuth client (Google Auth Platform › Clients) and add:
   - **Authorized JavaScript origins:** `https://myserver.web.app`
   - **Authorized redirect URIs:** `https://myserver.web.app/signin`

   Keep the `run.app` entries. Until this is saved (and for a few minutes after), signing in from
   the web.app address shows Google's "Error 400: redirect_uri_mismatch".
4. `./scripts/tf.sh apply`, then send everyone the new link: `./scripts/tf.sh output -raw start_link`.
   The key is the same; old `run.app` links keep working.

Things to know:

- **The two addresses are two separate sites to a browser.** A Google sign-in on one doesn't sign
  you in on the other, and anything the page remembers in the browser (scene settings, your
  Minecraft name, a remembered link) is kept per address. Pick one and stay on it.
- **Addresses under `/__/` belong to Firebase** on the web.app address (it answers them itself,
  for example `/__/firebase/init.json`, which shows the project's public Firebase settings and
  nothing of the page's). The page uses none of them.
- **Use `…web.app`, not `…firebaseapp.com`.** Firebase gives every site both names; the page only
  answers properly on the first (sign-in and every button are refused on any other address).
- **Requests through Hosting are cut off after 60 seconds.** Nearly everything answers in a few
  seconds. A start that takes longer (rare: Google slow to start the VM, or the Spot fallback)
  shows an error on the web.app address although the server is still starting; the page's status
  catches up by itself. The `run.app` address has no such limit.
- **The budget lock still closes both addresses**: it closes the Cloud Run service, and Hosting has
  nothing of its own to show.
- **Cost:** Hosting has a free daily transfer allowance (about 360 MB a day at the time of writing),
  far more than the page uses; anything past it is billed to the same project and counts
  towards the same budget.
- **To turn it off**, remove `hosting_site_id` and apply. The web.app address stops working and the
  link goes back to `run.app`.

What changes on the wire is described in the [Security model](./ARCHITECTURE.md#security-model) (one cookie, the
address allow-list, caching).

### Fixed server name (optional, DuckDNS)

The VM gets a new IP every start. With a free [DuckDNS](https://www.duckdns.org) name, friends can
save `myserver.duckdns.org` in Minecraft once instead of copying a new address each time.

- **Updates:** when the page sees a new IP after a start, it points every configured name at it with
  one HTTPS request to DuckDNS. The request runs during the page's own status checks, with short
  timeouts and at most one try per check. If it fails, the page retries after 2, 4, 8, 16 and 32 s,
  then every 5 minutes. Starting the server never waits for it.
- **What friends see:** once DuckDNS has the new IP, the page shows the name as the address to copy,
  then a small "or" and the raw IP (with its own copy button, and a tooltip saying it changes every
  start) underneath, on the title screen and while starting. Clicking or tapping either address also
  copies it. Until then it shows the IP. DNS caches can keep the old address for
  about a minute, and the IP line covers that. *How to join* tells friends to save the name only
  once an update has worked.
- **When the server stops,** the page clears the names, so they never point at an IP Google may give
  to someone else.
- **Both depend on the page being open:** it does this work while it is checking status. After an
  auto-off, or a start from the CLI (`start_cmd`), the name is updated or cleared the next time
  someone opens the page.

One-time setup (owner):

1. Sign in at <https://www.duckdns.org> and claim your name(s), e.g. `myserver` (and an alias such as
   `my-server`). Leave the IP as it is. Keep the page open: the **token** is shown at the top.
2. In `terraform.tfvars`: `duckdns_domains = ["myserver", "my-server"]`. The first one is shown on the
   page. Every name must belong to the same DuckDNS account as the token: if one doesn't, DuckDNS
   rejects the whole update (KO) and none of them is updated. Then run `./scripts/tf.sh apply`. This creates an **empty** Secret Manager secret
   `mc-duckdns-token`, readable only by the start page's service account.
3. Store the token. Paste it at the silent prompt and press Enter. The token never appears in shell
   history or in a command line, and Terraform never sees it:

   ```sh
   bash -c 'read -rs -p "DuckDNS token: " T; echo; printf %s "$T" | gcloud secrets versions add mc-duckdns-token --data-file=- --project YOUR_PROJECT_ID --configuration personal'
   ```

   `./scripts/tf.sh output -raw duckdns_token_cmd` prints the same command with your project filled in.
4. Start the server from the page. The plaque shows the name within a few seconds, or within a minute
   if you stored the token while the server was already running. If something's wrong (no token,
   an unreadable secret, or DuckDNS answered KO), the page shows the signed-in owner why on the title screen while
   the server runs.

To rotate the token, regenerate it at duckdns.org and repeat step 3. The page picks up the new one
within 10 minutes. To turn the feature off, set `duckdns_domains = []` and apply. That also deletes
the `mc-duckdns-token` secret and the token in it, so turning it back on means repeating step 3.


### Web chat (optional)

The game chat on the start page, and messages from the owner and moderators into the game. Off by
default, and the one feature that gives the VM a Google identity, so it has its own page:
**[WEB-CHAT.md](./WEB-CHAT.md)** (the console step to do first, what the apply does to a running
server, the trade-off, cost).

## Variables

All are declared in [`variables.tf`](../variables.tf), which has the full descriptions and
validation rules. **Private** means: keep the value in `terraform.tfvars` only, never commit it
(it is gitignored; `terraform.tfvars.example` holds placeholders). *Sensitive* ones are also hidden
in Terraform's output.

**Required**

| Variable | What | Notes |
|---|---|---|
| `gcp_project` | ID of the dedicated personal project | private |
| `expected_project_number` | numeric number of that project; Terraform refuses to run against any other | private. `gcloud projects describe ID --format='value(projectNumber)'` |
| `billing_account` | billing account the budget is attached to (`XXXXXX-XXXXXX-XXXXXX`) | private |
| `whitelist` | Minecraft usernames allowed at first; seeds the allowlist, which the start page owns after that | private. 3–16 of `A-Za-z0-9_`, at least one |
| `google_access_token` | short-lived token from the `personal` gcloud configuration | **set by `scripts/tf.sh` only** (`TF_VAR_google_access_token`); never in a file. Sensitive |

**Sign-in and roles** (see [Owner sign-in](#4-owner-sign-in-google))

| Variable | Default | Notes |
|---|---|---|
| `owner_emails` | `[]` | Google accounts that are the owner (max 5). Private, sensitive. Turn on 2-Step Verification for them |
| `google_oauth_client_id` | `""` | OAuth Web client ID, made once in the console. Not a secret, but keep it in tfvars. Must be set together with `owner_emails` |
| `moderator_emails` | `[]` | starting list of moderators (max 20); more are added on the page. Private, sensitive. Needs owner sign-in |
| `owner_minecraft_name` | `""` | your own player; moderators can't remove it from the allowlist. Private |
| `friends_can_switch_worlds` | `false` | friends may switch between existing worlds |
| `show_online_names_to_friends` | `true` | `false`: friends see only how many are online |
| `show_positions_to_friends` | `false` | `true`: friends also see where online players are on the [world map](ARCHITECTURE.md#world-map) (needs names shown too). Only the first value: once the owner sets **Show player positions to friends** in Server settings › Map, the page's setting is used and this is ignored |
| `map_live_minutes` | `5` | How often the [world map](ARCHITECTURE.md#world-map) is brought up to date while the server runs (changed parts only). `0`: only when the server stops. Otherwise 2 to 60 |
| `map_live_max_players` | `8` | No map update while more players than this are online (the server keeps the whole machine) |
| `start_token` | `""` (generated) | your own secret for the start link, at least 24 characters. Sensitive. Usually left empty |

**Server and VM**

| Variable | Default | Notes |
|---|---|---|
| `gcp_region` / `gcp_zone` | `us-west1` / `us-west1-a` | |
| `machine_type` | `e2-standard-2` | 8 GB; `e2-medium` (4 GB) is tight for Forge |
| `spot` | `true` | `false` = always a standard VM |
| `boot_disk_gb` / `boot_disk_type` | `10` / `pd-standard` | OS and Docker images only |
| `world_disk_gb` | `20` | can grow, never shrink |
| `mc_image` | a pinned `itzg/minecraft-server` tag and digest | match the Java tag to `mc_version` (java17 for 1.17–1.20.4, java21 for 1.20.5+) |
| `mc_type` | `FORGE` | VANILLA, FORGE, FABRIC, PAPER, … |
| `mc_version` | `1.20.1` | pin it so image updates never upgrade the world |
| `forge_version` | `""` | empty = recommended build |
| `mc_memory` | `6G` | about 70–75% of the VM's RAM |
| `mc_difficulty` | `hard` | |
| `ops` | `[]` | first operators (must be in `whitelist`); the page owns them after that. Private |
| `extra_env` | `{}` | extra itzg environment variables; the keys the page manages (`LEVEL`, `MODE`, `DIFFICULTY`, `HARDCORE`, `LEVEL_TYPE`, `SEED`, `WHITELIST`, `OPS`) are ignored |
| `mc_port` | `25565` | 1024–65535, not 25575 (RCON) |
| `subnet_cidr` | `10.10.0.0/24` | |
| `autostop_idle_minutes` | `15` | minutes with nobody online before it stops |
| `autostop_init_minutes` | `30` | wait for the first player after a start |
| `start_cooldown_minutes` / `max_starts_per_hour` | `5` / `4` | rate limits for friends |
| `gcloud_configuration` | `personal` | used in the helper command outputs |

**Optional features**

| Variable | Default | Notes |
|---|---|---|
| `hosting_site_id` | `null` | [shorter address](#a-shorter-address-optional-firebase-hosting) at `https://<id>.web.app` |
| `duckdns_domains` | `[]` | [fixed server name](#fixed-server-name-optional-duckdns), up to 5; token in Secret Manager |
| `web_chat` | `false` | the game chat on the page: [WEB-CHAT.md](./WEB-CHAT.md). Gives the VM a service account for one database; needs Identity Platform turned on once in the console; the apply stops and starts a running VM |
| `chat_database_id` | `mc-chat` | name of the chat's Firestore database (4–63 lowercase letters, digits, hyphens; never `(default)`). Only used with `web_chat` |
| `chat_location` | `null` | Firestore location of that database; `null` = `gcp_region`. Can't be changed later without a new database |

**Backups and budget**

| Variable | Default | Notes |
|---|---|---|
| `backup_check_schedule` | `*/5 * * * *` | how often the backup function looks (cron, UTC) |
| `backup_interval_minutes` | `60` | at most this often while running, only if changed (min 10) |
| `backup_keep_hours` / `_days` / `_weeks` | `48` / `14` / `8` | retention; see [Backups](./ARCHITECTURE.md#backups) |
| `export_max_gb` | `20` | largest world .zip download (1–500) |
| `waypoints_per_player` | `100` | most [waypoints](./OPERATIONS.md#waypoints) one player may save in a world (1–1000); declared in `waypoints.tf` |
| `waypoints_per_world` | `1000` | most a world may hold: the game's, plus pins from the page (1–1500) |
| `enable_snapshots` / `snapshot_retention_days` | `false` / `3` | the old fixed daily schedule |
| `budget_amount` / `budget_currency` | `15` / `USD` | alerts at 50% and 90%; the [budget lock](./OPERATIONS.md#budget-lock) at 100% |
| `budget_alert_emails` | `[]` | extra alert recipients. Private |

The backend has its own file: `backend.hcl` (gitignored; copy `backend.hcl.example`) names the
state bucket and prefix, passed as `./scripts/tf.sh init -backend-config=backend.hcl`.

## Secrets and private values

| What | Where it lives | How it gets there |
|---|---|---|
| Start-link key | Secret Manager (read by the page at runtime); Terraform state | generated by Terraform (or `start_token`). Read it with `./scripts/tf.sh output -raw start_link`; rotate with `./scripts/tf.sh apply -replace=random_password.start_token` |
| DuckDNS token | Secret Manager secret `mc-duckdns-token`, readable only by the page's service account | stored by hand at a silent prompt ([step 3](#fixed-server-name-optional-duckdns)); never in tfvars, state or the repo |
| Google access token | the environment of one `tf.sh` run | `scripts/tf.sh`; saved plan files (`*.tfplan`, gitignored) would contain it, so don't share them |
| Web chat's browser API key (only with `web_chat`) | Terraform state; the page's environment; the owner's and moderators' browsers | generated by Terraform. **Not a secret**: public by design, restricted to two APIs ([WEB-CHAT.md](./WEB-CHAT.md#the-security-trade-off)) |
| OAuth client secret | nowhere | not needed: don't download or save it |
| Project ID, project number, billing account, e-mail addresses, usernames | `terraform.tfvars`, `backend.hcl` (both gitignored) and state | by you |
| Terraform state (contains the generated key) | private, versioned GCS bucket in your project | `backend.hcl` |

**GitHub secrets:** none. CI has no cloud credentials. If you ever apply from CI, use Workload
Identity Federation and keep tfvars values in GitHub environment secrets: see
[Applying from CI](./ARCHITECTURE.md#applying-from-ci-optional-not-set-up).
