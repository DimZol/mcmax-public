"""Tests for how model faces are baked as the game does it (no Blender needed): the UV of a face
without `uv` (FaceBakery.defaultFaceUV) and faces repeated over another folded into overlays
(grass block side overlay)."""

import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core.mc_model import DictResourcePack, bake_model, resolve_model  # noqa: E402


def _bake(model: dict):
    return bake_model(resolve_model("block/t", DictResourcePack({"block/t": model})))


def _uv_box(face):
    """The face's UV rectangle back in MC space (0..16, v down): (u1, v1, u2, v2) as min/max."""
    us = [u * 16 for u, _v in face.uvs]
    vs = [(1 - v) * 16 for _u, v in face.uvs]
    return (round(min(us), 4), round(min(vs), 4), round(max(us), 4), round(max(vs), 4))


def test_default_uv_matches_game():
    """A cauldron leg (from 0,0,0 to 4,3,2): its sides take the texture's BOTTOM rows (16 - y),
    north/east count their horizontal axis from the other edge, down is mirrored in z."""
    geo = _bake({"textures": {"s": "block/s"}, "elements": [{
        "from": [0, 0, 0], "to": [4, 3, 2],
        "faces": {d: {"texture": "#s"} for d in ("north", "south", "west", "east", "up", "down")},
    }]})
    box = {f.normal: _uv_box(f) for f in geo.faces}
    assert box[(0, 0, -1)] == (12, 13, 16, 16)      # north
    assert box[(0, 0, 1)] == (0, 13, 4, 16)         # south
    assert box[(-1, 0, 0)] == (0, 13, 2, 16)        # west
    assert box[(1, 0, 0)] == (14, 13, 16, 16)       # east
    assert box[(0, 1, 0)] == (0, 0, 4, 2)           # up
    assert box[(0, -1, 0)] == (0, 14, 4, 16)        # down


def test_repeated_face_becomes_overlay():
    """The grass block: a second element repeats the side faces with the tinted overlay
    texture — each side becomes one face with the overlay (and its tintindex) on top."""
    full = {"from": [0, 0, 0], "to": [16, 16, 16]}
    geo = _bake({"textures": {"side": "block/side", "overlay": "block/overlay", "top": "block/top"},
                 "elements": [
                     {**full, "faces": {
                         "up": {"uv": [0, 0, 16, 16], "texture": "#top", "tintindex": 0},
                         "north": {"uv": [0, 0, 16, 16], "texture": "#side"}}},
                     {**full, "faces": {
                         "north": {"uv": [0, 0, 16, 16], "texture": "#overlay", "tintindex": 0}}},
                 ]})
    assert len(geo.faces) == 2
    north = next(f for f in geo.faces if f.normal == (0, 0, -1))
    assert north.texture == "block/side" and north.tintindex == -1
    assert north.overlays == (("block/overlay", False, 0),)


def test_differing_uv_stays_separate():
    """A repeated face mapping another part of the texture cannot share the base's UVs: it
    stays a face of its own."""
    full = {"from": [0, 0, 0], "to": [16, 16, 16]}
    geo = _bake({"textures": {"a": "block/a", "b": "block/b"}, "elements": [
        {**full, "faces": {"north": {"uv": [0, 0, 16, 16], "texture": "#a"}}},
        {**full, "faces": {"north": {"uv": [0, 0, 8, 8], "texture": "#b"}}},
    ]})
    assert len(geo.faces) == 2 and not any(f.overlays for f in geo.faces)


def test_emissive_layer_overlay_glows():
    """An element with light_emission folded into an overlay glows (open eyeblossom)."""
    plane = {"from": [0, 0, 8], "to": [16, 16, 8]}
    geo = _bake({"textures": {"c": "block/c", "e": "block/e"}, "elements": [
        {**plane, "faces": {"south": {"uv": [0, 0, 16, 16], "texture": "#c"}}},
        {**plane, "light_emission": 15,
         "faces": {"south": {"uv": [0, 0, 16, 16], "texture": "#e"}}},
    ]})
    assert len(geo.faces) == 1 and geo.faces[0].overlays == (("block/e", True, -1),)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all model face tests passed")


if __name__ == "__main__":
    _run()
