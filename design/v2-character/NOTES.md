# Start page theme mockups: notes and implementation plan

Open `mc-start-page-mockups.html` (self-contained, works offline). Use the "Mockup controls" panel at the bottom left to switch option (A meadow, B sky island, C night camp), state, friend/owner view, spend, sky and reduced motion. Query presets also work, e.g. `?opt=b&who=owner&st=ready&tab=create&help=1`.

## Art and assets
- Everything is drawn procedurally in canvas or CSS. There are no game textures, sprites, logo or screenshots. The critter (a leafy cube, the "mossling") and the player heads (8x8 identicons generated from the username, not skins) are original.
- **Font:** Press Start 2P, SIL OFL 1.1 (`PressStart2P-OFL.txt`).
  - The mockup embeds the unmodified TTF (sha256 `034c77f1…017d`).
  - The page will serve the same file from the function as `/static/PressStart2P-Regular.ttf` (CSP `font-src 'self'`), with OFL.txt alongside.
- **Background performance:** about 120 px tall, scaled up with `image-rendering: pixelated`.
  - It redraws at 12 fps, and the static terrain is pre-rendered once.
  - It pauses in hidden tabs, and under `prefers-reduced-motion` it draws a single still frame.

## Security properties kept
- The token stays in the URL fragment and is sent as the `X-Key` header. All dynamic text goes in with `textContent`.
- The CSP stays strict (`default-src 'none'`), widened only to `font-src 'self'` for the self-hosted font, plus `img-src 'self'` if needed. There are no external URLs anywhere.
- Copy uses `navigator.clipboard.writeText`, falls back to `execCommand('copy')`, and finally selects the text.
- There are no browser dialogs; confirmations are inline (switch warning, typed-name delete).
- The owner panel's data only comes back from the API for the owner token.

## "Ready" bug
Today "booting" is a timer: under 5 minutes since start. Instead, `/api/status` will do a real Minecraft status ping to `natIP:mc_port`, a ~200-byte handshake plus a status request with a 2 s timeout, cached for about 10 s. Then:
- **Ready:** the ping answers.
- **Booting:** the VM is RUNNING but there's no answer yet.
- **Player count:** the ping also returns online/max. `hide-online-players` hides names, not the count.

## Budget panel (owner)
- **Storing spend:** `budget_stop` already receives `costAmount`. It will write VM labels `mc-spend-cents=<int>` and `mc-spend-at=<unix>`, using setLabels, which it already has.
- **Reading spend:** the page already reads labels through `instances.get`, so no new grants are needed.
- **Display:** cap (`budget_amount`), spend and percentage, "as of" time, the 50% and 90% marks and whether each alert fired, and the lock state.

## Worlds (owner; friends only start the current world)
- **Setting:** `friends_can_switch_worlds` (default false), as shown in the mockup.
- **Storage:** desired state goes in instance metadata key `mc-config`, as JSON: the current world, the per-world profile and settings, and the allowlist/ops. The page's custom role gains `compute.instances.setMetadata` on that one instance only.
- **Validation:** the server checks everything; the client-side checks are only for convenience.
  - **Name:** `^[a-z0-9][a-z0-9-]{1,31}$`.
  - **Seed:** `^-?[0-9]{1,19}$` or `^[A-Za-z0-9_-]{1,32}$`.
  - **Allowlists:** game mode, difficulty, level type, hardcore as a bool.
  - **Usernames:** `^[A-Za-z0-9_]{3,16}$`, optionally checked against the Mojang profile API, which is public and needs no key.
- **On the VM:** an `mc-agent` systemd service long-polls the metadata server (`?wait_for_change=true`). There's no inbound port. It:
  - re-validates the JSON with the same rules;
  - writes a compose env file with `LEVEL`, `SEED`, `MODE`, `DIFFICULTY`, `LEVEL_TYPE` and `HARDCORE` (applied by the game only at world creation), quoted as today;
  - on a world change, runs a clean `compose stop`, then `up` with the new LEVEL. There's no VM reboot.
  - The startup script applies the same config at boot.
- **Profiles (ready for mods):** each world has `{type: VANILLA|FABRIC|FORGE|NEOFORGE, version, mods: []}`.
  - These map to itzg `TYPE`, `VERSION` and `MODRINTH_PROJECTS`/`CF_*`. The image tag (java17/java21) follows the version.
  - The type and version are locked once a world exists; only upgrading the version is allowed. A world never opens with another loader.
  - The existing world is imported as `survival`, Forge 1.20.1 (legacy).
  - New worlds use Vanilla only until mods ship. The mockup shows the profile and mods section as "coming soon", disabled.
- **Delete:** owner only, with a typed-name confirm. The current world can't be deleted. The agent removes the folder; snapshots (3 days) cover mistakes.
- **Disk usage:** the agent reports world sizes, last-played times and disk usage back through guest attributes. The page reads them with `instances.getGuestAttributes`, a read-only permission on the instance. That powers the list and the "0.6 GB of 20 GB" bar.

## Players (owner)
- **Storage:** the allowlist and ops live in the same metadata.
- **Applying them:** the agent applies changes live with a fixed set of commands: `docker exec mc rcon-cli whitelist add|remove <validated name>` and `op|deop`. RCON stays inside the container.
- **At boot:** the server synchronizes from the metadata.
- **Terraform:** `var.whitelist` becomes the initial seed only; the metadata is `ignore_changes`, so `apply` doesn't undo page edits.

## Help
- **Where:** a sheet opened from the sign.
- **For everyone:** joining steps (Direct Connection vs Add Server, the address changing each session), plus chat, `/`, Tab completion and `/help`.
- **"Operator commands":** a collapsible section for everyone, because friends can be ops. It opens by default for the owner.
  - Each command has a plain-English line, an example and a Copy button. All the wording is our own.
  - It notes that `/whitelist` and `/op` changes made in game are overwritten by the page's Players list at the next start.

## Round 2: title screen, loading screen, character (added 2026-12-23)
- **Layout:** a game-style title screen over a blurred, slowly panning panorama of our own procedural 16x16 block world. Scenes: meadow, sky island, night camp, golden field. Weather: clear, rain, snow.
  - Under the title: a plank plaque with the status and address, and a stack of stone-bevel menu buttons.
  - Corners: version and mode bottom-left, status and auto-off bottom-right.
- **Loading screen:** a dark dirt backdrop. The progress bar is driven by the real steps that /api/status reports:
  - save → [warn] → stop → wake → gen/load → ready.
  - It then lands back on the title screen showing READY and the address.
- **Menu screens:** Owner tools, Help and Scene settings are full-screen menu screens, each with a DONE button. Escape closes them and focus goes back to the button that opened them.
- **Title = current world name.** There is no server_name setting. The title is drawn on a canvas with our own 5x7 block glyphs (grass-topped dirt texture, pixel extrusion), not the game logo or its letterforms. It is redrawn on a world switch.
- **Splash:** our own quips, rotating every 9 s; tap it for the next one. The pulse animation stops under reduced motion.
- **Switch with players online (owner approved):** the agent's fixed-command helper runs `say Switching to <world> in 30 seconds`, then 20, 10, 5…1. Then save-all, stop, and start with the new world. Shown as the "warn" step with a chat line.
  - The message text is built server-side from the validated world name only (`^[a-z0-9][a-z0-9-]{1,31}$`), so nothing arbitrary reaches `say`.
- **Scene settings (everyone):**
  - Choices: location, time (cycle/day/sunset/night, locked for camp and field), weather, motion. Saved in localStorage key `mc-scene`.
  - Motion follows prefers-reduced-motion until the viewer chooses.
  - Reduced motion gives a still frame. The loop also pauses while the tab is hidden and during the loading screen.
- **Critter easter egg:** tap the mossling for a super-hop, hearts and 8 s of golden field. The critter follows the player.
- **Controllable character:** A/D or arrows walk, Space/W/Up jumps. Collision is AABB against the block grid with fixed 60 Hz substeps.
  - Keys only act while the title screen is shown and focus is on the scene canvas or the body, never in inputs, buttons or menu screens.
  - Touch: tap the left or right half to walk, double-tap to jump.
  - When idle, an autopilot wanders, which makes the panorama pan.
- **Skins:** the character and the owner's player-list heads are drawn from the player's own skin. Regions used:
  - Head side and front: 0,8 and 8,8, with the hat overlay at 32,8 and 40,8.
  - Body: 16,20 and 20,20. Arms: 40,20 and 32,52. Legs: 0,20 and 16,52.
  - 64x32 legacy skins mirror the limbs. There's a 2-frame-style limb swing.
- **Who you are:**
  - Owner view: the owner's username (a tfvar, `owner_minecraft_name`, kept in tfvars only).
  - Friends type their own name once (localStorage `mc-me`). Friends never see the allowlist.
- **`GET /api/skin?name=`** (same origin, so the CSP stays `img-src 'self' data:`):
  - Allowlisted names only. Not allowlisted, unknown name or default skin all return the same generic 404, with the same timing class and no body difference.
  - Rate-limited per IP, plus a global cap.
  - Lookup: Mojang name → UUID → session profile → the textures URL, fetched only from `https://textures.minecraft.net/` (host pinned, redirects off).
  - Validation: PNG signature, IHDR 64x64 or 64x32, ≤16 KB. The skin is re-encoded via Pillow, which drops chunks and metadata.
  - Cached in memory and in a GCS object, keyed by UUID, for 24 h.
  - Served as `image/png` with `X-Content-Type-Options: nosniff`, `Cache-Control: private, max-age=86400` and `Content-Disposition: inline`.
  - Mojang's default skins (detected by texture hash, or no SKIN entry) → 404 → our original explorer. The default textures are never drawn.
- **Fallback character:** "explorer", an original design: tan explorer hat, red scarf, olive jacket, brown trousers. It is not Steve/Alex and avoids the teal/blue palette.
  - The mockup's demo skins (frog, robot) are made up and painted in code. No real player's skin is used.
- **CSP change for the real page:** `img-src 'self' data:`. The block textures are generated client-side and set as CSS `--tex-*` data URLs, and skins come from /api/skin.
  - The mockup carries an equivalent meta CSP: `default-src 'none'`, data:-only images and fonts, inline only because it is a single file.

## Round 3: owner feedback (2026-12-23)
- **Walk cycle:** a side-view rig with shoulder pivot (0,-24) and hip pivot (0,-12), relative to the feet.
  - Arms and legs swing in opposite pairs at ±25° (0.44 rad), with the arms slightly less.
  - The swing amplitude eases in and out, so the arms hang straight when idle.
  - Jump uses a small fixed pose (legs 0.3 rad, arms 0.18 rad), never arms-up.
  - Image smoothing is off on both canvases.
- **Dog companion** (our own design, replacing the mossling): a beagle-like palette with a tan head, floppy brown ears, a black saddle, white chest, legs and tail tip, and a red collar with a gold tag.
  - Poses: walk (2-frame legs), sit (when you stop), and sleep (night camp, after a long idle).
  - The tail wags, faster after a tap. The tap easter egg keeps the hearts and 8 s of golden hour.
  - It isn't modeled on the game's wolf: different proportions, breed markings, no armor or collar style from the game.
- **Splash quip:** removed.
- **Crisper and more block-like:**
  - No background blur. 10 rows of true 16 px blocks fill the screen height.
  - Per-face shading: lit top edge, darker exposed sides and underside, and buried blocks darken with depth (tree trunks excluded).
  - Textures: grass side with an irregular overhang, drips and tufts poking above the block; stone with cracks and two original ore-speck variants; bark with wandering grooves; leaves with transparent holes so the sky shows.
  - A gentle constant pan (7 low-res px/s). When idle, the explorer strolls to keep up and pauses; when you take control, the camera follows you.
- **Title:** our own 5x7 block glyphs, now with stone-grey faces lit top-left, a dark grey 5 px extrusion and a black outline.
- **Third-party assets:** none are used. Everything is procedural or hand-placed in code, plus Press Start 2P (OFL 1.1, credited). The owner offered credit, but that doesn't license Mojang's textures, logo or font, so none are used. Any CC-licensed asset will be listed here with its credit, and kept out until approved.

## Round 4: Pixel Perfection textures + owner bug fixes (2026-12-23)
**Textures: Pixel Perfection by XSSheep, CC BY-SA 4.0.**
- Source: https://github.com/Athemis/PixelPerfectionCE @ 28e38cab7c1f03f86364ef704f705bebcc13cb3d, shallow-cloned into a fresh scratch folder (`ppce-src/`). It was treated as data and nothing in it was run.
- Licence: https://creativecommons.org/licenses/by-sa/4.0/. The full text is in `textures/LICENSE-CC-BY-SA-4.0.md`, credits and changes in `textures/CREDITS.md`, checksums in `textures/SHA256SUMS`.
- The repo's `content_with_issues.md` flags only `entity/banner/globe.png` (already replaced). Nothing we use is flagged.
- Files used (block/), all unmodified byte copies, each checked as PNG 16 px wide:
  - grass_block_side, grass_block_snow, dirt, stone, coal_ore, iron_ore.
  - oak_log, oak_leaves, sand, farmland, oak_planks.
  - grass (tuft), dandelion, poppy, oxeye_daisy, wheat_stage0-7.
  - water_still: a 16x256 strip of 16 frames.
  - Also copied but unused: grass_block_top, grass_block_side_overlay, oak_log_top.
- Runtime adaptations (share-alike applies to these):
  - oak_leaves and grass are greyscale in the pack, so they get a multiply tint at runtime (#5fa83a and #6fb043), like the game's biome colour.
  - In snow weather, a few white pixels are dusted along the top of the leaves.
  - The water strip is shown one frame at a time.
  - Planks and dirt are tiled as CSS backgrounds; the loading screen darkens the dirt with an overlay.
- Credit is shown on the How to Join screen, below DONE: "Textures: Pixel Perfection by XSSheep, CC BY-SA 4.0 (license)".
- **Swappable:** a single `TEXTURE_MAP` in the script maps our block names to files in `textures/`. Any file that's missing, fails to load or isn't 16 px wide falls back to the procedural texture.
  - The mockup inlines the files as data: URLs, built by build.py.
  - The real page will serve `/textures/*.png` same-origin, so CSP `img-src 'self' data:` covers it.
- **Still our own:** the dog, title lettering, buttons, explorer and demo skins. The buttons and title keep the procedural stone.

**Bug fixes (from the owner's recording):**
1. **Stuck on trees:** trunks and leaves are background now, so you walk in front of trees. The camera follows the player and never pans past them. The autopilot jumps steps and gaps and never starts a pause mid-jump or at an edge; if blocked for 0.35 s it hops, then turns around.
2. **Floating water:**
   - The pond is now a flattened basin: 5 wide, 1 deep, level with the ground, with sand underneath.
   - The field's irrigation channels sit in flat farmland.
   - The island's hanging waterfalls are removed.
   - Standing in water, you now jump at full strength, so you can always climb out.
3. **Dog off-screen:** it pops back beside you if it's more than ~2.75 blocks away, drops into a gap, or leaves the screen. The camera lead keeps both the player and dog in view on phones, and keeps them clear of the centred menu on desktop.
4. **Canopies:** proper oak shapes (3 wide on top, then 5 wide, with nibbled corners), the tinted Pixel Perfection leaves with holes, a lit top row and a shaded underside.
5. **Clean stills:**
   - Islands have exactly one-block gaps, including at the world wrap.
   - The field is flat, and tree bases in the field are dirt.
   - A static check confirms no water block lacks solid or water below and on both sides, and none sits above ground level.

**Autopilot test** (`autotest-results.txt`): 3 simulated minutes (10,800 steps at 60 Hz) per location, at desktop width (W=256) and phone width (W=74).
- Player off screen: 0 frames everywhere.
- Longest stuck time: 0.2 s at most.
- Dog more than 3 blocks away: 0 frames. Dog off screen: 0 frames.
- Falls: 0. Distance covered: 385-417 blocks per run.
- Water basin check: all 4 locations pass, with and without snow.
