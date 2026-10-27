# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Blocks and items of mods drawn by a Java renderer from a model of their own.

A mod block with a block-entity renderer (Botania's avatar, Aquaculture's tackle box,
Supplementaries' bellows) or an item with a `builtin/entity` model (Alex's Mobs' shield of the
deep) keeps nothing but a particle texture in its JSON: the shape is a Java model, the texture
a `ResourceLocation` in the renderer. `mod_models` already reads those models out of the jar
for the mobs (one layer per model class, or per registered location for models a mod
registers inline), so what is left is the link from the asset to its model and texture, made
the way mod_mobs links a mob — by name:

  * the model whose class (`TackleBoxModel`), or the location it is registered under
    (`BotaniaModelLayers.AVATAR`), names the asset — compared as words, so `pylon_mana` is the
    `mana_pylon` and `bellows_block_tile` the `bellows`;
  * the texture whose file is named after the asset, or after the model, in any texture
    folder of the asset's namespace (`textures/model/avatar.png`,
    `textures/entity/tileentity/tackle_box.png`).

A block whose renderer is the vanilla chest renderer with a texture of its own (Aquaculture's
Neptune's bounty) is a chest with that texture.

The geometry is static, centered on the block like the vanilla block entities. Pure Python.
"""

from __future__ import annotations

import logging
import re
import zipfile
from typing import Optional

from .mc_model import BakedGeometry, ResourcePack, pack_memo, split_id

log = logging.getLogger("mcmax")

# Words that say what kind of class or file a name belongs to, not what it is.
_NOISE = frozenset({"block", "tile", "entity", "item", "renderer", "render", "model", "models",
                    "be", "te", "bewlr", "special", "main", "layer", "base", "wall",
                    "the", "of", "a"})
_FACING_YROT = {"south": 0.0, "west": 90.0, "north": 180.0, "east": 270.0}


# Words that mean the same thing in a block's name and a model's.
_SAME = {"skull": "head"}


def _words(name: str) -> frozenset:
    return frozenset(_SAME.get(t, t) for t in re.split(r"[_/.\-]+", name.lower())
                     if t and t not in _NOISE)


def _joined(name: str) -> str:
    """The name's words run together, for a class name split oddly into words
    (`WitherAssaultSHoulderWeapon` -> `wither_assault_s_houlder_weapon`)."""
    return "".join(_SAME.get(t, t) for t in re.split(r"[_/.\-]+", name.lower())
                   if t and t not in _NOISE)


def _cache_dir(pack: ResourcePack) -> Optional[str]:
    stack = [pack]
    while stack:
        p = stack.pop(0)
        subs = getattr(p, "packs", None)
        if subs:
            stack[0:0] = list(subs)
            continue
        cache = getattr(p, "cache_dir", None)
        if cache:
            return cache
    return None


def _mod_layers(pack: ResourcePack, ns: str) -> list:
    """[(jar, layers)] of the mod jars of the stack that have namespace `ns`."""
    from . import mod_models
    from .jar_models import find_client_jar
    out = []
    client = find_client_jar(pack)
    cache = _cache_dir(pack)
    for jar in mod_models.mod_jars(pack):
        info = mod_models.mod_info(jar)
        if info is None or ns not in (info.namespaces or ()) and ns != info.mod_id:
            continue
        try:
            layers = mod_models.load_layers(jar, client, cache)
        except Exception:  # noqa: BLE001 - an unreadable jar has no models to offer
            log.exception("McMax: models of %s not read", jar)
            continue
        out.append((jar, layers))
    return out


def _layer_names(key: str, layer: dict) -> list:
    """The names a model layer goes by: its registered location, its model (class) name, and
    for a layer of a registrar class (`client_registry#spider_head`) the layer's own name."""
    names = []
    if layer.get("location"):
        names.append(layer["location"])
    if not layer.get("synthetic"):
        names.append(layer.get("model") or key.split("#")[0])
    lname = layer.get("layer") or key.partition("#")[2]
    if lname and lname not in ("main", "armor") and not lname.startswith("armor"):
        names.append(lname)
    return names


def find_layer(pack: ResourcePack, asset_id: str) -> Optional[tuple]:
    """(layers, layer key) of the mod model drawing `asset_id`, or None.

    A model named the asset wins; failing that, a model named the asset without its variant
    word, the one model the variants share (Ice and Fire's `pixie_house` for
    `pixie_house_birch`, `troll_weapon` for `troll_weapon_axe`, `death_worm_gauntlet` for
    `deathworm_gauntlet_red`): the longest such name of at least two words."""
    ns, path = split_id(asset_id, "blockstates")
    leaf = path.rsplit("/", 1)[-1]
    want = _words(leaf)
    joined = _joined(leaf)
    if not want:
        return None
    best = None
    for _jar, layers in _mod_layers(pack, ns):
        for key, layer in layers.items():
            lname = layer.get("layer") or key.partition("#")[2]
            if lname.startswith("armor"):
                continue
            for name in _layer_names(key, layer):
                have, hjoined = _words(name), _joined(name)
                if have == want or hjoined == joined:
                    tier = 0
                elif len(have) >= 2 and (have < want or joined.startswith(hjoined)):
                    tier = 1
                else:
                    continue
                rank = (tier, -len(hjoined), 0 if lname == "main" else 1, key)
                if best is None or rank < best[0]:
                    best = (rank, layers, key)
    return (best[1], best[2]) if best else None


# Folder names that say where a texture is kept, not what it is.
_FOLDERS = frozenset({"textures", "texture", "models", "model", "entity", "entities", "blocks",
                      "items", "tileentity", "tileentities", "render", "misc", ".."})


def _textures_of(pack: ResourcePack, ns: str) -> list:
    """[(texture id, words of its file name)] of namespace `ns`."""
    memo = pack_memo(pack, "textures_of")       # dies with the source stack
    key = ns
    if key not in memo:
        out = []
        try:
            for n, rel in pack.list_assets(".png"):
                if n != ns:
                    continue
                if rel.startswith("textures/"):
                    path = rel[len("textures/"):-len(".png")]
                else:
                    # a renderer may name a file outside textures/ (Mekanism's `render/`):
                    # its id climbs out of the texture folder
                    path = "../" + rel[:-len(".png")]
                if path.startswith(("gui/", "font/", "particle/", "mob_effect/", "painting/",
                                    "map/", "misc/", "environment/", "models/armor/",
                                    "../gui/", "../resourcepacks/")):
                    continue
                out.append((f"{ns}:{path}", _words(path.rsplit("/", 1)[-1]), path,
                            _words(path) - _FOLDERS))
        except Exception:  # noqa: BLE001
            log.exception("McMax: textures of %s not listed", ns)
        memo[key] = out
    return memo[key]


def _folder_rank(path: str) -> int:
    """Renderer textures live in entity/model folders; a block sheet of the same name is next,
    an item icon last."""
    if path.startswith(("item/", "items/")):
        return 2
    if path.startswith(("block/", "blocks/")):
        return 1
    return 0


def find_texture(pack: ResourcePack, asset_id: str, model_names=(),
                 size: Optional[tuple] = None) -> Optional[str]:
    """The texture of a Java-drawn asset, by its file name: named after the asset, else after
    its model; failing both, a renderer texture (not an icon) named with part of the name — a
    model shared by variants draws one sheet for all (Mekanism's `jetpack` for the armored
    jetpack, `scuba_set` for the mask and the tank). A file of the size the model is laid out
    for wins (`size`, when the model states it), then the folder (_folder_rank)."""
    from .mod_mobs import _png_size
    ns, path = split_id(asset_id, "blockstates")
    textures = _textures_of(pack, ns)

    def rank(tp):
        fits = 0
        if size:
            try:
                rel = tp[1][3:] if tp[1].startswith("../") else f"textures/{tp[1]}"
                have = _png_size(pack.open_asset(ns, f"{rel}.png"))
            except Exception:  # noqa: BLE001
                have = None
            fits = 0 if have and tuple(have) == tuple(size) else 1
        return (fits, _folder_rank(tp[1]), tp[1].startswith("../"), len(tp[1]), tp[1])

    names = [_words(path.rsplit("/", 1)[-1])] + [_words(n) for n in model_names]
    for words in names:
        if not words:
            continue
        found = [(tex, p) for tex, w, p, _pw in textures if w == words]
        if found:
            return min(found, key=rank)[0]
    for words in names:
        # named by its folders too (Ice and Fire's `models/troll/weapon/weapon_axe`)
        found = [(tex, p) for tex, _w, p, pw in textures if words and pw == words]
        if found:
            return min(found, key=rank)[0]
    leaf = [t for t in re.split(r"[_/.\-]+", path.rsplit("/", 1)[-1].lower()) if t]
    first = _SAME.get(leaf[0], leaf[0]) if leaf else None
    want = names[0]
    partial = [(len(w & want), tex, p) for tex, w, p, _pw in textures
               if w and first in w and _folder_rank(p) == 0 and (w <= want or len(w) > 1)]
    if partial:
        best = max(n for n, _t, _p in partial)
        return min(((tex, p) for n, tex, p in partial if n == best), key=rank)[0]
    return None


_CHEST_MEMO: dict = {}


def _chest_sprites(jar: str) -> dict:
    """{name: sprite path} named by the jar's renderer classes that extend the vanilla chest
    renderer (`entity/tileentity/neptunes_bounty`), read once per jar."""
    if jar in _CHEST_MEMO:
        return _CHEST_MEMO[jar]
    marker = b"net/minecraft/client/renderer/blockentity/ChestRenderer"
    out: dict = {}
    try:
        with zipfile.ZipFile(jar) as z:
            for name in z.namelist():
                if not name.endswith("Renderer.class"):
                    continue
                data = z.read(name)
                if marker not in data:
                    continue
                for chunk in re.findall(rb"[a-z0-9_/.:-]{4,}", data):
                    text = chunk.decode("ascii").split(":", 1)[-1]
                    if "/" not in text:
                        continue
                    rel = text.removeprefix("textures/").removesuffix(".png")
                    out.setdefault(rel.rsplit("/", 1)[-1], rel)
    except (OSError, zipfile.BadZipFile):
        pass
    _CHEST_MEMO[jar] = out
    return out


def _chest_texture(pack: ResourcePack, asset_id: str) -> Optional[str]:
    """The texture of a block drawn by a subclass of the vanilla chest renderer: the sprite the
    renderer names after the block."""
    import os
    from . import mod_models
    ns, path = split_id(asset_id, "blockstates")
    leaf = path.rsplit("/", 1)[-1]
    for jar in mod_models.mod_jars(pack):
        info = mod_models.mod_info(jar)
        if info is None or ns not in (info.namespaces or ()):
            continue
        rel = _chest_sprites(jar).get(leaf)
        if rel is None:
            continue
        tex = f"{ns}:{rel}"
        p = pack.texture_path(tex)
        if p and os.path.isfile(p):
            return tex
    return None


_LINK_MEMO: dict = {}


def _class_links(jar: str, names: frozenset) -> dict:
    """{words of a class name: model names its code names} for the classes of a mod jar, the
    names limited to `names` (the GeckoLib models and model layers of the mod). A class and
    its inner classes count as one (Ars Nouveau's `WixieHat` registers its renderer in
    `WixieHat$1` with the model name `witch_hat`). Read once per jar."""
    key = (jar, names)
    if key in _LINK_MEMO:
        return _LINK_MEMO[key]
    from .mod_models import model_key
    out: dict = {}
    try:
        with zipfile.ZipFile(jar) as z:
            for name in z.namelist():
                if not name.endswith(".class"):
                    continue
                outer = name[: -len(".class")].rsplit("/", 1)[-1].split("$", 1)[0]
                found = {t.decode("ascii") for t in re.findall(rb"[a-z0-9_]{3,}", z.read(name))}
                found &= names
                if found:
                    out.setdefault(_words(model_key(outer)), set()).update(found)
    except (OSError, zipfile.BadZipFile):
        pass
    _LINK_MEMO[key] = out
    return out


def _linked_geo(pack: ResourcePack, asset_id: str) -> Optional[str]:
    """The GeckoLib model a class named after the asset names in its code, when the model
    file goes by another name (Ars Nouveau's Wixie hat draws `witch_hat.geo.json`)."""
    from . import mod_models
    from .entity_import import _name_from_rel
    ns, path = split_id(asset_id, "blockstates")
    want = _words(path.rsplit("/", 1)[-1])
    try:
        geo = frozenset(_name_from_rel(rel) for n, rel in pack.list_assets(".geo.json")
                        if n == ns)
    except Exception:  # noqa: BLE001
        return None
    if not geo or not want:
        return None
    for jar in mod_models.mod_jars(pack):
        info = mod_models.mod_info(jar)
        if info is None or ns not in (info.namespaces or ()):
            continue
        found = _class_links(jar, geo).get(want)
        if not found:
            continue
        if len(found) == 1:
            return next(iter(found))
        # the class names other models too (a mob it interacts with): the one sharing a word
        # with the asset, when only one does
        scored = sorted(((len(_words(n) & want), n) for n in found), reverse=True)
        if scored[0][0] and scored[0][0] > scored[1][0]:
            return scored[0][1]
    return None


_HEAD = re.compile(r"^(.+?)_(?:wall_)?(?:head|skull)$")


def _find_head_part(part: dict) -> Optional[dict]:
    for name, child in part.get("children") or []:
        if name == "head":
            return child
    for _name, child in part.get("children") or []:
        found = _find_head_part(child)
        if found is not None:
            return found
    return None


def _vanilla_head(pack: ResourcePack, leaf: str) -> Optional[tuple]:
    """(layer, texture) for a mod's head of a vanilla mob (Tinkers' Construct's `blaze_head`):
    the `head` part of that mob's model in the client jar, with its skin."""
    m = _HEAD.match(leaf)
    if m is None:
        return None
    mob = m.group(1)
    from .jar_models import find_client_jar, find_texture as mob_texture, load_layers
    jar = find_client_jar(pack)
    if jar is None:
        return None
    try:
        layers = load_layers(jar, _cache_dir(pack))
    except Exception:  # noqa: BLE001 - an unreadable jar has no heads
        return None
    layer = layers.get(f"{mob}#main")
    head = _find_head_part(layer["root"]) if layer else None
    if head is None:
        return None
    tex = mob_texture(pack, mob)
    if tex is None:
        return None
    zero = {**head, "pose": [0.0] * 6 + list(head.get("pose", [0.0] * 9)[6:9] or [1.0] * 3)}
    root = {"pose": [0.0] * 6 + [1.0] * 3, "cubes": [], "children": [["head", zero]]}
    return {**layer, "root": root}, tex


def _center(geo: BakedGeometry, scale: float) -> None:
    """Center the geometry on the block (x/z), standing on its floor."""
    xs = [v[0] for f in geo.faces for v in f.verts]
    ys = [v[1] for f in geo.faces for v in f.verts]
    zs = [v[2] for f in geo.faces for v in f.verts]
    dx = 8.0 * scale - (min(xs) + max(xs)) / 2.0
    dz = 8.0 * scale - (min(zs) + max(zs)) / 2.0
    dy = -min(ys)
    for f in geo.faces:
        f.verts = [(v[0] + dx, v[1] + dy, v[2] + dz) for v in f.verts]


def bake_java_asset(asset_id: str, pack: ResourcePack, props: Optional[dict] = None,
                    scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """Static geometry of a mod block or item drawn by a Java renderer from a model of the mod
    (see the module docstring), turned by the block's `facing`; None when nothing matches."""
    ns, path = split_id(asset_id.split("[", 1)[0], "blockstates")
    if ns == "minecraft":
        return None
    props = props or {}
    facing = props.get("facing")
    found = find_layer(pack, asset_id)
    head = None
    if found is None:
        linked = _linked_geo(pack, asset_id)
        if linked is not None:
            from .entity_import import bake_geo_asset
            geo = bake_geo_asset(pack, f"{ns}:{linked}", scale=scale)
            if geo.faces:
                return geo
        head = _vanilla_head(pack, path.rsplit("/", 1)[-1])
        if head is None:
            tex = _chest_texture(pack, asset_id)
            if tex is None:
                return None
            from .entity import bake_chest
            return bake_chest(tex, facing if facing in _FACING_YROT else "south", scale=scale)
    if head is not None:
        layer, tex = head
        key = f"{layer.get('model')}#head"
    else:
        layers, key = found
        layer = layers[key]
        size = layer.get("texture_size")
        tex = find_texture(pack, asset_id, _layer_names(key, layer),
                           tuple(int(v) for v in size) if size else None)
        if tex is None:
            log.info("McMax: no texture found for %s (model %s)", asset_id, key)
            tex = f"{ns}:entity/{path.rsplit('/', 1)[-1]}"
    from .entity_import import bake_rigged_model
    from .jar_models import to_imported_model
    try:
        geo, _bones = bake_rigged_model(to_imported_model(layer), tex, scale=scale)
    except Exception:  # noqa: BLE001 - a model that does not bake is no model
        log.exception("McMax: model %s of %s did not bake", key, asset_id)
        return None
    if not geo.faces:
        return None
    half = 8.0 * scale
    for f in geo.faces:
        f.bone = None
        f.verts = [(v[0] + half, v[1], v[2] + half) for v in f.verts]
    if head is not None:
        _center(geo, scale)
    if facing in _FACING_YROT:
        from .entity import _rotate
        _rotate(geo, 0.0, _FACING_YROT[facing], pivot=(8.0, 0.0, 8.0), scale=scale)
    return geo


def bake_by_particle(name: str, particle: Optional[str], pack: ResourcePack,
                     scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """A Java-drawn mod block found through the particle texture its model keeps, which mods
    set to the texture the renderer draws:

      * a GeckoLib model named like that texture (Ars Nouveau's storage lectern keeps
        `block/book_wyrm_lectern`, the model `book_wyrm_lectern.geo.json`; the repository
        controller `storage_catalog_filtered`, the model `storage_catalog`);
      * the texture itself as a sprite when it is named after the block (Botania's light
        relays draw their sprite facing the camera): two crossed planes, like a plant.
    None when neither applies."""
    if not particle:
        return None
    ns, path = split_id(name, "blockstates")
    pns, ppath = split_id(particle, "textures")
    if ns == "minecraft" or pns != ns:
        return None
    pleaf = ppath.rsplit("/", 1)[-1]
    from .entity_import import _name_from_rel, bake_geo_asset
    try:
        geo_names = [_name_from_rel(rel) for n, rel in pack.list_assets(".geo.json") if n == ns]
    except Exception:  # noqa: BLE001
        geo_names = []
    match = pleaf if pleaf in geo_names else max(
        (g for g in geo_names if pleaf.startswith(g + "_")), key=len, default=None)
    if match is not None:
        geo = bake_geo_asset(pack, f"{ns}:{match}", scale=scale)
        if geo.faces:
            return geo
    if _words(pleaf) == _words(path.rsplit("/", 1)[-1]):
        p = pack.texture_path(particle)
        import os
        if p and os.path.isfile(p):
            from .mc_model import ResolvedModel, bake_model
            faces = {d: {"uv": [0, 0, 16, 16], "texture": "#cross"} for d in ("north", "south")}
            cross = [{"from": [0.8, 0, 8], "to": [15.2, 16, 8],
                      "rotation": {"origin": [8, 8, 8], "axis": "y", "angle": 45,
                                   "rescale": True}, "faces": faces},
                     {"from": [8, 0, 0.8], "to": [8, 16, 15.2],
                      "rotation": {"origin": [8, 8, 8], "axis": "y", "angle": 45,
                                   "rescale": True},
                      "faces": {d: {"uv": [0, 0, 16, 16], "texture": "#cross"}
                                for d in ("east", "west")}}]
            return bake_model(ResolvedModel(textures={"cross": particle}, elements=cross),
                              scale=scale)
    return None
