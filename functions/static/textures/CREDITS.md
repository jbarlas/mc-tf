# Block textures

**Pixel Perfection** by Hugh "XSSheep" Rutland and the Pixel Perfection CE contributors.

- Source: https://github.com/Athemis/PixelPerfectionCE, commit 28e38cab7c1f03f86364ef704f705bebcc13cb3d, `assets/minecraft/textures/block/`
- License: Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0). The full text is in `LICENSE-CC-BY-SA-4.0.md`; see also https://creativecommons.org/licenses/by-sa/4.0/
- The PNGs here are byte-for-byte copies; `SHA256SUMS` lists them.

Changes made when they are displayed. These adaptations are shared under CC BY-SA 4.0:
- `oak_leaves.png` and `grass.png` are greyscale in the pack. The page applies a multiply colour tint at runtime: #5fa83a for leaves, #6fb043 for grass tufts.
- With snow weather, a few white pixels are drawn along the top edge of the tinted leaves.
- `water_still.png`, a 16x256 strip, is shown one 16x16 frame at a time.
- `sheet.png` is these tiles packed side by side into one image, pixel for pixel, so the page loads them in one request (`scripts/make-texture-sheet.py`; the 16 water frames are its last row). The page draws its scene from the sheet.
- `detail.png` is for the world map's closest zooms: the pack's block pictures that can be the top of a block or a small thing seen from above (544 of them), packed side by side, pixel for pixel, by `scripts/make-detail-sheet.py`, which fetches the pack at the commit above. A picture taller than 16 pixels is an animation and only its first frame is packed. The file also carries the list of the pictures' names (a chunk of its own, `mcTx`). On the map the page draws each block's top from above with these pictures; it recolours the grass, leaf, plant and water pictures with the map's own colour for that block, lays water and glass over the block under them, darkens or lightens a block by the height of the one north of it, and draws fences, walls, panes and doors as thin shapes cut from the picture of what they are made of. A block the pack has no picture for is drawn as a flat colour with a grain, which is not from the pack.
- `oak_planks.png` and `dirt.png` are tiled as CSS backgrounds. The loading screen darkens the dirt with an overlay.

Everything else on the page is original to this project: the dog, the title lettering, the buttons and the scene layout.
The font is Press Start 2P (SIL Open Font License 1.1; see `../OFL-PressStart2P.txt`).

**Swapping the pack:** replace these PNGs with the same names (or edit `TEXTURE_MAP` in `../scene.js` and the list in the script), then run `python3 scripts/make-texture-sheet.py`. If the sheet is missing or the wrong size, the page falls back to its built-in procedural textures.
