# Minecraft Terraform

An on-demand Minecraft server (Forge by default) on **Google Cloud**, provisioned with Terraform.
It's off most of the time. Anyone with the secret **start link** can turn it on, and it powers
itself off about 15 minutes after the last player leaves. At ~40 hours of play a month it costs
**about $3–4**.

```
friend ──start link──▶ Cloud Run start page ──start/get──▶ GCE Spot VM (Debian 12, ephemeral IP)
                       (status + current address)            └─ Docker: itzg/minecraft-server  (autostop)
players ──TCP 25565──▶ firewall ─────────────────────────────▶   └─ /data ─▶ PD "minecraft-world" (backed up when it changed)
                                                              mc-autooff: container stopped ─▶ VM powers off
billing budget ─100%─▶ Pub/Sub ─▶ budget-stop function ─▶ force-stop + lock the VM
Cloud Scheduler ─5 min─▶ backup function ─▶ snapshot the world disk if it changed, prune, restore
```

## How it works for players

1. **Start:** open the start link (`https://…run.app/#k=…`) and press **Start server**. The VM
   boots in under a minute; Minecraft is ready 2–5 minutes later (longer on the very first boot
   while Forge installs).
2. **Join:** the page shows the address, e.g. `34.x.y.z`. In Minecraft, go to **Multiplayer › Direct
   Connection** (or Add Server) and paste it. **The address changes every start**, so check the page each time.
3. **Auto-off:** the server stops after 15 minutes with nobody online, or 30 minutes after a start if nobody
   joins. The VM then powers itself off, so leaving it alone is all you need to do.
4. **Map:** once a world has been played, **World map** on the start page opens a 3D map of it in the
   browser. It is redrawn after each session and works while the server is asleep (see [Web map](#web-map)).
5. If the page says *standard VM*, Spot capacity was unavailable that time. The server works the same, it
   just costs a bit more per hour for that session.

Only usernames on the allowlist can join (online mode, so real Mojang/Microsoft accounts only).

### The start page

The page looks like a game title screen: the current world's name in stone letters over a small
animated scene (clouds, day/night, water, rain or snow, fireflies, a campfire), with a dog that sits
near the bottom. Tap the dog (it only makes the dog happy; the scene stays as it is). **Scene…** picks the location, time, weather and motion; that choice is
saved in your browser only. Motion follows the device's reduce-motion setting until you choose.

- **Browser tab:** `<World> · <status>`, e.g. `Survival · Online 2/10`, `Survival · Starting…`,
  `Survival · Asleep` (owner link: `· Owner`), and the icon gets a green dot while the server is
  ready. The title never contains the link's key or any player names. The phone home-screen icon
  is `apple-touch-icon.png`.
- **Title screen:** status plaque (ASLEEP, WAKING UP, LOADING WORLD, READY!, SAVING, RESTING),
  the address, **Copy address**, **How to join** and **Scene…**. READY! means the Minecraft server
  itself answered a status ping, not just that the VM is up.
  While people are playing, their heads show on the plaque: each player's own skin face, from the
  page's skin proxy, or a generated pattern if they have no skin of their own (hover or long-press
  for the name). Skins the page has fetched are kept in the browser tab until it closes (player
  name and skin image, both public), so a reload doesn't fetch them again.
- **Controls:** dropdowns, checkboxes, text fields and scrollbars are all in the page's own style.
  A browser's dropdown menu can't be styled, so `controls.js` shows its own list in front of the
  real `<select>` (which stays as the source of truth). It works with the keyboard (arrows, Home/End,
  Enter, Esc, type to jump), screen readers (combobox/listbox roles) and touch. Any `<select>` added
  to the page later is themed automatically by `themeControls()`.
- **Loading screen:** after Start (or a world switch) the page follows the real steps: settings
  saved and picked up by the VM, players warned in chat, world saved and stopped, VM waking, world
  generating or loading, then ready.
- **Owner tools** (owner link, after signing in with the owner's Google account; see
  [Owner sign-in](#4-owner-sign-in-google)):
  - **Worlds:** switch, create (name, seed, mode, difficulty, type, hardcore) and delete worlds,
    plus disk use. New worlds use the server's configured type and version (`mc_type`/`mc_version`).
    Switching while people are playing sends a **30-second countdown in chat**, then saves.
  - **Players:** the allowlist and operators, applied live while the server runs (and at every
    start). Adding a name can check with Mojang that the account exists. Heads are the players' skin faces
    (a generated pattern when there is no skin).
  - **Backups:** the list of world-disk backups (when, why, size), **Back up now**, **Restore…**
    and **Download world (.zip)**. See [Backups](#backups).
  - **Budget:** this month's spend against `budget_amount`, from the budget notifications, and
    whether the budget lock is on.
  - **Activity:** per player: online now, last seen, play time this week (the last 7 days) and all
    time, and number of sessions. For the server: hours it ran this month (counted from the end of
    each boot, so a few minutes less per start than billed), sessions per day for the
    last 14 days, and this month's cost next to the budget. Days and months are counted in UTC.
    The numbers come from the VM while it runs; with the server off, the page shows the last
    report it saw (after the page itself has been idle for a while, that is empty until the next start).
  - **Logs:** a read-only view of the last ~500 lines of the Minecraft server log, what the VM's
    settings agent did since boot, and the page's own recent problems. Filter by level
    (info/warn/error), search, and jump to the latest line; it refreshes while open. IP addresses
    are shown as `[ip]`. There is no command box: nothing can be sent to the server from here.
    Like Activity, it shows the last copy the page received once the server is off.
- Friends see only the current world, the status and who is online right now (heads and names, only
  for players on the allowlist). They never get play time, last-seen times or anyone's history from
  the page. Be aware that someone who keeps the page open can note when each name appears and
  disappears and so work out when people play; the Minecraft server itself also gives a sample of
  online names to anyone who pings it. Set `show_online_names_to_friends = false` to show friends
  only the count. With `friends_can_switch_worlds = true` they can
  also switch between existing worlds (never create or delete, never see the allowlist).

The block textures are Pixel Perfection by XSSheep (CC BY-SA 4.0), served from
`functions/static/textures/` with their licence and credits
([CREDITS.md](functions/static/textures/CREDITS.md)). Everything else on the page (lettering,
buttons, dog, scene, and the grass-block tab icon drawn by `scripts/make-favicon.py`) is our own; the font is Press Start 2P (SIL OFL, licence beside it).

## What it creates

| File | Resources | Purpose |
|---|---|---|
| `vm.tf` | `google_compute_instance.minecraft_server_instance` | e2-standard-2 **Spot** VM, 10 GB pd-standard boot disk, ephemeral IP. Its service account can only write the map bucket (none at all with `map_enabled = false`) |
| | `google_compute_disk.world` | **The world.** 20 GB pd-balanced, `prevent_destroy` |
| | `google_compute_resource_policy.world_snapshots` | Off by default (`enable_snapshots`): the old fixed daily snapshot schedule |
| `backup.tf` | `google_cloudfunctions2_function.backup`, `google_cloud_scheduler_job.backup`, two service accounts, custom roles | Backups of the world disk when it changed, retention, restore |
| | `google_storage_bucket.world_exports` | Private bucket for world .zip downloads; objects deleted after a day |
| | `google_compute_network.minecraft` + subnet | Dedicated VPC with no default rules: only the two firewall rules below let traffic in (no open SSH/RDP, no ping) |
| | `google_compute_firewall.*` | Game port open; SSH only from IAP's range. RCON is never opened |
| `page.tf` | `google_cloudfunctions2_function.page` + secrets + service account | The start page (a 2nd-gen function = a Cloud Run service) |
| `map.tf` | `google_storage_bucket.map`, `google_service_account.vm`, two bucket-level grants, act-as grants | Private bucket for the web map: the VM writes it, the start page reads it. The three functions that change the VM may act as its account, which Compute Engine requires |
| `budget.tf` | `google_billing_budget.minecraft`, Pub/Sub topic, `google_cloudfunctions2_function.budget_stop` | Alerts at 50/90%; at 100% the VM is force-stopped |
| `main.tf` | providers, GCS backend, API enablement | |

On the VM, the startup script (`scripts/startup.sh.tftpl`) runs on **every boot** and is idempotent:

1. It installs and starts the **mc-autooff** watcher (`scripts/autooff.sh`).
2. It mounts the world disk, formatting it only if it's blank.
3. It installs Docker on first boot.
4. It regenerates `compose.yml` from your Terraform variables.
5. It runs `docker compose up -d`.
6. It **arms** auto-off.

The shutdown script stops the container cleanly so the world is saved on every power-off,
including Spot preemption.

### Auto-off in detail

- The itzg image's `ENABLE_AUTOSTOP` stops the server when nobody is online. Its first timer
  (`autostop_init_minutes`, 30) starts only once the server is listening, so a long Forge install
  doesn't count against it.
- When the container has exited cleanly and stayed down for 2 minutes, mc-autooff runs
  `systemctl poweroff`, and the VM ends up `TERMINATED` (no compute billing).
- **Map update first.** If players were online this session, the VM redraws the web map before that
  power-off. The update is killed after `map_render_minutes` (10), finished or not, so the VM powers
  off that much later at the latest (plus about a minute of clean-up). Only this clean-stop path waits; the safety nets below, a stop from
  the page and the budget switch never do. See [Web map](#web-map).
- **No loops and no early power-offs:**
  - Auto-off is armed through a marker in `/run`, which is empty on every boot. The startup script creates
    it only after this boot's container is up, so the exited container left over from the previous
    session can't trigger a power-off.
  - Nothing restarts the VM after a power-off except the start page.
- **Safety net:** if the container hasn't run for 30 minutes for any reason (failed startup, crash
  loop), the VM powers off anyway.
- **Hung server:** if the container is running but the server hasn't answered a status ping for 60
  minutes (a stuck Forge install, a frozen server), the VM powers off. Autostop never starts counting
  in that state, so this rule covers it.
- The watcher is also enabled at boot, as a backstop in case the startup script never runs.
- **Hold it for maintenance:** `sudo touch /mnt/world/data/.skip-stop` (this also pauses autostop).
  Remove the file when you're done.

## Setup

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

./scripts/tf.sh output -raw start_link   # share with friends
./scripts/tf.sh output -raw owner_link   # keep to yourself
```

`apply` creates the VM running, so the first boot (Docker and Forge install, world generation)
starts right away. It powers off by itself 30 minutes after the server is up if nobody joins. To
watch it, run `$(./scripts/tf.sh output -raw logs_cmd)`.

Nothing in this repo contains your project ID, billing account, usernames, e-mail addresses,
tokens or IPs. They live only in `terraform.tfvars`, `backend.hcl` (both gitignored), state and
Secret Manager.

### 4. Owner sign-in (Google)

Owner tools need **two things**: the owner link *and* a Google sign-in with an account listed in
`owner_emails`. The owner link on its own behaves exactly like the friend link, so a leaked or
forwarded owner link can't stop the server, change worlds or players, or override the budget lock.
**Until this step is done, Owner tools are off for everyone** (`./scripts/tf.sh output owner_signin`
says which). Friend links never need a Google account, and load nothing from Google unless someone
presses **Moderator sign-in** (see [Moderators](#5-moderators-optional)).

Google sign-in needs an OAuth client ID, which can only be created in the console (there is no
Terraform resource for it in a personal project). Do this once, in the same project, signed in to
the console with your personal account:

1. Get the page's address: `./scripts/tf.sh output -raw start_page`
   (looks like `https://mc-start-page-xxxxxxxx-uw.a.run.app`).
2. Open **Google Auth Platform** (console menu › APIs & Services › OAuth consent screen). If it asks
   you to get started: app name (anything, e.g. "Minecraft start page"), your e-mail as support and
   contact address, audience **External**. Leave the app in **Testing** and add your own Google
   account under **Audience › Test users**. No logo, no extra scopes, no verification needed.
3. **Clients › Create client**: application type **Web application**, any name. Under **Authorized
   JavaScript origins** add the address from step 1 exactly (`https://…run.app`, no path, no trailing
   slash). Leave redirect URIs empty. Create it and copy the **Client ID** (it ends in
   `.apps.googleusercontent.com`). You don't need the client secret; don't download or save it.
4. In `terraform.tfvars` (gitignored; never commit these):
   ```hcl
   owner_emails           = ["you@gmail.com"]
   google_oauth_client_id = "123456789012-xxxxxxxx.apps.googleusercontent.com"
   ```
   then `./scripts/tf.sh apply`.
5. Open the owner link. Under the menu there is now a **Sign in with Google** button; sign in with
   the account from `owner_emails` and Owner tools appear. Google can take a few minutes (sometimes
   longer) to accept a new origin; until then the button doesn't show and the page says so.

A sign-in lasts about an hour (that's how long Google's ID token is valid) and is kept for the
browser tab only; after that the page asks you to sign in again. On the owner link the page takes
the key out of the address bar once it has read it (it stays in that tab), so keep the link itself
somewhere safe rather than copying it back from the browser. **Sign out** is at the bottom of Owner tools. To give someone else the full owner role, add their
address to `owner_emails` (and to the test users), apply, and give them the owner link. To let
someone help without that much power, make them a moderator instead:

### 5. Moderators (optional)

A moderator is a helper who signs in with their own Google account. They never get the owner link.

| | Friend | Moderator | Owner |
|---|---|---|---|
| See status and address, start the server | yes (rate limited) | yes | yes |
| Stop the server | | yes | yes |
| Players: add someone to the allowlist, remove an ordinary player | | yes | yes |
| Operators: make or unmake one; remove an operator or the owner's own player | | | yes |
| Switch worlds (with the 30-second chat countdown) | only if `friends_can_switch_worlds` | yes | yes |
| Logs and Activity | | yes | yes |
| Backups: see the list, **Back up now** | | yes | yes |
| Create or delete worlds, world sizes and seeds | | | yes |
| Backups: restore one, download a world (.zip) | | | yes |
| Budget: see spend, start past the budget lock | | | yes |
| See who the moderators are | | | yes |

Nobody can change roles on the page: owners and moderators are set only in `terraform.tfvars`.
Owner tools › **Roles** shows the moderator list, read only.

**Operators are yours to hand out.** In Minecraft an operator has full control in the game: they
can make other operators, turn the allowlist off, stop the server and wreck a world. So only the
owner can make or unmake operators on the page, and a moderator can't remove an operator, or your
own player, from the allowlist. Set `owner_minecraft_name = "YourName"` in tfvars so your own
entry is protected even when you are not an operator. A moderator who *is* an operator in the game
(because you made them one) has those in-game powers whatever the page allows.

**Add a moderator** (you need [Owner sign-in](#4-owner-sign-in-google) working first):

1. Ask for the e-mail address of their Google account.
2. While the sign-in app is still in **Testing** (it is, unless you published it): in the console
   go to **Google Auth Platform › Audience › Test users › Add users**, add that address and save.
   Without this, Google refuses their sign-in with "access blocked".
3. In `terraform.tfvars` (never committed):
   ```hcl
   moderator_emails = ["their-address@gmail.com"]
   ```
4. `./scripts/tf.sh apply`
5. They open the **normal start link** (the one all friends have), press **Moderator sign-in**
   under the menu and sign in with Google. The button changes to **Mod tools**.

**Remove a moderator:**

1. Take the address out of `moderator_emails` and apply. It takes effect with the new revision
   (within a minute); every request is checked against the current list, so there is no session to
   revoke.
2. Open Owner tools › **Players** and look through the list: remove anyone they added that you
   don't want, and if you had made them an operator, press **OP** to take that away (and remove
   them from the allowlist if they shouldn't play at all). Operator rights are separate from the
   moderator role and stay until you remove them.
3. Optional: remove them from the test users in the console.

If an address is in both lists it counts as an owner address. Friends can tell that the server has
moderators (the start page shows Moderator sign-in), but not who they are.

### Fixed server name (optional, DuckDNS)

The VM gets a new IP every start. With a free [DuckDNS](https://www.duckdns.org) name, friends can
save `myserver.duckdns.org` in Minecraft once instead of copying a new address each time.

- **Updates:** when the page sees a new IP after a start, it points every configured name at it with
  one HTTPS request to DuckDNS. The request runs during the page's own status checks, with short
  timeouts and at most one try per check. If it fails, the page retries after 2, 4, 8, 16 and 32 s,
  then every 5 minutes. Starting the server never waits for it.
- **What friends see:** once DuckDNS has the new IP, the page shows the name as the address to copy,
  with the raw IP as a small fallback; until then it shows the IP. DNS caches can keep the old
  address for about a minute, and the IP line covers that. *How to join* tells friends to save the
  name only once an update has actually worked.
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
   an unreadable secret, or DuckDNS answered KO), the owner link shows why on the title screen while
   the server runs.

To rotate the token, regenerate it at duckdns.org and repeat step 3. The page picks up the new one
within 10 minutes. To turn the feature off, set `duckdns_domains = []` and apply. That also deletes
the `mc-duckdns-token` secret and the token in it, so turning it back on means repeating step 3.

## Day-to-day

| Task | How |
|---|---|
| **Start** | the start link (or owner link) |
| **Stop now** | owner link (signed in) › Stop. Otherwise just leave it: it powers off by itself |
| Current address | the start page, or `$(./scripts/tf.sh output -raw address_cmd)` |
| **Add a friend** | owner link › Owner tools › Players › add their username, then send them the start link. Applies immediately if the server is running, and at every start |
| **Make someone an operator** | owner link › Owner tools › Players › **OP** |
| **New world / switch / delete** | owner link › Owner tools › Worlds or New world. Deleting needs the name typed again; the disk is backed up first, so a restore can bring a world back |
| **Back up now / restore / download the world** | owner link › Owner tools › Backups. In game, an operator can type `!backup` in chat |
| **Add a mod** | start the server. `gcloud compute scp --tunnel-through-iap --zone us-west1-a --configuration personal mod.jar minecraft-server-instance:/tmp`, then on the VM: `sudo mv /tmp/*.jar /mnt/world/mods/ && sudo docker restart mc`. Friends need the same mods (and Forge version) in their client |
| Shell on the VM | `$(./scripts/tf.sh output -raw ssh_cmd)` |
| Server console (`/say`, `/time`, …) | on the VM: `sudo docker exec -it mc rcon-cli`. Use the start page for the allowlist and ops: it is what the server reloads at each start |
| Settings agent log | on the VM: `journalctl -u mc-agent` (world switches, player changes, deletions) |
| Change version, memory or settings | edit `terraform.tfvars`, run `./scripts/tf.sh apply`, then start the VM again (the startup script reruns on boot) |
| Upgrade the server image | pick a newer dated tag (e.g. `2027.1.0-java17`) and its digest from Docker Hub, set `mc_image = "itzg/minecraft-server:TAG@sha256:DIGEST"`, then apply and start. Snapshot first |
| Snapshot from the CLI | `gcloud compute disks snapshot minecraft-world --zone us-west1-a --configuration personal` (not listed on the page and never pruned: only `mc-world-*` snapshots labelled `mc-backup=world` are) |
| Rotate the start link | `./scripts/tf.sh apply -replace=random_password.start_token`, then share the new link. The page rolls out a new revision with the new secret version, and the old link stops working |
| Always use standard VMs | `spot = false` in tfvars, then apply. The page applies it on the next start |
| Remove the VM, keep the world | `./scripts/tf.sh destroy -target=google_compute_instance.minecraft_server_instance` |
| Delete everything | snapshot first, remove `prevent_destroy` from `google_compute_disk.world`, then `./scripts/tf.sh destroy`. Custom IAM role IDs stay reserved for about 7–37 days after deletion |

**Budget lock:** when spend reaches `budget_amount`, the budget function:
1. stops the VM;
2. **closes the start page to everyone, owner included** (it removes the `allUsers` invoker, so
   both links get Google's 403 and anonymous traffic stops costing anything);
3. labels the VM `mc-budget-lock=true`.

Each step is attempted even if an earlier one fails, and failures are logged. Budget notifications
arrive several times a day, so a failed step is retried by the next one.

**Getting back in:**
- **Wait for the new month.** The first notification under budget reopens the page and lifts the
  lock by itself.
- **Raise the budget:** set a higher `budget_amount` and run `./scripts/tf.sh apply`. The apply
  restores the page's public access and the budget goes up, so the next notification (now under
  budget) clears the label too. In the meantime, the label makes the start link refuse to start the
  VM, but the signed-in owner can start it (and that clears the label).
- An apply **without** raising the budget also reopens the page, but the next notification (within
  hours) closes it again.
- From the CLI, `$(./scripts/tf.sh output -raw start_cmd)` always works for you.

## Backups

Backups are **snapshots of the whole world disk** (every world, the allowlist files, mods' data),
taken **only when the world changed**.

**How "changed" is known.** The VM agent keeps a *change marker*: the time it last saw a player
online (checked every minute), a player join in the server log, or a world it switched, created or
deleted. It's stored on the world disk (`/mnt/world/.mc-backup-marker`) and reported in the guest
attribute `mc/backup`. A server that ran with nobody on it hasn't changed. (The server rewrites
`level.dat` at every autosave whether or not anyone is on, so its timestamp isn't used.)

**When a backup is taken** (each shows its reason in the list):

| Reason | When |
|---|---|
| `hourly` | The server is running, the marker moved since the last backup, and the last backup is at least `backup_interval_minutes` (60) old |
| `shutdown` | The VM is off and the marker moved since the last backup taken while off. Exact: the server saved and stopped first |
| `pre-switch`, `pre-delete` | Before a world switch or create, and before a world delete, unless nothing changed since the last backup. A delete is refused if this backup can't be taken; a switch goes ahead and says so |
| `manual` | **Back up now** (at most one a minute) |
| `chat` | An operator typed exactly `!backup` in game chat: at most one per 10 minutes. The server answers in chat with a fixed message and the snapshot follows within 5 minutes |
| `pre-restore` | The current disk, just before a restore replaces it |

Backups taken while the server runs are crash-consistent and at most one autosave (5 minutes)
behind; `!backup` and the .zip flush the world to disk first. `shutdown` and `pre-restore` ones are exact.

**How it runs.** Cloud Scheduler calls the `mc-backup` function every 5 minutes
(`backup_check_schedule`). That is a *check*, not a backup: it reads the VM's status and marker,
takes a backup only if one of the rules above says so, and prunes. The check is frequent because
the VM can't call anything itself (its only service account, the web map's, can write map tiles and
nothing else): the function has to come and look,
both to catch the last marker before a shutdown wipes the guest attributes (it keeps it as the
label `mc-seen-chg` on the disk) and to answer `!backup` promptly. The owner's Stop also has it
look first. One gap remains: if the VM is preempted within 5 minutes of the first change of a
session, that session's shutdown backup is skipped (the next session's backups cover it).

**Retention** (variables; pruned by the same function, at most 20 deletions a run):
every backup for `backup_keep_hours` (48), except that of the ones asked for with `!backup` only
the 12 newest count as recent; the last backup of each UTC day for `backup_keep_days`
(14); the last of each ISO week for `backup_keep_weeks` (8). The two newest backups are always
kept, however old, so an idle server never ends up with none. A snapshot that failed or never
finished doesn't count for any of this and is deleted after a day. Only snapshots named `mc-world-*`,
labelled `mc-backup=world` and made from this disk are ever listed, restored or deleted.

**Restore** (Owner tools › Backups › pick one › Restore…, then type the current world's name).
It replaces the **whole disk**, so every world goes back to that moment:

1. The request is recorded on the chosen snapshot and the VM is asked to stop (the world is saved).
2. Once the VM is off, the current disk is snapshotted (`pre-restore`).
3. Only when that snapshot is READY: the disk is detached, deleted, recreated under the same name
   from the chosen snapshot, and attached again.

Each step checks what is really there, so a timeout or crash resumes at the next check; a restore
that hasn't started within 2 hours is dropped with the disk untouched. **Nobody can start the
server while a restore runs** (not friends, not the owner; world switches and creates are refused
too): the page labels the VM `mc-restore` before it asks for the restore, every start attempt
while that label is there checks with the backup function, and the label comes off once the
restore is over. If the backup function can't be reached, starts stay refused. A detached world
disk refuses starts as well. It takes a few minutes; then press Start. To undo a
restore, restore the `pre-restore` backup. Pending world deletions are cancelled by a restore (or
they'd delete the restored world again); a world that's back on disk but no longer in the list
shows up under Worlds and can be switched to. Don't run `terraform apply` while a restore is running.

**Download world (.zip).** Works while the server is running: the page signs a 30-minute upload URL
for one object in the private exports bucket and puts it in the VM's `mc-export` metadata. The
agent turns autosave off, flushes, zips the current world (and its `_nether`/`_the_end` folders)
onto the world disk, turns autosave back on, and uploads to that URL. The page then gives the owner
a download link that works for 10 minutes. Links are given for 24 hours after the request; the
bucket's lifecycle rule then deletes the .zip, which Cloud Storage does within about a day more
(so the file exists for 24 to 48 hours). It needs free disk space about the size of the world, and
is capped at `export_max_gb` (20). Zipping runs beside the agent's other work, so settings changes
and world switches don't wait for it.

The upload URL is readable by anything that can read the VM's metadata: the server process and
its mods (through the metadata server) and anyone with `compute.instances.get` on the VM. It is
kept narrow for that reason: one object name, create only (a second upload to the same name is
refused), a signed size limit, 30 minutes, and the page removes it from the metadata when the
.zip is fetched. The worst it allows is one upload of up to `export_max_gb` in place of the real
.zip, by something that could already change the world itself.

**What is granted** (`backup.tf`; backups give the VM no service account or permission of its own):

| Identity | Permission | Scope |
|---|---|---|
| `mc-backup` (the function) | get, getGuestAttributes, stop, detachDisk, attachDisk | the one VM (instance-level IAM) |
| | disks: get, createSnapshot, setLabels, use, delete | the world disk only, by name (IAM condition; a policy on the disk itself would be lost when a restore recreates it) |
| | snapshots: get, setLabels, delete, useReadOnly | snapshots named `mc-world-*` only (IAM condition) |
| | snapshots.list, snapshots.create, disks.create, zoneOperations.get | project. Compute checks listing and creation on the project, so these can't be narrowed; they can't read, change or delete anything that exists |
| `mc-backup-scheduler` | invoke the backup function | that one Cloud Run service |
| `mc-start-page` (new) | invoke the backup function | that one Cloud Run service |
| | objects: create, get | the `exports/` prefix of the exports bucket (IAM condition); no list, delete or overwrite |
| | signBlob | its own service account only (to sign the two URLs; no key file exists) |

The page itself has no snapshot or disk permission. It can only ask the function, which validates
every request and always backs the current disk up before replacing it.

**After the first apply, check once:** press **Back up now** and see the backup appear; then look
at the `mc-backup` function's logs after a day for a failed prune. The two name-scoped grants are
IAM conditions that these tests can't exercise; if Google rejects one, the log says which call got
a 403.

## Web map

**World map** on the start page opens [BlueMap](https://bluemap.bluecolored.de/)'s viewer: a 3D map of
the world you can fly around, plus the Nether and the End once someone has been there. It needs no
mod (the server can stay vanilla) and no running server.

How it gets there:

1. **Change marker.** When someone joins (the agent sees it in the server log, so even a short
   visit counts) and while anyone is online, the VM's agent leaves an empty file named after the
   world in `/mnt/world/mc-agent/changed/`. Nobody online for a whole session means no marker and no
   map work at all.
2. **Render at shutdown.** After the server has stopped by itself and before the VM powers off,
   `mc-agent map` runs the BlueMap **CLI** for the marked worlds. BlueMap redraws only the regions
   that changed, so after the first time this usually takes well under a minute. The first render of
   a large world can take longer than the time box (`map_render_minutes`, 10); it then stops and
   carries on after the next session, and the map shows what is done so far.
3. **Upload.** The result is copied to a private bucket. The marker is removed once the render and
   the upload have both finished.
4. **View.** The start page serves the viewer and the tiles under `/map/` to anyone holding the
   friend or owner link. Friends and moderators see the current world (all worlds if
   `friends_can_switch_worlds = true`); the signed-in owner sees every world. A deleted world's map is removed
   at the next update.

Things to know:

- **A stop from the page, the budget switch or a Spot preemption doesn't wait for a render.** The
  marker stays, so the map catches up the next time the server stops by itself.
- While the map is being drawn the page says **UPDATING MAP**. The VM is still on, so Start only
  answers "already running"; the server can be started again once the VM has powered off
  (`map_render_minutes` later at the latest). Switching worlds from the page during the update
  stops the render and starts the server at once; the map catches up after that session.
- **Java.** BlueMap 5.31 needs Java 25, whatever Java your Minecraft version uses, and reads worlds
  from Minecraft 1.13.2 to 26.4.1. So the render doesn't use `mc_image`: it runs in its own small
  Java runtime image, `map_java_image` (a digest-pinned `eclipse-temurin:25-jre` by default), which
  the VM pulls once. The map works the same with a `java17`, `java21` or `java25` server image.
- **Mojang's files.** To draw blocks, BlueMap downloads the Minecraft client jar from Mojang onto
  the VM. `map_enabled = true` means you accept [Mojang's EULA](https://account.mojang.com/documents/minecraft_eula)
  for that, as you already do for the server. Nothing of Mojang's is in this repository. The map's
  tiles and its texture file are made from that jar; they are stored in your private bucket and
  shown only to people who hold one of your links, the same people the server itself is for. If you
  would rather not serve them at all, set `map_enabled = false`.
- **Disk.** The map lives on the world disk (`/mnt/world/map`) and takes roughly as much space again
  as the regions it shows (so it is part of the disk's backups too, and a restore brings back the
  map of that moment until the next update). It can't fill that disk: while BlueMap runs, the agent looks at the disk
  every few seconds and stops the render once the map takes more than `map_max_gb` (5) or the disk
  has less than 2 GB free. The log then says which; raise `map_max_gb` or `world_disk_gb`.
- **Using the map.** Drag to move, scroll to zoom, right-drag to tilt. The person icon is
  free-flight: it takes over the mouse and goes full screen, and **Esc** gives the mouse back (the
  page says so while it is held). **Back to start page** is at the bottom left.
- **One tab at a time is smooth.** The page handles up to 18 tile requests at once, enough for one
  map tab; with several tabs loading at the same moment some tiles may stay blank until you move
  the view. Status and Start always keep their own room.
- **Sessions.** Opening the map gives the browser a 12-hour pass for it. It ends early only when the
  link's key is rotated: a friend keeps the map of the world that was current when they opened it,
  even after a world switch, and removing an account from `owner_emails` doesn't end a map session
  that account already has.
- **No live players or markers.** The map is a snapshot. Player positions are never uploaded.
- **The bucket** has no size limit of its own. What bounds it is what the VM can upload: the map's
  size limit above, at most 400,000 files of at most 24 MB, and the time box.
- **Turn it off** with `map_enabled = false`: no bucket, no VM service account, no button.
- **Redraw by hand:** `sudo touch /mnt/world/mc-agent/changed/<world>` on the VM; it renders at the
  next automatic stop. To start a world's map from scratch, also delete `/mnt/world/map/web/maps/<world>*`.
- **Upgrade BlueMap:** set `VERSION` and `ZIP_SHA256` in `scripts/vendor-bluemap.py` and
  `bluemap_version` / `bluemap_cli_sha256` in `variables.tf` (the checksums are on the
  [release page](https://github.com/BlueMap-Minecraft/BlueMap/releases)), run the script, and update
  the two asset names in `functions/map/index.html`. A test checks the versions agree, and CI
  downloads the release and compares it with the vendored files and the CLI checksum
  (`scripts/vendor-bluemap.py --upstream`). If the new BlueMap needs a newer Java, update
  `map_java_image` too.

## Cost

Rough us-west1 list prices; Spot prices move. Check the [pricing calculator](https://cloud.google.com/products/calculator).

| | ~40 h of play / month | Stopped all month |
|---|---|---|
| e2-standard-2 **Spot** (~$0.02–0.03/h) | ~$1.00 | $0 |
| Ephemeral IP while running (Spot: $0.0025/h) | ~$0.10 | $0 |
| 10 GB pd-standard boot disk | ~$0.40 | ~$0.40 |
| 20 GB pd-balanced world disk | ~$2.00 | ~$2.00 |
| Backups (incremental snapshots: 48 h + 14 daily + 8 weekly) | ~$0.15–0.40 | ~$0.10–0.30 |
| Egress (a few players) | ~$0.10–0.50 | $0 |
| Start page, budget and backup functions, Cloud Scheduler (1 job), Secret Manager, Pub/Sub | $0 (free tier) | $0 |
| World .zip downloads (stored ≤ 1 day; egress ~$0.12/GB) | ~$0.25 per 2 GB download | $0 |
| Web map: bucket (a few hundred MB), up to 10 min of VM per session, viewing | ~$0.05–0.20 | ~$0.01 |
| **Total** | **~$3–4.50** | **~$2.50** |

The map's first upload of a large world is tens of thousands of small files, about $0.10–0.30 once
in storage operations; later sessions upload only what changed. Looking at the map costs start-page
instance time while tiles load (nothing while the tab is idle), normally within the free tier.

**Worst case for the public page.** Only people with the link know its URL. Still, someone who has it
could flood it. The page runs at most 1 instance (1 vCPU, 512 MB), and bad requests get a cheap 404 before
any Google API call. The costs beyond the free tier (2M requests, 180k vCPU-s and 360k GiB-s a month) are:
- **Instance time:** about $0.08 an hour, or $2.20 a day, while kept 100% busy.
- **Requests:** $0.40 per million. At a few hundred 404s a second, that's about $10–17 a day.

So a sustained flood costs roughly **$15–20 a day**. The budget (alerts at 50% and 90%) catches it, and at
100% the page is closed to the public. Budget notifications can lag by up to about a day, so the worst
month is about `budget_amount` plus one day of flood. The budget counts the whole project, not just the VM.

The budget is measured after credits (free-trial credits included), so while credits cover the
spend, the kill switch doesn't fire.

A session that falls back to a standard VM costs about $0.07/h instead of ~$0.025/h. Forgetting
the server is impossible: it powers off by itself, and the budget kill switch backs that up.
The function images go to the stack's own Artifact Registry repository. A cleanup policy keeps
the 2 newest builds, so storage stays within or near its free 0.5 GB.

## Security model

- **Two secret links, and a Google sign-in for the owner and moderators.** The start link can view status and
  start the server (and switch worlds only if `friends_can_switch_worlds = true`). The owner link
  **plus a Google sign-in by an account in `owner_emails`** can also stop it, start it despite the
  budget-lock label, and manage worlds and players. Every owner-only action and every owner-only
  field (worlds, seeds, disk, players, budget) is checked **on the server**: one function
  (`caller_role` in `functions/main.py`) decides who the caller is, and one table (`PERMS`) says
  what each role may do; the start link's status response never contains them.
  That only applies while the page is reachable: over budget, the page is closed to both links
  (see Budget lock).
  - **The owner link alone is a friend link**: same answers, same limits, no owner data. So is the
    owner link with an expired sign-in, another Google account, or when sign-in isn't configured
    (`owner_emails` or `google_oauth_client_id` empty): it fails closed, never back to "key only".
  - The page gets a Google **ID token** from Google Identity Services and sends it with each
    request. The server verifies it every time: Google's RS256 signature (certificates fetched from
    Google and cached for an hour), audience = your client ID, issuer = Google, not expired,
    `email_verified`, and the e-mail in `owner_emails` (or `moderator_emails`). An ID token is
    never looked at without a valid key, and with the friend key only while there are moderators.
    Owner addresses are never sent to the browser or logged; the moderator list is sent only to
    the signed-in owner (Owner tools › Roles).
  - **Moderators** are either key plus a Google sign-in by an account in `moderator_emails`
    ([what they can do](#5-moderators-optional)). The owner key never lifts a moderator to owner,
    and an owner account with only the friend key is a moderator: owner always needs both.
    Operator changes are owner-only (an operator has full in-game control), and a moderator can't
    remove an operator or the owner's own player (`owner_minecraft_name`). A
    permission that isn't in the table is refused for everyone, and the page only *hides* what a
    role can't do; the server refuses it regardless. A test checks every route against every role.
  - The token is an identity proof only (no access to your Google account), is valid for about an
    hour, and is kept in the tab's `sessionStorage`. There is no server session or cookie.
  - Google's script is loaded only on the owner link, or on the friend link after a visitor
    presses Moderator sign-in (shown only while there are moderators). With sign-in configured, the CSP adds
    exactly the four sources Google documents (`https://accounts.google.com/gsi/client`,
    `/gsi/style`, `/gsi/` for requests and its button frame); the page itself then sends its origin
    (never a path) as referrer so Google can check the site, and allows Google's pop-up to answer.
    Inline script and style stay blocked, Google's included. (The CSP is the same for both links,
    because the server can't tell them apart when it sends the page; friend pages just never use
    the Google sources.)
  - **Google's script is third-party code running in the page** (owner link only). Before it is
    added, the page removes the key from the address bar (and keeps it for the tab, so a reload
    still works), so the key is never part of a URL or referrer that script could pass on. If the
    address can't be cleared, the script isn't loaded. That stops accidental disclosure; code
    running in the page could still read the key on purpose, which is why the key alone no longer
    makes anyone the owner. Bookmark the owner link from Terraform's output, not from the address
    bar after opening it.
  - If you lose access to the Google account, change `owner_emails` and apply; gcloud
    (`start_cmd`/`stop_cmd` outputs) never depends on the page.
  - Both tokens are 32 random characters, generated by Terraform (or supplied by you in tfvars), stored in
    **Secret Manager**, and read by the function at runtime.
  - Terraform shows them only as sensitive outputs.
  - The token sits in the URL **fragment** (`#k=…`), which browsers never send to the server, so it
    doesn't end up in request logs. The page passes it in a header instead.
  - A missing or wrong token gets the same 404 as an unknown path. The page sets `no-referrer`,
    `no-store` and a strict CSP: scripts, styles, fonts, images and requests only from the page
    itself (plus `data:` images drawn on its own canvas, and the Google sign-in sources above), no
    inline script or style, no framing. All text from the server is set with `textContent`. Static files (page, scripts,
    textures, font) come from a fixed list read at deploy time; nothing else is served.
  - Request bodies are capped at 4 KB, and every field is checked against a strict pattern (world
    names `a-z0-9-`, usernames `A-Za-z0-9_` 3–16, seeds digits or `A-Za-z0-9_-`).
- **Rate limiting.** The start link allows one start per 5 minutes, based on the VM's own
  `lastStartTimestamp`, so that limit holds even across cold starts. There's also a cap of 4 starts an
  hour, but it lives in memory (one function instance), so it resets whenever the function scales
  to zero. Treat it as a soft limit. Starting a running server is a no-op. Worst case, someone
  with the link keeps the server running until the budget stops it.
- **Backups.**
  - The backup function has no public invoker: only Cloud Scheduler's and the page's service
    accounts can call it, and it accepts four fixed actions with strictly matched arguments.
  - Backup actions on the page (list, back up now, restore, download) are owner-only: the owner
    key **and** the Google sign-in, through the same check as every other owner action
    (`caller_role`, then `is_owner` / `owner_only`, in `functions/main.py`).
  - What the function returns is re-validated by the page, and errors reach the browser only as
    fixed text. The agent reports .zip progress as fixed codes.
  - `!backup` must be the whole chat message, on a line the server itself wrote for that sender
    (the vanilla, Forge, Fabric, NeoForge and Paper log formats), and the sender must be an
    operator in the page's list. Replies are two fixed sentences. A plugin that rewrites chat
    lines (nicknames, prefixes) makes it not match. The log is opened without following
    symlinks and only if it is a regular file, since the server owns that folder.
  - The agent uploads only to an `https://storage.googleapis.com/<bucket>/exports/….zip` signed URL
    that carries the request's ID; anything else in `mc-export` is ignored. The upload link never
    reaches a browser, and the size is capped by a signed header. It can write that one object
    once and nothing else; see Backups for who can read it during its 30 minutes.
  - The agent's new commands are fixed too: `save-off`, `save-all flush`, `save-on`.
- **Least privilege.**
  - The start page's service account has a custom role bound **on that one instance**: get, start, stop,
    setScheduling (Spot fallback), setLabels (budget lock), **setMetadata** (world and player
    settings) and getGuestAttributes (the VM's progress report).
  - **setMetadata is powerful.** It can change any metadata key, including `startup-script`, so
    whoever controls the start page's service account can effectively run code as root on the VM.
    The page only ever rewrites its own `mc-config` key (with the metadata fingerprint, so it never
    overwrites a concurrent change), the VM's own service account can only write the map bucket, and the
    budget is the backstop. Treat the page's identity, its source and Terraform state as VM-admin.
  - **The page, the backup function and the budget function may act as the VM's service account**
    (`roles/iam.serviceAccountUser`, granted on that one account, not the project; only with the
    web map on). Compute Engine requires this of anyone who changes a VM that runs as a service
    account. The page needs it for certain (it sets the VM's metadata and starts it). For the
    backup function (stop, swap the world disk in a restore) and the budget function (stop, label)
    Google's documentation isn't clear, and a restore failing halfway or a kill switch that can't
    stop the VM would be much worse than an unneeded grant. It adds nothing usable: "act as" only
    matters together with a permission that makes something run as the account. The page already
    has one (it is root-equivalent on the VM, and root on the VM can use the account anyway), the
    other two have none, and the account itself can only write map tiles. The alternative, no VM
    account and the page signing upload URLs as it does for the one world .zip, would put write
    access to the map bucket on the internet-facing function, for tens of thousands of files, at a
    moment (the VM shutting down) when nobody may have the page open.
  - Its only project-level permission is `compute.zoneOperations.get`, so it can see whether its own start
    succeeded. Operations can't have their own IAM policy.
  - The budget function's account gets get, stop and setLabels on the instance, plus read/change of
    the IAM policy on the start page's service only, so it can close and reopen the page.
  - The VM's service account exists only for the web map. Its one grant is a custom role
    (list, create, get, delete objects) **on the map bucket**, and its token is scoped to Cloud
    Storage. With `map_enabled = false` the VM has no service account at all.
- **Minecraft.**
  - Whitelist is enforced, and `online-mode=true` lets in only authenticated accounts. Both are merged
    after `extra_env`, so it can't turn them off.
  - `hide-online-players=true` and query are off. The IP changes every start, and `mc_port` lets you move
    off 25565, which most scanners probe.
  - The status ping itself stays on, because autostop counts players through it. With
    `enable-status=false` the server would never auto-stop.
  - RCON runs only inside the container. Its port is never published by Docker or opened in the firewall.
  - **World and player settings** go from the page to the VM as JSON in the `mc-config` metadata
    key. On the VM, `mc-agent` (scripts/mc-agent.py) validates everything again with the same rules
    (a test checks they match) and only ever runs fixed commands without a shell: `docker compose
    stop/up` and `rcon-cli` with `say`, `whitelist add/remove`, `op` or `deop`. It deletes only a
    real world folder (with `level.dat`, not a symlink, not a server folder like `config` or `mods`)
    that isn't the current world. It reports progress through the guest attribute `mc/state`; the
    page reads it at most every 10 s (Compute allows about 10 reads a minute).
  - **Usage stats** come from the server log (`/mnt/world/data/logs/latest.log`), which the container
    writes, so the agent treats it as untrusted. Only whole lines that are exactly a server-thread
    "`<name> joined the game`" or "`<name> left the game`" count (chat can't produce such a line), and
    only the name (same rule as the allowlist) and the word joined/left are taken from them. Times
    are the agent's own clock (play time is added every 20 s while someone is online, so a session's
    length is good to about 10 s at each end). The log folder and file are never followed through
    a symlink. A session ends on a "left" line or when the server container restarts; the server's
    midnight log rollover doesn't end it (the agent finishes reading the rolled-over file first). The agent keeps a small ledger in `/mnt/world/mc-stats.json` (root
    only, outside the container's `/data`; at most 200 players, 45 days of daily totals) and
    reports a summary of at most 12 kB in the guest attribute `mc/stats`. The page reads `mc/state`
    and `mc/stats` in the same single call, validates every name and number again, and shows them
    with `textContent`. Deleting `mc-stats.json` resets the stats.
  - **Log viewer.** The VM's only service account (for the web map; none with `map_enabled = false`)
    can write map tiles and nothing else, and widening it just for this would weaken that. Instead the agent publishes the log tail in one guest attribute
    (`mclog/tail`; a value may hold up to 256 KiB, the agent keeps it under 200 kB), and the page
    reads it with the permission it already has (`compute.instances.getGuestAttributes` on this one
    VM). No new IAM. While the owner has the viewer open, the page's one guest read per 10 s fetches
    all namespaces (`queryPath=`, checked against the live API) instead of just `mc/`, so the read rate doesn't go up. Lines are cleaned on the VM
    and again on the page: escape sequences and control characters (including text-direction
    marks) removed, IP addresses replaced with `[ip]`, 300 characters a line, 700 lines and 200 kB
    at most; rows with an unknown source or level are dropped. The page shows them with
    `textContent` only. `/api/logs` is GET-only and owner-only. The log does include players' chat.
    The "page" lines are the function's own last 50 warnings and errors, kept in memory; reading
    them back from Cloud Logging would need a project-level logging role, so that was left out.
  - While it switches worlds, the agent holds off the auto-off watcher with `/run/mc-agent.busy`,
    honoured for at most 15 minutes.
  - The VM sits in a dedicated VPC. Its only ingress rules are the game port and SSH from IAP's
    range (`35.235.240.0/20`), so SSH works only through IAP (with OS Login), and the VM doesn't
    answer ping.
  - The start page runs at most one instance but serves 8 requests at a time (24 with the web map
    on, of which map tiles may use at most 18), so a flood of bad requests, a slow start or an open
    map can't block status checks for everyone.
- **Web map.** The map adds one new trust boundary: files the VM wrote are shown in the browser,
  on the same origin as the start page. The page treats them like everything else the VM says.
  - **No code from the bucket.** The viewer's script, style and font are BlueMap's web app, vendored
    in `functions/map/` from the pinned release and served from the function's own source.
    From the bucket the page reads only names matching a strict pattern (a map's `settings.json`,
    `textures.json` and tiles) and sends them with fixed types: JSON, PNG or binary, never script,
    style or HTML, always with `nosniff`. A map's settings are rebuilt from validated numbers and its
    name is the page's own. Marker and player files (which could carry HTML or names) are never
    read: the page answers with an empty list.
  - **The strictest CSP.** `/map/` allows this origin only, without the Google sign-in sources the
    start page's own policy adds. The viewer's one inline
    style is replaced by a rule in our `shell.css`, and its live-update channel by a no-op in our
    `shell.js`, so an open map tab makes no requests while idle.
  - **A map session instead of the key.** BlueMap's loaders can't send the key header, so
    `POST /api/map/session` (which needs the key) hands out a cookie: an HMAC-signed, 12-hour
    session naming the role and the world that was current (the owner role needs the owner key and
    Google sign-in, as everywhere else; the owner key alone gets a friend's session). It is `HttpOnly`, `Secure`,
    `SameSite=Strict` and limited to `Path=/map`; it contains no key, unlocks only `GET /map/*`,
    and stops working when that role's key is rotated. Without a valid session every `/map` path
    answers the usual 404.
  - **On the VM** the BlueMap CLI is downloaded from the official GitHub release and used only if its
    SHA-256 matches `bluemap_cli_sha256` (checked again before every run). It runs as the world's
    unprivileged user in a read-only container with no capabilities, the world mounted read-only
    and its config and jar owned by root. The agent uploads only regular files (no symlinks) whose
    names match the same pattern the page serves.
  - **Containers can't reach the metadata server** (an iptables rule; DNS still works), so neither
    the game server nor the renderer can borrow the VM's token. This fails closed: a unit that
    Docker requires adds the rule before Docker starts at every boot, the startup script starts no
    container if the rule isn't there, and the agent checks it again before each render. If a
    container were compromised anyway, the most the token allows is changing map tiles and using
    bucket storage.
  - **A map problem stays a map problem.** Any failure talking to Cloud Storage (an error, a
    timeout, a dropped connection) is a 502 for that one tile or an older "updated" time on the
    button; the start page, status and Start don't depend on the bucket.
  - **What a compromised VM could still do to a viewer:** serve wrong map pictures, or tiles that
    are slow or heavy for the browser to unpack (they are sent as the VM compressed them, at most
    24 MB each). It can't run script in the page.
- **Supply chain.**
  - The BlueMap CLI (downloaded by the VM) and web app (vendored) are pinned by version and SHA-256,
    and the Java runtime that runs the CLI by image digest. CI downloads BlueMap's release and
    requires the vendored files to be exactly its files and the CLI checksum to be its checksum
    (`scripts/vendor-bluemap.py --upstream`), so a change to the vendored code can't pass by
    editing the checksum list beside it.
  - The game server image is pinned to an exact release and digest (`mc_image`); `mc-monitor`
    ships inside it.
  - The functions' Python dependencies are exact versions with hashes (`functions/requirements.txt`,
    generated from `requirements.in`), so pip installs in hash-checking mode.
  - Builds run as a dedicated `mc-functions-build` account. It can write logs, push to the stack's own
    repository, and read only the function-source buckets.
  - The Python runtime base image is Google-managed and auto-patched. It is deliberately not frozen,
    so it keeps getting security fixes.
  - CI actions are pinned by commit, and the gitleaks download is checksum-verified.
- **DuckDNS token (optional).** The owner adds it to Secret Manager by hand. Terraform only creates
  the empty secret and grants the page's service account access to that one secret, so the token is
  never in tfvars, state or the repo. The page reads it at runtime and checks that it looks like a
  DuckDNS token before using it. DuckDNS only accepts it in the URL of its update request, so the
  page never logs that URL or DuckDNS's reply, and masks the token in any error it prints. The token
  is never sent to the browser.
- **State contains the generated tokens** (and all resource details). It lives in a private,
  versioned GCS bucket in your project and is never committed. Anyone who can read the bucket can
  read the links.
- **CI** (`.github/workflows/terraform.yml`) has no cloud credentials. It runs `fmt`, `validate`,
  syntax checks, the unit tests (`python3 -m unittest discover -s tests`, with every Google API
  stubbed), the sign-in test again with the real pinned `google-auth` (tokens signed with a key
  made during the test) and a **gitleaks** scan of the full history.

### Applying from CI (optional, not set up)

If you ever want GitHub Actions to apply, use **Workload Identity Federation**, never a JSON key:

1. Create a workload identity pool and an OIDC provider for `token.actions.githubusercontent.com`.
   Restrict the provider to this repository and the `main` branch with an attribute condition.
2. Let that principal impersonate a dedicated deployer service account.
3. In the workflow, use `google-github-actions/auth` with `workload_identity_provider` and
   `service_account`, and `permissions: id-token: write`.

Keep tfvars values in GitHub environment secrets, and protect the environment with required reviewers.

## Upgrading to owner sign-in

Applying this version turns **Owner tools off** until you finish
[Owner sign-in](#4-owner-sign-in-google): the owner link works as a friend link (start, status,
address) in the meantime, and `stop_cmd`/`start_cmd` from the CLI work as always. Friend links are
not affected. Do the console steps first and put both values in tfvars before you apply, and there
is no gap.
## Upgrading to backups

1. Enable the two new APIs once:
   `gcloud services enable cloudscheduler.googleapis.com iamcredentials.googleapis.com --configuration personal`
2. `./scripts/tf.sh apply`. It adds the backup function, the scheduler job, the exports bucket and
   the grants in the table under [Backups](#backups).
3. `enable_snapshots` now defaults to **false**, so the apply removes the old daily schedule. The
   snapshots it already made **stay forever** (nothing expires them any more, and the new
   pruning never touches them). Delete them once, when the first new backups exist:
   `gcloud compute snapshots list --filter="name~^minecraft-world-daily" --configuration personal`,
   then `gcloud compute snapshots delete NAME … --configuration personal`. Or set
   `enable_snapshots = true` to keep the schedule as well.
4. Stop and start the server once so the VM gets the new agent. Until then there's no change
   marker, so only **Back up now** and the backups before a switch or delete are taken.

## Upgrading to the title-screen start page

- The first apply adds the `mc-defaults` metadata (your `whitelist`, plus `ops`, become the first
  allowlist) and the two new permissions. The world in `/mnt/world/data/world` stays the current world.
- **From then on the start page owns the allowlist and ops.** Editing `whitelist` in tfvars no longer
  changes a server whose owner has already saved settings on the page (Terraform ignores `mc-config`).
- `extra_env` can no longer set `LEVEL`, `MODE`, `DIFFICULTY`, `HARDCORE`, `LEVEL_TYPE`, `SEED`,
  `WHITELIST` or `OPS`; set them per world on the page instead.
- The VM picks up the new startup script (and `mc-agent`) at its next start. **If it is running when
  you apply, stop it and start it again** from the page: until then there is no agent, so world
  switches, live player changes and deletions wait (a plain start still works).
- If the agent hits a problem (for example a world folder that isn't a world), the owner sees its
  message in Owner tools and on the title screen (fixed messages from the page, never text written
  by the VM, including when a world is refused at boot); details are in `journalctl -u mc-agent` on the VM.

## Turning on the web map

For a stack that is already deployed. `map_enabled` defaults to true, so the next apply adds it.

1. Nothing to set: the render brings its own Java, whatever `mc_image` you use.
2. `./scripts/tf.sh apply`. It creates the map bucket and the VM's service account, lets the three
   functions that change the VM act as that account, redeploys the start page and updates the VM's
   startup script. **Attaching the service account needs the VM
   stopped**: if it is running, Terraform stops it for the update, so apply while nobody is playing
   and check afterwards that the VM is off (`TERMINATED`).
3. The button appears as "not drawn yet". After the first session with players, the VM draws the
   map before powering off and the button opens it.
4. Check once that the functions can still change the VM, now that it runs as a service account:
   switch worlds or change the allowlist in Owner tools (the page), Start and Stop, and **Back up
   now**. If one answers "Google Cloud refused the request", the act-as grant in `map.tf` hasn't
   taken effect yet (IAM changes can take a couple of minutes). A restore and the budget stop use
   the same grant; if you want to be sure of the restore, try one on a world you don't mind
   rolling back.

## Troubleshooting

- **Page says "This link is not valid":** the link is missing its `#k=…` part, or the token was rotated.
- **Page returns 403 / "Forbidden" from Google:** the monthly budget was reached and the page closed
  itself (see Budget lock).
- **Can't connect:**
  - Check the page says *on* and that a few minutes have passed since it started.
  - Use the address the page shows **now**, because it changes every start.
  - Make sure your username is on the whitelist.
- **It shut down while we were playing:**
  - It may have been Spot preemption. The world is saved; press Start again.
  - The budget may have been reached. The page says so.
- **Container keeps restarting:** check `sudo docker logs mc`.
  - A Forge or Java mismatch means `mc_version`, `forge_version` and `mc_image` (the Java tag) need to agree.
  - OOM means you should lower `mc_memory` or raise `machine_type`.
  - After 3 failed restarts, the safety net powers the VM off after 30 minutes. Hold it with `.skip-stop` to debug.
- **First boot check (once):** on the VM, while the server is up, run
  `sudo timeout 30 docker exec mc mc-monitor status --host localhost --port 25565 --timeout 10s`.
  It should print the server status. That is the hung-server rule's ping. If it fails on a healthy
  server, the VM would power off 60 minutes after each start, so check `journalctl -u mc-autooff`.
- **Startup or auto-off problems:** check `sudo cat /var/log/mc-startup.log` and `journalctl -u mc-autooff` on the VM.
- **No "World map" button:** `map_enabled` is false. **"Not drawn yet":** nobody has played since the
  map was turned on; it is drawn when the server next stops by itself after a session with players.
- **Map never appears or is stale:** on the VM, `journalctl -u mc-autooff | grep map` shows each
  update and why one didn't finish: BlueMap's own error, the time limit, the map's size limit
  (`map_max_gb`), too little free disk, or the missing metadata rule. A marker in
  `/mnt/world/mc-agent/changed/` means a render is still owed.
- **Server doesn't start and the startup log says "could not bar containers from the metadata
  server":** the iptables rule couldn't be added, so nothing was started (on purpose). See
  `systemctl status mc-metadata-guard` on the VM.
- **Stuck in the map with no mouse pointer:** press **Esc** (that is free-flight mode).
- **Disk full:** raise `world_disk_gb`, run `./scripts/tf.sh apply`, then restart the VM. The startup script runs `resize2fs`.

## Upgrading from the previous (always-on, static IP) version

Apply this version in your **new personal project** and move the world over:

1. On the old server, run `sudo docker compose -f /mnt/world/compose.yml stop`.
2. Run `sudo tar czf /tmp/world.tgz -C /mnt/world/data .`, then copy the archive out with `gcloud compute scp`.
3. In the new stack, start the server, then hold auto-off (`sudo touch /mnt/world/data/.skip-stop`).
4. Stop the container, extract the archive into `/mnt/world/data`, and remove `.skip-stop`.
5. Start the container again.

If you apply this over an existing state instead:

- **New required variables:** `expected_project_number`, `billing_account` and `whitelist`.
  Terraform now runs only through `./scripts/tf.sh` (see Credentials).
- **State moves to GCS:** `./scripts/tf.sh init -backend-config=backend.hcl -migrate-state`.
- **The VM is replaced.** The boot disk type changes and it moves to the new VPC. The world disk is kept.
- **The firewall rules are recreated** on the dedicated `minecraft-vpc`. The old rules on `default`
  are destroyed. The project's own `default-allow-*` rules don't affect the VM any more, and you can
  delete them.
- **The reserved static IP is deleted.** The address now changes every start.
- **Existing world:** the startup script mounts the same disk, and `EXISTING_WHITELIST_FILE=SYNCHRONIZE`
  makes `whitelist` in tfvars the only whitelist. Anyone added with `/whitelist add` and missing from
  tfvars loses access.
- **New pinned image** (`mc_image`): the first boot pulls the pinned release. Back up the world first,
  as for any image update.
