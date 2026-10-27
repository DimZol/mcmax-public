# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Loader of Wavefront OBJ models (the `neoforge:obj` / `forge:obj` custom loader).

Some mod blocks (Create's water wheels - `water_wheel`, `large_water_wheel` - for example)
keep their geometry not in JSON elements but in an .obj file the model points at through
its `loader` fields:

    {
        "parent": "create:block/water_wheel/textures",   # provides the texture variables
        "loader": "neoforge:obj",
        "flip_v": true,
        "model": "create:models/block/water_wheel/water_wheel.obj"
    }

The .obj materials come from the accompanying .mtl (`mtllib`), whose `map_Kd` names a
texture variable (`#planks`), resolved through the model's `textures` to a real id.

OBJ coordinates are in block units (1.0 = one block, Y up), unlike JSON models (0..16).
They are converted to the same meters the core uses (times `16 * scale`), so the geometry
goes through the shared pipeline (weld/flip, variant rotation, materials).

Pure Python (no bpy), tested standalone.
"""

from __future__ import annotations

import re
from typing import Optional

from .mc_model import (
    BakedFace, BakedGeometry, ResolvedModel, ResourcePack,
    log, resolve_texture_var, split_id,
)


def parse_mtl(text: str) -> dict[str, str]:
    """`.mtl` -> {material name: texture token}.

    The token is the `map_Kd` value: usually a variable such as `#planks` (resolved through
    the model's textures), but it may be a texture id as well. A material without map_Kd
    maps to its own name (the fallback)."""
    mats: dict[str, str] = {}
    cur: Optional[str] = None
    for raw in text.splitlines():
        parts = raw.split()
        if not parts:
            continue
        kw = parts[0]
        if kw == "newmtl" and len(parts) > 1:
            cur = parts[1]
            mats.setdefault(cur, cur)  # fallback token = the material name
        elif kw == "map_Kd" and cur is not None and len(parts) > 1:
            mats[cur] = parts[-1]      # the last token is the path/variable (options come first)
    return mats


def _face_index(token: str, count: int) -> Optional[int]:
    """OBJ index `v/vt/vn` (the v) -> 0-based. Negative (relative) indices are supported."""
    s = token.split("/", 1)[0]
    if not s:
        return None
    try:
        i = int(s)
    except ValueError:
        return None
    return count + i if i < 0 else i - 1


def _uv_index(token: str, count: int) -> Optional[int]:
    """The vt index of `v/vt/vn` (second field). None when there is no vt."""
    seg = token.split("/")
    if len(seg) < 2 or not seg[1]:
        return None
    try:
        i = int(seg[1])
    except ValueError:
        return None
    return count + i if i < 0 else i - 1


# Objects of a connection-state OBJ: one per side and state (Mekanism's transmitters:
# `downNONE`, `northPUSH`, `eastNORMAL`). The Java model shows one state per side; unconnected
# (`NONE`, the item's look) is the one drawn when nothing says otherwise.
_SIDE_STATE = re.compile(r"^(down|up|north|south|east|west)([A-Z_]+)$")


def default_objects(text: str) -> Optional[set]:
    """The object names to draw when the OBJ is a connection-state model (see _SIDE_STATE):
    the unconnected ones. None (draw everything) for any other OBJ."""
    names = [ln.split(None, 1)[1].strip() for ln in text.splitlines()
             if ln.startswith(("o ", "g ")) and len(ln.split(None, 1)) > 1]
    states = [_SIDE_STATE.match(n) for n in names]
    if not names or not all(states) or not any(m.group(2) == "NONE" for m in states):
        return None
    return {n for n, m in zip(names, states) if m.group(2) == "NONE"}


def parse_obj(text: str, mtl: dict[str, str], textures: dict[str, str],
              flip_v: bool = False, block_m: float = 1.0,
              objects: Optional[set] = None) -> BakedGeometry:
    """Parse an OBJ into BakedGeometry.

    * v/vt are read into global lists (OBJ indices run through the whole file);
    * usemtl switches the current material -> the face texture (through the mtl + textures);
      faces before the first usemtl of a file that has materials have none, and the loader
      does not draw a mesh without a material: Create's roller wheel keeps its bounding
      boxes (`Bounding.001`, in pixels) that way;
    * the face winding is reversed up front, because the shared pipeline (to_mesh_arrays
      flip=True) reverses it again - for an outward-CCW OBJ that keeps normals outward;
    * objects: when given, only the faces of these objects (`o`/`g` names) are kept.
    """
    verts: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    geo = BakedGeometry()
    cur_tex: Optional[str] = None
    drawn = True
    material = not re.search(r"^usemtl\b", text, re.MULTILINE)

    for raw in text.splitlines():
        parts = raw.split()
        if not parts:
            continue
        kw = parts[0]
        if kw == "v" and len(parts) >= 4:
            verts.append((float(parts[1]) * block_m,
                          float(parts[2]) * block_m,
                          float(parts[3]) * block_m))
        elif kw == "vt" and len(parts) >= 3:
            u = float(parts[1])
            v = float(parts[2])
            uvs.append((u, 1.0 - v if flip_v else v))
        elif kw in ("o", "g") and objects is not None:
            drawn = len(parts) > 1 and raw.split(None, 1)[1].strip() in objects
        elif kw == "usemtl":
            token = mtl.get(parts[1]) if len(parts) > 1 else None
            cur_tex = resolve_texture_var(token, textures) if token else None
            material = True
        elif kw == "f" and len(parts) >= 4 and drawn and material:
            fv: list[tuple[float, float, float]] = []
            fuv: list[tuple[float, float]] = []
            for tok in parts[1:]:
                vi = _face_index(tok, len(verts))
                if vi is None or not (0 <= vi < len(verts)):
                    fv = []
                    break
                fv.append(verts[vi])
                ui = _uv_index(tok, len(uvs))
                fuv.append(uvs[ui] if ui is not None and 0 <= ui < len(uvs) else (0.0, 0.0))
            if len(fv) < 3:
                continue
            # reverse the winding up front (see the docstring)
            fv.reverse()
            fuv.reverse()
            geo.faces.append(BakedFace(
                verts=fv, uvs=fuv, normal=_face_normal(fv), texture=cur_tex))
    return geo


def _face_normal(verts: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    """Rough normal from the first three vertices (informative; the mesh follows the winding)."""
    if len(verts) < 3:
        return (0.0, 1.0, 0.0)
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = verts[0], verts[1], verts[2]
    ux, uy, uz = bx - ax, by - ay, bz - az
    vx, vy, vz = cx - bx, cy - by, cz - bz
    return (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)


def bake_obj_model(resolved: ResolvedModel, pack: ResourcePack,
                   scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Bake a model with the neoforge:obj / forge:obj loader -> geometry.

    `resolved` already holds the textures (from the parent chain) and the loader fields
    (obj_model, flip_v). Reads the .obj and its .mtl through pack.open_asset.
    """
    ref = resolved.obj_model
    if not ref:
        log.warning("McMax: OBJ loader without a 'model' field — skipped")
        return BakedGeometry()

    ns, rel = split_id(ref, "")        # `create:models/block/.../x.obj` -> ('create', 'models/...')
    data = pack.open_asset(ns, rel)
    if data is None:
        log.warning("McMax: OBJ file not found: %s", ref)
        return BakedGeometry()
    text = data.decode("utf-8", errors="replace")

    mtl: dict[str, str] = {}
    for line in text.splitlines():
        p = line.split()
        if p and p[0] == "mtllib" and len(p) > 1:
            mtl_rel = _sibling(rel, p[1])
            mdata = pack.open_asset(ns, mtl_rel)
            if mdata is not None:
                mtl.update(parse_mtl(mdata.decode("utf-8", errors="replace")))
            break

    block_m = 16.0 * scale             # meters per block (1.0 by default)
    return parse_obj(text, mtl, resolved.textures, flip_v=resolved.flip_v, block_m=block_m,
                     objects=default_objects(text))


def _sibling(rel: str, filename: str) -> str:
    """Path of `filename` next to the asset `rel` (in the same asset folder)."""
    filename = filename.replace("\\", "/").split("/")[-1]  # mtllib gives a bare name
    if "/" in rel:
        return rel.rsplit("/", 1)[0] + "/" + filename
    return filename
