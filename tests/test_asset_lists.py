"""Tests for the Add panel lists (core.asset_lists, no Blender needed): what a set of sources
lists, how an unreadable source is reported instead of breaking the lists, and when the source
signature changes. Run: python tests/test_asset_lists.py (or pytest)."""

import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core.asset_lists import SourceSet, collect, open_sources  # noqa: E402


def _write(root, rel, data):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def _pack_dir(root):
    _write(root, "assets/minecraft/blockstates/glass.json",
           {"variants": {"": {"model": "block/glass"}}})
    _write(root, "assets/minecraft/blockstates/oak_stairs.json",
           {"variants": {"facing=east": {"model": "block/oak_stairs"}}})
    _write(root, "assets/minecraft/models/block/glass.json", {"parent": "block/cube_all"})
    _write(root, "assets/minecraft/models/item/apple.json",
           {"parent": "item/generated", "textures": {"layer0": "item/apple"}})
    return root


def test_collect_lists_blocks_and_items():
    tmp = tempfile.mkdtemp()
    try:
        src = SourceSet(vanilla=_pack_dir(os.path.join(tmp, "vanilla")), cache_dir=tmp,
                        mod_mobs=False)
        lists = collect(src)
        assert ("glass", "glass") in lists.blocks, lists.blocks
        assert ("oak_stairs", "oak stairs") in lists.blocks
        assert any(i == "apple" for i, _l in lists.items), lists.items
        assert not lists.problems, lists.problems
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_collect_lists_blocks_and_items")


def test_owners_name_the_defining_sources():
    """Every listed asset knows which sources define it (Add Many's source switches)."""
    tmp = tempfile.mkdtemp()
    try:
        vanilla = _pack_dir(os.path.join(tmp, "vanilla"))
        mod = os.path.join(tmp, "mod")
        _write(mod, "assets/mymod/blockstates/gizmo.json",
               {"variants": {"": {"model": "mymod:block/gizmo"}}})
        _write(mod, "assets/mymod/models/item/gadget.json",
               {"parent": "item/generated", "textures": {"layer0": "mymod:item/gadget"}})
        pack = os.path.join(tmp, "pack")                  # overrides a vanilla blockstate
        _write(pack, "assets/minecraft/blockstates/glass.json",
               {"variants": {"": {"model": "block/glass"}}})
        lists = collect(SourceSet(vanilla=vanilla, mods=(mod,), packs=(pack,), cache_dir=tmp,
                                  mod_mobs=False))
        assert [s.kind for s in lists.sources] == ["pack", "mod", "vanilla"]
        blocks = lists.owners["BLOCK"]
        assert blocks["mymod:gizmo"] == (mod,)
        assert set(blocks["glass"]) == {pack, vanilla}
        assert blocks["oak_stairs"] == (vanilla,)
        assert lists.owners["ITEM"]["mymod:gadget"] == (mod,)
        assert lists.owners["ITEM"]["apple"] == (vanilla,)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_owners_name_the_defining_sources")


def test_internal_item_models_left_out():
    """A pre-1.21.4 item list is every models/item file: the parents and override states
    other items are made of are left out, the items themselves stay."""
    from core.asset_lists import without_internal_items
    from core.mc_model import DictResourcePack
    models = {
        "item/generated": {},
        "item/handheld": {"parent": "item/generated"},
        "item/template_banner": {"parent": "builtin/entity"},
        "item/white_banner": {"parent": "item/template_banner"},
        "item/stick": {"parent": "item/handheld", "textures": {"layer0": "item/stick"}},
        "item/bow": {"parent": "item/generated", "textures": {"layer0": "item/bow"},
                     "overrides": [{"predicate": {"pulling": 1}, "model": "item/bow_pulling_0"}]},
        "item/bow_pulling_0": {"parent": "item/bow", "textures": {"layer0": "item/bow_pulling_0"}},
        "item/chest": {"parent": "builtin/entity", "textures": {"particle": "block/oak_planks"}},
        "item/trapped_chest": {"parent": "item/chest"},
        "item/trident": {"parent": "builtin/entity"},
        "item/trident_in_hand": {"parent": "builtin/entity"},
    }
    pack = DictResourcePack(models)
    names = [m.split("/", 1)[1] for m in models]
    kept = without_internal_items(pack, names, blocks=["chest", "trapped_chest"])
    assert sorted(kept) == ["bow", "chest", "stick", "trapped_chest", "trident", "white_banner"], kept
    print("[ok] test_internal_item_models_left_out")


def test_unreadable_source_is_reported():
    tmp = tempfile.mkdtemp()
    try:
        vanilla = _pack_dir(os.path.join(tmp, "vanilla"))
        broken = os.path.join(tmp, "broken.zip")
        with open(broken, "wb") as fh:
            fh.write(b"this is not a zip archive")
        missing = os.path.join(tmp, "gone.zip")
        src = SourceSet(vanilla=vanilla, packs=(broken, missing), cache_dir=tmp, mod_mobs=False)
        problems = []
        stack = open_sources(src, problems)
        # vanilla still there (and below it the other installed versions, core.legacy)
        from core.legacy import LegacyVanillaPack
        opened = [p for p in stack.packs if not isinstance(p, LegacyVanillaPack)]
        assert stack is not None and len(opened) == 1
        assert any(p.startswith("gone.zip: file not found") for p in problems), problems
        assert any(p.startswith("broken.zip:") for p in problems), problems
        lists = collect(src)
        assert ("glass", "glass") in lists.blocks                  # the rest still lists
        assert len(lists.problems) == 2, lists.problems
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_unreadable_source_is_reported")


def test_no_sources():
    lists = collect(SourceSet())
    assert lists.blocks == [] and lists.items == [] and lists.entities == []
    assert open_sources(SourceSet()) is None
    print("[ok] test_no_sources")


def test_signature_follows_the_sources():
    tmp = tempfile.mkdtemp()
    try:
        pack = os.path.join(tmp, "pack.zip")
        with zipfile.ZipFile(pack, "w") as z:
            z.writestr("pack.mcmeta", "{}")
        a = SourceSet(vanilla="", packs=(pack,), cache_dir=tmp)
        assert a.signature() == SourceSet(vanilla="", packs=(pack,), cache_dir=tmp).signature()
        assert a.signature() != SourceSet(packs=(pack,), cache_dir=tmp, mod_mobs=False).signature()
        assert a.signature() != SourceSet(packs=(), cache_dir=tmp).signature()
        before = a.signature()
        time.sleep(1.1)                                      # mtime has 1 s resolution here
        with zipfile.ZipFile(pack, "a") as z:
            z.writestr("assets/minecraft/blockstates/x.json", "{}")
        assert a.signature() != before                      # a pack replaced on disk
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_signature_follows_the_sources")


if __name__ == "__main__":
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
    print("\nAll asset list tests passed.")
