# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Universal importer for entity models shipped by resource packs and mods.

Vanilla entity geometry lives in compiled Java, but packs and mods commonly ship entity models
as *data* we can read, in two widespread formats:

  * **OptiFine / MCPatcher CEM** — `assets/<ns>/optifine/cem/*.jem` (resource packs reskinning
    or reshaping entities). A `.jem` is a list of `models`, each a bone with `boxes`
    (`coordinates` + `textureOffset`) and nested `submodels`.
  * **Bedrock geometry / GeckoLib** — `assets/<ns>/**/*.geo.json` (most modded entities use
    GeckoLib, whose models are Bedrock geometry). A `bones` tree of `cubes` (`origin` + `size`
    + box `uv`).
  * **Vanilla-format entity JSON** — `assets/<ns>/models/entity/*.json` in the ordinary
    block-model format (`elements` / `parent` + `textures`). Many Forge/NeoForge mods (e.g.
    Create: crafting blueprints, minecart coupling, train hat) ship a few entities this way.
    These carry their own textures and are baked straight through the block engine.

The first two describe a bone hierarchy of boxes with a box-UV texture offset — exactly the
shape the built-in entity baker already handles — so we parse them into a shared normalized
form and bake each box through the same MiEx-faithful cube baker; the third goes through the
existing model baker. This makes any entity a loaded pack/mod provides addable without
hand-coding it.

CEM support covers what resource packs use: box-UV and per-face UV boxes, `sizeAdd` /
`sizesAdd`, part `scale`, part `texture` / `textureSize` (inherited by submodels), `.jpm`
part models (`model`), `attach`, `baseId`, `submodel(s)`, and constant `animations`
evaluated once at rest (rotation, scale, visibility; translation where a part replaces a
vanilla one; see cem_expr). Sprites (unused by the reference packs) and item/head attachment
slots are skipped. The baked result is grounded (its lowest
point sits at 0) and centered by build_object, so vertical placement is robust even when a
model's own origin is unusual.
"""

from __future__ import annotations

import json
import logging
import math
import os
import posixpath
import re
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

from .extras_pack import NAMESPACE as EXTRAS_NAMESPACE
from .mc_model import BakedFace, BakedGeometry, ResourcePack, _rotation_matrix
from .random_entities import resolve_path, texture_id

log = logging.getLogger("mcmax")


# ---------------------------------------------------------------------------
# normalized model (both formats parse into this)
# ---------------------------------------------------------------------------

@dataclass
class _Box:
    origin: tuple           # min corner (model units)
    size: tuple             # (w, h, d)
    uv: tuple               # box-UV origin (u, v) in pixels
    mirror: bool = False    # GeckoLib per-cube `mirror` (CEM mirrors at the part level instead)
    # Bedrock/GeckoLib-only cube data (geo=True routes the cube through _bake_geo_cube):
    geo: bool = False
    face_uv: Optional[dict] = None     # direction -> (u, v, u_size, v_size, uv_rotation)
    inflate: float = 0.0               # grow the box on every side (model units)
    pivot: tuple = (0.0, 0.0, 0.0)     # cube rotation center (GeckoLib space: X negated)
    rotate: tuple = (0.0, 0.0, 0.0)    # cube rotation (degrees, already in GeckoLib space)
    # Java-jar cubes (jar_models): box-UV size when the geometry is grown by a CubeDeformation,
    # and the vanilla visibleFaces labels when not all six faces are drawn.
    uv_size: Optional[tuple] = None
    faces: Optional[frozenset] = None
    # Java-jar cubes: the cube's texScale (u, v) - vanilla divides its box-UV by the texture
    # size times this (the arrow's crossed planes squeeze 5 texel rows onto 4 units).
    tex_scale: tuple = (1.0, 1.0)
    # CEM per-face UV (`uvNorth`...): display face label -> (u1, v1, u2, v2) pixels, replacing
    # the box-UV; faces without a rect are not drawn.
    face_rects: Optional[dict] = None


@dataclass
class _Bone:
    name: str = ""                       # part/id (CEM) or bone name (GeckoLib) — the rig bone
    translate: tuple = (0.0, 0.0, 0.0)   # position offset applied after rotation
    pivot: tuple = (0.0, 0.0, 0.0)       # rotation center
    rotate: tuple = (0.0, 0.0, 0.0)      # degrees, applied X then Y then Z
    # CEM per-model axis inversion (e.g. "xy"); None = unspecified (OptiFine default "xy" is
    # applied at bake time). Empty string "" = explicitly no inversion. GeckoLib has none.
    invert_axis: Optional[str] = None
    # CEM `mirrorTexture` ("u"/"v"/"uv") on a part mirrors its boxes' skin left-right, exactly
    # like vanilla's per-cube `mirror` — how symmetric limbs (arms/legs) get their opposite side.
    mirror_u: bool = False
    # Per-axis scale applied before the rotation (vanilla PartPose x/y/zScale, e.g. baby mesh
    # transformers). Always 1 for CEM and GeckoLib.
    scale: tuple = (1.0, 1.0, 1.0)
    boxes: list = field(default_factory=list)
    children: list = field(default_factory=list)
    # CEM-only: the `id` animations refer to, the part's own texture and texture size (None =
    # inherit from the parent / the model), `attach` (add to the vanilla part instead of
    # replacing it), the raw `animations`, and the rest visibility they set.
    part_id: str = ""
    texture: Optional[str] = None
    texture_size: Optional[tuple] = None
    attach: bool = False
    animations: list = field(default_factory=list)
    visible: bool = True
    show_boxes: bool = True
    # Rotation axes ("rx"/"ry"/"rz") an animation assigns. OptiFine applies the value to the
    # vanilla ModelPart itself, so it replaces the vanilla rotation of that axis.
    anim_axes: set = field(default_factory=set)
    # Positions ("tx"/"ty"/"tz") an animation assigns: the vanilla ModelPart's x / y / z
    # (its pivot in vanilla model coordinates), which replace the vanilla pose on that axis.
    anim_pos: dict = field(default_factory=dict)


@dataclass
class ImportedModel:
    bones: list             # list[_Bone]
    texture_size: tuple     # (w, h) pixels
    kind: str               # "cem" | "geo"
    texture: Optional[str]  # resolved texture id hint, or None
    # Java-jar models: the root part's own pose, applied above every part. Minecraft 26.1+
    # sizes a model there (a mesh transformer: the ghast x4.5, the villager x0.9375, the
    # arrow x0.9) instead of scaling it in the renderer. None = identity.
    root: Optional["_Bone"] = None


def _model_root_fn(model: "ImportedModel"):
    """The transform of the model's root pose (identity without one)."""
    if model.root is None:
        return lambda p: p
    return lambda p: _bone_local(model.root, p)


# ---------------------------------------------------------------------------
# CEM (.jem) parsing
# ---------------------------------------------------------------------------

def _num3(v, default=(0.0, 0.0, 0.0)) -> tuple:
    try:
        return (float(v[0]), float(v[1]), float(v[2]))
    except (TypeError, ValueError, IndexError):
        return default


@dataclass
class CemContext:
    """Where a `.jem` lives, to resolve the relative paths inside it: its namespace, its
    folder (relative to `assets/<ns>/`) and a loader for referenced `.jpm` files
    ((ns, rel) -> parsed JSON or None)."""
    ns: str = "minecraft"
    base_dir: str = "optifine/cem"
    loader: Optional[Callable[[str, str], Optional[dict]]] = None


# CEM per-face UV keys -> display face labels (uvFront/Back/Left/Right are OptiFine aliases).
_FACE_UV_KEYS = {"uvNorth": "north", "uvSouth": "south", "uvEast": "east", "uvWest": "west",
                 "uvUp": "up", "uvDown": "down", "uvFront": "north", "uvBack": "south",
                 "uvLeft": "west", "uvRight": "east"}
_TEXTURE_ROOTS = ("textures/", "optifine/", "mcpatcher/", "etf/", "emf/")


def _float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _num2(v) -> Optional[tuple]:
    try:
        return (float(v[0]), float(v[1]))
    except (TypeError, ValueError, IndexError):
        return None


def _texture_size(v) -> Optional[tuple]:
    """A `textureSize` value, or None when missing or not positive (patch models write 0)."""
    size = _num2(v)
    return size if size is not None and size[0] > 0 and size[1] > 0 else None


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() == "true"


def _cem_texture(value, ctx: CemContext) -> Optional[str]:
    """A CEM `texture` value -> texture id. Packs also write `entity/cow/cow` without the
    `textures/` folder, which is taken as a texture path."""
    if not isinstance(value, str) or not value.strip() or \
            not posixpath.basename(value.strip()).lower().removesuffix(".png"):
        return None                                  # blank, or a bare ".png" (patch models)
    ns, rel = resolve_path(value, ctx.base_dir, ".png", ctx.ns)
    if "/" in value.strip() and not rel.startswith(_TEXTURE_ROOTS):
        rel = "textures/" + rel
    return texture_id(ns, rel)


def _expand_part(model: dict, ctx: CemContext, by_id: dict) -> dict:
    """A part entry with its `baseId` model and its `.jpm` part model merged in (the entry's
    own keys win)."""
    data = dict(model)
    base = data.get("baseId")
    if isinstance(base, str) and base in by_id and by_id[base] is not model:
        data = {**by_id[base], **{k: v for k, v in data.items() if k != "baseId"}}
    ref = data.get("model")
    if isinstance(ref, str) and ref.strip() and ctx.loader is not None:
        ns, rel = resolve_path(ref, ctx.base_dir, ".jpm", ctx.ns)
        try:
            part = ctx.loader(ns, rel)
        except Exception:  # noqa: BLE001 — a broken include must not break the model
            log.exception("McMax: could not load CEM part model %s:%s", ns, rel)
            part = None
        if isinstance(part, dict):
            data = {**part, **{k: v for k, v in data.items() if k != "model"}}
        else:
            log.warning("McMax: CEM part model %s:%s not found", ns, rel)
    return data


def _cem_box(box: dict) -> Optional[_Box]:
    """A CEM box -> _Box: box-UV (`textureOffset`) or per-face UV (`uvNorth`...), grown by
    `sizeAdd` / `sizesAdd` (the box-UV keeps the ungrown size, as in vanilla)."""
    if not isinstance(box, dict):
        return None
    try:
        x, y, z, w, h, d = (float(c) for c in box.get("coordinates"))
    except (TypeError, ValueError):
        return None
    rects = {}
    for key, label in _FACE_UV_KEYS.items():
        r = box.get(key)
        if isinstance(r, list) and len(r) >= 4:
            try:
                rects[label] = tuple(float(t) for t in r[:4])
            except (TypeError, ValueError):
                continue
    off = _num2(box.get("textureOffset"))
    if not rects and off is None:
        return None
    grow = _num3(box.get("sizesAdd"), None) if isinstance(box.get("sizesAdd"), list) else None
    if grow is None:
        g = _float(box.get("sizeAdd"))
        grow = (g, g, g)
    gx, gy, gz = grow
    return _Box(origin=(x - gx, y - gy, z - gz), size=(w + 2 * gx, h + 2 * gy, d + 2 * gz),
                uv=off or (0.0, 0.0), uv_size=(w, h, d) if any(grow) else None,
                face_rects=rects or None)


def _cem_bone(model: dict, is_root: bool = True, ctx: Optional[CemContext] = None,
              by_id: Optional[dict] = None) -> _Bone:
    """One CEM model/submodel -> _Bone.

    CEM coordinate convention, verified numerically against the CEM Template Loader dataset
    (pig/allay/blaze/armadillo): a TOP-LEVEL part's `translate` is the NEGATED rotation pivot
    (the vanilla `setRotationPoint`) and its box `coordinates` are ABSOLUTE model-space, already
    Y-up. A SUBMODEL's `translate` is instead an offset inside the parent's frame and its boxes
    are RELATIVE to that offset. `invertAxis` (usually "xy") is OptiFine *export* metadata — the
    stored geometry is already in display (Blockbench) orientation, so applying it double-flips;
    we ignore it. Both cases map onto the generic bone transform (scale and rotate about the
    pivot, then +translate, under the parent): root -> pivot = -translate, no offset, absolute
    boxes; submodel -> pivot = 0, offset = +translate, relative boxes."""
    ctx = ctx or CemContext()
    data = _expand_part(model, ctx, by_id or {})
    name = str(data.get("part") or data.get("id") or "")
    tr = _num3(data.get("translate"))
    s = _float(data.get("scale"), 1.0)
    common = dict(
        name=name, rotate=_num3(data.get("rotate")), invert_axis="",
        mirror_u="u" in str(data.get("mirrorTexture") or "").lower(), scale=(s, s, s),
        part_id=str(data.get("id") or name), texture=_cem_texture(data.get("texture"), ctx),
        texture_size=_texture_size(data.get("textureSize")), attach=_truthy(data.get("attach")),
        animations=[a for a in data.get("animations") or [] if isinstance(a, dict)])
    if is_root:
        bone = _Bone(pivot=(-tr[0], -tr[1], -tr[2]), **common)
    else:
        bone = _Bone(translate=tr, **common)
    for box in data.get("boxes") or []:
        parsed = _cem_box(box)
        if parsed is not None:
            bone.boxes.append(parsed)
    subs = [m for m in data.get("submodels") or [] if isinstance(m, dict)]
    if isinstance(data.get("submodel"), dict):
        subs.append(data["submodel"])
    for sub in subs:
        bone.children.append(_cem_bone(sub, is_root=False, ctx=ctx, by_id=by_id))
    return bone


# Animation targets that live on a part; everything else (`var.x`, `varb.x`, `render.x`) is a
# variable. Translations (tx/ty/tz) are the vanilla part's position: they are kept on the part
# (anim_pos) and applied where the part replaces a vanilla one (bake_rigged_model).
_VARIABLE_HEADS = ("var", "varb", "render", "entity", "global")


def _part_value(bone: _Bone, prop: str) -> float:
    """A part's current animation value in OptiFine units (vanilla radians)."""
    if prop in ("rx", "ry"):
        return -math.radians(bone.rotate["xy".index(prop[1])])
    if prop == "rz":
        return math.radians(bone.rotate[2])
    if prop in ("sx", "sy", "sz"):
        return bone.scale["xyz".index(prop[1])]
    if prop in ("tx", "ty", "tz"):
        return bone.anim_pos.get(prop, 0.0)
    if prop == "visible":
        return 1.0 if bone.visible else 0.0
    if prop == "visible_boxes":
        return 1.0 if bone.show_boxes else 0.0
    return 0.0


def _set_part_value(bone: _Bone, prop: str, value: float) -> None:
    if prop in ("rx", "ry", "rz"):
        i = "xyz".index(prop[1])
        rot = list(bone.rotate)
        rot[i] = math.degrees(value) if i == 2 else -math.degrees(value)
        bone.rotate = tuple(rot)
    elif prop in ("sx", "sy", "sz"):
        sc = list(bone.scale)
        sc["xyz".index(prop[1])] = value
        bone.scale = tuple(sc)
    elif prop in ("tx", "ty", "tz"):
        bone.anim_pos[prop] = value
    elif prop == "visible":
        bone.visible = bool(value)
    elif prop == "visible_boxes":
        bone.show_boxes = bool(value)


def apply_rest_animations(bones: list) -> None:
    """Evaluate every part's `animations` once, in model order, with the entity at rest (all
    entity parameters 0), and apply rotations, scales and visibility to the bones in place.
    Assignments that fail to parse are skipped."""
    from .cem_expr import ExprError, evaluate

    index: dict = {}

    def collect(b: _Bone) -> None:
        for key in (b.part_id, b.name):
            if key:
                index.setdefault(key, b)
        for c in b.children:
            collect(c)

    for b in bones:
        collect(b)
    variables: dict = {}

    def target_of(head: str, owner: _Bone):
        return owner if head == "this" else index.get(head)

    def run(owner: _Bone) -> None:
        def lookup(name: str) -> float:
            head, _, prop = name.rpartition(".")
            if not head or head in _VARIABLE_HEADS:
                return variables.get(name, 0.0)
            target = target_of(head, owner)
            return _part_value(target, prop) if target is not None else 0.0

        for anim in owner.animations:
            for key, expr in anim.items():
                try:
                    value = evaluate(expr, lookup)
                except ExprError as exc:
                    log.debug("McMax: CEM animation %s skipped: %s", key, exc)
                    continue
                head, _, prop = str(key).rpartition(".")
                if not head or head in _VARIABLE_HEADS:
                    variables[str(key)] = value
                    continue
                target = target_of(head, owner)
                if target is not None:
                    _set_part_value(target, prop, value)
                    if prop in ("rx", "ry", "rz"):
                        target.anim_axes.add(prop)
        for c in owner.children:
            run(c)

    for b in bones:
        run(b)


def parse_jem(data: dict, ctx: Optional[CemContext] = None) -> ImportedModel:
    """A parsed `.jem` -> ImportedModel. ctx locates the file for relative texture and `.jpm`
    paths (defaults to `minecraft:optifine/cem/` without a loader)."""
    ctx = ctx or CemContext()
    texture_size = _texture_size(data.get("textureSize")) or (64.0, 32.0)
    models = [m for m in data.get("models") or [] if isinstance(m, dict)]
    by_id = {m["id"]: m for m in models if isinstance(m.get("id"), str)}
    bones = [_cem_bone(m, True, ctx, by_id) for m in models]
    apply_rest_animations(bones)
    return ImportedModel(bones=bones, texture_size=texture_size, kind="cem",
                         texture=_cem_texture(data.get("texture"), ctx))


# ---------------------------------------------------------------------------
# Bedrock / GeckoLib (.geo.json) parsing
# ---------------------------------------------------------------------------

def _geo_face_uv(value) -> Optional[tuple]:
    """A Bedrock per-face uv entry `{"uv": [u, v], "uv_size": [w, h], "uv_rotation": r}` ->
    (u, v, w, h, r); None for a missing/blank face."""
    if not isinstance(value, dict) or not isinstance(value.get("uv"), list):
        return None
    try:
        u, v = float(value["uv"][0]), float(value["uv"][1])
        size = value.get("uv_size") or [0, 0]
        return (u, v, float(size[0]), float(size[1]), int(value.get("uv_rotation", 0) or 0))
    except (TypeError, ValueError, IndexError):
        return None


def parse_geo(data: dict) -> ImportedModel:
    """Bedrock geometry (GeckoLib `.geo.json`, format 1.12+ and the legacy 1.8 form).

    Converted into GeckoLib's runtime space exactly like GeckoLib's BakedModelFactory (and
    Blockbench's bedrock import) do: X is negated for pivots and cube origins, and rotations
    become (-x, -y, z). The result is Minecraft's Y-up, north = -Z space shared with block
    models, so a GeckoLib model shows up in Blender the way it looks in Blockbench/the game.
    Box-UV and per-face UV cubes, cube pivots/rotations, inflate and mirror are all kept."""
    geos = data.get("minecraft:geometry")
    if not geos:  # legacy bedrock: top-level keys "geometry.name"
        geos = [v for k, v in data.items() if k.startswith("geometry.") and isinstance(v, dict)]
    if not geos:
        return ImportedModel(bones=[], texture_size=(64.0, 32.0), kind="geo", texture=None)
    geo = geos[0]
    desc = geo.get("description", {}) or {}
    tw = float(desc.get("texture_width") or geo.get("texturewidth") or 64)
    th = float(desc.get("texture_height") or geo.get("textureheight") or 32)

    # Build the bone tree from parent links.
    raw = geo.get("bones", []) or []
    nodes = {}
    for b in raw:
        name = b.get("name")
        bp = _num3(b.get("pivot"))
        br = _num3(b.get("rotation"))
        node = _Bone(name=str(name or ""), pivot=(-bp[0], bp[1], bp[2]),
                     rotate=(-br[0], -br[1], br[2]), invert_axis="")
        bone_mirror = bool(b.get("mirror"))
        bone_inflate = float(b.get("inflate", 0) or 0)
        for c in b.get("cubes", []) or []:
            origin = c.get("origin")
            size = c.get("size")
            uv = c.get("uv")
            if origin is None or size is None:
                continue
            try:
                if isinstance(uv, dict):
                    face_uv = {d: _geo_face_uv(uv.get(d)) for d in
                               ("north", "south", "east", "west", "up", "down")}
                    face_uv = {d: f for d, f in face_uv.items() if f is not None}
                    box_uv = (0.0, 0.0)
                else:
                    face_uv = None
                    box_uv = (float(uv[0]), float(uv[1])) if isinstance(uv, list) else (0.0, 0.0)
                cp = _num3(c.get("pivot"))
                cr = _num3(c.get("rotation"))
                mirror = c.get("mirror")
                node.boxes.append(_Box(
                    _num3(origin), _num3(size), box_uv,
                    mirror=bone_mirror if mirror is None else bool(mirror),
                    geo=True, face_uv=face_uv,
                    inflate=float(c.get("inflate", bone_inflate) or 0),
                    pivot=(-cp[0], cp[1], cp[2]), rotate=(-cr[0], -cr[1], cr[2])))
            except (TypeError, ValueError, IndexError):
                continue
        nodes[name] = (node, b.get("parent"))

    roots = []
    for name, (node, parent) in nodes.items():
        if parent and parent in nodes:
            nodes[parent][0].children.append(node)
        else:
            roots.append(node)
    return ImportedModel(bones=roots, texture_size=(tw, th), kind="geo", texture=None)


# ---------------------------------------------------------------------------
# baking a normalized model -> geometry
# ---------------------------------------------------------------------------

def _rotate_about(p, pivot, deg):
    if not any(deg):
        return p
    q = (p[0] - pivot[0], p[1] - pivot[1], p[2] - pivot[2])
    for axis, angle in (("x", deg[0]), ("y", deg[1]), ("z", deg[2])):
        if angle:
            q = _rotation_matrix(axis, angle)(q)
    return (q[0] + pivot[0], q[1] + pivot[1], q[2] + pivot[2])


# GeckoLib VertexSet quads: corner keys are (x, y, z) sides, 0 = min, 1 = max. Vertex order is
# GeckoLib's (counter-clockwise seen from outside); UV corners map to it 1:1.
_GEO_QUADS = {
    "west":  [(0, 1, 1), (0, 1, 0), (0, 0, 0), (0, 0, 1)],
    "east":  [(1, 1, 0), (1, 1, 1), (1, 0, 1), (1, 0, 0)],
    "north": [(0, 1, 0), (1, 1, 0), (1, 0, 0), (0, 0, 0)],
    "south": [(1, 1, 1), (0, 1, 1), (0, 0, 1), (1, 0, 1)],
    "up":    [(0, 1, 1), (1, 1, 1), (1, 1, 0), (0, 1, 0)],
    "down":  [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)],
}
_GEO_NORMALS = {"west": (-1, 0, 0), "east": (1, 0, 0), "north": (0, 0, -1),
                "south": (0, 0, 1), "up": (0, 1, 0), "down": (0, -1, 0)}


def _geo_rotate_uvs(rotation: int, u: float, v: float, u2: float, v2: float) -> list:
    """GeckoLib FaceUv.Rotation.rotateUvs: per-vertex UVs for a face rotated in 90° steps."""
    r = int(rotation) % 360
    if r == 90:
        return [(u, v2), (u, v), (u2, v), (u2, v2)]
    if r == 180:
        return [(u2, v2), (u, v2), (u, v), (u2, v)]
    if r == 270:
        return [(u2, v), (u2, v2), (u, v2), (u, v)]
    return [(u, v), (u2, v), (u2, v2), (u, v2)]


def _bake_geo_cube(box: _Box, texture_size, tex: str) -> "list[BakedFace]":
    """Bake one Bedrock/GeckoLib cube (model units) exactly like GeckoLib's BakedModelFactory:
    X-negated origin, inflate, box-UV layout or per-face UV (with uv_rotation), mirror, then
    the cube's own rotation about its pivot. Degenerate faces of flat cubes are dropped."""
    ox, oy, oz = box.origin
    w, h, d = box.size
    inf = box.inflate
    x0 = -(ox + w)
    lo = (x0 - inf, oy - inf, oz - inf)
    hi = (x0 + w + inf, oy + h + inf, oz + d + inf)
    tw, th = texture_size
    mirror = box.mirror
    box_uv = box.face_uv is None
    fw, fh, fd = float(int(w)), float(int(h)), float(int(d))   # GeckoLib floors box-UV sizes
    out = []
    for dname in ("west", "east", "north", "south", "up", "down"):
        if box_uv:
            u0, v0 = box.uv
            u, v, us, vs = {
                "west": (u0 + fd + fw, v0 + fd, fd, fh), "east": (u0, v0 + fd, fd, fh),
                "north": (u0 + fd, v0 + fd, fw, fh), "south": (u0 + fd + fw + fd, v0 + fd, fw, fh),
                "up": (u0 + fd, v0, fw, fd), "down": (u0 + fd + fw, v0 + fd, fw, -fd),
            }[dname]
            rot = 0
        else:
            fu = box.face_uv.get(dname)
            if fu is None:
                continue
            u, v, us, vs, rot = fu
        quad = dname
        if mirror and dname in ("west", "east"):
            quad = "east" if dname == "west" else "west"
        elif mirror and not box_uv and dname in ("up", "down"):
            quad = "down" if dname == "up" else "up"
        verts = [tuple((hi if s else lo)[i] for i, s in enumerate(corner))
                 for corner in _GEO_QUADS[quad]]
        if len({(round(p[0], 5), round(p[1], 5), round(p[2], 5)) for p in verts}) < 4:
            continue
        u1, v1, u2, v2 = u / tw, v / th, (u + us) / tw, (v + vs) / th
        if not mirror:
            u1, u2 = u2, u1
        uvs = _geo_rotate_uvs(rot, u1, v1, u2, v2)
        if any(box.rotate):
            verts = [_rotate_about(p, box.pivot, box.rotate) for p in verts]
        # GeckoLib quads wind counter-clockwise outward; the shared mesh pipeline flips every
        # face (made for the inward-wound block tables), so hand it the reverse order.
        verts.reverse()
        uvs.reverse()
        out.append(BakedFace(verts=verts, uvs=[(a, 1.0 - b) for a, b in uvs],
                             normal=_GEO_NORMALS[dname], texture=tex))
    return out


def _bake_box(bone: _Bone, box: _Box, texture_size, tex: str) -> list:
    """One box of a bone in model units: GeckoLib cubes through _bake_geo_cube, CEM boxes
    through the vanilla ModelPart box-UV baker."""
    if box.geo:
        return _bake_geo_cube(box, texture_size, tex)
    from .entity import _bake_vanilla_cube
    if box.tex_scale != (1.0, 1.0):
        texture_size = (texture_size[0] * box.tex_scale[0], texture_size[1] * box.tex_scale[1])
    return _bake_vanilla_cube(box.origin, box.size, box.uv, texture_size, tex, 1.0,
                              mirror=box.mirror or bone.mirror_u, uv_size=box.uv_size,
                              faces=box.faces, face_uv=box.face_rects)


def _bone_local(bone: _Bone, p):
    """A point in the bone's own frame -> its parent's frame: scale and rotate about the pivot
    (vanilla ModelPart: translate, rotate, scale), then translate."""
    s, pv = bone.scale, bone.pivot
    if s != (1.0, 1.0, 1.0):
        p = (pv[0] + (p[0] - pv[0]) * s[0], pv[1] + (p[1] - pv[1]) * s[1],
             pv[2] + (p[2] - pv[2]) * s[2])
    p = _rotate_about(p, pv, bone.rotate)
    return (p[0] + bone.translate[0], p[1] + bone.translate[1], p[2] + bone.translate[2])


def _bake_bone(bone: _Bone, parent_fn, texture_size, tex: str, geo: BakedGeometry) -> None:
    """Emit this bone's boxes (and children) into geo, in model units. A part's own texture
    and texture size carry down to its submodels."""
    if not bone.visible:
        return
    tex = bone.texture or tex
    texture_size = bone.texture_size or texture_size

    def fn(p):
        return parent_fn(_bone_local(bone, p))

    for box in bone.boxes if bone.show_boxes else ():
        # bake in model units (scale=1.0), then push every vertex through the transform chain
        faces = _bake_box(bone, box, texture_size, tex)
        for f in faces:
            f.verts = [fn(v) for v in f.verts]
        geo.faces.extend(faces)
    for child in bone.children:
        _bake_bone(child, fn, texture_size, tex, geo)


def bake_imported_model(model: ImportedModel, tex: str,
                        scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Bake a parsed model to geometry: box-UV cubes through the bone transforms, then convert
    to world space (CEM is Y-down -> flip), scale to meters, and ground (lowest point at 0)."""
    geo = BakedGeometry()
    top = _model_root_fn(model)
    for bone in model.bones:
        _bake_bone(bone, top, model.texture_size, tex, geo)
    if not geo.faces:
        return geo

    # Both CEM and GeckoLib geometry is already Y-up here (CEM boxes are stored in display
    # orientation — see _cem_bone; Bedrock is natively Y-up), so no axis flip is needed.
    for f in geo.faces:
        f.verts = [(v[0] * scale, v[1] * scale, v[2] * scale) for v in f.verts]
    # ground: shift so the lowest vertex sits at y=0
    min_y = min(v[1] for f in geo.faces for v in f.verts)
    if min_y:
        for f in geo.faces:
            f.verts = [(v[0], v[1] - min_y, v[2]) for v in f.verts]
    _face_south(geo)
    return geo


def _face_south(geo: BakedGeometry, heads: Optional[list] = None) -> Optional[list]:
    """Turn a baked entity model half a turn about the vertical axis, in place.

    Entity models face north (-Z) in their own space; the game turns them to face where the
    entity looks, south (+Z) for a yaw of 0 — the default the built-in chests, heads and frames
    use, and the one Blender's front view looks at. Returns the turned bone heads."""
    for f in geo.faces:
        f.verts = [(-v[0], v[1], -v[2]) for v in f.verts]
        if f.normal:
            f.normal = (-f.normal[0], f.normal[1], -f.normal[2])
    if heads is None:
        return None
    return [(-h[0], h[1], -h[2]) for h in heads]


# ---------------------------------------------------------------------------
# rigged bake: keep the bone hierarchy so a Blender armature can be built from it
# ---------------------------------------------------------------------------

@dataclass
class RiggedBone:
    """One armature bone recovered from a model's group hierarchy.

    `head` is the bone's pivot in the SAME space as the baked BakedFace.verts (meters, Y-up,
    grounded), so the bpy adapter can place the edit bone there and skin the mesh rigidly:
    every face tagged with this bone (BakedFace.bone == name) gets weight 1.0 in a vertex
    group of this name. `rotate` is the rest rotation the geometry was already baked with —
    informational, since the geometry is emitted in its rest pose and the bone just marks the
    pivot to pose around.
    """
    name: str
    parent: Optional[str]
    head: tuple                       # (x, y, z) meters, Y-up, grounded
    rotate: tuple = (0.0, 0.0, 0.0)   # rest rotation (deg, x/y/z)
    # A machine's joint (be_render): the bone points along `axis` (Y-up) and only turns about
    # it ("rotate") or slides along it ("move"); `info` becomes the bone's custom properties.
    axis: Optional[tuple] = None
    joint: str = ""
    info: dict = field(default_factory=dict)


def _unique_name(name: str, used: set) -> str:
    """A Blender-safe unique bone name (empty/duplicate group names get a numeric suffix)."""
    name = name or "bone"
    if name not in used:
        used.add(name)
        return name
    i = 1
    while f"{name}.{i:03d}" in used:
        i += 1
    out = f"{name}.{i:03d}"
    used.add(out)
    return out


# Name heuristics for inferring the parent of a CEM part (the .jem format stores every part
# flat, with no explicit hierarchy — vanilla builds it in Java). Parts attach to the head, the
# body, or (default) the root, so posing the body carries the limbs and posing the head carries
# ears/jaw, as the user expects.
_BODY_NAMES = ("body", "torso", "main", "chest", "body1", "core")
_HEAD_ATTACH = ("ear", "horn", "antler", "nose", "snout", "mouth", "jaw", "beak", "bill",
                "hat", "mane", "tusk", "hair", "head_rotation", "brim", "eye", "mandible",
                "crest", "frill", "cheek", "tooth", "fang", "gill", "eyebrow")
_BODY_ATTACH = ("arm", "leg", "wing", "tail", "fin", "paw", "foot", "hand", "shin", "thigh",
                "neck", "hump", "tentacle", "flipper", "saddle", "body2", "tuft", "stinger",
                "wattle", "cloak", "back", "belly", "shell", "knee", "elytra", "rein")


def _infer_parent(name: str, has_body: bool, has_head: bool) -> Optional[str]:
    """Best parent bone name for a flat CEM part, or None to attach to the root."""
    n = name.lower()
    if n in _BODY_NAMES:
        return None
    if n == "head":
        return "body" if has_body else None
    if any(k in n for k in _HEAD_ATTACH):
        return "head" if has_head else ("body" if has_body else None)
    if any(k in n for k in _BODY_ATTACH):
        return "body" if has_body else None
    return None


# Java-jar models (jar_models) already carry the vanilla part tree; only their top-level parts
# need a parent. The body is the first of these present (spiders: body0 = thorax).
_JAVA_BODY_NAMES = ("body", "torso", "main", "core", "body0", "lower_body", "upper_body",
                    "body_front")
_HEAD_TOKENS = frozenset(k for k in _HEAD_ATTACH if "_" not in k) | {"eyes", "horns", "ears"}


def _java_parent(name: str, body: Optional[str], head: Optional[str]) -> Optional[str]:
    """Parent for a top-level vanilla part: head attachments (matched by whole name tokens, so
    `left_ear` -> head but `right_hind_leg` is not an "ear") hang from the head, everything
    else — head, neck, limbs, tails, fins, chests, secondary bodies — from the body."""
    if body is not None and name == body:
        return None
    tokens = {t.rstrip("0123456789") for t in name.lower().split("_")}
    if head is not None and name != head and tokens & _HEAD_TOKENS \
            and not name.lower().startswith(("head", "neck")):
        return head
    return body if body is not None else (head if name != head else None)


def _add_root_and_hierarchy(bones: "list[RiggedBone]", geo: BakedGeometry,
                            kind: str) -> "list[RiggedBone]":
    """Prepend a single root bone and give every currently top-level bone a parent.

    Every rig gets one `root` control bone (at the feet centre) that the whole armature hangs
    under. For CEM (flat) models the top-level parts are additionally re-parented by name so the
    skeleton is hierarchical (ears -> head -> body -> root); GeckoLib models already carry their
    own parent links, so their existing roots just attach to the new root."""
    if not bones:
        return bones
    names = {b.name for b in bones}
    tops = [b for b in bones if b.parent is None]
    if kind == "java":
        if len(tops) == 1 and tops[0].name.lower() == "root":
            return bones                       # the model already hangs from one root part
        top_names = {b.name for b in tops}
        body = next((n for n in _JAVA_BODY_NAMES if n in top_names), None)
        head = "head" if "head" in top_names else None
    root_name = _unique_name("root", set(names))
    xs = [v[0] for f in geo.faces for v in f.verts]
    ys = [v[1] for f in geo.faces for v in f.verts]
    zs = [v[2] for f in geo.faces for v in f.verts]
    cx = (min(xs) + max(xs)) / 2.0 if xs else 0.0
    cz = (min(zs) + max(zs)) / 2.0 if zs else 0.0
    y0 = min(ys) if ys else 0.0
    root = RiggedBone(root_name, None, (cx, y0, cz), (0.0, 0.0, 0.0))

    has_body = any(b.name.lower() in _BODY_NAMES for b in bones)
    has_head = any(b.name.lower() == "head" for b in bones)
    for b in tops:
        if kind == "java":
            parent = _java_parent(b.name, body, head)
        else:
            parent = _infer_parent(b.name, has_body, has_head) if kind == "cem" else None
        b.parent = parent if (parent and parent in names) else root_name
    return [root] + bones


_NUMBERED = re.compile(r"^(.*?)(\d+)$")
_PX = 1.0 / 16.0                 # one model pixel in baked (meter) units
_CHAIN_MIN_ALIGN = math.cos(math.radians(50.0))


def _bone_boxes(geo: BakedGeometry) -> dict:
    """bone name -> (min corner, max corner) of the faces skinned to it."""
    out: dict = {}
    for f in geo.faces:
        if f.bone is None:
            continue
        lo, hi = out.setdefault(f.bone, ([math.inf] * 3, [-math.inf] * 3))
        for v in f.verts:
            for i in range(3):
                lo[i] = min(lo[i], v[i])
                hi[i] = max(hi[i], v[i])
    return out


def _box_gap(a, b) -> float:
    """Largest per-axis separation between two boxes (0 when they touch or overlap)."""
    return max(max(0.0, a[0][i] - b[1][i], b[0][i] - a[1][i]) for i in range(3))


def _touch_tolerance(a, b) -> float:
    size = min(max(hi - lo for lo, hi in zip(*a)), max(hi - lo for lo, hi in zip(*b)))
    return max(0.5 * _PX, 0.1 * size)


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _chain_numbered_parts(bones: "list[RiggedBone]", geo: BakedGeometry) -> None:
    """Link runs of numbered sibling parts into chains, in place.

    Models often build a neck, tail or body as N identical parts added side by side to the
    same parent (`neck0..neck4`, `tail0..tail11`, `segment0..segment6`), because the game
    animates each one from code. For a rig they belong in sequence, each hanging from the
    previous one. Nothing here is specific to a mob; a run is chained when:

      * the parts share a parent and are named `<stem><N>` with contiguous indices;
      * consecutive parts touch (their boxes are within a fraction of their size);
      * for three or more parts, every pivot step heads along the run's overall axis (first
        to last pivot, within 50°). Bodies whose pivots bob up and down (silverfish) still
        pass; rings of parts (squid tentacles, blaze rods) and scattered ones (ghast
        tentacles) have steps pointing back along that axis and stay independent.

    The chain starts at the end nearest the parent's geometry (neck0 next to the body), or at
    its bulkier end when the parent has none (silverfish head). Chains of three or more parts
    also take in other siblings whose box lies inside chain parts (the silverfish's fuzz
    layers ride their segment) or that touch the last part and lie beyond it along the chain
    (the dragon's head after neck4); a mere pair only links itself, so a two-piece beak does
    not capture the feathers around it."""
    boxes = _bone_boxes(geo)
    groups: dict = {}
    for b in bones:
        m = _NUMBERED.match(b.name)
        if m and b.name in boxes:
            groups.setdefault((b.parent, m.group(1)), []).append((int(m.group(2)), b))

    for (parent, _stem), members in groups.items():
        members.sort(key=lambda t: t[0])
        indices = [i for i, _b in members]
        if len(members) < 2 or indices != list(range(indices[0], indices[0] + len(members))):
            continue
        chain = [b for _i, b in members]
        if any(_box_gap(boxes[a.name], boxes[b.name]) > _touch_tolerance(boxes[a.name],
                                                                          boxes[b.name])
               for a, b in zip(chain, chain[1:])):
            continue
        steps = [_sub(b.head, a.head) for a, b in zip(chain, chain[1:])]
        if any(_dot(s, s) < 1e-12 for s in steps):
            continue
        axis = _sub(chain[-1].head, chain[0].head)
        if len(steps) > 1 and any(
                _dot(s, axis) < _CHAIN_MIN_ALIGN * math.sqrt(_dot(s, s) * _dot(axis, axis))
                for s in steps):
            continue

        if _chain_starts_at_end(chain, parent, boxes):
            chain.reverse()
        for prev, cur in zip(chain, chain[1:]):
            cur.parent = prev.name

        if len(chain) < 3:
            continue          # a pair (upper/lower beak, two tail pieces) only links itself
        tip = chain[-1]
        axis = _sub(tip.head, chain[0].head)
        members_set = {b.name for b in chain}
        for b in bones:
            if b.parent != parent or b.name in members_set or b.name not in boxes:
                continue
            # a sibling lying inside chain parts (silverfish fuzz) rides the part it overlaps most
            overlaps = [(_box_overlap(boxes[b.name], boxes[m.name]), m) for m in chain]
            best, member = max(overlaps, key=lambda t: t[0])
            if best > 1e-9:
                b.parent = member.name
                continue
            # a sibling continuing past the tip (the head after the neck)
            if _box_gap(boxes[b.name], boxes[tip.name]) <= _touch_tolerance(boxes[b.name],
                                                                             boxes[tip.name]) \
                    and _dot(_sub(b.head, tip.head), axis) > 0:
                b.parent = tip.name


def _box_volume(box) -> float:
    return max(0.0, box[1][0] - box[0][0]) * max(0.0, box[1][1] - box[0][1]) * \
        max(0.0, box[1][2] - box[0][2])


def _box_overlap(a, b) -> float:
    """Volume shared by two boxes (0 when they only touch)."""
    return math.prod(max(0.0, min(a[1][i], b[1][i]) - max(a[0][i], b[0][i])) for i in range(3))


def _chain_starts_at_end(chain: list, parent: Optional[str], boxes: dict) -> bool:
    """True when the chain should hang from its LAST numbered part rather than the first: the
    end nearer the parent's geometry (neck0 at the body); without parent geometry, the bulkier
    end (bodies and tails taper away from where they attach); otherwise index order."""
    first, last = boxes[chain[0].name], boxes[chain[-1].name]
    if parent in boxes:
        return _box_gap(last, boxes[parent]) < _box_gap(first, boxes[parent]) - 1e-9
    v_first, v_last = _box_volume(first), _box_volume(last)
    return v_last > 1.1 * v_first


# Name of a model's root part. The vanilla root usually has no boxes and so no bone of its own;
# a resource-pack `root` part then hangs at the model root.
ROOT_PART = "root"


@dataclass
class PartOverride:
    """A resource-pack part drawn in place of a model part — or, with `attach`, next to its
    boxes — the way OptiFine applies a `.jem` to a vanilla model."""
    bone: _Bone                 # a top-level CEM part (pivot = -translate, absolute boxes)
    texture: Optional[str]      # the pack model's texture; None = the base model's texture
    texture_size: tuple         # the pack model's texture size
    # The rest offset the part is drawn relative to, when it is not the replaced part's own: a
    # part that stands for a whole chain (OptiFine's dragon `spine`, every neck and tail
    # segment) is placed in each segment as in the first one.
    origin: Optional[tuple] = None


def bake_rigged_model(model: ImportedModel, tex: str, scale: float = 1.0 / 16.0,
                      overrides: Optional[dict] = None, ground: Optional[float] = None
                      ) -> "tuple[BakedGeometry, list[RiggedBone]]":
    """Bake a parsed model PRESERVING its bone hierarchy, for auto-rigging.

    Returns (geometry, bones). Unlike bake_imported_model (which flattens every box into one
    static mesh), each face is tagged with the bone it belongs to (BakedFace.bone) and given a
    distinct weld group, and every bone's pivot is reported in the geometry's own space. The
    bpy adapter turns this into a Blender armature: one bone per group at its head, the mesh
    skinned rigidly (weight 1.0 per bone) so posing a bone moves exactly its part.

    A single `root` bone is prepended and the parts are made hierarchical (see
    _add_root_and_hierarchy). Boxes use the exact vanilla ModelPart box-UV (_bake_vanilla_cube),
    with per-part `mirrorTexture` honored so symmetric limbs mirror correctly.

    overrides maps a part name of this model to PartOverride list (resource-pack parts). Like
    OptiFine, a pack part is drawn inside the frame of the part it replaces: its absolute CEM
    coordinates are taken relative to that part's rest pivot (the sum of the part offsets up
    the tree) and then go through the part's pose, so the vanilla rotation of a quadruped's
    body still applies. The part keeps its bone and pivot; the pack part's submodels become
    child bones. A rotation axis the pack part's animations assign replaces the vanilla
    rotation of that axis (OptiFine sets it on the vanilla ModelPart).

    ground: the height (meters) to subtract instead of the model's own lowest point — layers
    of a mob pass the body's geo.ground so they stay aligned with it.
    """
    geo = BakedGeometry()
    bones: list[RiggedBone] = []
    heads: list[tuple] = []            # model-space heads, converted alongside verts below
    used: set = set()
    counter = [0]

    overrides = overrides or {}

    def emit(src: _Bone, xf, rig_name: str, tex: str, texture_size) -> None:
        gid = counter[0]
        counter[0] += 1
        for box in src.boxes if src.show_boxes else ():
            faces = _bake_box(src, box, texture_size, tex)
            seen_sides: set = set()
            for f in faces:
                f.verts = [xf(v) for v in f.verts]
                f.bone = rig_name
                f.group = gid
                # The two sides of a flat box (mushroom planes, wing membranes) cover the same
                # four points; welded together they would form duplicate polygons, which
                # Blender treats as invalid. The repeated side gets its own weld group.
                side = frozenset((round(v[0], 5), round(v[1], 5), round(v[2], 5))
                                 for v in f.verts)
                if side in seen_sides:
                    f.group = counter[0]
                    counter[0] += 1
                seen_sides.add(side)
            geo.faces.extend(faces)

    def walk(bone: _Bone, parent_fn, parent_name: Optional[str], tex: str, texture_size,
             offset: tuple, with_overrides: bool) -> None:
        if not bone.visible:
            return
        name = _unique_name(bone.name, used)
        tex = bone.texture or tex
        texture_size = bone.texture_size or texture_size
        offset = (offset[0] + bone.translate[0], offset[1] + bone.translate[1],
                  offset[2] + bone.translate[2])

        def fn(p):
            return parent_fn(_bone_local(bone, p))

        head = fn(bone.pivot)          # the bone's rotation center in world space
        bones.append(RiggedBone(name, parent_name, head, bone.rotate))
        heads.append(head)

        replaced = overrides.get(bone.name, ()) if with_overrides else ()
        if not any(not o.bone.attach for o in replaced):
            emit(bone, fn, name, tex, texture_size)
        for o in replaced:
            part = o.bone
            if not part.visible:
                continue
            part_tex = part.texture or o.texture or tex
            part_size = part.texture_size or o.texture_size or texture_size
            frame_fn = fn
            if part.anim_axes or part.anim_pos:
                # A vanilla part's translate is its pose offset (x, y, z) as (-x, -y, z).
                posed = replace(bone, rotate=tuple(
                    0.0 if axis in part.anim_axes else bone.rotate[i]
                    for i, axis in enumerate(("rx", "ry", "rz"))), translate=tuple(
                    (part.anim_pos[axis] * (1.0 if axis == "tz" else -1.0))
                    if axis in part.anim_pos and model.kind == "java" else bone.translate[i]
                    for i, axis in enumerate(("tx", "ty", "tz"))))

                def frame_fn(p, posed=posed, parent_fn=parent_fn):
                    return parent_fn(_bone_local(posed, p))

            def part_fn(p, part=part, fn=frame_fn,
                        off=offset if o.origin is None else o.origin):
                return fn(_sub(_bone_local(part, p), off))

            emit(part, part_fn, name, part_tex, part_size)
            for child in part.children:
                walk(child, part_fn, name, part_tex, part_size, (0.0, 0.0, 0.0), False)

        for child in bone.children:
            walk(child, fn, name, tex, texture_size, offset, with_overrides)

    # A part's rest pivot in absolute CEM coordinates: vanilla jar parts sit 24 units lower.
    # The root pose (a jar model's mesh transformer) frames every part, pack parts included:
    # it is what the game's renderer scaled them by. It does not move the rest pivots.
    base_offset = (0.0, 24.0, 0.0) if model.kind == "java" else (0.0, 0.0, 0.0)
    top = _model_root_fn(model)
    for root in model.bones:
        walk(root, top, None, tex, model.texture_size, base_offset, True)
    if ROOT_PART in overrides and not any(b.name == ROOT_PART for b in model.bones):
        walk(_Bone(name=ROOT_PART), top, None, tex, model.texture_size, base_offset, True)

    if not geo.faces:
        return geo, bones

    # world conversion: scale to meters, then ground. Heads ride the same transform so every
    # bone keeps sitting at its geometry's pivot.
    for f in geo.faces:
        f.verts = [(v[0] * scale, v[1] * scale, v[2] * scale) for v in f.verts]
    heads = [(h[0] * scale, h[1] * scale, h[2] * scale) for h in heads]
    min_y = ground if ground is not None else min(v[1] for f in geo.faces for v in f.verts)
    geo.ground = min_y
    if min_y:
        for f in geo.faces:
            f.verts = [(v[0], v[1] - min_y, v[2]) for v in f.verts]
        heads = [(h[0], h[1] - min_y, h[2]) for h in heads]
    heads = _face_south(geo, heads)
    for rec, h in zip(bones, heads):
        rec.head = h
    bones = _add_root_and_hierarchy(bones, geo, model.kind)
    _chain_numbered_parts(bones, geo)
    return geo, bones


# ---------------------------------------------------------------------------
# discovery + public API
# ---------------------------------------------------------------------------

_CEM_PREFIXES = ("optifine/cem/", "mcpatcher/cem/")
IMPORT_PREFIX = "import:"


def _normalize_texture(tex: Optional[str]) -> Optional[str]:
    """A CEM `texture` path -> a texture id usable by texture_path (drop textures/ and .png)."""
    if not tex or not isinstance(tex, str):
        return None
    t = tex
    if t.startswith("textures/"):
        t = t[len("textures/"):]
    if t.endswith(".png"):
        t = t[:-4]
    return t or None


def _name_from_rel(rel: str) -> str:
    base = rel.rsplit("/", 1)[-1]
    for suf in (".geo.json", ".jem", ".json"):
        if base.endswith(suf):
            return base[: -len(suf)]
    return base


def _texture_candidates(model: ImportedModel, ns: str, name: str) -> list:
    """Best-effort texture ids to try, most specific first."""
    cands = []
    if model.texture:
        cands.append(model.texture)
        if ns != "minecraft":
            cands.append(f"{ns}:{model.texture}")
    base = name if ns == "minecraft" else f"{ns}:{name}"
    cands += [f"entity/{name}" if ns == "minecraft" else f"{ns}:entity/{name}",
              base, name]
    return cands


_TEX_SKIP_DIRS = ("gui", "particle", "mob_effect", "painting", "font", "environment", "misc",
                  "map", "colormap")
_TEX_SKIP_SUFFIXES = ("_glowmask", "_glow", "_emissive", "_e", "_n", "_s", "_normal",
                      "_specular", "_overlay", "_mer")


def _texture_index(pack: ResourcePack, ns: str) -> list:
    try:
        return [rel[len("textures/"):-4] for n, rel in pack.list_assets(".png", ("textures/",))
                if n == ns]
    except Exception:  # noqa: BLE001 — a broken source must not break texturing
        return []


def find_asset_texture(pack: ResourcePack, ns: str, name: str, index=None) -> Optional[str]:
    """Best texture id in namespace `ns` for a data-driven model called `name`.

    GeckoLib models rarely declare their texture (the Java renderer names it), but mods keep
    the file named after the model: exact basename first (entity/, block/, item/ preferred),
    then variant skins `<name>_<variant>` (book_wyrm_green), then the armor stem
    (`wizard_armor` -> `wizard`). Emissive/normal maps and gui/particle textures are skipped.
    When nothing matches, trailing name tokens are dropped and the search repeated
    (`tyros_statue` -> `tyros`, `wizard_armor_hat` -> `wizard_armor`)."""
    if index is None:
        index = _texture_index(pack, ns)
    parts = name.lower().split("_")
    for cut in range(len(parts), 0, -1):
        candidate = "_".join(parts[:cut])
        if cut < len(parts) and len(candidate) < 3:
            break
        found = _match_asset_texture(ns, candidate, index)
        if found is not None:
            return found
    return None


def _match_asset_texture(ns: str, name: str, index) -> Optional[str]:
    key = name.lower()
    stem = key[:-len("_armor")] if key.endswith("_armor") else None
    best, best_score = None, 0.0
    for tid in index:
        parts = tid.split("/")
        base = parts[-1].lower()
        top = parts[0] if len(parts) > 1 else ""
        if top in _TEX_SKIP_DIRS or base.endswith(_TEX_SKIP_SUFFIXES):
            continue
        if base == key:
            score = 100.0
        elif base.startswith(key + "_"):
            score = 70.0 - 0.1 * (len(base) - len(key))
        elif stem and (base == stem or base.startswith(stem + "_")):
            score = 60.0 - 0.1 * (len(base) - len(stem))
        else:
            continue
        score += {"entity": 3.0, "block": 2.0, "item": 1.0}.get(top, 0.0) - 0.01 * len(parts)
        if score > best_score:
            best, best_score = tid, score
    if best is None:
        return None
    return best if ns == "minecraft" else f"{ns}:{best}"


def _import_texture(pack: ResourcePack, model: ImportedModel, ns: str, name: str) -> str:
    """Texture for an imported model: its declared/conventional candidates if the file exists,
    else the best namespace texture named after the model, else the first candidate."""
    cands = _texture_candidates(model, ns, name)
    for c in cands:
        try:
            p = pack.texture_path(c)
            if p and os.path.isfile(p):
                return c
        except Exception:  # noqa: BLE001
            pass
    return find_asset_texture(pack, ns, name) or cands[0]


def _load_json(pack: ResourcePack, ns: str, rel: str) -> Optional[dict]:
    """An asset parsed as JSON (a UTF-8 byte order mark, common in `.jem` files, is fine);
    None when missing or unreadable."""
    raw = pack.open_asset(ns, rel)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        log.warning("McMax: could not parse %s:%s", ns, rel)
        return None
    return data if isinstance(data, dict) else None


def cem_context(pack: ResourcePack, ns: str, rel: str) -> CemContext:
    """CemContext for the `.jem` at `assets/<ns>/<rel>`, loading `.jpm` files from the pack."""
    return CemContext(ns=ns, base_dir=posixpath.dirname(rel),
                      loader=lambda n, r: _load_json(pack, n, r))


def _parse_asset(pack: ResourcePack, ns: str, rel: str, kind: str) -> Optional[ImportedModel]:
    data = _load_json(pack, ns, rel)
    if data is None:
        return None
    return parse_jem(data, cem_context(pack, ns, rel)) if kind == "cem" else parse_geo(data)


def _make_build(ns: str, rel: str, kind: str, name: str):
    if kind == "model":
        # vanilla-format entity model (elements/parent + own textures) — bake through the
        # block engine, which resolves parents/textures/custom loaders itself.
        model_id = f"{ns}:{rel[len('models/'):-len('.json')]}"

        def build(pack: ResourcePack, variant_key: Optional[str]):
            from .mc_model import bake_block
            try:
                return bake_block(model_id, pack), (0.0, 0.0)
            except Exception:  # noqa: BLE001 — a broken model must not crash the add
                log.exception("McMax: failed to bake imported model %s", model_id)
                return BakedGeometry(), (0.0, 0.0)
        return build

    def build(pack: ResourcePack, variant_key: Optional[str]):
        model = _parse_asset(pack, ns, rel, kind)
        if model is None or not model.bones:
            return BakedGeometry(), (0.0, 0.0)
        tex = _import_texture(pack, model, ns, name)
        return bake_imported_model(model, tex), (0.0, 0.0)
    return build


def discover_specs(pack: ResourcePack) -> list:
    """One EntitySpec per importable entity model found in the sources (CEM .jem + Bedrock/
    GeckoLib .geo.json). Ids are prefixed `import:` and routed back through bake by find_spec."""
    from .entity import EntitySpec
    specs = []
    seen = set()

    def add(ns, rel, kind):
        eid = f"{IMPORT_PREFIX}{kind}:{ns}:{rel}"
        if eid in seen:
            return
        seen.add(eid)
        name = _name_from_rel(rel)
        tag = "pack" if kind == "cem" else "extras" if ns == EXTRAS_NAMESPACE else "mod"
        specs.append(EntitySpec(
            id=eid, label=f"{name} ({tag})", category="Imported",
            build=_make_build(ns, rel, kind, name), probe=lambda p: True))

    try:
        for ns, rel in pack.list_assets(".jem", _CEM_PREFIXES):
            add(ns, rel, "cem")
        for ns, rel in pack.list_assets(".geo.json"):
            add(ns, rel, "geo")
        # vanilla-format entity models under models/entity/ (mods like Create). Skip .geo.json
        # (handled above) — those also end in .json but are Bedrock, not element models.
        for ns, rel in pack.list_assets(".json", ("models/entity/",)):
            if not rel.endswith(".geo.json"):
                add(ns, rel, "model")
    except Exception:  # noqa: BLE001 — a bad source must not break the entity list
        log.exception("McMax: entity import discovery failed")
    specs.sort(key=lambda s: s.label)
    return specs


def find_spec(entity_id: str, pack: ResourcePack):
    """Resolve an `import:` entity id back to its EntitySpec (re-discovering from the pack)."""
    for spec in discover_specs(pack):
        if spec.id == entity_id:
            return spec
    return None


def bake_rigged(entity_id: str, pack: ResourcePack):
    """(BakedGeometry, [RiggedBone]) for a bone-based import id — an OptiFine CEM `.jem` or a
    Bedrock/GeckoLib `.geo.json` — else None.

    These two formats describe a bone hierarchy, so they can be auto-rigged. Vanilla-format
    `model:` imports (Create-style entity JSON) and the built-in entities are single meshes with
    no bones, so they return None and the caller bakes them statically. Re-parses from the pack
    like find_spec (ids carry `import:<kind>:<ns>:<rel>`)."""
    if not entity_id.startswith(IMPORT_PREFIX):
        return None
    try:
        _, kind, ns, rel = entity_id.split(":", 3)
    except ValueError:
        return None
    if kind not in ("cem", "geo"):
        return None
    model = _parse_asset(pack, ns, rel, kind)
    if model is None or not model.bones:
        return None
    tex = _import_texture(pack, model, ns, _name_from_rel(rel))
    return bake_rigged_model(model, tex)


# Folders of Bedrock geometry kept as plain `.json` (TaCZ's `models/bedrock/statue.json` and
# its gun packs' `geo_models/block/`).
_BEDROCK_FOLDERS = ("models/bedrock/", "geo_models/", "geo/")


def find_geo_model(pack: ResourcePack, ns: str, name: str) -> Optional[str]:
    """`rel` of a GeckoLib/Bedrock model in namespace `ns` whose file is named `name`, or
    None: a `.geo.json` anywhere, or a `.json` in a Bedrock geometry folder."""
    try:
        for n, rel in pack.list_assets(".geo.json"):
            if n == ns and _name_from_rel(rel) == name:
                return rel
        for n, rel in pack.list_assets(".json", _BEDROCK_FOLDERS):
            if n == ns and _name_from_rel(rel) == name:
                data = _load_json(pack, ns, rel)
                if isinstance(data, dict) and "minecraft:geometry" in data:
                    return rel
    except Exception:  # noqa: BLE001
        log.exception("McMax: geo model lookup failed")
    return None


def _similar_geo_model(pack: ResourcePack, ns: str, name: str) -> Optional[str]:
    """A GeckoLib model of namespace `ns` named like `name` in other words: the same words
    in another order or run together (Ars Nouveau's `spellbow` for `spell_bow`,
    `spell_turret_timer` for `timer_spell_turret`), else the asset's name without a word of
    its own (`spell_turret` for `rotating_spell_turret`), as java_assets compares names."""
    from .java_assets import _joined, _words
    want, joined = _words(name), _joined(name)
    if not want:
        return None
    best = None
    try:
        rels = [rel for n, rel in pack.list_assets(".geo.json") if n == ns]
    except Exception:  # noqa: BLE001
        return None
    for rel in rels:
        geo_name = _name_from_rel(rel)
        have, hjoined = _words(geo_name), _joined(geo_name)
        if have == want or hjoined == joined:
            tier = 0
        elif len(have) >= 2 and have < want:
            tier = 1
        else:
            continue
        rank = (tier, -len(hjoined), rel)
        if best is None or rank < best:
            best = rank
    return best[2] if best else None


def bake_geo_asset(pack: ResourcePack, asset_id: str, scale: float = 1.0 / 16.0,
                   similar: bool = False) -> BakedGeometry:
    """Static geometry of a GeckoLib block/item model named after `asset_id` (`ns:name`).

    GeckoLib blocks and items keep an empty or `builtin/entity` model JSON and render a
    `.geo.json` of the same name from Java. The model is placed in block space the way
    GeckoLib's block/item renderers do (its origin at the bottom center of the block), with the
    texture found by name. Empty geometry when the namespace ships no such model. similar:
    also take a model named like it in other words (_similar_geo_model) — for an asset that
    draws nothing otherwise."""
    ns, path = asset_id.split(":", 1) if ":" in asset_id else ("minecraft", asset_id)
    name = path.split("[", 1)[0].rsplit("/", 1)[-1]
    rel = find_geo_model(pack, ns, name)
    if rel is None and similar and ns != "minecraft":
        rel = _similar_geo_model(pack, ns, name)
        if rel is not None:
            name = _name_from_rel(rel)
    if rel is None:
        return BakedGeometry()
    model = _parse_asset(pack, ns, rel, "geo")
    if model is None or not model.bones:
        return BakedGeometry()
    tex = _import_texture(pack, model, ns, name)
    geo = BakedGeometry()
    for bone in model.bones:
        _bake_bone(bone, lambda p: p, model.texture_size, tex, geo)
    for f in geo.faces:
        f.verts = [((v[0] + 8.0) * scale, v[1] * scale, (v[2] + 8.0) * scale) for v in f.verts]
    return geo
