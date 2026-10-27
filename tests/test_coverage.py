"""Offline tests for the assets that used to bake to nothing: unknown model loaders, mod
fluids, the vanilla files of older game versions, spawn egg colors, items drawn in Java,
lenient JSON and the reasons Add Many gives. Run: python tests/test_coverage.py (or pytest).
Imports core as a top-level package like test_mc_model.py (no bpy)."""

import json
import logging
import os
import struct
import sys
import tempfile
import zipfile
import zlib

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "mcmax"))

from core.mc_model import (  # noqa: E402
    DictResourcePack, LayeredResourcePack, bake_block, read_json, resolve_model,
)
from core.blockstates import bake_block_full  # noqa: E402
from core.item_model import bake_item  # noqa: E402
from core import diagnose, java_assets, legacy, obj_model, spawn_eggs  # noqa: E402

logging.getLogger("mcmax").setLevel(logging.CRITICAL)

_FACES = {d: {"texture": "#all"} for d in ("north", "south", "east", "west", "up", "down")}


def _el(f=(0, 0, 0), t=(16, 16, 16), tex="#all"):
    return {"from": list(f), "to": list(t),
            "faces": {d: {"texture": tex} for d in _FACES}}


def _png(path, w=2, h=2):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\xff\x00\x00\xff" * w for _ in range(h))
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def test_unknown_loader_parts_and_alternatives():
    pack = DictResourcePack(models={
        # Mekanism energy cube: element lists under the loader's own keys, all parts
        "block/cube": {"loader": "mekanism:energy_cube", "textures": {"all": "block/stone"},
                       "frame": [_el((0, 0, 0), (16, 2, 16))],
                       "topPort": [_el((4, 14, 4), (12, 16, 12))]},
        # Supplementaries rope knot: an inline model
        "block/knot": {"loader": "supplementaries:rope_knot",
                       "knot": {"textures": {"all": "block/rope"}, "elements": [_el()]}},
        # Botania mana gun: two model ids the Java code picks between -> only the first
        "item/gun": {"loader": "botania:mana_gun", "gun_noclip": "item/gun_a",
                     "gun_clip": "item/gun_b"},
        "item/gun_a": {"textures": {"all": "item/a"}, "elements": [_el()]},
        "item/gun_b": {"textures": {"all": "item/b"}, "elements": [_el()]},
        # nothing named at all: built in Java
        "block/java": {"loader": "somemod:java_only", "textures": {"particle": "block/stone"}},
    })
    assert len(bake_block("block/cube", pack).faces) == 12
    assert len(bake_block("block/knot", pack).faces) == 6
    gun = bake_block("item/gun", pack)
    assert {f.texture for f in gun.faces} == {"item/a"}
    assert bake_block("block/java", pack).faces == []
    print("[ok] test_unknown_loader_parts_and_alternatives")


def test_unknown_loader_named_part_files():
    tex = {"particle": "x", "cloth": "b/cloth", "clips": "b/clips"}
    pack = DictResourcePack(models={
        "block/backpack": {"loader": "sophisticatedbackpacks:backpack",
                           "textures": {"clips": "b/leather_clips"}},
        "block/copper_backpack": {"parent": "block/backpack",
                                  "textures": {"clips": "b/copper_clips"}},
        "block/backpack_base": {"textures": tex, "elements": [_el(tex="#cloth")]},
        "block/backpack_straps": {"textures": tex, "elements": [_el(tex="#clips")]},
        "block/backpack_left_pouch": {"textures": tex, "elements": [_el(tex="#cloth")]},
        # an optional module of another material set: left out
        "block/backpack_left_tank": {"textures": {"modules": "b/m"},
                                     "elements": [_el(tex="#modules")]},
    })
    geo = bake_block("block/copper_backpack", pack)
    assert len(geo.faces) == 18
    assert "b/copper_clips" in {f.texture for f in geo.faces}
    assert "b/m" not in {f.texture for f in geo.faces}
    print("[ok] test_unknown_loader_named_part_files")


def test_connection_state_obj():
    obj = (b"o downNONE\nv 0 0 0\nv 1 0 0\nv 1 0 1\nf 1 2 3\n"
           b"o downPUSH\nv 0 1 0\nv 1 1 0\nv 1 1 1\nf 4 5 6\n"
           b"o upNONE\nv 0 2 0\nv 1 2 0\nv 1 2 1\nf 7 8 9\n")
    pack = DictResourcePack(
        models={"block/cable": {"loader": "mekanism:transmitter", "flip_v": True,
                                "model": "mekanism:models/block/t.obj.mek",
                                "textures": {"side": "block/stone"}}},
        assets={"mekanism:models/block/t.obj.mek": obj})
    assert obj_model.default_objects(obj.decode()) == {"downNONE", "upNONE"}
    assert len(bake_block("block/cable", pack).faces) == 2
    print("[ok] test_connection_state_obj: .obj.mek baked, unconnected state only")


def test_obj_mesh_without_material():
    """Faces before the first usemtl have no material and are not drawn (Create's roller
    wheel keeps 16x32-pixel bounding boxes that way); an OBJ without any usemtl is drawn."""
    obj = (b"o Bounding\nv -8 -32 0\nv 8 -32 0\nv 8 0 32\nf 1 2 3\n"
           b"o Wheel\nusemtl wheel\nv 0 0 0\nv 1 0 0\nv 1 1 0\nf 4 5 6\n")
    geo = obj_model.parse_obj(obj.decode(), {"wheel": "#wheel"}, {"wheel": "block/stone"})
    assert len(geo.faces) == 1 and geo.faces[0].texture == "block/stone"
    plain = obj_model.parse_obj("v 0 0 0\nv 1 0 0\nv 1 1 0\nf 1 2 3\n", {}, {})
    assert len(plain.faces) == 1
    print("[ok] test_obj_mesh_without_material")


def test_lenient_json():
    assert read_json('{"a": 1, // note\n "b": "x//y", /* c */ "c": [1, 2,],}\n}') == \
        {"a": 1, "b": "x//y", "c": [1, 2]}
    assert read_json('﻿{"variants": {}}') == {"variants": {}}
    print("[ok] test_lenient_json")


def test_renamed_vanilla_template():
    base = DictResourcePack(models={
        "minecraft:block/template_cube_bottom_top_indented": {
            "textures": {"particle": "#side"},
            "elements": [{"from": [0, 0, 0], "to": [16, 15, 16], "faces": {
                "down": {"texture": "#bottom"}, "up": {"texture": "#top"},
                "north": {"texture": "#side"}}}]},
        "mymod:block/peat_farmland": {"parent": "minecraft:block/template_farmland",
                                      "textures": {"dirt": "mymod:block/peat",
                                                   "top": "mymod:block/peat_top"}}})
    pack = LayeredResourcePack([base, legacy.LegacyVanillaPack([])])
    geo = bake_block("mymod:block/peat_farmland", pack)
    assert {f.texture for f in geo.faces} == {"mymod:block/peat", "mymod:block/peat_top"}
    print("[ok] test_renamed_vanilla_template: template_farmland -> indented cube")


def test_legacy_jar_order():
    tmp = tempfile.mkdtemp()
    jars = {}
    for name, wv in (("1.16.5", 2586), ("1.21.1", 3955), ("26.1", 4700), ("26.3", 4790)):
        path = os.path.join(tmp, f"{name}.jar")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("version.json", json.dumps({"id": name, "world_version": wv}))
            z.writestr("assets/minecraft/models/item/template_spawn_egg.json",
                       json.dumps({"parent": "item/generated", "src": name}))
        jars[name] = path
    order = legacy.legacy_jars(jars["26.1"], installed=jars)
    assert [os.path.basename(j) for j in order] == ["1.21.1.jar", "1.16.5.jar", "26.3.jar"]
    lp = legacy.LegacyVanillaPack(order)
    assert lp.load_model("item/template_spawn_egg")["src"] == "1.21.1"
    assert lp.load_model("mymod:item/template_spawn_egg") is None      # vanilla only
    lp.close()
    print("[ok] test_legacy_jar_order: older versions newest first, then newer")


def test_mod_fluids():
    tmp = tempfile.mkdtemp()
    still = _png(os.path.join(tmp, "s.png"))
    pack = DictResourcePack(
        models={"create:block/honey": {"textures": {"particle": "create:fluid/honey_still"}},
                "mekanism:block/brine": {"textures": {"particle": "mekanism:liquid/liquid"}},
                "mekanism:item/brine_bucket": {"parent": "item/generated"},
                "mekanism:block/machine": {"textures": {"particle": "mekanism:liquid/liquid"}}},
        textures={"fluid/honey_still": still, "fluid/honey_flow": still, "liquid/liquid": still},
        blockstates={"create:honey": {"variants": {"": {"model": "create:block/honey"}}},
                     "mekanism:brine": {"variants": {"": {"model": "mekanism:block/brine"}}},
                     "mekanism:machine": {"variants": {"": {"model": "mekanism:block/machine"}}}})
    honey = bake_block_full("create:honey", pack)
    assert {f.texture for f in honey.faces} == {"create:fluid/honey_still",
                                                "create:fluid/honey_flow"}
    assert len(bake_block_full("mekanism:brine", pack).faces) == 6     # has a bucket
    assert bake_block_full("mekanism:machine", pack).faces == []       # no fluid evidence
    print("[ok] test_mod_fluids: still/flow by convention, particle fluids with a bucket")


def test_spawn_egg_names():
    spawn_eggs._MEMO["fake.jar"] = {"box_turtle": (1, 2), "pyromancer_spawn_egg": (3, 4),
                                   "spawn_egg_grizzly_bear": (5, 6), "drygmy_se": (7, 8)}
    jars = ["fake.jar"]
    assert spawn_eggs.egg_colors("aquaculture:box_turtle_spawn_egg", jars) == (1, 2)
    assert spawn_eggs.egg_colors("irons:pyromancer_spawn_egg", jars) == (3, 4)
    assert spawn_eggs.egg_colors("alexsmobs:spawn_egg_grizzly_bear", jars) == (5, 6)
    assert spawn_eggs.egg_colors("ars:drygmy_se", jars) == (7, 8)
    assert spawn_eggs.egg_colors("ars:nothing_spawn_egg", jars) is None
    print("[ok] test_spawn_egg_names")


def test_java_drawn_items():
    tmp = tempfile.mkdtemp()
    png = _png(os.path.join(tmp, "p.png"))
    pack = DictResourcePack(
        models={
            "m:item/ring": {"parent": "builtin/entity"},
            "m:item/ring_fire": {"parent": "item/generated", "textures": {"layer0": "m:item/rf"}},
            "m:item/meter": {"parent": "item/generated", "textures": {"layer0": "m:item/gone"},
                             "overrides": [{"predicate": {}, "model": "m:item/meter_1"}]},
            "m:item/meter_1": {"parent": "item/generated", "textures": {"layer0": "m:item/m1"}},
            "m:item/carver2": {"parent": "builtin/entity",
                               "textures": {"particle": "m:item/carver"}},
            "item/generated": {}},
        textures={"m:item/rf": png, "item/rf": png, "item/m1": png, "item/carver": png})
    assert len(bake_item("m:ring", pack).faces) > 0          # a state model named after it
    assert len(bake_item("m:meter", pack).faces) > 0         # its overrides draw it
    assert len(bake_item("m:carver2", pack).faces) > 0       # its particle icon
    print("[ok] test_java_drawn_items")


def test_model_name_matching():
    w = java_assets._words
    assert w("pylon_mana") == w("mana_pylon")
    assert w("bellows_block_tile") == w("bellows")
    assert w("enderman_skull") == w("enderman_head")
    assert w("wrath_of_desert") == w("wrath_of_the_desert")
    assert java_assets._joined("wither_assault_s_houlder_weapon") == \
        java_assets._joined("wither_assault_shoulder_weapon")
    print("[ok] test_model_name_matching")


def test_empty_reasons():
    tmp = tempfile.mkdtemp()
    png = _png(os.path.join(tmp, "p.png"))
    pack = DictResourcePack(
        models={"m:item/gone": {"parent": "item/generated", "textures": {"layer0": "m:item/x"}},
                "m:item/internal": {"parent": "item/generated"},
                "m:item/orphan": {"parent": "m:block/orphan"},
                "m:item/java": {"parent": "minecraft:builtin/entity"},
                "m:block/tech": {"textures": {"particle": "m:block/p"}},
                "item/generated": {}},
        textures={"block/p": png},
        blockstates={"m:tech": {"variants": {"": {"model": "m:block/tech"}}},
                     "m:stale": {"variants": {"": {"model": "m:block/stale"}}}})
    assert "m:item/x is not in the files" in diagnose.why_empty("ITEM", "m:gone", pack)
    assert "internal model" in diagnose.why_empty("ITEM", "m:internal", pack)
    assert "m:block/orphan is not in the files" in diagnose.why_empty("ITEM", "m:orphan", pack)
    assert "builtin/entity" in diagnose.why_empty("ITEM", "m:java", pack)
    assert "technical block" in diagnose.why_empty("BLOCK", "m:tech", pack)
    assert "m:block/stale is not in the files" in diagnose.why_empty("BLOCK", "m:stale", pack)
    assert resolve_model("m:item/java", pack).missing_parents == []   # builtin is no file
    print("[ok] test_empty_reasons")


def test_stale_multipart_part():
    pack = DictResourcePack(
        models={"m:block/seat": {"textures": {"all": "m:block/oak"}, "elements": [_el()]}},
        blockstates={"m:seat_post": {"multipart": [
            {"when": {"attached": True}, "apply": {"model": "m:block/gone"}},
            {"when": {"facing": "north"}, "apply": {"model": "m:block/seat"}}]}})
    assert len(bake_block_full("m:seat_post", pack).faces) == 6
    print("[ok] test_stale_multipart_part: a missing part is left out")


def test_sprite_by_particle():
    tmp = tempfile.mkdtemp()
    png = _png(os.path.join(tmp, "p.png"))
    pack = DictResourcePack(
        models={"m:block/light_relay": {"textures": {"particle": "m:block/light_relay"}},
                "m:block/tech": {"textures": {"particle": "m:block/stone"}}},
        textures={"block/light_relay": png, "block/stone": png},
        blockstates={"m:light_relay": {"variants": {"": {"model": "m:block/light_relay"}}},
                     "m:tech": {"variants": {"": {"model": "m:block/tech"}}}})
    assert len(bake_block_full("m:light_relay", pack).faces) == 4
    assert bake_block_full("m:tech", pack).faces == []
    print("[ok] test_sprite_by_particle")


def test_interpreter_old_ids_and_varargs():
    from core.jvm_interp import _STATIC_INTRINSICS, _varargs, JArray
    rl = _STATIC_INTRINSICS[("net/minecraft/resources/ResourceLocation", "fromNamespaceAndPath")]
    loc = rl(None, "mekanism", "x")
    assert loc.fields == {"namespace": "mekanism", "path": "x"}
    parts = JArray("mekanism/client/model/ModelPartData", ["a", "b"])
    assert _varargs((parts,)) == ["a", "b"]
    assert _varargs((JArray("I", [1, 2]),)) == [JArray("I", [1, 2])]
    print("[ok] test_interpreter_old_ids_and_varargs")


if __name__ == "__main__":
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
    print("\nAll coverage tests passed.")
