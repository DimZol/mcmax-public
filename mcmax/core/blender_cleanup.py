# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Geometry post-process of a freshly built mesh (MeshCleanup): remove double faces, subdivide by
texture pixels, inset UVs, remove fully transparent faces. Used by blender_mesh; not importable
outside Blender.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .blender_materials import _material_texture_info


@dataclass
class MeshCleanup:
    """What the geometry post-process does to a freshly built mesh.

    The steps always run in this order, because each one makes the next more exact:
    subdividing first leaves the alpha test one texture pixel per face, and the UV inset then
    keeps every face's UV strictly inside its own pixel, so a neighbouring opaque pixel can
    never keep a fully transparent face alive. The panel enforces the same dependency: the
    inset is only offered with subdivision on, and is implied when alpha removal joins it.
    """
    remove_double_faces: bool = False
    subdivide_pixels: bool = False
    scale_uv: bool = False
    uv_scale: float = 0.75
    remove_alpha_faces: bool = False
    alpha_threshold: float = 0.1

    @property
    def active(self) -> bool:
        """True when at least one step would touch the mesh."""
        return bool(self.remove_double_faces or self.subdivide_pixels
                    or self.scale_uv or self.remove_alpha_faces)


def _merge_double_faces(bm, part_layer, bone_layer, dist: float = 1e-4, score=None) -> None:
    """Remove duplicate (coincident) faces, in place on an open bmesh.

    Port of MiBlend's "Remove Double Faces" script (authors RonRai, Aspirata): convert
    triangles to quads, split every edge so each face owns its vertices, then merge by
    distance — coincident faces (the two opposite faces of a zero-thickness Blockbench cube,
    a pair of touching internal faces) collapse onto the same vertices and only one is kept.
    Done with bmesh instead of edit-mode operators, so it needs no context/selection.

    Unlike the original, which merges the whole object, merging runs separately inside each
    composite part (part_layer = BakedFace.group): separate parts stay unwelded and a rigged
    mesh never shares a vertex between two bones.

    `score(face)` picks which of the coincident faces stays: the highest one (the first on a
    tie). The cleanup scores by the alpha under the face, so a zero-thickness cube textured on
    one side only (a Blockbench sword or cape) keeps its drawn side, not the transparent one.
    """
    import bmesh

    # 1) Triangles -> quads (MiBlend's "Convert to Quads", on by default). Baked Minecraft
    #    geometry is already quads; this only touches triangulated OBJ models.
    tris = [f for f in bm.faces if len(f.verts) == 3]
    if tris:
        bmesh.ops.join_triangles(bm, faces=tris, cmp_seam=False, cmp_sharp=False,
                                 cmp_uvs=True, cmp_vcols=False, cmp_materials=True,
                                 angle_face_threshold=0.698132, angle_shape_threshold=0.698132)

    # 2) Edge split by vertex: every face gets its own vertices.
    bmesh.ops.split_edges(bm, edges=bm.edges[:])

    # 3) Welding coincident faces drops all but one of them (bmesh keeps whichever it meets
    #    first), so the drawn one is chosen beforehand, by position.
    if score is not None:
        groups: dict = {}
        for f in bm.faces:
            key = (f[part_layer], frozenset((round(v.co.x / dist), round(v.co.y / dist),
                                             round(v.co.z / dist)) for v in f.verts))
            groups.setdefault(key, []).append(f)
        losers = []
        for faces in groups.values():
            if len(faces) > 1:
                best = max(faces, key=score)          # the first of the best on a tie
                losers += [f for f in faces if f is not best]
        if losers:
            bmesh.ops.delete(bm, geom=losers, context="FACES_ONLY")

    # 4) Merge by distance, one composite part at a time.
    by_part: dict = {}
    for f in bm.faces:
        by_part.setdefault(f[part_layer], set()).update(f.verts)
    for verts in by_part.values():
        bmesh.ops.remove_doubles(bm, verts=list(verts), dist=dist)

    # Merging makes coincident faces share one vertex set; keep the first face of each set.
    bm.verts.index_update()
    seen = set()
    doubles = []
    for f in bm.faces:
        key = (f[part_layer], frozenset(v.index for v in f.verts))
        if key in seen:
            doubles.append(f)
        else:
            seen.add(key)
    if doubles:
        bmesh.ops.delete(bm, geom=doubles, context="FACES_ONLY")
    _drop_loose_verts(bm)


def _drop_loose_verts(bm) -> None:
    """Delete vertices no face uses any more (left behind by every deleting step)."""
    import bmesh
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")


# --- pixel subdivision -----------------------------------------------------------------


def _texel_grids(mesh) -> list:
    """Per material slot: (pixels across, pixels down) of its texture, or None without one.

    An animated texture is a vertical strip of frames squashed into the face's UV by the
    material, so only one frame's worth of rows is visible — that is the grid to cut on.
    """
    grids = []
    for mat in mesh.materials:
        imgs, frames, _mode = _material_texture_info(mat)
        img = imgs[0] if imgs else None
        w, h = (img.size[0], img.size[1]) if img is not None else (0, 0)
        grids.append((w, max(1, h // frames)) if w > 0 and h > 0 else None)
    return grids


def _texel_cuts(start: float, delta: float) -> list:
    """Positions in (0, 1) along an edge at which a UV coordinate crosses a pixel border.
    `start` and `delta` are in texels; every border in between is cut, whatever the texture's
    resolution, so one face always ends up covering exactly one pixel."""
    if abs(delta) < 1e-9:
        return []
    lo, hi = sorted((start, start + delta))
    cuts = []
    for k in range(math.ceil(lo - 1e-4), math.floor(hi + 1e-4) + 1):
        p = (k - start) / delta
        if 1e-4 < p < 1.0 - 1e-4:
            cuts.append(p)
    return cuts


def _merge_cuts(*lists) -> list:
    """[0, ...cuts..., 1], sorted and without near-duplicates."""
    out = [0.0]
    for p in sorted(p for lst in lists for p in lst):
        if p - out[-1] > 1e-4:
            out.append(p)
    if 1.0 - out[-1] <= 1e-4:
        out[-1] = 1.0
    else:
        out.append(1.0)
    return out


def _bilinear(a, b, c, d, s: float, t: float):
    """Point of a quad at (s, t), with s running a->b and t running a->d (loop order a b c d)."""
    return a * ((1 - s) * (1 - t)) + b * (s * (1 - t)) + c * (s * t) + d * ((1 - s) * t)


def _subdivide_by_pixels(bm, uv_layer, part_layer, bone_layer, grids: list) -> int:
    """Cut every textured quad along its texture's pixel grid, one face per pixel.

    Cuts land on pixel borders rather than at even intervals, so a face whose UV does not
    start on a whole pixel still gets faces that match the texture. Faces with no texture, and
    non-quads, are left alone. Returns the number of faces that were cut.

    Nothing caps this: a face is cut into as many quads as its texture has pixels under it, so
    a high-resolution pack really does produce a quad per pixel of it.
    """
    import bmesh

    # Rebuilt vertices are shared exactly where the baker shared them — inside one composite
    # part and one bone — so subdividing never welds two parts or two bones together.
    pool: dict = {}

    def vert_at(part: int, bone: int, co):
        key = (part, bone, round(co[0], 5), round(co[1], 5), round(co[2], 5))
        v = pool.get(key)
        if v is None:
            v = pool[key] = bm.verts.new(co)
        return v

    cut_faces = []
    for f in list(bm.faces):
        grid = grids[f.material_index] if 0 <= f.material_index < len(grids) else None
        if grid is None or len(f.verts) != 4:
            continue
        w, h = grid
        loops = f.loops[:]
        co = [lp.vert.co.copy() for lp in loops]
        uv = [lp[uv_layer].uv.copy() for lp in loops]
        # The two edges leaving corner 0, in texels: s runs 0->1, t runs 0->3.
        du_s, dv_s = (uv[1].x - uv[0].x) * w, (uv[1].y - uv[0].y) * h
        du_t, dv_t = (uv[3].x - uv[0].x) * w, (uv[3].y - uv[0].y) * h
        u0, v0 = uv[0].x * w, uv[0].y * h
        params_s = _merge_cuts(_texel_cuts(u0, du_s), _texel_cuts(v0, dv_s))
        params_t = _merge_cuts(_texel_cuts(u0, du_t), _texel_cuts(v0, dv_t))
        if len(params_s) < 3 and len(params_t) < 3:
            continue                      # a single pixel already — nothing to cut

        part, bone = f[part_layer], f[bone_layer]
        for lp in loops:                  # keep the corners the neighbours already share
            k = lp.vert.co
            pool.setdefault((part, bone, round(k[0], 5), round(k[1], 5), round(k[2], 5)),
                            lp.vert)
        grid_v = [[vert_at(part, bone, _bilinear(co[0], co[1], co[2], co[3], s, t))
                   for t in params_t] for s in params_s]
        for i in range(len(params_s) - 1):
            for j in range(len(params_t) - 1):
                quad = (grid_v[i][j], grid_v[i + 1][j], grid_v[i + 1][j + 1], grid_v[i][j + 1])
                if len(set(quad)) != 4:
                    continue              # degenerate cut (a pinched corner)
                try:
                    nf = bm.faces.new(quad)
                except ValueError:
                    continue              # this face already exists
                nf.material_index = f.material_index
                nf.smooth = False
                nf[part_layer], nf[bone_layer] = part, bone
                corners = ((params_s[i], params_t[j]), (params_s[i + 1], params_t[j]),
                           (params_s[i + 1], params_t[j + 1]), (params_s[i], params_t[j + 1]))
                for lp, (s, t) in zip(nf.loops, corners):
                    lp[uv_layer].uv = _bilinear(uv[0], uv[1], uv[2], uv[3], s, t)
        cut_faces.append(f)

    if cut_faces:
        # "FACES" also drops the original long edges, which no new face uses; the corner
        # vertices survive because the new faces took them over.
        bmesh.ops.delete(bm, geom=cut_faces, context="FACES")
        _drop_loose_verts(bm)
    return len(cut_faces)


def _scale_uv_faces(bm, uv_layer, scale: float) -> None:
    """Shrink every face's UVs towards their own centre (MCprep's "Scale UV Faces").

    On a pixel-subdivided mesh this pulls each face's UV inside its own pixel, so texture
    filtering, mip-maps and the alpha test below never pick up the neighbouring pixels.
    """
    for f in bm.faces:
        uvs = [lp[uv_layer].uv for lp in f.loops]
        if not uvs:
            continue
        cx = sum(u.x for u in uvs) / len(uvs)
        cy = sum(u.y for u in uvs) / len(uvs)
        for u in uvs:
            u.x = cx + (u.x - cx) * scale
            u.y = cy + (u.y - cy) * scale


# --- alpha faces -----------------------------------------------------------------------


class _AlphaMap:
    """The alpha channel of one texture, queried over a rectangle of pixels.

    Blender stores pixels bottom-up, which is also how V runs, so a UV maps to a pixel by
    plain multiplication. numpy is used when available (a 512x512 pack texture is a million
    floats); the plain-Python path is the fallback for a build without it.
    """

    def __init__(self, w: int, h: int, alpha, gridded: bool):
        self.w, self.h, self.alpha, self.gridded = w, h, alpha, gridded

    def max_alpha(self, x0: int, x1: int, y0: int, y1: int) -> float:
        if self.gridded:
            return float(self.alpha[y0:y1 + 1, x0:x1 + 1].max())
        best = 0.0
        for y in range(y0, y1 + 1):
            row = y * self.w
            for x in range(x0, x1 + 1):
                a = self.alpha[row + x]
                if a > best:
                    best = a
        return best


def _alpha_map(img, cache: dict):
    """The image's _AlphaMap, read once per build (reading pixels is the expensive part)."""
    if img.name in cache:
        return cache[img.name]
    result = None
    w, h = img.size[0], img.size[1]
    if w > 0 and h > 0 and img.channels >= 4:
        try:
            import numpy as np
            buf = np.empty(w * h * 4, dtype=np.float32)
            img.pixels.foreach_get(buf)
            result = _AlphaMap(w, h, buf.reshape(h, w, 4)[:, :, 3], True)
        except Exception:  # noqa: BLE001 — no numpy, or an image whose pixels cannot be read
            try:
                result = _AlphaMap(w, h, list(img.pixels[3::4]), False)
            except Exception:  # noqa: BLE001 — a generated/unloaded image has no pixels
                result = None
    cache[img.name] = result
    return result


def _slot_alpha_maps(mesh, cache: dict) -> list:
    """Per material slot: the alpha maps that decide whether its faces show anything, or None
    for a slot whose faces must be kept.

    A slot is skipped when its texture is opaque everywhere, when it has no texture, and when
    it is ANIMATED: a pixel that is transparent in one frame is drawn in the next, so there is
    no such thing as a face the animation never shows — deleting one would punch a hole into
    the other frames. The panel already hides the option for an animated asset; this is what
    protects the animated textures of an asset whose other textures are still.
    """
    maps = []
    for mat in mesh.materials:
        imgs, frames, mode = _material_texture_info(mat)
        if mode == "opaque" or frames > 1 or not imgs or (mat and mat.get("mcmax_animated")):
            maps.append(None)
            continue
        found = [m for m in (_alpha_map(img, cache) for img in imgs) if m is not None]
        maps.append(found or None)
    return maps


def _pixel_span(lo: float, hi: float, n: int) -> tuple:
    """The range of pixel columns/rows a UV span [lo, hi] covers, clamped to the texture."""
    a = math.floor(lo * n + 1e-4)
    b = math.ceil(hi * n - 1e-4) - 1
    if b < a:
        b = a                                   # thinner than a pixel: the one it sits in
    return max(0, min(n - 1, a)), max(0, min(n - 1, b))


def _face_alpha(f, uv_layer, slot_maps: list) -> float:
    """The highest alpha of any texture pixel under the face, over all of its material's
    textures; 1.0 for a face whose slot has no alpha maps (opaque, untextured, animated)."""
    maps = slot_maps[f.material_index] if 0 <= f.material_index < len(slot_maps) else None
    if not maps:
        return 1.0
    uvs = [lp[uv_layer].uv for lp in f.loops]
    if not uvs:
        return 1.0
    umin, umax = min(u.x for u in uvs), max(u.x for u in uvs)
    vmin, vmax = min(u.y for u in uvs), max(u.y for u in uvs)
    best = 0.0
    for m in maps:
        x0, x1 = _pixel_span(umin, umax, m.w)
        y0, y1 = _pixel_span(vmin, vmax, m.h)
        best = max(best, m.max_alpha(x0, x1, y0, y1))
    return best


def _remove_alpha_faces(bm, uv_layer, slot_maps: list, threshold: float) -> int:
    """Delete faces whose whole UV area is transparent, MCprep's "Select Alpha Faces" turned
    into a cleanup: a face goes only when every texture pixel under it, over all of the
    material's textures, has an alpha below `threshold`. Returns the number of faces removed."""
    import bmesh

    doomed = [f for f in bm.faces if _face_alpha(f, uv_layer, slot_maps) < threshold]
    if doomed:
        bmesh.ops.delete(bm, geom=doomed, context="FACES")
        _drop_loose_verts(bm)
    return len(doomed)


def _cleanup_mesh(mesh, face_parts: list, face_bones: list, opts: MeshCleanup) -> list:
    """Run the geometry post-process on a freshly built mesh, in place.

    face_parts / face_bones hold the composite part and the bone index (-1 = none) of every
    polygon, in order; they travel with the faces through the steps so a subdivided or merged
    mesh still knows which bone each vertex belongs to. Returns [(vertex indices, bone index)]
    for the resulting polygons, which is how the caller rebuilds its skinning.
    """
    import bmesh

    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.faces.ensure_lookup_table()
    part_layer = bm.faces.layers.int.new("mcmax_part")
    bone_layer = bm.faces.layers.int.new("mcmax_bone")
    for f in bm.faces:
        f[part_layer] = face_parts[f.index]
        f[bone_layer] = face_bones[f.index]
    uv_layer = bm.loops.layers.uv.active

    alpha_cache: dict = {}
    if opts.remove_double_faces:
        score = None
        if uv_layer is not None:
            slot_maps = _slot_alpha_maps(mesh, alpha_cache)
            if any(slot_maps):
                def score(f):
                    return _face_alpha(f, uv_layer, slot_maps)
        _merge_double_faces(bm, part_layer, bone_layer, score=score)
    if uv_layer is not None:
        # Fixed order (see MeshCleanup): cut to pixels, pull the UVs inside them, then test
        # the alpha of what is left.
        if opts.subdivide_pixels:
            _subdivide_by_pixels(bm, uv_layer, part_layer, bone_layer, _texel_grids(mesh))
        if opts.scale_uv:
            _scale_uv_faces(bm, uv_layer, opts.uv_scale)
        if opts.remove_alpha_faces:
            _remove_alpha_faces(bm, uv_layer, _slot_alpha_maps(mesh, alpha_cache),
                                opts.alpha_threshold)

    for f in bm.faces:
        f.smooth = False
    bm.verts.index_update()
    polys = [([v.index for v in f.verts], f[bone_layer]) for f in bm.faces]
    bm.to_mesh(mesh)
    bm.free()
    for attr_name in ("mcmax_part", "mcmax_bone"):      # drop the temporary face layers
        attr = mesh.attributes.get(attr_name)
        if attr is not None:
            mesh.attributes.remove(attr)
    mesh.update()
    return polys
