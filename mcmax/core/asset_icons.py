# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Preview icons for the asset lists: the texture that stands for a block, an item or an entity,
and the square icon made from it.

  * a block shows its default state's model texture (`particle` first), an item its `layer0`,
    an entity its skin;
  * an animated strip shows a frame from the middle of the animation, not the whole strip;
  * a texture that is not square (a 64x32 skin, a 2x1 painting) is centered on a transparent
    square instead of being stretched;
  * scaling uses nearest sampling, so pixel art stays sharp.

Pure Python (stdlib only: a PNG decoder via ``zlib``); the add-on turns `icon_pixels` into
Blender previews.
"""

from __future__ import annotations

import logging
import os
import struct
import zlib
from typing import Optional

from .item_model import _CHANNELS, _pixel_index, _unfilter
from .mc_model import (
    ResourcePack, animation_frame_count, resolve_model, resolve_texture_var, split_id,
)

log = logging.getLogger("mcmax")

# Texture variables that best stand for a model, most telling first.
_BLOCK_VARS = ("particle", "all", "side", "texture", "top", "front", "cross", "plant", "end")
_ITEM_VARS = ("layer0",) + _BLOCK_VARS


# ---------------------------------------------------------------------------
# which texture
# ---------------------------------------------------------------------------

def _exists(pack: ResourcePack, tex: Optional[str]) -> bool:
    if not tex:
        return False
    try:
        path = pack.texture_path(tex)
    except Exception:  # noqa: BLE001 — a broken source just has no icon
        return False
    return bool(path) and os.path.isfile(path)


def model_texture(pack: ResourcePack, model_id: str, prefer=_BLOCK_VARS) -> Optional[str]:
    """The existing texture a model is best shown by: the variables in `prefer` first, then the
    others in name order. None when the model is missing or has no texture on disk."""
    try:
        resolved = resolve_model(model_id, pack)
    except (FileNotFoundError, RecursionError, ValueError):
        return None
    textures = resolved.textures
    keys = [k for k in prefer if k in textures] + sorted(k for k in textures if k not in prefer)
    for key in keys:
        tex = resolve_texture_var(textures.get(key), textures)
        if _exists(pack, tex):
            return tex
    for el in resolved.elements:                     # entity-style elements name a texture
        tex = resolve_texture_var(el.get("texture"), textures) if isinstance(el, dict) else None
        if _exists(pack, tex):
            return tex
    return None


def block_texture(pack: ResourcePack, block_id: str) -> Optional[str]:
    """Texture of a block's default state (`glass`, `oak_stairs[facing=east]`,
    `create:deployer`, a direct model path `block/stone`)."""
    from .blockstates import _resolve_blockstate, default_props, parse_block_id, select_applies
    name, props = parse_block_id(block_id)
    if not name:
        return None
    bs = _resolve_blockstate(name, pack)
    if bs is not None:
        for ap in select_applies(bs, props or default_props(bs)):
            model = ap.get("model") if isinstance(ap, dict) else None
            tex = model_texture(pack, model) if model else None
            if tex:
                return tex
    ns, path = split_id(name, "models")
    base = path.rsplit("/", 1)[-1]
    candidates = [f"{ns}:{path}"] if "/" in path else []
    candidates.append(f"{ns}:block/{base}")
    for model in candidates:
        tex = model_texture(pack, model)
        if tex:
            return tex
    tex = f"{ns}:block/{base}"
    return tex if _exists(pack, tex) else None


def item_texture(pack: ResourcePack, item_id: str) -> Optional[str]:
    """Texture of an item: its model's `layer0` (or the block texture of a block item), else
    the plain `item/<name>` texture, else the block of the same id."""
    from .item_model import _item_model_path
    tex = model_texture(pack, _item_model_path(item_id, pack), _ITEM_VARS)
    if tex:
        return tex
    ns, path = split_id(item_id.strip(), "models")
    name = path.split("/", 1)[1] if path.startswith(("item/", "block/")) else path
    for cand in (f"{ns}:item/{name}", f"{ns}:block/{name}"):
        if _exists(pack, cand):
            return cand
    return block_texture(pack, name if ns == "minecraft" else f"{ns}:{name}")


def _built_texture(built) -> Optional[str]:
    """First texture of a built-in entity's build result (a ResolvedModel or BakedGeometry)."""
    faces = getattr(built, "faces", None)
    if faces is not None:
        return next((f.texture for f in faces if f.texture), None)
    textures = getattr(built, "textures", {}) or {}
    for el in getattr(built, "elements", []) or []:
        tex = resolve_texture_var(el.get("texture"), textures) if isinstance(el, dict) else None
        if tex:
            return tex
    for value in textures.values():
        tex = resolve_texture_var(value, textures)
        if tex:
            return tex
    return None


class IconTextures:
    """Texture lookups for one source stack; the scans shared by many entities run once."""

    def __init__(self, pack: ResourcePack, cache_dir: Optional[str] = None):
        self.pack = pack
        self.cache_dir = cache_dir
        self._jar_index = None
        self._entity_index = None
        self._templates = False

    def texture(self, kind: str, asset_id: str) -> Optional[str]:
        """Texture id for a "BLOCK", "ITEM" or "ENTITY" list entry, or None."""
        asset_id = asset_id.strip()
        if not asset_id:
            return None
        if kind == "BLOCK":
            return block_texture(self.pack, asset_id)
        if kind == "ITEM":
            return item_texture(self.pack, asset_id)
        if kind == "ENTITY":
            tex = self._entity_texture(asset_id)
            return tex if _exists(self.pack, tex) else None
        return None

    def _entity_texture(self, entity_id: str) -> Optional[str]:
        from . import cem_templates, entity, entity_import, jar_models
        from .builtins import find_entity_texture, index_entity_textures
        pack = self.pack
        if entity_id.startswith(jar_models.JAR_PREFIX):
            if self._jar_index is None:
                self._jar_index = jar_models.texture_index(pack)
            return jar_models.find_texture(pack, entity_id[len(jar_models.JAR_PREFIX):],
                                           self._jar_index)
        if entity_id.startswith(cem_templates.TEMPLATE_PREFIX):
            eid = entity_id[len(cem_templates.TEMPLATE_PREFIX):]
            if self._templates is False:
                self._templates = cem_templates.load_raw(self.cache_dir) if self.cache_dir else None
            model = cem_templates.template_model(self._templates, eid) if self._templates else None
            if self._entity_index is None:
                self._entity_index = index_entity_textures(pack)
            extra = [model.texture] if model is not None and model.texture else []
            return find_entity_texture(pack, eid, extra, index=self._entity_index)
        if entity_id.startswith(entity_import.IMPORT_PREFIX):
            try:
                _, kind, ns, rel = entity_id.split(":", 3)
            except ValueError:
                return None
            if kind == "model":
                return model_texture(pack, f"{ns}:{rel[len('models/'):-len('.json')]}")
            model = entity_import._parse_asset(pack, ns, rel, kind)
            if model is None:
                return None
            return entity_import._import_texture(pack, model, ns, entity_import._name_from_rel(rel))
        spec = entity.ENTITY_REGISTRY.get(entity_id)
        if spec is None:
            return None
        built, _rotation = spec.build(pack, None)
        return _built_texture(built)


# ---------------------------------------------------------------------------
# which pixels
# ---------------------------------------------------------------------------

def icon_frame(width: int, height: int, meta: Optional[dict] = None) -> tuple:
    """(x, y, w, h) of the part of a texture an icon shows, y from the top: a frame from the
    middle of an animation (an `.mcmeta` animation, or a vertical strip of square frames), else
    the whole texture."""
    if width <= 0 or height <= 0:
        return 0, 0, max(width, 0), max(height, 0)
    anim = (meta or {}).get("animation") if isinstance(meta, dict) else None
    if isinstance(anim, dict):
        try:
            fw = int(anim.get("width", 0) or 0)
            fh = int(anim.get("height", 0) or 0)
        except (TypeError, ValueError):
            fw = fh = 0
        if not fw and not fh:                        # the game's default: square frames
            fw = fh = min(width, height)
        fw = min(fw or width, width)
        fh = min(fh or height, height)
    elif height > width and height % width == 0:
        fw = fh = width
    else:
        return 0, 0, width, height
    cols, rows = max(1, width // fw), max(1, height // fh)
    index = (cols * rows) // 2
    return (index % cols) * fw, (index // cols) * fh, fw, fh


def png_size(path: str) -> tuple:
    """(width, height) read from a PNG's IHDR, without decoding the image. (0, 0) when the
    file is missing or is not a PNG."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return 0, 0
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return 0, 0
    return struct.unpack(">II", head[16:24])


def texture_frames(pack: ResourcePack, tex_id: str) -> int:
    """How many animation frames a texture really holds: its `.mcmeta` animation applied to
    the PNG's own size. 1 for a still texture — and also for one whose `.mcmeta` describes
    no animation, since having the file is not the same as having frames."""
    if not tex_id:
        return 1
    try:
        meta = pack.load_texture_meta(tex_id)
        if not isinstance(meta, dict) or meta.get("animation") is None:
            return 1
        path = pack.texture_path(tex_id)
    except Exception:  # noqa: BLE001 — a broken source simply has no animation
        return 1
    if not path or not os.path.isfile(path):
        return 1
    w, h = png_size(path)
    return animation_frame_count(meta, w, h)


def icon_sample_map(frame_w: int, frame_h: int, size: int) -> list:
    """For each pixel of a size x size icon (row 0 at the top, left to right), the (x, y) pixel
    of the frame it shows, or None for the transparent margin around a frame that is not
    square. The frame is centered on a square and scaled by nearest sampling."""
    side = max(frame_w, frame_h, 1)
    ox, oy = (side - frame_w) // 2, (side - frame_h) // 2
    out = []
    for ty in range(size):
        sy = ty * side // size - oy
        for tx in range(size):
            sx = tx * side // size - ox
            out.append((sx, sy) if 0 <= sx < frame_w and 0 <= sy < frame_h else None)
    return out


def read_png_rgba(data: bytes, max_rows: Optional[int] = None):
    """(width, height, rows) of a PNG, where rows[r] holds row r (from the top) as RGBA bytes.
    Only the first `max_rows` rows are decoded when given — an icon needs rows down to its
    frame, not a whole animation strip. None for anything but a non-interlaced PNG of colour
    type 0/2/3/4/6."""
    if not data or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    width = height = bitdepth = colortype = interlace = 0
    idat = bytearray()
    palette = b""
    trns = b""
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        cdata = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR" and length >= 13:
            width, height, bitdepth, colortype, _c, _f, interlace = struct.unpack(
                ">IIBBBBB", cdata[:13])
        elif ctype == b"PLTE":
            palette = bytes(cdata)
        elif ctype == b"tRNS":
            trns = bytes(cdata)
        elif ctype == b"IDAT":
            idat += cdata
        elif ctype == b"IEND":
            break
    if not width or not height or interlace != 0 or colortype not in _CHANNELS:
        return None

    channels = _CHANNELS[colortype]
    bits_per_pixel = channels * bitdepth
    bpp = max(1, bits_per_pixel // 8)
    rowbytes = (width * bits_per_pixel + 7) // 8
    wanted = height if max_rows is None else max(0, min(height, max_rows))
    try:
        raw = zlib.decompressobj().decompress(bytes(idat), (rowbytes + 1) * wanted)
    except zlib.error:
        return None
    if len(raw) < (rowbytes + 1) * wanted:
        return None

    if colortype == 3:
        n = len(palette) // 3
        tables = [bytes(palette[i * 3 + ch] if i < n else 0 for i in range(256)) for ch in range(3)]
        tables.append(bytes(trns[i] if i < len(trns) else 255 for i in range(256)))

    prev = bytes(rowbytes)
    rows = []
    off = 0
    for _ in range(wanted):
        ftype = raw[off]
        line = bytearray(raw[off + 1:off + 1 + rowbytes])
        off += rowbytes + 1
        _unfilter(ftype, line, prev, bpp)
        prev = line
        out = bytearray(width * 4)
        if bitdepth == 16:
            src = line[0::2]                         # high bytes of each sample
        else:
            src = line
        if colortype == 6:
            out[:] = src[:width * 4]
        elif colortype == 2:
            for ch in range(3):
                out[ch::4] = src[ch:width * 3:3]
            out[3::4] = b"\xff" * width
            if len(trns) >= 6 and bitdepth == 8:
                key = bytes((trns[1], trns[3], trns[5]))
                for c in range(width):
                    if src[c * 3:c * 3 + 3] == key:
                        out[c * 4 + 3] = 0
        elif colortype == 4:
            grey = src[0:width * 2:2]
            out[0::4] = out[1::4] = out[2::4] = grey
            out[3::4] = src[1:width * 2:2]
        else:
            if bitdepth == 8 or bitdepth == 16:
                idx = bytes(src[:width])
            else:
                idx = bytes(_pixel_index(line, c, bitdepth) for c in range(width))
            if colortype == 3:
                for ch in range(4):
                    out[ch::4] = idx.translate(tables[ch])
            else:                                    # greyscale
                scale = 255 // ((1 << bitdepth) - 1) if bitdepth < 8 else 1
                grey = bytes(min(255, v * scale) for v in idx) if scale != 1 else idx
                out[0::4] = out[1::4] = out[2::4] = grey
                out[3::4] = b"\xff" * width
                if len(trns) >= 2:
                    key = trns[1] if bitdepth >= 8 else trns[1] & ((1 << bitdepth) - 1)
                    for c in range(width):
                        if idx[c] == key:
                            out[c * 4 + 3] = 0
        rows.append(out)
    return width, height, rows


def icon_pixels(data: bytes, meta: Optional[dict], size: int,
                frames: bool = True) -> Optional[list]:
    """Pixels of a size x size icon for PNG bytes, as floats 0..1 in RGBA order with the bottom
    row first (Blender's image order). frames=False shows the whole picture even when it looks
    like an animation strip (a tall mod logo). None when the PNG cannot be read."""
    head = read_png_rgba(data, max_rows=0)
    if head is None:
        return None
    width, height, _rows = head
    x, y, fw, fh = icon_frame(width, height, meta) if frames else (0, 0, width, height)
    png = read_png_rgba(data, max_rows=y + fh)
    if png is None or fw <= 0 or fh <= 0:
        return None
    rows = png[2]
    samples = icon_sample_map(fw, fh, size)
    out = [0.0] * (size * size * 4)
    inv = 1.0 / 255.0
    for i, sample in enumerate(samples):
        if sample is None:
            continue
        row = rows[y + sample[1]]
        px = (x + sample[0]) * 4
        ty, tx = divmod(i, size)
        o = ((size - 1 - ty) * size + tx) * 4
        out[o] = row[px] * inv
        out[o + 1] = row[px + 1] * inv
        out[o + 2] = row[px + 2] * inv
        out[o + 3] = row[px + 3] * inv
    return out
