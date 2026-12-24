# Block textures

**Pixel Perfection** by Hugh "XSSheep" Rutland and the Pixel Perfection CE contributors.

- Source: https://github.com/Athemis/PixelPerfectionCE, commit 28e38cab7c1f03f86364ef704f705bebcc13cb3d, `assets/minecraft/textures/block/`
- License: Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0). The full text is in `LICENSE-CC-BY-SA-4.0.md`; see also https://creativecommons.org/licenses/by-sa/4.0/
- The PNGs here are byte-for-byte copies; `SHA256SUMS` lists them.

Changes made when they are displayed. These adaptations are shared under CC BY-SA 4.0:
- `oak_leaves.png` and `grass.png` are greyscale in the pack. The page applies a multiply colour tint at runtime: #5fa83a for leaves, #6fb043 for grass tufts.
- With snow weather, a few white pixels are drawn along the top edge of the tinted leaves.
- `water_still.png`, a 16x256 strip, is shown one 16x16 frame at a time.
- `oak_planks.png` and `dirt.png` are tiled as CSS backgrounds. The loading screen darkens the dirt with an overlay.

Everything else on the page is original to this project: the dog, the title lettering, the buttons and the scene layout.
The font is Press Start 2P (SIL Open Font License 1.1; see `../OFL-PressStart2P.txt`).

**Swapping the pack:** replace these PNGs with the same names, or edit `TEXTURE_MAP` in `../scene.js`. Any file that's missing or not 16 px wide falls back to the built-in procedural texture.
