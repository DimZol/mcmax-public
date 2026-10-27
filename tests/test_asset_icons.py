"""Tests for the asset list icons and the mob context fields (no Blender needed): the frame an
icon shows, square fitting, the PNG decoder, the texture that stands for a block or an item,
and which context fields a mob's rules make relevant."""

import os
import struct
import sys
import tempfile
import zlib

_TESTS = os.path.dirname(os.path.abspath(__file__))
_PKG = os.path.join(os.path.dirname(_TESTS), "mcmax")
sys.path.insert(0, _PKG)
sys.path.insert(0, _TESTS)

from core import asset_icons as AI  # noqa: E402
from core import mob_variants as mv  # noqa: E402
from core.mc_model import DictResourcePack  # noqa: E402


def _chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def _png(width, height, rows, colortype=6, extra=b""):
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    head = struct.pack(">IIBBBBB", width, height, 8, colortype, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", head) + extra
            + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))


def test_icon_frame():
    assert AI.icon_frame(16, 16) == (0, 0, 16, 16)
    assert AI.icon_frame(64, 32) == (0, 0, 64, 32)                  # a skin: the whole texture
    assert AI.icon_frame(16, 64) == (0, 32, 16, 16)                 # a strip without .mcmeta
    assert AI.icon_frame(16, 48, {"animation": {}}) == (0, 16, 16, 16)
    assert AI.icon_frame(16, 32, {"animation": {"height": 8}}) == (0, 16, 16, 8)
    assert AI.icon_frame(48, 16, {"animation": {}}) == (16, 0, 16, 16)   # frames side by side
    print("[ok] test_icon_frame")


def test_icon_sample_map_fits_a_square():
    samples = AI.icon_sample_map(4, 2, 4)
    rows = [samples[i * 4:(i + 1) * 4] for i in range(4)]
    assert rows[0] == [None] * 4 and rows[3] == [None] * 4           # margin above and below
    assert rows[1] == [(0, 0), (1, 0), (2, 0), (3, 0)]
    assert rows[2] == [(0, 1), (1, 1), (2, 1), (3, 1)]
    up = AI.icon_sample_map(2, 2, 4)                                 # nearest upscaling
    assert up[:4] == [(0, 0), (0, 0), (1, 0), (1, 0)]
    print("[ok] test_icon_sample_map_fits_a_square")


def test_read_png_rgba():
    rgba = _png(2, 2, [[255, 0, 0, 255, 0, 255, 0, 128], [0, 0, 255, 255, 0, 0, 0, 0]])
    w, h, rows = AI.read_png_rgba(rgba)
    assert (w, h) == (2, 2)
    assert list(rows[0]) == [255, 0, 0, 255, 0, 255, 0, 128]
    assert len(AI.read_png_rgba(rgba, max_rows=1)[2]) == 1
    rgb = _png(1, 1, [[10, 20, 30]], colortype=2)
    assert list(AI.read_png_rgba(rgb)[2][0]) == [10, 20, 30, 255]
    palette = _png(2, 1, [[1, 0]], colortype=3,
                   extra=_chunk(b"PLTE", bytes([9, 9, 9, 200, 100, 50])) + _chunk(b"tRNS", b"\x00"))
    assert list(AI.read_png_rgba(palette)[2][0]) == [200, 100, 50, 255, 9, 9, 9, 0]
    grey = _png(1, 1, [[77, 99]], colortype=4)
    assert list(AI.read_png_rgba(grey)[2][0]) == [77, 77, 77, 99]
    print("[ok] test_read_png_rgba")


def test_icon_pixels_middle_frame_bottom_row_first():
    # a 1x3 strip of 1x1 frames: red, green, blue -> the icon shows green
    strip = _png(1, 3, [[255, 0, 0, 255], [0, 255, 0, 255], [0, 0, 255, 255]])
    px = AI.icon_pixels(strip, {"animation": {}}, 2)
    assert px == [0.0, 1.0, 0.0, 1.0] * 4
    # a 2x1 texture on a 2x2 icon: the bottom icon row is transparent, the top shows the pixels
    wide = _png(2, 1, [[255, 0, 0, 255, 0, 0, 255, 255]])
    px = AI.icon_pixels(wide, None, 2)
    assert px[:8] == [0.0] * 8
    assert px[8:] == [1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 1.0]
    print("[ok] test_icon_pixels_middle_frame_bottom_row_first")


def test_block_and_item_textures():
    with tempfile.TemporaryDirectory() as tmp:
        def tex(name):
            path = os.path.join(tmp, name.replace("/", "_") + ".png")
            with open(path, "wb") as f:
                f.write(b"png")
            return path
        textures = {t: tex(t) for t in ("block/oak_planks", "block/stone", "item/apple")}
        pack = DictResourcePack(
            models={
                "block/cube_all": {"textures": {"particle": "#all"}},
                "block/stone": {"parent": "block/cube_all", "textures": {"all": "block/stone"}},
                "block/oak_stairs": {"textures": {"bottom": "block/oak_planks",
                                                  "side": "block/oak_planks"}},
                "item/apple": {"parent": "item/generated", "textures": {"layer0": "item/apple"}},
                "item/stone": {"parent": "block/stone"},
            },
            textures=textures,
            blockstates={"stone": {"variants": {"": {"model": "block/stone"}}},
                         "oak_stairs": {"variants": {"facing=east": {"model": "block/oak_stairs"}}}})
        # DictResourcePack maps unknown textures to their bare id, which is no file
        assert AI.block_texture(pack, "stone") == "block/stone"
        assert AI.block_texture(pack, "oak_stairs[facing=east]") == "block/oak_planks"
        assert AI.block_texture(pack, "missing") is None
        assert AI.item_texture(pack, "apple") == "item/apple"
        assert AI.item_texture(pack, "stone") == "block/stone"
        assert AI.IconTextures(pack).texture("ITEM", "apple") == "item/apple"
    print("[ok] test_block_and_item_textures")


def test_icon_pixels_whole_picture():
    # a 1x2 logo would look like a strip of two frames; frames=False keeps both pixels
    tall = _png(1, 2, [[255, 0, 0, 255], [0, 0, 255, 255]])
    px = AI.icon_pixels(tall, None, 2, frames=False)
    assert px[8:12] == [1.0, 0.0, 0.0, 1.0] or px[12:16] == [1.0, 0.0, 0.0, 1.0]
    assert AI.icon_pixels(tall, None, 2) == [0.0, 0.0, 1.0, 1.0] * 4
    print("[ok] test_icon_pixels_whole_picture")


def test_source_icons():
    import json
    import zipfile
    from core import source_icons as SI
    assert SI.pick_sized({"16": "a.png", "64": "b.png", "512": "c.png"}) == "b.png"
    assert SI.pick_sized({"512": "c.png"}) == "c.png" and SI.pick_sized(None) is None
    with tempfile.TemporaryDirectory() as tmp:
        def jar(name, members):
            path = os.path.join(tmp, name)
            with zipfile.ZipFile(path, "w") as z:
                for member, data in members.items():
                    z.writestr(member, data)
            return path
        fabric = jar("fabric.jar", {"fabric.mod.json": json.dumps({"id": "fm", "icon": "assets/fm/i.png"}),
                                    "assets/fm/i.png": b"FABRIC", "pack.png": b"PACK"})
        assert SI.source_icon(fabric) == (b"FABRIC", "i.png")
        forge = jar("forge.jar", {"META-INF/neoforge.mods.toml":
                                  '[[mods]]\nmodId="fg"\nlogoFile="missing.png"\n',
                                  "assets/fg/icon.png": b"FORGE"})
        assert SI.source_icon(forge) == (b"FORGE", "icon.png")       # a missing logo falls through
        pack = jar("pack.zip", {"pack.mcmeta": b"{}", "pack.png": b"PACK"})
        assert SI.source_icon(pack) == (b"PACK", "pack.png")
        assert SI.source_icon(jar("bare.jar", {"a.txt": b"x"})) is None
        textures = jar("tex.jar", {"META-INF/mods.toml": 'modId="tx"\n',
                                   "assets/tx/textures/logo.png": b"TEX"})
        assert SI.source_icon(textures) == (b"TEX", "logo.png")
        proxy = jar("proxy.jar", {"META-INF/neoforge.mods.toml": 'modId="px"\n',
                                  "proxypack.png": b"PROXY", "a/b.png": b"no"})
        assert SI.source_icon(proxy) == (b"PROXY", "proxypack.png")
        two = jar("two.jar", {"one.png": b"1", "two.png": b"2"})
        assert SI.source_icon(two) is None                          # no single root picture
        folder = os.path.join(tmp, "folder_pack")
        os.makedirs(folder)
        with open(os.path.join(folder, "pack.png"), "wb") as f:
            f.write(b"DIR")
        assert SI.source_icon(folder) == (b"DIR", "pack.png")
        assert SI.source_icon(os.path.join(tmp, "nope.zip")) is None
    print("[ok] test_source_icons")


def test_mob_context_fields():
    from test_mob_variants import _LAYERS, _pack
    cfg = mv.configure(_pack(), "quad", _LAYERS, {})
    assert cfg.context == {"seed", "biome"}, cfg.context
    assert cfg.biomes == ["swamp", "desert"]
    assert mv.biome_id("minecraft:Lush_Caves") == "lush_caves"
    assert mv.biome_id("biomesoplenty:bayou") == "biomesoplenty:bayou"
    # vanilla skins only: nothing picks by context, so no field is relevant
    plain = DictResourcePack({}, assets={"textures/entity/quad/quad_gray.png": b"png",
                                         "textures/entity/quad/quad_black.png": b"png"})
    cfg = mv.configure(plain, "quad", _LAYERS, {})
    assert cfg.context == set(), cfg.context
    print("[ok] test_mob_context_fields")


if __name__ == "__main__":
    test_icon_frame()
    test_icon_sample_map_fits_a_square()
    test_read_png_rgba()
    test_icon_pixels_middle_frame_bottom_row_first()
    test_block_and_item_textures()
    test_icon_pixels_whole_picture()
    test_source_icons()
    test_mob_context_fields()
