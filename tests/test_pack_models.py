"""Tests for resource-pack models applied over vanilla jar mobs (no Blender needed): OptiFine
entity names -> jar layers, part mapping by name, tokens and template geometry, and the
merged bake (replace, attach, pose of the replaced part, pack textures)."""

import json
import math
import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import jar_models, pack_models  # noqa: E402
from core.entity_import import bake_rigged_model, parse_jem  # noqa: E402
from core.mc_model import DictResourcePack  # noqa: E402


def test_layer_key_for():
    keys = {"cow#main", "cow_baby#main", "sheep#main", "sheep#wool", "sheep_baby#wool",
            "llama#decor", "trader_llama#main", "ender_dragon#main", "pufferfish_big#main",
            "dragon_skull#main", "wolf#main", "zombie_villager#main", "cat#collar"}
    assert pack_models.layer_key_for("cow", keys) == "cow#main"
    assert pack_models.layer_key_for("cow_baby", keys) == "cow_baby#main"
    assert pack_models.layer_key_for("sheep_wool", keys) == "sheep#wool"
    assert pack_models.layer_key_for("sheep_baby_wool", keys) == "sheep_baby#wool"
    assert pack_models.layer_key_for("trader_llama_decor", keys) == "llama#decor"
    assert pack_models.layer_key_for("dragon", keys) == "ender_dragon#main"
    assert pack_models.layer_key_for("head_dragon", keys) == "dragon_skull#main"
    assert pack_models.layer_key_for("puffer_fish_big", keys) == "pufferfish_big#main"
    assert pack_models.layer_key_for("cat_collar", keys) == "cat#collar"
    assert pack_models.layer_key_for("zombie_villager", keys) == "zombie_villager#main"
    for other in ("cow2", "creeper_alt", "iron_golem_baby", "enchanting_book"):
        assert pack_models.layer_key_for(other, keys) is None, other
    print("[ok] test_layer_key_for")


def _part(pose=(0, 0, 0), cubes=(), children=()):
    pose = list(pose) + [0.0] * (6 - len(pose))
    return {"pose": pose + [1.0, 1.0, 1.0], "cubes": list(cubes),
            "children": [list(c) for c in children]}


def _cube(origin, size, uv=(0, 0)):
    return {"origin": list(origin), "size": list(size), "grow": [0, 0, 0], "mirror": False,
            "uv": list(uv), "uv_scale": [1.0, 1.0], "faces": None}


# A vanilla quadruped (vanilla space: Y down, parts posed relative to their parent).
_LEGS = {"right_hind_leg": (-4, 12, 7), "left_hind_leg": (4, 12, 7),
         "right_front_leg": (-4, 12, -6), "left_front_leg": (4, 12, -6)}


def _quadruped_layer():
    children = [
        ("body", _part((0, 5, 2, math.pi / 2, 0, 0), [_cube((-6, -10, -7), (12, 18, 10), (18, 4))])),
        ("head", _part((0, 4, -8), [_cube((-4, -4, -6), (8, 8, 6))])),
    ]
    children += [(n, _part(p, [_cube((-2, 0, -2), (4, 12, 4), (0, 16))])) for n, p in _LEGS.items()]
    return {"model": "quad", "layer": "main", "owner": "", "texture_size": [64, 32],
            "root": _part(children=children)}


def _cem_part(name, pivot, local_min, size, **extra):
    """An OptiFine top-level part for a vanilla part at `pivot` with a cube at `local_min`:
    translate is the negated display pivot, coordinates are absolute display coordinates
    (display = (-x, 24 - y, z) of vanilla)."""
    px, py, pz = pivot
    vmin = (px + local_min[0], py + local_min[1], pz + local_min[2])
    vmax = (vmin[0] + size[0], vmin[1] + size[1], vmin[2] + size[2])
    coords = [-vmax[0], 24 - vmax[1], vmin[2], size[0], size[1], size[2]]
    part = {"part": name, "id": name, "translate": [px, py - 24, -pz],
            "boxes": [{"coordinates": coords, "textureOffset": [0, 0]}]}
    part.update(extra)
    return part


def _template_jem():
    models = [_cem_part("body", (0, 5, 2), (-6, -10, -7), (12, 18, 10)),
              _cem_part("head", (0, 4, -8), (-4, -4, -6), (8, 8, 6))]
    for i, pivot in enumerate(_LEGS.values(), start=1):
        models.append(_cem_part(f"leg{i}", pivot, (-2, 0, -2), (4, 12, 4)))
    return {"textureSize": [64, 32], "models": models}


def _bboxes(geo):
    out = {}
    for f in geo.faces:
        lo, hi = out.setdefault(f.bone, ([math.inf] * 3, [-math.inf] * 3))
        for v in f.verts:
            for i in range(3):
                lo[i] = min(lo[i], v[i])
                hi[i] = max(hi[i], v[i])
    return {k: (tuple(round(c * 16, 4) for c in lo), tuple(round(c * 16, 4) for c in hi))
            for k, (lo, hi) in out.items()}


def test_map_parts_and_template_roundtrip():
    base = jar_models.to_imported_model(_quadruped_layer())
    template = parse_jem(_template_jem())
    names = [b.name for b in template.bones]
    # without the template only exact / token names can be placed
    assert pack_models.map_parts(names, base) == {"body": "body", "head": "head"}
    mapping = pack_models.map_parts(names, base, template)
    assert mapping == {"body": "body", "head": "head", "leg1": "right_hind_leg",
                       "leg2": "left_hind_leg", "leg3": "right_front_leg",
                       "leg4": "left_front_leg"}, mapping
    assert pack_models.map_parts(["front_left_leg", "back_right_leg"], base) == \
        {"front_left_leg": "left_front_leg", "back_right_leg": "right_hind_leg"}
    # OptiFine's default model applied as a pack model reproduces the vanilla geometry exactly,
    # including the rotated body (the pack part is drawn in the vanilla part's frame)
    plain, _ = bake_rigged_model(base, "mob")
    merged, bones = bake_rigged_model(base, "mob",
                                      overrides=pack_models.part_overrides(template, base, template))
    assert _bboxes(merged) == _bboxes(plain), (_bboxes(merged), _bboxes(plain))
    assert len(merged.faces) == len(plain.faces)
    print("[ok] test_map_parts_and_template_roundtrip")


def test_pack_model_over_jar_mob():
    base = jar_models.to_imported_model(_quadruped_layer())
    template = _template_jem()
    pack_jem = {
        "textureSize": [32, 32], "texture": "./quad_skin.png",
        "models": [
            # leg1 becomes a longer leg with its own skin
            _cem_part("leg1", _LEGS["right_hind_leg"], (-2, 0, -2), (4, 20, 4),
                      texture="textures/entity/quad/leg.png"),
            # head keeps its vanilla box and gets a horn
            _cem_part("head", (0, 4, -8), (-1, -8, -9), (2, 4, 2), attach="true"),
            # a part the vanilla model does not have
            _cem_part("wing", (0, 0, 0), (0, 0, 0), (1, 1, 1)),
        ],
    }
    assets = {"optifine/cem/quad.jem": json.dumps(pack_jem).encode(),
              "optifine/cem/quad2.jem": b"{}",
              "optifine/cem/other/quad.jem": b"{}",
              "optifine/cem/quad_skin.png": b"png",
              "textures/entity/quad/leg.png": b"png"}
    pack = DictResourcePack({}, assets=assets)
    keys = {"quad#main"}
    assert pack_models.find_pack_model(pack, "quad#main", keys) == \
        ("minecraft", "optifine/cem/quad.jem", "quad")
    overrides = pack_models.jar_overrides(pack, "quad#main", keys, base)
    # without the template leg1 cannot be placed; with it (as the cache would provide) it can
    assert set(overrides) == {"head"}
    tpl = parse_jem(template)
    overrides = pack_models.part_overrides(
        pack_models._parse_asset(pack, "minecraft", "optifine/cem/quad.jem", "cem"), base, tpl)
    assert set(overrides) == {"head", "right_hind_leg"}
    geo, bones = bake_rigged_model(base, "mob", overrides=overrides)
    names = {b.name for b in bones}
    assert "wing" not in names and {"right_hind_leg", "head", "body"} <= names
    by_bone = {}
    for f in geo.faces:
        by_bone.setdefault(f.bone, []).append(f)
    assert {f.texture for f in by_bone["right_hind_leg"]} == {"entity/quad/leg"}
    assert {f.texture for f in by_bone["left_hind_leg"]} == {"mob"}
    head_tex = sorted(f.texture for f in by_bone["head"])
    assert head_tex.count("mob") == 6 and head_tex.count("../optifine/cem/quad_skin") == 6
    boxes = _bboxes(geo)
    leg_len = boxes["right_hind_leg"][1][1] - boxes["right_hind_leg"][0][1]
    assert abs(leg_len - 20.0) < 1e-6
    # the vanilla pivot stays the bone head (compared to the body: the longer leg lowers the
    # ground the whole model is placed on)
    plain_heads = {b.name: b.head for b in bake_rigged_model(base, "mob")[1]}
    heads = {b.name: b.head for b in bones}
    for i in range(3):
        a = heads["head"][i] - heads["body"][i]
        b = plain_heads["head"][i] - plain_heads["body"][i]
        assert abs(a - b) < 1e-6, (i, a, b)

    # a pack `root` part (vanilla root has no boxes, so no bone) hangs at the model root
    root_jem = {"textureSize": [16, 16], "models": [
        {"part": "root", "id": "root", "submodels": [
            {"id": "crest", "boxes": [{"coordinates": [0, 30, 0, 1, 1, 1], "textureOffset": [0, 0]}]}]}]}
    overrides = pack_models.part_overrides(parse_jem(root_jem), base)
    geo, bones = bake_rigged_model(base, "mob", overrides=overrides)
    parent = {b.name: b.parent for b in bones}
    assert "crest" in parent and parent["crest"] == "root", parent
    # a constant translation animation moves the vanilla part's pivot (ModelPart.y = 6 instead
    # of the vanilla 4: two pixels lower), the pack part riding along
    moved = {"textureSize": [32, 32], "models": [
        {**_cem_part("head", (0, 4, -8), (-1, -8, -9), (2, 4, 2)),
         "animations": [{"head.ty": "6", "head.tz": "-8"}]}]}
    overrides = pack_models.part_overrides(parse_jem(moved), base)
    still = pack_models.part_overrides(parse_jem({**moved, "models": [
        {k: v for k, v in moved["models"][0].items() if k != "animations"}]}), base)
    lo_moved = _bboxes(bake_rigged_model(base, "mob", overrides=overrides, ground=0.0)[0])
    lo_still = _bboxes(bake_rigged_model(base, "mob", overrides=still, ground=0.0)[0])
    dy = lo_moved["head"][0][1] - lo_still["head"][0][1]
    assert abs(dy + 2.0) < 1e-6, dy                                    # 2 px down (Y up)
    assert lo_moved["body"] == lo_still["body"]
    print("[ok] test_pack_model_over_jar_mob")


def test_moved_textures():
    jem = {"textureSize": [64, 32], "texture": "textures/entity/witch.png",
           "models": [{"part": "head", "id": "head", "texture": "textures/entity/gone.png",
                       "boxes": [{"coordinates": [0, 0, 0, 1, 1, 1], "textureOffset": [0, 0]}]}]}
    pack = DictResourcePack({}, assets={"textures/entity/witch/witch.png": b"png"})
    model = parse_jem(jem)
    pack_models.fix_moved_textures(pack, model)
    assert model.texture == "entity/witch/witch"       # same file name, new folder
    assert model.bones[0].texture is None              # gone: the part uses the mob's skin
    print("[ok] test_moved_textures")


def test_vanilla_model_imports_are_hidden():
    keys = {"cow#main", "sheep#wool"}
    hide = pack_models.is_vanilla_model_import
    assert hide("import:cem:minecraft:optifine/cem/cow.jem", keys, set())
    assert hide("import:cem:minecraft:optifine/cem/cow/cow2.jem", keys, set())
    assert hide("import:cem:minecraft:optifine/cem/sheep_wool.jem", keys, set())
    assert hide("import:cem:minecraft:optifine/cem/boat.jem", set(), {"boat"})
    assert not hide("import:cem:minecraft:optifine/cem/creeper_alt.jem", keys, set())
    assert not hide("import:geo:mymod:geo/cow.geo.json", keys, set())
    assert not hide("import:cem:mymod:optifine/cem/cow.jem", keys, set())
    print("[ok] test_vanilla_model_imports_are_hidden")


def test_chain_part_and_standing_name():
    """OptiFine's dragon draws one `spine` at every neck and tail segment; the jar has a part
    per segment. A pack part no name places, whose OptiFine shape is that of several jar
    parts, replaces each of them, placed in each as in the first. A part whose name matches
    but whose shape OptiFine's default does not share with any jar part keeps its name (the
    jar's dragon head has more boxes than OptiFine's)."""
    segs = {"seg0": (0, 10, 0), "seg1": (0, 10, 4), "seg2": (0, 10, 8)}  # three: a chain
    children = [("head", _part((0, 10, -4), [_cube((-2, -2, -4), (4, 4, 4)),
                                             _cube((-1, -3, -4), (1, 1, 1))]))]
    children += [(n, _part(p, [_cube((-1, -1, 0), (2, 2, 4))])) for n, p in segs.items()]
    layer = {"model": "worm", "layer": "main", "owner": "", "texture_size": [64, 32],
             "root": _part(children=children)}
    base = jar_models.to_imported_model(layer)
    template = parse_jem({"textureSize": [64, 32], "models": [
        _cem_part("head", (0, 9, -5), (-2, -2, -4), (4, 4, 4)),
        _cem_part("spine", segs["seg0"], (-1, -1, 0), (2, 2, 4))]})
    pack = parse_jem({"textureSize": [64, 32], "models": [
        _cem_part("head", (0, 9, -5), (-3, -3, -4), (6, 6, 4)),
        _cem_part("spine", segs["seg0"], (-1.5, -1.5, 0), (3, 3, 4))]})
    over = pack_models.part_overrides(pack, base, template)
    assert set(over) == {"head", "seg0", "seg1", "seg2"}, set(over)
    plain = _bboxes(bake_rigged_model(base, "worm")[0])
    merged = _bboxes(bake_rigged_model(base, "worm", overrides=over)[0])
    for n in segs:
        (lo, hi), (vlo, vhi) = merged[n], plain[n]
        assert [round(h - lo_, 3) for lo_, h in zip(lo, hi)] == [3, 3, 4], (n, lo, hi)
        assert all(abs((lo[i] + hi[i]) - (vlo[i] + vhi[i])) < 1e-6 for i in range(3)), n
    print("[ok] test_chain_part_and_standing_name")


def test_saddle_layer_harness():
    """26.x draws a horse's saddle and bridle as the `#saddle` layer with parts of its own
    names; a pack keeps them in horse.jem under OptiFine's. The saddle layer takes them from
    there (renamed), the body layer ignores them, and the reins — shown only under a rider —
    are hidden on a horse added alone."""
    layer = {"model": "horse", "layer": "saddle", "owner": "", "texture_size": [64, 64],
             "root": _part(children=[
                 ("head_parts", _part((0, 4, -12), [], children=[
                     ("head_saddle", _part((0, 0, 0), [_cube((-2, -8, -4), (4, 5, 2))])),
                     ("left_saddle_line", _part((0, 0, 0), [_cube((3, -6, -8), (0, 3, 16))]))])),
                 ("saddle", _part((0, 2, 2), [_cube((-5, -1, -5), (10, 9, 9))]))])}
    jem = {"textureSize": [64, 64], "models": [
        _cem_part("headpiece", (0, 4, -12), (-2, -8, -4), (4, 5, 3)),
        _cem_part("left_rein", (0, 4, -12), (3, -6, -8), (0, 3, 16)),
        _cem_part("body", (0, 11, 5), (-5, -8, -9), (10, 10, 22))]}
    pack = DictResourcePack({}, assets={"optifine/cem/horse.jem": json.dumps(jem).encode()})
    keys = {"horse#main", "horse#saddle"}
    base = jar_models.to_imported_model(layer)
    over = pack_models.jar_overrides(pack, "horse#saddle", keys, base)
    assert set(over) == {"head_saddle", "left_saddle_line"}, set(over)   # not the body
    geo, bones = jar_models.bake_layer({"horse#saddle": layer}, "horse#saddle", pack)
    assert {f.bone for f in geo.faces} == {"head_saddle", "saddle"}, {f.bone for f in geo.faces}
    print("[ok] test_saddle_layer_harness")


def main():
    test_layer_key_for()
    test_saddle_layer_harness()
    test_map_parts_and_template_roundtrip()
    test_pack_model_over_jar_mob()
    test_chain_part_and_standing_name()
    test_vanilla_model_imports_are_hidden()
    test_moved_textures()
    print("all pack model tests passed")


if __name__ == "__main__":
    main()
