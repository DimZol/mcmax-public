# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Tint colors of tinted faces (`tintindex` in a model), following the game's own logic.

A model face with a `tintindex` is multiplied by a color the game computes in code. Blocks
(`net.minecraft.client.color.block.BlockColors.createDefault`) register, per block, a LIST of
tint sources indexed by `tintindex`:

  * biome colors: grass (grass blocks, short/tall grass, ferns, bushes, sugar cane, the stems of
    pink petals / wildflowers), foliage (oak/jungle/acacia/dark oak/mangrove leaves, vines),
    dry foliage (leaf litter) and water (water cauldron);
  * constants: spruce and birch leaves, lily pad, attached melon/pumpkin stems;
  * block-state colors: redstone wire (power), melon/pumpkin stems (age);
  * `-1` (white) — no tint, e.g. layer 0 of pink petals or the water block (its tint only
    colors particles).

A block without a registered source is not tinted at all. The four biome colors are what the
user picks (a biome preset, then edits); everything else is fixed game logic.

The block -> sources table is read from the installed client jar when it is unobfuscated
(Minecraft 26.1+): the `createDefault` bytecode is a flat sequence of
`register(List.of(<sources>), <blocks>...)` calls, walked here symbolically. Older jars use the
built-in table (taken from 26.3). Mod blocks register colors in their own code, which cannot be
read, so they get a name heuristic (leaves/vines -> foliage, water -> water, else grass).

Items use their item definition's `tints` (1.21.4+: constant, grass, dye, potion...); without one
a block item takes the block's in-hand color (`BlockTintSource.color`).

Biome presets come from the biome JSONs of the game jar (and mod jars) —
`data/<ns>/worldgen/biome/*.json` — and the colormaps of the resource packs
(`textures/colormap/{grass,foliage,dry_foliage}.png`), exactly as `Biome.getGrassColor` /
`getFoliageColor` / `getDryFoliageColor` / `getWaterColor` compute them. A jar without biome
JSONs (before 1.19.3) uses the built-in biome data below with the packs' colormaps.

Pure Python (stdlib only) — no bpy.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import struct
import zipfile
from dataclasses import dataclass
from typing import Callable, Optional

from .mc_model import ResourcePack

log = logging.getLogger("mcmax")

GRASS = "grass"
FOLIAGE = "foliage"
DRY_FOLIAGE = "dry_foliage"
WATER = "water"
BIOME_KINDS = (GRASS, FOLIAGE, DRY_FOLIAGE, WATER)

KIND_LABELS = {GRASS: "Grass Tint", FOLIAGE: "Foliage Tint", DRY_FOLIAGE: "Dry Foliage Tint",
               WATER: "Water Tint", "constant": "Tint", "redstone": "Redstone Tint",
               "stem": "Stem Tint"}

WHITE = -1
# net.minecraft.world.level.FoliageColor / DryFoliageColor
FOLIAGE_EVERGREEN = 0x619961
FOLIAGE_BIRCH = 0x80A755
FOLIAGE_DEFAULT = 0x48B518
FOLIAGE_DRY_DEFAULT = 0x5E3B32
# The default water color of every biome that does not change it (plains).
WATER_DEFAULT = 0x3F76E4
# GrassColorModifier: swamp picks one of two colors by a noise (the second is the common one,
# the first shows in patches); dark forest blends the base color toward a dark green.
SWAMP_GRASS_PATCH = 0x4C763C
SWAMP_GRASS = 0x6A7039


@dataclass(frozen=True)
class TintSource:
    """One entry of a block's tint list (`BlockTintSource`).

    kind  — a BIOME_KINDS entry, "constant", "redstone" (by `power`) or "stem" (by `age`);
    hand  — the in-hand/inventory color (`color()`): an RGB int, WHITE, or None for the grass
            colormap's default (temperature 0.5, downfall 1.0);
    world — the in-world color of a constant (`colorInWorld`)."""
    kind: str
    hand: Optional[int] = WHITE
    world: int = WHITE


def constant(hand: int, world: Optional[int] = None) -> TintSource:
    return TintSource("constant", hand, hand if world is None else world)


BLANK = constant(WHITE)

# BlockTintSources factory method -> source.
_NAMED = {
    "grass": TintSource(GRASS, None),
    "doubleTallGrass": TintSource(GRASS, None),
    "grassBlock": TintSource(GRASS, None),
    "sugarCane": TintSource(GRASS, WHITE),
    "foliage": TintSource(FOLIAGE, FOLIAGE_DEFAULT),
    "dryFoliage": TintSource(DRY_FOLIAGE, FOLIAGE_DRY_DEFAULT),
    "water": TintSource(WATER, WHITE),
    "waterParticles": BLANK,      # water / bubble column: the tint only colors particles
    "redstone": TintSource("redstone"),
    "stem": TintSource("stem"),
}

# BlockColors.createDefault of Minecraft 26.3 — used when the jar cannot be read (obfuscated).
# `grass` / `sugar_cane` / `lily_pad` also cover the pre-1.20.3 id of short grass.
_FALLBACK_TABLE: dict = {}


def _fallback_register(sources, *blocks):
    for b in blocks:
        _FALLBACK_TABLE[b] = tuple(sources)


_fallback_register([_NAMED["doubleTallGrass"]], "large_fern", "tall_grass")
_fallback_register([_NAMED["grass"]], "fern", "short_grass", "grass", "potted_fern", "bush")
_fallback_register([_NAMED["grassBlock"]], "grass_block")
_fallback_register([BLANK, _NAMED["grass"]], "pink_petals", "wildflowers")
_fallback_register([constant(FOLIAGE_EVERGREEN)], "spruce_leaves")
_fallback_register([constant(FOLIAGE_BIRCH)], "birch_leaves")
_fallback_register([_NAMED["foliage"]], "oak_leaves", "jungle_leaves", "acacia_leaves",
                   "dark_oak_leaves", "vine", "mangrove_leaves")
_fallback_register([_NAMED["dryFoliage"]], "leaf_litter")
_fallback_register([_NAMED["water"]], "water_cauldron")
_fallback_register([BLANK], "water", "bubble_column")
_fallback_register([_NAMED["redstone"]], "redstone_wire")
_fallback_register([_NAMED["sugarCane"]], "sugar_cane")
_fallback_register([constant(0xE0C71C)], "attached_melon_stem", "attached_pumpkin_stem")
_fallback_register([_NAMED["stem"]], "melon_stem", "pumpkin_stem")
_fallback_register([constant(0x71C35C, 0x208030)], "lily_pad")


# ---------------------------------------------------------------------------
# block -> sources, read from the jar
# ---------------------------------------------------------------------------

_BLOCK_COLORS = "net/minecraft/client/color/block/BlockColors"
_TINT_SOURCES = "net/minecraft/client/color/block/BlockTintSources"
_BLOCKS = "net/minecraft/world/level/block/Blocks"
_TABLE_MEMO: dict = {}


def _u32(v: int) -> int:
    return v & 0xFFFFFFFF


def _rgb(v: int) -> int:
    return v & 0xFFFFFF if v != WHITE else WHITE


def _source_from_call(name: str, args: list) -> Optional[TintSource]:
    if name == "constant" and args and all(isinstance(a, int) for a in args):
        return constant(_rgb(args[0]), _rgb(args[-1]))
    if name in _NAMED:
        return _NAMED[name]
    low = name.lower()                    # an unknown future source: best guess by its name
    if "dry" in low:
        return TintSource(DRY_FOLIAGE, FOLIAGE_DRY_DEFAULT)
    if "foliage" in low or "leaves" in low:
        return TintSource(FOLIAGE, FOLIAGE_DEFAULT)
    if "water" in low:
        return TintSource(WATER, WHITE)
    if "grass" in low:
        return TintSource(GRASS, None)
    return None


def _scan_create_default(cls) -> Optional[dict]:
    """Walk `BlockColors.createDefault` symbolically: every `register(List, Block[])` call adds
    its blocks with the list of sources on the stack. None when the code has anything this
    small stack machine does not know (the caller falls back to the built-in table)."""
    from .jvm_class import decode, parse_method_desc

    m = cls.method("createDefault")
    if m is None or m.code is None:
        return None
    blank = BLANK
    stack: list = []
    table: dict = {}
    for pc, (op, arg, _nxt) in sorted(decode(m.code).items()):
        if 0x02 <= op <= 0x08:                         # iconst_m1 .. iconst_5
            stack.append(op - 0x03)
        elif op in (0x10, 0x11):                       # bipush / sipush
            stack.append(arg)
        elif op in (0x12, 0x13):                       # ldc / ldc_w
            stack.append(cls.constant(arg))
        elif op == 0xbb:                               # new
            stack.append(("new", cls.class_name(arg)))
        elif op == 0x59:                               # dup
            if not stack:
                return None
            stack.append(stack[-1])
        elif op in (0x19, 0x2a, 0x2b, 0x2c, 0x2d):     # aload
            stack.append(("local",))
        elif op in (0x3a, 0x4b, 0x4c, 0x4d, 0x4e, 0x57):   # astore / pop
            if not stack:
                return None
            stack.pop()
        elif op == 0xc0:                               # checkcast
            pass
        elif op == 0xbd:                               # anewarray
            n = stack.pop() if stack else None
            if not isinstance(n, int):
                return None
            stack.append([None] * n)
        elif op == 0x53:                               # aastore
            if len(stack) < 3:
                return None
            val, idx, arr = stack.pop(), stack.pop(), stack.pop()
            if not isinstance(arr, list) or not isinstance(idx, int) or idx >= len(arr):
                return None
            arr[idx] = val
        elif op == 0xb2:                               # getstatic
            ref = cls.member(arg)
            if ref.owner == _BLOCKS:
                stack.append(("block", ref.name.lower()))
            elif ref.name == "BLANK_LAYER":
                stack.append(blank)
            else:
                stack.append(("static", ref.name))
        elif op in (0xb6, 0xb7, 0xb8, 0xb9):           # invoke*
            ref = cls.member(arg)
            params, ret = parse_method_desc(ref.desc)
            if len(stack) < len(params) + (0 if op == 0xb8 else 1):
                return None
            args = [stack.pop() for _ in params][::-1]
            if op != 0xb8:
                stack.pop()                            # the receiver
            if ref.owner == _TINT_SOURCES:
                src = _source_from_call(ref.name, args)
                if src is None:
                    return None
                stack.append(src)
            elif ref.owner == "java/util/List" and ref.name == "of":
                items = args[0] if len(args) == 1 and isinstance(args[0], list) \
                    and params[0].startswith("[") else args
                stack.append(("list", tuple(items)))
            elif ref.name == "register" and ref.owner == _BLOCK_COLORS:
                sources, blocks = args[0], args[-1]
                if not (isinstance(sources, tuple) and sources[0] == "list"
                        and isinstance(blocks, list)):
                    return None
                if not all(isinstance(s, TintSource) for s in sources[1]):
                    return None
                for b in blocks:
                    if isinstance(b, tuple) and b[0] == "block":
                        table[b[1]] = sources[1]
            elif ref.name == "<init>":
                pass
            elif ret != "V":
                stack.append(("value", ref.name))
        elif op in (0xb0, 0xb1):                       # areturn / return
            break
        else:
            return None
    return table or None


def _read_jar_table(jar_path: str) -> Optional[dict]:
    from .jvm_class import parse_class
    try:
        with zipfile.ZipFile(jar_path) as z:
            data = z.read(_BLOCK_COLORS + ".class")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    try:
        return _scan_create_default(parse_class(data))
    except Exception as e:  # noqa: BLE001 — an unexpected class layout falls back to the table
        log.debug("McMax: BlockColors scan failed: %s", e)
        return None


def _leaf_packs(pack: ResourcePack) -> list:
    out, stack = [], [pack]
    while stack:
        p = stack.pop(0)
        subs = getattr(p, "packs", None)
        if subs:
            stack[0:0] = list(subs)
        elif p is not None:
            out.append(p)
    return out


def block_tint_table(pack: Optional[ResourcePack]) -> dict:
    """{block name (vanilla, no namespace): (TintSource, ...)} of the game in `pack`."""
    if pack is not None:
        from .jar_models import find_client_jar, _stat_key
        jar = find_client_jar(pack)
        key = _stat_key(jar) if jar else None
        if key is not None:
            if key not in _TABLE_MEMO:
                _TABLE_MEMO[key] = _read_jar_table(jar)
            if _TABLE_MEMO[key]:
                return _TABLE_MEMO[key]
    return _FALLBACK_TABLE


def _guess_sources(name: str) -> tuple:
    """Sources of a block the table does not know (a mod block): its color handler is Java code,
    so guess from the name."""
    low = name.lower()
    if "leaf_litter" in low or "dry_" in low and "leaves" in low:
        return (_NAMED["dryFoliage"],)
    if "leaves" in low or "leaf" in low or "vine" in low or "foliage" in low or "hedge" in low:
        return (_NAMED["foliage"],)
    if "water" in low:
        return (_NAMED["water"],)
    return (_NAMED["grass"],)


def block_sources(block_name: str, pack: Optional[ResourcePack]) -> tuple:
    """The tint list of a block id (`oak_leaves`, `minecraft:vine`, `create:x`)."""
    ns, _, path = block_name.rpartition(":")
    ns = ns or "minecraft"
    table = block_tint_table(pack)
    if ns == "minecraft" and path in table:
        return table[path]
    if ns == "minecraft" and path in _FALLBACK_TABLE:
        return _FALLBACK_TABLE[path]
    if ns == "minecraft":
        # The game colors only the blocks BlockColors registers: a vanilla block missing from
        # the table is untinted even when its model has a tintindex (cherry / pale oak / azalea
        # leaves share the tinted `block/leaves` template, potted flowers a tinted cross).
        return ()
    return _guess_sources(path)


# ---------------------------------------------------------------------------
# computed colors
# ---------------------------------------------------------------------------

def _f32(v: float) -> float:
    return struct.unpack("<f", struct.pack("<f", v))[0]


def redstone_color(power: int) -> int:
    """RedStoneWireBlock.getColorForPower (float math as in Java)."""
    f = _f32(power / 15.0)
    r = _f32(_f32(f * _f32(0.6)) + (_f32(0.4) if f > 0 else _f32(0.3)))
    g = min(1.0, max(0.0, _f32(_f32(_f32(f * f) * _f32(0.7)) - 0.5)))
    b = min(1.0, max(0.0, _f32(_f32(_f32(f * f) * _f32(0.6)) - _f32(0.7))))

    def ch(v):
        return max(0, min(255, math.floor(_f32(v * 255.0))))
    return (ch(r) << 16) | (ch(g) << 8) | ch(b)


def stem_color(age: int) -> int:
    """BlockTintSources.stem: ARGB.color(age*32, 255-age*8, age*4)."""
    return ((age * 32 & 0xFF) << 16) | ((255 - age * 8) & 0xFF) << 8 | (age * 4 & 0xFF)


def _int_prop(props: dict, name: str, default: int = 0) -> int:
    try:
        return int(str(props.get(name, default)))
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# colormaps
# ---------------------------------------------------------------------------

COLORMAP_DEFAULTS = {GRASS: 0xFF00FF, FOLIAGE: FOLIAGE_DEFAULT, DRY_FOLIAGE: FOLIAGE_DRY_DEFAULT}
_COLORMAP_MEMO: dict = {}


def _decode_colormap(data: bytes) -> Optional[list]:
    from .asset_icons import read_png_rgba
    res = read_png_rgba(data)
    if res is None:
        return None
    w, h, rows = res
    out = []
    for r in range(h):
        row = rows[r]
        for c in range(w):
            i = c * 4
            out.append((row[i] << 16) | (row[i + 1] << 8) | row[i + 2])
    return out


def colormap(pack: Optional[ResourcePack], kind: str) -> Optional[list]:
    """Pixels (row-major RGB ints) of `textures/colormap/<kind>.png` from the top pack that has
    it, None when no pack has it. Cached by content."""
    if pack is None:
        return None
    try:
        data = pack.open_asset("minecraft", f"textures/colormap/{kind}.png")
    except Exception:  # noqa: BLE001
        data = None
    if not data:
        return None
    key = hashlib.sha1(data).hexdigest()
    if key not in _COLORMAP_MEMO:
        _COLORMAP_MEMO[key] = _decode_colormap(data)
    return _COLORMAP_MEMO[key]


def colormap_color(pixels: Optional[list], temperature: float, downfall: float,
                   default: int) -> int:
    """ColorMapColorUtil.get: temperature/downfall (already clamped to 0..1) -> pixel."""
    downfall *= temperature
    i = int((1.0 - temperature) * 255.0)
    j = int((1.0 - downfall) * 255.0)
    k = j << 8 | i
    if not pixels or k >= len(pixels):
        return default
    return pixels[k]


def grass_default(pack: Optional[ResourcePack]) -> int:
    """GrassColor.getDefaultColor(): the grass colormap at temperature 0.5, downfall 1.0."""
    return colormap_color(colormap(pack, GRASS), 0.5, 1.0, COLORMAP_DEFAULTS[GRASS])


# ---------------------------------------------------------------------------
# resolvers: tintindex -> color
# ---------------------------------------------------------------------------

# Colors are sRGB, as the game writes them: an int 0xRRGGBB or floats 0..1 (the panel's).
# Converting to the scene-linear space is Blender's job (its color management may be ACES).
def rgb_floats(rgb: int) -> tuple:
    """0xRRGGBB -> sRGB floats."""
    return ((rgb >> 16 & 0xFF) / 255.0, (rgb >> 8 & 0xFF) / 255.0, (rgb & 0xFF) / 255.0)


def rgb_int(color) -> int:
    """sRGB floats -> 0xRRGGBB."""
    def ch(c):
        return int(round(max(0.0, min(1.0, float(c))) * 255.0))
    return (ch(color[0]) << 16) | (ch(color[1]) << 8) | ch(color[2])


# A resolver maps a face's tintindex to (sRGB floats, node label), or None for no tint.
TintResolver = Callable[[int], Optional[tuple]]


def _pick(sources: tuple, tintindex: int) -> Optional[TintSource]:
    """BlockColors.getTintSource: index past the list -> no tint."""
    if tintindex < 0 or tintindex >= len(sources):
        return None
    return sources[tintindex]


# net.minecraft.world.item.DyeColor texture diffuse colors (banner cloth, beds' dye...).
DYE_COLORS = {
    "white": 0xF9FFFE, "orange": 0xF9801D, "magenta": 0xC74EBD, "light_blue": 0x3AB3DA,
    "yellow": 0xFED83D, "lime": 0x80C71F, "pink": 0xF38BAA, "gray": 0x474F52,
    "light_gray": 0x9D9D97, "cyan": 0x169C9C, "purple": 0x8932B8, "blue": 0x3C44AA,
    "brown": 0x835432, "green": 0x5E7C16, "red": 0xB02E26, "black": 0x1D1D21,
}
_BANNER_NAME = re.compile(r"^(?:minecraft:)?(" + "|".join(sorted(DYE_COLORS, key=len, reverse=True))
                          + r")_(?:wall_)?banner$")


def block_resolver(block_name: str, props: Optional[dict], biome_colors: dict,
                   pack: Optional[ResourcePack] = None) -> TintResolver:
    """In-world tint of a block's faces. biome_colors maps each BIOME_KINDS entry to an sRGB
    color (the panel's colors); props are the block state's properties (defaults: power 0,
    age 0 — the block's default state). A vanilla banner's cloth (tintindex 0 of the built-in
    banner) takes its dye color, as the banner renderer's base layer does."""
    from .blockstates import parse_block_id
    name, id_props = parse_block_id(block_name)
    banner = _BANNER_NAME.match(name.split("[")[0])
    if banner is not None:
        dye = DYE_COLORS[banner.group(1)]
        return lambda tintindex: (rgb_floats(dye), "Banner Color") if tintindex == 0 else None
    if name.split(":")[-1] in ("water", "bubble_column"):
        # the water fluid (built-in shape) is drawn with the biome water color
        water = biome_colors.get(WATER)
        return lambda tintindex: ((tuple(water[:3]), KIND_LABELS[WATER])
                                  if tintindex == 0 and water is not None else None)
    props = {**id_props, **(props or {})}
    sources = block_sources(name, pack)

    def resolve(tintindex: int):
        src = _pick(sources, tintindex)
        if src is None:
            return None
        if src.kind in BIOME_KINDS:
            color = biome_colors.get(src.kind)
            return (tuple(color[:3]), KIND_LABELS[src.kind]) if color is not None else None
        if src.kind == "redstone":
            rgb = redstone_color(max(0, min(15, _int_prop(props, "power"))))
        elif src.kind == "stem":
            rgb = stem_color(max(0, min(7, _int_prop(props, "age"))))
        else:
            rgb = src.world
        if rgb in (WHITE, 0xFFFFFF):
            return None
        return rgb_floats(rgb), KIND_LABELS.get(src.kind, "Tint")
    return resolve


def _json_color(v) -> Optional[int]:
    """A color as JSON writes it: an int (A)RGB, a `#rrggbb` string or a [r, g, b] float list."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v & 0xFFFFFF
    if isinstance(v, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", v.strip()):
        s = v.strip().lstrip("#")
        return int(s[-6:], 16)
    if isinstance(v, (list, tuple)) and len(v) >= 3 and all(isinstance(c, (int, float))
                                                            for c in v[:3]):
        return (int(max(0.0, min(1.0, v[0])) * 255 + 0.5) << 16
                | int(max(0.0, min(1.0, v[1])) * 255 + 0.5) << 8
                | int(max(0.0, min(1.0, v[2])) * 255 + 0.5))
    return None


# Item tint source type -> default color when the JSON has none (client/color/item/*).
_ITEM_TINT_DEFAULTS = {"firework": 0x8A8A8A, "potion": 0x385DC6, "map_color": 0x46402E}


def _item_tint_color(src, pack: Optional[ResourcePack]) -> int:
    if not isinstance(src, dict):
        return _json_color(src) if _json_color(src) is not None else WHITE
    kind = str(src.get("type", "")).split(":")[-1]
    if kind == "constant":
        c = _json_color(src.get("value"))
        return WHITE if c is None else c
    if kind == "grass":
        t = max(0.0, min(1.0, float(src.get("temperature", 0.5))))
        d = max(0.0, min(1.0, float(src.get("downfall", 1.0))))
        return colormap_color(colormap(pack, GRASS), t, d, COLORMAP_DEFAULTS[GRASS])
    c = _json_color(src.get("default"))
    if c is not None:
        return c
    return _ITEM_TINT_DEFAULTS.get(kind, WHITE)


def _find_tints(node) -> Optional[list]:
    """The `tints` list of the first plain model in an item definition (depth-first)."""
    if isinstance(node, dict):
        if isinstance(node.get("tints"), list):
            return node["tints"]
        for key in ("model", "fallback", "on_true", "on_false", "cases", "entries", "models"):
            if key in node:
                found = _find_tints(node[key])
                if found is not None:
                    return found
    elif isinstance(node, list):
        for n in node:
            found = _find_tints(n)
            if found is not None:
                return found
    return None


def item_definition_tints(item_id: str, pack: Optional[ResourcePack]) -> Optional[list]:
    """The `tints` of an item definition (`items/<id>.json`, 1.21.4+); [] for a definition
    without tints, None when the item has no definition (an older version)."""
    if pack is None:
        return None
    ns, _, name = item_id.rpartition(":")
    try:
        data = pack.open_asset(ns or "minecraft", f"items/{name}.json")
        definition = json.loads(data) if data else None
    except Exception:  # noqa: BLE001 — a broken definition just means no tints
        return None
    if not isinstance(definition, dict):
        return None
    return _find_tints(definition.get("model")) or []    # a definition without tints: none


# Items of versions before item definitions (1.21.4): ItemColors of the vanilla items that are
# not blocks — {name pattern: colors by tintindex}. Spawn eggs took per-mob colors from code.
_LEGACY_ITEM_TINTS = (
    (re.compile(r"^leather_(helmet|chestplate|leggings|boots|horse_armor)$|^wolf_armor$"),
     [0xA06540]),
    (re.compile(r"^(splash_|lingering_)?potion$|^tipped_arrow$"), [0x385DC6]),
    (re.compile(r"^firework_star$"), [WHITE, 0x8A8A8A]),
    (re.compile(r"^filled_map$"), [WHITE, 0x46402E]),
)
_PLANT_WORDS = ("leaves", "leaf", "vine", "foliage", "grass", "fern", "hedge")


def _is_spawn_egg(item_id: str, pack: Optional[ResourcePack]) -> bool:
    """A mod item drawn by the shared spawn egg template (its colors come from code)."""
    if pack is None:
        return False
    ns, _, name = item_id.rpartition(":")
    try:
        from .mc_model import resolve_model
        parents = resolve_model(f"{ns or 'minecraft'}:item/{name}", pack).parents
    except Exception:  # noqa: BLE001 - an unresolvable model is not an egg
        return False
    return any(isinstance(p, str) and p.endswith("template_spawn_egg") for p in parents)


def _legacy_item_colors(item_id: str, pack: Optional[ResourcePack]) -> list:
    ns, _, name = item_id.rpartition(":")
    ns = ns or "minecraft"
    table = block_tint_table(pack)
    if ns == "minecraft" and (name in table or name in _FALLBACK_TABLE):
        sources = table.get(name) or _FALLBACK_TABLE[name]
    elif any(w in name.lower() for w in _PLANT_WORDS):
        sources = _guess_sources(name)          # a (mod) plant block item
    else:
        if ns == "minecraft":
            for pattern, colors in _LEGACY_ITEM_TINTS:
                if pattern.match(name):
                    return list(colors)
        elif _is_spawn_egg(item_id, pack):
            from .mod_models import mod_jars
            from .spawn_eggs import egg_colors
            colors = egg_colors(item_id, mod_jars(pack))
            if colors is not None:
                return list(colors)
        return []                               # an item colored by unknown code: untinted
    colors = []
    for src in sources:
        if src.kind == "constant":
            colors.append(src.hand)
        elif src.kind == "redstone":
            colors.append(redstone_color(0))
        elif src.kind == "stem":
            colors.append(stem_color(0))
        else:
            colors.append(grass_default(pack) if src.hand is None else src.hand)
    return colors


def item_resolver(item_id: str, pack: Optional[ResourcePack] = None) -> TintResolver:
    """In-inventory tint of an item: its definition's `tints` (1.21.4+), else what ItemColors
    did before — a block item takes its block's in-hand color. A banner item (drawn by the
    built-in banner, its definition a `minecraft:banner` special model with a `color`) takes
    the dye color on its cloth like the placed banner."""
    banner = _BANNER_NAME.match(item_id.split("[")[0])
    if banner is not None:
        dye = DYE_COLORS[banner.group(1)]
        return lambda tintindex: (rgb_floats(dye), "Banner Color") if tintindex == 0 else None
    tints = item_definition_tints(item_id, pack)
    if tints is not None:
        colors = [_item_tint_color(s, pack) for s in tints]
    else:
        colors = _legacy_item_colors(item_id, pack)

    def resolve(tintindex: int):
        if tintindex < 0 or tintindex >= len(colors) or colors[tintindex] in (WHITE, 0xFFFFFF):
            return None
        return rgb_floats(colors[tintindex]), "Item Tint"
    return resolve


# Dyed parts of mobs (sheep wool, collars, tropical fish) are tinted with a color the mob
# constructor picks; it travels in the face's tintindex as DYE_TINT_BASE + 0xRRGGBB, which no
# model's own tintindex reaches.
DYE_TINT_BASE = 1 << 24


def color_tintindex(rgb: int) -> int:
    """The tintindex that tints a face with this exact sRGB color (entity_resolver)."""
    return DYE_TINT_BASE + (rgb & 0xFFFFFF)


def sheep_color(dye: str) -> int:
    """The wool color of a sheep of a dye (Sheep.createSheepColor): white is a light grey,
    any other dye its texture color at three quarters."""
    if dye == "white":
        return 0xE6E6E6
    c = DYE_COLORS.get(dye, DYE_COLORS["white"])
    return ((int((c >> 16 & 0xFF) * 0.75) << 16) | (int((c >> 8 & 0xFF) * 0.75) << 8)
            | int((c & 0xFF) * 0.75))


def entity_resolver(biome_colors: Optional[dict] = None) -> TintResolver:
    """Tint of entity faces: a dyed part takes the color in its tintindex (color_tintindex),
    any other tinted face the grass color (an entity has no block to ask)."""
    grass = uniform_resolver(biome_colors) if biome_colors else None

    def resolve(tintindex: int):
        if tintindex >= DYE_TINT_BASE:
            return rgb_floats(tintindex - DYE_TINT_BASE), "Dye Tint"
        return grass(tintindex) if grass is not None else None
    return resolve


def uniform_resolver(biome_colors: dict, kind: str = GRASS) -> TintResolver:
    """Every tinted face gets one biome color (entities: no block to ask)."""
    color = biome_colors.get(kind)

    def resolve(tintindex: int):
        if tintindex < 0 or color is None:
            return None
        return tuple(color[:3]), KIND_LABELS[kind]
    return resolve


# ---------------------------------------------------------------------------
# biome presets
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BiomeData:
    """The color-relevant part of a biome JSON."""
    temperature: float
    downfall: float
    grass: Optional[int] = None          # effects.grass_color override
    foliage: Optional[int] = None        # effects.foliage_color
    dry_foliage: Optional[int] = None    # effects.dry_foliage_color
    water: int = WATER_DEFAULT           # effects.water_color
    modifier: str = "none"               # effects.grass_color_modifier


@dataclass(frozen=True)
class BiomePreset:
    id: str            # `minecraft:plains`
    label: str         # `Plains` (`Name (ns)` for a mod biome)
    grass: int         # sRGB ints
    foliage: int
    dry_foliage: int
    water: int

    def colors(self) -> dict:
        """{kind: sRGB floats} for the panel."""
        return {GRASS: rgb_floats(self.grass), FOLIAGE: rgb_floats(self.foliage),
                DRY_FOLIAGE: rgb_floats(self.dry_foliage), WATER: rgb_floats(self.water)}


def parse_biome(data: dict) -> Optional[BiomeData]:
    if not isinstance(data, dict):
        return None
    eff = data.get("effects") or {}
    if not isinstance(eff, dict):
        eff = {}
    try:
        temp = float(data.get("temperature", 0.5))
        down = float(data.get("downfall", 0.5))
    except (TypeError, ValueError):
        return None
    water = _json_color(eff.get("water_color"))
    if water is None:     # 26.x keeps some visuals under attributes; water stays in effects
        water = _json_color((data.get("attributes") or {}).get("minecraft:visual/water_color"))
    return BiomeData(temp, down, _json_color(eff.get("grass_color")),
                     _json_color(eff.get("foliage_color")),
                     _json_color(eff.get("dry_foliage_color")),
                     WATER_DEFAULT if water is None else water,
                     str(eff.get("grass_color_modifier", "none")).split(":")[-1])


def biome_colors(biome: BiomeData, pack: Optional[ResourcePack]) -> tuple:
    """(grass, foliage, dry_foliage, water) sRGB ints, as the Biome class computes them."""
    t = max(0.0, min(1.0, _f32(biome.temperature)))     # ClimateSettings holds floats
    d = max(0.0, min(1.0, _f32(biome.downfall)))
    if biome.grass is not None:
        grass = biome.grass
    else:
        grass = colormap_color(colormap(pack, GRASS), t, d, COLORMAP_DEFAULTS[GRASS])
    if biome.modifier == "dark_forest":
        grass = ((grass & 0xFEFEFE) + 0x28340A) >> 1
    elif biome.modifier == "swamp":
        grass = SWAMP_GRASS
    foliage = biome.foliage if biome.foliage is not None else colormap_color(
        colormap(pack, FOLIAGE), t, d, COLORMAP_DEFAULTS[FOLIAGE])
    dry_map = colormap(pack, DRY_FOLIAGE)
    if biome.dry_foliage is not None:
        dry = biome.dry_foliage
    elif dry_map is None:   # no dry colormap before 1.21.5 (and no leaf litter either)
        dry = FOLIAGE_DRY_DEFAULT
    else:
        dry = colormap_color(dry_map, t, d, COLORMAP_DEFAULTS[DRY_FOLIAGE])
    return grass & 0xFFFFFF, foliage & 0xFFFFFF, dry & 0xFFFFFF, biome.water & 0xFFFFFF


_BIOME_PATH = re.compile(r"^data/([^/]+)/worldgen/biome/(.+)\.json$")
_JAR_BIOMES_MEMO: dict = {}


def _jar_biomes(path: str) -> dict:
    """{biome id: BiomeData} of one jar/zip (memoized per file state)."""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), int(st.st_mtime), st.st_size)
    except OSError:
        return {}
    if key not in _JAR_BIOMES_MEMO:
        found = {}
        try:
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    m = _BIOME_PATH.match(n)
                    if not m:
                        continue
                    try:
                        b = parse_biome(json.loads(z.read(n)))
                    except (ValueError, KeyError):
                        b = None
                    if b is not None:
                        found[f"{m.group(1)}:{m.group(2)}"] = b
        except (OSError, zipfile.BadZipFile):
            pass
        _JAR_BIOMES_MEMO[key] = found
    return _JAR_BIOMES_MEMO[key]


def _label(biome_id: str) -> str:
    ns, _, path = biome_id.partition(":")
    name = path.rsplit("/", 1)[-1].replace("_", " ").title()
    return name if ns == "minecraft" else f"{name} ({ns})"


def pack_biomes(pack: Optional[ResourcePack]) -> dict:
    """{biome id: BiomeData} of every jar in the source stack (upper sources win); the built-in
    vanilla data when no jar has biome JSONs."""
    found: dict = {}
    if pack is not None:
        for p in reversed(_leaf_packs(pack)):
            jar = getattr(p, "jar_path", None)
            if jar:
                found.update(_jar_biomes(jar))
    if not any(k.startswith("minecraft:") for k in found):
        for k, v in FALLBACK_BIOMES.items():
            found.setdefault(k, v)
    return found


def biome_presets(pack: Optional[ResourcePack]) -> list:
    """Presets for every known biome: vanilla first, then mod biomes, each alphabetical."""
    out = []
    for bid, b in pack_biomes(pack).items():
        g, f, d, w = biome_colors(b, pack)
        out.append(BiomePreset(bid, _label(bid), g, f, d, w))
    out.sort(key=lambda p: (not p.id.startswith("minecraft:"), p.label))
    return out


# Plains with the vanilla colormaps — the colors before any source is read.
PLAINS = BiomePreset("minecraft:plains", "Plains", 0x91BD59, 0x77AB2F, 0xA37546, WATER_DEFAULT)


def default_preset(pack: Optional[ResourcePack]) -> BiomePreset:
    """Plains of the sources (the game's default biome); the vanilla plains without a pack."""
    if pack is None:
        return PLAINS
    for p in biome_presets(pack):
        if p.id == PLAINS.id:
            return p
    return PLAINS


def _b(t, d, grass=None, foliage=None, dry=None, water=WATER_DEFAULT, modifier="none"):
    return BiomeData(t, d, grass, foliage, dry, water, modifier)


# Vanilla biomes of Minecraft 26.3 (temperature, downfall, color overrides) — used with the
# packs' colormaps when the jar has no biome JSONs.
FALLBACK_BIOMES: dict = {
    "minecraft:badlands": _b(2.0, 0.0, grass=0x90814D, foliage=0x9E814D),
    "minecraft:bamboo_jungle": _b(0.95, 0.9),
    "minecraft:basalt_deltas": _b(2.0, 0.0),
    "minecraft:beach": _b(0.8, 0.4),
    "minecraft:birch_forest": _b(0.6, 0.6),
    "minecraft:cherry_grove": _b(0.5, 0.8, grass=0xB6DB61, foliage=0xB6DB61, water=0x5DB7EF),
    "minecraft:cold_ocean": _b(0.5, 0.5, water=0x3D57D6),
    "minecraft:crimson_forest": _b(2.0, 0.0),
    "minecraft:dappled_forest": _b(0.6, 0.6, grass=0xDF6827, foliage=0xE68E30, dry=0x8C3A04, water=0x375154),
    "minecraft:dark_forest": _b(0.7, 0.8, dry=0x7B5334, modifier='dark_forest'),
    "minecraft:deep_cold_ocean": _b(0.5, 0.5, water=0x3D57D6),
    "minecraft:deep_dark": _b(0.8, 0.4),
    "minecraft:deep_frozen_ocean": _b(0.5, 0.5, water=0x3938C9),
    "minecraft:deep_lukewarm_ocean": _b(0.5, 0.5, water=0x45ADF2),
    "minecraft:deep_ocean": _b(0.5, 0.5),
    "minecraft:desert": _b(2.0, 0.0),
    "minecraft:dripstone_caves": _b(0.8, 0.4),
    "minecraft:end_barrens": _b(0.5, 0.5),
    "minecraft:end_highlands": _b(0.5, 0.5),
    "minecraft:end_midlands": _b(0.5, 0.5),
    "minecraft:eroded_badlands": _b(2.0, 0.0, grass=0x90814D, foliage=0x9E814D),
    "minecraft:flower_forest": _b(0.7, 0.8),
    "minecraft:forest": _b(0.7, 0.8),
    "minecraft:frozen_ocean": _b(0.0, 0.5, water=0x3938C9),
    "minecraft:frozen_peaks": _b(-0.7, 0.9),
    "minecraft:frozen_river": _b(0.0, 0.5, water=0x3938C9),
    "minecraft:grove": _b(-0.2, 0.8),
    "minecraft:ice_spikes": _b(0.0, 0.5),
    "minecraft:jagged_peaks": _b(-0.7, 0.9),
    "minecraft:jungle": _b(0.95, 0.9),
    "minecraft:lukewarm_ocean": _b(0.5, 0.5, water=0x45ADF2),
    "minecraft:lush_caves": _b(0.5, 0.5),
    "minecraft:mangrove_swamp": _b(0.8, 0.9, foliage=0x8DB127, dry=0x7B5334, water=0x3A7A6A, modifier='swamp'),
    "minecraft:meadow": _b(0.5, 0.8, water=0x0E4ECF),
    "minecraft:mushroom_fields": _b(0.9, 1.0),
    "minecraft:nether_wastes": _b(2.0, 0.0),
    "minecraft:ocean": _b(0.5, 0.5),
    "minecraft:old_growth_birch_forest": _b(0.6, 0.6),
    "minecraft:old_growth_pine_taiga": _b(0.3, 0.8),
    "minecraft:old_growth_spruce_taiga": _b(0.25, 0.8),
    "minecraft:pale_garden": _b(0.7, 0.8, grass=0x778272, foliage=0x878D76, dry=0xA0A69C, water=0x76889D),
    "minecraft:plains": _b(0.8, 0.4),
    "minecraft:river": _b(0.5, 0.5),
    "minecraft:savanna": _b(2.0, 0.0),
    "minecraft:savanna_plateau": _b(2.0, 0.0),
    "minecraft:small_end_islands": _b(0.5, 0.5),
    "minecraft:snowy_beach": _b(0.05, 0.3, water=0x3D57D6),
    "minecraft:snowy_plains": _b(0.0, 0.5),
    "minecraft:snowy_slopes": _b(-0.3, 0.9),
    "minecraft:snowy_taiga": _b(-0.5, 0.4, water=0x3D57D6),
    "minecraft:soul_sand_valley": _b(2.0, 0.0),
    "minecraft:sparse_jungle": _b(0.95, 0.8),
    "minecraft:stony_peaks": _b(1.0, 0.3),
    "minecraft:stony_shore": _b(0.2, 0.3),
    "minecraft:sulfur_caves": _b(0.8, 0.4, grass=0xABA64F, water=0x34BF89),
    "minecraft:sunflower_plains": _b(0.8, 0.4),
    "minecraft:swamp": _b(0.8, 0.9, foliage=0x6A7039, dry=0x7B5334, water=0x617B64, modifier='swamp'),
    "minecraft:taiga": _b(0.25, 0.8),
    "minecraft:the_end": _b(0.5, 0.5),
    "minecraft:the_void": _b(0.5, 0.5),
    "minecraft:warm_ocean": _b(0.5, 0.5, water=0x43D5EE),
    "minecraft:warped_forest": _b(2.0, 0.0),
    "minecraft:windswept_forest": _b(0.2, 0.3),
    "minecraft:windswept_gravelly_hills": _b(0.2, 0.3),
    "minecraft:windswept_hills": _b(0.2, 0.3),
    "minecraft:windswept_savanna": _b(2.0, 0.0),
    "minecraft:wooded_badlands": _b(2.0, 0.0, grass=0x90814D, foliage=0x9E814D),
}
