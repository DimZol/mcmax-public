# Changelog

## 0.1.0-alpha.1 — 2026-10-28

First public alpha. Requires Blender 5.2 or newer.

### Assets
- Vanilla blocks, items and entities read from the installed game's `client.jar`, exactly as
  the game assembles them: blockstate variants and multipart, rotations, `uvlock`, partial
  state ids, double blocks, block-entity blocks (chests and double chests, beds, banners,
  bells, shulker boxes, heads, conduit, decorated pot, copper golem statue), water and lava.
- Resource packs stacked in layers and mods (`.jar`), with their blocks, items, entities and
  mobs; custom model loaders (OBJ, composite, separate transforms, item layers, wrappers),
  GeckoLib models, OptiFine CIT.
- Mobs with an automatic rig (armature from the model's part tree): vanilla mobs straight from
  26.1+ client jars, the CEM Template Loader dataset for older versions, mod mobs from their
  jars (Java layer code, Citadel, Tabula, GeckoLib).
- Resource packs on mobs: OptiFine/EMF models, random textures and models with their rules,
  emissive textures.
- Variation constructors: blocks (one drop-down per property and part), mobs (model, skin,
  age, textures, layers, overlays, dye colours, poses) with Auto picks by seed and context.
- Mod machines are assembled the way the game shows them: the mod's own block-entity renderer
  is run from the jar (in the bytecode interpreter, over a small stand-in for Minecraft) and
  the parts it draws are placed with its transforms, in the pose the block settles into once
  placed. Create's mechanical arm stands raised over its base instead of lying inside it in a
  heap; the press head, the mixer whisk, the shafts of gearboxes and encased blocks, toolbox
  lids, the schematicannon, the water wheels and a hundred more machines of Create 6, and
  those of its add-ons (Create Big Cannons, Enchantment Industry...), come out assembled. A
  tank's windows and a pipe's connections are no longer piled into the block as "parts". Works
  with the Flywheel 1 / Catnip render stack (Create 6 on NeoForge 1.21.1); needs JOML from a
  launcher's libraries. Elsewhere the old way (the folder's sub-models as they are) stays.
  The Composite constructor and *All variations* use the same parts: one On/Off row per part
  the renderer draws, placed in the chosen state (an arm set to `ceiling` hangs whole), and a
  part added alone stands where it belongs.
- Mod machines can be rigged (*Auto-rig*, now offered for blocks too): the block is drawn
  again with each number of its block entity nudged, and the parts that move together become
  a joint — its axis and pivot from how they moved, nested by which parts each one carries.
  Create's arm gets its base, lower and upper arm and claw, the mixer its sinking pole with
  the whisk spinning inside it, the press its head, the ejector its lid, the frogport its body
  and head, every shaft, cog and gearbox its turning parts. Each bone points along its axis
  and is locked to turn about it (or slide along it); the number it follows is kept on the
  bone. True/false numbers that change the models drawn (the arm's goggles) become
  constructor rows.
- Renderers of mods with mapped names are run too: Fabric and Quilt mods (intermediary) and
  Forge mods up to 1.20.x (SRG) get Minecraft's names translated through the mapping files
  the launchers keep (Mojang's mappings joined with intermediary or MCP config, cached per
  game version), so Create on Fabric 1.20.1 comes out assembled like Create 6 on NeoForge.
  Renderers that draw a block state or a model the game's own way (`renderSingleBlock`,
  `renderModel`, a baked model looked up by its location) are recorded like Create's buffers.
- Create 0.5 (Forge and Fabric 1.20.1) and its add-ons come out assembled too: the Flywheel
  0.6 render stack is run like Create 6's (of the 161 machines of Create 0.5.1 with a
  renderer none drew a part before, 109 do now, none with an error), and they rig the same
  way — the arm
  with its nested joints, shafts and cogs turning, the press head sliding.
- Mods whose metadata states no game version (Botania, Alex's Mobs, Ice and Fire) or only
  `1.20` get their names translated: the version comes from the file name or the manifest,
  the kind of names from the classes themselves, and a version without mapping files of its
  own uses the nearest one.
- Botania's machines are assembled by their renderers: blocks registered apart from where
  they are built are found, a block knows the fields its constructor set (a spreader's
  variant), and models a mod loads when the game bakes them (the spreader's core) are found
  by running its bake handler. 8 machines draw their parts (none did).
- Resource-pack mobs place more of their parts: OptiFine's dragon `spine` replaces every
  neck and tail segment of the 26.x dragon (it stood for none), the dragon's head is the
  pack's (it was dropped because the jar's head has more boxes than OptiFine's), and a
  horse, donkey or mule wears the pack's saddle and bridle when its saddle layer is on (26.x
  draws them as a layer with parts named differently).
- A saddled horse, donkey or mule no longer shows reins: the game draws them only under a
  rider, and a mob added on its own has none.
- Faster: a mod's registry classes (Create's AllBlocks, its main class) are no longer
  initialized while a renderer runs — the survey over Create 6 takes 12 s instead of 30 s.
- Create's mechanical roller is its size: the bounding boxes its wheel's OBJ keeps outside
  any material are no longer drawn (they made a 76-block white tower).
- Mod assets that used to come out empty are built: mod fluids (Tinkers', Mekanism, Create,
  Biomes O' Plenty...), blocks and items drawn by a Java renderer from a model of the mod
  (Botania, Supplementaries, Aquaculture, Mekanism, Alex's Mobs/Caves, Cataclysm, Ice and Fire),
  mod heads of vanilla mobs, GeckoLib blocks under another name, unknown model loaders from the
  geometry their JSON names (Mekanism energy cubes and transmitters, Sophisticated Backpacks,
  Supplementaries blackboard, way signs...), items whose state models or overrides draw them.
- Mods made for an older Minecraft than the one set in Preferences: the vanilla models and
  textures they name but the newer game dropped (spawn egg template, farmland template,
  renamed textures) come from the other installed versions; mod spawn eggs get their colors.
- Mod models whose code uses `ResourceLocation` (pre-26.1 mods over a 26.x jar) and varargs
  part lists (Mekanism) are read.
- JSON is read leniently, like the game does.
- Add Many no longer places empty objects: an asset with nothing to build is reported with
  the reason (a file the mod does not ship, a technical block, a shape built in Java).
- Paintings are a closed board a pixel thick, as the game draws them: the motive on the front,
  the back texture on the back and the edges (they were two loose planes). Every motive of
  26.1 is listed (backyard, bouquet, orb, pond...).
- Mob layers drawn over the body (sheep wool, saddles, outer layers) and parts repeated by
  another part stay closed boxes: lifting them off the body no longer opens slits along every
  edge.

- Vanilla mobs from 26.1+ jars have the game's size: the model's own scale is applied (the
  ghast 4.5 blocks wide, the giant, the elder guardian, villagers and illagers, horses, cats,
  polar bears, the arrow...). Cubes with a non-uniform texture scale map it like the game
  (the arrow's shaft and fletching, the player's cape).
- Baby models are no longer listed apart from their adults (the Age option draws them): a baby
  zombie villager picked that way wore the adults' biome clothes on its own layout. An id
  naming a baby model is the adult at the age of a baby.

### Scene and materials
- Objects land at the 3D cursor in the active collection; Add > Minecraft in Shift+A; Add Many
  for a grid of the assets of chosen sources (one group or all); Mark as asset for the Asset
  Browser.
- Materials: transparency from the texture, animated textures, biome tint as the game decides
  it (with biome presets), dye tint, LabPBR maps, optional texture packing into the `.blend`.
- Geometry options: remove double faces, subdivide by pixels, UV inset, remove alpha faces.

### Sources
- Modrinth search, download and import by link, in the background; Blender's
  "Allow Online Access" is honoured.
- The asset lists are collected in the background and report sources that cannot be read.

### Safety
- The cache folder is safe to clear. The add-on no longer uses the picked folder itself: it
  works in an `mcmax_cache` subfolder that it marks as its own (`.mcmax_cache`), and *Clear
  cache* deletes only inside a marked folder, never through a link or junction, and refuses a
  drive root, a system folder or the home folder — a wrong path in Preferences (`C:\`, `/`,
  a `//` path of an unsaved file) could make it empty that folder. Such paths are refused
  with the reason; the dialog shows the folder it will clear. Caches made by earlier
  versions stay where they are (packs and mods downloaded there are not offered from the
  cache any more; the scenes that use them keep working).
- The picked cache folder must exist: the add-on never creates it or its parents (a mistyped
  path, a drive that is not connected); a folder it cannot write into is refused with the
  reason instead of breaking the panels.
- Without a picked folder the cache lives in the extension's own user folder (Blender's place
  for an extension's files). The vanilla mob model dataset downloaded into the old default
  location is downloaded again on request.
- Nothing from a pack, a mod or a server is written outside the cache: zip entries and texture
  ids with `..` in them, CIT paths and Modrinth file names are kept inside it, and a folder
  pack reads only its own files.
- Modrinth downloads are checked against the hash the site lists and streamed into a file of
  their own: a damaged or interrupted download leaves nothing behind.
- The Java interpreter refuses arrays over a million elements (a mod class allocating a buffer
  no longer eats the memory).
- A model element of zero size (a line or a point: Create's frogport) no longer crashes
  Blender when *Remove double faces* is on. Its faces welded into polygons that repeat a
  vertex, which Blender's mesh tools cannot handle; such faces are now removed (they have no
  area, the game draws nothing there) and a face with two coinciding corners becomes a
  triangle, for every block, item and entity.
- *Remove double faces* keeps the drawn side of a zero-thickness cube. A flat cube textured
  on one side only (a sword, a cape, a sign drawn as a plane) has two faces in one place; the
  one kept used to be whichever Blender met first, often the transparent side, so the plane
  vanished. Now the face with visible pixels under it stays.

### Panel
- Resource packs, mods and Modrinth need a cache folder: without one they are off, and the
  Sources panel (and Preferences) asks for the folder.
- Source filter above the asset list: show the blocks, items or entities of the sources you
  tick (one mod, the mods only, vanilla...), with the number of assets of each; Add Many adds
  what the filter shows.
- `Esc` cancels a Modrinth or mob model download for real (it used to stop waiting while the
  file kept downloading). A download, Add Many or a search ended by opening another file or
  closing the window no longer leaves the panel busy for good.
- Adding from Edit, Pose or Sculpt Mode leaves it first, as Blender's own Add menu does. A rig
  that cannot be built leaves nothing half-built in the scene; Add Many leaves no empty
  collection behind.
- The composite constructor keeps its choices when the lists are read again (a new source, a
  reopened file).
- *Clear cache* offers the extracted textures alone, everything but the downloads, or the whole
  cache. It used to delete the model caches and the vanilla mob model dataset with "textures
  only". It no longer fails on Windows to delete a pack or mod in use, and waits for a running
  scan or download.
- Modrinth: shader packs, modpacks and data packs are refused with the reason (they used to be
  downloaded as resource packs); "Match MC version" says when the jar's version is unknown and
  when a project has no file for it.
- Faster panel: the source stack stays open between uses (each click in a constructor reopened
  every archive), the cache checks of a redraw are remembered, the transparency test of a
  texture reads its pixels once. Dropdowns follow a changed vanilla jar or cache folder.
- A source scan that finished out of order could leave the panel "Reading sources…" for good.
