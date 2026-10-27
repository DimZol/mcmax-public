# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Vanilla entity models read straight from the Minecraft client jar, WITH their part hierarchy.

Vanilla entity geometry is Java code: each model class has a static `createBodyLayer()` that
builds a tree of `PartDefinition`s (`addOrReplaceChild(name, cubes, pose)`), and
`LayerDefinitions.createRoots()` collects every model layer of the game. Minecraft 26.1+ ships
an unobfuscated jar, so we run that method with the pure-Python bytecode interpreter
(`jvm_interp`) and read the resulting part tree: cubes (texture offset, box, deformation,
mirror), part poses (offset, rotation, scale) and — the point of all this — which part is a
child of which. That tree becomes the rig directly (ears -> head, real_head -> head, ...), so
nothing has to be annotated per mob, and the geometry is exactly the one of the user's
Minecraft version.

Coordinates: vanilla model space is Y-down with the front at -Z. The shared entity baker
(`entity_import`) works in the OptiFine-CEM display space, which is vanilla mirrored in X and
Y (verified against the CEM Template Loader data: display = (-x, 24 - y, z), X/Y rotations
negated). A vanilla part pose therefore maps to a bone with translate (-x, -y, z), rotation
(-xRot, -yRot, zRot) in degrees, the same scale, and boxes mirrored in X and Y; grounding
removes the constant 24.

Older, obfuscated jars (before 26.1) have no readable `LayerDefinitions`; `supports_jar`
returns False for them and the caller falls back to the CEM Template Loader dataset.

Extraction takes about a second and is cached per jar (path + mtime + size) as JSON.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import zipfile
from typing import Optional

from .mc_model import HEAVY_LOCK, ResourcePack, write_atomic

log = logging.getLogger("mcmax")

JAR_PREFIX = "jarmodel:"
_FORMAT = 1
_LAYER_DEFINITIONS = "net/minecraft/client/model/geom/LayerDefinitions"
_MODEL_PKG = "net/minecraft/client/model/"
# Model packages that hold living entities; object/ (boats, chests, signs...), effects/ and
# geom/ are not mobs. Top-level model classes (HumanoidModel, QuadrupedModel) build mobs too.
_MOB_SUBPACKAGES = ("animal/", "monster/", "ambient/", "npc/", "player/")
# Main layers built by mob model classes that are accessories or overlays of another mob
# (horse armor, happy ghast harness, llama spit, villager without hat...), not a mob.
_ACCESSORY_SUFFIXES = ("_armor", "_harness", "_ropes", "_no_hat", "_spit", "_stinger",
                       "_saddle")
_NOT_MOBS = frozenset({"shulker_box"})

_MEMO: dict = {}
_SUPPORT_MEMO: dict = {}


# ---------------------------------------------------------------------------
# jar discovery
# ---------------------------------------------------------------------------

def _stat_key(path: str):
    try:
        st = os.stat(path)
        return (os.path.abspath(path), int(st.st_mtime), st.st_size)
    except OSError:
        return None


def supports_jar(jar_path: str) -> bool:
    """True when the jar has readable (unobfuscated) model classes. Memoized per file state,
    so it is cheap enough for UI draw callbacks."""
    key = _stat_key(jar_path)
    if key is None:
        return False
    if key not in _SUPPORT_MEMO:
        try:
            with zipfile.ZipFile(jar_path) as z:
                z.getinfo(_LAYER_DEFINITIONS + ".class")
            _SUPPORT_MEMO[key] = True
        except (KeyError, OSError, zipfile.BadZipFile):
            _SUPPORT_MEMO[key] = False
    return _SUPPORT_MEMO[key]


def find_client_jar(pack: ResourcePack) -> Optional[str]:
    """Path of the first source in the pack stack that is a client jar with readable models."""
    stack = [pack]
    while stack:
        p = stack.pop(0)
        subs = getattr(p, "packs", None)
        if subs:
            stack[0:0] = list(subs)
            continue
        jar = getattr(p, "jar_path", None)
        if jar and supports_jar(jar):
            return jar
    return None


def _jar_signature(jar_path: str) -> str:
    key = _stat_key(jar_path)
    sig = "|".join(str(k) for k in key) if key else os.path.abspath(jar_path)
    base = os.path.splitext(os.path.basename(jar_path))[0]
    return f"{base}_{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:12]}"


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

def extract_layers(jar_path: str) -> dict:
    """Run LayerDefinitions.createRoots() from the jar -> {"<model>#<layer>": layer dict}.

    Layer dict: {"model", "layer", "owner" (the model class that built it, or ""),
    "texture_size": [w, h], "root": part}; part: {"pose": [x, y, z, xRot, yRot, zRot, xScale,
    yScale, zScale], "cubes": [...], "children": [[name, part], ...]} with cubes
    {"origin", "size", "grow", "mirror", "uv", "uv_scale", "faces"} in vanilla model space.
    Layers whose builder fails are skipped (logged), the rest are still returned."""
    from .jvm_interp import Interpreter, JavaError, JavaThrow

    with zipfile.ZipFile(jar_path) as z:
        names = set(z.namelist())

        def loader(cls: str):
            arc = cls + ".class"
            return z.read(arc) if arc in names else None

        it = Interpreter(loader)
        puts: list = []
        # id(value) -> (value, model class that built it). createRoots first stores most
        # layers in locals and registers them later (sometimes under several keys), so the
        # owner is attached to the value when it is built, and inherited through calls such
        # as `layer.apply(transformer)` that derive a new value from it.
        owner_of: dict = {}

        def on_call(ref, args, result):
            if result is None or isinstance(result, (int, float, str)) or id(result) in owner_of:
                return
            owner = ref.owner if (ref.owner.startswith(_MODEL_PKG)
                                  and not ref.owner.startswith(_MODEL_PKG + "geom/")) else ""
            if not owner:
                owner = next((owner_of[id(a)][1] for a in args if id(a) in owner_of), "")
            if owner:
                owner_of[id(result)] = (result, owner)

        def on_put(key, value):
            entry = owner_of.get(id(value))
            puts.append((key, value, entry[1] if entry else ""))

        it.on_root_call = on_call
        it.on_map_put = on_put
        try:
            it.invoke_static(_LAYER_DEFINITIONS, "createRoots", "()Ljava/util/Map;", soft=True)
        except JavaThrow:
            # createRoots ends by checking that every known layer was registered; layers we
            # skipped (beds, double chests) make that check throw — the collected puts stand.
            pass
        except JavaError:
            log.exception("McMax: jar model extraction aborted")

        for where, msg in it.errors:
            log.debug("McMax: jar models: %s failed: %s", where, msg)

        out = {}
        for key, value, owner in puts:
            try:
                model = key.fields["model"].fields["path"]
                layer = key.fields["layer"]
                root = value.fields["mesh"].fields["root"]
                out[f"{model}#{layer}"] = {
                    "model": model, "layer": layer, "owner": owner,
                    "texture_size": _texture_size(value.fields.get("material")),
                    "root": _part(root),
                }
            except (KeyError, AttributeError, TypeError, ValueError):
                log.debug("McMax: jar models: unreadable layer %r", key)
        return out


def _texture_size(material) -> list:
    f = getattr(material, "fields", {}) or {}
    w, h = f.get("xTexSize"), f.get("yTexSize")
    if not isinstance(w, int) or not isinstance(h, int):
        ints = [v for v in f.values() if isinstance(v, int)]
        w, h = ints[:2] if len(ints) >= 2 else (64, 64)
    return [w, h]


def _vec(obj, names=("x", "y", "z"), default=0.0) -> list:
    f = getattr(obj, "fields", {}) or {}
    return [float(f.get(n, default)) for n in names]


def _part(p) -> dict:
    from .jvm_interp import EnumRef

    f = p.fields
    pose = _vec(f.get("partPose"), ("x", "y", "z", "xRot", "yRot", "zRot")) + \
        _vec(f.get("partPose"), ("xScale", "yScale", "zScale"), 1.0)
    cubes = []
    for c in f.get("cubes") or []:
        cf = c.fields
        faces = cf.get("visibleFaces")
        labels = sorted({e.name.lower() for e in (faces or {}) if isinstance(e, EnumRef)})
        cubes.append({
            "origin": _vec(cf.get("origin")),
            "size": _vec(cf.get("dimensions")),
            "grow": _vec(cf.get("grow"), ("growX", "growY", "growZ")),
            "mirror": bool(cf.get("mirror")),
            "uv": _vec(cf.get("texCoord"), ("u", "v")),
            "uv_scale": _vec(cf.get("texScale"), ("u", "v"), 1.0),
            "faces": labels if faces is not None and len(labels) < 6 else None,
        })
    children = [[str(name), _part(child)] for name, child in (f.get("children") or {}).items()]
    return {"pose": pose, "cubes": cubes, "children": children}


def load_layers(jar_path: str, cache_dir: Optional[str] = None) -> dict:
    """extract_layers, memoized in-process and cached as JSON under cache_dir. {} when the jar
    is not supported."""
    sig = _jar_signature(jar_path)
    if sig in _MEMO:
        return _MEMO[sig]
    with HEAVY_LOCK:
        return _load_layers_locked(jar_path, cache_dir=cache_dir)


def _load_layers_locked(jar_path: str, cache_dir: Optional[str] = None) -> dict:
    sig = _jar_signature(jar_path)
    if sig in _MEMO:
        return _MEMO[sig]
    path = os.path.join(cache_dir, "jar_models", f"{sig}.json") if cache_dir else None
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("format") == _FORMAT:
                _MEMO[sig] = data["layers"]
                return _MEMO[sig]
        except (OSError, ValueError, KeyError):
            log.warning("McMax: unreadable jar model cache %s — re-extracting", path)
    layers = extract_layers(jar_path) if supports_jar(jar_path) else {}
    _MEMO[sig] = layers
    if path and layers:
        try:
            write_atomic(path, json.dumps({"format": _FORMAT, "layers": layers}))
        except OSError:
            log.warning("McMax: could not write jar model cache %s", path)
    return layers


# ---------------------------------------------------------------------------
# listing
# ---------------------------------------------------------------------------

def is_mob_layer(layer: dict) -> bool:
    """The main layer of a mob: built by a living-entity model class, not an accessory."""
    if layer.get("layer") != "main":
        return False
    model = layer.get("model") or ""
    if model in _NOT_MOBS or model.endswith(_ACCESSORY_SUFFIXES):
        return False
    owner = layer.get("owner") or ""
    if not owner.startswith(_MODEL_PKG):
        return False
    rest = owner[len(_MODEL_PKG):]
    return "/" not in rest or rest.startswith(_MOB_SUBPACKAGES)


def mob_ids(layers: dict) -> list:
    """Sorted entity ids (model names) of the mob layers."""
    return sorted(l["model"] for l in layers.values() if is_mob_layer(l))


# Object model packages: boats, minecarts, the end crystal, shield, trident, projectiles...
_OBJECT_SUBPACKAGES = ("object/", "effects/")
# Objects the built-in entities or the Block tab already cover (chest, shulker box, the five
# skull heads, banners, bell...) and effects that are no object of their own.
_OBJECT_SKIP = frozenset({
    "chest", "shulker_box", "armor_stand", "armor_stand_small", "leash_knot", "bell",
    "standing_banner", "wall_banner", "spin_attack", "skeleton_skull", "wither_skeleton_skull",
    "zombie_head", "creeper_head", "player_head"})


def is_object_layer(layer: dict) -> bool:
    """The main layer of a non-mob entity model (boat, minecart, end crystal, shield...):
    built by an object/effects model class, or by a renderer itself (wither skull)."""
    if layer.get("layer") != "main":
        return False
    model = layer.get("model") or ""
    if model in _OBJECT_SKIP or model.startswith(("decorated_pot", "conduit")):
        return False
    owner = layer.get("owner") or ""
    if not owner:
        return True
    return owner.startswith(tuple(_MODEL_PKG + p for p in _OBJECT_SUBPACKAGES))


def is_object_model(layer: dict) -> bool:
    """A layer built by an object model class (`model/object/`: boats, carts, chests...)."""
    return (layer.get("owner") or "").startswith(_MODEL_PKG + "object/")


def object_ids(layers: dict) -> list:
    """Sorted entity ids of the object layers (`boat/oak`, `minecart`, `end_crystal`...)."""
    return sorted(l["model"] for l in layers.values() if is_object_layer(l))


def label_for(entity_id: str) -> str:
    if entity_id.startswith(JAR_PREFIX):
        entity_id = entity_id[len(JAR_PREFIX):]
    if "/" in entity_id:        # boat/oak -> Oak Boat
        kind, _, variant = entity_id.rpartition("/")
        entity_id = f"{variant} {kind}"
    return entity_id.replace("/", " ").replace("_", " ").title()


# Skins whose file name shares nothing with the model name.
_TEXTURE_HINTS = {
    "player": "entity/player/wide/steve",
    "player_slim": "entity/player/slim/alex",
    "giant": "entity/zombie/zombie",
    "tropical_fish_small": "entity/fish/tropical_a",
    "tropical_fish_large": "entity/fish/tropical_b",
    "sniffer_baby": "entity/sniffer/snifflet",
    # objects: every minecart wears the minecart texture; skins outside the scanned folders
    "chest_minecart": "entity/minecart/minecart",
    "command_block_minecart": "entity/minecart/minecart",
    "furnace_minecart": "entity/minecart/minecart",
    "hopper_minecart": "entity/minecart/minecart",
    "spawner_minecart": "entity/minecart/minecart",
    "tnt_minecart": "entity/minecart/minecart",
    "shield": ("entity/shield/shield_base_nopattern", "entity/shield_base_nopattern"),
    "elytra": "entity/equipment/wings/elytra",
    "elytra_baby": "entity/equipment/wings/elytra",
    "llama_spit": "entity/llama/llama_spit",
    "shulker_bullet": "entity/shulker/spark",
    "player_head": "entity/player/wide/steve",
    "dragon_skull": "entity/enderdragon/dragon",
    # the variant a mob has in its default state, where the alphabet would pick another
    "horse": "entity/horse/horse_white",
    "llama": "entity/llama/llama_creamy",
    "rabbit": "entity/rabbit/rabbit_brown",
    "parrot": "entity/parrot/parrot_red_blue",
    "axolotl": "entity/axolotl/axolotl_lucy",
    "cat": "entity/cat/cat_tabby",
}
# Textures that are never a mob's own skin: equipment overlays and projectiles.
_TEXTURE_SKIP_PREFIXES = ("entity/equipment/",)
_TEXTURE_SKIP_SUFFIXES = ("_spit",)


def texture_index(pack: ResourcePack) -> set:
    """The pack's entity textures usable as a mob skin (see find_texture)."""
    from .builtins import index_entity_textures
    return {t for t in index_entity_textures(pack)
            if not t.startswith(_TEXTURE_SKIP_PREFIXES) and not t.endswith(_TEXTURE_SKIP_SUFFIXES)}


def _name_candidates(name: str) -> list:
    """Name spellings a vanilla skin may use, most likely first: the name itself, rotated
    tokens (cold_pig -> pig_cold, skeleton_horse -> horse_skeleton), trailing tokens dropped
    (copper_golem_running -> copper_golem, salmon_large -> salmon), leading tokens dropped
    (ender_dragon -> dragon)."""
    tokens = name.split("_")
    out = [name]
    out += ["_".join(tokens[i:] + tokens[:i]) for i in range(1, len(tokens))]
    out += ["_".join(tokens[:i]) for i in range(len(tokens) - 1, 0, -1)]
    out += ["_".join(tokens[i:]) for i in range(1, len(tokens))]
    seen = set()
    return [c for c in out if not (c in seen or seen.add(c))]


def _exact_texture(candidate: str, index, folder_tokens=None) -> Optional[str]:
    """A texture whose file is named exactly like `candidate` (ignoring underscores), or its
    `_temperate` biome default; the one inside `entity/<candidate>/` and shortest wins. The
    `_temperate` default wins over a plain name next to it: the game draws `pig_temperate`, an
    old `pig.png` left in a pack is not used any more.

    folder_tokens, when given, additionally requires the texture's folder to contain one of
    them — used for shortened names, so `ender` (from ender_dragon) cannot pick
    `entity/chest/ender` while `copper_golem` still finds `entity/copper_golem/copper_golem`."""
    key = candidate.replace("_", "")
    hits = []
    for tid in index:
        base = tid.rsplit("/", 1)[-1]
        if base.replace("_", "") not in (key, key + "temperate"):
            continue
        folder = tid.rsplit("/", 1)[0].rsplit("/", 1)[-1]
        if folder_tokens is not None and not any(t in folder for t in folder_tokens):
            continue
        hits.append((folder.replace("_", "") != key, base.replace("_", "") != key + "temperate",
                     len(tid), tid))
    return min(hits)[3] if hits else None


def _adult_texture(pack: ResourcePack, name: str, index) -> Optional[str]:
    from .builtins import find_entity_texture
    hints = _TEXTURE_HINTS.get(name)
    for hint in ((hints,) if isinstance(hints, str) else hints or ()):
        if hint in index:
            return hint
    candidates = _name_candidates(name)
    tokens = [t for t in name.split("_") if len(t) > 2]
    full = set(tokens)
    first = name.split("_")[0]
    for c in candidates:
        # rotations keep every token; shortened names must also match by folder — and a name
        # that lost its leading token (pufferfish_small -> small) by the folder of that token,
        # or `small` finds a pack's `entity/zombie/desert_hats/small/small`
        c_tokens = c.split("_")
        shortened = set(c_tokens) != set(name.split("_"))
        folder_tokens = full if shortened else None
        if shortened and first not in c_tokens:
            folder_tokens = {first}
        found = _exact_texture(c, index, folder_tokens)
        if found is not None:
            return found
    for c in candidates:
        found = find_entity_texture(pack, c, index=index)
        if found is not None:
            return found
    return None


def _texture_exists(pack: ResourcePack, tex: str) -> bool:
    """A hinted skin outside the scanned index (an equipment texture such as the elytra)."""
    try:
        path = pack.texture_path(tex)
        return bool(path and os.path.isfile(path))
    except Exception:  # noqa: BLE001
        return False


def find_texture(pack: ResourcePack, name: str, index=None) -> Optional[str]:
    """Skin for a jar model. Babies use the `_baby` sibling of their adult's skin
    (pig_baby -> entity/pig/pig_temperate_baby), else the adult skin."""
    if index is None:
        index = texture_index(pack)
    hints = _TEXTURE_HINTS.get(name)
    for hint in ((hints,) if isinstance(hints, str) else hints or ()):
        if hint in index or _texture_exists(pack, hint):
            return hint
    if name.endswith("_baby"):
        base = name[:-len("_baby")]
        base_hint = _TEXTURE_HINTS.get(base)
        adult = base_hint if isinstance(base_hint, str) and base_hint in index \
            else _adult_texture(pack, base, index)
        if adult is not None and adult + "_baby" in index:
            return adult + "_baby"
        for c in _name_candidates(base):
            found = _exact_texture(c + "_baby", index)
            if found is not None:
                return found
        return adult
    return _adult_texture(pack, name, index)


def adult_of(model: str, layers: dict) -> Optional[str]:
    """The adult mob whose Age axis draws this baby model (`zombie_villager_baby` ->
    `zombie_villager`), or None for any other model. Picked on its own, a baby model would be
    dressed like the adult — the adult's biome clothes on the baby's layout."""
    if not model.endswith("_baby"):
        return None
    adult = model[:-len("_baby")]
    layer = layers.get(f"{adult}#main")
    return adult if layer is not None and is_mob_layer(layer) else None


def available_entities(pack: ResourcePack, cache_dir: Optional[str] = None) -> list:
    """[(jarmodel:<id>, label)] for every mob layer of the pack's client jar that can be
    textured, then the object layers (boats, minecarts, end crystal, shield, trident...).
    A baby model is not listed apart from its adult: it is the adult's Age axis.
    Empty when the pack has no supported (26.1+) client jar."""
    jar = find_client_jar(pack)
    if jar is None:
        return []
    layers = load_layers(jar, cache_dir)
    index = texture_index(pack)
    return [(f"{JAR_PREFIX}{eid}", label_for(eid))
            for eid in mob_ids(layers) + object_ids(layers)
            if adult_of(eid, layers) is None and find_texture(pack, eid, index) is not None]


# ---------------------------------------------------------------------------
# conversion + baking
# ---------------------------------------------------------------------------

_IDENTITY_POSE = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0]


def _has_geometry(part: dict) -> bool:
    return bool(part["cubes"]) or any(_has_geometry(c) for _n, c in part["children"])


def _bone(name: str, part: dict):
    from .entity_import import _Bone, _Box
    x, y, z, xr, yr, zr, xs, ys, zs = part["pose"]
    bone = _Bone(name=name, translate=(-x, -y, z),
                 rotate=(-math.degrees(xr), -math.degrees(yr), math.degrees(zr)),
                 invert_axis="", scale=(xs, ys, zs))
    for c in part["cubes"]:
        (ox, oy, oz), (w, h, d), (gx, gy, gz) = c["origin"], c["size"], c["grow"]
        su, sv = c.get("uv_scale") or (1.0, 1.0)
        # box-UV of the ungrown box
        uv_size = (w, h, d) if any((gx, gy, gz)) else None
        faces = frozenset(c["faces"]) if c.get("faces") is not None else None
        bone.boxes.append(_Box(
            origin=(-(ox + w + gx), -(oy + h + gy), oz - gz),
            size=(w + 2 * gx, h + 2 * gy, d + 2 * gz),
            uv=(c["uv"][0], c["uv"][1]), mirror=bool(c["mirror"]),
            uv_size=uv_size, faces=faces, tex_scale=(float(su), float(sv))))
    for child_name, child in part["children"]:
        if _has_geometry(child):
            bone.children.append(_bone(child_name, child))
    return bone


def to_imported_model(layer: dict):
    """A layer dict -> entity_import.ImportedModel (kind "java"), empty parts pruned."""
    from .entity_import import ImportedModel
    root = layer["root"]
    bones = [_bone(name, part) for name, part in root["children"] if _has_geometry(part)]
    # The root's own pose (26.1+ mesh transformers: the ghast x4.5, the arrow x0.9) frames
    # the whole model, its own cubes included.
    pose = root.get("pose") or _IDENTITY_POSE
    if root["cubes"]:
        bones.insert(0, _bone("root", {**root, "pose": _IDENTITY_POSE, "children": []}))
    framed = any(abs(a - b) > 1e-6 for a, b in zip(pose, _IDENTITY_POSE))
    tw, th = layer.get("texture_size") or (64, 64)
    return ImportedModel(bones=bones, texture_size=(float(tw), float(th)), kind="java",
                         texture=None,
                         root=_bone("root", {**root, "cubes": [], "children": []})
                         if framed else None)


def get_layer(pack: ResourcePack, entity_id: str, cache_dir: Optional[str] = None,
              layer: str = "main") -> Optional[dict]:
    if entity_id.startswith(JAR_PREFIX):
        entity_id = entity_id[len(JAR_PREFIX):]
    jar = find_client_jar(pack)
    if jar is None:
        return None
    return load_layers(jar, cache_dir).get(f"{entity_id}#{layer}")


# bake_layer `pack_model` value: the top pack's default model of the layer.
DEFAULT_MODEL = "default"

# Parts a layer shows only while the mob is ridden (EquineSaddleModel's riding parts: the
# reins): a mob added on its own has no rider.
_RIDING_PARTS = {"saddle": frozenset({"left_saddle_line", "right_saddle_line"})}


def _hide_riding_parts(model, layer_key: str) -> None:
    hidden = _RIDING_PARTS.get(layer_key.rpartition("#")[2])
    if not hidden:
        return
    stack = list(model.bones)
    while stack:
        bone = stack.pop()
        if bone.name in hidden:
            bone.visible = False
        stack.extend(bone.children)


def bake_layer(layers: dict, layer_key: str, pack: ResourcePack, cache_dir: Optional[str] = None,
               pack_model=DEFAULT_MODEL, texture: Optional[str] = None,
               ground: Optional[float] = None, entity: Optional[str] = None):
    """(BakedGeometry, [RiggedBone]) of one jar layer, or None when missing.

    pack_model: DEFAULT_MODEL (the top pack's `<name>.jem`, if any), None (vanilla only) or an
    explicit (ns, rel, stem) pack model. texture: the skin, else the layer's own. ground: the
    body's geo.ground, for a layer drawn over it. entity: the mob drawing the layer (a shared
    layer such as llama#decor takes only that mob's pack model)."""
    from .entity_import import bake_rigged_model
    from .pack_models import jar_overrides
    layer = layers.get(layer_key)
    if layer is None:
        return None
    name = layer["model"]
    tex = texture or find_texture(pack, name) or f"entity/{name}/{name}"
    model = to_imported_model(layer)
    _hide_riding_parts(model, layer_key)
    overrides = None
    if pack_model is not None:
        found = None if pack_model == DEFAULT_MODEL else pack_model
        overrides = jar_overrides(pack, layer_key, layers, model, cache_dir, found, entity)
    return bake_rigged_model(model, tex, overrides=overrides, ground=ground)


def bake_jar_model(entity_id: str, pack: ResourcePack, cache_dir: Optional[str] = None):
    """(BakedGeometry, [RiggedBone]) for a `jarmodel:<id>` entity, or None when the pack has
    no supported client jar or the jar has no such model. A resource pack's OptiFine model of
    the mob replaces the parts it lists (pack_models)."""
    if entity_id.startswith(JAR_PREFIX):
        entity_id = entity_id[len(JAR_PREFIX):]
    jar = find_client_jar(pack)
    if jar is None:
        return None
    return bake_layer(load_layers(jar, cache_dir), f"{entity_id}#main", pack, cache_dir)
