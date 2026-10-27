"""Tests for the complete CEM (.jem) reader (no Blender needed): the animation expression
evaluator, per-face UV, sizeAdd, part scale, part textures, .jpm part models, baseId and
rest-pose animations."""

import json
import math
import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core.cem_expr import ExprError, evaluate  # noqa: E402
from core.entity_import import bake_rigged, bake_rigged_model, parse_jem  # noqa: E402
from core.mc_model import DictResourcePack  # noqa: E402


def test_expressions():
    env = {"head.rx": 0.4, "limb_swing": 0.0, "var.k": 3.0}.get

    def ev(text):
        return evaluate(text, lambda name: env(name, 0.0))

    assert abs(ev("torad(-22.5)") - math.radians(-22.5)) < 1e-9
    assert abs(ev("(-head.rx * 0.5) + torad(-22.5)") - (-0.2 + math.radians(-22.5))) < 1e-9
    assert ev("if(is_sitting, 1, 2)") == 2.0
    assert ev("if(0, 1, var.k > 2, 7, 9)") == 7.0
    assert ev("!is_on_ground && 2 > 1") == 1.0
    assert ev("clamp(5, 0, 1) + min(1, 2) + max(3, 4)") == 6.0
    assert ev("-2 * 3 + 10 % 4 - -1") == -3.0
    assert ev("1 / 0") == 0.0
    assert abs(ev("sin(pi / 2) * cos(0)") - 1.0) < 1e-9
    assert ev("true || false") == 1.0 and ev("1.5e1") == 15.0
    assert evaluate(2, lambda n: 0.0) == 2.0
    for bad in ("1 +", "foo(1)", "(1", "2 $ 3"):
        try:
            ev(bad)
        except ExprError:
            continue
        raise AssertionError(f"{bad!r} should not parse")
    print("[ok] test_expressions")


def _extent(faces, axis):
    vals = [v[axis] * 16 for f in faces for v in f.verts]
    return round(max(vals) - min(vals), 4)


def test_boxes_scale_and_face_uv():
    jem = {
        "textureSize": [64, 64],
        "models": [
            {"part": "body", "id": "body", "translate": [0, -10, 0], "scale": 2,
             "boxes": [{"coordinates": [-1, 10, -1, 2, 2, 2], "textureOffset": [0, 0]}]},
            {"part": "head", "id": "head", "translate": [0, -20, 0],
             "boxes": [{"coordinates": [-2, 20, -2, 4, 4, 4], "textureOffset": [0, 0],
                        "sizeAdd": 0.5},
                       {"coordinates": [-1, 24, -1, 2, 2, 2],
                        "uvNorth": [0, 0, 2, 2], "uvUp": [4, 4, 2, 2]}]},
        ],
    }
    geo, bones = bake_rigged_model(parse_jem(jem), "t")
    body = [f for f in geo.faces if f.bone == "body"]
    # scaled 2x about its pivot (0, 10, 0): a 2px box becomes 4px and still starts at the pivot
    assert _extent(body, 0) == 4.0 and _extent(body, 1) == 4.0
    head = [f for f in geo.faces if f.bone == "head"]
    assert _extent(head, 0) == 5.0                     # 4px box grown by 0.5 on each side
    # the per-face box draws only its two faces: 6 + 2
    assert len(head) == 8, len(head)
    grown = [f for f in head if max(abs(v[0]) for v in f.verts) * 16 > 2.4]
    per_face = [f for f in head if f not in grown]
    assert len(grown) == 6 and len(per_face) == 2
    # the grown box keeps the 4x4x4 box-UV: its U spans 16px (2 * depth + 2 * width)
    us = [u * 64 for f in grown for u, _v in f.uvs]
    assert round(max(us) - min(us), 4) == 16.0
    # the per-face rects are used as given
    assert {round(u * 64, 4) for f in per_face for u, _v in f.uvs} <= {0.0, 2.0, 4.0}
    print("[ok] test_boxes_scale_and_face_uv")


def test_part_textures_jpm_baseid_and_animations():
    jem = {
        "textureSize": [64, 32],
        "texture": "vintage_creeper.png",
        "models": [
            {"part": "body", "id": "body", "translate": [0, -12, 0],
             "boxes": [{"coordinates": [-4, 6, -2, 8, 12, 4], "textureOffset": [16, 16]}],
             "animations": [{"neck.rx": "(-head.rx * 0.5) + torad(-22.5)",
                             "var.wag": "1",
                             "tail.visible": "is_sitting",
                             "body.sy": "if(var.wag > 0, 1.5, 1)"}]},
            {"part": "head", "id": "head", "translate": [0, -18, 0], "rotate": [-20, 0, 0],
             "texture": "./skins/head.png", "textureSize": [32, 32],
             "boxes": [{"coordinates": [-4, 18, -4, 8, 8, 8], "textureOffset": [0, 0]}],
             "submodels": [{"id": "neck", "translate": [0, 0, 0],
                            "boxes": [{"coordinates": [-1, -2, -1, 2, 2, 2],
                                       "textureOffset": [0, 16]}]}]},
            {"part": "tail", "id": "tail", "translate": [0, -8, -2],
             "boxes": [{"coordinates": [-1, 6, -2, 2, 2, 4], "textureOffset": [0, 0]}]},
            {"part": "scabbard", "id": "scabbard", "model": "extra.jpm", "attach": "true"},
            {"part": "leg1", "id": "leg1", "translate": [-2, -6, 0],
             "boxes": [{"coordinates": [-4, 0, -2, 4, 6, 4], "textureOffset": [0, 16]}]},
            {"part": "leg2", "baseId": "leg1", "id": "leg2", "translate": [2, -6, 0]},
        ],
    }
    jpm = {"texture": "textures/entity/skeleton/scabbard", "textureSize": [16, 16],
           "boxes": [{"coordinates": [0, 0, 0, 1, 1, 1], "textureOffset": [0, 0]}]}
    assets = {"optifine/cem/zombie/test.jem": b"\xef\xbb\xbf" + json.dumps(jem).encode(),
              "optifine/cem/zombie/extra.jpm": json.dumps(jpm).encode()}
    pack = DictResourcePack({}, assets=assets)
    geo, bones = bake_rigged("import:cem:minecraft:optifine/cem/zombie/test.jem", pack)
    names = {b.name for b in bones}
    # tail hidden by `visible = is_sitting` at rest; leg2 copies leg1's boxes through baseId
    assert "tail" not in names and {"leg1", "leg2", "scabbard", "neck"} <= names, names
    tex = {f.bone: f.texture for f in geo.faces}
    assert tex["body"] == "../optifine/cem/zombie/vintage_creeper"     # bare name: jem folder
    assert tex["head"] == "../optifine/cem/zombie/skins/head"
    assert tex["neck"] == tex["head"]                                   # inherited by submodels
    assert tex["scabbard"] == "entity/skeleton/scabbard"                # from the .jpm
    # head texture is 32px wide: its 8px cube's box-UV spans 32px = the whole width
    head_u = [u for f in geo.faces if f.bone == "head" for u, _v in f.uvs]
    assert abs(max(head_u) - min(head_u) - 1.0) < 1e-9
    rot = {b.name: b.rotate for b in bones}
    # neck.rx = -head.rx / 2 + torad(-22.5), head.rx = -torad(rotate x) = +20 deg in radians
    assert abs(rot["neck"][0] - (10.0 + 22.5)) < 1e-6, rot["neck"]
    body = [f for f in geo.faces if f.bone == "body"]
    assert abs(_extent(body, 1) - 18.0) < 1e-6                          # sy = 1.5 via var.wag
    leg1 = [f for f in geo.faces if f.bone == "leg1"]
    leg2 = [f for f in geo.faces if f.bone == "leg2"]
    assert len(leg1) == len(leg2) == 6
    print("[ok] test_part_textures_jpm_baseid_and_animations")


def main():
    test_expressions()
    test_boxes_scale_and_face_uv()
    test_part_textures_jpm_baseid_and_animations()
    print("all CEM parser tests passed")


if __name__ == "__main__":
    main()
