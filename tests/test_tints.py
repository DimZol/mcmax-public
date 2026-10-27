"""Tests for tint colors (core.tints, no Blender needed): the block tint table, biome colors from
colormaps and biome JSONs, the per-face resolvers of blocks and items, and — when a Minecraft
26.1+ jar is installed — the table read from its BlockColors bytecode."""

import json
import os
import struct
import sys
import zlib

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import tints  # noqa: E402
from core.mc_model import DictResourcePack  # noqa: E402


def _png(w, h, pixel):
    """An RGB PNG whose pixel (x, y) is pixel(x, y) -> 0xRRGGBB."""
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            c = pixel(x, y)
            raw += bytes((c >> 16 & 0xFF, c >> 8 & 0xFF, c & 0xFF))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


# A colormap that encodes its own coordinates: red = x (temperature), green = y (downfall).
_CODED = _png(256, 256, lambda x, y: x << 16 | y << 8)


def _pack(extra=None):
    assets = {"textures/colormap/grass.png": _CODED, "textures/colormap/foliage.png": _CODED}
    assets.update(extra or {})
    return DictResourcePack({}, assets=assets)


def _hex(resolved):
    return None if resolved is None else f"{tints.rgb_int(resolved[0]):06X}"


def test_colormap_lookup():
    """ColorMapColorUtil: x = (1 - t) * 255, y = (1 - d * t) * 255, both truncated."""
    pixels = tints.colormap(_pack(), "grass")
    assert tints.colormap_color(pixels, 0.8, 0.4, 0) == (int((1 - 0.8) * 255) << 16
                                                        | int((1 - 0.4 * 0.8) * 255) << 8)
    assert tints.colormap_color(None, 0.5, 0.5, 0x123456) == 0x123456
    assert tints.colormap(_pack(), "dry_foliage") is None


def test_parse_biome_formats():
    """Old biome JSONs write colors as ints, 26.x as #hex strings."""
    old = tints.parse_biome({"temperature": 0.8, "downfall": 0.9, "effects": {
        "water_color": 6388580, "foliage_color": 6975545, "grass_color_modifier": "swamp"}})
    new = tints.parse_biome({"temperature": 0.8, "downfall": 0.9, "effects": {
        "water_color": "#617b64", "foliage_color": "#6a7039", "grass_color_modifier": "swamp"}})
    assert old == new
    assert new.water == 0x617B64 and new.foliage == 0x6A7039 and new.modifier == "swamp"
    assert tints.parse_biome({"temperature": 0.5}).water == tints.WATER_DEFAULT


def test_biome_colors_modifiers():
    pack = _pack()
    base = tints.BiomeData(0.7, 0.8)
    grass = tints.biome_colors(base, pack)[0]
    dark = tints.biome_colors(tints.BiomeData(0.7, 0.8, modifier="dark_forest"), pack)[0]
    assert dark == ((grass & 0xFEFEFE) + 0x28340A) >> 1
    swamp = tints.biome_colors(tints.BiomeData(0.8, 0.9, foliage=0x6A7039, water=0x617B64,
                                               modifier="swamp"), pack)
    assert swamp == (tints.SWAMP_GRASS, 0x6A7039, tints.FOLIAGE_DRY_DEFAULT, 0x617B64)
    over = tints.biome_colors(tints.BiomeData(0.5, 0.8, grass=0xB6DB61, foliage=0xB6DB61), pack)
    assert over[:2] == (0xB6DB61, 0xB6DB61)


def test_presets_fallback_and_default():
    """Without biome JSONs in the sources the built-in vanilla biomes are used, with the packs'
    colormaps; Plains comes first among the defaults."""
    presets = {p.id: p for p in tints.biome_presets(_pack())}
    assert {"minecraft:plains", "minecraft:swamp", "minecraft:cherry_grove",
            "minecraft:warm_ocean"} <= set(presets)
    assert presets["minecraft:warm_ocean"].water == 0x43D5EE
    assert presets["minecraft:cherry_grove"].grass == 0xB6DB61
    assert tints.default_preset(None) == tints.PLAINS
    assert tints.PLAINS.colors()["water"] == (0x3F / 255, 0x76 / 255, 0xE4 / 255)


def test_block_resolver():
    colors = {"grass": (0.1, 0.2, 0.3), "foliage": (0.4, 0.5, 0.6),
              "dry_foliage": (0.7, 0.7, 0.7), "water": (0.0, 0.0, 1.0)}
    pack = _pack()
    assert tints.block_resolver("oak_leaves", None, colors, pack)(0) == (
        (0.4, 0.5, 0.6), "Foliage Tint")
    assert tints.block_resolver("grass_block", None, colors, pack)(0)[0] == (0.1, 0.2, 0.3)
    assert tints.block_resolver("water_cauldron", None, colors, pack)(0)[0] == (0.0, 0.0, 1.0)
    assert tints.block_resolver("leaf_litter", None, colors, pack)(0)[0] == (0.7, 0.7, 0.7)
    # constants of the game, not biome colors
    assert _hex(tints.block_resolver("spruce_leaves", None, colors, pack)(0)) == "619961"
    assert _hex(tints.block_resolver("birch_leaves", None, colors, pack)(0)) == "80A755"
    assert _hex(tints.block_resolver("lily_pad", None, colors, pack)(0)) == "208030"
    # pink petals: layer 0 blank, layer 1 grass; an index past the list is untinted
    petals = tints.block_resolver("pink_petals", None, colors, pack)
    assert petals(0) is None and petals(1)[0] == (0.1, 0.2, 0.3) and petals(2) is None
    # block-state colors
    assert _hex(tints.block_resolver("redstone_wire[power=15]", None, colors, pack)(0)) == "FF3200"
    assert _hex(tints.block_resolver("pumpkin_stem", {"age": "7"}, colors, pack)(0)) == "E0C71C"
    assert _hex(tints.block_resolver("melon_stem", None, colors, pack)(0)) == "00FF00"
    # a vanilla block BlockColors does not register is untinted, a mod block is guessed by name
    assert tints.block_resolver("cherry_leaves", None, colors, pack)(0) is None
    # the built-in water fluid shape takes the biome water color, a banner's cloth its dye
    assert tints.block_resolver("water", None, colors, pack)(0)[1] == "Water Tint"
    assert _hex(tints.block_resolver("red_banner", None, colors, pack)(0)) == "B02E26"
    assert tints.block_resolver("red_wall_banner", None, colors, pack)(1) is None
    assert _hex(tints.item_resolver("lime_banner", pack)(0)) == "80C71F"
    assert tints.block_resolver("mymod:maple_leaves", None, colors, pack)(0)[1] == "Foliage Tint"
    assert tints.block_resolver("mymod:tall_reeds", None, colors, pack)(0)[1] == "Grass Tint"


def test_item_resolver():
    defn = {"model": {"type": "minecraft:model", "model": "minecraft:block/grass_block",
                      "tints": [{"type": "minecraft:grass", "temperature": 0.5, "downfall": 1.0}]}}
    leaves = {"model": {"type": "minecraft:model", "model": "minecraft:block/oak_leaves",
                        "tints": [{"type": "minecraft:constant", "value": -12012264}]}}
    plain = {"model": {"type": "minecraft:model", "model": "minecraft:item/sugar_cane"}}
    pack = _pack({"items/grass_block.json": json.dumps(defn).encode(),
                  "items/oak_leaves.json": json.dumps(leaves).encode(),
                  "items/sugar_cane.json": json.dumps(plain).encode()})
    grass = tints.colormap_color(tints.colormap(pack, "grass"), 0.5, 1.0, 0)
    assert _hex(tints.item_resolver("grass_block", pack)(0)) == f"{grass:06X}"
    assert _hex(tints.item_resolver("oak_leaves", pack)(0)) == "48B518"
    assert tints.item_resolver("sugar_cane", pack)(0) is None
    # no item definitions (older versions): the block's in-hand color, known item colors
    old = _pack()
    assert _hex(tints.item_resolver("spruce_leaves", old)(0)) == "619961"
    assert _hex(tints.item_resolver("lily_pad", old)(0)) == "71C35C"
    assert _hex(tints.item_resolver("leather_boots", old)(0)) == "A06540"
    assert tints.item_resolver("zombie_spawn_egg", old)(0) is None


def test_real_jar_block_colors():
    """The table read from an installed 26.1+ jar's BlockColors (skipped otherwise)."""
    from core import jar_models
    from core.vanilla import find_minecraft_jars, version_key
    found = find_minecraft_jars()
    jars = [found[v] for v in sorted(found, key=version_key) if jar_models.supports_jar(found[v])]
    if not jars:
        print("[skip] test_real_jar_block_colors: no Minecraft 26.1+ jar installed")
        return
    table = tints._read_jar_table(jars[-1])
    assert table is not None
    assert table["oak_leaves"][0].kind == tints.FOLIAGE
    assert table["spruce_leaves"][0] == tints.constant(tints.FOLIAGE_EVERGREEN)
    assert table["lily_pad"][0] == tints.constant(0x71C35C, 0x208030)
    assert [s.kind for s in table["pink_petals"]] == ["constant", tints.GRASS]
    assert table["water_cauldron"][0].kind == tints.WATER
    print(f"[ok] test_real_jar_block_colors ({len(table)} blocks from {os.path.basename(jars[-1])})")


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all tint tests passed")


if __name__ == "__main__":
    _run()
