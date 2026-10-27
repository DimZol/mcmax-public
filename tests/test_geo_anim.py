"""Tests for the poses read out of a GeckoLib `.animation.json` (no Blender, no game files):
the keyframe forms Bedrock writes, which keyframe of an animation becomes the pose, the labels,
and what a pose does to a model's bones."""

import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import geo_anim as GA  # noqa: E402
from core.entity_import import _Bone  # noqa: E402


def _anim(bones: dict, **extra) -> dict:
    return {"format_version": "1.8.0", "animations": {"animation.critter.test":
                                                      {"bones": bones, **extra}}}


def test_keyframe_forms():
    """Bedrock writes a channel as a bare vector, as timestamps holding a list, a `vector`
    dict, or a `pre`/`post` pair; and a MoLang expression is a runtime value, not a keyframe."""
    poses = GA.parse_animations(_anim({
        "head": {"rotation": {"0.0": [0, 0, 0], "0.5": {"vector": [30, 0, 0]}}},
        "body": {"position": [0, 6, 0]},
        "tail": {"rotation": {"0.0": [0, 0, 0],
                              "0.5": {"pre": [0, 0, 0], "post": [0, 0, 20]}}},
        "wing": {"rotation": {"0.5": ["math.sin(query.anim_time * 100)", 0, 0]}},
        "belly": {"scale": {"0.5": [1, 1.5, 1]}},
    }))
    assert len(poses) == 1
    pose = poses[0]
    assert pose.time == 0.5
    # the signs are the model space of entity_import.parse_geo: x and y of a rotation flip
    assert pose.bones["head"]["rotation"] == (-30.0, 0.0, 0.0)
    assert pose.bones["tail"]["rotation"] == (0.0, 0.0, 20.0)
    assert pose.bones["body"]["position"] == (0.0, 6.0, 0.0)   # a bare vector holds throughout
    assert pose.bones["belly"]["scale"] == (1.0, 1.5, 1.0)
    assert "wing" not in pose.bones                            # MoLang reads as rest
    print("[ok] test_keyframe_forms")


def test_pose_is_the_frame_furthest_from_rest():
    """A cyclic animation starts and ends at rest, so the pose is its extreme; an animation
    that never leaves the rest pose is not a pose at all."""
    poses = GA.parse_animations(_anim({
        "leg": {"rotation": {"0.0": [0, 0, 0], "0.25": [45, 0, 0], "0.5": [10, 0, 0],
                             "0.75": [0, 0, 0]}},
    }))
    assert poses[0].time == 0.25 and poses[0].bones["leg"]["rotation"] == (-45.0, 0.0, 0.0)
    assert GA.parse_animations(_anim({"leg": {"rotation": {"0.0": [0, 0, 0]}}})) == []
    assert GA.parse_animations(_anim({})) == []
    assert GA.parse_animations({"animations": "nope"}) == []
    # a time one channel introduces interpolates the other channels rather than dropping them
    poses = GA.parse_animations(_anim({
        "arm": {"rotation": {"0.0": [0, 0, 0], "1.0": [90, 0, 0]}},
        "head": {"rotation": {"0.5": [20, 0, 0]}},
    }))
    assert poses[0].time == 1.0
    assert poses[0].bones["arm"]["rotation"] == (-90.0, 0.0, 0.0)
    assert poses[0].bones["head"]["rotation"] == (-20.0, 0.0, 0.0)   # held past its keyframe
    print("[ok] test_pose_is_the_frame_furthest_from_rest")


def test_labels():
    assert GA._label("animation.wisp.flying") == "Flying"
    assert GA._label("animation.bf_bs.melee_pirate_death") == "Melee Pirate Death"
    assert GA._label("scapegoat_run_accent") == "Scapegoat Run Accent"
    assert GA._label("animation.dragon.fly_circle") == "Fly Circle"
    print("[ok] test_labels")


def test_apply_pose():
    """A pose adds to the bone's own rest pose (GeckoLib adds an animation to the model's
    initial snapshot); scales multiply."""
    head = _Bone(name="head", rotate=(5.0, 0.0, 0.0))
    body = _Bone(name="body", translate=(1.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0),
                 children=[head])
    pose = GA.parse_animations(_anim({
        "head": {"rotation": {"0.5": [30, 0, 0]}},
        "body": {"position": {"0.5": [4, 0, 0]}, "scale": {"0.5": [2, 2, 2]}},
        "absent": {"rotation": {"0.5": [90, 0, 0]}},
    }))[0]
    assert GA.bone_names([body]) == {"body", "head"}
    assert GA.apply_pose([body], pose) == 2          # the bone the model does not have is left
    assert head.rotate == (-25.0, 0.0, 0.0)         # 5 + (-30)
    assert body.translate == (-3.0, 0.0, 0.0)       # 1 + (-4): position mirrors X as well
    assert body.scale == (2.0, 2.0, 2.0)
    print("[ok] test_apply_pose")


def main():
    test_keyframe_forms()
    test_pose_is_the_frame_furthest_from_rest()
    test_labels()
    test_apply_pose()
    print("all GeckoLib animation tests passed")


if __name__ == "__main__":
    main()
