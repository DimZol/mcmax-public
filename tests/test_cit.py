"""CIT (OptiFine Custom Item Textures) core tests — no bpy, run offline.

Run: pytest, or directly `python3 tests/test_cit.py`."""

import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
_PKG = os.path.join(_REPO, "mcmax")
sys.path.insert(0, _PKG)

from core.mc_model import DictResourcePack  # noqa: E402
from core import cit as cit_mod  # noqa: E402


def _sword_pack(extra_assets=None, extra_models=None):
    models = {
        "item/generated": {},
        "item/handheld": {"parent": "item/generated"},
        "item/diamond_sword": {"parent": "item/handheld",
                               "textures": {"layer0": "item/diamond_sword"}},
    }
    if extra_models:
        models.update(extra_models)
    king = ("type=item\n"
            "# a comment\n"
            "items=minecraft:diamond_sword iron_sword\n"
            "texture=king\n"
            'nbt.display.Name=ipattern:King*\n')
    assets = {
        "optifine/cit/swords/king.properties": king.encode("utf-8"),
        "optifine/cit/swords/king.png": b"KINGPNGDATA",
    }
    if extra_assets:
        assets.update(extra_assets)
    return DictResourcePack(models, assets=assets)


def test_parse_properties():
    p = cit_mod.parse_properties("# c\n\nitems=minecraft:diamond_sword\nweight : 5\n!bang\n")
    assert p["items"] == "minecraft:diamond_sword"   # ':' in value survives (first '=' wins)
    assert p["weight"] == "5"
    assert "!bang" not in p and len(p) == 2


def test_list_and_match():
    pack = _sword_pack()
    assert ("minecraft", "optifine/cit/swords/king.properties") in pack.list_cit()
    states = cit_mod.cit_states_for_item(pack, "diamond_sword")
    assert len(states) == 1
    o = states[0]
    assert o.label == "King"                 # nbt name, wildcard + modifier stripped
    assert "iron_sword" in o.items and "diamond_sword" in o.items
    # matches via a namespaced / item-path id too
    assert cit_mod.cit_states_for_item(pack, "minecraft:item/iron_sword")
    # an unrelated item has no states
    assert cit_mod.cit_states_for_item(pack, "apple") == []


def test_apply_texture_override():
    pack = _sword_pack()
    o = cit_mod.cit_states_for_item(pack, "diamond_sword")[0]
    with tempfile.TemporaryDirectory() as cache:
        overlay, model_override = cit_mod.apply_cit(pack, o, "diamond_sword", cache)
        assert model_override is None
        path = overlay.texture_path("item/diamond_sword")     # layer0 redirected
        assert path.endswith("king.png") and os.path.isfile(path)
        assert open(path, "rb").read() == b"KINGPNGDATA"
        # untouched textures still come from the base pack
        assert overlay.texture_path("item/apple") == pack.texture_path("item/apple")


def test_apply_model_override():
    dagger_props = ("type=item\nitems=diamond_sword\nmodel=dagger\n").encode("utf-8")
    dagger_model = b'{"parent":"item/generated","textures":{"layer0":"custom_blade"}}'
    pack = _sword_pack(extra_assets={
        "optifine/cit/swords/dagger.properties": dagger_props,
        "optifine/cit/swords/dagger.json": dagger_model,
        "optifine/cit/swords/custom_blade.png": b"BLADEPNG",
    })
    o = next(s for s in cit_mod.cit_states_for_item(pack, "diamond_sword")
             if s.props.get("model"))
    assert o.label == "dagger"
    with tempfile.TemporaryDirectory() as cache:
        overlay, model_override = cit_mod.apply_cit(pack, o, "diamond_sword", cache)
        assert model_override == "mcmax_cit:minecraft/optifine/cit/swords/dagger"
        assert overlay.load_model(model_override)["textures"]["layer0"] == "custom_blade"
        blade = overlay.texture_path("custom_blade")          # model's own cit texture
        assert blade.endswith("custom_blade.png") and open(blade, "rb").read() == b"BLADEPNG"


def _item_def_pack(defn, name="apple"):
    import json
    return DictResourcePack({}, assets={f"items/{name}.json": json.dumps(defn).encode("utf-8")})


def test_item_definition_custom_name_states():
    defn = {"model": {
        "type": "minecraft:select", "property": "minecraft:component",
        "component": "minecraft:custom_name",
        "cases": [
            {"when": ["Banana", "Банан"],
             "model": {"type": "minecraft:model", "model": "ksepsp:item/banana"}},
            {"when": "Tomato",
             "model": {"type": "minecraft:model", "model": "ksepsp:item/tomato"}},
        ],
        "fallback": {"type": "minecraft:model", "model": "minecraft:item/apple"}}}
    pack = _item_def_pack(defn)
    states = cit_mod.item_definition_states(pack, "apple")
    assert [s.label for s in states] == ["Banana", "Tomato"]        # first localized name
    assert states[0].model == "ksepsp:item/banana"
    # unified entry point exposes them too (with no OptiFine files present)
    assert len(cit_mod.list_item_states(pack, "apple")) == 2


def test_item_definition_descends_context():
    """A custom_name selector nested under a display_context selector is still found, via
    the representative (gui) branch, without duplicating per context."""
    inner = {"type": "minecraft:select", "property": "minecraft:component",
             "component": "minecraft:custom_name",
             "cases": [{"when": "King",
                        "model": {"type": "minecraft:model", "model": "p:king"}}]}
    defn = {"model": {
        "type": "minecraft:select", "property": "minecraft:display_context",
        "cases": [{"when": ["gui"], "model": inner},
                  {"when": ["firstperson_righthand"],
                   "model": {"type": "minecraft:model", "model": "p:hand"}}],
        "fallback": {"type": "minecraft:model", "model": "minecraft:item/x"}}}
    states = cit_mod.item_definition_states(_item_def_pack(defn, "x"), "x")
    assert [s.label for s in states] == ["King"] and states[0].model == "p:king"


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all cit tests passed")


if __name__ == "__main__":
    _run()
