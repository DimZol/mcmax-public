"""Tests for the rules that keep mob variations true to the game (no Blender needed): layers on
the body's ground, layers without geometry, skin and overlay filters, baby overlays and chests,
axes linked through an explicit rule choice, rule titles written below a rule, animated
rotations of pack parts, texture lookup and shared-layer pack models."""

import json
import math
import os
import struct
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import jar_models, pack_models  # noqa: E402
from core import mob_variants as mv  # noqa: E402
from core import random_entities as R  # noqa: E402
from core.entity_import import bake_rigged_model, parse_jem  # noqa: E402
from core.mc_model import DictResourcePack  # noqa: E402


def _png(w=64, h=64):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x08\x06\x00\x00\x00"


def _part(pose=(0, 0, 0), cubes=(), children=()):
    return {"pose": list(pose) + [0.0] * (6 - len(pose)) + [1.0, 1.0, 1.0],
            "cubes": list(cubes), "children": [list(c) for c in children]}


def _cube(origin, size, grow=0.0):
    return {"origin": list(origin), "size": list(size), "grow": [grow] * 3, "mirror": False,
            "uv": [0, 0], "uv_scale": [1.0, 1.0], "faces": None}


def _layer(model, children):
    return {"model": model, "layer": "main", "owner": "", "texture_size": [64, 64],
            "root": _part(children=children)}


def _body_and_legs():
    return [("body", _part((0, 4, 0), [_cube((-4, 0, -4), (8, 8, 8))])),
            ("leg", _part((0, 12, 0), [_cube((-2, 0, -2), (4, 12, 4))]))]


def test_layer_on_body_ground_and_empty_layer():
    pack = DictResourcePack({}, assets={
        "textures/entity/woolly/woolly.png": _png(), "textures/entity/woolly/woolly_wool.png": _png(),
        "textures/entity/woolly/woolly_eyes.png": _png()})
    layers = {"woolly#main": _layer("woolly", _body_and_legs()),
              # wool covers only the body: grounded on its own it would sink to the feet
              "woolly#wool": _layer("woolly", [("body", _part((0, 4, 0), [_cube((-4, 0, -4), (8, 8, 8), 0.5)]))]),
              # eyes have no boxes of their own: the texture is drawn on the body
              "woolly#eyes": _layer("woolly", [("body", _part((0, 4, 0)))])}
    cfg = mv.configure(pack, "woolly", layers, {"layer:eyes": "entity/woolly/woolly_eyes"})
    wool = [v[1] for f in cfg.geo.faces if f.texture == "entity/woolly/woolly_wool" for v in f.verts]
    body = [v[1] for f in cfg.geo.faces if f.texture == "entity/woolly/woolly" and f.bone == "body"
            for v in f.verts]
    expected = min(body) - 0.5 / 16 - mv.LAYER_LIFT
    assert abs(min(wool) - expected) < 1e-6, (min(wool), min(body))
    # a layer reusing the body's own box (a saddle) never coincides with the body
    saddled = mv.configure(DictResourcePack({}, assets={
        "textures/entity/woolly/woolly.png": _png(),
        "textures/entity/equipment/woolly_saddle/saddle.png": _png()}),
        "woolly", {"woolly#main": _layer("woolly", _body_and_legs()),
                   "woolly#saddle": _layer("woolly", _body_and_legs())},
        {"layer:saddle": "entity/equipment/woolly_saddle/saddle"})
    def key(f):
        return frozenset((round(x, 5), round(y, 5), round(z, 5)) for x, y, z in f.verts)
    body_faces = {key(f) for f in saddled.geo.faces if f.texture == "entity/woolly/woolly"}
    saddle_faces = [f for f in saddled.geo.faces if "saddle" in f.texture]
    assert saddle_faces and not any(key(f) in body_faces for f in saddle_faces)
    assert not any(f.texture == "entity/woolly/woolly_eyes" for f in cfg.geo.faces)
    skin_faces = [f for f in cfg.geo.faces if f.texture == "entity/woolly/woolly"]
    assert all(("entity/woolly/woolly_eyes", True) in f.overlays for f in skin_faces)
    print("[ok] test_layer_on_body_ground_and_empty_layer")


def test_skin_filters_and_aux_maps():
    assert mv.without_aux_maps({"a/b", "a/b_n", "a/b_s", "a/b_e", "a/c_n"}) == {"a/b", "a/c_n"}
    pack = DictResourcePack({}, assets={
        "textures/entity/quad/quad_skeleton.png": _png(),
        "textures/entity/quad/quad_skeleton_frozen.png": _png(),
        "textures/entity/quad/quad_skeleton_n.png": _png(),       # LabPBR normal map
        "textures/entity/quad/quad_skeleton_bones.png": _png(),   # texture of a jar layer
        "textures/entity/quad/quad_skeleton_old.png": _png(64, 32),   # another layout
        "textures/entity/quad/quad_black.png": _png()})           # a coat of the plain quad
    parts = [("body", _part((0, 12, 0), [_cube((-4, 0, -4), (8, 8, 8))]))]
    layers = {"skeleton_quad#main": _layer("skeleton_quad", parts),
              "skeleton_quad#bones": _layer("skeleton_quad", parts)}
    opts = mv.skin_options(pack, "skeleton_quad", layers)
    assert opts == ["entity/quad/quad_skeleton", "entity/quad/quad_skeleton_frozen"], opts
    print("[ok] test_skin_filters_and_aux_maps")


def test_baby_overlays_and_chests():
    pack = DictResourcePack({}, assets={
        "textures/entity/villy/villy.png": _png(), "textures/entity/villy/villy_baby.png": _png(),
        "textures/entity/villy/type/plains.png": _png(), "textures/entity/villy/type/desert.png": _png(),
        "textures/entity/villy/profession/farmer.png": _png(),
        "textures/entity/villy/baby/plains.png": _png(), "textures/entity/villy/baby/desert.png": _png()})
    parts = [("body", _part((0, 12, 0), [_cube((-4, 0, -4), (8, 8, 8))])),
             ("right_chest", _part((-8, 3, 3), [_cube((-3, 0, 0), (8, 8, 3))]))]
    layers = {"villy#main": _layer("villy", parts), "villy_baby#main": _layer("villy_baby", parts)}
    adult = mv.configure(pack, "villy", layers, {})
    ids = {a.id: [o.id for o in a.options] for a in adult.axes}
    assert "overlay:profession" in ids and "entity/villy/type/desert" in ids["overlay:type"]
    assert "parts:chest" in ids
    baby = mv.configure(pack, "villy", layers, {"baby": "baby", "parts:chest": "on"})
    ids = {a.id: [o.id for o in a.options] for a in baby.axes}
    assert "overlay:profession" not in ids, ids
    assert ids["overlay:type"][1:] == ["entity/villy/baby/desert", "entity/villy/baby/plains"]
    assert baby.resolved["overlay:type"] == "entity/villy/baby/plains"
    assert "parts:chest" not in ids and "right_chest" not in {f.bone for f in baby.geo.faces}
    print("[ok] test_baby_overlays_and_chests")


def _head_jem(texture=None):
    part = {"part": "head", "id": "head", "translate": [0, -20, 8],
            "boxes": [{"coordinates": [-4, 12, -14, 8, 8, 6], "textureOffset": [0, 0]}]}
    if texture:
        part["texture"] = texture
    return json.dumps({"textureSize": [64, 32], "models": [part]}).encode()


def test_explicit_texture_links_model():
    pack = DictResourcePack({}, assets={
        "textures/entity/quad/quad.png": _png(),
        "optifine/cem/quad/quad.jem": _head_jem("textures/entity/quad/hat.png"),
        "optifine/cem/quad/quad2.jem": _head_jem("textures/entity/quad/hat.png"),
        "optifine/cem/quad/quad.properties": b"#Swamp\nmodels.2=2\nbiomes.2=swamp\n",
        "textures/entity/quad/hat.png": _png(),
        "optifine/random/entity/quad/hat2.png": _png(), "optifine/random/entity/quad/hat3.png": _png(),
        "optifine/random/entity/quad/hat.properties":
            b"#Swamp hats\nskins.2=2\nbiomes.2=swamp\nheights.2=50-70\n#Others\nskins.3=3\n"})
    layers = {"quad#main": _layer("quad", [("head", _part((0, 4, -8), [_cube((-4, -4, -6), (8, 8, 6))]))])}
    plains = mv.configure(pack, "quad", layers, {})
    assert plains.resolved["model"] == mv.PACK_DEFAULT
    # a swamp hat chosen explicitly brings the swamp model along
    linked = mv.configure(pack, "quad", layers, {"tex:entity/quad/hat": "2"})
    assert linked.resolved["model"] == "minecraft:optifine/cem/quad/quad2.jem", linked.resolved
    # and the swamp model chosen explicitly makes Auto pick the swamp hat
    model = mv.configure(pack, "quad", layers, {"model": "minecraft:optifine/cem/quad/quad2.jem"})
    assert model.resolved["tex:entity/quad/hat"] == "../optifine/random/entity/quad/hat2", model.resolved
    # the pack's own part texture is not offered as a skin or overlay of the vanilla mob
    assert "entity/quad/hat" not in {o.id for a in plains.axes for o in a.options}
    print("[ok] test_explicit_texture_links_model")


def test_rule_titles_below_and_context():
    rules = R.parse_rules("models.2=2\nname.2=A\n#Alpha\n\nmodels.3=3\nname.3=B\n#Beta\n")
    assert [r.title for r in rules] == ["Alpha", "Beta"], [r.title for r in rules]
    rules = R.parse_rules("#Header\n#Swamp\nmodels.2=2\nbiomes.2=swamp\n#Caves\nmodels.3=3\n")
    assert [r.title for r in rules] == ["Swamp", "Caves"]
    rule = R.parse_rules("models.2=2\nbiomes.2=minecraft:swamp mangrove_swamp\nheights.2=(-64)-49\n")[0]
    assert R.rule_context(rule) == {"biome": "swamp", "height": -7.5}
    print("[ok] test_rule_titles_below_and_context")


def _bbox(geo, bone):
    pts = [v for f in geo.faces if f.bone == bone for v in f.verts]
    return tuple(tuple(round(fn(p[i] for p in pts) * 16, 4) for i in range(3)) for fn in (min, max))


def test_animated_rotation_replaces_vanilla():
    def base(yrot):
        return jar_models.to_imported_model(_layer("arm", [
            ("body", _part((0, 0, 0), [_cube((-4, 0, -2), (8, 12, 4))])),
            ("arm", _part((5, 2, 0, 0, yrot, 0), [_cube((0, 0, -1), (6, 2, 2))]))]))

    def jem(animated):
        part = {"part": "arm", "id": "arm", "translate": [-5, -22, 0],
                "boxes": [{"coordinates": [-11, 20, -1, 6, 2, 2], "textureOffset": [0, 0]}]}
        if animated:
            part["animations"] = [{"this.ry": "0"}]
        return parse_jem({"textureSize": [64, 32], "models": [part]})

    straight, _ = bake_rigged_model(base(0.0), "t", overrides=pack_models.part_overrides(jem(False), base(0.0)))
    turned, _ = bake_rigged_model(base(math.pi / 2), "t",
                                  overrides=pack_models.part_overrides(jem(False), base(math.pi / 2)))
    animated, _ = bake_rigged_model(base(math.pi / 2), "t",
                                    overrides=pack_models.part_overrides(jem(True), base(math.pi / 2)))
    assert _bbox(turned, "arm") != _bbox(straight, "arm")          # the vanilla pose applies
    assert _bbox(animated, "arm") == _bbox(straight, "arm")        # unless an animation sets it
    print("[ok] test_animated_rotation_replaces_vanilla")


def test_texture_lookup_and_shared_layers():
    pack = DictResourcePack({}, assets={})
    index = {"entity/zombie/desert_hats/small/small", "entity/fish/pufferfish",
             "entity/pig/pig", "entity/pig/pig_temperate"}
    assert jar_models.find_texture(pack, "pufferfish_small", index) != "entity/zombie/desert_hats/small/small"
    assert jar_models.find_texture(pack, "pig", index) == "entity/pig/pig_temperate"
    keys = {"llama#main", "trader_llama#main", "llama#decor"}
    assert pack_models.layer_key_for("trader_llama_decor", keys) == "llama#decor"
    assert not pack_models._stem_entity_ok("trader_llama_decor", "llama#decor", "llama", keys)
    assert pack_models._stem_entity_ok("trader_llama_decor", "llama#decor", "trader_llama", keys)
    assert pack_models._stem_entity_ok("llama_decor", "llama#decor", "llama", keys)
    print("[ok] test_texture_lookup_and_shared_layers")


def main():
    test_layer_on_body_ground_and_empty_layer()
    test_skin_filters_and_aux_maps()
    test_baby_overlays_and_chests()
    test_explicit_texture_links_model()
    test_rule_titles_below_and_context()
    test_animated_rotation_replaces_vanilla()
    test_texture_lookup_and_shared_layers()
    print("all mob variant rule tests passed")


if __name__ == "__main__":
    main()
