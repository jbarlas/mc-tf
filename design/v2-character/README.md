# v2: controllable character (parked)

The round-4 start-page mockup with the controllable character, kept out of v1
on purpose: the owner found the animation still buggy. Parked here so v2 can
bring it back after a dedicated polish pass.

- `canvas.js`: scene engine, including the character:
  - Skin-based side-view rig (`skinParts`, `drawFigure`).
  - Physics (`stepBody`).
  - Autopilot with stuck recovery.
  - Keyboard and touch controls, gated so typing in forms never moves the character.
  - The camera that follows the player.
- `ui.js`, `body.html`, `styles.css`: the mockup page (demo data only), including the "your character" field.
- `autotest.py`: the 3-minute headless autopilot test, which asserts the player stays on screen, is never stuck for more than 1 s, and the dog stays within 3 blocks.
- `NOTES.md`: the design notes, including the planned `/api/skin` proxy (allowlisted names, generic 404, rate limit, textures.minecraft.net only, PNG checks, re-encode, nosniff).

The demo skins (frog, robot) and the fallback explorer are original art painted in code; no real player's skin is included.
`build.py` expects the font and texture files from the main branch's `functions/static/`; adjust paths before use.
