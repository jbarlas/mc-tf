# Textures in this folder

Pixel Perfection, by Hugh "XSSheep" Rutland and the Pixel Perfection CE contributors.
Source: https://github.com/Athemis/PixelPerfectionCE (commit 28e38cab7c1f03f86364ef704f705bebcc13cb3d, assets/minecraft/textures/block/)
License: Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0), full text in LICENSE-CC-BY-SA-4.0.md
https://creativecommons.org/licenses/by-sa/4.0/

The files are byte-for-byte copies (see SHA256SUMS) and are not modified on disk.
Changes made when they are displayed (share-alike: adaptations are CC BY-SA 4.0):
- oak_leaves.png and grass.png are greyscale in the pack and get a multiply colour tint at runtime
  (#5fa83a for leaves, #6fb043 for grass tufts), the same way the game applies biome colours.
- With snow weather, a few white pixels are drawn along the top edge of the tinted oak_leaves.
- water_still.png (a 16x256 strip) is shown one 16x16 frame at a time as an animation.
- oak_planks.png and dirt.png are tiled as CSS backgrounds; the loading screen darkens dirt with an overlay.

To swap the pack, replace the PNGs here (same names), or edit TEXTURE_MAP in the page script.
Any file that's missing or not 16 px wide falls back to the built-in procedural texture.
