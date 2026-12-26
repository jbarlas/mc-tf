# Upgrading

Notes for existing deployments moving to a newer version, newest first (the last section is the oldest).

## Upgrading to the agent in a metadata value of its own

Nothing to do. The next apply changes the VM's metadata in place: it does not restart a running
server. `startup-script` shrinks from about 236 KB to 27 KB, and two keys are added, `mc-agent-py`
and `mc-map-py`, which hold the agent and the map renderer. The new script fetches and checks them
at the next start. A running server keeps the agent it started with until then.

The plan now stops, before anything changes, if a metadata value would be over GCE's 256 KiB
limit. It also stops if all of Terraform's values together would be over 384 KiB. Going back to an
older version is an ordinary apply: it removes the two keys, and the old script carries the agent
again.

## Upgrading to web chat

Nothing changes until you set `web_chat = true`: with it off (the default) the plan adds no
resource for it, and the VM keeps no service account. The page function and the VM's startup
script are redeployed as with any version (the script takes effect at the next start).

The first apply with `web_chat = true`:

- **Before it:** turn on Identity Platform for the project in the console, once. It can't be
  turned off again ([WEB-CHAT.md](./WEB-CHAT.md#turning-it-on)).
- **Stops and starts the VM if it is running**, to attach the service account `mc-vm-chat`.
  Players are dropped; the world is saved as on any stop. Apply while the server is off and
  nothing is interrupted: a stopped VM stays stopped.
- Enables four APIs (Firestore, Firebase Rules, Identity Toolkit, API Keys). If the apply stops
  because one "has not been used" yet, wait a minute and apply again.
- Creates the Firestore database `mc-chat`, its rules, a browser API key, the service account and
  two custom roles, and gives the page's service account the right to act as `mc-vm-chat` (it
  needs that to keep saving settings to the VM).
- Afterwards, run the [checks after the first apply](./WEB-CHAT.md#checks-after-the-first-apply):
  none of this has run in a real project yet.

With or without `web_chat`, this version's startup script also keeps containers from the VM's
metadata server at each boot (DNS, which is at the same address, still gets through), and tests
that before the server starts.
The startup script grew with the chat's agent code, so the map renderer inside it is now
compressed (a metadata value holds 256 KB at most). Nothing to do: it is unpacked at boot.

The chat adds one metadata key, `mc-chat`, which Terraform owns: it is deliberately not in the
VM's `ignore_changes`, so that list is as the settings-record upgrade below left it. The linked
Minecraft names and the chat's off switch are kept in `roles.json` in the state bucket with the
moderators, not on the VM.

Setting it back to `false` undoes all of that except Identity Platform, and stops and starts a
running VM once more ([what stays](./WEB-CHAT.md#turning-it-off)).

## Upgrading to the settings record in Cloud Storage

`./scripts/tf.sh apply` creates the state bucket (`mc-state-<random>`, versioned, `prevent_destroy`)
and lets the page's account read and replace objects in it. Nothing else to do:

- On its first status check the page saves the current settings (the VM's `mc-config`, or the tfvars
  seeds if there were none) as `settings.json`, and the moderators added on the page (`mc-roles`) as
  `roles.json`, then removes `mc-roles` from the VM's metadata. Nobody loses a role or a setting.
- From then on the record wins: replacing the VM no longer resets the worlds, players or
  moderators ([OPERATIONS.md](./OPERATIONS.md#settings-where-they-live-recovery-and-rollback)).
- `metadata["mc-roles"]` stays in the VM's `ignore_changes` for this release, so the apply can't
  remove the key before the page has moved it.
- The apply also sets `mc-settings-record = "required"` on the VM: from then on a boot without the
  page's `mc-config` waits for it (open the page) instead of using the tfvars seeds, and powers off
  after 20 minutes. On a first install, open the page after the apply (as the setup steps say) so
  the first boot isn't kept waiting.

## Upgrading to 24-hour sign-in

With sign-in set up, `./scripts/tf.sh apply` creates an empty secret, `mc-session-key`, and lets the
page read it. Then store the key once:

```bash
$(./scripts/tf.sh output -raw session_key_cmd)
```

Nobody is signed out by the upgrade: until the key is stored, and for the rest of the hour of any
sign-in made before, signing in works as it did (one hour). Every sign-in after that lasts 24 hours.
Running the same command again later signs everybody out
([OPERATIONS.md](./OPERATIONS.md#signing-in-and-out)).

## Upgrading to the one sign-in cookie

**Run `./scripts/tf.sh init -backend-config=backend.hcl` once before the next plan**, even if you
don't set `hosting_site_id`: this version adds the `google-beta` provider (used only by
`hosting.tf`), and Terraform refuses to plan until it has been installed.

The sign-in cookie changed name (to `__session`, see the [Security model](./ARCHITECTURE.md#security-model)). After this version is
applied, anyone signed in is a friend again until they press **Sign in with Google** once more;
the old cookies are ignored and expire by themselves within the hour. Nothing changes in the Google
console unless you also set `hosting_site_id`
([A shorter address](./CONFIGURATION.md#a-shorter-address-optional-firebase-hosting)).

## Upgrading to one link

There used to be two links: the start link for friends and an owner link. Now there is only the
start link, and the owner and moderators sign in with Google on it.

- **Before you apply**, check that [Owner sign-in](./CONFIGURATION.md#4-owner-sign-in-google) works (you can open
  Server settings today), and turn on 2-Step Verification for the accounts in `owner_emails` and
  `moderator_emails`.
- `./scripts/tf.sh apply` deletes the owner key (the `mc-owner-token` secret and its generated
  password) and the `owner_link` output. Expect a few resources "to destroy" in the plan; that is
  this. If your tfvars sets `owner_token`, remove that line (Terraform only warns about it).
- **Old owner links stop working** as soon as the new version is live: they show the same error as any wrong key. Open the start link instead (`./scripts/tf.sh output -raw start_link`) and
  press **Sign in** (top-right corner). Delete the old owner link from your bookmarks and notes.
- Nothing changes in the Google console, and friends' links stay the same.

## Upgrading to owner sign-in

Applying this version turns **Server settings off** until you finish
[Owner sign-in](./CONFIGURATION.md#4-owner-sign-in-google): the page works as a friend's page (start, status,
address) in the meantime, and `stop_cmd`/`start_cmd` from the CLI work as always. Friends are
not affected. Do the console steps first and put both values in tfvars before you apply, and there
is no gap.

## Upgrading from the pop-up sign-in

Before this change the client had a *JavaScript origin* and
no redirect URI. Open the same client in the console, add `https://…run.app/signin` under
**Authorized redirect URIs**, save, then apply. Nothing else changes; the client ID stays the same.
Use the `run.app` address (the one Terraform prints). Sign-in doesn't work through the older
`cloudfunctions.net/…` address, because the way back has to be `/signin` at the top of the site.

## Upgrading to backups

1. Enable the two new APIs once:
   `gcloud services enable cloudscheduler.googleapis.com iamcredentials.googleapis.com --configuration personal`
2. `./scripts/tf.sh apply`. It adds the backup function, the scheduler job, the exports bucket and
   the grants in the table under [Backups](./ARCHITECTURE.md#backups).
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
  message in Server settings and on the title screen (fixed messages from the page, never text written
  by the VM, including when a world is refused at boot); details are in `journalctl -u mc-agent` on the VM.

## Upgrading from the previous (always-on, static IP) version

Apply this version in your **new personal project** and move the world over:

1. On the old server, run `sudo docker compose -f /mnt/world/compose.yml stop`.
2. Run `sudo tar czf /tmp/world.tgz -C /mnt/world/data .`, then copy the archive out with `gcloud compute scp`.
3. In the new stack, start the server, then hold auto-off (`sudo touch /mnt/world/data/.skip-stop`).
4. Stop the container, extract the archive into `/mnt/world/data`, and remove `.skip-stop`.
5. Start the container again.

If you apply this over an existing state instead:

- **New required variables:** `expected_project_number`, `billing_account` and `whitelist`.
  Terraform now runs only through `./scripts/tf.sh` (see [Credentials](./CONFIGURATION.md#1-credentials-a-separate-personal-gcloud-configuration)).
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
