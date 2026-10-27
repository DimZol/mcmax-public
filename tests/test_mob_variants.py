"""Tests for the mob variation constructor (no Blender needed): rule matching and weighted
picks, alternative models from cem properties, per-texture random alternatives, vanilla skins
and the baby axis."""

import json
import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import mob_variants as mv  # noqa: E402
from core import random_entities as R  # noqa: E402
from core.mc_model import DictResourcePack  # noqa: E402


def test_rule_matching_and_pick():
    rules = R.parse_rules("\n".join([
        "#Swamp", "models.1=2 3", "weights.1=1 3", "biomes.1=swamp minecraft:mangrove_swamp",
        "heights.1=50-255",
        "#Caves", "models.2=4", "heights.2=(-64)-49",
        "#Named", "models.3=5", "name.3=ipattern:*Duck*",
        "#Tamed", "models.4=6", "nbt.4.Tame=1",
    ]))
    assert R.rule_matches(rules[0], biome="mangrove_swamp", height=64)
    assert not R.rule_matches(rules[0], biome="swamp", height=20)
    assert R.rule_matches(rules[1], biome="plains", height=-30)
    assert R.in_ranges(40, "49-32") and R.in_ranges(-64, "(-64)-49") and not R.in_ranges(60, "-20")
    assert R.rule_matches(rules[2], name="Donald Duck") and not R.rule_matches(rules[2], name="")
    assert not R.rule_matches(rules[3])                 # nbt: world state we do not model
    avail = {2, 3, 4, 5, 6}
    # weights 1:3 -> r < 0.25 picks 2, otherwise 3
    assert R.pick_choice(rules, avail, 0.1, biome="swamp", height=60) == 2
    assert R.pick_choice(rules, avail, 0.9, biome="swamp", height=60) == 3
    assert R.pick_choice(rules, {3}, 0.1, biome="swamp", height=60) == 3
    assert R.pick_choice(rules, avail, 0.5, biome="plains", height=64) is None
    print("[ok] test_rule_matching_and_pick")


def _part(pose=(0, 0, 0), cubes=(), children=()):
    return {"pose": list(pose) + [0.0] * (6 - len(pose)) + [1.0, 1.0, 1.0],
            "cubes": list(cubes), "children": [list(c) for c in children]}


def _cube(origin, size):
    return {"origin": list(origin), "size": list(size), "grow": [0, 0, 0], "mirror": False,
            "uv": [0, 0], "uv_scale": [1.0, 1.0], "faces": None}


def _layer(model):
    return {"model": model, "layer": "main",
            "owner": "net/minecraft/client/model/animal/QuadModel", "texture_size": [64, 32],
            "root": _part(children=[("head", _part((0, 4, -8), [_cube((-4, -4, -6), (8, 8, 6))])),
                                    ("body", _part((0, 12, 0), [_cube((-4, 0, -4), (8, 8, 8))]))])}


def _head_jem(texture=None, height=8):
    part = {"part": "head", "id": "head", "translate": [0, -20, 8],
            "boxes": [{"coordinates": [-4, 24 - 4 - height + 8 - 8, -14, 8, height, 6],
                       "textureOffset": [0, 0]}]}
    if texture:
        part["texture"] = texture
    return json.dumps({"textureSize": [64, 32], "models": [part]}).encode()


def _pack():
    png = b"png"
    assets = {
        # vanilla skins: two coats, a markings layer, a baby and another mob's skin
        "textures/entity/quad/quad_gray.png": png, "textures/entity/quad/quad_black.png": png,
        "textures/entity/quad/quad_black_baby.png": png,
        "textures/entity/quad/quad_markings_white.png": png,
        "textures/entity/quad/quad_zombie.png": png,
        # pack models: default, a swamp alternative and a rare one
        "optifine/cem/quad/quad.jem": _head_jem("textures/entity/quad/hat.png"),
        "optifine/cem/quad/quad2.jem": _head_jem(height=12),
        "optifine/cem/quad/quad3.jem": _head_jem(height=4),
        "optifine/cem/quad/quad.properties":
            b"#Swamp\nmodels.1=2\nbiomes.1=swamp\n#Rare\nmodels.2=1 3\nweights.2=0 1\n"
            b"biomes.2=desert\n",
        # random alternatives of the hat texture
        "textures/entity/quad/hat.png": png,
        "optifine/random/entity/quad/hat2.png": png, "optifine/random/entity/quad/hat3.png": png,
        "optifine/random/entity/quad/hat.properties":
            b"#Straw hats\nskins.1=2 3\nweights.1=1 1\n",
    }
    return DictResourcePack({}, assets=assets)


_LAYERS = {"quad#main": _layer("quad"), "quad_baby#main": _layer("quad_baby"),
           "quad_zombie#main": _layer("quad_zombie")}


def _axis(cfg, axis_id):
    return next((a for a in cfg.axes if a.id == axis_id), None)


def test_configure_axes_and_choices():
    pack = _pack()
    cfg = mv.configure(pack, "quad", _LAYERS, {})
    ids = [a.id for a in cfg.axes]
    assert ids[:3] == ["baby", "model", "skin"], ids
    model = _axis(cfg, "model")
    labels = {o.id: o.label for o in model.options}
    assert labels[mv.VANILLA] == "Vanilla" and labels[mv.PACK_DEFAULT] == "Pack model"
    assert labels["minecraft:optifine/cem/quad/quad2.jem"] == "Swamp · quad2"
    assert labels["minecraft:optifine/cem/quad/quad3.jem"] == "Rare · quad3"
    # plains: no rule matches -> the pack's default model with its hat texture
    assert cfg.resolved["model"] == mv.PACK_DEFAULT
    skin = _axis(cfg, "skin")
    assert [o.id for o in skin.options] == ["entity/quad/quad_black", "entity/quad/quad_gray"]
    hat = _axis(cfg, "tex:entity/quad/hat")
    assert hat is not None and hat.label == "Hat"
    assert [o.label for o in hat.options] == ["Auto", "Default", "2 · Straw hats", "3 · Straw hats"]

    # context picks the alternative model; explicit options override Auto
    swamp = mv.configure(pack, "quad", _LAYERS, {"biome": "swamp"})
    assert swamp.resolved["model"] == "minecraft:optifine/cem/quad/quad2.jem"
    desert = mv.configure(pack, "quad", _LAYERS, {"biome": "desert"})
    assert desert.resolved["model"] == "minecraft:optifine/cem/quad/quad3.jem"   # weight 0 on 1
    explicit = mv.configure(pack, "quad", _LAYERS, {
        "model": mv.VANILLA, "skin": "entity/quad/quad_black", "tex:entity/quad/quad_black": "1"})
    assert {f.texture for f in explicit.geo.faces} == {"entity/quad/quad_black"}
    hat3 = mv.configure(pack, "quad", _LAYERS, {"tex:entity/quad/hat": "3"})
    assert "../optifine/random/entity/quad/hat3" in {f.texture for f in hat3.geo.faces}
    assert "entity/quad/hat" not in {f.texture for f in hat3.geo.faces}
    # Auto is deterministic per seed and always a real alternative
    a = mv.configure(pack, "quad", _LAYERS, {"seed": "7"}).resolved["tex:entity/quad/hat"]
    b = mv.configure(pack, "quad", _LAYERS, {"seed": "7"}).resolved["tex:entity/quad/hat"]
    assert a == b and a in ("../optifine/random/entity/quad/hat2",
                            "../optifine/random/entity/quad/hat3")
    # the baby uses its own layer and the baby coat
    baby = mv.configure(pack, "quad", _LAYERS, {"baby": "baby", "skin": "entity/quad/quad_black",
                                                "model": mv.VANILLA})
    assert baby.resolved["baby"] == "baby"
    assert {f.texture for f in baby.geo.faces} == {"entity/quad/quad_black_baby"}
    print("[ok] test_configure_axes_and_choices")


def test_layers_and_overlays():
    png = b"png"
    pack = DictResourcePack({}, assets={
        "textures/entity/woolly/woolly.png": png,
        "textures/entity/woolly/woolly_wool.png": png,
        "textures/entity/woolly/woolly_wool_undercoat.png": png,
        "textures/entity/woolly/woolly_eyes.png": png,
        "textures/entity/woolly/woolly_markings_white.png": png,
        "textures/entity/woolly/type/plains.png": png, "textures/entity/woolly/type/desert.png": png,
        "textures/entity/woolly/profession/farmer.png": png,
        "textures/entity/equipment/woolly_saddle/saddle.png": png,
    })
    layers = {"woolly#main": _layer("woolly"), "woolly#wool": _layer("woolly"),
              "woolly#saddle": _layer("woolly")}
    cfg = mv.configure(pack, "woolly", layers, {})
    axes = {a.id: a for a in cfg.axes}
    assert axes["layer:wool"].default == "entity/woolly/woolly_wool"
    assert [o.id for o in axes["layer:wool"].options][1:] == ["entity/woolly/woolly_wool",
                                                              "entity/woolly/woolly_wool_undercoat"]
    assert axes["layer:saddle"].default == mv.OFF
    assert [o.id for o in axes["layer:saddle"].options] == [mv.OFF, "entity/equipment/woolly_saddle/saddle"]
    ids = [a.id for a in cfg.axes if a.id.startswith("overlay:")]
    assert ids == ["overlay:type", "overlay:eyes", "overlay:markings", "overlay:profession"], ids
    assert cfg.resolved["overlay:type"] == "entity/woolly/type/plains"
    assert cfg.resolved["overlay:eyes"] == "entity/woolly/woolly_eyes"
    assert cfg.resolved["overlay:markings"] == mv.OFF
    body = [f for f in cfg.geo.faces if f.texture == "entity/woolly/woolly"]
    wool = [f for f in cfg.geo.faces if f.texture == "entity/woolly/woolly_wool"]
    assert body and len(wool) == len(body)                     # the wool layer's own geometry
    assert body[0].overlays == (("entity/woolly/type/plains", False),
                                ("entity/woolly/woolly_eyes", True))
    assert not wool[0].overlays
    assert {f.bone for f in wool} <= {b.name for b in cfg.bones}
    groups = {f.group for f in body} & {f.group for f in wool}
    assert not groups                                          # layers never weld to the body
    changed = mv.configure(pack, "woolly", layers, {
        "layer:wool": mv.OFF, "layer:saddle": "entity/equipment/woolly_saddle/saddle",
        "overlay:eyes": mv.OFF, "overlay:profession": "entity/woolly/profession/farmer"})
    textures = {f.texture for f in changed.geo.faces}
    assert "entity/woolly/woolly_wool" not in textures
    assert "entity/equipment/woolly_saddle/saddle" in textures
    assert next(f for f in changed.geo.faces if f.texture == "entity/woolly/woolly").overlays == \
        (("entity/woolly/type/plains", False), ("entity/woolly/profession/farmer", False))
    print("[ok] test_layers_and_overlays")


def test_chest_parts_toggle():
    pack = DictResourcePack({}, assets={"textures/entity/packer/packer.png": b"png"})
    layer = _layer("packer")
    layer["root"]["children"].append(
        ["right_chest", _part((-8, 3, 3), [_cube((-3, 0, 0), (8, 8, 3))])])
    layers = {"packer#main": layer}
    closed = mv.configure(pack, "packer", layers, {})
    assert {a.id: a.default for a in closed.axes}["parts:chest"] == mv.OFF
    assert "right_chest" not in {f.bone for f in closed.geo.faces}
    assert "right_chest" in {b.name for b in closed.bones}       # the bone stays for posing
    opened = mv.configure(pack, "packer", layers, {"parts:chest": "on"})
    assert "right_chest" in {f.bone for f in opened.geo.faces}
    print("[ok] test_chest_parts_toggle")


def test_dye_colors():
    """Sheep wool, collars and tropical fish are dyed the way the game does it: a Color axis
    whose color reaches the faces as a color tintindex (tints.entity_resolver)."""
    from core import tints
    png = b"png"
    pack = DictResourcePack({}, assets={
        "textures/entity/sheep/sheep.png": png, "textures/entity/sheep/sheep_wool.png": png,
        "textures/entity/wolf/wolf.png": png, "textures/entity/wolf/wolf_collar.png": png,
    })
    sheep = {"sheep#main": _layer("sheep"), "sheep#wool": _layer("sheep")}
    cfg = mv.configure(pack, "sheep", sheep, {})
    axis = _axis(cfg, "dye:wool")
    assert axis is not None and axis.default == "white" and len(axis.options) == 16
    wool = [f for f in cfg.geo.faces if f.texture == "entity/sheep/sheep_wool"]
    body = [f for f in cfg.geo.faces if f.texture == "entity/sheep/sheep"]
    assert {f.tintindex for f in wool} == {tints.color_tintindex(0xE6E6E6)}   # white wool
    assert {f.tintindex for f in body} == {-1}                                # skin untouched
    red = mv.configure(pack, "sheep", sheep, {"dye:wool": "red"})
    red_wool = next(f for f in red.geo.faces if f.texture == "entity/sheep/sheep_wool")
    assert red_wool.tintindex == tints.color_tintindex(tints.sheep_color("red"))
    assert tints.sheep_color("red") == 0x84221C                # 0xB02E26 at three quarters
    resolve = tints.entity_resolver({"grass": (0.5, 0.6, 0.3)})
    assert resolve(red_wool.tintindex)[0] == tints.rgb_floats(0x84221C)
    assert resolve(0)[0] == (0.5, 0.6, 0.3) and resolve(-1) is None

    wolf = {"wolf#main": _layer("wolf")}
    collared = mv.configure(pack, "wolf", wolf, {"overlay:collar": "entity/wolf/wolf_collar",
                                                 "dye:collar": "blue"})
    face = next(f for f in collared.geo.faces if f.texture == "entity/wolf/wolf")
    assert face.overlays == (("entity/wolf/wolf_collar", False,
                              tints.color_tintindex(tints.DYE_COLORS["blue"])),)
    print("[ok] test_dye_colors")


def main():
    test_rule_matching_and_pick()
    test_dye_colors()
    test_configure_axes_and_choices()
    test_layers_and_overlays()
    test_chest_parts_toggle()
    print("all mob variant tests passed")


if __name__ == "__main__":
    main()
