# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Built-in geometry for block-entities whose model isn't (fully) in the vanilla JSON.

Some blocks are drawn by a hard-coded Java renderer, so their shape lives in code, not in
`models/block/*.json`. Baking them straight from the pack gives an empty or partial block.
This module supplies the missing geometry in the standard Minecraft block-model format
(0..16 space, Y-up) so the normal baker handles it — no animations, just the full static
shape. Two mechanisms:

  * MODEL_PATCHES — extra textures/elements appended to an existing vanilla model. The bell
    frame (`block/bell_*`) is a real model; only the golden bell body is entity-drawn, so we
    append it. Applied inside `resolve_model` (mc_model).
  * BUILTIN_BLOCKS — a whole built-in model for blocks with no usable vanilla block model at
    all (banners). `bake_builtin_block` bakes it and applies the state's rotation.

Ported from ref/MiEx (miex_patches.json bell patch and BlockStateBanner). Entity cubes use
box-UV (the classic cross unwrap) expanded here to MC per-face `uv` rectangles.
"""

from __future__ import annotations

import fnmatch
import logging
import os
from typing import Optional

from .mc_model import (
    BakedGeometry, ResolvedModel, ResourcePack, bake_model, split_id, _rotation_matrix,
)

log = logging.getLogger("mcmax")


def _texture_file(pack: ResourcePack, tex_id: str) -> bool:
    """True when the pack has a real file for the texture."""
    try:
        p = pack.texture_path(tex_id)
    except Exception:  # noqa: BLE001 - a malformed id is simply absent
        return False
    return bool(p and os.path.isfile(p))


def first_texture(pack: ResourcePack, candidates: list[str]) -> str:
    """Pick the first candidate texture id whose PNG actually exists in the pack.

    Built-in / entity textures moved between paths across Minecraft versions (the banner
    cloth base is `entity/banner/base` on modern versions, `entity/banner_base` on older
    ones). Trying candidates keeps the built-ins textured regardless of version instead of a
    single hard-coded id silently resolving to nothing. Falls back to the first candidate
    (and logs) so behaviour is defined even when none is found."""
    for cid in candidates:
        try:
            p = pack.texture_path(cid)
            if p and os.path.isfile(p):
                return cid
        except Exception:  # noqa: BLE001 — a broken source must not abort the bake
            pass
    log.warning("McMax: none of the built-in texture candidates %s found — using %r",
                candidates, candidates[0])
    return candidates[0]


# Overlay / secondary layers that are never an entity's main skin — excluded from the scan.
_ENTITY_TEX_SKIP = ("_outer_layer", "_armor", "_eyes", "_wool", "_undercoat", "_saddle",
                    "_fur", "_marking", "_powered", "_exploding", "_glint", "_shadow",
                    "_collar", "_angry", "_invulnerable", "_overlay")


def index_entity_textures(pack: ResourcePack) -> set:
    """All `entity/**` texture ids in the pack (minecraft namespace), scanned once. Passed to
    find_entity_texture to avoid rescanning per entity when resolving a whole list."""
    out = set()
    try:
        for ns, rel in pack.list_assets(".png", ("textures/entity/",)):
            if ns == "minecraft" and rel.endswith(".png"):
                out.add(rel[len("textures/"):-4])          # entity/pig/pig_temperate
    except Exception:  # noqa: BLE001
        log.exception("McMax: entity texture scan failed")
    return out


def find_entity_texture(pack: ResourcePack, name: str, extra_candidates=(),
                        index=None):
    """Best REAL entity texture id for `name`, or None if the pack has none for it.

    Vanilla entity textures are laid out inconsistently: biome variants with no plain file
    (`entity/pig/pig_temperate`), moved folders (`entity/enderdragon/dragon`), shared folders
    (`entity/skeleton/bogged`). Try the exact candidates first, then score the pack's
    `entity/**` textures by basename/folder match (skipping overlay layers, de-preferring baby
    skins, preferring the temperate biome default). Returns None when nothing matches — the
    caller uses that to drop entities the pack can't texture (e.g. bed, whose skin lives under
    block/ on modern versions)."""
    for c in [c for c in list(extra_candidates) + [f"entity/{name}/{name}", f"entity/{name}"] if c]:
        try:
            p = pack.texture_path(c)
            if p and os.path.isfile(p):
                return c
        except Exception:  # noqa: BLE001 — a broken source must not abort the bake
            pass

    ids = index if index is not None else index_entity_textures(pack)
    nk = name.replace("_", "")                             # de-underscored (armor_stand->armorstand)
    prefer = {"base", "main", name, nk}
    best, best_score = None, -1.0
    for tid in ids:
        base = tid.rsplit("/", 1)[-1]
        folder = tid.rsplit("/", 1)[0]
        leaf = folder.rsplit("/", 1)[-1]                   # the entity subfolder name
        if any(s in base for s in _ENTITY_TEX_SKIP):
            continue
        bnk, fnk = base.replace("_", ""), leaf.replace("_", "")
        if base == name:
            score = 100.0
        elif bnk == nk:                                    # magmacube==magma_cube, polarbear
            score = 95.0
        elif folder == f"entity/{name}" and (base == name or base.startswith(name + "_")):
            score = 90.0                                   # entity/pig/pig_temperate
        elif base == f"{name}_temperate":
            score = 88.0
        elif fnk == nk:                                    # folder matches -> any file (boat, conduit)
            score = 80.0
        elif bnk.startswith(nk) or nk.startswith(bnk):     # shulker_box->shulker, mooshroom_red
            score = 70.0
        elif fnk.startswith(nk) or nk.startswith(fnk):
            score = 68.0
        elif base.startswith(name + "_"):
            score = 60.0
        elif nk in bnk or name in base:
            score = 25.0
        else:
            continue
        if "_baby" in base:
            score -= 40.0
        if "temperate" in base:
            score += 5.0
        if base in prefer:                                 # prefer base/main/<name> file in a folder
            score += 8.0
        score -= len(base) * 0.01                          # tie-break: shorter/plainer name
        if score > best_score:
            best, best_score = tid, score
    return best


def resolve_entity_texture(pack: ResourcePack, name: str, extra_candidates=()) -> str:
    """find_entity_texture but always returns an id (falls back to entity/<name>/<name>)."""
    found = find_entity_texture(pack, name, extra_candidates)
    if found is not None:
        return found
    cands = [c for c in list(extra_candidates) if c]
    return cands[0] if cands else f"entity/{name}/{name}"


# ---------------------------------------------------------------------------
# box-UV: expand an entity cube into MC per-face uv rectangles
# ---------------------------------------------------------------------------

def _box_uv(f, t, uv0) -> dict:
    """Per-face `uv` rects for a cube spanning f..t with box-UV origin rect uv0=[u0,v0,u1,v1].

    Replicates MiEx `Model.addEntityCube`: the texture is a cross unwrap laid out
    [depth width depth width] across and [depth height] down, scaled to fill uv0. Returns a
    dict direction -> [x1, y1, x2, y2] (MC uv order, v measured from the texture top; some
    faces come out v-flipped, exactly as MiEx/vanilla author them)."""
    width = abs(t[0] - f[0])
    height = abs(t[1] - f[1])
    depth = abs(t[2] - f[2])
    u0, v0, u1, v1 = uv0
    uw = (u1 - u0) / (2 * depth + 2 * width) if (depth + width) else 0.0
    uh = (v1 - v0) / (depth + height) if (depth + height) else 0.0

    def rect(x, y, w, h):
        return [x, y, x + w, y + h]

    return {
        "up":    rect(depth * uw + u0, v0, width * uw, depth * uh),
        # down is authored v-flipped (bottom row of the cross, mirrored)
        "down":  [(depth + width) * uw + u0, depth * uh + v0,
                  (depth + width) * uw + u0 + width * uw, v0],
        "west":  rect(u0, depth * uh + v0, depth * uw, height * uh),
        "south": rect(depth * uw + u0, depth * uh + v0, width * uw, height * uh),
        "east":  rect((depth + width) * uw + u0, depth * uh + v0, depth * uw, height * uh),
        "north": rect((depth + width + depth) * uw + u0, depth * uh + v0,
                      width * uw, height * uh),
    }


def _entity_element(f, t, uv0, tex: str = "#tex", tintindex: int = -1) -> dict:
    """An MC element (from/to + 6 faces) for an entity cube with box-UV uv0 (tintindex >= 0
    tints its faces, as the dyed banner cloth)."""
    per = _box_uv(f, t, uv0)
    faces = {d: {"uv": per[d], "texture": tex} for d in
             ("north", "south", "east", "west", "up", "down")}
    if tintindex >= 0:
        for face in faces.values():
            face["tintindex"] = tintindex
    return {"from": list(f), "to": list(t), "faces": faces}


# ---------------------------------------------------------------------------
# MODEL_PATCHES: append geometry to an existing vanilla model
# ---------------------------------------------------------------------------

# Bell body (two cubes) appended to the bell frame models. Block-model UVs straight from
# MiEx miex_patches.json — texture entity/bell/bell_body maps 0..16 over the whole image.
_BELL_BODY = [
    {"from": [5, 6, 5], "to": [11, 13, 11], "faces": {
        "north": {"uv": [3, 6.5, 6, 3], "texture": "#bell_body"},
        "east":  {"uv": [6, 6.5, 9, 3], "texture": "#bell_body"},
        "south": {"uv": [9, 6.5, 12, 3], "texture": "#bell_body"},
        "west":  {"uv": [0, 6.5, 3, 3], "texture": "#bell_body"},
        "up":    {"uv": [3, 0, 6, 3], "texture": "#bell_body"},
        "down":  {"uv": [6, 0, 9, 3], "texture": "#bell_body"}}},
    {"from": [4, 4, 4], "to": [12, 6, 12], "faces": {
        "north": {"uv": [4, 11.5, 8, 10.5], "texture": "#bell_body"},
        "east":  {"uv": [8, 11.5, 12, 10.5], "texture": "#bell_body"},
        "south": {"uv": [12, 11.5, 16, 10.5], "texture": "#bell_body"},
        "west":  {"uv": [0, 11.5, 4, 10.5], "texture": "#bell_body"},
        "up":    {"uv": [4, 10.5, 8, 6.5], "texture": "#bell_body"},
        "down":  {"uv": [8, 10.5, 12, 6.5], "texture": "#bell_body"}}},
]

# glob over the bare model id -> (textures to add {var: [candidate ids]}, elements to append)
MODEL_PATCHES = [
    ("block/bell_*", {"bell_body": ["entity/bell/bell_body"]}, _BELL_BODY),
]


def apply_model_patches(name: str, parents: list, textures: dict, elements: list,
                        pack: Optional[ResourcePack] = None) -> list:
    """If `name` (or a parent) matches a MODEL_PATCH glob, add its textures (in place, each
    resolved to the first candidate id that exists in `pack`) and return elements with the
    patch elements appended. Returns a NEW list when patched so the source model's cached
    element list is never mutated."""
    ns, bare = split_id(name, "models")
    ids = [bare] + [split_id(p, "models")[1] for p in parents]
    out = elements
    for glob, add_tex, add_elems in MODEL_PATCHES:
        if any(fnmatch.fnmatch(i, glob) for i in ids):
            for var, candidates in add_tex.items():
                textures[var] = (first_texture(pack, candidates) if pack is not None
                                 else candidates[0])
            out = list(out) + add_elems
    return out


# ---------------------------------------------------------------------------
# BUILTIN_BLOCKS: a whole built-in model (block has no usable vanilla model)
# ---------------------------------------------------------------------------

# Banner (standing + wall), ported from MiEx BlockStateBanner. One texture,
# entity/banner_base — its layout carries the wooden crossbar/post and the plain cloth, so a
# pattern-less banner needs nothing else. Coords precomputed in block space (0..16, Y-up).
_BANNER_STANDING = [
    _entity_element((1.3333, 28.0, 7.3333), (14.6667, 29.3333, 8.6667), [0, 10.5, 11, 11.5]),
    _entity_element((7.3333, 0.0, 7.3333), (8.6667, 28.0, 8.6667), [11, 0, 13, 11]),
    _entity_element((1.3333, 2.6667, 8.6667), (14.6667, 29.3333, 9.3333), [0, 0, 10.5, 10.25],
                    tintindex=0),
]
_BANNER_WALL = [
    _entity_element((1.3333, 12.3333, 0.3333), (14.6667, 13.6667, 1.6667), [0, 10.5, 11, 11.5]),
    _entity_element((1.3333, -13.0, 1.6667), (14.6667, 13.6667, 2.3333), [0, 0, 10.5, 10.25],
                    tintindex=0),
]

_BANNER_COLORS = (
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
    "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
)

# The base banner texture (cloth + pole + crossbar) across versions: entity/banner/banner_base
# (26.x), entity/banner_base (older). entity/banner/base is only the cloth (the `base` pattern
# layer, no wood), so it is the last resort. first_texture picks the first one present. The
# cloth faces carry tintindex 0: the banner's dye colour (core.tints).
_BANNER_TEX = ["entity/banner/banner_base", "entity/banner_base", "entity/banner/base"]

# facing -> Y rotation (degrees) for wall banners; standing uses the `rotation` prop (0..15).
_WALL_FACING_Y = {"south": 0.0, "west": 90.0, "north": 180.0, "east": 270.0}


def _banner_model(wall: bool, tex: str) -> ResolvedModel:
    return ResolvedModel(
        textures={"tex": tex},
        elements=_BANNER_WALL if wall else _BANNER_STANDING,
    )


def _builtin_banner(name: str) -> Optional[bool]:
    """True/False (is_wall) for a banner block name, else None."""
    if name.startswith("minecraft:"):
        name = name[len("minecraft:"):]
    for color in _BANNER_COLORS:
        if name == f"{color}_wall_banner":
            return True
        if name == f"{color}_banner":
            return False
    return None


# Fluids are drawn by LiquidBlockRenderer, not a model: block -> (still texture, flowing
# texture, tinted by the biome water color). bubble_column is a water source to look at.
_FLUIDS = {
    "water": ("block/water_still", "block/water_flow", True),
    "bubble_column": ("block/water_still", "block/water_flow", True),
    "lava": ("block/lava_still", "block/lava_flow", False),
}


def _fluid_name(name: str) -> Optional[str]:
    if name.startswith("minecraft:"):
        name = name[len("minecraft:"):]
    return name if name in _FLUIDS else None


def _fluid_model(name: str, props: dict, textures: Optional[tuple] = None) -> ResolvedModel:
    """A fluid block as LiquidBlockRenderer draws it alone: a source (level 0) fills 8/9 of the
    block, a flowing level n (1-7) (8 - n)/9, a falling one (8+) all of it. The top shows the
    still texture, the sides the flowing one at half scale, as the game maps it. textures:
    (still, flow, tinted) of a mod fluid instead of a vanilla one."""
    still, flow, tinted = textures or _FLUIDS[name]
    try:
        level = int(props.get("level", 0))
    except (TypeError, ValueError):
        level = 0
    height = 16.0 if level >= 8 else 16.0 * (8 - level) / 9.0
    tint = {"tintindex": 0} if tinted else {}
    side_uv = [0, 0, 8, height / 2.0]
    faces = {"up": {"uv": [0, 0, 16, 16], "texture": "#still", **tint},
             "down": {"uv": [0, 0, 16, 16], "texture": "#still", **tint}}
    for d in ("north", "south", "east", "west"):
        faces[d] = {"uv": side_uv, "texture": "#flow", **tint}
    return ResolvedModel(textures={"still": still, "flow": flow},
                         elements=[{"from": [0, 0, 0], "to": [16, height, 16], "faces": faces}])


def _fluid_words(name: str) -> list:
    """Names a mod fluid's textures may go by: `molten_iron_fluid` -> molten_iron_fluid,
    molten_iron, iron."""
    leaf = name.rsplit("/", 1)[-1]
    out = [leaf]
    for affix in ("_fluid", "fluid_", "_block", "liquid_", "_liquid", "molten_"):
        for cand in list(out):
            if cand.endswith(affix) and len(cand) > len(affix):
                out.append(cand[: -len(affix)])
            elif cand.startswith(affix) and len(cand) > len(affix):
                out.append(cand[len(affix):])
    return list(dict.fromkeys(out))


def _mod_fluid_textures(name: str, particle: Optional[str], pack: ResourcePack
                        ) -> Optional[tuple]:
    """(still, flow, tinted) of a mod fluid block, or None when the block is not one.

    A mod fluid has no block model either (at most a particle texture to silence the warning);
    its textures live with the fluid type. They are found by the conventions mods use:
    Mantle's `mantle/fluid_texture/<fluid>.json` (Tinkers' Construct), `<fluid>_still` /
    `<fluid>_flow` in `block/` or `fluid/` (Create, Biomes O' Plenty), `fluid/<fluid>/still`.
    A block whose particle texture is a fluid texture (`mekanism:liquid/liquid`) is drawn with
    it when the block also has a bucket or a fluid name."""
    ns, path = split_id(name, "blockstates")
    words = _fluid_words(path)
    for word in words:
        raw = pack.open_asset(ns, f"mantle/fluid_texture/{word}.json")
        if raw:
            try:
                import json
                data = json.loads(raw.decode("utf-8"))
            except ValueError:
                data = None
            if isinstance(data, dict) and isinstance(data.get("still"), str):
                still = data["still"]
                flow = data.get("flowing") if isinstance(data.get("flowing"), str) else still
                return still, flow, False
    for word in words:
        for folder in ("block/", "fluid/", "block/fluid/", "fluids/", "block/fluids/"):
            still = f"{ns}:{folder}{word}_still"
            if _texture_file(pack, still):
                flow = f"{ns}:{folder}{word}_flow"
                if not _texture_file(pack, flow):
                    flow = f"{ns}:{folder}{word}_flowing"
                return still, flow if _texture_file(pack, flow) else still, False
            still = f"{ns}:{folder}{word}/still"
            if _texture_file(pack, still):
                flow = f"{ns}:{folder}{word}/flowing"
                if not _texture_file(pack, flow):
                    flow = f"{ns}:{folder}{word}/flow"
                return still, flow if _texture_file(pack, flow) else still, False
    if particle and _texture_file(pack, particle) and any(
            w in particle.lower() for w in ("fluid", "liquid", "still")):
        fluid_ish = (any(w in path for w in ("fluid", "liquid", "molten"))
                     or any(pack.load_model(f"{ns}:item/{w}_bucket") is not None
                            for w in words))
        if fluid_ish:
            p_ns, p_path = split_id(particle, "textures")
            flow = f"{p_ns}:{p_path}_flow"
            return particle, flow if _texture_file(pack, flow) else particle, False
    return None


def bake_mod_fluid(name: str, props: dict, particle: Optional[str], pack: ResourcePack,
                   scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """A mod's fluid block drawn like water (see _mod_fluid_textures), or None."""
    textures = _mod_fluid_textures(name, particle, pack)
    if textures is None:
        return None
    return bake_model(_fluid_model("", props, textures), scale=scale)


def has_builtin_block(name: str) -> bool:
    return _builtin_banner(name) is not None or _fluid_name(name) is not None


def _rotate_y(geo: BakedGeometry, angle: float, scale: float) -> None:
    """Rotate the whole geometry around the vertical axis through the block center, the way
    the game turns a banner (Axis.YP.rotationDegrees(-angle)): 90 turns the south-facing cloth
    west, as `rotation=4` / `facing=west` mean."""
    if not angle:
        return
    c = 8.0 * scale
    fy = _rotation_matrix("y", -angle)

    def rot(p):
        px = fy((p[0] - c, p[1], p[2] - c))
        return (px[0] + c, px[1], px[2] + c)

    for face in geo.faces:
        face.verts = [rot(v) for v in face.verts]
        n = fy(face.normal)
        face.normal = (round(n[0], 4), round(n[1], 4), round(n[2], 4))


# ---------------------------------------------------------------------------
# Java-rendered block-entities shipped by mods: signs and chests
# ---------------------------------------------------------------------------
#
# Mod signs/chests (Biomes O' Plenty, Quark, Farmer's Delight...) have a particle-only block
# model: the shape comes from the vanilla Java renderers, only the texture is the mod's. The
# boxes below are those renderers' ModelPart boxes (x, y, z, w, h, d, u, v) in Java units (Y
# down), baked with the vanilla box-UV into the X/Y-negated display space the CEM importer uses,
# then placed with the renderer's own transform.

_SIGN_TEX_SIZE = (64.0, 32.0)
_SIGN_BOARD = (-12.0, -14.0, -1.0, 24.0, 12.0, 2.0, 0.0, 0.0)
_SIGN_STICK = (-1.0, -2.0, -1.0, 2.0, 14.0, 2.0, 0.0, 14.0)
_HANGING_BOARD = (-7.0, 0.0, -1.0, 14.0, 10.0, 2.0, 0.0, 12.0)
_HANGING_PLANK = (-8.0, -6.0, -2.0, 16.0, 2.0, 4.0, 0.0, 0.0)
# (box, part offset, part yRot degrees)
_HANGING_CHAINS = (
    ((-1.5, 0.0, 0.0, 3.0, 6.0, 0.0, 0.0, 6.0), (-5.0, -6.0, 0.0), -45.0),
    ((-1.5, 0.0, 0.0, 3.0, 6.0, 0.0, 6.0, 6.0), (-5.0, -6.0, 0.0), 45.0),
    ((-1.5, 0.0, 0.0, 3.0, 6.0, 0.0, 0.0, 6.0), (5.0, -6.0, 0.0), -45.0),
    ((-1.5, 0.0, 0.0, 3.0, 6.0, 0.0, 6.0, 6.0), (5.0, -6.0, 0.0), 45.0),
)
_HANGING_VCHAINS = (-6.0, -6.0, 0.0, 12.0, 6.0, 0.0, 14.0, 6.0)
_FACING_YROT = {"south": 0.0, "west": 90.0, "north": 180.0, "east": 270.0}
_TEX_STOPWORDS = {"textures", "texture", "entity", "model", "models", "block", "blocks", "chest",
                  "chests", "normal", "variant", "variants", "sign", "signs"}


def _java_box_faces(box, tex: str, texture_size, offset=(0.0, 0.0, 0.0), yrot: float = 0.0):
    """One Java ModelPart box (+ its part pose) -> faces in display space (pixels)."""
    from .entity import _bake_vanilla_cube
    x, y, z, w, h, d, u, v = box
    faces = _bake_vanilla_cube((-x - w, -y - h, z), (w, h, d), (u, v), texture_size, tex, 1.0)
    # Pose in display space: X/Y negation turns a Java Y rotation into its opposite.
    ry = _rotation_matrix("y", -yrot) if yrot else None
    out = []
    for f in faces:
        verts = [ry(p) if ry else p for p in f.verts]
        verts = [(p[0] - offset[0], p[1] - offset[1], p[2] + offset[2]) for p in verts]
        if len({(round(p[0], 5), round(p[1], 5), round(p[2], 5)) for p in verts}) < 4:
            continue        # flat chain boxes: drop the zero-area side faces
        f.verts = verts
        out.append(f)
    return out


def _place_renderer(faces, center, yrot: float, offset, factor: float, scale: float) -> None:
    """Java sign renderer transform: world = center + Ry(yRot) * (offset + factor * Ry(180) * p)
    — Ry(180) is the renderer's scale(f, -f, -f) seen from the X/Y-negated display space."""
    ry = _rotation_matrix("y", yrot)
    for f in faces:
        new = []
        for p in f.verts:
            q = (offset[0] - factor * p[0], offset[1] + factor * p[1], offset[2] - factor * p[2])
            q = ry(q)
            new.append(((center[0] + q[0]) * scale, (center[1] + q[1]) * scale,
                        (center[2] + q[2]) * scale))
        f.verts = new


def _tokens(text: str) -> set:
    import re
    return {t for t in re.split(r"[/_\-.]", text.lower()) if t}


def _find_sign_texture(pack: ResourcePack, ns: str, name: str, hanging: bool) -> Optional[str]:
    folder = "entity/signs/hanging/" if hanging else "entity/signs/"
    want = _tokens(name) - {"sign", "wall", "hanging", "standing", "ceiling"}
    best, best_score = None, -1.0
    for n, rel in pack.list_assets(".png", (f"textures/{folder}",)):
        sub = rel[len(f"textures/{folder}"):-4]
        if n != ns or "/" in sub:
            continue
        have = _tokens(sub)
        if have == want:
            score = 100.0
        elif have and have <= want:
            score = 50.0 + len(have)
        else:
            continue
        if score > best_score:
            best, best_score = sub, score
    return f"{ns}:{folder}{best}" if best is not None else None


def _find_chest_texture(pack: ResourcePack, ns: str, name: str) -> Optional[str]:
    want = _tokens(name) - {"chest"}
    trapped = bool(want & {"trapped", "trap"})
    lootr = "lootr" in want
    want -= {"trapped", "trap", "lootr"}
    best, best_score = None, -1.0
    for n, rel in pack.list_assets(".png", ("textures/",)):
        low = rel.lower()
        if n != ns or "chest" not in low:
            continue
        path = rel[len("textures/"):-4]
        base = path.lower().rsplit("/", 1)[-1]
        if any(s in low for s in ("boat", "opened", "minecart", "christmas", "gui")) or \
                base.endswith(("left", "right", "double")):
            continue
        have = _tokens(path) - _TEX_STOPWORDS - _tokens(ns)
        if bool(have & {"trap", "trapped"}) != trapped or ("lootr" in have) != lootr:
            continue
        have -= {"trap", "trapped", "lootr"}
        overlap = len(want & have)
        if want and not overlap:
            continue
        score = overlap * 10.0 - len(have - want)
        if any("chest" in d for d in path.lower().split("/")[:-1]):
            score += 3.0      # a texture kept in a chest folder is the chest layout
        if score > best_score:
            best, best_score = path, score
    return f"{ns}:{best}" if best is not None else None


def bake_java_block_entity(name: str, props: dict, pack: ResourcePack,
                           scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """Geometry for a mod block whose shape is drawn by a vanilla-style Java renderer: signs
    (standing / wall / hanging / wall-hanging) and single chests. None when the block is not one
    of these or its texture can't be found."""
    ns, path = split_id(name, "blockstates")
    leaf = path.rsplit("/", 1)[-1]
    parts = leaf.split("_")
    if parts[-1] == "sign":
        hanging = "hanging" in parts
        wall = "wall" in parts
        tex = _find_sign_texture(pack, ns, leaf, hanging)
        if tex is None:
            return None
        if wall:
            yrot = -_FACING_YROT.get(props.get("facing", "north"), 180.0)
        else:
            try:
                yrot = -int(props.get("rotation", 0)) * 22.5
            except (TypeError, ValueError):
                yrot = 0.0
        geo = BakedGeometry()
        if not hanging:
            faces = _java_box_faces(_SIGN_BOARD, tex, _SIGN_TEX_SIZE)
            if not wall:
                faces += _java_box_faces(_SIGN_STICK, tex, _SIGN_TEX_SIZE)
            _place_renderer(faces, (8.0, 8.0, 8.0), yrot,
                            (0.0, -5.0, -7.0) if wall else (0.0, 0.0, 0.0), 2.0 / 3.0, scale)
        else:
            faces = _java_box_faces(_HANGING_BOARD, tex, _SIGN_TEX_SIZE)
            attached = str(props.get("attached", "false")).lower() == "true"
            if wall:
                faces += _java_box_faces(_HANGING_PLANK, tex, _SIGN_TEX_SIZE)
            if attached and not wall:
                faces += _java_box_faces(_HANGING_VCHAINS, tex, _SIGN_TEX_SIZE)
            else:
                for box, off, rot in _HANGING_CHAINS:
                    faces += _java_box_faces(box, tex, _SIGN_TEX_SIZE, off, rot)
            _place_renderer(faces, (8.0, 15.0, 8.0), yrot, (0.0, -5.0, 0.0), 1.0, scale)
        geo.faces.extend(faces)
        return geo
    if parts[-1] == "chest":
        tex = _find_chest_texture(pack, ns, leaf)
        if tex is None:
            return None
        from .entity import bake_chest
        half = props.get("type")
        if half in ("left", "right"):
            # each half of a double chest has its own texture; a mod without one gets singles
            ns_tex, _, rel = tex.rpartition(":")
            half_tex = f"{ns_tex + ':' if ns_tex else ''}{rel}_{half}"
            if _texture_file(pack, half_tex):
                return bake_chest(half_tex, props.get("facing", "south"), scale=scale, half=half)
        return bake_chest(tex, props.get("facing", "south"), scale=scale)
    return None


def bake_builtin_block(name: str, props: dict, pack: ResourcePack,
                       scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """Bake a built-in block (banner, fluid) with its state rotation. None if not a built-in.

    The texture id is resolved against the pack (version-tolerant) so the material always
    gets an image where one exists. Fluids (water, lava) get their LiquidBlockRenderer shape."""
    fluid = _fluid_name(name)
    if fluid is not None:
        return bake_model(_fluid_model(fluid, props), scale=scale)
    is_wall = _builtin_banner(name)
    if is_wall is None:
        return None
    model = _banner_model(is_wall, first_texture(pack, _BANNER_TEX))
    geo = bake_model(model, scale=scale)
    if is_wall:
        angle = _WALL_FACING_Y.get(props.get("facing", "south"), 0.0)
    else:
        try:
            angle = (int(props.get("rotation", 0)) / 16.0) * 360.0
        except (TypeError, ValueError):
            angle = 0.0
    _rotate_y(geo, angle, scale)
    return geo
