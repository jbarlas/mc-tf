# Minecraft Terraform

An on-demand Minecraft server (Forge by default) on **Google Cloud**, provisioned with Terraform.
It is off most of the time. Anyone with the secret **start link** can turn it on from a small web
page that looks like a game title screen. It powers itself off about 15 minutes after the last
player leaves. The owner and any moderators sign in with Google on the same link to manage worlds,
players and backups. At about 40 hours of play a month it costs **about $3–4**.

```
friend ──start link──▶ Cloud Run start page ──start/get──▶ GCE Spot VM (Debian 12, ephemeral IP)
                       (status + current address)            └─ Docker: itzg/minecraft-server  (autostop)
players ──TCP 25565──▶ firewall ─────────────────────────────▶   └─ /data ─▶ PD "minecraft-world" (backed up when it changed)
                                                              mc-autooff: container stopped ─▶ VM powers off
billing budget ─100%─▶ Pub/Sub ─▶ budget-stop function ─▶ force-stop + lock the VM
Cloud Scheduler ─5 min─▶ backup function ─▶ snapshot the world disk if it changed, prune, restore
```

**For players:** open the start link and press **Start server**. After 2–5 minutes, paste the
address the page shows into Minecraft › Multiplayer › Direct Connection. The IP changes at every
start. Only usernames on the allowlist can join. More: [docs/START-PAGE.md](docs/START-PAGE.md).

**In the game,** `!save` in chat marks where you stand as a waypoint on the page's world map, with
an icon and a display of its own (`!save Beach house +home`, `!home`, `!wp <name> +option`,
`!waypoints`, `!unsave <name>`). All of it: [docs/OPERATIONS.md › Waypoints](docs/OPERATIONS.md#waypoints).

## Quick start

**Prerequisites:**
- `gcloud` and Terraform installed.
- A personal Google account with a billing account. You need to be its billing administrator for
  the budget.
- Python 3 for the tests.

1. **A separate gcloud configuration.** Keep this project's credentials apart from any work
   login, and never use application-default credentials for it:
   ```bash
   gcloud config configurations create personal
   gcloud auth login --configuration personal
   ```
2. **A new project, its APIs and a private state bucket.** Run the commands in
   [docs/CONFIGURATION.md › step 2](docs/CONFIGURATION.md#2-a-new-project-apis-and-the-state-bucket).
   That step creates the project, links billing, enables the APIs and creates a versioned bucket.
   Then point the configuration at the project:
   `gcloud config set project YOUR_PROJECT_ID --configuration personal`.
3. **Configure.** Both files are gitignored. Never commit them.
   ```bash
   cp terraform.tfvars.example terraform.tfvars   # gcp_project, expected_project_number, billing_account, whitelist
   cp backend.hcl.example backend.hcl             # your state bucket
   ```
4. **Apply.** Always run Terraform through the wrapper. It refuses to touch any project other than
   the one in tfvars.
   ```bash
   ./scripts/tf.sh init -backend-config=backend.hcl
   ./scripts/tf.sh plan
   ./scripts/tf.sh apply
   ./scripts/tf.sh output -raw start_link   # the one link: for you and your friends
   ```
   The first boot starts right away and installs Docker and Forge. Watch it with
   `$(./scripts/tf.sh output -raw logs_cmd)`.
5. **Owner sign-in** (needed for Server settings). Create an OAuth client once in the console, then
   set `owner_emails` and `google_oauth_client_id`:
   [docs/CONFIGURATION.md › Owner sign-in](docs/CONFIGURATION.md#4-owner-sign-in-google).

The optional extras are covered in the same file:
- moderators;
- a shorter `web.app` address
  ([Firebase Hosting](docs/CONFIGURATION.md#a-shorter-address-optional-firebase-hosting));
- a fixed server name
  ([DuckDNS](docs/CONFIGURATION.md#fixed-server-name-optional-duckdns)).

One more extra has its own page: the game chat on the start page
([docs/WEB-CHAT.md](docs/WEB-CHAT.md), `web_chat = true`). It is off by default because it is the
one feature that gives the VM a Google identity; read the trade-off there first.

## Day-to-day

- **Start:** the start link.
- **Stop:** leave it and it powers off by itself. A signed-in owner or moderator can also press
  **Stop**.
- **Players, operators, worlds, backups, restore, .zip download, logs, activity:** sign in, then
  open **Server settings**.
- **Change version, memory or settings:** edit `terraform.tfvars`, run `./scripts/tf.sh apply`,
  then start the server again.
- **Shell on the VM:** `$(./scripts/tf.sh output -raw ssh_cmd)`.
- **Rotate the start link:** `./scripts/tf.sh apply -replace=random_password.start_token`.
- **Over budget:** the page closes itself. See [Budget lock](docs/OPERATIONS.md#budget-lock).

The full runbook is [docs/OPERATIONS.md](docs/OPERATIONS.md): mods, image upgrades, restore,
moderators, cost and troubleshooting.

## Repo layout

| Path | What |
|---|---|
| `*.tf` | Terraform. `vm.tf` (VM, world disk, network), `page.tf` (start page), `backup.tf`, `budget.tf`, `hosting.tf`, `chat.tf` (web chat, off by default), `main.tf`, `variables.tf`, `outputs.tf` |
| `functions/` | The Cloud Functions: `main.py` (start page and API), `backups.py`, `skin.py`, and `static/` (the page's HTML, JS, CSS, textures, font) |
| `scripts/` | `tf.sh` (the Terraform wrapper), `session-key.sh` (the sign-in session key), the VM's `startup.sh.tftpl`, `shutdown.sh`, `autooff.sh` and `mc-agent.py`, and generators (`make-*.py`, `make-error-dog.mjs`) |
| `tests/` | Unit tests, all offline: `python3 -m unittest discover -s tests` |
| `scripts/preview.py` | The real page on `http://localhost:8803` with the cloud faked, to click through a change (switches at `/__preview`); `--sample` draws a made-up world for the map |
| `design/v2-character/` | Prototype of the walkable character scene; `scripts/make-character.py` builds it into the page. See its own README |
| `docs/` | The documentation below |
| `firestore.rules` | What browsers may read of the web chat (deployed by `chat.tf`) |
| `PRIVACY.md` | The privacy note served at `/privacy`. After editing, run `python3 scripts/make-privacy.py` |

Nothing in this repo contains a project ID, billing account, username, e-mail address, token or
IP. Those live only in `terraform.tfvars`, `backend.hcl`, state and Secret Manager.

## Docs

| Doc | What's in it |
|---|---|
| [docs/START-PAGE.md](docs/START-PAGE.md) | How players use it, and everything on the start page |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Full setup: credentials and wrong-project guards, project, owner sign-in, shorter address, fixed server name. Every variable, and where each secret lives |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Runbook: the day-to-day table, waypoints and their chat commands, budget lock, moderators and roles, restore and download, cost, troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, resources, data flow, auto-off, start-up progress, backups, endpoints, storage, security model |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Why it is built this way: choices, rejected alternatives, trade-offs |
| [docs/UPGRADING.md](docs/UPGRADING.md) | Notes for moving an existing deployment to a newer version |
| [docs/WEB-CHAT.md](docs/WEB-CHAT.md) | The optional game chat on the page: turning it on, who can read and send, how it works, the security trade-off, alternatives, cost |
| [docs/SEED-VIEWER.md](docs/SEED-VIEWER.md) | The seed viewer at `/seed`: what it shows, how its engine (cubiomes, MIT) is built to WebAssembly, and how another screen reuses it |
| [docs/ROADMAP.md](docs/ROADMAP.md) | What is planned and not built yet, starting with what the seed viewer still lacks |
| [PRIVACY.md](PRIVACY.md) | What the page stores and sends |

Code comments and some messages say "README, *section*". Those sections have moved:

| Section | Now in |
|---|---|
| Setup › Credentials | [CONFIGURATION.md](docs/CONFIGURATION.md#1-credentials-a-separate-personal-gcloud-configuration) |
| Owner sign-in | [CONFIGURATION.md](docs/CONFIGURATION.md#4-owner-sign-in-google) |
| Moderators | [OPERATIONS.md](docs/OPERATIONS.md#moderators) |
| A shorter address | [CONFIGURATION.md](docs/CONFIGURATION.md#a-shorter-address-optional-firebase-hosting) |
| Fixed server name | [CONFIGURATION.md](docs/CONFIGURATION.md#fixed-server-name-optional-duckdns) |
| Backups | [ARCHITECTURE.md](docs/ARCHITECTURE.md#backups) (how it works), [OPERATIONS.md](docs/OPERATIONS.md#restore-and-download) (restore, download) |
| World map | [ARCHITECTURE.md](docs/ARCHITECTURE.md#world-map) |
| Security model | [ARCHITECTURE.md](docs/ARCHITECTURE.md#security-model) |

## Credits

Third-party:
- **Block textures:** Pixel Perfection by XSSheep (CC BY-SA 4.0), in
  `functions/static/textures/` with their licence and
  [CREDITS.md](functions/static/textures/CREDITS.md).
- **Font:** Press Start 2P (SIL OFL), with its licence beside it.
- **Sign-in buttons:** the "G" is Google's logo (a trademark of Google LLC), used unaltered.

Everything else on the page is our own: the lettering, buttons, dog, scene, tab icon, and the
dog stills on the error pages.

**No Mojang assets:**
- No textures, sounds or other files from the game are in this repo.
- Players' skins are fetched live through the page's skin proxy.
- Mojang's default skins appear only as hashes, so that the page can recognise them.

Full credits: [docs/START-PAGE.md › Credits](docs/START-PAGE.md#credits).
