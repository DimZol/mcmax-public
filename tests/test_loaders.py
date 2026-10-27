"""Offline tests for mod-model coverage: custom loaders, multipart defaults, part discovery,
item fallbacks, 26.x element rotation and online result sorting. Run: python tests/test_loaders.py
(or pytest). Imports core as a top-level package like test_mc_model.py (no bpy)."""

import logging
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "mcmax"))

from core.mc_model import (  # noqa: E402
    DictResourcePack, bake_block, resolve_model, _apply_element_rotation,
)
from core.blockstates import bake_block_full, default_props, discover_parts  # noqa: E402
from core.item_model import bake_item  # noqa: E402
from core import modrinth  # noqa: E402

logging.getLogger("mcmax").setLevel(logging.ERROR)

_FACES = {d: {"texture": "#all"} for d in ("north", "south", "east", "west", "up", "down")}


def _cube(tex="block/stone", f=(0, 0, 0), t=(16, 16, 16)):
    return {"textures": {"all": tex}, "elements": [{"from": list(f), "to": list(t), "faces": _FACES}]}


def approx(a, b, eps=1e-6):
    return all(abs(x - y) < eps for x, y in zip(a, b))


def test_multi_axis_rotation():
    rot = {"origin": [8, 8, 8], "x": 0, "y": 90, "z": 0}
    p = _apply_element_rotation((16, 8, 8), rot)
    assert approx(p, (8, 8, 0)), p
    classic = _apply_element_rotation((16, 8, 8), {"origin": [8, 8, 8], "axis": "y", "angle": 90})
    assert approx(p, classic)
    print("[ok] test_multi_axis_rotation: {x,y,z} rotation matches single-axis form")


def test_loader_inherited_from_parent():
    obj = b"v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nf 1/1 2/2 3/3 4/4\n"
    pack = DictResourcePack(
        models={"block/wheel": {"loader": "neoforge:obj", "model": "minecraft:models/block/w.obj",
                                "textures": {"t": "block/oak_planks"}},
                "block/red_wheel": {"parent": "block/wheel", "textures": {"t": "block/red_wool"}},
                "item/red_wheel": {"parent": "block/red_wheel"}},
        assets={"models/block/w.obj": obj})
    assert resolve_model("item/red_wheel", pack).loader == "neoforge:obj"
    assert len(bake_block("item/red_wheel", pack).faces) == 1
    print("[ok] test_loader_inherited_from_parent: OBJ loader reaches child models")


def test_composite_children_and_visibility():
    pack = DictResourcePack(models={
        "block/combo": {"loader": "neoforge:composite", "textures": {"all": "block/stone"},
                        "children": {"a": {"elements": _cube()["elements"]},
                                     "b": "block/other",
                                     "hidden": {"elements": _cube()["elements"]}},
                        "visibility": {"hidden": False}},
        "block/other": _cube("block/dirt", (0, 16, 0), (16, 32, 16)),
    })
    geo = bake_block("block/combo", pack)
    assert len(geo.faces) == 12
    assert {f.texture for f in geo.faces} == {"block/stone", "block/dirt"}   # inline child sees parent textures
    assert len({f.group for f in geo.faces}) == 2                            # separate parts
    print("[ok] test_composite_children_and_visibility: children baked as parts, hidden skipped")


def test_wrapper_loader_keeps_elements_and_submodel():
    pack = DictResourcePack(models={
        "block/ctm": {**_cube(), "loader": "mantle:connected"},
        "block/jar": {"loader": "supplementaries:jar", "model": "block/jar_model"},
        "block/jar_model": _cube("block/glass", (4, 0, 4), (12, 12, 12)),
        "block/java": {"loader": "somemod:java_only", "textures": {"particle": "block/stone"}},
    })
    assert len(bake_block("block/ctm", pack).faces) == 6
    assert len(bake_block("block/jar", pack).faces) == 6
    assert bake_block("block/java", pack).faces == []
    print("[ok] test_wrapper_loader_keeps_elements_and_submodel: element/model wrappers bake")


def test_missing_parent_tolerated():
    pack = DictResourcePack(models={"item/x": {"parent": "forge:item/default", **_cube()}})
    assert len(bake_block("item/x", pack).faces) == 6
    print("[ok] test_missing_parent_tolerated: loader-provided parent missing -> own data")


def test_multipart_default_state():
    wall = {"multipart": [{"when": {"up": "true"}, "apply": {"model": "block/post"}},
                          {"when": {"north": "low|tall"}, "apply": {"model": "block/side"}}]}
    fence = {"multipart": [{"apply": {"model": "block/post"}},
                           {"when": {"north": "true"}, "apply": {"model": "block/side"}}]}
    table = {"multipart": [{"when": {"facing": "north"}, "apply": {"model": "block/post"}},
                           {"when": {"facing": "east"}, "apply": {"model": "block/post", "y": 90}},
                           {"when": {"leg_1": "true"}, "apply": {"model": "block/side"}},
                           {"when": {"leg_2": "true"}, "apply": {"model": "block/side", "y": 90}},
                           {"when": {"north": "true"}, "apply": {"model": "block/side"}}]}
    pack = DictResourcePack(models={"block/post": _cube(), "block/side": _cube("block/dirt")},
                            blockstates={"wall": wall, "fence": fence, "table": table})
    assert default_props(wall) == {"up": "true"}
    assert len(bake_block_full("wall", pack).faces) == 6         # post, not empty
    assert len(bake_block_full("fence", pack).faces) == 6        # unconditional post only
    assert default_props(table) == {"facing": "north", "leg_1": "true", "leg_2": "true"}
    assert len(bake_block_full("table", pack).faces) == 18       # top + two legs, no side
    print("[ok] test_multipart_default_state: empty multipart gets its first state")


def test_variants_skip_empty_default():
    bs = {"variants": {"pos=bottom": {"model": "block/blank"}, "pos=middle": {"model": "block/real"}}}
    pack = DictResourcePack(models={"block/blank": {"textures": {"particle": "block/stone"}},
                                    "block/real": _cube()},
                            blockstates={"tall": bs})
    assert len(bake_block_full("tall", pack).faces) == 6
    print("[ok] test_variants_skip_empty_default: blank helper variant skipped")


def test_parts_only_from_own_folder():
    models = {
        "mod:block/drawer/oak_single": {"parent": "mod:block/drawer/base", "textures": {"t": "block/oak"}},
        "mod:block/drawer/base": {"elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
                                                "faces": {"up": {"texture": "#t"}}}]},
        "mod:block/drawer/birch_single": {"parent": "mod:block/drawer/base", "textures": {"t": "block/birch"}},
        "mod:block/deployer/block": _cube(),
        "mod:block/deployer/pole": _cube(),
        "mod:block/deployer/template": {"elements": [{"from": [0, 0, 0], "to": [1, 1, 1],
                                                      "faces": {"up": {"texture": "#unset"}}}]},
    }
    pack = DictResourcePack(models=models)
    assert discover_parts("mod:oak_drawer", ["mod:block/drawer/oak_single"], pack) == []
    parts = discover_parts("mod:deployer", ["mod:block/deployer/block"], pack)
    assert parts == ["mod:block/deployer/pole"], parts
    print("[ok] test_parts_only_from_own_folder: shared folders and templates ignored")


def test_item_loaders_and_fallbacks():
    here = os.path.dirname(os.path.abspath(__file__))
    png = os.path.join(here, "_px.png")
    import struct
    import zlib

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = b"\x00" + b"\xff\x00\x00\xff" * 2 + b"\x00" + b"\xff\x00\x00\xff" * 2
    with open(png, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    try:
        pack = DictResourcePack(
            models={
                "item/rapier": {"loader": "neoforge:separate_transforms",
                                "base": {"parent": "item/generated", "textures": {"layer0": "item/rapier"}}},
                "item/generated": {},
                "item/brine_bucket": {"parent": "neoforge:item/bucket", "loader": "neoforge:fluid_container"},
                "item/table": {"parent": "builtin/entity"},
                "block/table": _cube(),
                "item/gem": {"parent": "builtin/entity"},
            },
            textures={"item/rapier": png, "minecraft:item/bucket": png, "item/bucket": png,
                      "item/gem": png, "minecraft:item/gem": png},
            blockstates={"table": {"variants": {"": {"model": "block/table"}}}})
        assert len(bake_item("rapier", pack).faces) > 0              # separate_transforms base
        assert len(bake_item("brine_bucket", pack).faces) > 0        # bucket fallback
        assert len(bake_item("table", pack).faces) == 6              # same-id block
        assert len(bake_item("gem", pack).faces) > 0                 # plain item texture
    finally:
        os.remove(png)
    print("[ok] test_item_loaders_and_fallbacks: item loaders unwrapped, entity items fall back")


def test_result_sort_orders():
    hits = modrinth.parse_search({"hits": [
        {"slug": "zebra", "title": "Zebra", "downloads": 10, "follows": 300,
         "date_created": "2020-01-01", "date_modified": "2026-09-01"},
        {"slug": "apple", "title": "Apple", "downloads": 500, "follows": 1,
         "date_created": "2026-05-05", "date_modified": "2024-01-01"},
        {"slug": "mango", "title": "Mango", "downloads": 200, "follows": 20,
         "date_created": "2023-02-02", "date_modified": "2025-06-06"},
    ]})
    order = lambda sort: [p.slug for p in modrinth.sort_projects(hits, sort)]  # noqa: E731
    assert order("downloads") == ["apple", "mango", "zebra"]
    assert order("follows") == ["zebra", "mango", "apple"]
    assert order("updated") == ["zebra", "mango", "apple"]
    assert order("newest") == ["apple", "mango", "zebra"]
    assert order("name") == ["apple", "mango", "zebra"]
    # relevance is the site's own order, so nothing local touches it
    assert order("relevance") == ["zebra", "apple", "mango"]
    assert modrinth.DEFAULT_SORT == "downloads"
    print("[ok] test_result_sort_orders: online result ordering")


if __name__ == "__main__":
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
    print("\nAll loader tests passed.")
