# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Item baker: turns a Minecraft *item* into geometry, mirroring the block pipeline.

Two cases, decided from the resolved model:

  * The item has a real model (its own ``elements`` or a block parent, e.g.
    ``item/stone`` -> ``block/stone``, or a custom loader like ``neoforge:obj``):
    it is baked with the very same engine as blocks (``bake_block``) — so all the
    composite-part / weld guarantees carry over.

  * The item is 2D (``item/generated`` / ``item/handheld``: only ``layerN`` textures,
    no elements): we generate the classic *extruded* 3D item — every opaque texel of
    the texture becomes a 1-pixel-deep box, welded into a solid sheet, with side faces
    only along the silhouette. UV maps each texel to itself, so the pixel art shows
    through unchanged.

Pure Python (only stdlib: a small PNG alpha decoder via ``zlib``) — no bpy, tested
offline just like the rest of ``core``.
"""

from __future__ import annotations

import os
import struct
import zlib
from typing import Optional

from .mc_model import (
    BakedFace, BakedGeometry, ResolvedModel, ResourcePack, _FACE_DEFS, _FACE_NORMALS,
    animation_frame_count, bake_block, bake_resolved, is_layer_loader, loader_submodels,
    log, resolve_model, resolve_submodel, resolve_texture_var, split_id,
)

# Generated items sit in a 1-pixel-deep slab centred on the block mid-plane (MC: 7.5..8.5).
_DEPTH_MIN = 7.5
_DEPTH_MAX = 8.5
# Each extra layer (overlays: leather-armour dye, spawn-egg spots) is pushed out a hair
# so coincident opaque texels of different layers do not z-fight.
_LAYER_PAD = 0.05


# ---------------------------------------------------------------------------
# Minimal PNG alpha decoder (stdlib only) — we only need the alpha mask
# ---------------------------------------------------------------------------

_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}  # by PNG colour type


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _unfilter(ftype: int, line: bytearray, prev: bytes, bpp: int) -> None:
    """Reverse a PNG scanline filter in place (types 0..4)."""
    if ftype == 0:
        return
    for i in range(len(line)):
        a = line[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        x = line[i]
        if ftype == 1:
            line[i] = (x + a) & 0xFF
        elif ftype == 2:
            line[i] = (x + b) & 0xFF
        elif ftype == 3:
            line[i] = (x + ((a + b) >> 1)) & 0xFF
        elif ftype == 4:
            line[i] = (x + _paeth(a, b, c)) & 0xFF
        else:  # unknown filter — leave the rest untouched (best effort)
            return


def _pixel_index(line: bytes, c: int, bitdepth: int) -> int:
    """Palette/greyscale sample index for pixel column c (handles sub-byte depths)."""
    if bitdepth == 8:
        return line[c]
    if bitdepth == 16:
        return line[c * 2]
    per_byte = 8 // bitdepth
    byte = line[c // per_byte]
    shift = (per_byte - 1 - (c % per_byte)) * bitdepth
    return (byte >> shift) & ((1 << bitdepth) - 1)


def read_png_alpha(path: str, threshold: int = 0):
    """Reads a PNG and returns ``(width, height, rows)`` where ``rows[r][c]`` is True when
    the pixel's alpha is greater than ``threshold`` (0..255). Row 0 is the top of the image.

    Supports the common PNG forms (colour types 0/2/3/4/6, bit depth 1/2/4/8/16,
    non-interlaced). Returns ``None`` when the file is missing or an unsupported form —
    the caller then simply skips that layer.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None

    pos = 8
    width = height = bitdepth = colortype = interlace = 0
    idat = bytearray()
    palette_alpha: Optional[list] = None
    trns_gray: Optional[int] = None
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        cdata = data[pos + 8:pos + 8 + length]
        pos += 12 + length  # 4 len + 4 type + data + 4 CRC
        if ctype == b"IHDR" and length >= 13:
            width, height, bitdepth, colortype, _c, _f, interlace = struct.unpack(
                ">IIBBBBB", cdata[:13])
        elif ctype == b"tRNS":
            if colortype == 3:
                palette_alpha = list(cdata)
            elif colortype == 0 and len(cdata) >= 2:
                trns_gray = cdata[1]
        elif ctype == b"IDAT":
            idat += cdata
        elif ctype == b"IEND":
            break

    if not width or not height or interlace != 0 or colortype not in _CHANNELS:
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None

    channels = _CHANNELS[colortype]
    bits_per_pixel = channels * bitdepth
    bpp = max(1, bits_per_pixel // 8)
    rowbytes = (width * bits_per_pixel + 7) // 8
    if len(raw) < (rowbytes + 1) * height:
        return None

    prev = bytes(rowbytes)
    lines = []
    off = 0
    for _ in range(height):
        ftype = raw[off]
        off += 1
        line = bytearray(raw[off:off + rowbytes])
        off += rowbytes
        _unfilter(ftype, line, prev, bpp)
        lines.append(line)
        prev = line

    def alpha(line: bytes, c: int) -> int:
        if colortype == 2:                       # RGB — always opaque
            return 255
        if colortype == 6:                       # RGBA
            return line[c * 4 + 3] if bitdepth == 8 else line[c * 8 + 6]
        if colortype == 4:                       # grey + alpha
            return line[c * 2 + 1] if bitdepth == 8 else line[c * 4 + 2]
        if colortype == 0:                       # greyscale
            if trns_gray is None:
                return 255
            return 0 if _pixel_index(line, c, bitdepth) == trns_gray else 255
        idx = _pixel_index(line, c, bitdepth)    # palette
        if palette_alpha is not None and idx < len(palette_alpha):
            return palette_alpha[idx]
        return 255

    rows = [[alpha(lines[r], c) > threshold for c in range(width)] for r in range(height)]
    return width, height, rows


# ---------------------------------------------------------------------------
# Extrusion of a 2D (generated) item
# ---------------------------------------------------------------------------


def _texel_uvs(direction: str, c: int, r: int, w: int, h: int):
    """UVs for one texel's face, in Blender convention (v up, 0..1). Every face of a
    texel points at that single texel — the flat faces show the pixel upright, and the
    thin side faces pick up the same (single-colour) pixel."""
    u1, u2 = float(c), float(c + 1)
    v1, v2 = float(r), float(r + 1)             # v grows downward in MC texture space
    pick = {(0, 0): (u1, v1), (1, 0): (u2, v1), (1, 1): (u2, v2), (0, 1): (u1, v2)}
    return [(pick[d[1]][0] / w, 1.0 - pick[d[1]][1] / h) for d in _FACE_DEFS[direction]]


def _extrude_layer(tex_id: str, rows, w: int, h: int, frame_h: int,
                   z_pad: float, scale: float, tintindex: int = -1) -> BakedGeometry:
    """Extrudes one layer's alpha mask into a pixel-subdivided sheet.

    ``rows`` is the full-image mask; only the first frame (top ``frame_h`` rows) is used
    for geometry, while UVs normalise over the full image height ``h`` so an animated
    strip's first frame is sampled without any UV tricks. Front/back faces are emitted for
    every opaque texel; side faces only where the neighbour texel is empty (the silhouette).
    tintindex is the layer number, as the game's ItemModelGenerator gives it (layer1 of a
    leather armor or potion takes tint 1 of the item's tint list).
    """
    sx = 16.0 / w
    sy = 16.0 / frame_h
    z0, z1 = _DEPTH_MIN - z_pad, _DEPTH_MAX + z_pad
    part = BakedGeometry()

    def solid(c: int, r: int) -> bool:
        return 0 <= c < w and 0 <= r < frame_h and rows[r][c]

    for r in range(frame_h):
        row = rows[r]
        for c in range(w):
            if not row[c]:
                continue
            x0, x1 = c * sx, (c + 1) * sx
            y0, y1 = (frame_h - 1 - r) * sy, (frame_h - r) * sy   # row 0 = top of the item

            def corner(ix, iy, iz, _x0=x0, _x1=x1, _y0=y0, _y1=y1):
                return ((_x0 if ix == 0 else _x1) * scale,
                        (_y0 if iy == 0 else _y1) * scale,
                        (z0 if iz == 0 else z1) * scale)

            dirs = ["south", "north"]            # the two flat faces
            if not solid(c - 1, r):
                dirs.append("west")
            if not solid(c + 1, r):
                dirs.append("east")
            if not solid(c, r - 1):
                dirs.append("up")                # neighbour above (higher Y) is row r-1
            if not solid(c, r + 1):
                dirs.append("down")
            for d in dirs:
                part.faces.append(BakedFace(
                    verts=[corner(*df[0]) for df in _FACE_DEFS[d]],
                    uvs=_texel_uvs(d, c, r, w, h),
                    normal=_FACE_NORMALS[d],
                    texture=tex_id,
                    tintindex=tintindex,
                ))
    return part


def _layer_keys(textures: dict) -> list[str]:
    """Ordered ``layer0, layer1, ...`` keys present in the resolved textures."""
    keys = [(int(k[5:]), k) for k in textures if k.startswith("layer") and k[5:].isdigit()]
    return [k for _, k in sorted(keys)]


def bake_item_generated(resolved, pack: ResourcePack, scale: float = 1.0 / 16.0,
                        threshold: int = 0) -> BakedGeometry:
    """Extrudes a 2D (``item/generated``) item from its ``layerN`` textures."""
    geo = BakedGeometry()
    for i, key in enumerate(_layer_keys(resolved.textures)):
        tex_id = resolve_texture_var(resolved.textures.get(key), resolved.textures,
                                     _where=f" (item {key})")
        if not tex_id:
            continue
        path = pack.texture_path(tex_id)
        png = read_png_alpha(path, threshold=threshold) if path else None
        if png is None:
            continue
        w, h, rows = png
        if w <= 0 or h <= 0:
            continue
        meta = pack.load_texture_meta(tex_id)
        n_frames = animation_frame_count(meta, w, h) if meta else 1
        frame_h = h // n_frames if n_frames > 1 else h
        part = _extrude_layer(tex_id, rows, w, h, frame_h, z_pad=i * _LAYER_PAD, scale=scale,
                              tintindex=int(key[5:]))
        if part.faces:
            geo.add_part(part)               # each layer is its own weld group
    return geo


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _item_model_path(item_id: str, pack: Optional[ResourcePack] = None) -> str:
    """`apple` / `item/apple` / `create:wrench` -> a full model id (`minecraft:item/apple`).

    With a pack, a MC 1.21.4+ item definition (`assets/<ns>/items/<id>.json`) wins: its
    representative model (the gui branch of selectors) may live anywhere, not only under
    `models/item/`."""
    ns, path = split_id(item_id.strip(), "models")
    if pack is not None and not path.startswith(("item/", "block/")):
        model = _item_definition_model(pack, ns, path)
        if model:
            return model
    if not (path.startswith("item/") or path.startswith("block/")):
        path = "item/" + path
    return f"{ns}:{path}"


def _item_definition_model(pack: ResourcePack, ns: str, name: str) -> Optional[str]:
    data = pack.open_asset(ns, f"items/{name}.json")
    if not data:
        return None
    try:
        import json
        from .cit import _pick_model
        model = _pick_model(json.loads(data.decode("utf-8", "replace")).get("model"))
    except Exception:  # noqa: BLE001 — a malformed definition falls back to models/item
        return None
    if not isinstance(model, str) or not model:
        return None
    mns, mpath = split_id(model, "models")
    return f"{mns}:{mpath}"


def _definition_composite(pack: ResourcePack, ns: str, name: str) -> Optional[list]:
    """The parts of an item definition whose representative (gui) branch is a
    `minecraft:composite` — [(model id, transformation or None)] — else None. Beds are one: the
    head model plus the foot model moved a block along +Z."""
    data = pack.open_asset(ns, f"items/{name}.json")
    if not data:
        return None
    try:
        import json
        from .cit import _pick_model, _representative_child, _short
        node = json.loads(data.decode("utf-8", "replace")).get("model")
        for _ in range(16):
            if not isinstance(node, dict):
                return None
            kind = _short(node.get("type"))
            if kind == "model":
                return None
            if kind == "composite":
                break
            node = _representative_child(node)
        else:
            return None
        parts = []
        for child in node.get("models") or []:
            if not isinstance(child, dict):
                continue
            if _short(child.get("type")) == "model" and isinstance(child.get("model"), str):
                parts.append((child["model"], child.get("transformation")))
            else:
                picked = _pick_model(child)
                if isinstance(picked, str) and picked:
                    parts.append((picked, None))
        return parts if len(parts) > 1 else None
    except Exception:  # noqa: BLE001 — a malformed definition bakes as a single model
        return None


def _quat(q):
    """A JSON rotation (quaternion [x, y, z, w] or {"angle": rad, "axis": [x, y, z]}) as a
    point function."""
    import math
    if isinstance(q, dict):
        ax = q.get("axis") or [0, 1, 0]
        n = math.sqrt(sum(float(a) ** 2 for a in ax)) or 1.0
        h = float(q.get("angle", 0.0)) / 2.0
        x, y, z = (float(a) / n * math.sin(h) for a in ax)
        w = math.cos(h)
    elif isinstance(q, (list, tuple)) and len(q) == 4:
        x, y, z, w = (float(a) for a in q)
    else:
        return lambda p: p

    def rot(p):
        # v' = v + 2w(q x v) + 2 q x (q x v)
        cx = y * p[2] - z * p[1]
        cy = z * p[0] - x * p[2]
        cz = x * p[1] - y * p[0]
        cx2 = y * cz - z * cy
        cy2 = z * cx - x * cz
        cz2 = x * cy - y * cx
        return (p[0] + 2 * (w * cx + cx2), p[1] + 2 * (w * cy + cy2), p[2] + 2 * (w * cz + cz2))
    return rot


def _apply_transformation(geo: BakedGeometry, tr) -> None:
    """An item model's `transformation` (in blocks), in place: a 16-float row-major matrix or
    {translation, left_rotation, scale, right_rotation} = T * L * S * R."""
    if not tr:
        return
    if isinstance(tr, (list, tuple)) and len(tr) == 16:
        m = [float(v) for v in tr]

        def fn(p):
            return tuple(m[r * 4] * p[0] + m[r * 4 + 1] * p[1] + m[r * 4 + 2] * p[2] + m[r * 4 + 3]
                         for r in range(3))
    elif isinstance(tr, dict):
        t = [float(v) for v in (tr.get("translation") or [0, 0, 0])]
        sc = [float(v) for v in (tr.get("scale") or [1, 1, 1])]
        left, right = _quat(tr.get("left_rotation")), _quat(tr.get("right_rotation"))

        def fn(p):
            q = right(p)
            q = left((q[0] * sc[0], q[1] * sc[1], q[2] * sc[2]))
            return (q[0] + t[0], q[1] + t[1], q[2] + t[2])
    else:
        return
    for f in geo.faces:
        f.verts = [fn(v) for v in f.verts]


def _discover_item_parts(model_path: str, pack: ResourcePack) -> list[str]:
    """Sub-models shipped as direct children of the item's own folder (rare, but keeps the
    same composite behaviour blocks have). Normal items have no such folder -> empty."""
    ns, p = split_id(model_path, "models")
    return list(pack.list_models(f"{ns}:{p}"))


def _loader_kind(loader: Optional[str]) -> str:
    return (loader or "").split(":")[-1]


def _bake_item_resolved(resolved, pack: ResourcePack, scale: float, _depth: int = 0) -> BakedGeometry:
    """Bake a resolved item model: real geometry through the block engine, flat items by
    extrusion, with the item-only custom loaders unwrapped first."""
    kind = _loader_kind(resolved.loader)
    if kind in ("separate_transforms", "separate-perspective") and _depth < 4:
        # in-world (`base`) model; the `perspectives` ones are gui/hand variants
        subs = loader_submodels(resolved)
        if subs:
            key, ref = subs[0]
            return _bake_item_resolved(resolve_submodel(resolved, key, ref, pack), pack, scale,
                                       _depth + 1)
    if kind in ("fluid_container", "bucket", "dynamic_bucket"):
        # A Forge/NeoForge filled bucket: the fluid is drawn at runtime; show the bucket.
        textures = dict(resolved.textures)
        if not _layer_keys(textures):
            textures["layer0"] = textures.get("base") or "minecraft:item/bucket"
        resolved = ResolvedModel(textures=textures, elements=[])
        return bake_item_generated(resolved, pack, scale=scale)
    if resolved.elements or (resolved.loader and not is_layer_loader(resolved.loader)):
        geo = bake_resolved(resolved, pack, scale=scale)
        if geo.faces:
            return geo
        if resolved.loader and not _layer_keys(resolved.textures):
            # A Java item loader that composes its sprite from named textures (Tinkers'
            # `tconstruct:tool` head/binding/handle, `tconstruct:material`): stack them as layers.
            layers = [v for k, v in resolved.textures.items()
                      if k != "particle" and isinstance(v, str) and not v.startswith("#")]
            if layers:
                return bake_item_generated(ResolvedModel(
                    textures={f"layer{i}": t for i, t in enumerate(layers)}, elements=[]),
                    pack, scale=scale)
            return geo
        if not _layer_keys(resolved.textures):
            return geo
    return bake_item_generated(resolved, pack, scale=scale)


def _item_fallback(item_id: str, pack: ResourcePack, scale: float) -> BakedGeometry:
    """Geometry for an item whose own model draws nothing — typically `builtin/entity` items
    rendered in Java, or models whose parent is missing. Tries, in order: the block with the
    same id (block items), a GeckoLib `.geo.json` named after the item, then the plain item
    texture `<ns>:item/<name>` extruded."""
    ns, path = split_id(item_id.strip(), "models")
    name = path.split("/", 1)[1] if path.startswith(("item/", "block/")) else path
    bid = name if ns == "minecraft" else f"{ns}:{name}"
    if pack.load_blockstate(bid) is not None:
        try:
            from .blockstates import bake_block_full
            geo = bake_block_full(bid, pack, scale=scale)
            if geo.faces:
                return geo
        except Exception:  # noqa: BLE001 — a broken block model must not break the item
            pass
    try:
        from .entity_import import bake_geo_asset
        geo = bake_geo_asset(pack, bid, scale=scale, similar=True)
        if geo.faces:
            return geo
    except Exception:  # noqa: BLE001
        pass
    try:
        from .java_assets import bake_java_asset
        geo = bake_java_asset(bid, pack, scale=scale)
        if geo is not None and geo.faces:
            return geo
    except Exception:  # noqa: BLE001
        log.exception("McMax: Java model of %s failed", item_id)
    if ns == "minecraft":
        # A `minecraft:special` item drawn by an entity model of the client jar (the shield)
        try:
            from .entity import _jar_layer_geo
            from .jar_models import find_texture
            geo = _jar_layer_geo(pack, f"{name}#main", find_texture(pack, name), None, scale)
            if geo is not None and geo.faces:
                return geo
        except Exception:  # noqa: BLE001
            pass
    tex = f"{ns}:item/{name}"
    p = pack.texture_path(tex)
    if p and os.path.isfile(p):
        return bake_item_generated(ResolvedModel(textures={"layer0": tex}, elements=[]), pack,
                                   scale=scale)
    geo = _override_geometry(ns, name, pack, scale)
    if geo.faces:
        return geo
    geo = _variant_model_geometry(ns, name, pack, scale)
    if geo.faces:
        return geo
    return _particle_item_geometry(ns, name, pack, scale)


def _override_geometry(ns: str, name: str, pack: ResourcePack, scale: float) -> BakedGeometry:
    """An item whose own model draws nothing but whose overrides do (Supplementaries'
    speedometer: a base texture that does not exist, one model per speed): the first override
    model that draws something."""
    try:
        data = pack.load_model(f"{ns}:item/{name}")
    except Exception:  # noqa: BLE001
        data = None
    for override in (data or {}).get("overrides") or []:
        mid = override.get("model") if isinstance(override, dict) else None
        if not isinstance(mid, str) or split_id(mid, "models")[1] == f"item/{name}":
            continue
        try:
            geo = _bake_item_resolved(resolve_model(mid, pack), pack, scale)
        except (FileNotFoundError, RecursionError):
            continue
        if geo.faces:
            return geo
    return BakedGeometry()


def _variant_model_geometry(ns: str, name: str, pack: ResourcePack,
                            scale: float) -> BakedGeometry:
    """An item drawn in Java from models of its own named after it.

    Item models next to it are states it picks one of (Iron's Spells' `affinity_ring` ->
    `affinity_ring_fire`, ...; a staff's `_haft`): the first that draws something stands for
    it. Models kept in a folder of the mod's own are the pieces the renderer layers
    (Supplementaries' `special_models/item/altimeter_template` + `_overlay`): all of them."""
    for mid in pack.list_models(f"{ns}:item"):
        leaf = split_id(mid, "models")[1].rsplit("/", 1)[-1]
        if not leaf.startswith(name + "_"):
            continue
        try:
            geo = _bake_item_resolved(resolve_model(mid, pack), pack, scale)
        except (FileNotFoundError, RecursionError):
            continue
        if geo.faces:
            return geo
    geo = BakedGeometry()
    try:
        found = sorted(rel for n, rel in pack.list_assets(".json", ("models/",))
                       if n == ns and not rel.startswith(("models/item/", "models/block/"))
                       and rel.rsplit("/", 1)[-1].startswith(name + "_"))
    except Exception:  # noqa: BLE001
        found = []
    for rel in found:
        mid = f"{ns}:{rel[len('models/'):-len('.json')]}"
        try:
            part = _bake_item_resolved(resolve_model(mid, pack), pack, scale)
        except (FileNotFoundError, RecursionError):
            continue
        if part.faces:
            geo.add_part(part)
    return geo


def _particle_item_geometry(ns: str, name: str, pack: ResourcePack,
                            scale: float) -> BakedGeometry:
    """Last resort for an item drawn in Java: its model's particle texture, when that is an
    item texture (Alex's Mobs' shattered carver keeps the carver's icon as its particle)."""
    try:
        tex = resolve_model(f"{ns}:item/{name}", pack).textures.get("particle")
    except (FileNotFoundError, RecursionError):
        return BakedGeometry()
    if not isinstance(tex, str) or tex.startswith("#"):
        return BakedGeometry()
    tns, tpath = split_id(tex, "textures")
    if not tpath.startswith(("item/", "items/")):
        return BakedGeometry()
    p = pack.texture_path(f"{tns}:{tpath}")
    if not p or not os.path.isfile(p):
        return BakedGeometry()
    return bake_item_generated(ResolvedModel(textures={"layer0": f"{tns}:{tpath}"},
                                             elements=[]), pack, scale=scale)


def bake_item(item_id: str, pack: ResourcePack, scale: float = 1.0 / 16.0,
              include_parts: bool = True, model_override: Optional[str] = None) -> BakedGeometry:
    """Bakes an item by name (`apple`, `item/apple`, `create:wrench`) into geometry.

    If the resolved model has real geometry (its own elements, a block parent, or a custom
    loader) it is baked with the block engine — welding and composite parts included.
    Otherwise it is a flat item and gets pixel-by-pixel extrusion of its layer textures.
    Item-only loaders are unwrapped (separate_transforms -> its base model, fluid containers ->
    the bucket). When that still draws nothing (`builtin/entity`, a missing parent) the item
    falls back to the block of the same id or its plain item texture.

    model_override: a model id to bake instead of the item's own (a CIT `model=` state).
    """
    if model_override is None:
        ns, path = split_id(item_id.strip(), "models")
        parts = (_definition_composite(pack, ns, path)
                 if not path.startswith(("item/", "block/")) else None)
        if parts:
            geo = BakedGeometry()
            for mid, tr in parts:
                try:
                    part = _bake_item_resolved(resolve_model(mid, pack), pack, scale)
                except FileNotFoundError:
                    continue
                _apply_transformation(part, tr)
                geo.add_part(part)
            if geo.faces:
                return geo
    model_path = model_override or _item_model_path(item_id, pack)
    try:
        resolved = resolve_model(model_path, pack)
    except FileNotFoundError:
        if model_override:
            raise
        resolved = None
    geo = BakedGeometry()
    if resolved is not None:
        geo = _bake_item_resolved(resolved, pack, scale)
        if geo.faces and include_parts and (resolved.elements or resolved.loader):
            for mid in _discover_item_parts(model_path, pack):
                if mid != model_path:
                    try:
                        geo.add_part(bake_block(mid, pack, scale=scale))
                    except FileNotFoundError:
                        pass
    if not geo.faces and model_override is None:
        fallback = _item_fallback(item_id, pack, scale)
        if fallback.faces:
            return fallback
    if resolved is None and not geo.faces:
        raise FileNotFoundError(f"Model not found: {model_path}")
    return geo
