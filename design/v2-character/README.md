# v2: playable character (prototype)

The start page's title screen with a character you can walk around as, drawn from your own
Minecraft skin, plus the dog. This folder is a self-contained prototype with demo data; it is
wired into the real page after v1 has merged.

## Try it

```sh
python3 build.py            # writes dist/index.html (one file, works offline)
python3 dev_server.py       # http://127.0.0.1:8765/ with a MOCK /api/skin (made-up skins)
```

Controls: `A`/`D` or arrows walk, `Space`/`W`/`Up` jumps. On touch: tap where you want to go,
hold or drag to keep walking, tap yourself (or flick up, or a second finger) to jump. Tap the dog.
Scene settings > Your character: type `BlockFan_42`, `pixel_pal`, `RetroRita` or `Lefty_Lou`
(all made up) to see a skin; any other name stays the explorer.

## What changed from the round-4 mockup

- **No more jitter.** The scene is drawn at the screen's own resolution through one whole-number
  scale, so blocks stay crisp while movement is smooth. Limbs are rotated at full resolution
  (the old version rotated 4x12-pixel sprites and ran at 13 to 30 frames a second). The loop runs
  at the display's rate and physics uses equal substeps of at most 1/120 s.
- **Feels like the game.** Numbers come from the game's own model and data (values only, no art):
  head 8, body 12, limbs 12; arms pivot 2 below the shoulder, legs at the hip; legs swing
  `cos(p * 0.6662) * 1.4 * amount`, arms the other way at `1.0 * amount`; walking 4.317 blocks/s;
  a jump tops out at 1.25 blocks and lasts 0.6 s; auto-jump up one-block steps; a 20-minute day
  with the game's daylight ticks and plains sky/fog colours.
- **Never stuck, never lost.** The player keeps a fixed place on screen, so the camera cannot
  lose them; turning moves that place to the other side smoothly. Falling off a sky island puts
  you back on the last safe block. Water is waded and climbed out of.
- **A real box model that turns.** Head, body, arms and legs are cuboids textured face by face
  from the skin (both layers; old 64x32 skins too), with the game's proportions and pivots.
  Walking is side-on. Turning round is a turn about the upright axis in about 0.2 s, the head
  leading the body, so the front of the character sweeps past; after standing a moment the
  character eases to a three-quarter view. Drawn flat-on with exact affine maps, never smoothed.
- **The dog** is one rig with stand, sit and sleep poses that blend; it follows, jumps gaps,
  paddles through water, sits when you stop, answers a tap with hearts, a hop and a wag (the scene, time and light
  stay as they are), and reappears beside you (with a puff) if it would
  fall more than 3 blocks behind.
- **Skins.** Both sides of the skin are used (facing left shows the left side), the second layer
  is drawn, and old 64x32 skins work. Friends type their username once (kept in this browser);
  the page asks the server only about that one name and never lists the allowlist.
- **Battery.** Hidden tab: paused. Reduced motion: one still frame. After 5 minutes without
  input the stroll stops and the scene redraws about 10 times a second.

## Use my Minecraft textures (Scene settings > Textures)

The viewer can pick their own game `.jar` or a resource-pack `.zip`. `src/pack.js` reads it in the
browser, takes only the block textures this page draws (`assets/minecraft/textures/block/<name>.png`
for the names in `TEXTURE_MAP`), and keeps them in that browser's IndexedDB. Nothing is uploaded or
sent anywhere, nothing of the game's is stored in this repo or served by us, and without it the
page shows Pixel Perfection. The file is treated as untrusted: size and entry-count limits, exact
paths only, output capped while inflating (no zip bombs), 16 px wide PNGs only, decoded as images
and nothing else. Grey textures (leaves, grass, water) are coloured when drawn. `tests/pack.mjs`
checks all of this with a synthetic pack of flat colours built by the test itself. The settings
also say where the game file is on Mac, Windows and Linux, with a button that copies the folder path.

## /api/skin (functions/skin.py)

`handle_skin(name, client_ip, allowlist)` returns `(status, headers, body)`:

- answers only for allowlisted names; every miss (bad name, not on the list, no such player,
  no skin of their own, a built-in default skin, upstream trouble, bad image) is the same 404,
  delayed to a common floor so timing says little;
- rate-limited per address before the name is even looked at, plus a global cap on lookups;
- image bytes are fetched only from `https://textures.minecraft.net/texture/<hash>` (the URL is
  rebuilt, never followed as given; redirects off); name and profile lookups go only to
  `api.mojang.com` and `sessionserver.mojang.com`;
- the PNG must be 64x64 or 64x32 and at most 16 KB; it is decoded and re-encoded with the
  standard library, which drops every extra chunk;
- built-in default skins are recognised by pixel hash (`functions/default_skins.sha256`, hashes
  only, generated from a locally installed game) and by "no skin entry"; both give the explorer.

Tests: `python3 -m unittest discover -s tests` (offline). The dev server here runs the real
handler against a fake upstream, so the prototype exercises the same code.

Still to do when wiring it into the page: pass the real allowlist and the caller's address
(from the trusted proxy header), and call it behind the page key like the other API routes.

## Tests (headless Chrome, nothing on screen, no downloads)

`tests/cdp.mjs` drives a Chromium headless shell over the DevTools protocol with Node's built-in
WebSocket. Start `MOCK_FAST=1 python3 dev_server.py` first.

- `node tests/check.mjs <dir>`: functional checks: every location and weather, motion off,
  skins, focus rules, jump height and walking speed, water, falling, the dog, touch, resize.
- `node tests/soak.mjs <name> <keys|touch|ambient> <query> [seconds] [video.mp4]`: a long
  real-time run with real key or touch events. Every frame it checks that the player is on
  screen, is never stuck for more than 1 s while trying to move, and that the dog is within
  3 blocks and on screen; every 0.4 s it renders the player and the dog alone and checks each
  is one connected shape (no loose limbs); at the end, frame pacing and console errors.
- `tests/soak-all.sh <dir>`: the 3-minute matrix: 4 locations x keyboard, touch and hands-off.
- `node tests/pack.mjs`: the own-textures feature, with a synthetic pack.
- `node tests/demo.mjs <dir>`: short scripted recordings to watch.
- `node tests/sheet.mjs <out.png> <walk|turn|jump|dog|sit|nap> [query]`: frame-by-frame contact
  sheets, stepped by hand so nothing is skipped.

## Art and licences

- Block textures: Pixel Perfection by XSSheep, CC BY-SA 4.0 (`functions/static/textures/`, credited on the page).
- Font: Press Start 2P, SIL OFL 1.1 (`functions/static/`).
- Explorer, dog, title lettering, buttons, demo skins: our own, painted in code.
- Nothing from the game's art, logo, font or characters is used or stored here.
