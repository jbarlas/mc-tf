# Architecture

How the on-demand Minecraft server is put together: what runs where, how the pieces talk, what is
stored, and the security model. Setup is in the [README](../README.md), settings in
[CONFIGURATION.md](./CONFIGURATION.md), the runbook in [OPERATIONS.md](./OPERATIONS.md) and the
reasons behind the design in [DECISIONS.md](./DECISIONS.md).

```
friend ──start link──▶ Cloud Run start page ──start/get──▶ GCE Spot VM (Debian 12, ephemeral IP)
                       (status + current address)            └─ Docker: itzg/minecraft-server  (autostop)
players ──TCP 25565──▶ firewall ─────────────────────────────▶   └─ /data ─▶ PD "minecraft-world" (backed up when it changed)
                                                              mc-autooff: container stopped ─▶ VM powers off
billing budget ─100%─▶ Pub/Sub ─▶ budget-stop function ─▶ force-stop + lock the VM
Cloud Scheduler ─5 min─▶ backup function ─▶ snapshot the world disk if it changed, prune, restore
```

## Components

- **The VM** (`vm.tf`): an e2-standard-2 Spot VM with an ephemeral IP and no service account (one
  narrow exception: [Web chat](#web-chat), off by default). Docker
  runs [`itzg/minecraft-server`](https://github.com/itzg/docker-minecraft-server) (Forge by default),
  with its data on a separate persistent **world disk** mounted at `/mnt/world`.
- **mc-agent** (`scripts/mc-agent.py`), the VM's settings agent. It reads world and player settings
  from the `mc-config` metadata key (a copy the page pushes; the record is in the state bucket, see
  [Where the settings live](#where-the-settings-live)), applies them with fixed commands, and reports back through
  guest attributes: `mc/state` (progress, worlds), `mc/stats` (usage), `mc/boot` (start-up
  progress), `mc/backup` (the backup change marker) and `mclog/tail` (the log viewer).
- **mc-autooff** (`scripts/autooff.sh`): powers the VM off once the server has stopped. See
  [Auto-off in detail](#auto-off-in-detail).
- **The start page** (`page.tf`, `functions/main.py`, `functions/static/`): a 2nd-gen Cloud Function
  (a Cloud Run service). It serves the title-screen page and its API, starts and stops the VM,
  keeps the record of the settings in the state bucket and pushes a copy to the VM's metadata.
- **Firebase Hosting** (`hosting.tf`, optional): a shorter `https://<name>.web.app` address that
  passes every request to the same Cloud Run service. See
  [A shorter address](./CONFIGURATION.md#a-shorter-address-optional-firebase-hosting).
- **DuckDNS** (optional): a fixed server name the page points at the VM's current IP. See
  [Fixed server name](./CONFIGURATION.md#fixed-server-name-optional-duckdns).
- **The backup function and Cloud Scheduler** (`backup.tf`, `functions/backups.py`): change-only
  snapshots of the world disk, retention, restore, saved session logs. See [Backups](#backups).
- **Web chat** (`chat.tf`, `firestore.rules`, optional, off by default): the game chat on the
  page for the signed-in owner and moderators, through a small Firestore database. See [Web chat](#web-chat) and
  [WEB-CHAT.md](./WEB-CHAT.md).
- **The budget-stop function** (`budget.tf`): at 100% of the monthly budget it stops the VM and
  closes the page. See [Budget lock](./OPERATIONS.md#budget-lock).
- **Auth and roles**: one secret start link for everyone; a Google sign-in makes the caller an
  owner (`owner_emails`) or moderator, anyone else is a friend. One function (`caller_role` in
  `functions/main.py`) decides the role and one table (`PERMS`) what each role may do. The
  per-role table is in [Moderators](./OPERATIONS.md#moderators); the details are in the
  [Security model](#security-model).

## Resources

| File | Resources | Purpose |
|---|---|---|
| `vm.tf` | `google_compute_instance.minecraft_server_instance` | e2-standard-2 **Spot** VM, 10 GB pd-standard boot disk, ephemeral IP, no service account (unless `web_chat`) |
| | `google_compute_disk.world` | **The world.** 20 GB pd-balanced, `prevent_destroy` |
| | `google_compute_resource_policy.world_snapshots` | Off by default (`enable_snapshots`): the old fixed daily snapshot schedule |
| `backup.tf` | `google_cloudfunctions2_function.backup`, `google_cloud_scheduler_job.backup`, two service accounts, custom roles | Backups of the world disk when it changed, retention, restore |
| | `google_storage_bucket.world_exports` | Private bucket for world .zip downloads; objects deleted after a day |
| | `google_compute_network.minecraft` + subnet | Dedicated VPC with no default rules: only the two firewall rules below let traffic in (no open SSH/RDP, no ping) |
| | `google_compute_firewall.*` | Game port open; SSH only from IAP's range. RCON is never opened |
| `page.tf` | `google_cloudfunctions2_function.page` + secrets + service account | The start page (a 2nd-gen function = a Cloud Run service) |
| `state.tf` | `google_storage_bucket.state` + custom role | **The settings record.** Versioned, `prevent_destroy`; only the page's account can read or write it |
| `hosting.tf` | `google_firebase_hosting_site.page` + version + release | Off by default (`hosting_site_id`): the page at `https://<name>.web.app`. Holds no files; every request goes to the page's Cloud Run service |
| `chat.tf` | `google_firestore_database.chat` + TTL fields, rules (`firestore.rules`), `google_apikeys_key.chat`, `google_service_account.vm_chat`, two custom roles | Off by default (`web_chat`): the [web chat](#web-chat). Creates nothing when off |
| `budget.tf` | `google_billing_budget.minecraft`, Pub/Sub topic, `google_cloudfunctions2_function.budget_stop` | Alerts at 50/90%; at 100% the VM is force-stopped |
| `main.tf` | providers, GCS backend, API enablement | |

On the VM, the startup script (`scripts/startup.sh.tftpl`) runs on **every boot** and is idempotent:

1. It installs and starts the **mc-autooff** watcher (`scripts/autooff.sh`).
2. It mounts the world disk, formatting it only if it's blank.
3. It installs Docker on first boot.
4. It regenerates `compose.yml` from your Terraform variables.
5. It runs `docker compose up -d`.
6. It **arms** auto-off.

The shutdown script (`scripts/shutdown.sh`) stops the container cleanly so the world is saved on
every power-off, including Spot preemption.

One metadata value holds at most 256 KiB, so the startup script does not carry the agent and the
map renderer. Each is a metadata value of its own: `mc-agent-py` and `mc-map-py`, gzipped and
base64-encoded (`local.vm_pieces` in `vm.tf`). The startup script carries the sha256 of each file.
At boot it fetches each value from the metadata server and unpacks it beside its place. It checks
the hash, and moves the file in only if everything worked. The host can always reach the metadata
server; only containers are kept away from it.

- **Agent missing or damaged:** the server is not started. The old copy is removed, and a server
  container Docker restarted after the reboot is stopped. The log gets one line, `ERROR: the
  settings agent (metadata key mc-agent-py) is missing or damaged`, and auto-off's 30-minute safety
  net powers the VM off.
- **Map renderer missing or damaged:** the boot goes on with no map script, old or new. The map is
  simply not drawn.

Sizes, from `terraform console` on this version: `startup-script` is 27,099 bytes (it was 236,409),
`mc-agent-py` is 75,784 and `mc-map-py` is 25,696. Everything Terraform writes comes to 129,585
bytes. Two preconditions on the instance stop the **plan** if any value is over GCE's 262,144 bytes,
or if all of them together are over 393,216. That leaves the rest of the 524,288 for the keys the
page writes. `tests/test_startup_size.py` warns sooner, at 200,000 per value and 300,000 in all. It
also runs the template's fetch lines for real against a stand-in metadata server, once for each way
a piece can be wrong.

### Auto-off in detail

- The itzg image's `ENABLE_AUTOSTOP` stops the server when nobody is online. Its first timer
  (`autostop_init_minutes`, 30) starts only once the server is listening, so a long Forge install
  doesn't count against it.
- When the container has exited cleanly and stayed down for 2 minutes, mc-autooff runs
  `systemctl poweroff`, and the VM ends up `TERMINATED` (no compute billing).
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
- While it switches worlds, the agent holds off the watcher with `/run/mc-agent.busy`, honoured for
  at most 15 minutes.
- **Hold it for maintenance:** `sudo touch /mnt/world/data/.skip-stop` (this also pauses autostop).
  Remove the file when you're done.

## Data flow

- **Start:** a friend opens the start link; the page checks the key, its rate limits and the
  budget/restore labels, then starts the VM (falling back to a standard VM for that session if Spot
  capacity is unavailable). The startup script brings the server up and arms auto-off.
- **Status:** the page polls the VM through Compute: instance state and IP, plus the guest
  attributes the agent writes (`mc/state`, `mc/stats`, `mc/boot`, and `mclog/tail` while the log
  viewer is open), read at most every 10 s in one call. READY! means the server itself answered a
  status ping. The VM never calls anything: it has no service account. (With [web chat](#web-chat)
  on it has one, and calls one thing: the chat database.)
- **Settings:** the page saves world and player changes to `settings.json` in the state bucket
  (the record), then pushes an exact copy to the VM as JSON in metadata (`mc-config`; requests such
  as `mc-export` go the same way). `mc-agent` validates it again and runs fixed commands
  (`docker compose`, `rcon-cli`). Moderators are saved in `roles.json` and never reach the VM. See
  [Where the settings live](#where-the-settings-live).
- **Backups:** Cloud Scheduler calls the backup function every 5 minutes; it reads the VM's change
  marker and takes, prunes or restores snapshots. The page asks the same function for list, back up
  now, restore and download, and for the saved session logs.
- **Budget:** billing budget notifications go through Pub/Sub to the budget-stop function, which
  stops and labels the VM and closes the page (and reopens it once spend is back under budget).
- **Stop:** autostop stops the container when nobody is online; mc-autooff powers the VM off. The
  page's Stop (owner or moderator) has the backup function look first, then stops the VM, or,
  with the world map on, has the VM stop the server, draw the map and power off
  ([World map](#world-map)).

## Start-up progress

The starting screen's small status line comes from two places on the VM, and reaches the page as one
guest attribute (`mc/boot`) holding **only fixed milestone codes, a percentage and seconds**:

- The startup script calls `mc-agent mark <code>` as it goes (`script`, `disk`, `install` on a first
  boot, `docker`, `settings`, `pull`, `pulled`, `up`). The code must be one of that fixed list, and a
  failed mark can't fail the boot.
- Once the container is up, the agent looks at the server log every 5 seconds until the server is
  ready (`java`, `mods`, `server`, `level`, `spawn` with Minecraft's own "Preparing spawn area: N%",
  `done`). Lines are matched whole from the start, so chat can't fake one, and nothing from the log
  but the code and the number leaves the VM.

**The estimate.** When a start finishes, the agent notes how long each milestone took in
`/mnt/world/mc-boots.json` (the last 5 starts per world; a world's first, generating start is kept
apart from normal loads). The medians ride along in `mc/boot`, and the page shows "about 1 min 20 s
left" from them. Until a server has finished one start it uses built-in guesses and says "(rough
guess)"; when a start runs past the usual time it says "taking a little longer than usual". The
browser also remembers the last medians (numbers only), so the estimate is sensible from the first
second of the next start. No new service, bucket or IAM.

**Who sees it:** everyone with the start link sees the same thing. The bar looks as it always did;
its fill now follows the real milestones and never moves backwards. With an older agent on the VM
(before an apply), the page falls back to the plain steps.

## Drafts and queued requests

**Drafts.** What is typed in Server settings is kept in the browser (`localStorage`) until it is
saved: the New world form, the Rename box and the add-player name. A draft is stored per form and
per signed-in person (under an opaque id from the status, `me`: an HMAC of the account, not the
address), comes back after a reload or the Google sign-in round trip, and is removed after a
successful save or a discard (DISCARD, CANCEL, or emptying the field). Drafts older than 30 days
are ignored. The moderator e-mail field is never stored: an address is someone's personal data.

**Which actions need the server, and what happens with it off:**

| Action | With the server off |
|---|---|
| Rename, delete, players, moderators | Saved at once (settings only); applied at the next start |
| New world | Asks once, then saves the settings and starts the server. The server makes the world when it is up |
| Play another world | Saves the settings and starts the server |
| Download world (.zip) | Asks once, then queues the request and starts the server. It is zipped when Minecraft is up |
| New world while the server is *stopping* | The page holds it and sends it when the server has stopped (needs the page open; a stopping VM can't be started) |
| Restore in progress, budget stop | Refused with the reason; what was typed stays in the form |

**The queue is on the server**, so it survives closing the tab, and there is one of each kind:

- *New world:* the settings (`mc-config`) are the queue. The world is saved as the current world,
  marked `new` (with `prev`, the world to go back to, and `by`, who asked), and the VM is started;
  the VM's agent makes the folder at boot. Nothing can run twice: the settings say what exists.
- *Download:* the request (`mc-export`, with its 30-minute upload link and `by`) is written before
  the VM starts; the agent runs it once Minecraft is up, once per request id. The hourly limit
  counts it when it is queued.
- The status reports `queued.create` and `queued.export` (`waiting`, `running`, `failed`), each
  with `cancel`: whether this caller may take it back. Only whoever asked, or the owner, can.
  Who asked is never sent. (`by` is a hash of the account that doesn't depend on the page key,
  so rotating the start link keeps what is queued; drafts in the browser are under the
  key-derived `me` and start afresh after a rotation.)
- What would refuse START (a restore in progress, the budget stop, a stopping server) refuses
  these too, before anything is saved.

**"Was it made?" is never a guess.** The `new` mark is the durable record. With every status
check (`settle_queue`) a world the VM reports as made by its agent loses the mark in the
settings. Until then only facts that survive a restart of the page function count: the VM's
report from this boot, and the instance's start and stop times against the world's `created`.
If the VM has run and stopped since and nobody saw its report, the state is *unknown*: nothing is
shown as queued, cancel is refused ("Can't tell if this world was made yet. Try again when the
server reports in."), and deleting that world asks for the server to be started first. The same
goes for a start or stop time that is missing or unreadable, a report that couldn't be read
(a failed API call is not "no report yet"), and a running VM whose agent is quiet: every doubt
reads as *unknown*, never as "not made". A request is dropped for its author's lost role only
on proof that the VM hasn't made it. The report the function keeps in memory is used for sizes only.

**Dropped when the author loses the role.** A queued request whose author is no longer an owner
or a moderator is dropped before the VM gets it: at once when the owner removes them on the
page, otherwise at the next status check by anyone (for example after `moderator_emails`
changed). The queued world leaves the settings, the queued download loses its upload link, and
the owner and moderators see "Dropped: … — its author is no longer a moderator" for half an
hour (kept in memory; the event log has it too). Limit: the check runs in the page function, so
if no page is open between the role change in `terraform.tfvars` and the VM's start, the VM
still carries the request out.

**Folder names.** The folder is the date, the name in plain letters and four random characters,
e.g. `2026-12-24-spring-build-a3f9` (at most 32 characters; `…-world-…` when the name has no
letters or digits). The random part makes the folder one no earlier world can have left behind,
since with the server off the page can't see the disk. The last word is still the VM's: for a
world marked `new`, the agent only uses a folder it made itself (it leaves a marker file in every
folder it makes). If a folder with that name is there anyway, the agent refuses it, keeps
running the earlier world, and the page says so with a REMOVE button; nothing is taken over or
deleted under that name.

**Trying a change on your own machine.** `python3 scripts/preview.py` serves the real page on
`http://localhost:8803` with the cloud faked (no Google calls, no secrets, made-up data).
`http://localhost:8803/__preview` has the switches: who you are (friend, moderator, a second
moderator, owner), server off / on / stopping, players online, the budget stop, "the VM ran and
stopped unseen" and "the next new world's folder was copied in by hand". A pretend VM starts in
about 8 seconds, makes queued worlds and zips when asked. `--sample` gives it a made-up world
drawn by the real renderer (a village among hills, woods and water; `tests/sampleworld.py`; needs
numpy), which is the way to see the map's textured zoom; `node tests/browser/detail.mjs` checks
that zoom against such a preview in a headless browser.

## Backups

Backups are **snapshots of the whole world disk** (every world, the allowlist files, mods' data),
taken **only when the world changed**. Restoring one and downloading the world as a .zip are in
[OPERATIONS.md](./OPERATIONS.md#restore-and-download).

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
the VM has no service account and can't call anything itself: the function has to come and look,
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

**Saved session logs.** The VM's log tail lives in guest attributes, which are gone once the VM
stops, so the backup function copies it (cleaned, IPs already `[ip]`) to `logs/` in the private
exports bucket once a minute while the VM runs or is stopping. A crash or an unclean stop loses a
minute at most. It is the same ~600 lines the live view shows, not the whole log; the last 3
sessions are kept, and a lifecycle rule deletes them after 14 days. The VM is not involved and gets
no credentials.

**The .zip upload URL.** For a world download the page signs a 30-minute upload URL and puts it in
the VM's `mc-export` metadata (the full flow is in
[OPERATIONS.md](./OPERATIONS.md#restore-and-download)). That URL is readable by anything that can
read the VM's metadata: the server process and its mods (through the metadata server) and anyone
with `compute.instances.get` on the VM. It is kept narrow for that reason: one object name, create
only (a second upload to the same name is refused), a signed size limit, 30 minutes, and the page
removes it from the metadata when the .zip is fetched. The worst it allows is one upload of up to
`export_max_gb` in place of the real .zip, by something that could already change the world itself.

**What is granted** (`backup.tf`; the VM still has no service account):

| Identity | Permission | Scope |
|---|---|---|
| `mc-backup` (the function) | get, getGuestAttributes, stop, detachDisk, attachDisk | the one VM (instance-level IAM) |
| | disks: get, createSnapshot, setLabels, use, delete | the world disk only, by name (IAM condition; a policy on the disk itself would be lost when a restore recreates it) |
| | snapshots: get, setLabels, delete, useReadOnly | snapshots named `mc-world-*` only (IAM condition) |
| | snapshots.list, snapshots.create, disks.create, zoneOperations.get | project. Compute checks listing and creation on the project, so these can't be narrowed; they can't read, change or delete anything that exists |
| | objects: create, get, delete | the `logs/` prefix of the exports bucket (IAM condition), for the saved session logs; delete is what replacing an object needs. No list |
| `mc-backup-scheduler` | invoke the backup function | that one Cloud Run service |
| `mc-start-page` | invoke the backup function | that one Cloud Run service |
| | objects: create, get | the `exports/` prefix of the exports bucket (IAM condition); no list, delete or overwrite |
| | objects: create, get, delete | the `maptiles/` prefix of the same bucket (IAM condition): the world map's tiles. Replacing a redrawn tile needs delete; no list |
| | signBlob | its own service account only (to sign the two URLs; no key file exists) |

The page itself has no snapshot or disk permission. It can only ask the function, which validates
every request and always backs the current disk up before replacing it.

## World map

**WORLD MAP** on the title screen shows the current world from above: the terrain people have
explored, world spawn, the Nether portals people built, and (if you allow it) where the online
players are. Dimension tabs switch between the Overworld, the Nether and the End; drag to move,
scroll, pinch or `+`/`-` to zoom (from 8 blocks a pixel out to 64 pixels a block in, with the blocks' [textures](#world-map) from 5 pixels a block; one
handling shared with the Seed map, `functions/static/mapview.js`, which also holds the two maps' Layers panel, icon frames, hit test, Go to, Find nearest and distance numbers; each screen passes in its own layers and data); press Measure, then click a marker or any point to measure to it (until Measure is pressed a click only picks a marker). The distance sign also
says how far that is through the Nether (or, from the Nether, in the Overworld).

- **What is on it.** Only what a player could already know by having been there. Terrain is
  drawn from the chunks that exist in the save; land nobody has been to is shown as a dark
  fog ("Unexplored" in the menu), never guessed at. Portals come
  from the game's own record of portal blocks, merged to one marker a portal. None of that
  is worked out from the world's seed. The seed itself is read only for a world whose owner has
  switched on **Allow spoilers on the map**, and leaves by one endpoint ([The seed](#the-seed)
  below); for every other world it is not read, stored or sent. For a world that allows them the
  menu has one more group, **Predicted** ([below](#predicted)), drawn so that it cannot pass for
  what has been seen.
- **Which saves it reads.** Both ways a world is kept on disk, picked for each dimension by
  itself: Minecraft 26.x keeps every dimension in `<world>/dimensions/minecraft/<name>/`
  (`overworld`, `the_nether`, `the_end`; there is no `<world>/region`), earlier versions keep
  the Overworld in the world folder and the others in `DIM-1` and `DIM1`, inside it or (Paper)
  in `<world>_nether` and `<world>_the_end`. Where both are there the new place wins. The
  chunk itself is read in both spellings too (26.x: `status` for `Status`, palette entries
  that are a plain name, `{"": name}` or `{id, properties}`, and the spawn point in
  `level.dat` as `spawn.pos`); checked against a world made by vanilla 26.4.1 in the server
  image, all three dimensions. Chunks compressed with LZ4 (`region-file-compression=lz4`, not
  the game's default) are not read: the pass counts them and says so in the agent's log.
- **Beds** are for the owner and moderators only (they point at people's bases); the page never
  sends a bed, or a name on one, to friends. Two layers:
  - *Beds* (on by default for them): each player's own bed, labelled "<name>'s bed". It is the
    bed a player respawns at, from their player file: `<world>/players/data/<uuid>.dat` in 26.x
    (`respawn: {pos, dimension}`), `<world>/playerdata/<uuid>.dat` before (`SpawnX/Y/Z`,
    `SpawnDimension`); both checked against worlds made by vanilla 26.4.1 and the older format.
    Only a respawn point in the Overworld with a bed there counts (the game records the bed's
    head; the foot is accepted too): a respawn anchor in the Nether, a broken bed or a
    `/spawnpoint` on open ground is not a bed. The name comes from the server's
    `usercache.json`, lent to the map's container read-only, and only if it is a valid
    Minecraft name; otherwise the label is "A player's bed". Only the respawn point is read
    from a player file (no inventory, no position).
  - *All beds* (off by default): every other bed in the world, from the game's record of beds
    (villages, other structures, spare beds), as small unnamed dots. A `markers.json` written
    before beds had names lists all beds unnamed: the page shows those under *All beds*.
- **Player positions** go to the owner and moderators. Friends see them only with **Show player
  positions to friends** on (Server settings › Map, owner only; `positions_to_friends` in the
  settings record), and only while `show_online_names_to_friends` is on too. Until the owner has
  set it, `show_positions_to_friends` (default `false`) fills it in; once it is saved, the saved
  value is the only one used. Positions are whole block coordinates of players on
  the allowlist who are online right now, about 20 seconds old; nothing is kept.
- **When it is drawn.** Two ways, both drawing only the region files that changed:
  - *While the server runs*, every `map_live_minutes` (5 by default; 0 switches this off), as
    long as someone is or has just been playing. An open map picks the new tiles up by itself:
    the status poll carries a version that moves when tiles were uploaded, the page then asks
    for the map's details again and fetches only the tiles whose version changed (the old
    picture stays until the new one has arrived; nothing reloads).
  - *When the server stops*, by itself with nobody online or with **Stop server**: a full pass
    before the VM switches off. It adds a few minutes of VM time (limited to about 13, usually
    seconds when the live passes have kept up). Pressing **Start** during that time starts the
    server again at once: the map never makes anyone wait. A budget stop and a Spot preemption
    stop the VM directly and draw nothing; the next pass catches up.

  A new world's first map appears about 2 to 4 minutes after the first player joins: the game
  writes chunks to disk within seconds (see below), and until there is a map the VM looks every
  2 minutes. The regions around the spawn point and the players are
  drawn first. The stamp on the map says how old the terrain is.
- **Stop server with the map on.** The page asks the VM's agent to stop the game server
  (metadata `mc-stop`) instead of stopping the VM: the server saves and exits, the map is
  drawn and uploaded, and the agent then powers the VM off. If the agent does not act, the
  page stops the VM itself: at a second Stop 45 seconds later, or by itself once the server has
  still not gone down after 3 minutes (seen by any open page's status request; with no page
  open, the server's own idle stop ends the session as always). Stop while the map is being
  drawn also stops the VM (through the API; the page does not offer the button then). With the
  map off, Stop is as before.
- **Reading the save while the game writes it.** The live passes ask nothing of the server: no
  `save-all flush`. That command makes the game's main thread write every loaded chunk before
  the next tick, a pause everyone online feels, and it would come every few minutes. The game
  already saves by itself, so the renderer reads the region files as they are and is careful
  instead. It does not wait for a file to be left alone: the game writes the files of the
  places people are playing in every few seconds, so a wait would leave exactly those regions
  undrawn for as long as someone is there. What it does:
  - A file is read in one go, and once more if it changed meanwhile, inside the same limits
    (64 MB a file, 256 MB a pass, re-reads counted).
  - Every chunk the file's header names must be there to draw. One that is not counts as a
    doubtful read whatever it looked like: a stream that fails its checksum or does not end, a
    length or a kind that cannot be (the place's sectors were given to another chunk between
    the header and the data being read), a whole chunk that belongs in another place.
  - After a doubtful read the region keeps the tile it has (and a dimension its markers) and
    is read again next pass. A region with no tile yet is drawn from what could be read, and
    read again too.
  - If the very same chunks are missing at the next read, changed file or not, they are damaged
    or beyond this reader's limits rather than half written, and the region is drawn without
    them. So one chunk that never reads cannot keep a busy region from being drawn.
  - A file written in the 2 seconds before it was read is read once more next pass even if it
    looks unchanged: where file times move in steps, a write can hide behind the time already
    seen.
  - A pass that finds nothing new writes and uploads nothing.

  The map is
  then as old as the wait for the next pass and little more, because the game does not keep
  changes back for its 5-minute autosave: it writes changed and newly generated chunks to
  their region files continuously. Measured on vanilla 26.4.1 and on Forge 47.4.32 for
  Minecraft 1.20.1, each in the server image (a local container with no players, not paused; a
  block changed through the console and the chunk read back from the region file, 8 times):
  on disk after 0.3 to 7.5 seconds on 26.4.1 (1 to 7 on 1.20.1), and a newly generated chunk
  after about 1 second on both. So no faster-autosave variable is added: it would cost ticks
  and gain next to nothing. (A plain `save-all` made no difference on 1.20.1; on 26.4.1 it
  writes at once, but the agent asks nothing of the server.) With `map_live_minutes = 2` the map shows terrain about 2 to 3 minutes old.
- **So that it is never felt in the game.** One pass at a time, never beside the full pass, an
  export or a world switch. The renderer's container gets half a processor at the lowest
  weight, the idle scheduling class, 384 MB and no swap, 45 seconds (ended from outside 30
  seconds later at the latest) and at most 24 region files or 256 MB read from the disk; what
  is left waits for the next pass. **Memory:** the game has nearly all of the VM's (a 6 GB heap
  on 8 GB by default), so a pass (which uses 70 to 150 MB) only starts with 512 MB to spare on the VM (`MemAvailable`),
  and its container is marked as the first thing the kernel ends if the VM does run out
  (`--oom-score-adj 1000`): the game is never the one to go. On a VM whose memory is that
  tight most of the time the live map pauses (the agent's log says `no pass (memory: 430 MB
  available, 512 MB needed)` each time) and the map is drawn when the server stops; a smaller
  `mc_memory` or a larger machine brings it back (see OPERATIONS, Troubleshooting). **Disk:** the reads ask for the idle I/O class, which only counts where the disk's
  scheduler honours it, hence the cap on what a pass reads. **The image** is never built
  beside the game: the startup script builds it before the server starts when it is missing,
  and a live pass without it is skipped. **The upload policy** is signed at Start for two
  days; on a longer session the page replaces it when under half a day is left. There is no pass while the server's log says "Can't keep up!" in the last 10 minutes (what it says while starting, up to a minute after "Done", is not counted),
  with more than `map_live_max_players` online (8), or when nobody has played since the last
  one. The limits for damaged or hostile files below apply as in the full pass.
- **What it costs.** Measured with the renderer's own container limits on a generated world of
  104,000 chunks (on a development machine, not on the VM: expect a shared e2 core to be about
  half as fast): a pass with nothing changed 0.2 CPU-seconds; 4 full region files changed 3.4
  CPU-seconds (7 s at half a processor, 110 MB); 12 changed 9.5 CPU-seconds (19 s, 170 MB).
  One player moving about touches up to 4 region files, so a pass is a few seconds, and the
  hard ceiling is 22 CPU-seconds every 5 minutes: under 8 % of one of `e2-standard-2`'s two
  processors, at the lowest priority. The VM costs the same either way. A changed region is up
  to 4 small PNGs (130 KB on average) plus the two JSON files: about 1 to 2 MB and 20 uploads
  a pass for a few players, some 200 uploads and 20 MB an hour, which is a tenth of a cent in
  storage operations for an evening; uploads are free of network charges. Tiles are replaced
  in place, so storage does not grow, but the bucket keeps a replaced object for 7 days
  (Cloud Storage's default soft delete), a few hundred MB at most for a busy week, under one
  cent a month. A viewer with the map open downloads only the changed tiles in view, some
  20 MB an hour at most, about a quarter of a cent of network egress. The live passes of one
  boot upload at most 20,000 files and 1 GB.
- **How it gets there without giving the VM credentials.** The VM still has no service
  account. When someone presses Start, the page signs two upload policies (Cloud Storage signed
  POST policies, good for two days) and leaves them in the VM's metadata: one for PNG tiles and
  one for the two JSON files. All they allow is writing objects of exactly those types, each at
  most 1 MB, in the started world's own folder `maptiles/<world>/` in the private exports
  bucket: no reading, listing or deleting, no other world, nothing outside that folder (the
  waypoint files under `maps/` are out of reach). A world switched to during a session is drawn
  but uploaded only after a session that starts on it.
- **What a leaked policy can do.** Like the export link, anything that can read the VM's
  metadata (the server and its mods, project viewers) can read the policies until they expire.
  With them it could overwrite that one world's map pictures and marker numbers, and it could
  write any number of new objects of up to 1 MB there: a signed policy limits each object, not
  how many, and nothing under `maptiles/` expires, so that is a storage-cost exposure (the
  agent itself uploads at most 3,000 files and 150 MB a session). Nothing uploaded is trusted:
  the page serves a tile only if its own cleaned index names it and it is a PNG of the one
  expected size, always as `image/png`, and rebuilds the marker list from plain numbers. If
  you ever see `maptiles/` grow, delete the folder and the next session redraws it. A policy
  cannot be taken back one by one: removing the page's `page_maps` role binding (`backup.tf`)
  stops every policy at once, until it is put back. A form field the policy does not name (a
  `Content-Encoding`, say) is refused by Cloud Storage.
- **Where it runs.** The renderer (`scripts/mc-map/mc-map.py`, our own reader of the save
  format, Python and numpy) runs on the VM in a container of its own with no network, a
  read-only file system and the current world mounted read-only. Its image is built on the VM
  from `scripts/mc-map/Dockerfile` (Python and numpy pinned by digest and hash).
- **Serving.** The page reads tiles back from the bucket and serves them behind the same key as
  everything else (`/api/map`, `/api/map/tile`); the bucket stays private.
- **Two sets of files.** The live passes upload to a folder of their own
  (`maptiles/<world>/live/`, only the files that differ), beside the set the pass after a
  session uploads (`maptiles/<world>/`), so a pass cut short while people play never spoils
  the map that is there. The page gives everyone the newer of the two indexes (after a
  session, its pass is the newer one) and each tile from whichever folder holds that version.
  A tile from the live folder is served only if its bytes are the version the index names (the
  version is their checksum); otherwise the session's tile is served if it is that version,
  and else none. Everyone who may see the map sees it update: fresh tiles show roughly where
  people are building and exploring, whatever the positions setting says. Set
  `map_live_minutes = 0` if that is not wanted.
- **Heights.** Beside each most-detailed tile of the Overworld and the End the renderer keeps the
  height of the top block of every column: `maptiles/<world>/<over|end>/h/<x>_<z>.png`. It is a
  PNG of the same shape as a tile, so the same upload policy covers it and nothing new is
  granted. Red and green hold y + 2048 (high byte, low byte); alpha is 0 where nothing is drawn.
  The Nether has none: under its roof there is no one surface. The file is written before its
  tile and removed with it, and a tile drawn before heights were kept is redrawn once to get
  them. The page uses it for one thing: the Y of a pin dropped on the map
  (`GET /api/map/height`, and again when the pin is saved; the browser never sends a Y). Like a
  tile it is fetched only for a tile the cleaned index names and only if it is a PNG of the
  expected size. It is then read strictly (`maps.height_at`): only the exact layout our own
  writer makes, never past its size, and anything else counts as no height. The file is never
  sent to a browser. The live passes upload a redrawn tile's heights to the live folder with
  the tile; the page reads a pin's height from the folder its tile is served from, and from the
  session's if the live one is not there. Heights have no version of their own in the index,
  so beside a live tile they can be one pass apart from it.
- **Which block.** Beside each most-detailed tile of all three dimensions the renderer also
  keeps which block is on top of every column: `maptiles/<world>/<dim>/b/<x>_<z>.png`. It is
  what the page paints textures from when the map is zoomed right in (next point). Like the heights it is a
  PNG of the same shape as a tile, so the same upload policy covers it and nothing new is
  granted, and it is written before its tile and removed with it. Its four bytes a column are
  numbers, not a colour: the top block (a place in the file's own list), the block under it
  where the top one is water, glass or something small such as a flower, a torch or a fence
  (the sea floor, the floor under a glass roof, the block a flower stands on; looked for up to
  12 blocks down), and four bits of shading: higher or lower than the column to the north, as
  the colour tile is shaded, whether the column to the north is two or more higher (a wall's
  shadow), and for water one of eight depths. The list is a chunk of the PNG's own after the
  pixels (`mcBk`): a line for each block, its map colour as `rrggbb` and, for a block of the
  game's own, a space and its name. A tile carries its own list, at most 4,096 lines, so a
  tile never depends on another file or on what an earlier pass numbered.
  **Names.** This is the one place where text from the save leaves the VM, so it is narrow: a
  name is carried only for a block in the `minecraft` namespace and only if it is 1 to 48 of
  `a-z`, `0-9` and `_`; any other block has a colour and no name. The page's server checks
  every file again before serving it (`maps.block_names`): exactly the header, one chunk of
  pixels, the list and the end, every line a colour and at most one such name, or it is not
  served. The browser reads the file as bytes and uses a name only as a key into the page's
  own table of textures; a name is never shown.
  **No more than the colour map says.** These tiles go to everyone who may see the map, and
  where people sleep is for the owner and moderators only (the Beds layers). On the colour map
  a bed is the colour of its dye's wool and cannot be told from it, so in these tiles a bed is
  that wool: the same name and the same place in the list (blocks whose lines are the same
  always share a place). A respawn anchor has a colour and no name, as on the colour map.
  Neither is ever written as the block under glass or water, where the colour map shows
  nothing: the tile has the block the bed stands on there, the same floor as beside it, so
  there is no bed-shaped patch and no bed-shaped gap. The page's server refuses a tile that
  names a bed or a respawn anchor. The index says which format its tiles are (`bv`, now 2;
  format 1 named beds): the page lists no which-block tile from an index of another format,
  and the renderer draws every such tile again in its first pass after an update (24 regions
  a live pass), so a tile written by an earlier version is never served. What the tiles do add to the colour map, for every viewer, is the
  kind of block under water, glass and small things (the sea floor, the floor under a glass
  roof), which is what the textured zoom draws there.
  **Versions and the two sets.** The index lists these tiles under `blocks` for each
  dimension, with a version (the checksum of the file), beside `tiles`. The page passes on
  only entries that sit beside a level-0 tile it also lists, and serves one from
  `GET /api/map/tile?l=b` by the same rules as a tile: only what the cleaned index names, the
  live folder's file only if it is the very version named. A map drawn before this existed is
  redrawn once, region by region, to get them: the pass after a session does all of it if
  there is time (it adds about 0.06 s to a region's 0.09 s, measured on the made-up world of
  `tests/sampleworld.py`, 1,360 chunks; not measured on a real world), and the live passes do
  theirs 24 regions at a time.
  **Size.** One file is about 1.1 to 1.5 times its colour tile (measured on the same world:
  36 to 73 kB beside 24 to 64 kB), so the most-detailed level of a world roughly doubles and
  the whole map (with its zoomed-out levels and heights) grows by nearly half: an estimated
  12 to 20 MB more for a world of 200 regions, a small fraction of a cent a month of storage. A viewer downloads one only for a region on screen once
  they zoom to 5 pixels a block or closer, and keeps it until it is redrawn.
- **Textures up close.** From 5 screen pixels a block the page draws each block's top with a
  texture over the colour map, fading in; from 8 pixels a block the textures are the map, and
  the map zooms in to 64 pixels a block (it stopped at 16). Everyone who may see the map sees
  this; nothing about who sees what changes. `functions/static/mapdetail.js` does it, for what
  is on screen only: it fetches the which-block tile of each region in view and paints one
  chunk (16 by 16 blocks) at a time, a few each frame, keeping the most recently used (up to
  16 MB of painted chunks on a phone-sized screen, 40 MB on a larger one, and always what is on screen).
  **The textures** are the Pixel Perfection pack's (CC BY-SA 4.0, the pack the start page
  already uses; credits in `functions/static/textures/CREDITS.md`): its block pictures that can
  be seen from above, 544 of them, packed into one file, `textures/detail.png` (102 kB,
  fetched once, the first time someone zooms in, and then kept by the browser for good under
  its content's address). `scripts/make-detail-sheet.py` builds it from the pack's public
  repository at the commit the credits name (`--check` fetches it again and compares; that
  needs the network, so the unit tests only check that the file names that commit). Nothing of
  Mojang's is used or read anywhere, the game's jar included.
  **A block the pack has no picture for** (it stops at Minecraft 1.16, so copper, deepslate,
  cherry, mud and the like, and every mod's blocks) is drawn in its map colour with a fine
  grain that is always the same for the same block.
  **How a block is drawn.** Its top face only: a slab, stairs or a carpet is the top of what it
  is made of. Grass, leaves, plants and water are recoloured with the block's own map colour
  (the pack draws them in one shade, the game tints them by biome; the map has one colour for
  each). Water lies over the block under it and hides more of it the deeper it is; glass shows
  the floor under it with a wash of its colour; a flower, a crop or a rail is drawn over the
  block it stands on; leaves have a dark backing; fences, walls, panes and bars are posts that
  join their neighbours; torches and lanterns are dots. Height shows as it does on the colour
  map: a block higher than the one north of it is lighter, a lower one darker, and under a wall
  two or more blocks high there is a strip of shadow.
  **Reading the files.** Both are PNGs read as bytes (`DecompressionStream`), never through a
  canvas: a canvas would change a tile's numbers. A browser without it (before 2023) keeps the
  colour map at every zoom. A tile that is not exactly what the renderer writes gives no
  textures for its region, and a block's name is only looked up in the page's own tables.
  **What a viewer downloads:** nothing until they zoom in; then the sheet once and one
  which-block tile (36 to 73 kB on the sample world) for each region on screen, usually one to
  four, again only when a live pass has redrawn it. A viewer who stays zoomed in on a busy
  place through an evening downloads an estimated 1 to 4 MB an hour more, a few hundredths of
  a cent of network egress; each tile is one more request to the page's function.

Map tiles are small (a few MB for a well-travelled world; the live folder can hold a second
copy of the tiles that changed) and are not expired by a lifecycle rule; deleting a world leaves its tiles under `maptiles/<world>/` until you remove them by hand.

[Waypoints](#waypoints) are a layer of this map (`functions/static/map.js`, the words and the
reading of the server's answer in `maptools.js`): the browser treats the list as untrusted like
everything else, and builds the Drop pin and Remove buttons and the Icon and Display boxes only
for someone the server says may use them. A waypoint's icon is one of 14 bitmaps of our own, 7 by
7 like the map's other icons (`MAP_WP_ICONS` in `maptools.js`): nothing of Mojang's, and nothing
can be uploaded, so there is no picture to check.

**The map's settings** are in Server settings › Map, which only the owner gets
(`map.spoilers.set`, `map.positions.set`), and nowhere on the map: the map shows no setting, no
lock and no hint about one. Both are kept in the settings record (`settings.json`, or `mc-config`
without a state bucket) and written like every other setting, so a change made from settings that
have moved on is refused (409) and changes nothing. *This world*: **Allow spoilers on the map**
(`map_spoilers` with the world, there only while it is on; a new, adopted or migrated world is
off), and the world's waypoint presets. *All worlds*: **Show player positions to friends**
(`positions_to_friends`, above). Allowing spoilers lets that world's seed out, as follows, and
with it gives the map its [Predicted](#predicted) group.

<a id="the-seed"></a>**The seed** has one way out, and only while the owner allows spoilers for
the world.

- **Reading it (the VM).** `mc-agent` keeps `map_spoilers` from its copy of the settings and
  looks at it at every turn of its loop. Only while it is on for the world that is running does it
  pass `--seed` to `mc-map`, in the pass after a session and in the live passes alike. Then, and
  only then, `mc-map` reads the seed: in a 26.x save from
  `<world>/data/minecraft/world_gen_settings.dat` (`data.seed`; checked against worlds made by
  vanilla 26.4.1, where `level.dat` no longer holds it), in an older save from `level.dat`
  (`Data.WorldGenSettings.seed`), and the game's version from `level.dat` (`Data.Version.Name`).
  It writes `seed.json` beside the map's files: the world's name, the seed as text (a 64-bit whole
  number; a browser's numbers stop at 2^53) and the version. Without `--seed` no spec names the
  seed, so it is stepped over like any other tag, and a `seed.json` from an earlier run is removed
  before anything else is done. A save's files are untrusted: a missing file, a link, a tag that
  is not a long, a file that is too large or inflates past the limit all end in "no seed", never
  an error, and the map is drawn all the same.
- **Uploading it.** The agent looks at the setting again when it uploads. If it is off, the local
  file is removed and nothing is sent. If it is on, the file is built again from a checked number
  and version and sent to `maptiles/<world>/seed.json` with the same signed policy as the map
  (the folder of the world that was started, and no other). It is sent at every pass and no note
  of it is kept, because the page may have deleted it meanwhile; it is not counted as a change to
  the map and is never written to a log.
- **Giving it out (the page).** `GET /api/map/seed` needs the key (`map.view`), reads the current
  world's setting from the record **on every request** (not from the copy the page keeps for a
  few seconds; if the record cannot be read the answer is no), and only then reads the file. It
  answers `{"seed", "version"}` with `Cache-Control: no-store`, built again from a checked number
  and version, the same for the owner, a moderator and a friend. It is a 404 while the setting is
  off, when there is no file yet, and when the file is not for this world. No argument picks a
  world, so another world's seed is never returned. The seed is in no other answer: not
  `/api/map`, the markers, a tile, or the status. (`/api/map` says only *whether* there is one
  to give: `"predicted": {"version"}`, the game's version, when the setting is on and the file
  is there and good. The page looks at the file for that at most every half minute and keeps
  the version from it, never the seed.)
- **Taking it back.** Switching the setting off saves the setting first and then deletes
  `seed.json` from the bucket at once (also when a world is deleted). A file the VM sent in the
  moment it was being switched off is deleted when the map is next looked at; it is never served
  meanwhile, because the setting is read first. A seed someone already fetched cannot be taken
  back, which is why switching on asks first.

<a id="predicted"></a>**Predicted** is a group of the World map's Layers menu, between Explored
and Tools, for a world whose owner allows spoilers and whose seed the server has: biomes, the
structures the [Seed map](SEED-VIEWER.md) shows, strongholds and slime chunks, worked out in
the visitor's browser by the same engine. It is the same for the owner, a moderator and a friend.

- **When it is there.** Only when `/api/map` says `predicted`. Until then the page holds none of
  it: `functions/static/mappred.js` and the engine's two scripts are loaded when that first
  arrives, from addresses in the page's head (`<link rel="mc-predicted">`, which a browser does
  not fetch by itself). For any other world there is no group, no greyed row and no line about a
  setting.
- **When the seed is asked for.** Every layer starts unticked; ticks are kept on the device
  (names of layers, nothing else). `GET /api/map/seed` is called, and the engine's worker
  started, only when a Predicted layer of the dimension being looked at is ticked, when Find
  nearest is asked for a kind marked "(predicted)", or when **Show this world's seed** is
  pressed (that one starts no engine). The seed is held in a variable of the map's script: not
  in the address, not in storage, and in no request but that one. It is asked for again after a
  reload and each time the map is opened. If the server refuses it (spoilers were switched off
  meanwhile) everything predicted is dropped and the engine stopped; otherwise that happens
  with the next `/api/map`, at most a minute later.
- **The other map.** At the foot of the menu a **Seed map** button leads to `/seed`
  ([SEED-VIEWER.md](SEED-VIEWER.md)), for any seed someone types; its **World map** button
  leads back. Both are plain links that carry no seed, and `/seed` calls no API, so it can show
  nothing of this world.
- **The version.** There is no version picker and no seed box: the rules are those of the
  server's game version, or the newest the engine has when the game is newer than that (a
  26.x server is predicted by the rules of 1.21.4, and the group says so). A game older than
  1.18, or a version that cannot be read, has no group.
- **How it is drawn.** A predicted place has a dashed, open frame (a real one is solid) and its
  name ends in "(predicted)"; Find nearest's answer ends in "Predicted, not confirmed."
  Predicted biomes are flat, dimmed and hatched, and drawn only where nobody has been: the
  explored land of the frame is cut out of them. **Also over explored land**, under Biomes,
  lays them over everything at half strength instead; **Highlight biome** dims all but one.
  The terrain, the waypoints and the "Terrain as of" stamp are drawn as before.
- **The engine and the page's policy.** The engine is WebAssembly, compiled in a worker. A
  worker goes by the policy its own script arrived with, and `/static/seedmap/worker.js` has
  carried `'wasm-unsafe-eval'` since the Seed map; the main page's policy is unchanged.
  Checked in Chrome (`tests/browser/predicted.mjs`); a browser that held a worker to the page's
  policy instead would say "The predictions could not be worked out in this browser."

## Endpoints

All routes are in `functions/main.py` (`_page`, `ROUTES`, `ACTIONS`). Nothing lives under `/__/`,
which Firebase Hosting keeps for itself.

| Route | Who | What |
|---|---|---|
| `GET /` | anyone | The page itself, never cached. It does nothing without the key in the fragment |
| `GET /privacy` | anyone, no key | The privacy note, built from [PRIVACY.md](../PRIVACY.md) |
| `GET /<static file>` | anyone | Scripts, styles, textures, font, icons from a fixed list read at deploy time, asked for by content hash (`?v=…`) |
| `POST /signin` | Google's form POST | Finishes a Google sign-in (see the [Security model](#security-model)) |
| `GET /api/status` | key | Status, address, and what the caller's role may see |
| `POST /api/start`, `POST /api/stop` | key; stop needs owner or moderator | Start or stop the VM (with the map on, stop has the VM draw the map first: [World map](#world-map)) |
| `POST /api/skin` | key | One player's skin face (an image) |
| `POST /api/signin/start`, `POST /api/signout` | key | Begin a Google sign-in; sign out |
| `GET /api/logs` | key + a role that may read logs | The log viewer |
| `GET /api/backups`, `POST /api/backups/now`, `/restore`, `/export`, `/download` | key + role | Backups (through the backup function) |
| `POST /api/world/switch`, `/create`, `/delete`, `/rename` | key + role | Worlds (written to `mc-config`) |
| `POST /api/world/presets` | key + owner | A world's [waypoint presets](#waypoints) (written to `mc-config` with the world's settings) |
| `GET /api/map/seed` | key | The current world's [seed](#the-seed) and game version, only while its owner allows spoilers; 404 otherwise. Never stored |
| `POST /api/world/spoilers`, `POST /api/map/positions` | key + owner | The [map's settings](#world-map): a world's "Allow spoilers on the map", and "Show player positions to friends" |
| `POST /api/players` | key + role | Allowlist and operators |
| `POST /api/roles` | key + owner | Add or remove moderators; with web chat, link a Minecraft name to one (`roles.json`) |
| `GET /api/chat/token` | key + owner or moderator | [Web chat](#web-chat): a 20-minute sign-in token for the live connection to Firestore |
| `GET /api/chat` | key + owner or moderator | The chat's new lines through the page: the fallback while the live connection is down (asked every 2 s; one shared read a second) |
| `POST /api/chat/send`, `POST /api/chat/off` | key + owner or moderator; `off`: owner | Send a message into the game (1 every 2 s and 10 a minute an account, 30 a minute for the page); turn web sending off |
| `GET /api/map/waypoints` | key | The current world's [waypoints](#waypoints) (`?world=`: owner only) |
| `POST /api/map/waypoints/add`, `/remove` | key + owner or moderator | Drop a pin; remove any waypoint |
| `POST /api/map/waypoints/edit` | key + owner or moderator | Change any waypoint's name, icon and display |
| `GET /api/map/height` | key + owner or moderator | The Y a pin dropped at `?dim=&x=&z=` would get, from the map's [heights](#world-map); null if there is none |

Every request but the public ones needs the key in a header, and the page's own `Origin`. A missing
or wrong key, or an unknown route, gets the same 404. What each role may do is the `PERMS` table;
see [Moderators](./OPERATIONS.md#moderators).

## Storage

- **World disk** `minecraft-world` (pd-balanced, `prevent_destroy`), mounted at `/mnt/world`:
  - `/mnt/world/data`: the server's `/data` (every world, the allowlist files, mods, `logs/latest.log`).
  - `/mnt/world/compose.yml`: regenerated from Terraform variables on every boot.
  - `/mnt/world/mc-stats.json`: the usage ledger (root only, outside the container's `/data`; at
    most 200 players, 45 days of daily totals). Deleting it resets the stats.
  - `/mnt/world/mc-boots.json`: start-up milestone timings, last 5 starts per world.
  - `/mnt/world/.mc-backup-marker`: the backup change marker.
  - `/mnt/world/mc-waypoints/<world>.json`: the waypoints saved in the game (root only, outside the
    container's `/data`).
- **Boot disk** (pd-standard): the OS and Docker images only.
- **Snapshots** `mc-world-*`, labelled `mc-backup=world`: the backups (see [Backups](#backups)).
  The label `mc-seen-chg` on the disk keeps the last marker seen before a shutdown.
- **Exports bucket** (private): `exports/` holds world .zip downloads (deleted by a lifecycle rule
  after a day); `logs/` holds the last 3 sessions' cleaned logs (deleted after 14 days);
  `maps/<world>/waypoints-game.json` and `waypoints-page.json` hold the [waypoints](#waypoints) (no
  expiry; a deleted world's two files stay until removed by hand).
- **Secret Manager:** the start link's key (generated by Terraform, or `start_token`), and
  `mc-duckdns-token` (optional, its value added by hand, never in Terraform);
  `mc-session-key` (with sign-in set up; its value stored by `scripts/session-key.sh`, never in
  Terraform).
- **State bucket** `mc-state-<random>` (private, versioned, `prevent_destroy`): `settings.json`
  (the record of the world and player settings) and `roles.json` (moderators added on the page),
  with up to 50 earlier versions of each. See [Where the settings live](#where-the-settings-live).
- **VM metadata:** `mc-config` (a copy of `settings.json` the page pushes for the agent; Terraform
  ignores it), `mc-defaults` (the first allowlist and ops from tfvars: used only to make the record
  the first time), `mc-export` (a pending .zip upload URL), `startup-script` with `mc-agent-py` and
  `mc-map-py` (the agent and the map renderer it fetches at boot; from Terraform). `mc-roles` (moderators,
  before the state bucket) is read once to move it into `roles.json`, then removed.
  With web chat on: `mc-chat` (which database the agent relays to; from Terraform). The linked
  Minecraft names and the off switch are kept with the moderators (`roles.json`).
- **Firestore** (only with `web_chat`): the database `mc-chat` holds the current session's chat,
  at most 200 lines, deleted when the server stops ([Web chat](#web-chat)).
- **VM labels:** `mc-budget-lock`, `mc-restore`.
- **Guest attributes** (gone when the VM stops): `mc/state`, `mc/stats`, `mc/boot`, `mc/backup`,
  `mclog/tail`.
- **Terraform state:** a private, versioned GCS bucket in the project. It contains the generated
  tokens.
- **The browser:** `localStorage` keeps the link's key (after the full link worked once), scene
  settings, the Minecraft name for the character, the last start-up medians and the world map's
  own choices (which layers are on, what is folded, "Prominent only" and the names of the waypoint
  icons switched off; never a player's name); `sessionStorage`
  holds the key during a Google sign-in and the skins fetched in that tab. The sign-in itself is the
  `__session` cookie (24 hours).
- **The start page** holds no data of its own beyond memory: the in-memory start cap, the last 50
  warnings and errors, cached Google certificates, the cached session key, and the settings and
  moderators read from the state bucket (at most 10 and 5 seconds old).

### Where the settings live

The VM is the most disposable thing here: replacing it (`terraform apply -replace`, a change to a
boot-disk field, a zone move, a delete in the console) wipes its metadata. So the settings the owner
makes on the page are recorded off the VM, in the state bucket (`state.tf`, `functions/state.py`),
and metadata only carries a copy to the agent, which has no credentials for the bucket (none at
all unless [web chat](#web-chat) is on, and then only for the chat database) and reads it as before.

- **The record:** `settings.json` holds exactly what `mc-config` holds (worlds and their settings,
  the current world, players and ops, the delete queue, `rev`). `roles.json` holds the moderators
  added on the page and their history. They are separate objects so that rolling the settings back
  can never bring back a moderator the owner removed, and the VM never needs the addresses (anything
  in metadata can be read from inside the VM).
- **Writes:** read the object and its generation, change it, write it with `ifGenerationMatch`
  (the commit point), then push `mc-config` with the metadata fingerprint, retried on a fresh read
  if the fingerprint moved. A change made from an older copy is refused with "changed somewhere
  else" (409) and nothing is written. If the push fails after the commit, nothing is lost.
- **Precedence and recovery:** the record wins. On every status check the page compares
  `mc-config` with the record and pushes the record again if they differ (the VM was replaced or
  its metadata reset, a push failed, the record was rolled back). Start does the same before it
  boots the VM. If the record can't be read, Start goes ahead on the VM's own copy, and is refused
  only when the VM has none. A rolled-back record gets a `rev` above the one the agent last saw, so
  the agent applies it, and an empty delete queue (an old version may list a world restored since).
  A push that has to be retried reads the record again first, so it never puts an older version
  back over a newer one another copy of the page pushed.
- **A VM nobody started from the page** (Terraform boots a replaced VM itself, or a start from the
  console): `vm.tf` sets `mc-settings-record = "required"`, and with it the agent never falls back to
  `mc-defaults`. A boot without `mc-config` waits for the page to push it (opening the page does)
  and powers the VM off after 20 minutes if it doesn't come; the running agent ignores an
  `mc-config` that disappears instead of applying the seeds. Removed players and moderators
  therefore stay removed whatever happens to the VM, even before anyone opens the page.
- **The stamp:** the copy carries the generation of the record it came from (`gen`; both
  validators drop keys they don't know). A copy without it and with a `rev` at least the record's
  was written by older page code after the record (a downgrade, or the old revision for a moment
  during a deploy), so the record takes it instead of overwriting the change.
- **Migration:** on the first read with no `settings.json`, the page creates it (only if still
  absent: generation 0) from the VM's `mc-config`, or from `mc-defaults` if there is none. Likewise
  `roles.json` from `mc-roles`, after which `mc-roles` is removed from metadata. An object that
  exists but isn't valid is never replaced or re-seeded: the page shows the VM's copy and refuses
  changes until it is fixed (fails closed).
- **Not covered by snapshots:** a disk restore brings back worlds, not the settings that describe
  them. Settings versions are kept by time, so the version from the moment of a backup can be put
  back by hand ([OPERATIONS.md](./OPERATIONS.md#settings-where-they-live-recovery-and-rollback)).

## Waypoints

What players and moderators do with them is in [OPERATIONS.md](./OPERATIONS.md#waypoints). The code
is `functions/waypoints.py` (the page, and the JSON the map draws, described at the top of the
file), one section of `scripts/mc-agent.py` (the game), and `waypoints.tf`.

**Icon and display.** Every waypoint has an icon (one of a fixed 14) and a display (`normal` or
`prominent`), independent of each other. A preset is a word of the world (`+home`) that fills the
two in when a waypoint is made, and names it if no name was typed; the waypoint does not remember
its preset. The rules are written twice and kept identical, in `functions/waypoints.py` and in the
agent.

| Stored row | Fields |
|---|---|
| A game waypoint (12) | `[id, name, player, dim, x, y, z, at, icon, display, auto, edited]` |
| A pin from the page (10) | `[id, name, role, dim, x, y or null, z, at, icon, display]` |
| Either, as stored before icons (8) | the first eight; read as icon `pin`, display `normal`, `auto` 0, `edited` 0 |

- `auto` is 1 for a waypoint saved without a name. Only the plain part of its name is stored
  ("home", "home 2", "pin"). "mossy_fox's home" is put together when it is shown, and only for
  someone who may see who made it (`waypoints.shown_name`).
- `edited` is the time of the last change from the page that the agent wrote into the row (0: none).
- An old row is rewritten in the long form the next time the agent saves the world's list. Nothing
  has to be migrated by hand.

**Presets** are kept with each world's settings (`presets` in `mc-config`: `[[word, icon,
display, name]]`), so they need no new storage and no new grant, and the agent reads them from
the settings it already reads. None stored means the seven every world starts with. A list is
checked whole on the page and again by the agent (a word is `[a-z0-9]{1,12}`, not `big` or
`normal`, no word twice; a known icon and display; a name of at most 20 valid characters after
an optional `{player}'s `; at most 12): one that fails is refused, never repaired, and the agent
then uses the starting seven. Only the owner may set them (`waypoints.presets.set`).

**Three stored objects, one writer each.** The VM has no service account, so it can't write to the
bucket, and the page must answer while the VM is off.

| What | Only writer | Read by |
|---|---|---|
| `/mnt/world/mc-waypoints/<world>.json` on the world disk: the game's list | `mc-agent` | the agent, which publishes the current world's list in guest attribute `mc/waypoints` (it rides in the page's one guest read per 10 s) |
| `maps/<world>/waypoints-game.json` in the exports bucket: a copy of that attribute | the backup function, in the every-minute job that already saves the log tail (one more guest read a minute) | the page, while the VM is off |
| `maps/<world>/waypoints-page.json`: the page's pins, and the removals (`gone`) and name, icon and display changes (`edits`) made on the page to game waypoints | the page | the page |

With one writer per object nothing is merged on write, so there is no lost update; the page merges
on read. The page tells the agent what was removed, and how many pins count toward the world limit,
in the VM's own metadata (key `mc-waypoints`, written only by the page through the same
`set_metadata_key` as `mc-config`; Terraform ignores it). If that write fails, or more than 200
removals are waiting, a later read of the list brings the key up to date (at most once a minute).
The limits reach the agent in metadata `mc-waypoint-limits`, set by Terraform.

**A change made on the page to a game waypoint.** The agent stays the only writer of the game's
list, so the page does not touch the row. It keeps the change in its own file (`edits`:
`{id: [icon, display, when]}`, plus the new name when it renames), shows it at once, and hands it
to the agent in the same metadata key (`set`: `[[id, icon, display, when]]`, again plus the name for
a rename; at most 200 a world at a time). A renamed row loses `auto` (it is called what was typed);
a name its player already uses by the time the agent reads it is left out, and the rest of the
change taken. Only a rename carries the name, so a page or agent from before renames (a rollback)
drops the renames still on their way and nothing else. The agent writes a
change into the row only if its `when` is later than the row's `edited`, and stamps the row with
it. So each change is applied once: what the maker does afterwards with `!wp` is not undone when
the agent reads the same key again. The page gives every change a `when` later than the row's
stamp and than the change it replaces, and forgets a change once the row's stamp has reached it or
the waypoint is gone. A pin is the page's own and is changed in place.

**What is granted** (`waypoints.tf`; conditions on the object name's start *and* end; no list):

| Identity | Permission | Scope |
|---|---|---|
| `mc-start-page` | objects: create, get, delete | `maps/<world>/waypoints-page.json` only |
| | objects: get | `maps/<world>/waypoints-game.json` only |
| `mc-backup` | objects: create, get, delete | `maps/<world>/waypoints-game.json` only |

**What is trusted, and what isn't**

- **Chat.** A log line counts only when the whole line is the game's own chat line by a player and
  starts with one of the five commands (`!save`, `!home`, `!wp`, `!unsave`, `!waypoints`): vanilla's line, or Forge's from exactly the server's logger
  (`net.minecraft.server.MinecraftServer`). Paper's and Fabric's line shapes are not accepted, so
  the commands do nothing on those server types. A line from any other logger never counts, so a
  mod that copies text into the log under its own name can't speak for a player; `/me`, `/say` and
  a message that merely contains a command don't match either. The sender must be on the page's
  allowlist, and for `!unsave` and `!wp` the server must confirm they are online.
  What this does not stop: a mod that makes the *server itself* write `<name> text` on that logger,
  such as a chat bridge relaying outside messages in exactly that form, or a nickname mod. Such a
  line is indistinguishable from chat, so it can act as that player if they are allowed and (for
  `!unsave` and `!wp`, and in effect for `!save`) online. The advice for owners is in
  [OPERATIONS.md](./OPERATIONS.md#waypoints).
- **Names.** A waypoint's name must pass the rule (1-24 plain characters) before anything is done
  with it, and is never echoed back when it doesn't. A `+` is not one of those characters.
- **Options.** What follows the command is split at single spaces. A part that starts with `+`
  is an option: the rest of it, in small letters, must be a whole word of `[a-z0-9]{1,12}`, or the
  line does nothing and the answer does not repeat it. A word is only ever looked up in three
  fixed places, in this order: the world's presets, the 14 icon names, the two displays (`big`,
  `normal`). One that is in none of them saves and changes nothing; the answer names it ("There is
  no +boat", which by then is known to be at most 12 small letters and digits) and lists the valid
  ones. An option is never part of a file name, and reaches the console only inside that answer,
  as JSON made by the encoder.
- **The console.** The only commands sent are `data get entity <name> Pos|Dimension` and
  `tellraw <name> <json>`, as argument lists without a shell, with a name that passed the
  allowlist's name rule and JSON made by an encoder. The console's answers are matched whole and
  must name the player who asked.
- **The VM.** The page cleans the VM's list row by row, never lets it touch another world's copy,
  and ignores a list dated in the future. Anything on the VM can still publish a wrong list for the
  *current* world, as with `mc/state`.
- **The browser.** The role is checked on every request (`waypoints.add`, `waypoints.remove`,
  `waypoints.edit` and, for the owner alone, `waypoints.presets.set` in `PERMS`); friends only
  read. An icon and a display sent by the browser must be one of the fixed values, and a pin's Y
  is never taken from the browser. Who saved a waypoint is a player's name, so friends get it only
  when `show_online_names_to_friends` is on. While it is off a friend is also sent no waypoint
  whose icon is `home`, whoever made it, whatever it is called and whether the icon came from the
  game or from a change on the page not yet written into the row (a home says where somebody
  lives), and a waypoint saved without a name reaches them as its plain part only. A pin stores
  the role, never an address. Names, and a preset's word and name, are put on the page with
  `textContent` or as the value of an input.
- **One instance.** The page file is changed under an in-process lock, which relies on the page
  running as one instance (`page.tf`), as its other in-memory state does.

A new world that reuses a deleted world's name starts empty: the page and the agent both ignore
anything made before the world's `created` time, including the old world's entry in `mc-waypoints`.

## Web chat

Optional and off by default (`web_chat`). Everything an owner needs is in
[WEB-CHAT.md](./WEB-CHAT.md): turning it on, who can read and send, cost, the alternatives. The
code is `chat.tf` and `firestore.rules`, `functions/chat.py` (the page), one section of
`scripts/mc-agent.py` (the VM) and `functions/static/chat.js` with `chat-push.js` (the browser).

**One Firestore database, three users.**

| Who | Identity | Does |
|---|---|---|
| `mc-agent` on the VM | service account `mc-vm-chat`, token scoped to Firestore | writes the lines, keeps the newest 200, picks up waiting web messages once a second, wipes the session at stop |
| The page function | the page's service account | checks and writes web messages, signs the owner's and moderators' token, reads new lines for them while their push is down (at most once a second, shared), wipes a session left behind by a preemption |
| The owner's and moderators' browsers | a custom token signed by the page, good for 20 minutes: one shared user, `mc-chat-viewer`, no e-mail | read only, under `firestore.rules`: the current-session pointer and that session's lines, pushed as they are written (about 1 s) |
| Friends' browsers | none: the page link's key only | nothing. Every chat route refuses them (`chat.read` is owner and moderator), and they never talk to Firestore. They still see who is online in the same window, as elsewhere on the page |

A line has a kind `k`: `chat`, `join`, `leave`, `death`, `adv` and `web` carry the player's (or
linked) name in `who`; `sys` (what the server announces and what commands answer) always has
`who` = `""`. The page function and the browser both drop a `sys` line that names anybody, and
any kind they don't know.

Documents: `meta/current` (the session id), `sessions/<sid>/lines/<n>` (the feed) and
`sessions/<sid>/out/<id>` (web messages waiting for the game, which no browser can read).

**This is the one place the VM has a Google identity.** Where these docs say "the VM has no
service account", that holds with `web_chat` off. With it on, the VM's account can read and write
the chat database and nothing else: both service accounts get one custom role with five document
permissions, granted on the project with the IAM condition
`resource.name == "projects/<project>/databases/<database>"` (Firestore databases have no IAM
policy of their own). The VM's account has no other grant, the token's scope is
`https://www.googleapis.com/auth/datastore`, and the startup script keeps containers away from the
metadata server (below). The page's account also gets `iam.serviceAccounts.actAs` on `mc-vm-chat`, on that
account only: Compute Engine requires it of anyone who sets metadata on a VM that has a service
account.

**Containers and the metadata server.** On every boot, with or without web chat, the startup
script drops what containers send to `169.254.169.254`, except DNS (port 53, UDP and TCP): on this
image that address is also the VM's resolver, and containers ask it directly. The token endpoint
is on port 80, which is dropped. The rule sits in the raw table's `PREROUTING` chain, which
doesn't depend on Docker's chains, and again in `DOCKER-USER`. Before the server starts, the
script proves both effects from a throwaway container (a name resolves, tested on the Minecraft
container's own Docker network when it exists; the metadata server doesn't answer), and on a VM with a service account it won't start the server if the metadata
server answers. The VM's subnet is IPv4-only (`vm.tf`), so there is no IPv6 way to the metadata
server to block.

**Only accounts the owner named hold a token.** A token can be used to query Firestore directly
without limit, which neither rules nor the page can slow down, and the owner decided that the
chat, reading included, is for the owner and moderators. So friends (anyone with the link) get no
token and no chat line, and can cause no Firestore read. A
misused moderator token is the remaining worst case, for up to 20 minutes after the moderator is
removed ([Cost](./WEB-CHAT.md#worst-case-a-token-is-misused)). The rules accept any token with the
`mc_chat` claim signed by a service account of the project; here only the page's account can sign
as itself.

**Sending is limited on the server**: 100 characters, one message every 2 seconds and 10 a minute
for an account, 30 a minute for the page. The agent has its own cap of 40 a minute as a backstop.
The browser doesn't make the sender wait: up to 5 messages queue there, show as "sending…" and go
out at the allowed rate. The queue is a convenience only; the limits don't depend on it.

**A message is said once.** The browser gives each message a 16-hex id and reuses it when it
retries (a send with no answer is abandoned after 15 seconds). The page function answers a repeat
of an id within 120 seconds as success, and writes the outgoing document with a must-not-exist
precondition; the agent remembers handled ids for 150 seconds. The VM takes a message for 12
seconds after it was sent, checked again right before the command, which has a 10-second timeout.
The page calls a message NOT SENT at 30 seconds, by which time the VM can no longer say it.

**What the feed can be trusted for.** The agent takes only whole lines written by the server's own
thread and logger, as it does for [waypoint](#waypoints) commands. A mod inside the server can
write through that logger too, so it can fake any kind of line, chat included. Short of a mod: on
Minecraft 26 the server's own announcements (`/say`, `/me`, command feedback) carry its system
mark and are shown as `sys`, never as a player's chat; but joins, leaves, deaths and advancements
carry the same mark, so an announcement worded exactly like one for an allowlisted name is still
taken as that event. Before 26 only the `/say` and `/me` shapes are recognised as `sys`. Not
relayed at all: rcon housekeeping, errors and warnings, addresses (scrubbed), and more than 20
`sys` lines a minute.

The rules, the IAM condition and the metadata block are tested here as text and by unit tests
only: [the checks to run after the first apply](./WEB-CHAT.md#checks-after-the-first-apply).

What a compromised VM gains, and what else is new (Identity Platform, a public API key, the shared
sign-in user), is in
[WEB-CHAT.md](./WEB-CHAT.md#the-security-trade-off) and
[decision 18](./DECISIONS.md#18-web-chat-the-vm-gets-one-narrow-identity).

The page's CSP gains two addresses in `connect-src` when the feature is on
(`firestore.googleapis.com`, `identitytoolkit.googleapis.com`); nothing else changes.

## Security model

- **One secret link, and a Google sign-in for the owner and moderators.** The link's key only opens
  the page: without it nothing answers (every miss is the same 404). With it, anyone can view
  status and start the server (and switch worlds only if `friends_can_switch_worlds = true`).
  Everything else depends on **who is signed in with Google**: an account in `owner_emails` can
  also stop it, start it despite the budget-lock label, and manage worlds and players; an account
  in `moderator_emails` can do [part of that](./OPERATIONS.md#moderators). Every such action and every
  owner-only field (worlds, seeds, disk, players, budget) is checked **on the server**: one
  function (`caller_role` in [`functions/main.py`](../functions/main.py)) decides who the caller is, and one table
  (`PERMS`) says what each role may do; a friend's status response never contains them.
  That only applies while the page is reachable: over budget, the page is closed to everyone
  (see [Budget lock](./OPERATIONS.md#budget-lock)).
  - **There is no owner link or owner key.** (There was one until this version; it is gone, and an
    old owner link gets the same 404 as any wrong key.) The trade-off is deliberate: before, the
    owner needed a secret link *and* the Google account; now the Google account is enough for
    anyone who has the link, and every friend has it. What you gain is that there is no owner
    secret to leak, forward or lose, and that taking a role away is one line in tfvars. What it
    costs is that **the owner role is exactly as safe as the Google accounts in `owner_emails`**,
    so protect them with 2-Step Verification (a passkey or security key is best). There is
    deliberately no break-glass key: it would be a permanent way to be the owner that skips that
    protection. If you lose the account, change `owner_emails` and apply.
  - **The key alone is a friend**: so is an expired sign-in, any other Google account, or a page
    where sign-in isn't configured (`owner_emails` or `google_oauth_client_id` empty). It fails
    closed: there is no way to be the owner without a valid sign-in.
  - At sign-in the server verifies the Google **ID token** once: Google's RS256 signature
    (certificates fetched from Google and cached for an hour), audience = your client ID, issuer =
    Google, not expired, the sign-in attempt's `nonce`. It then issues the page's **own session**
    (below), valid 24 hours. On every request it checks that session's signature and expiry and
    looks its e-mail up in `owner_emails` / `moderator_emails` / the Roles list **as they are now**,
    so removing someone takes effect on their next request. A session is never looked at without
    the valid key.
    Owner addresses are never sent to the browser or logged; the moderator list is sent only to
    the signed-in owner (Server settings › Roles). A friend's page only learns that sign-in exists.
  - **Moderators** are a Google sign-in by an account in `moderator_emails`
    ([what they can do](./OPERATIONS.md#moderators)). An address in both lists is an owner.
    Operator changes are owner-only (an operator has full in-game control), and a moderator can't
    remove an operator or the owner's own player (`owner_minecraft_name`). A
    permission that isn't in the table is refused for everyone, and the page only *hides* what a
    role can't do; the server refuses it regardless. A test checks every route against every role.
  - The token is an identity proof only (no access to your Google account; the only scopes asked
    for are `openid email`). Google makes it valid for an hour, which is why the page doesn't keep
    it but issues its own session.
  - **Signing in is a plain redirect** (OpenID Connect, `response_mode=form_post`): the page asks
    the server for Google's sign-in address, the browser goes there, and Google sends it back
    with a form POST to `/signin`. No script, frame or style of Google's is ever on the page, so
    the CSP is same-origin only, with or without sign-in, and nothing depends on pop-ups or
    third-party cookies.
    - The address sent to Google holds the public client ID, the return address and two hashes.
      Never the key (it stays in the tab's `sessionStorage` while the browser is away), never an
      e-mail address. The token comes back in a POST body, never in a URL.
    - **One cookie, named `__session`**, does both jobs below. Firebase Hosting passes no other
      cookie on to the page, so there is one, on every address (`Secure`, `HttpOnly`, `Path=/`,
      no `Domain`).
    - Each attempt puts a random value in it (`SameSite=None` because Google's POST is cross-site,
      10 minutes, removed on return). `/signin` accepts an answer only if its `state` matches that
      value **and the address the attempt began on**, and the token's `nonce` matches them too:
      only the browser that started a sign-in can finish it, only on that address, and only with a
      token issued for that attempt. Anything else (a made-up request, a sign-in that took longer
      than ten minutes) just lands on the page, not signed in, and is not written to the owner's
      log viewer. A request to `/signin` that brings no attempt changes no cookie, so another
      site can't use it to sign you out.
    - The accepted sign-in then replaces the attempt in the same cookie (`SameSite=Lax`, 24 hours)
      as the page's own session, described in [The 24-hour session](#the-24-hour-session). A
      sign-in can't be started while an owner or moderator is signed in (sign out first), so one
      that is begun and abandoned never costs anybody their session.
    - **What the one cookie costs.** The two cookies it replaces had the `__Host-` name prefix,
      with which a browser itself refuses a cookie that isn't `Secure`, host-only and `Path=/`. A
      cookie called `__session` can't have it. The same three attributes are still set, and what
      the prefix guarded against is covered otherwise: the addresses Terraform prints
      (`…a.run.app` and `…web.app`) sit directly under entries of the public suffix list, so no
      other site under them can set a cookie for this one, and all of
      `.app` is HTTPS-only in browsers (HSTS preload), so nothing can plant one over plain HTTP.
      If a cookie were planted all the same, the worst outcome is being signed in as somebody
      else's Google account, which is a friend unless it is in your lists.
    - **The page answers only on its own addresses**: its `run.app` address and, if set, the
      `web.app` one from Terraform. The return address given to Google and the `Origin` check are
      built from the address the request came in on, and only if it is one of those. Behind
      Hosting that address arrives in a header (`X-Forwarded-Host`) that anyone could also send
      to `run.app` directly, which is why it is only believed when it names one of the page's
      own addresses; Google additionally refuses any return address not registered in the client.
    - **The cookie alone does nothing.** Every request still needs the key in a header, which
      another site can't send, and a request whose `Origin` is another site is refused as well.
      **Sign out** removes the cookie.
  - <a id="the-24-hour-session"></a>**The 24-hour session** (`functions/main.py`, `make_session` /
    `read_session`). The cookie holds `a.` + base64url(payload) + `.` + base64url(HMAC-SHA256), where
    the payload is `{"v": 1, "sub", "email", "iat", "exp"}`: the Google account id, its verified
    address (empty if Google had none), when it was issued and `iat` + 24 h. Nothing else, and
    nothing the person it belongs to may not see. The MAC covers a fixed context string plus the
    payload exactly as sent.
    - **Can't be forged or altered:** the key is 64 random characters, only in Secret Manager. The
      signature is compared in constant time (`hmac.compare_digest`) and nothing in the cookie is
      decoded before it matches. Size and shape are checked first (at most 1 KB).
    - **Can't outlive its expiry:** the server refuses it once `exp` has passed, whatever the
      browser kept, and also refuses one issued in the future, one claiming to last more than 24
      hours, or one with another version number. Within its 24 hours a copied cookie works like
      the original (as Google's token did for its hour); it is `HttpOnly`, `Secure`, host-only
      and useless without the page key, and [signing everyone out](#signing-everyone-out) ends it.
    - **Grants nothing by itself:** the role is looked up from the current lists on every request.
    - **Never logged:** neither the cookie nor the key is printed anywhere; a failed key read logs
      only the error's type.
    - **Fails closed:** if the key can't be read and none is cached, a session counts as not signed
      in (state `error`: a friend). If the key has never been stored, sign-in falls back to the
      old behaviour: Google's token in the cookie, for its hour. Cookies of that old kind
      (`s.` + token) keep working until the token expires, so the upgrade signs nobody out.
    - The key is re-read every 5 minutes, and (at most every 30 s) before signing a new session
      and when a signature doesn't match, in case it was just rotated; so a rotation needs no new
      revision. One read at a time, outside the lock. If it can't be re-read (Secret Manager down,
      the version disabled or destroyed, access taken away), the cached key is used for at most
      15 minutes after the last good read, then sessions fail closed.
  - <a id="signing-everyone-out"></a>**Signing everyone out**: `$(./scripts/tf.sh output -raw
    session_key_cmd)` runs `scripts/session-key.sh`, which stores a new key and destroys the older
    versions. Every session signed with the old key is refused within about 5 minutes (an
    old-style `s.` cookie, from before the key was first stored, runs out with its hour). Signing out
    on one device only removes that browser's cookie (the server keeps no session list).
  - **Where the session key comes from, and why that way.** Terraform creates the secret
    `mc-session-key` **empty** and grants the page's service account `secretAccessor` on that one
    secret. The owner stores the value with `scripts/session-key.sh` (once after setting up sign-in,
    [CONFIGURATION.md step 6](./CONFIGURATION.md#4-owner-sign-in-google)): Python's `secrets`
    module writes 64 random characters straight into `gcloud secrets versions add --data-file=-`,
    so the value is never printed, never in a shell variable, a file, a Terraform plan or state.
    The trade-offs against the alternatives:
    - *Terraform generates it* (`random_password` + a secret version, as for the page key): no
      manual step, but the value would sit in Terraform state. The state bucket is private, but
      anyone who can read it could then mint an owner session without the owner's Google account,
      which is exactly what sign-in exists to prevent. Rejected.
    - *The page generates it on first use* (with `secretVersionAdder` on this secret): no manual
      step and never in state, but the page's identity could then replace the key, two instances
      starting together could each create one, and the page's code would need write access to a
      secret for good. Rejected in favour of read-only access.
    - *Owner-run script* (chosen): one extra command after setup, run with the owner's own gcloud
      credentials; the page can only read the key. Until it is run nothing breaks: sign-ins just
      last an hour, as before.
  - If you lose access to the Google account, change `owner_emails` and apply; gcloud
    (`start_cmd`/`stop_cmd` outputs) never depends on the page.
  - The key is 32 random characters, generated by Terraform (or supplied by you in tfvars), stored in
    **Secret Manager**, and read by the function at runtime.
  - Terraform shows the link only as a sensitive output.
  - The token sits in the URL **fragment** (`#k=…`), which browsers never send to the server, so it
    doesn't end up in request logs. The page passes it in a header instead.
  - **The page remembers the link on each device.** After the full link has worked once, the token
    is kept in that browser's `localStorage`, so opening the bare address later works too; the page
    puts the token back into the fragment (never a query string), so the address bar still holds a
    link you can copy. Anyone using that browser profile can open the page, as they could from its
    history, so on a shared computer use **Scene › Forget this link on this device**. If the server
    no longer knows a kept token (you rotated it), the page drops it and says the link isn't valid.
  - A missing or wrong token gets the same 404 as an unknown path. The page sets `no-referrer`,
    `no-store` and a strict CSP: scripts, styles, fonts, images and requests only from the page
    itself (plus `data:` images drawn on its own canvas, and the Google sign-in sources above), no
    inline script or style, no framing. All text from the server is set with `textContent`. Static files (page, scripts,
    textures, font) come from a fixed list read at deploy time; nothing else is served. The page itself is never
    cached; it asks for every other file by a hash of its content (`?v=…`), so browsers keep them for a year and
    a changed file gets a new address. A request with an outdated hash is never cached.
  - **Nothing personal can sit in a shared cache.** Behind Firebase Hosting there is a CDN. The only
    answers marked `public` are static files asked for by their current hash (the same bytes for
    everyone, never with a cookie). The page, every API answer, every 404 and the sign-in
    redirects are `private, no-store`; a static file asked for without a hash is `private`.
    A test goes through one of every kind of answer and checks this.
  - Request bodies are capped at 4 KB, and every field is checked against a strict pattern (world
    names `a-z0-9-`, usernames `A-Za-z0-9_` 3–16, seeds digits or `A-Za-z0-9_-`).
- **Rate limiting.** The start link allows one start per 5 minutes, based on the VM's own
  `lastStartTimestamp`, so that limit holds even across cold starts. There's also a cap of 4 starts an
  hour, but it lives in memory (one function instance), so it resets whenever the function scales
  to zero. Treat it as a soft limit. Starting a running server is a no-op. Worst case, someone
  with the link keeps the server running until the budget stops it.
- **Backups.**
  - The backup function has no public invoker: only Cloud Scheduler's and the page's service
    accounts can call it, and it accepts six fixed actions with strictly matched arguments.
  - Saved session logs are cleaned (same rules as the live viewer, IPs redacted) before they are
    stored, and cleaned again by the page when read back; the page reads them only through the
    backup function and only for a role that may read logs. The objects are fixed names under
    `logs/`, private, and deleted after 14 days.
  - Backup actions on the page (list, back up now, restore, download) are owner-only: the owner
    key **and** the Google sign-in, through the same check as every other owner action
    (`caller_role`, then `is_owner` / `owner_only`, in [`functions/main.py`](../functions/main.py)).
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
    once and nothing else; see [Restore and download](./OPERATIONS.md#restore-and-download) for who can read it during its 30 minutes.
  - The agent's new commands are fixed too: `save-off`, `save-all flush`, `save-on`.
- **Least privilege.**
  - The start page's service account has a custom role bound **on that one instance**: get, start, stop,
    setScheduling (Spot fallback), setLabels (budget lock), **setMetadata** (the copy of the world and
    player settings) and getGuestAttributes (the VM's progress report). On the state bucket only, it
    has objects get, create, delete (replacing an object needs delete; versioning keeps the
    replaced one) and list (so a missing object is a 404, not a 403): nothing on any other bucket. The VM gets nothing new.
  - **setMetadata is powerful.** It can change any metadata key, including `startup-script` and
    `mc-agent-py`, so
    whoever controls the start page's service account can effectively run code as root on the VM.
    The page only ever rewrites its own keys such as `mc-config` (with the metadata fingerprint, so it never
    overwrites a concurrent change), the VM has no service account to escalate further (with web chat: one
    that reaches only the chat database, which the page reaches anyway), and the
    budget is the backstop. Treat the page's identity, its source and Terraform state as VM-admin.
  - Its only project-level permission is `compute.zoneOperations.get`, so it can see whether its own start
    succeeded. Operations can't have their own IAM policy.
    With [web chat](#web-chat) on there is a second project-level grant: five document
    permissions, limited to the chat database by an IAM condition (databases have no IAM policy
    of their own either).
  - The budget function's account gets get, stop and setLabels on the instance, plus read/change of
    the IAM policy on the start page's service only, so it can close and reopen the page.
  - The VM itself has no service account. The one exception is [web chat](#web-chat), off by
    default: then it has one that reaches the chat database only.
- **Minecraft.**
  - Whitelist is enforced, and `online-mode=true` lets in only authenticated accounts. Both are merged
    after `extra_env`, so it can't turn them off.
  - `hide-online-players=true` and query are off. The IP changes every start, and `mc_port` lets you move
    off 25565, which most scanners probe.
  - The status ping itself stays on, because autostop counts players through it. With
    `enable-status=false` the server would never auto-stop.
  - RCON runs only inside the container. Its port is never published by Docker or opened in the firewall.
  - **World and player settings** go from the page to the VM as JSON in the `mc-config` metadata
    key (a copy of the record in the state bucket). On the VM, `mc-agent` ([scripts/mc-agent.py](../scripts/mc-agent.py)) validates everything again with the same rules
    (a test checks they match) and only ever runs fixed commands without a shell: `docker compose
    stop/up` and `rcon-cli` with `say`, `whitelist add/remove`, `op` or `deop`. It deletes only a
    real world folder (with `level.dat`, not a symlink, not a server folder like `config` or `mods`)
    that isn't the current world. It reports progress through the guest attribute `mc/state`; the
    page reads it at most every 10 s (Compute allows about 10 reads a minute).
  - **Usage stats** come from the server log (`/mnt/world/data/logs/latest.log`), which the container
    writes, so the agent treats it as untrusted. Only whole lines that are exactly a server-thread
    "`<name> joined the game`" or "`<name> left the game`" count, with or without the "`System chat: `"
    that Minecraft 26 puts in front (chat can't produce such a line, with or without it), and
    only the name (same rule as the allowlist) and the word joined/left are taken from them. Times
    are the agent's own clock (play time is added every 20 s while someone is online, so a session's
    length is good to about 10 s at each end). The log folder and file are never followed through
    a symlink. A session ends on a "left" line or when the server container restarts; the server's
    midnight log rollover doesn't end it (the agent finishes reading the rolled-over file first). The agent keeps a small ledger in `/mnt/world/mc-stats.json` (root
    only, outside the container's `/data`; at most 200 players, 45 days of daily totals) and
    reports a summary of at most 12 kB in the guest attribute `mc/stats`. The page reads `mc/state`
    and `mc/stats` in the same single call, validates every name and number again, and shows them
    with `textContent`. Deleting `mc-stats.json` resets the stats.
  - **Log viewer.** The VM has no service account, so it can't write to a bucket, and giving it one
    just for this would weaken that. Instead the agent publishes the log tail in one guest attribute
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
  - The start page runs at most one instance but serves 8 requests at a time, so a flood of bad
    requests or a slow start can't block status checks for everyone.
- **Supply chain.**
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
- **CI** ([`.github/workflows/terraform.yml`](../.github/workflows/terraform.yml)) has no cloud credentials. It runs `fmt`, `validate`,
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
