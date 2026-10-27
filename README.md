# McMax

A Blender extension that adds Minecraft assets to your scene: vanilla blocks, items, entities
and mobs, with resource packs and mods layered on top — from disk or straight from Modrinth.
Models are built from the game's own data, so they match the version you have installed.

Runs on **Blender 5.2 LTS and newer**.

![Add Many: 173 copper blocks of the game and mods placed in a grid with one button](docs/media/add_many_copper.png)

> McMax is not an official Minecraft product and is not approved by or associated with Mojang
> or Microsoft. It ships no Minecraft assets: everything is read from the game, packs and mods
> on your computer.

## Install

1. Download `mcmax-<version>.zip` from the [Releases](../../releases) page.
2. Blender → *Edit → Preferences → Get Extensions* → the drop-down in the top right →
   *Install from Disk…* → pick the zip.
3. In the add-on's preferences press the search button next to *Vanilla Assets*: it finds the
   newest Minecraft installed by the official launcher, Prism Launcher, the Modrinth App or
   TLauncher. Or point it at a `client.jar` yourself.

## Quick start

Open the **McMax** tab in the 3D viewport's sidebar (`N`).

1. Pick **Block**, **Item** or **Entity**.
2. Choose the asset from the list (type to filter: `oak stairs`, `create:deployer`) or type an
   id with a state: `oak_stairs[facing=east,half=top]`. With mods or packs among the sources,
   the **Sources** filter above the list shows the assets of the sources you tick (one mod,
   the mods only, vanilla...).
3. Press **Add**. The object appears at the 3D cursor in the active collection.

*Add → Minecraft* in the `Shift+A` menu adds the asset currently chosen in the panel.
**Add Many** (under the Add button) puts every asset of the sources ticked in the filter — a
mod, a pack, vanilla — in a grid at the cursor, in a collection of its own: all of them or one
group picked from a list (stairs, leaves, ore...); in the Item tab without the items of blocks
unless asked for. `Esc` stops it. An asset with nothing to build (a file its mod does not ship,
a technical block) is not placed; the system console says why.

The lists fill by themselves, in the background, whenever the sources change. A pack or mod
that cannot be read is named under the list (details in the system console).

## Sources

- **Vanilla**: the game's `client.jar` (set in Preferences). The other versions installed by
  the launchers fill in the vanilla files a mod made for an older version still names.
- **Resource packs** (*Sources → Resource Packs*): folders or `.zip` files, stacked — the top
  of the list wins. Packs downloaded before are offered from the cache.
- **Mods** (*Sources → Mods*): `.jar` files; their blocks, items, entities and mobs join the
  lists under the mod's namespace.
- **Modrinth** (*Sources → Modrinth*): search resource packs and mods, or paste a link or slug;
  the download runs in the background (`Esc` cancels it) and is checked against the hash
  Modrinth lists. Shader packs, modpacks and data packs hold nothing the add-on reads and are
  refused. Online features follow Blender's
  *Preferences → System → Network → Allow Online Access*; with it off nothing goes online.
  Files from other sites can be downloaded in a browser and added from disk.

## What it builds

### Blocks

Blocks come out exactly as the game assembles them: blockstate variants and multipart, `x`/`y`
rotations, `uvlock`, partial state ids (`furnace[facing=east]` — the other properties take
their default values), double blocks whole (beds, doors, tall plants). Blocks drawn by Java
renderers are built too: bell, banners in their dye colour, water and lava, shulker boxes,
heads and skulls, conduit, decorated pot, copper golem statue.

![Block entities: chest, bell, campfire, end portal frame, brewing stand, banner, head, bed, shulker box, decorated pot](docs/media/block_entities.png)

**Variations**: *All variations* adds one blockstate variant or one block-entity part; the
*Composite constructor* gives one drop-down per axis (each blockstate property and each part)
and adds the combination, with Reset, all parts on/off and a copyable config string.

<table>
  <tr>
    <td><img src="docs/media/constructor_stairs.gif" alt="Composite constructor: Facing, Half and Shape of oak stairs"></td>
    <td><img src="docs/media/constructor_bell.gif" alt="Composite constructor: a bell on the floor, the ceiling, one wall and two walls"></td>
  </tr>
  <tr>
    <td align="center">Facing, Half and Shape of oak stairs</td>
    <td align="center">A bell's attachment: floor, ceiling, wall, two walls</td>
  </tr>
</table>

### Mod machines

The moving parts of mod machines are placed by the mod's own renderer, run from the jar, in the
pose the block takes once placed: Create's mechanical arm raised over its base, the press head,
the shafts of a gearbox, a toolbox's lid, and the same for Create's add-ons (Big Cannons'
mounts and breeches). Where no renderer can be run, the block's sub-models are added as they
are. This needs JOML from a launcher's libraries (found by itself). Of other mods, their fluids
and the blocks and items drawn from a Java model of the mod are built too (Botania's avatar,
Mekanism's jetpack, mod heads).

![Create machines assembled by the mod's renderer: mechanical arm, press, mixer, crushing wheel and more](docs/media/create_machines.png)

In the constructor the parts of such a machine are the ones its renderer draws, placed in the
chosen state, plus its switches (the arm's goggles). With *Auto-rig* the machine becomes an
armature whose bones are the joints its renderer moves — the arm's base, arms and claw, the
press head, a mixer's sinking pole with its spinning whisk, every turning shaft and cog — each
bone pointing along its axis and locked to turn about it or slide along it.

<table>
  <tr>
    <td><img src="docs/media/constructor_create_arm_parts.gif" alt="Parts of Create's mechanical arm switched on and off one by one, goggles, hanging from the ceiling"></td>
    <td><img src="docs/media/rig_create_arm.gif" alt="Auto-rigged Create mechanical arm posed through its joints"></td>
  </tr>
  <tr>
    <td align="center">The arm's parts one by one, its goggles, hung from the ceiling</td>
    <td align="center">Auto-rig: the arm's joints, taken from its renderer</td>
  </tr>
</table>

### Items

2D items are extruded into a solid sheet with a face per pixel of the silhouette; items with a
model use the block baker. 1.21.4+ item definitions, OptiFine CIT states.

<p align="center"><img src="docs/media/items_orbit.gif" alt="Items: extruded sprites and modelled items — sword, shield, a Create wrench" width="560"></p>

### Entities and mobs

- **Entities**: item frames, paintings (choose the motive), chests, shulker boxes, heads,
  armor stand, conduit, lead knot, decorated pot. On 26.1+ the client jar also gives boats,
  minecarts, the end crystal, shield, trident, elytra and projectiles.
- **Mobs with a rig**: the model's part tree becomes a Blender armature and the mesh is
  skinned rigidly to it, ready to pose. Vanilla mobs on 26.1+ come straight out of the client
  jar (a small built-in bytecode interpreter runs the model code, so the geometry matches the
  installed version); older versions use the *CEM Template Loader* dataset, downloaded once on
  request. Mod mobs are read from the mod jar (GeckoLib, vanilla-style model code, Citadel,
  Tabula), with their skins, layers and GeckoLib animation poses.
- **Variation constructor for mobs**: independent axes — model, skin, age, one per texture
  with its random alternatives, layers (wool, saddles, outer layers), overlays (villager
  type/profession/level, horse markings). *Auto* picks what the game would for a seed in a
  biome/height/name context; step or randomize any axis or the whole mob.

<table>
  <tr>
    <td><img src="docs/media/rig_camel_walk.gif" alt="A camel with its auto-rigged armature in a walking pose"></td>
    <td><img src="docs/media/mob_variants_villager.gif" alt="Villager variants: biome, profession, level, baby"></td>
  </tr>
  <tr>
    <td align="center">A rigged camel, ready to pose</td>
    <td align="center">Villager: biome, profession, level, baby</td>
  </tr>
</table>

![Mobs of mods: Alex's Mobs and Ars Nouveau](docs/media/mod_mobs.png)

- **Resource packs on mobs**: texture swaps, OptiFine/EMF models replacing the vanilla mob,
  random textures and models (OptiFine/ETF rules), emissive `_e` textures.

![The same mobs in vanilla, with HIDYK's REALM and with Excalibur](docs/media/resource_pack_mobs.gif)

Random textures and models of a pack become rows of the variation constructor: here Planet of
Mobs' creeper through its biome textures and its bamboo model, then the husk's models.

![Planet of Mobs variations: a creeper's biome textures and its jungle bamboo model, then husk models from robes to pharaoh and mummy](docs/media/mob_variants_planet_of_mobs.gif)

### Materials

Transparency mode from the texture (opaque / clip / blend), animated textures (`.mcmeta`,
including `interpolate`) on every map, biome tint the way the game decides it (Grass / Foliage
/ Dry Foliage / Water with biome presets computed from the game's data), LabPBR `_n` / `_s`
maps through an editable control node.

<table>
  <tr>
    <td><img src="docs/media/animated_textures.gif" alt="Animated textures: water, lava, magma, nether portal, campfire, respawn anchor"></td>
    <td><img src="docs/media/biome_tint.gif" alt="Biome tint: grass, leaves, vines, sugar cane, water across biomes"></td>
  </tr>
  <tr>
    <td align="center">Animated textures</td>
    <td align="center">Biome tint: grass, leaves, vines, sugar cane, water</td>
  </tr>
</table>

<table>
  <tr>
    <td><img src="docs/media/pbr_on_off_vanilla_pbr.gif" alt="LabPBR materials off and on, Cycles render with Vanilla PBR"></td>
    <td><img src="docs/media/pbr_render_vanilla_pbr.png" alt="Cycles render of blocks with Vanilla PBR"></td>
  </tr>
  <tr>
    <td align="center">LabPBR off / on — Vanilla PBR by h0ppip</td>
    <td align="center">Vanilla PBR by h0ppip</td>
  </tr>
  <tr>
    <td><img src="docs/media/pbr_render_defaultpbr.png" alt="Cycles render of blocks with DefaultPBR"></td>
    <td><img src="docs/media/pbr_render_defaultpbr_closeup.png" alt="Close-up Cycles render of blocks with DefaultPBR"></td>
  </tr>
  <tr>
    <td align="center">DefaultPBR by Sinan</td>
    <td align="center">DefaultPBR by Sinan, close up</td>
  </tr>
</table>

### Geometry options

On every tab: *Remove double faces* (on by default), *Subdivide by pixels*, *Scale UV faces*,
*Remove alpha faces*.

![Subdivide by pixels and Remove alpha faces, before and after](docs/media/pixel_geometry.png)

[docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) lists the supported formats in detail and how
popular mods fare.

## Options worth knowing

- **Mark as asset** (Options): mark added objects for the Asset Browser, with a preview.
- **Pack textures** (Options): put the added asset's images inside the `.blend`. Without it
  textures are linked from the add-on's cache — smaller files, but a scene opened on another
  computer or after *Clear cache* loses them. *Preferences → Pack textures into .blend* packs
  every cache texture of the open file at once.
- **Mobs of mods** (Preferences): reading a mod's mobs interprets its Java model classes. It
  runs in the background and is cached per jar; switch it off if you never need mod mobs.
- **Cache** (Preferences): downloaded packs and mods, extracted textures and model caches.
  *Open* shows the folder, *Clear* frees the space: the extracted textures alone (extracted
  again when needed), everything but the downloads (the model caches too: a big mod is read
  again), or the whole cache with the downloaded packs, mods and vanilla mob models. Resource
  packs, mods and Modrinth need it: until a cache folder is set they stay off and the
  *Sources* panel asks for one. Pick an existing folder: the add-on works in an `mcmax_cache`
  folder inside it, marked as its own, and never creates the folder you pick (a mistyped path,
  a drive that is not connected). *Clear* deletes only inside that marked folder and never
  follows links out of it. A drive root, a system folder or your home folder itself cannot be
  picked.

## Troubleshooting

- *"Set up required"* in the panel: the vanilla `client.jar` is not set (Preferences).
- An asset is missing from the list: check the problems shown under the list; a damaged
  download is reported there. Press the refresh button to read the sources again.
- Pink or missing textures in an old scene: the cache was cleared or moved — re-add the asset,
  or turn on *Pack textures* for scenes you share.
- Vanilla mobs missing on an old game version: press *Download vanilla mob models* in the
  Entity tab (needs online access, once).

## Development

The core (`mcmax/core/`, everything but `blender_mesh.py`) is plain Python without `bpy` and
is tested without Blender:

```bash
python scripts/check.py           # compile every module + all core tests
python scripts/build_extension.py # build dist/mcmax-<version>.zip (validated by Blender if found)
```

`scripts/blender_smoke.py` runs the add-on inside Blender in background mode (adds a block,
an item, an entity and a rigged mob and checks the result); `scripts/survey_assets.py`,
`survey_mob_packs.py` and `survey_mod_mobs.py` measure coverage over real jars and packs.

- `core/mc_model.py` — model baker and asset sources (folder / zip / layered).
- `core/blockstates.py`, `composite.py`, `item_model.py`, `cit.py`, `tints.py` — blocks,
  items and colours.
- `core/entity*.py`, `jar_models.py`, `jvm_*.py`, `mob_variants.py`, `mod_*.py`,
  `pack_models.py`, `random_entities.py` — entities, mobs, the bytecode interpreter.
- `core/be_render.py` — mod block-entity renderers run from the jar (machines, auto-rig).
- `core/asset_lists.py` — the panel lists, collected in the background by `scan.py`.
- `core/blender_mesh.py` — the bpy adapter: mesh, armature, the add_* entry points;
  `blender_materials.py` (textures, tint, animation, PBR) and `blender_cleanup.py` (double
  faces, pixel subdivision, UV inset, alpha faces).
- `preferences.py`, `properties.py`, `operators.py`, `ui.py`, `icons.py` — Blender UI.

## Credits and license

GPL-3.0-or-later — see [LICENSE](LICENSE). Parts are ported from
[MiEx](https://github.com/BramStoutProductions/MiEx) (BSD 3-Clause),
[MiBlend](https://github.com/Aspirata/MiBlend) and
[MCprep](https://github.com/Moo-Ack-Productions/MCprep) (GPL-3.0); the notices are in
[mcmax/THIRD_PARTY_NOTICES.md](mcmax/THIRD_PARTY_NOTICES.md). Vanilla mob models for old game
versions come from Ewan Howell's *CEM Template Loader* data, downloaded at run time and never
bundled.

The screenshots and GIFs are Blender 5.2 viewport captures (Material Preview), the PBR images
Cycles renders, of Minecraft 26.3-snapshot-7 with these packs and mods, which belong to their
authors and are not part of this repository's license: HIDYK's REALM and Planet of Mobs (Hidyk),
Excalibur (Maffhew), Vanilla PBR (h0ppip), DefaultPBR (Sinan), Create (simibubi), Alex's Mobs
(Alexthe668), Ars Nouveau (Bailey Hollingsworth). Each picture names its sources in a corner.
