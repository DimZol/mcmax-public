# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Built-in geometry for (non-mob) entities — added to the scene like blocks and items.

Vanilla entities have no model JSON: a hard-coded Java renderer draws them, so their shape
lives in code. This is the entity-side counterpart of `core/builtins.py` (which does the same
for block-entities like the banner/bell). Geometry is expressed in the standard Minecraft
block-model element format (0..16 space, Y-up, box-UV entity cubes) and baked by the shared
`bake_model`, so materials / PBR / centering are identical to blocks and items.

Scope for now: only "empty" props — an item frame without an item, a painting's motive — no
dynamic content generators. The registry is built to grow: a new entity is just an
`EntitySpec` (geometry + optional variants) added to `ENTITY_REGISTRY`; a later **mob**
category slots in the same way (its own specs with a rig), which is why entities carry a
`category` and a variant list from the start.

Coordinates ported from ref/MiEx builtin entity JSON (item_frame, painting) and vanilla
model definitions.
"""

from __future__ import annotations

import logging
import json
import math
import os
from dataclasses import dataclass
from typing import Callable, Optional

from .mc_model import (
    BakedFace, BakedGeometry, ResolvedModel, ResourcePack, bake_model, resolve_texture,
    _FACE_NORMALS, _rotation_matrix,
)
from .builtins import first_texture, _box_uv

log = logging.getLogger("mcmax")


# ---------------------------------------------------------------------------
# data model
# ---------------------------------------------------------------------------

@dataclass
class EntityVariant:
    """One selectable form of an entity (a facing for a frame, a motive for a painting)."""
    key: str
    label: str
    detail: str = ""


@dataclass
class EntitySpec:
    """A non-mob entity that can be baked as static geometry.

    build(pack, variant_key) -> (ResolvedModel, (rotX, rotY)): the geometry plus an optional
    post-bake rotation in degrees. variants(pack) lists the selectable forms (first = default);
    [] means a single fixed form. probe(pack) decides whether the entity shows up in the list
    (its textures exist). pivot is the rotation center in MC 0..16 space — the block center
    (8,8,8) for most block-entities; a wall-mounted prop (frame/painting) uses y=0."""
    id: str
    label: str
    category: str
    build: Callable[[ResourcePack, Optional[str]], "tuple[ResolvedModel, tuple[float, float]]"]
    variants: Callable[[ResourcePack], "list[EntityVariant]"] = lambda pack: []
    probe: Callable[[ResourcePack], bool] = lambda pack: True
    pivot: tuple = (8.0, 8.0, 8.0)


# ---------------------------------------------------------------------------
# geometry helpers
# ---------------------------------------------------------------------------

_ALL_DIRS = ("north", "south", "east", "west", "up", "down")


def _full_cube(f, t, tex: str) -> dict:
    """An MC element (from/to) with all 6 faces on `tex` and auto (block-space) UVs.

    Auto-UV is fine for the small plank borders of a frame — their pixels line up with the
    element's own 0..16 projection, exactly like a vanilla element with no explicit uv."""
    return {"from": list(f), "to": list(t),
            "faces": {d: {"texture": tex} for d in _ALL_DIRS}}


# MiEx ModelFace vertex tables (ported from ref/MiEx ModelFace.java). Per direction, the 4
# corners are built from the RAW from/to points — not min/max — so an inverted element
# (from > to, as the vanilla chest is authored) comes out mirrored, exactly as vanilla draws
# it. Each entry indexes minMaxPoints = [from_x, from_y, from_z, to_x, to_y, to_z]:
# x uses 0/3, y uses 1/4, z uses 2/5. UV corners map in a fixed order (uv0..uv3 -> corner
# 0..3). bake_model instead normalizes from/to, which drops the mirror and misplaces the UV
# on inverted boxes — the "chest unwrap" bug — so entityUVs cubes bypass it and come here.
_MFACE = {
    "down":  [(0, 1, 2), (3, 1, 2), (3, 1, 5), (0, 1, 5)],
    "up":    [(0, 4, 5), (3, 4, 5), (3, 4, 2), (0, 4, 2)],
    "north": [(3, 1, 2), (0, 1, 2), (0, 4, 2), (3, 4, 2)],
    "south": [(0, 1, 5), (3, 1, 5), (3, 4, 5), (0, 4, 5)],
    "west":  [(0, 1, 2), (0, 1, 5), (0, 4, 5), (0, 4, 2)],
    "east":  [(3, 1, 5), (3, 1, 2), (3, 4, 2), (3, 4, 5)],
}


def _bake_entity_cube(rf, rt, entity_uvs, dirs, tex: str, scale: float) -> "list[BakedFace]":
    """Bake one entity cube exactly like MiEx addEntityCube + ModelFace.

    rf/rt are the RAW from/to (may be inverted). entity_uvs is the box-UV origin rect; _box_uv
    expands it to the per-face cross rects (verified to match MiEx). Vertices come from the
    raw points via _MFACE (so inverted boxes mirror), UVs map uv0..uv3 -> corner 0..3 with the
    16-v flip into Blender's v-up 0..1 space. Verified to reproduce bake_model on non-inverted
    cubes (shulker) and to fix the inverted ones (chest).

    This is the MiEx path, used by the block-entity built-ins (chest/shulker/…), which author
    their boxes in MiEx's own convention (INVERTED from>to, up/down and north/south swapped vs
    vanilla). CEM (.jem) and GeckoLib mob boxes are authored in the VANILLA ModelPart
    convention instead and must go through `_bake_vanilla_cube`, not here."""
    mmp = [rf[0], rf[1], rf[2], rt[0], rt[1], rt[2]]
    per = _box_uv(rf, rt, entity_uvs)
    out = []
    for d in dirs:
        a, b, c, dd = per[d]
        min_u, min_v, max_u, max_v = a, 16.0 - dd, c, 16.0 - b
        verts = [(mmp[xi] * scale, mmp[yi] * scale, mmp[zi] * scale)
                 for (xi, yi, zi) in _MFACE[d]]
        uvs = [(min_u / 16.0, min_v / 16.0), (max_u / 16.0, min_v / 16.0),
               (max_u / 16.0, max_v / 16.0), (min_u / 16.0, max_v / 16.0)]
        out.append(BakedFace(verts=verts, uvs=uvs, normal=_FACE_NORMALS[d], texture=tex))
    return out


# Vanilla ModelPart.Cube, transcribed from the 26.x bytecode. The eight corners are
# 0 (x0,y0,z0) 1 (x1,y0,z0) 2 (x1,y1,z0) 3 (x0,y1,z0) 4 (x0,y0,z1) 5 (x1,y0,z1) 6 (x1,y1,z1)
# 7 (x0,y1,z1) in vanilla model space (Y down, x0 < x1 unless mirrored). Each polygon is
# (corners, (u1, v1, u2, v2)) with U/V indices into the box-UV breakpoints
# U = [u, u+d, u+d+w, u+d+2w, u+2d+w, u+2d+2w] and V = [v, v+d, v+d+h].
_CUBE_POLYGONS = {
    "down":  ((5, 4, 0, 1), (1, 0, 2, 1)),
    "up":    ((2, 3, 7, 6), (2, 1, 3, 0)),
    "west":  ((0, 4, 7, 3), (0, 1, 1, 2)),
    "north": ((1, 0, 3, 2), (1, 1, 2, 2)),
    "east":  ((5, 1, 2, 6), (2, 1, 4, 2)),
    "south": ((4, 5, 6, 7), (4, 1, 5, 2)),
}
_CUBE_NORMALS = {"down": (0, -1, 0), "up": (0, 1, 0), "west": (-1, 0, 0), "east": (1, 0, 0),
                 "north": (0, 0, -1), "south": (0, 0, 1)}
# Blockbench / CEM per-face UV labels name the faces of the DISPLAY box, which is vanilla
# turned half a turn about Z: display east is the vanilla west polygon, display up the vanilla
# down polygon. Blockbench stores the top and bottom rects reversed on both axes relative to
# the vanilla polygon (its box-UV writes up as [u+d+w, v+d, u+d, v]), sides as they are.
_DISPLAY_FACE_POLYGON = {"north": "north", "south": "south", "east": "west", "west": "east",
                         "up": "down", "down": "up"}


def _bake_vanilla_cube(origin, size, uv_off, texture_size, tex: str, scale: float,
                       mirror: bool = False, uv_size=None, faces=None,
                       face_uv=None) -> "list[BakedFace]":
    """Bake one CEM/jar cube exactly like vanilla ModelPart.Cube.

    origin = min corner and size = (w, h, d) of the box in the display space the entity baker
    works in (vanilla mirrored in X and Y), uv_off = pixel textureOffset, texture_size = (tw, th)
    pixels. The box is taken back to vanilla space, its six polygons are built with the
    vanilla corners and UV rects (see _CUBE_POLYGONS) and turned back, so every face samples
    exactly the texels the game draws on it — display +X, the entity's right side, gets the
    first `depth` columns of the side row.

    mirror is vanilla's per-cube `mirror` (CEM `mirrorTexture`): the box's X extent is swapped
    before the corners are built, which reflects the skin left-right.

    uv_size, when given, is the (w, h, d) the box-UV layout is computed from — a vanilla cube
    grown by a CubeDeformation keeps the UV of its ungrown size. faces, when given, is the set
    of vanilla face labels ("up", "north"...) to emit (vanilla `visibleFaces`).

    face_uv, when given, replaces the box-UV with per-face rects: display face label
    ("north", "east", "up"...) -> (u1, v1, u2, v2) in pixels, as Blockbench exports CEM
    `uvNorth`...`uvDown`; faces without a rect are not drawn (OptiFine does the same)."""
    ox, oy, oz = origin
    w, h, d = size
    x0, x1 = -(ox + w), -ox
    if mirror:
        x0, x1 = x1, x0
    y0, y1 = -(oy + h), -oy
    z0, z1 = oz, oz + d
    corners = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
               (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    tw, th = texture_size
    uw, uh, ud = uv_size if uv_size is not None else size
    u, v = uv_off
    us = (u, u + ud, u + ud + uw, u + ud + 2 * uw, u + 2 * ud + uw, u + 2 * ud + 2 * uw)
    vs = (v, v + ud, v + ud + uh)
    rects = None
    if face_uv is not None:
        rects = {}
        for label, rect in face_uv.items():
            poly = _DISPLAY_FACE_POLYGON.get(label)
            if poly is None or rect is None:
                continue
            a, b, c, e = (float(t) for t in rect)
            if label in ("up", "down"):
                a, b, c, e = c, e, a, b
            if mirror:
                a, c = c, a
            rects[poly] = (a, b, c, e)
    # A flat box (zero size on one axis: mushroom planes, dragon wing membranes) has both sides
    # in the same plane. Minecraft culls back faces, Blender draws both and they z-fight, so
    # each side is pushed a hundredth of a pixel outward along its own axis.
    flat_eps = 0.01 * scale
    flat = (w == 0, h == 0, d == 0)
    out = []
    for label, (idx, (iu1, iv1, iu2, iv2)) in _CUBE_POLYGONS.items():
        if faces is not None and label not in faces:
            continue
        if rects is not None:
            if label not in rects:
                continue
            u1, v1, u2, v2 = rects[label]
        else:
            u1, v1, u2, v2 = us[iu1], vs[iv1], us[iu2], vs[iv2]
        # vanilla Polygon: corner 0 -> (u2, v1), 1 -> (u1, v1), 2 -> (u1, v2), 3 -> (u2, v2);
        # back to display space by turning (x, y, z) -> (-x, -y, z)
        pts = [corners[i] for i in idx]
        verts = [(-p[0] * scale, -p[1] * scale, p[2] * scale) for p in pts]
        uvs = [(uu / tw, 1.0 - vv / th) for uu, vv in ((u2, v1), (u1, v1), (u1, v2), (u2, v2))]
        # Skip zero-area faces — the sides of a flat box. Their corners collapse to fewer than
        # 4 points, so after the weld the quad repeats vertex indices, which hangs Blender.
        if len({(round(p[0], 5), round(p[1], 5), round(p[2], 5)) for p in verts}) < 4:
            continue
        nx, ny, nz = _CUBE_NORMALS[label]
        if mirror:
            nx = -nx
        normal = (-nx, -ny, nz)
        axis = next(i for i in range(3) if normal[i])
        if flat[axis]:
            verts = [tuple(c + normal[axis] * flat_eps if i == axis else c
                           for i, c in enumerate(p)) for p in verts]
        # Vanilla polygons wind counter-clockwise seen from outside (a mirrored cube reverses
        # its corner list to keep that); the shared mesh pipeline flips every face (made for
        # the inward-wound block tables), so it gets the reverse order.
        if mirror:
            verts.reverse()
            uvs.reverse()
        verts.reverse()
        uvs.reverse()
        out.append(BakedFace(verts=verts, uvs=uvs, normal=normal, texture=tex))
    return out


def _tex_exists(pack: ResourcePack, tex_id: str) -> bool:
    """True when the texture PNG actually exists in the source stack."""
    try:
        p = pack.texture_path(tex_id)
        return bool(p and os.path.isfile(p))
    except Exception:  # noqa: BLE001 — a broken source must never break the list
        return False


def _rotate(geo: BakedGeometry, rot_x: float, rot_y: float,
            pivot=(8.0, 0.0, 8.0), scale: float = 1.0 / 16.0) -> None:
    """Rotate the whole baked geometry by rot_x then rot_y (degrees) around `pivot`.

    Ported from MiEx's item-frame/painting transform (translate to the block center, rotate,
    translate back). rot_x reorients up/down-facing props, rot_y the horizontal facing. The
    pivot is in MC 0..16 space and scaled to match the already-scaled baked verts. Angles turn
    the way blockstate rotations do (rotateYXZ(-y, -x)): rot_y=90 turns a north face east, as
    the facing tables below expect."""
    if not rot_x and not rot_y:
        return
    cx, cy, cz = (pivot[0] * scale, pivot[1] * scale, pivot[2] * scale)
    fx = _rotation_matrix("x", -rot_x) if rot_x else None
    fy = _rotation_matrix("y", -rot_y) if rot_y else None

    def apply(p):
        p = (p[0] - cx, p[1] - cy, p[2] - cz)
        if fx:
            p = fx(p)
        if fy:
            p = fy(p)
        return (p[0] + cx, p[1] + cy, p[2] + cz)

    def rot_normal(n):
        if fx:
            n = fx(n)
        if fy:
            n = fy(n)
        return (round(n[0], 4), round(n[1], 4), round(n[2], 4))

    for face in geo.faces:
        face.verts = [apply(v) for v in face.verts]
        face.normal = rot_normal(face.normal)


# ---------------------------------------------------------------------------
# item frame (empty) + glow item frame
# ---------------------------------------------------------------------------

# Ported from ref/MiEx item_frame.json (the visible, non-map branch): a thin front plate plus
# four plank border bars. The item generator is deliberately omitted — an empty frame.
def _item_frame_elements(front: str, back: str) -> list:
    plate = {"from": [3, 3, 0], "to": [13, 13, 0.5],
             "faces": {"south": {"uv": [3, 3, 13, 13], "texture": front},
                       "north": {"uv": [3, 3, 13, 13], "texture": front}}}
    bars = [
        _full_cube([2, 2, 0], [3, 14, 1], back),
        _full_cube([13, 2, 0], [14, 14, 1], back),
        _full_cube([3, 13, 0], [13, 14, 1], back),
        _full_cube([3, 2, 0], [13, 3, 1], back),
    ]
    return [plate] + bars


# facing -> (rotX, rotY) degrees, from MiEx item_frame.json. Default south = no rotation.
_FRAME_FACING = {
    "south": (0.0, 0.0), "north": (0.0, 180.0), "west": (0.0, 90.0), "east": (0.0, 270.0),
    "down": (-90.0, 0.0), "up": (90.0, 0.0),
}
_FRAME_ORDER = ("south", "north", "east", "west", "up", "down")


def _frame_variants(pack: ResourcePack) -> list:
    return [EntityVariant(d, d.capitalize(), f"Frame facing {d}") for d in _FRAME_ORDER]


def _build_item_frame(glow: bool):
    front_id = "block/glow_item_frame" if glow else "block/item_frame"

    def build(pack: ResourcePack, variant_key: Optional[str]):
        front = first_texture(pack, [front_id, "block/item_frame"])
        back = first_texture(pack, ["block/birch_planks"])
        model = ResolvedModel(
            textures={"front": front, "back": back},
            elements=_item_frame_elements("#front", "#back"),
        )
        return model, _FRAME_FACING.get(variant_key or "south", (0.0, 0.0))

    return build


# ---------------------------------------------------------------------------
# painting (motive plane)
# ---------------------------------------------------------------------------

# Vanilla painting motives -> size in blocks (w, h), as data/minecraft/painting_variant gives
# them (26.1). Unknown motives default 1x1.
_PAINTINGS = {
    "alban": (1, 1), "aztec": (1, 1), "aztec2": (1, 1), "bomb": (1, 1), "kebab": (1, 1),
    "meditative": (1, 1), "plant": (1, 1), "wasteland": (1, 1),
    "graham": (1, 2), "prairie_ride": (1, 2), "wanderer": (1, 2),
    "courbet": (2, 1), "creebet": (2, 1), "pool": (2, 1), "sea": (2, 1), "sunset": (2, 1),
    "baroque": (2, 2), "bust": (2, 2), "earth": (2, 2), "fire": (2, 2), "humble": (2, 2),
    "match": (2, 2), "skull_and_roses": (2, 2), "stage": (2, 2), "void": (2, 2),
    "water": (2, 2), "wind": (2, 2), "wither": (2, 2),
    "bouquet": (3, 3), "cavebird": (3, 3), "cotan": (3, 3), "dennis": (3, 3),
    "endboss": (3, 3), "fern": (3, 3), "owlemons": (3, 3), "sunflowers": (3, 3),
    "tides": (3, 3),
    "backyard": (3, 4), "pond": (3, 4),
    "changing": (4, 2), "fighters": (4, 2), "finding": (4, 2), "lowmist": (4, 2),
    "passage": (4, 2),
    "donkey_kong": (4, 3), "skeleton": (4, 3),
    "burning_skull": (4, 4), "orb": (4, 4), "pigscene": (4, 4), "pointer": (4, 4),
    "unpacked": (4, 4),
}


def _painting_variants(pack: ResourcePack) -> list:
    """One entry per motive whose texture is present, sorted by size then name."""
    out = []
    for motive in sorted(_PAINTINGS, key=lambda m: (_PAINTINGS[m], m)):
        if _tex_exists(pack, f"painting/{motive}"):
            w, h = _PAINTINGS[motive]
            out.append(EntityVariant(motive, motive.replace("_", " ").title(),
                                     f"{w}x{h} painting"))
    return out


def _build_painting(pack: ResourcePack, variant_key: Optional[str]):
    """A painting as PaintingRenderer draws it: a board one pixel thick, one cell per block,
    the motive on the front (south) and `painting/back` on the back — a whole back sprite per
    block — and on the edges, where the top/bottom take its first pixel row and the sides its
    first pixel column. A closed box, so it reads as a board from every angle."""
    motive = variant_key if variant_key in _PAINTINGS else None
    if motive is None:  # first available, else a 1x1 default
        avail = _painting_variants(pack)
        motive = avail[0].key if avail else "kebab"
    w, h = _PAINTINGS.get(motive, (1, 1))
    tw, th = 16.0 * w, 16.0 * h
    front = first_texture(pack, [f"painting/{motive}"])
    back = first_texture(pack, ["painting/back"])
    # Front and back cells are baked apart: the motive's uvs live in its own (tw, th) pixel
    # space, the back's in the 16x16 of one block. Same part, so the cells weld into one board.
    fronts, backs = [], []
    for i in range(w):
        for j in range(h):
            x, y = 16.0 * i, 16.0 * j
            box = {"from": [x, y, 0], "to": [x + 16, y + 16, 1]}
            fronts.append({**box, "faces": {
                "south": {"uv": [x, th - y - 16, x + 16, th - y], "texture": "#front"}}})
            faces = {"north": {"uv": [0, 0, 16, 16], "texture": "#back"}}
            if j == h - 1:
                faces["up"] = {"uv": [0, 0, 16, 1], "texture": "#back"}
            if j == 0:
                faces["down"] = {"uv": [0, 0, 16, 1], "texture": "#back"}
            if i == 0:
                faces["west"] = {"uv": [0, 0, 1, 16], "texture": "#back"}
            if i == w - 1:
                faces["east"] = {"uv": [0, 0, 1, 16], "texture": "#back"}
            backs.append({**box, "faces": faces})
    geo = bake_model(ResolvedModel(textures={"front": front}, elements=fronts,
                                   texture_size=(tw, th)))
    geo.faces.extend(bake_model(ResolvedModel(textures={"back": back}, elements=backs)).faces)
    return geo, (0.0, 0.0)


# ---------------------------------------------------------------------------
# shared: dye colors (bed / shulker / ...)
# ---------------------------------------------------------------------------

_DYE_COLORS = (
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
    "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
)


# ---------------------------------------------------------------------------
# chest (single) + trapped / ender
# ---------------------------------------------------------------------------

# Chest elements ported from MiEx chest.json: base box, lid box, lock knob of a single chest
# and of each half of a double chest (`type` left / right, each half on its own block with
# its own `<texture>_left` / `_right` texture). entityUVs map straight onto the box-UV helper.
_CHEST_ELEMENTS = [
    {"from": [15, 10, 1], "to": [1, 0, 15], "entityUVs": [0, 4.75, 14, 10.75]},
    {"from": [15, 14, 1], "to": [1, 9, 15], "entityUVs": [0, 0, 14, 4.75]},
    {"from": [9, 11, 0], "to": [7, 7, 1], "entityUVs": [0, 0, 1.5, 1.25]},
]
_DOUBLE_CHEST_ELEMENTS = {
    "left": [
        {"from": [16, 10, 1], "to": [1, 0, 15], "entityUVs": [0, 4.75, 14.5, 10.75]},
        {"from": [16, 14, 1], "to": [1, 9, 15], "entityUVs": [0, 0, 14.5, 4.75]},
        {"from": [16, 11, 0], "to": [15, 7, 1], "entityUVs": [0, 0, 1.0, 1.25]},
    ],
    "right": [
        {"from": [15, 10, 1], "to": [0, 0, 15], "entityUVs": [0, 4.75, 14.5, 10.75]},
        {"from": [15, 14, 1], "to": [0, 9, 15], "entityUVs": [0, 0, 14.5, 4.75]},
        {"from": [1, 11, 0], "to": [0, 7, 1], "entityUVs": [0, 0, 1, 1.25]},
    ],
}

# facing -> rotY (degrees), from MiEx chest.json. Default south so the lock faces the viewer.
_CHEST_FACING = {"north": 0.0, "east": 90.0, "south": 180.0, "west": 270.0}
_CHEST_ORDER = ("south", "north", "east", "west")

# id -> entity/chest/<basename>. Copper chests (+ their weathering stages) reuse the same
# single-chest geometry, only the texture differs; waxed_* share the unwaxed textures.
_CHESTS = {
    "chest": "normal", "trapped_chest": "trapped", "ender_chest": "ender",
    "copper_chest": "copper", "exposed_copper_chest": "copper_exposed",
    "weathered_copper_chest": "copper_weathered", "oxidized_copper_chest": "copper_oxidized",
}


def bake_chest(tex: str, facing: str = "south", scale: float = 1.0 / 16.0,
               half: Optional[str] = None) -> BakedGeometry:
    """A chest (base, lid, lock) with any chest-layout texture id, turned to `facing`: a single
    chest, or with half "left" / "right" one half of a double chest (whose texture is the
    `_left` / `_right` one). Used for every chest block, vanilla and mod alike: they are
    drawn by a Java renderer and ship only the texture."""
    geo = BakedGeometry()
    for e in _DOUBLE_CHEST_ELEMENTS.get(half or "", _CHEST_ELEMENTS):
        geo.faces.extend(_bake_entity_cube(e["from"], e["to"], e["entityUVs"], _ALL_DIRS, tex,
                                           scale))
    _rotate(geo, 0.0, _CHEST_FACING.get(facing, 180.0), pivot=(8.0, 8.0, 8.0), scale=scale)
    return geo


def _facing_variants(order) -> Callable:
    return lambda pack: [EntityVariant(d, d.capitalize(), f"Facing {d}") for d in order]


def _build_chest(basename: str):
    """basename: entity/chest/<normal|trapped|ender>."""
    def build(pack: ResourcePack, variant_key: Optional[str]):
        tex = first_texture(pack, [f"entity/chest/{basename}"])
        model = ResolvedModel(
            textures={"texture": tex},
            elements=[{**e, "texture": "#texture"} for e in _CHEST_ELEMENTS],
        )
        return model, (0.0, _CHEST_FACING.get(variant_key or "south", 180.0))
    return build


# ---------------------------------------------------------------------------
# shulker box (base + lid), 16 colors + uncolored
# ---------------------------------------------------------------------------

# Ported from ref/MiEx shulker_box.json: base box (no top face — the lid covers it) + lid box.
_SHULKER_ELEMENTS = [
    {"from": [0, 0, 0], "to": [16, 8, 16], "entityUVs": [0, 7, 16, 13],
     "faces": {"down": {}, "east": {}, "north": {}, "south": {}, "west": {}}},
    {"from": [0.01, 4, 0.01], "to": [15.99, 16, 15.99], "entityUVs": [0, 0, 16, 7]},
]


def _shulker_variants(pack: ResourcePack) -> list:
    out = [EntityVariant("__default__", "Default", "Uncolored (purple) shulker")]
    for c in _DYE_COLORS:
        if _tex_exists(pack, f"entity/shulker/shulker_{c}"):
            out.append(EntityVariant(c, c.replace("_", " ").title(), f"{c} shulker box"))
    return out


def _build_shulker(pack: ResourcePack, variant_key: Optional[str]):
    if variant_key and variant_key in _DYE_COLORS:
        tex = first_texture(pack, [f"entity/shulker/shulker_{variant_key}",
                                   "entity/shulker/shulker"])
    else:
        tex = first_texture(pack, ["entity/shulker/shulker"])
    model = ResolvedModel(
        textures={"texture": tex},
        elements=[{**e, "texture": "#texture"} for e in _SHULKER_ELEMENTS],
    )
    return model, (0.0, 0.0)   # default facing up — no rotation


# ---------------------------------------------------------------------------
# skull / head (floor form), 5 mob/player types
# ---------------------------------------------------------------------------

# Ported from ref/MiEx skull.json. Two texture layouts: skeleton/creeper use a "tall" 8x8
# head region (entityUVs [0,0,8,8]); player/zombie a "square" skin where the head is the top
# 8x4 strip (entityUVs [0,0,8,4]) and the player also gets a slightly larger hat overlay
# ([8,0,16,4]). type -> (label, texture candidates, square_texture, has_hat).
_SKULL_TYPES = {
    "skeleton": ("Skeleton", ["entity/skeleton/skeleton"], False, False),
    "wither_skeleton": ("Wither Skeleton", ["entity/skeleton/wither_skeleton"], False, False),
    "zombie": ("Zombie", ["entity/zombie/zombie"], True, False),
    "creeper": ("Creeper", ["entity/creeper/creeper"], False, False),
    "player": ("Player", ["entity/player/player", "entity/player/wide/steve",
                          "entity/player/slim/steve"], True, True),
}
_SKULL_ORDER = ("skeleton", "wither_skeleton", "zombie", "creeper", "player")


def _skull_elements(square: bool, hat: bool) -> list:
    uv = [0, 0, 8, 4] if square else [0, 0, 8, 8]
    els = [{"from": [4, 0, 4], "to": [12, 8, 12], "entityUVs": uv, "texture": "#texture"}]
    if hat:
        els.append({"from": [3.75, -0.25, 3.75], "to": [12.25, 8.25, 12.25],
                    "entityUVs": [8, 0, 16, 4], "texture": "#texture"})
    return els


def _skull_variants(pack: ResourcePack) -> list:
    out = []
    for t in _SKULL_ORDER:
        label, cands, _, _ = _SKULL_TYPES[t]
        if any(_tex_exists(pack, c) for c in cands):
            out.append(EntityVariant(t, label, f"{label} head"))
    return out


def _build_skull(pack: ResourcePack, variant_key: Optional[str]):
    t = variant_key if variant_key in _SKULL_TYPES else None
    if t is None:
        avail = _skull_variants(pack)
        t = avail[0].key if avail else "skeleton"
    _label, cands, square, hat = _SKULL_TYPES[t]
    tex = first_texture(pack, cands)
    model = ResolvedModel(textures={"texture": tex},
                          elements=_skull_elements(square, hat))
    return model, (0.0, 0.0)


# ---------------------------------------------------------------------------
# armor stand (not a mob) — full rig, default pose
# ---------------------------------------------------------------------------

# Ported verbatim from ref/MiEx armor_stand.json (visible + showArms + showBaseplate branch):
# baseplate, body, two shoulder rods, hip bar, neck, head, two arms, two legs. Explicit
# per-face UVs in 0..16 = the full entity/armorstand texture; goes through bake_model. Default
# pose only (MiEx's Pose/Small/Invisible variables are dropped — a plain standing armor stand).
_ARMOR_STAND = [
    {"from": [2, 0, 2], "to": [14, 1, 14], "faces": {
        "north": {"uv": [3, 11, 6, 11.25], "texture": "#tex"},
        "east": {"uv": [0, 11, 3, 11.25], "texture": "#tex"},
        "south": {"uv": [9, 11, 12, 11.25], "texture": "#tex"},
        "west": {"uv": [6, 11, 9, 11.25], "texture": "#tex"},
        "up": {"uv": [6, 11, 3, 8], "texture": "#tex"},
        "down": {"uv": [9, 8, 6, 11], "texture": "#tex"},
    }},
    {"from": [2, 21, 6.5], "to": [14, 24, 9.5], "faces": {
        "north": {"uv": [0.75, 7.25, 3.75, 8], "texture": "#tex"},
        "east": {"uv": [0, 7.25, 0.75, 8], "texture": "#tex"},
        "south": {"uv": [4.5, 7.25, 7.5, 8], "texture": "#tex"},
        "west": {"uv": [3.75, 7.25, 4.5, 8], "texture": "#tex"},
        "up": {"uv": [3.75, 7.25, 0.75, 6.5], "texture": "#tex"},
        "down": {"uv": [6.75, 6.5, 3.75, 7.25], "texture": "#tex"},
    }},
    {"from": [9, 14, 7], "to": [11, 21, 9], "faces": {
        "north": {"uv": [4.5, 0.5, 5, 2.25], "texture": "#tex"},
        "east": {"uv": [4, 0.5, 4.5, 2.25], "texture": "#tex"},
        "south": {"uv": [5.5, 0.5, 6, 2.25], "texture": "#tex"},
        "west": {"uv": [5, 0.5, 5.5, 2.25], "texture": "#tex"},
        "up": {"uv": [5, 0.5, 4.5, 0], "texture": "#tex"},
        "down": {"uv": [5.5, 0, 5, 0.5], "texture": "#tex"},
    }},
    {"from": [5, 14, 7], "to": [7, 21, 9], "faces": {
        "north": {"uv": [12.5, 4.5, 13, 6.25], "texture": "#tex"},
        "east": {"uv": [12, 4.5, 12.5, 6.25], "texture": "#tex"},
        "south": {"uv": [13.5, 4.5, 14, 6.25], "texture": "#tex"},
        "west": {"uv": [13, 4.5, 13.5, 6.25], "texture": "#tex"},
        "up": {"uv": [13, 4.5, 12.5, 4], "texture": "#tex"},
        "down": {"uv": [13.5, 4, 13, 4.5], "texture": "#tex"},
    }},
    {"from": [4, 12, 7], "to": [12, 14, 9], "faces": {
        "north": {"uv": [0.5, 12.5, 2.5, 13], "texture": "#tex"},
        "east": {"uv": [0, 12.5, 0.5, 13], "texture": "#tex"},
        "south": {"uv": [3, 12.5, 5, 13], "texture": "#tex"},
        "west": {"uv": [2.5, 12.5, 3, 13], "texture": "#tex"},
        "up": {"uv": [2.5, 12.5, 0.5, 12], "texture": "#tex"},
        "down": {"uv": [4.5, 12, 2.5, 12.5], "texture": "#tex"},
    }},
    {"from": [7, 24, 7], "to": [9, 31, 9], "faces": {
        "north": {"uv": [0.5, 0.5, 1, 2.25], "texture": "#tex"},
        "east": {"uv": [0, 0.5, 0.5, 2.25], "texture": "#tex"},
        "south": {"uv": [1.5, 0.5, 2, 2.25], "texture": "#tex"},
        "west": {"uv": [1, 0.5, 1.5, 2.25], "texture": "#tex"},
        "up": {"uv": [1, 0.5, 0.5, 0], "texture": "#tex"},
        "down": {"uv": [1.5, 0, 1, 0.5], "texture": "#tex"},
    }},
    {"from": [4, 24, 4], "to": [12, 32, 12], "faces": {
        "north": {"uv": [10, 2, 12, 4], "texture": "#tex"},
        "east": {"uv": [8, 2, 10, 4], "texture": "#tex"},
        "south": {"uv": [14, 2, 16, 4], "texture": "#tex"},
        "west": {"uv": [12, 2, 14, 4], "texture": "#tex"},
        "up": {"uv": [12, 2, 10, 0], "texture": "#tex"},
        "down": {"uv": [14, 0, 12, 2], "texture": "#tex"},
    }},
    {"from": [1, 12, 7], "to": [3, 24, 9], "faces": {
        "north": {"uv": [9, 4.5, 8.5, 7.5], "texture": "#tex"},
        "east": {"uv": [9.5, 4.5, 9, 7.5], "texture": "#tex"},
        "south": {"uv": [10, 4.5, 9.5, 7.5], "texture": "#tex"},
        "west": {"uv": [8.5, 4.5, 8, 7.5], "texture": "#tex"},
        "up": {"uv": [8.5, 4.5, 9, 4], "texture": "#tex"},
        "down": {"uv": [9, 4, 9.5, 4.5], "texture": "#tex"},
    }},
    {"from": [5.1, 1, 7], "to": [7.1, 12, 9], "faces": {
        "north": {"uv": [11, 4.5, 10.5, 7.25], "texture": "#tex"},
        "east": {"uv": [11.5, 4.5, 11, 7.25], "texture": "#tex"},
        "south": {"uv": [12, 4.5, 11.5, 7.25], "texture": "#tex"},
        "west": {"uv": [10.5, 4.5, 10, 7.25], "texture": "#tex"},
        "up": {"uv": [10.5, 4.5, 11, 4], "texture": "#tex"},
        "down": {"uv": [11, 4, 11.5, 4.5], "texture": "#tex"},
    }},
    {"from": [13, 12, 7], "to": [15, 24, 9], "faces": {
        "north": {"uv": [6.5, 0.5, 7, 3.5], "texture": "#tex"},
        "east": {"uv": [6, 0.5, 6.5, 3.5], "texture": "#tex"},
        "south": {"uv": [7.5, 0.5, 8, 3.5], "texture": "#tex"},
        "west": {"uv": [7, 0.5, 7.5, 3.5], "texture": "#tex"},
        "up": {"uv": [7, 0.5, 6.5, 0], "texture": "#tex"},
        "down": {"uv": [7.5, 0, 7, 0.5], "texture": "#tex"},
    }},
    {"from": [8.9, 1, 7], "to": [10.9, 12, 9], "faces": {
        "north": {"uv": [2.5, 0.5, 3, 3.25], "texture": "#tex"},
        "east": {"uv": [2, 0.5, 2.5, 3.25], "texture": "#tex"},
        "south": {"uv": [3.5, 0.5, 4, 3.25], "texture": "#tex"},
        "west": {"uv": [3, 0.5, 3.5, 3.25], "texture": "#tex"},
        "up": {"uv": [3, 0.5, 2.5, 0], "texture": "#tex"},
        "down": {"uv": [3.5, 0, 3, 0.5], "texture": "#tex"},
    }},
]


def _build_armor_stand(pack: ResourcePack, variant_key: Optional[str]):
    tex = first_texture(pack, ["entity/armorstand/armorstand", "entity/armor_stand"])
    return ResolvedModel(textures={"tex": tex}, elements=_ARMOR_STAND), (0.0, 0.0)


# ---------------------------------------------------------------------------
# conduit (closed shell) + lead knot
# ---------------------------------------------------------------------------

# Single-cube entities reconstructed from the vanilla ModelPart dimensions (no data-driven
# model exists — geometry is compiled Java). entityUVs = the box-UV cross sized so it fills
# the same fraction of the texture as the cross pixels (cross W/H over texture W/H * 16),
# verified to fit the real texture. conduit: the always-visible closed shell (6^3, texOffs 0,0,
# texture entity/conduit/base 32x16). lead_knot: the fence leash knot (6x8x3, entity/lead_knot).
def _build_conduit(pack: ResourcePack, variant_key: Optional[str]):
    tex = first_texture(pack, ["entity/conduit/base"])
    el = {"from": [5, 5, 5], "to": [11, 11, 11], "entityUVs": [0, 0, 12, 12],
          "texture": "#texture"}
    return ResolvedModel(textures={"texture": tex}, elements=[el]), (0.0, 0.0)


def _build_lead_knot(pack: ResourcePack, variant_key: Optional[str]):
    tex = first_texture(pack, ["entity/lead_knot/lead_knot", "entity/lead_knot"])
    el = {"from": [5, 5, 6.5], "to": [11, 13, 9.5], "entityUVs": [0, 0, 9, 5.5],
          "texture": "#texture"}
    return ResolvedModel(textures={"texture": tex}, elements=[el]), (0.0, 0.0)


# ---------------------------------------------------------------------------
# decorated pot — free-form quad mesh (not axis-aligned boxes)
# ---------------------------------------------------------------------------

def _quad_normal(vs) -> tuple:
    ax, ay, az = (vs[1][i] - vs[0][i] for i in range(3))
    bx, by, bz = (vs[2][i] - vs[0][i] for i in range(3))
    nx, ny, nz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
    length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    return (round(nx / length, 4), round(ny / length, 4), round(nz / length, 4))


def _pot_part(pose, cubes, children=()):
    return {"pose": list(pose) + [1.0, 1.0, 1.0], "cubes": cubes, "children": list(children)}


def _pot_cube(origin, size, uv, grow=0.0, faces=None):
    return {"origin": list(origin), "size": list(size), "grow": [grow] * 3, "mirror": False,
            "uv": list(uv), "uv_scale": [1.0, 1.0], "faces": faces}


_PI = math.pi
_POT_PLANE = [_pot_cube((0, 0, 0), (14, 0, 14), (-14, 13))]
_POT_SIDE = [_pot_cube((0, 0, 0), (14, 16, 0), (1, 0), faces=["north"])]

# The decorated pot's two model layers as the game's DecoratedPotRenderer defines them
# (createBaseLayer: neck, top and bottom on a 32x32 texture; createSidesLayer: four 14x16
# planes on a 16x16 one), in the layer format jar_models extracts from a client jar. Block-entity
# layers are authored in block space with Y up, unlike the Y-down mob layers the baker expects;
# _build_decorated_pot turns the result back.
_POT_LAYERS = {
    "decorated_pot_base#main": {"model": "decorated_pot_base", "layer": "main",
                                "texture_size": [32, 32], "root": _pot_part((0, 0, 0, 0, 0, 0), [], [
        ("neck", _pot_part((0, 37, 16, _PI, 0, 0), [
            _pot_cube((4, 17, 4), (8, 3, 8), (0, 0), grow=-0.1),
            _pot_cube((5, 20, 5), (6, 1, 6), (0, 5), grow=0.2)])),
        ("top", _pot_part((1, 16, 1, 0, 0, 0), _POT_PLANE)),
        ("bottom", _pot_part((1, 0, 1, 0, 0, 0), _POT_PLANE))])},
    "decorated_pot_sides#main": {"model": "decorated_pot_sides", "layer": "main",
                                 "texture_size": [16, 16], "root": _pot_part((0, 0, 0, 0, 0, 0), [], [
        ("back", _pot_part((15, 16, 1, 0, 0, _PI), _POT_SIDE)),
        ("left", _pot_part((1, 16, 1, 0, -_PI / 2, _PI), _POT_SIDE)),
        ("right", _pot_part((15, 16, 15, 0, _PI / 2, _PI), _POT_SIDE)),
        ("front", _pot_part((1, 16, 15, _PI, 0, 0), _POT_SIDE))])},
}


def _build_decorated_pot(pack: ResourcePack, variant_key: Optional[str]):
    """Plain pot (no sherds): every side wears the brick `side` texture."""
    from .jar_models import bake_layer
    base = first_texture(pack, ["entity/decorated_pot/decorated_pot_base"])
    side = first_texture(pack, ["entity/decorated_pot/decorated_pot_side", base])
    geo = BakedGeometry()
    for key, tex in (("decorated_pot_base#main", base), ("decorated_pot_sides#main", side)):
        layer_geo, _bones = bake_layer(_POT_LAYERS, key, pack, pack_model=None, texture=tex)
        # The mob baker read the layer Y-down and turned it to face south, which together is a
        # half turn about X; undo it to get block space back (both layers start at y = 0).
        for f in layer_geo.faces:
            f.verts = [(v[0], -v[1], -v[2]) for v in f.verts]
        low = min(v[1] for f in layer_geo.faces for v in f.verts)
        for f in layer_geo.faces:
            f.verts = [(v[0], v[1] - low, v[2]) for v in f.verts]
            n = _quad_normal(f.verts)        # clockwise winding: the outward normal is negated
            f.normal = (-n[0] or 0.0, -n[1] or 0.0, -n[2] or 0.0)
            f.bone = None
        geo.faces.extend(layer_geo.faces)
    return geo, (0.0, 0.0)


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

ENTITY_REGISTRY: dict[str, EntitySpec] = {}


def _register(spec: EntitySpec) -> None:
    ENTITY_REGISTRY[spec.id] = spec


# Wall-mounted props rotate around y=0 (as authored in MiEx item_frame.json), not the center.
_register(EntitySpec(
    id="item_frame", label="Item Frame", category="Frames",
    build=_build_item_frame(glow=False), variants=_frame_variants,
    probe=lambda pack: _tex_exists(pack, "block/item_frame"), pivot=(8.0, 0.0, 8.0),
))
_register(EntitySpec(
    id="glow_item_frame", label="Glow Item Frame", category="Frames",
    build=_build_item_frame(glow=True), variants=_frame_variants,
    probe=lambda pack: _tex_exists(pack, "block/glow_item_frame"), pivot=(8.0, 0.0, 8.0),
))
_register(EntitySpec(
    id="painting", label="Painting", category="Decoration",
    build=_build_painting, variants=_painting_variants,
    probe=lambda pack: any(_tex_exists(pack, f"painting/{m}") for m in _PAINTINGS),
    pivot=(8.0, 0.0, 8.0),
))

# Block-entities rotate around the block center (default pivot).
for _cid, _cbase in _CHESTS.items():
    _register(EntitySpec(
        id=_cid, label=_cid.replace("_", " ").title(), category="Containers",
        build=_build_chest(_cbase), variants=_facing_variants(_CHEST_ORDER),
        probe=(lambda base: lambda pack: _tex_exists(pack, f"entity/chest/{base}"))(_cbase),
    ))
_register(EntitySpec(
    id="shulker_box", label="Shulker Box", category="Containers",
    build=_build_shulker, variants=_shulker_variants,
    probe=lambda pack: (_tex_exists(pack, "entity/shulker/shulker")
                        or any(_tex_exists(pack, f"entity/shulker/shulker_{c}")
                               for c in _DYE_COLORS)),
))
_register(EntitySpec(
    id="skull", label="Skull / Head", category="Heads",
    build=_build_skull, variants=_skull_variants,
    probe=lambda pack: any(any(_tex_exists(pack, c) for c in _SKULL_TYPES[t][1])
                           for t in _SKULL_TYPES),
))
_register(EntitySpec(
    id="armor_stand", label="Armor Stand", category="Decoration",
    build=_build_armor_stand,
    probe=lambda pack: _tex_exists(pack, "entity/armorstand/armorstand"),
))
_register(EntitySpec(
    id="conduit", label="Conduit", category="Decoration",
    build=_build_conduit,
    probe=lambda pack: _tex_exists(pack, "entity/conduit/base"),
))
_register(EntitySpec(
    id="lead_knot", label="Lead Knot", category="Decoration",
    build=_build_lead_knot,
    probe=lambda pack: _tex_exists(pack, "entity/lead_knot/lead_knot"),
))
_register(EntitySpec(
    id="decorated_pot", label="Decorated Pot", category="Decoration",
    build=_build_decorated_pot,
    probe=lambda pack: _tex_exists(pack, "entity/decorated_pot/decorated_pot_base"),
))


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def list_entities(pack: ResourcePack) -> list[EntitySpec]:
    """Entities available in the current source stack, sorted for the UI.

    Built-in vanilla entities (whose textures are present) plus any entity models a resource
    pack or mod ships (OptiFine CEM / Bedrock-GeckoLib), discovered dynamically."""
    out = []
    for spec in ENTITY_REGISTRY.values():
        try:
            if spec.probe(pack):
                out.append(spec)
        except Exception:  # noqa: BLE001 — a bad source must not break the list
            log.exception("McMax: entity probe failed for %s", spec.id)
    out.sort(key=lambda s: (s.category, s.label))
    try:
        from . import entity_import
        out.extend(entity_import.discover_specs(pack))
    except Exception:  # noqa: BLE001 — importer issues must not break the built-in list
        log.exception("McMax: entity import discovery failed")
    return out


def list_entity_variants(entity_id: str, pack: ResourcePack) -> list[EntityVariant]:
    """Selectable variants of an entity (facing / motive). [] for a single fixed form."""
    spec = ENTITY_REGISTRY.get(entity_id)
    if spec is None:
        return []
    try:
        return spec.variants(pack)
    except Exception:  # noqa: BLE001
        log.exception("McMax: entity variants failed for %s", entity_id)
        return []


def bake_entity(entity_id: str, pack: ResourcePack, variant: Optional[str] = None,
                scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Bake a non-mob entity to geometry. Raises KeyError for an unknown entity id."""
    spec = ENTITY_REGISTRY.get(entity_id)
    if spec is None:
        from . import entity_import
        spec = entity_import.find_spec(entity_id, pack)
        if spec is None:
            raise KeyError(entity_id)
    built, (rot_x, rot_y) = spec.build(pack, variant)

    if isinstance(built, BakedGeometry):
        # A builder may return ready geometry directly (free-form meshes like the decorated
        # pot, imported vertex-for-vertex rather than as axis-aligned boxes).
        geo = built
    else:
        # Two element kinds may coexist in one entity model: `entityUVs` cubes go through the
        # MiEx-faithful cube baker (handles inverted/mirrored boxes like the chest); plain MC
        # elements (explicit uv — frame, painting, armor stand) go through the shared bake_model.
        geo = BakedGeometry()
        plain = []
        for el in built.elements:
            if "entityUVs" in el:
                tex, _ = resolve_texture(el.get("texture", ""), built.textures)
                dirs = list(el["faces"].keys()) if el.get("faces") else _ALL_DIRS
                geo.faces.extend(_bake_entity_cube(el["from"], el["to"], el["entityUVs"],
                                                   dirs, tex, scale))
            else:
                plain.append(el)
        if plain:
            g2 = bake_model(ResolvedModel(textures=built.textures, elements=plain,
                                          texture_size=built.texture_size), scale=scale)
            geo.faces.extend(g2.faces)

    _rotate(geo, rot_x, rot_y, pivot=spec.pivot, scale=scale)
    return geo


def bake_entity_rigged(entity_id: str, pack: ResourcePack, variant: Optional[str] = None):
    """Bake an entity PRESERVING its bone hierarchy when it has one -> (geo, bones).

    Bone-based imports (OptiFine CEM / GeckoLib) carry a group hierarchy and get rigged; every
    other entity (built-in vanilla, vanilla-format `model:` imports) has no bones and comes back
    as (static geo, []) so the caller builds a plain mesh. This is the entry the Entity add-mode
    uses when rigging is on."""
    from . import entity_import
    res = entity_import.bake_rigged(entity_id, pack)
    if res is not None:
        return res
    return bake_entity(entity_id, pack, variant=variant), []


# ---------------------------------------------------------------------------
# blocks drawn by a block-entity renderer
# ---------------------------------------------------------------------------
#
# Shulker boxes, heads, the conduit, the decorated pot and the copper golem statue have a
# particle-only block model: the game draws them with an entity renderer. Their Block-tab entry
# (and the item that falls back to the block) is baked here with the same geometry the Entity
# tab uses — the client jar's own model layer where the jar has one (Minecraft 26.1+), else
# the built-in port.

# block -> jar head layer (the block-entity renderer's SkullModel / PiglinHeadModel /
# DragonHeadModel) and the built-in skull type used without a readable jar.
_HEAD_BLOCKS = {
    "skeleton_skull": ("skeleton_skull", "skeleton"),
    "wither_skeleton_skull": ("wither_skeleton_skull", "wither_skeleton"),
    "zombie_head": ("zombie_head", "zombie"),
    "creeper_head": ("creeper_head", "creeper"),
    "piglin_head": ("piglin_head", None),
    "player_head": ("player_head", "player"),
    "dragon_head": ("dragon_skull", None),
}
_HEAD_TEXTURES = {"player_head": ["entity/player/wide/steve", "entity/player/steve",
                                  "entity/steve"]}
# Direction.toYRot: the y rotation of a horizontal facing (south 0, clockwise from above).
_FACING_YROT = {"south": 0.0, "west": 90.0, "north": 180.0, "east": 270.0}
# shulker box `facing` -> (rot_x, rot_y) turning the up-facing lid that way
_SHULKER_FACING = {"up": (0.0, 0.0), "down": (180.0, 0.0), "north": (90.0, 0.0),
                   "east": (90.0, 90.0), "south": (90.0, 180.0), "west": (90.0, 270.0)}
_COPPER_STAGES = ("exposed", "weathered", "oxidized")
_GOLEM_POSES = {"standing": "copper_golem", "sitting": "copper_golem_sitting",
                "running": "copper_golem_running", "star": "copper_golem_star"}


# The piglin and dragon heads and the shield as their renderers define them (PiglinHeadModel,
# DragonHeadModel, ShieldModel), in the jar_models layer format: what a client jar older than
# 26.1 cannot be read for. The other heads have the MiEx skull port.
_BUILTIN_LAYERS = json.loads('''{"piglin_head#main":{"model":"piglin_head","layer":"main","texture_size":[64,64],"root":{"pose":[0.0,0.0,0.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[],"children":[["head",{"pose":[0.0,0.0,0.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[{"origin":[-5.0,-8.0,-4.0],"size":[10.0,8.0,8.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[0.0,0.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[-2.0,-4.0,-5.0],"size":[4.0,4.0,1.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[31.0,1.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[2.0,-2.0,-5.0],"size":[1.0,2.0,1.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[2.0,4.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[-3.0,-2.0,-5.0],"size":[1.0,2.0,1.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[2.0,0.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[["left_ear",{"pose":[4.5,-6.0,0.0,0.0,0.0,-0.5235987901687622,1.0,1.0,1.0],"cubes":[{"origin":[0.0,0.0,-2.0],"size":[1.0,5.0,4.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[51.0,6.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[]}],["right_ear",{"pose":[-4.5,-6.0,0.0,0.0,0.0,0.5235987901687622,1.0,1.0,1.0],"cubes":[{"origin":[-1.0,0.0,-2.0],"size":[1.0,5.0,4.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[39.0,6.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[]}]]}]]}},"dragon_skull#main":{"model":"dragon_skull","layer":"main","texture_size":[256,256],"root":{"pose":[0.0,0.0,0.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[],"children":[["head",{"pose":[0.0,-5.989999771118164,0.0,0.0,0.0,0.0,0.75,0.75,0.75],"cubes":[{"origin":[-6.0,-1.0,-24.0],"size":[12.0,5.0,16.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[176.0,44.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[-8.0,-8.0,-10.0],"size":[16.0,16.0,16.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[112.0,30.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[-5.0,-12.0,-4.0],"size":[2.0,4.0,6.0],"grow":[0.0,0.0,0.0],"mirror":true,"uv":[0.0,0.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[-5.0,-3.0,-22.0],"size":[2.0,2.0,4.0],"grow":[0.0,0.0,0.0],"mirror":true,"uv":[112.0,0.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[3.0,-12.0,-4.0],"size":[2.0,4.0,6.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[0.0,0.0],"uv_scale":[1.0,1.0],"faces":null},{"origin":[3.0,-3.0,-22.0],"size":[2.0,2.0,4.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[112.0,0.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[["jaw",{"pose":[0.0,4.0,-8.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[{"origin":[-6.0,0.0,-16.0],"size":[12.0,4.0,16.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[176.0,65.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[]}]]}]]}},"shield#main":{"model":"shield","layer":"main","texture_size":[64,64],"root":{"pose":[0.0,0.0,0.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[],"children":[["plate",{"pose":[0.0,0.0,0.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[{"origin":[-6.0,-11.0,-2.0],"size":[12.0,22.0,1.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[0.0,0.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[]}],["handle",{"pose":[0.0,0.0,0.0,0.0,0.0,0.0,1.0,1.0,1.0],"cubes":[{"origin":[-1.0,-3.0,-1.0],"size":[2.0,6.0,6.0],"grow":[0.0,0.0,0.0],"mirror":false,"uv":[26.0,0.0],"uv_scale":[1.0,1.0],"faces":null}],"children":[]}]]}}}''')


def _jar_layer_geo(pack: ResourcePack, layer_key: str, tex: Optional[str],
                   cache_dir: Optional[str], scale: float) -> Optional[BakedGeometry]:
    """A client-jar model layer as static geometry centred on the block (x/z 0.5), facing
    south like the built-in entities (bake_rigged_model turns it). Without a 26.1+ jar, or
    when it lacks the layer, the built-in layers above stand in; None otherwise."""
    try:
        from .jar_models import bake_layer, find_client_jar, load_layers
        jar = find_client_jar(pack)
        layers = load_layers(jar, cache_dir) if jar is not None else {}
        if layer_key not in layers:
            layers = _BUILTIN_LAYERS
            if layer_key not in layers:
                return None
        res = bake_layer(layers, layer_key, pack, cache_dir, texture=tex)
    except Exception:  # noqa: BLE001 — an unreadable jar falls back to the built-in shapes
        log.exception("McMax: jar layer %s failed", layer_key)
        return None
    if res is None or not res[0].faces:
        return None
    geo = res[0]
    half = 8.0 * scale
    for f in geo.faces:
        f.bone = None
        f.verts = [(v[0] + half, v[1], v[2] + half) for v in f.verts]
    return geo


# Beds before Minecraft 26.1 have a particle-only block model: BedRenderer draws both halves
# from entity/bed/<color>.png. Elements ported from MiEx bed.json (uvs in the 0..16 space of
# that 64x64 texture), facing north before the state rotation; the head lies one block away
# from the foot in the facing direction.
_BED_ELEMENTS = {
    "foot": [
        {"from": [0, 3, 0], "to": [16, 9, 16], "faces": {
            "north": {"uv": [1.5, 5.5, 5.5, 7], "rotation": 180},
            "east": {"uv": [5.5, 7, 7, 11], "rotation": 90},
            "south": {"uv": [5.5, 5.5, 9.5, 7], "rotation": 180},
            "west": {"uv": [0, 7, 1.5, 11], "rotation": 270},
            "up": {"uv": [1.5, 7, 5.5, 11]},
            "down": {"uv": [7, 7, 11, 11], "rotation": 180}}},
        {"from": [0, 0, 13], "to": [3, 3, 16], "faces": {
            "north": {"uv": [14.75, 3.75, 15.5, 4.5]},
            "east": {"uv": [14, 3.75, 14.75, 4.5]},
            "south": {"uv": [13.25, 3.75, 14, 4.5]},
            "west": {"uv": [12.5, 3.75, 13.25, 4.5]},
            "up": {"uv": [13.25, 3, 14, 3.75], "rotation": 270},
            "down": {"uv": [14, 3, 14.75, 3.75], "rotation": 90}}},
        {"from": [13, 0, 13], "to": [16, 3, 16], "faces": {
            "north": {"uv": [14, 5.25, 14.75, 6]},
            "east": {"uv": [13.25, 5.25, 14, 6]},
            "south": {"uv": [12.5, 5.25, 13.25, 6]},
            "west": {"uv": [14.75, 5.25, 15.5, 6]},
            "up": {"uv": [13.25, 4.5, 14, 5.25], "rotation": 180},
            "down": {"uv": [14, 4.5, 14.75, 5.25], "rotation": 180}}},
    ],
    "head": [
        {"from": [0, 3, 0], "to": [16, 9, 16], "faces": {
            "north": {"uv": [1.5, 0, 5.5, 1.5], "rotation": 180},
            "east": {"uv": [5.5, 1.5, 7, 5.5], "rotation": 90},
            "south": {"uv": [5.5, 0, 9.5, 1.5]},
            "west": {"uv": [0, 1.5, 1.5, 5.5], "rotation": 270},
            "up": {"uv": [1.5, 1.5, 5.5, 5.5]},
            "down": {"uv": [7, 1.5, 11, 5.5], "rotation": 180}}},
        {"from": [0, 0, 0], "to": [3, 3, 3], "faces": {
            "north": {"uv": [12.5, 0.75, 13.25, 1.5]},
            "east": {"uv": [14.75, 0.75, 15.5, 1.5]},
            "south": {"uv": [14, 0.75, 14.75, 1.5]},
            "west": {"uv": [13.25, 0.75, 14, 1.5]},
            "up": {"uv": [13.25, 0, 14, 0.75]},
            "down": {"uv": [14, 0, 14.75, 0.75]}}},
        {"from": [13, 0, 0], "to": [16, 3, 3], "faces": {
            "north": {"uv": [13.25, 2.25, 14, 3]},
            "east": {"uv": [12.5, 2.25, 13.25, 3]},
            "south": {"uv": [14.75, 2.25, 15.5, 3]},
            "west": {"uv": [14, 2.25, 14.75, 3]},
            "up": {"uv": [13.25, 1.5, 14, 2.25], "rotation": 90},
            "down": {"uv": [14, 1.5, 14.75, 2.25], "rotation": 270}}},
    ],
}
_FACING_STEP = {"north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0), "west": (-1, 0, 0)}


def bake_bed(color: str, props: dict, pack: ResourcePack,
             scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """An old-style bed of a dye color: the half named by `part`, or both halves without it.
    None when the pack has no entity/bed texture of that color (26.1+ beds are block models)."""
    tex = first_texture(pack, [f"entity/bed/{color}"])
    if not _tex_exists(pack, f"entity/bed/{color}"):
        return None
    facing = props.get("facing", "north")
    parts = [props["part"]] if props.get("part") in _BED_ELEMENTS else ["foot", "head"]
    geo = BakedGeometry()
    for part in parts:
        elements = [{"from": e["from"], "to": e["to"],
                     "faces": {k: {**f, "texture": "#texture"} for k, f in e["faces"].items()}}
                    for e in _BED_ELEMENTS[part]]
        half = bake_model(ResolvedModel(textures={"texture": tex}, elements=elements),
                          scale=scale)
        _rotate(half, 0.0, _CHEST_FACING.get(facing, 0.0), pivot=(8.0, 8.0, 8.0), scale=scale)
        if part == "head" and len(parts) == 2:
            dx, _dy, dz = _FACING_STEP.get(facing, (0, 0, -1))
            step = 16.0 * scale
            for f in half.faces:
                f.verts = [(v[0] + dx * step, v[1], v[2] + dz * step) for v in f.verts]
        geo.add_part(half)
    return geo


def _int(props: dict, key: str, default: int = 0) -> int:
    try:
        return int(props.get(key, default))
    except (TypeError, ValueError):
        return default


def bake_block_entity(name: str, props: dict, pack: ResourcePack, scale: float = 1.0 / 16.0,
                      cache_dir: Optional[str] = None) -> Optional[BakedGeometry]:
    """Geometry of a vanilla block drawn by a block-entity renderer (see above), turned by its
    state (`rotation` / `facing`), or None when `name` is not one of them."""
    ns, _, leaf = name.rpartition(":")
    if ns not in ("", "minecraft"):
        return None
    leaf = leaf.rsplit("/", 1)[-1]

    if leaf == "shulker_box" or leaf.endswith("_shulker_box"):
        color = leaf[:-len("_shulker_box")] or None
        geo = bake_entity("shulker_box", pack, variant=color, scale=scale)
        rx, ry = _SHULKER_FACING.get(props.get("facing", "up"), (0.0, 0.0))
        _rotate(geo, rx, ry, pivot=(8.0, 8.0, 8.0), scale=scale)
        return geo
    if leaf == "conduit":
        return bake_entity("conduit", pack, scale=scale)
    if leaf == "bed" or leaf.endswith("_bed"):
        return bake_bed(leaf[:-len("bed")].rstrip("_") or "red", props, pack, scale=scale)
    if leaf == "decorated_pot":
        geo = bake_entity("decorated_pot", pack, scale=scale)
        _rotate(geo, 0.0, _FACING_YROT.get(props.get("facing", "south"), 0.0),
                pivot=(8.0, 0.0, 8.0), scale=scale)
        return geo

    wall = "_wall_" in leaf
    head = leaf.replace("_wall_", "_")
    if head in _HEAD_BLOCKS:
        layer, builtin_type = _HEAD_BLOCKS[head]
        tex = first_texture(pack, _HEAD_TEXTURES[head]) if head in _HEAD_TEXTURES else None
        geo = _jar_layer_geo(pack, f"{layer}#main", tex, cache_dir, scale)
        if geo is None:
            if builtin_type is None:
                return None
            geo = bake_entity("skull", pack, variant=builtin_type, scale=scale)
        if wall:
            # SkullBlockRenderer: a wall head hangs 4 px up, 4 px off the wall behind it
            for f in geo.faces:
                f.verts = [(v[0], v[1] + 4.0 * scale, v[2] - 4.0 * scale) for v in f.verts]
            angle = _FACING_YROT.get(props.get("facing", "south"), 0.0)
        else:
            angle = _int(props, "rotation") * 22.5
        _rotate(geo, 0.0, angle, pivot=(8.0, 0.0, 8.0), scale=scale)
        return geo

    base = leaf[len("waxed_"):] if leaf.startswith("waxed_") else leaf
    if base.endswith("copper_golem_statue"):
        stage = base[:-len("copper_golem_statue")].rstrip("_")
        suffix = f"_{stage}" if stage in _COPPER_STAGES else ""
        tex = first_texture(pack, [f"entity/copper_golem/copper_golem{suffix}",
                                   "entity/copper_golem/copper_golem"])
        layer = _GOLEM_POSES.get(props.get("copper_golem_pose", "standing"), "copper_golem")
        geo = _jar_layer_geo(pack, f"{layer}#main", tex, cache_dir, scale)
        if geo is not None:
            _rotate(geo, 0.0, _FACING_YROT.get(props.get("facing", "south"), 0.0),
                    pivot=(8.0, 0.0, 8.0), scale=scale)
        return geo
    return None


# minecart entity -> (block it carries, display offset in pixels: Minecart*.getDefaultDisplayOffset)
_MINECART_CARGO = {
    "chest_minecart": ("chest", 8), "furnace_minecart": ("furnace", 6),
    "hopper_minecart": ("hopper", 1), "tnt_minecart": ("tnt", 6),
    "spawner_minecart": ("spawner", 6), "command_block_minecart": ("command_block", 6),
}


def minecart_cargo(entity_id: str, pack: ResourcePack,
                   scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """The block a minecart variant carries, placed like AbstractMinecartRenderer draws it:
    scaled to 0.75, centred on the cart, raised by its display offset. Coordinates match a
    grounded cart bake (the cart's lowest point at 0, centred on x/z 0). None for other ids."""
    name = entity_id.split(":")[-1]
    if name not in _MINECART_CARGO:
        return None
    block, offset = _MINECART_CARGO[name]
    try:
        from .blockstates import bake_block_full
        geo = bake_block_full(block, pack, scale=scale)
    except Exception:  # noqa: BLE001 — a cart without its cargo is still a cart
        return None
    if not geo.faces:
        return None
    k = 0.75
    half = 8.0 * scale
    # renderer: cart body spans y 0.0625..0.6875 above the entity; the block starts at
    # 0.375 + 0.75 * (offset - 8) / 16 — relative to the cart's own bottom
    base = 0.375 + k * (offset - 8) / 16.0 - 0.0625
    for f in geo.faces:
        f.verts = [((v[0] - half) * k, v[1] * k + base, (v[2] - half) * k) for v in f.verts]
    return geo
