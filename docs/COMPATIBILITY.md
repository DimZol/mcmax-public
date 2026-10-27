# Asset compatibility

What McMax can read from vanilla, resource packs and mods, and how well that works on real
content. Numbers come from `scripts/survey_assets.py`, which bakes every block, item and entity
a jar ships (over the matching vanilla client jar) without Blender. "Works" means the asset bakes
without errors, produces geometry and every face has an existing texture; representative
assets were also checked visually in Blender 5.2.

## Supported formats

### Sources
- Vanilla `client.jar`, resource packs and mods as `.jar` / `.zip` / folders, layered (top pack
  wins). Below them, the other Minecraft versions installed by the launchers supply the
  `minecraft:` models and textures the version in use no longer has, which mods made for an
  older version still name (`template_spawn_egg`, renamed textures); `template_farmland`, renamed
  in 26.x, resolves even without them. Download from Modrinth (search + link). Files from other sites are added from disk.
- Search results are ordered by downloads (the default), relevance, followers, last update,
  creation date or name. Modrinth is asked for the order and so decides which projects the page
  holds; changing the order re-sorts the page without another request. The name order, which
  Modrinth does not offer, is done locally.

### Blocks
- `blockstates/*.json`: `variants` (weighted lists -> first) and `multipart` (`when`, `OR`/`AND`,
  `a|b`), whole-model `x`/`y` rotation turned as the game turns it, and `uvlock`.
- A state id may name only some properties (`furnace[facing=east]`): variants are matched on the
  named ones, and the unnamed ones prefer default-like values (`shape=straight`, `half=bottom`,
  `facing=north`, `false`...).
- Default state for a block added without properties: the default variant, otherwise the most
  default-like variant with geometry; for multipart, the first conditional part plus optional
  `...=true` flags (walls get their post, tables their legs).
- A face `texture` names a variable with or without `#` (`"texture": "all"`).
- Double blocks (doors, tall plants, beds) assembled whole.
- Block-entity parts placed by the mod's own renderer: the renderer is run from the mod jar in
  the bytecode interpreter, on a small stand-in for Minecraft, and the partial models it draws
  are placed with the transforms it applies, in the pose the block settles into after it is
  placed (the mechanical arm raised over its base, the press head and the mixer whisk lowered,
  the shafts of a gearbox on its faces, a toolbox with its lid, the schematicannon tilted). A
  part a renderer turns about its axis by the block's position (Create's 22.5° shaft offset)
  is drawn straight. Supported render stack: Flywheel 1 / Catnip — Create 6 and its add-ons
  on NeoForge 1.21.1 (Create 6.0.10: 191 blocks with a renderer, 114 drawing parts, 113 without
  a failing call; Create Big Cannons 29, Enchantment Industry 8, Components and Additions 4).
  Needs JOML (with Guava and commons-lang3) from a launcher's `libraries` folder, found next to
  the client or mod jars or in the known launchers. The blocks are bound to their block entity
  and renderer from the registration code (Registrate, DeferredRegister, renderer
  registration), and the binding is cached per jar.
- Where no renderer can be run (another render stack, a mapped Forge 1.20.1 / Fabric jar), or
  for what a renderer stumbled on, the sub-models of the block's own model folder are added as
  they are (Create 0.5 deployers).
- Rig of such a machine (*Auto-rig*): every number the renderer reads from the block entity
  (and the objects it owns) is nudged and the block drawn again; parts that move alike form a
  joint (rotation: the screw axis of the matrix change, pivoted next to the part; slide: its
  direction). A true/false or enum value is set to its other values first, and the numbers
  only then read are nudged too (the press head's ticks while running, the deployer's timer
  while expanding); a value that rests at 0 and moves nothing alone is tried as a speed with
  the animation time (turning shafts and cogs). Joints nest by the parts they carry; overlaps
  are split (a whisk spinning inside its sinking pole). A part that changes its model once
  it turns is matched by its place in the drawing. Found besides the arm, press and mixer:
  the cuckoo clock's hands, fan propellers, the schematicannon's yaw, bearing tops, crank
  handles. Not found: what moves without a model moving (a horizontal saw scrolls its
  blade's texture) and what follows the world around the block (neighbours, entities).
- Built-in vanilla geometry: bell body, banners (dyed cloth), water and lava; blocks drawn by a
  block-entity renderer (shulker boxes, heads and skulls, conduit, decorated pot, copper golem
  statue) use the Entity-tab geometry; entity-tab chests, shulker boxes, skulls, armor stand,
  conduit, lead knot, decorated pot, item frames, paintings.
- Items: with 1.21.4+ item definitions the item list holds exactly the `items/` entries (no
  `generated`/`template_*` parent models); `minecraft:special` items (heads, shulker boxes,
  statues...) fall back to their block.
- Mod signs (standing, wall, hanging, wall-hanging) and chests: vanilla Java renderer shapes with
  the mod texture (`entity/signs/...`, chest textures found by name); a block whose renderer
  extends the vanilla chest renderer with a sprite of its own (Aquaculture's Neptune's bounty).
- Mod fluids drawn like water from the fluid's textures: Mantle `fluid_texture` files (Tinkers'
  Construct), `<fluid>_still`/`_flow` in `block/` or `fluid/` (Create, Biomes O' Plenty, Alex's
  Caves), `fluid/<fluid>/still`, or a fluid particle texture when the block has a bucket
  (Mekanism).
- Mod blocks and items drawn by a Java renderer from a model of the mod: the model read out of
  the jar (the same extraction as mod mobs) is linked by name — its class (`TackleBoxModel`),
  the location it is registered under (`BotaniaModelLayers.AVATAR`), or the name without the
  variant word (`pixie_house` for `pixie_house_birch`) — with the texture named after the asset
  or its model (Botania avatar/brewery/pylons, Supplementaries bellows/cannon/heads, Mekanism
  jetpack/atomic disassembler, Ice and Fire pixie houses, Alex's Caves machines, Cataclysm
  weapons and heads). A mod's head of a vanilla mob (Tinkers' `blaze_head`) is that mob's
  `head` part from the client jar.
- GeckoLib blocks found by a similar name (`spellbow` for `spell_bow`) or by the particle
  texture their model keeps (Ars Nouveau's storage lectern); a block whose renderer draws the
  sprite named after it (Botania light relays) as crossed planes.
- Bedrock geometry kept as plain `.json` (`models/bedrock/`, TACZ) and packs a mod ships inside
  its assets (`assets/<ns>/custom/<pack>/assets/`, TACZ gun packs) are read too.

### Models (`models/**/*.json`)
- Vanilla format: `parent` chains, `textures` (strings and 1.21.4+ `{sprite, force_translucent}`
  objects), `elements` with any rotation angle, `rescale`, the 26.x multi-axis
  `rotation: {x, y, z}`, face `uv`/`rotation`/`tintindex`/`cullface`, Forge/NeoForge
  `texture_size`, inverted boxes, zero-thickness elements.
- Custom loaders:
  - `neoforge:obj` / `forge:obj` (+ `.mtl`), also when inherited through `parent`;
  - `neoforge:composite` / `forge:composite` (`children`, `visibility`), Forge `parts`,
    `multi_layer` `layers`;
  - `neoforge:separate_transforms` (in-world `base` model);
  - `neoforge:item_layers`, `mantle:item_layer`, `neoforge:fluid_container` (shown as a bucket);
  - wrapper loaders that keep ordinary elements (`mantle:connected`, `mantle:colored_block`,
    `supplementaries:extra_rotation` with its `extra_rotation` angle, ...);
  - wrapper loaders pointing at another model through `model` / `base` (`mantle:retextured`,
    `supplementaries:jar`, ...);
  - `botania:floating_flower` (island + flower);
  - Java item loaders with named textures (`tconstruct:tool`, `tconstruct:material`) are
    extruded from their textures;
  - any other loader is built from the geometry its JSON still names: inline models and
    element lists under keys of its own (Mekanism energy cube `frame`/`*Port`/`*LEDs`,
    Supplementaries rope knot), the first model id it names (Botania mana gun, Supplementaries
    blackboard and flower box), an OBJ file of any extension (Mekanism transmitters'
    `.obj.mek`, unconnected sides only), else the part files named after the loader's model
    that share the common material set (Sophisticated Backpacks: base, straps and pouches; the
    model's own textures, like copper clips, applied), else the per-state model of a folder of
    the mod's own (Supplementaries way signs).
- JSON is read leniently like the game reads it (comments, trailing commas, text after the
  value).
- Missing parents (often loader-provided, e.g. `neoforge:item/bucket`) are skipped with a warning
  instead of failing the bake. Placeholder full-cube models of Java-rendered blocks are replaced
  by the real shape when one is available.

### Items
- `models/item/*.json` and MC 1.21.4+ `items/*.json` definitions (representative model of the
  selector tree; `custom_name` / `custom_model_data` states selectable).
- 2D items (`item/generated`, `item/handheld`) extruded per pixel; model items baked like blocks.
- Items drawing nothing (`builtin/entity`, missing parent) fall back to: the block with the same
  id, a GeckoLib model with the same (or a similar) name, the mod's Java model of the item, the
  plain `item/<name>` texture, the first override model that draws something, the item models
  named after it (`affinity_ring_fire`; pieces in a folder of the mod's own are layered), the
  model's particle icon.
- Spawn eggs of mods made before 1.21.5 use the shared `template_spawn_egg`, colored with the
  two colors the mod registers the egg with (read from its bytecode).
- OptiFine CIT (`optifine/cit/*.properties`).

### Entities
- OptiFine CEM `.jem` (resource packs) with auto-rig.
- Bedrock / GeckoLib `.geo.json` (format 1.8 and 1.12+): box UV and per-face UV (`uv_rotation`),
  cube `pivot`/`rotation`, `inflate`, `mirror`, bone hierarchy with auto-rig, in GeckoLib's
  runtime orientation (verified against JSON twins of the same models). Textures are found by
  model name across the mod namespace. The same models are used for GeckoLib blocks and items.
  A mob's `.animation.json` is read for poses, not played back: every animation becomes one
  still frame (see the mod mob constructor below). MoLang expressions in a keyframe are a
  runtime value and read as rest.
- Vanilla-format `models/entity/*.json` (Create).
- Vanilla mobs read straight from the client jar (Minecraft 26.1+, unobfuscated): the model
  classes' `createBodyLayer()` code is run by a small pure-Python bytecode interpreter, so the
  geometry matches the installed version and the vanilla part tree becomes the rig (ears ->
  head -> body). ~150 mobs including babies and variants. Older (obfuscated) jars fall back
  to the downloadable CEM Template Loader dataset.
- Resource packs on vanilla mobs: OptiFine/EMF `.jem` models replace the mob's parts (OptiFine
  part names mapped onto jar parts by name, tokens and template geometry), per-face UV,
  `sizeAdd`/`sizesAdd`, part `scale`/`texture`/`textureSize`, `.jpm`, `attach`, `baseId`,
  constant `animations`; `cem/<mob>.properties` alternative models; OptiFine/ETF random textures
  (`optifine/random`, `optifine/mob`, `etf/random`, numbered textures) with biome/height/baby/
  name rules; emissive textures; pack.mcmeta overlays; textures moved since older versions.
- Mob variation constructor: pack model, skin, age, per-texture alternatives, geometry layers
  (wool, outer layers, saddles, carpets, patterns), overlays (villager type/profession/level,
  horse markings, eyes), chests. Layers sit on the body's ground; a layer without boxes of its
  own (copper golem eyes) is drawn on the body. An option chosen from a conditional rule (a
  swamp texture, a desert model) moves the Auto axes to that rule's biome and height, so a
  pack's model and textures stay matched. Babies get their own type textures and no
  profession or chests. Skins and overlays leave out LabPBR `_n`/`_s` and emissive `_e`
  maps, textures of the mob's layers, part textures of the pack's models and textures of
  another layout; the Vanilla model is not offered when the pack replaces the mob's skin.
  Animated rotations and positions (`rx`..`rz`, `tx`..`tz`) of pack parts replace the vanilla
  pose of that axis.
- Dye colours: a Color axis for sheep wool (the game's sheep colours), wolf and cat collars and
  the base and pattern of tropical fish.
- `scripts/survey_mob_packs.py --jar <client.jar> --cache <dir> <packs...>` checks every mob
  over each pack. Planet of Mobs 0.1a, HIDYK's REALM 2.15, Excalibur 26.1, KSEPSP, HIDYKs
  Creepers+, AL's Creepers Revamped 2.0, Ashen Custom Mobs: 148 mobs each, 0 errors, 0 missing
  textures.
- **Mobs a mod adds** (`modmob:<ns>:<id>` in the entity list, with the mod's name). Their
  geometry is read out of the mod jar itself, in the four ways mods carry it: a static
  `createBodyLayer()` interpreted like the vanilla ones (Quark, Aquaculture, Iron's Spells,
  Regions Unexplored); the same builders under SRG or intermediary names, resolved against the
  client jar's classes (Forge 1.20.1 mods: Botania, Tinkers', Waystones); a model built in the
  class constructor from a box library the mod does not bundle, emulated here (Citadel:
  Alex's Mobs, Ice and Fire); and Tabula `.tbl` files. GeckoLib `.geo.json` models are linked
  to the mob they belong to instead of being listed on their own.
- A model whose constructor takes an **enum** builds one geometry per constant, and each
  becomes a model of its own (`ModelAnaconda(AnacondaPartIndex)` -> `anaconda_head`,
  `anaconda_neck`, `anaconda_body`, `anaconda_tail`: Alex's Mobs draws its anaconda as a chain
  of part entities). They land together on the mob's Model axis, the one with most geometry
  first. A constructor argument of any other kind is still passed as null.
- A mod mob may have no model of its own and wear a **vanilla** one — Quark's forgotten is a
  skeleton, Tinkers' slimes are slimes. The classes of the mod name the vanilla renderer or
  model they use (`SkeletonRenderer`, `SlimeModel`), and the model comes from the client jar;
  the models the mod does ship for that mob become its accessories on a layer axis (the
  forgotten's hat).
  The link between an entity and its model and textures is rebuilt from the jar: the lang
  file's ids and names, the renderer classes that name a model and the textures they draw,
  the class names, and the mod's texture tree (a resource pack above the mod still overrides
  it). Every plausible model and skin stays on the mob, best first, so what a mod leaves
  ambiguous is chosen on an axis.
- Variation constructor for mod mobs: model, pose (the files of a Tabula pose library such as
  Ice and Fire's dragons; for a GeckoLib model, one frame of every animation the mod's
  `.animation.json` holds for it — sitting, flying, biting, dead — read at the keyframe
  furthest from rest, with the model's own rest pose as the default), skin, the layers the
  model class builds beside the main one (ashen eyes, dead king crown) and the overlays drawn
  on the skin (`_eyes`, `_glow`, `_glowing`, `_emissive`). An overlay is only on by default
  when it belongs to the chosen skin.
- Resource packs over mod mobs: OptiFine/ETF random textures a pack puts under the mod's
  namespace (`assets/<mod>/optifine/random/entity/...`, numbered textures) become texture axes
  of the mod mob, with Auto following their biome/height/name rules like a vanilla mob's.
- Emissive mod layers: a layer or overlay glows when its name says so (`glow`, `glowing`,
  `emissive`, `emission`, `emit`, `eyes`, `lumin`, `shine`, `lit`, or a trailing `_e`) or when
  the mod's own class that draws it does (`LayerVoidWormGlow`, `AshenEyesLayer`,
  `DeadKingEmissiveLayer` — the class names both the layer's purpose and the textures it
  draws, which is the only signal for a texture whose name does not say it, such as Alex's
  Mobs' `soul_vulture_flames_0`). An eyes layer counts as emissive: that is the render type
  vanilla draws it with, and mods keep the convention. The glow goes through the same material
  path as an OptiFine/ETF `_e` map, so the texture's alpha is the emission strength and the
  material has an editable "Emission" value.
- `scripts/survey_mod_mobs.py --jar <client.jar> [--cache <dir>] --mobs <mods...>` reports
  what each mod yields. Over the sample below plus Alex's Caves, Cataclysm and Block Factory's
  Bosses (29 jars in all): 761 models (231 from layer builders, 338
  Citadel-style, 192 Tabula), 29152 cubes, no extraction failures, 367 mobs of 753 lang
  entities, 278 of them matched to their model by name, 2734 skin candidates, 101 animation
  poses on 17 mobs (Block Factory's Bosses 89, Iron's Spells 9, Ars Nouveau 3), 19 textures a
  glow layer class names. Per mod: Alex's
  Mobs 98 mobs, Cataclysm 58, Alex's Caves 57, Iron's Spells 37, Aquaculture 32, Ice and Fire
  26, Ars Nouveau 20, Block Factory's Bosses 19, Quark 7, Simply Swords 4, Supplementaries 4,
  Tinkers' Construct 4, Regions Unexplored 1; the rest of the sample adds no mobs. Checked in
  Blender: Alex's Mobs grizzly bear (Citadel geometry out of an SRG-mapped Forge jar, 90
  faces, 13 bones, poses from its rig), Regions Unexplored ashen (layer builder, eyes layer as
  a second material), Ars Nouveau starbuncle (GeckoLib, 15 bones), Alex's Caves hullbreaker
  (24 bones, the parts the model rotates by 45 degrees among them) and tremorzilla (33 bones,
  parts built from a box class of the mod's own), Iron's Spells ice spider and Block Factory's
  crossbow pirate (animation poses), Quark's forgotten (a vanilla skeleton with the mod's hat
  as a second material) and Tinkers' sky and ender slimes (vanilla slime, own skins).

### Materials
- PNG textures with `.mcmeta` animation — `frames`, `frametime`, and `interpolate` blending
  each frame into the next as the game does — on every texture of a material: base, overlay
  layers (the firefly bush's glow), `_e` emissive and LabPBR `_n` / `_s` maps; alpha modes
  (opaque / clip / blend), biome tint for `tintindex` (only the blocks the game's BlockColors
  colors).
- Import option **Remove double faces** (on by default): coincident duplicate faces removed per
  composite part.

## Tested mods

Sample of popular content mods and their own assets (Minecraft version of the jar in the second
column; vanilla jar of that version used as the base). "Before" is the state of the recovered
repository, "after" the current code.

| Mod (jar) | MC | Blocks | Items | Entities |
|---|---|---|---|---|
| Alex's Mobs 1.22.9 | 1.20.1 (surveyed over 1.21.1) | 34/37 → **36/37** | 285/301 → **294/301** | — |
| Another Furniture 4.0.2 | 1.21.1 | 137/177 → **177/177** | 177/178 → **177/178** | — |
| Aquaculture 2.7.21 | 1.21.1 | 9/11 → **9/11** | 134/136 → **134/136** | — |
| Ars Nouveau 5.13.1 | 1.21.1 | 180/200 → **191/200** | 392/447 → **422/447** | 1/83 → **76/83** |
| Biomes O' Plenty 21.1.0.14 | 1.21.1 | 364/429 → **427/429** | 433/436 → **433/436** | — |
| Botania 455 | 1.20.1 | 541/678 → **644/678** | 813/895 → **885/895** | — |
| Chipped 3.0.7 (Fabric) | 1.20.1 | 6964/6981 → **6981/6981** | 6981/6987 → **6981/6987** | — |
| Create 6.0.10 | 1.21.1 | 540/643 → **635/643** | 746/775 → **774/775** | 8/8 → **8/8** |
| Create Ore Excavation 1.6.1 | 1.20.1 | 0/6 → **0/6** | 8/11 → **8/11** | — |
| Decorative Blocks 4.1.3 | 1.20.1 | 32/56 → **54/56** | 54/54 → **54/54** | — |
| Farmer's Delight 1.3.2 | 1.21.1 | 64/132 → **132/132** | 185/187 → **185/187** | — |
| Handcrafted 4.0.3 | 1.21.1 | 265/267 → **267/267** | 285/285 → **285/285** | — |
| Ice and Fire 2.1.13 | 1.20.1 | 117/126 → **119/126** | 538/567 → **543/567** | — |
| Iron's Spells 'n Spellbooks 3.16.3 | 1.21.1 | 26/29 → **28/29** | 296/337 → **327/337** | 2/41 → **35/41** |
| Macaw's Furniture 3.4.1 | 1.21.1 | 452/652 → **652/652** | 654/654 → **654/654** | — |
| Mekanism 10.7.19 | 1.21.1 | 128/201 → **154/201** | 293/402 → **384/402** | — |
| Quark 4.1-484 | 1.21.1 | 647/809 → **807/809** | 875/1000 → **963/1000** | — |
| Regions Unexplored 0.6.2 | 1.21.1 | 756/859 → **858/859** | 738/746 → **740/746** | — |
| Simply Swords 1.70.2 | 1.21.1 | 1/1 → **1/1** | 458/472 → **458/472** | — |
| Sophisticated Backpacks 3.26.3 | 1.21.1 | 0/6 → **0/6** | 73/79 → **79/79** | — |
| Supplementaries 3.9.9 | 1.21.1 | 204/272 → **233/272** | 251/303 → **275/303** | — |
| Timeless and Classics Zero 1.1.8 | 1.20.1 | 0/6 → **0/6** | 12/21 → **13/21** | — |
| Tinkers' Construct 3.12.0 | 1.20.1 | 311/435 → **342/435** | 499/852 → **812/852** | — |
| Waystones 21.1.44 | 1.21.1 | 44/44 → **44/44** | 60/60 → **60/60** | — |
| Yuushya 2.3.0 | 26.1 | 5437/5773 → **5732/5773** | 5919/5969 → **5889/5930** ¹ | — |
| **Total** | | 17253/18830 (91.6%) → **18523/18830 (98.4%)** | 21159/22154 (95.5%) → **21829/22115 (98.7%)** | 11/132 (8.3%) → **119/132 (90.2%)** |

¹ A 26.1 jar's item list now holds exactly its `items/` definitions (39 internal model files are no
longer listed as items).

Surveyed beside the sample (not in the totals): Alex's Caves 2.0.2 343/354 blocks, 558/573 items;
L_Ender's Cataclysm 3.33 128/138, 283/301; Block Factory's Bosses 2.1.2 46/48, 115/117, 44/44
entities; Waystones 14.1.21 (Forge 1.20.1) 25/25, 33/33.

Numbers re-run on 2026-10-07 with the release code.

Block-entity renderers (2026-10-13, `scripts/survey_be_render.py`): every Create 6.0.10 block
with parts checked side by side with the old assembly in Blender — mechanical arm, mixer,
press, drill, saw, crafter, deployer, fans, gearboxes, encased shafts and cogs, bearings,
pulleys, toolboxes, valve handles, analog lever, schematicannon, frogport, water wheels,
weighted ejector, cuckoo clock — and Create Big Cannons' mounts, breeches and cast moulds.

Checked visually in Blender: Create valve handle (OBJ via parent), nixie tube (composite), cut
wall, encased shaft, water wheel; Macaw's drawer; Another Furniture bench and table; Decorative
Blocks seat; Supplementaries awning, jar, candle holder; Botania floating flower; BOP standing and
hanging signs; Farmer's Delight wall sign; Quark chest; Ars Nouveau spell turret, arcane core,
alteration apparatus, wand, source relay; Yuushya air conditioner; Mekanism combining factory;
Iron's Spells amethyst rapier and ice block projectile; Mekanism brine bucket.

## Not supported (and why)

What is left has nothing to build from in the files. Add Many reports each such asset as a
failure with the reason (and the Add buttons warn), instead of placing an empty object:

- **Leftovers of the mod itself**: blockstates, item models or textures the jar names but does
  not ship (Quark's `*_frame_empty`, Supplementaries' `speedometer`, Tinkers' `*_frame`,
  Regions Unexplored's `ruby`), internal parent models listed as items.
- **Technical blocks the game never draws**: bounding blocks, fake air, particle spawners,
  moving-block and placeholder blocks, fully transparent textures.
- **Shapes built in Java with no model in the jar**: Supplementaries rope buntings and book
  piles, Create Ore Excavation's machine, Botania's animated torch and Gaia head, TACZ guns and
  workbenches (chosen by NBT), a few Ars Nouveau items whose renderer names an unrelated model
  (spell books, Wixie hat), Botania buried petals.
- Mob resource packs: time-based animations, CEM sprites (no reference pack uses them), and
  variants chosen by world state (nbt, professions, health) — the latter are only reachable by
  picking them explicitly in the constructor.

## Running the survey

```bash
python scripts/survey_assets.py --out survey_out path/to/mod1.jar path/to/mod2.jar
python scripts/survey_assets.py --summary-only --out survey_out
```

Vanilla jars are found in the usual launcher folders (Mojang, Prism, Modrinth App, TL); pass
`--vanilla-dir` to add another versions folder.
