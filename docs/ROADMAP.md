# Roadmap

What is planned and not built yet. Each list says what is missing, not when it will arrive.

## Seed viewer: what a full seed map has that ours does not

The seed viewer (`/seed`, [SEED-VIEWER.md](SEED-VIEWER.md)) predicts biomes and most structures.
Measured against the well-known seed map sites, these are still missing. None of them is in the
current build.

### Needs work in the engine

| Missing | Why it is not there yet |
|---|---|
| **Fossils** | cubiomes does not predict them. They are a per-chunk feature whose roll depends on the biome's feature order in each version, so it needs its own port and its own reference data. |
| **Dungeons (monster rooms), ore veins, diamonds and other ores, lava lakes, ravines** | Also per-chunk features or carvers that cubiomes does not cover. |
| **Terrain: height shading, contour or a relief map** | cubiomes can estimate surface height, slowly. Needs a height pass per tile, its own cache and a shading style in the map's look. |
| **Cave biomes and a height slider** | The map samples biomes above the ground, so lush caves, dripstone caves and the deep dark never show and cannot be found or highlighted. Ancient cities are still predicted. |
| **Structure details** | Which kind of village (and zombie villages), bastion type, ruined portal size, igloos with a basement, shipwreck type, the layout of a fortress or End city. cubiomes has parts of this (`getVariant`, piece lists); none of it is surfaced. |
| **Checking that a structure really generates** | Most structures are "the game would try here, and the biome fits". Terrain checks that the game also makes are only partly modelled, so a few markers are false. |
| **Bedrock Edition seeds** | A different generator for structures; cubiomes is Java only. |
| **Versions before 1.18, and each minor version** | The picker offers 1.18.2, 1.19.4, 1.20.1 and 1.21.4. cubiomes supports older ones, but they need their own biome colours, layer rules and reference answers. |
| **Large biomes, amplified, superflat and single-biome worlds** | Only the default world type is offered. cubiomes has a large-biomes flag; the others are not supported. |
| **Datapacks and mods that change generation** | Vanilla rules only. |
| **More than the first 128 strongholds** | That is all a world has in these versions; listed here only so nobody looks for a setting. |

### Needs work in the screen

| Missing | Note |
|---|---|
| **Sharing a place, not just a seed** | The link carries the seed and version. Position, zoom, dimension and the layers switched on are not in it. |
| **A list of what is on the map** | A table of the structures in view with coordinates, to copy or export. |
| **Saving the map as a picture** | |
| **The spawn chunks square, the world border, region-file names** | Small overlays next to the chunk grid. |
| **Find a seed** | Searching for seeds that have given structures or biomes near spawn. A different tool, and heavy to run in a browser. |
| **Find the nearest of several things at once** | Find nearest takes one structure or one biome. |
| **Your own markers on the seed viewer** | The real map has waypoints; the seed viewer keeps nothing, by design. |

### Next for this project

- **Spoilers:** the same engine drawing predictions over the real map, for people the owner allows.
  The engine is built for this (see "The pieces" in [SEED-VIEWER.md](SEED-VIEWER.md)); the seed
  would come from the server only to those viewers.
