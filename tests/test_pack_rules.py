"""Tests for the resource pack conventions entity variation relies on (no Blender needed):
pack.mcmeta overlays, OptiFine/ETF random-entity rules, OptiFine resource paths and random
texture lookup."""

import json
import os
import shutil
import sys
import tempfile
import zipfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core.mc_model import (  # noqa: E402
    DictResourcePack, DirResourcePack, ZipResourcePack, LayeredResourcePack, active_overlays,
)
from core import random_entities as re_  # noqa: E402

_MCMETA = {
    "pack": {"pack_format": 15},
    "overlays": {"entries": [
        {"directory": "old", "formats": {"min_inclusive": 15, "max_inclusive": 46}},
        {"directory": "new", "formats": [34, 1984], "min_format": 34, "max_format": 1984},
        {"directory": "mid", "min_format": [43, 0], "max_format": [65, 0]},
    ]},
}


def test_active_overlays():
    assert active_overlays(_MCMETA, 88) == ["new"]
    assert active_overlays(_MCMETA, 44) == ["old", "new", "mid"]
    assert active_overlays(_MCMETA, 20) == ["old"]
    assert active_overlays(_MCMETA, None) == ["new"]          # unknown: the newest version
    assert active_overlays({"pack": {}}, 88) == []
    print("[ok] test_active_overlays")


def _write_pack(root: str) -> None:
    files = {
        "pack.mcmeta": json.dumps(_MCMETA),
        "assets/minecraft/textures/entity/cow/cow.png": "base",
        "assets/minecraft/textures/entity/cow/calf.png": "base",
        "new/assets/minecraft/textures/entity/cow/cow.png": "overlay",
        "old/assets/minecraft/textures/entity/cow/calf.png": "old",
        "new/assets/minecraft/optifine/cem/cow.jem": "{}",
    }
    for rel, text in files.items():
        fp = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(text)


def test_overlays_in_zip_and_dir():
    tmp = tempfile.mkdtemp(prefix="mcmax_overlay_")
    try:
        folder = os.path.join(tmp, "pack")
        _write_pack(folder)
        archive = os.path.join(tmp, "pack.zip")
        with zipfile.ZipFile(archive, "w") as z:
            for dp, _dirs, files in os.walk(folder):
                for fn in files:
                    full = os.path.join(dp, fn)
                    z.write(full, os.path.relpath(full, folder).replace(os.sep, "/"))
        cache = os.path.join(tmp, "cache")
        for pack in (ZipResourcePack(archive, cache_dir=cache, pack_format=88),
                     DirResourcePack(folder, pack_format=88)):
            assert pack.open_asset("minecraft", "textures/entity/cow/cow.png") == b"overlay"
            assert pack.open_asset("minecraft", "textures/entity/cow/calf.png") == b"base"
            with open(pack.texture_path("entity/cow/cow"), "rb") as f:
                assert f.read() == b"overlay"
            assets = pack.list_assets(".jem", ("optifine/cem/",))
            assert assets == [("minecraft", "optifine/cem/cow.jem")], assets
            # ids outside textures/ resolve against the namespace root
            assert pack.open_asset("minecraft", "textures/../optifine/cem/cow.jem") == b"{}"
            assert os.path.isfile(pack.texture_path("../textures/entity/cow/calf"))
        old = ZipResourcePack(archive, cache_dir=cache, pack_format=20)
        assert old.open_asset("minecraft", "textures/entity/cow/calf.png") == b"old"
        assert old.open_asset("minecraft", "textures/entity/cow/cow.png") == b"base"
        # a different overlay set extracts to its own cache folder
        with open(old.texture_path("entity/cow/cow"), "rb") as f:
            assert f.read() == b"base"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_overlays_in_zip_and_dir")


def test_parse_rules():
    text = "\n".join([
        "# comment",
        "models.2=./creeper2.jem",
        r"name.2=iregex:(Ryjik|Рыжик)",
        "skins.3=  1-3 7\t9-8",
        "weights.3=1 2 3 4 5 6",
        "biomes.3=jungle sparse_jungle bamboo_jungle swamp",
        "baby.3=false",
        "nbt.4.Passengers.0.id=minecraft:zombie",
        "textures.4=2",
        "heights=50-60",
    ])
    rules = re_.parse_rules(text)
    assert [r.index for r in rules] == [2, 3, 4]
    r2, r3, r4 = rules
    assert r2.choices == ["./creeper2.jem"]
    assert "Рыжик" in r2.conditions["name"]
    assert r3.choices == [1, 2, 3, 7, 9, 8] and r3.weights == [1, 2, 3, 4, 5, 6]
    assert r3.weight_of(5) == 6.0 and r3.weight_of(9) == 0.0
    assert r4.conditions == {"nbt.Passengers.0.id": "minecraft:zombie"}
    assert r4.weight_of(0) == 1.0
    assert re_.describe_conditions(r2) == "name Ryjik"
    assert re_.describe_conditions(r3) == "biomes jungle, sparse_jungle, bamboo_jungle… · adult"
    assert re_._name_label("ipattern:*Golden Allay*") == "Golden Allay"
    titled = re_.parse_rules("#Zombies Models\n#Swamp\nmodels.2=2 5\nbiomes.2=swamp\n\n"
                             "#Dark Forest\nmodels.3= 220\n#models.3= 219-220\n"
                             "biomes.3=dark_forest\nmodels.4=7\n")
    assert [r.title for r in titled] == ["Swamp", "Dark Forest", ""]
    print("[ok] test_parse_rules")


def test_resolve_path():
    base = "optifine/cem"
    assert re_.resolve_path("./ryzhik.png", base, ".png") == ("minecraft", "optifine/cem/ryzhik.png")
    assert re_.resolve_path("vintage_creeper", base, ".png") == \
        ("minecraft", "optifine/cem/vintage_creeper.png")
    assert re_.resolve_path("~/cem/x.jpm", base, ".jpm") == ("minecraft", "optifine/cem/x.jpm")
    assert re_.resolve_path("textures/entity/zombie/a.png", base, ".png") == \
        ("minecraft", "textures/entity/zombie/a.png")
    assert re_.resolve_path("mymod:textures/entity/b", base, ".png") == \
        ("mymod", "textures/entity/b.png")
    assert re_.resolve_path("./../y.jem", "optifine/cem/zombie", ".jem") == \
        ("minecraft", "optifine/cem/y.jem")
    assert re_.texture_id("minecraft", "textures/entity/cow/cow.png") == "entity/cow/cow"
    assert re_.texture_id("minecraft", "optifine/cem/ryzhik.png") == "../optifine/cem/ryzhik"
    assert re_.texture_id("mymod", "textures/entity/b.png") == "mymod:entity/b"
    assert re_.texture_rel("../optifine/cem/ryzhik") == ("minecraft", "optifine/cem/ryzhik.png")
    print("[ok] test_resolve_path")


def _png_pack(names, extra=None):
    assets = {n: b"png" for n in names}
    assets.update(extra or {})
    return DictResourcePack({}, assets=assets)


def test_find_texture_variants():
    # numbered alternatives without rules: 2, 3 and then a gap stops the run
    pack = _png_pack(["optifine/random/entity/zombie/zombie2.png",
                      "optifine/random/entity/zombie/zombie3.png",
                      "optifine/random/entity/zombie/zombie5.png"])
    tv = re_.find_texture_variants(pack, "entity/zombie/zombie")
    assert tv.options == ["entity/zombie/zombie", "../optifine/random/entity/zombie/zombie2",
                          "../optifine/random/entity/zombie/zombie3"], tv.options
    assert tv.rules == []

    # rules mention indices beyond a gap; missing files stay None
    pack = _png_pack(["optifine/random/entity/cat/cat2.png", "optifine/random/entity/cat/cat4.png"],
                     {"optifine/random/entity/cat/cat.properties":
                      b"skins.1=2 4 6\nweights.1=1 1 1\n"})
    tv = re_.find_texture_variants(pack, "entity/cat/cat")
    assert tv.options == ["entity/cat/cat", "../optifine/random/entity/cat/cat2", None,
                          "../optifine/random/entity/cat/cat4"], tv.options
    assert len(tv.rules) == 1 and tv.option(4).endswith("cat4")

    # ETF wins over OptiFine; legacy optifine/mob drops the entity/ folder; names ending in a
    # digit number their alternatives with a dot
    pack = _png_pack(["etf/random/entity/cow/cow2.png", "optifine/random/entity/cow/cow2.png"])
    assert re_.find_texture_variants(pack, "entity/cow/cow").root == "etf/random/entity/cow"
    pack = _png_pack(["optifine/mob/creeper/creeper2.png"])
    assert re_.find_texture_variants(pack, "entity/creeper/creeper").options[1] == \
        "../optifine/mob/creeper/creeper2"
    pack = _png_pack(["optifine/random/entity/warden/spots_1.2.png"])
    assert re_.find_texture_variants(pack, "entity/warden/spots_1").options[1] == \
        "../optifine/random/entity/warden/spots_1.2"
    # numbered next to the vanilla texture (ETF)
    pack = _png_pack(["textures/entity/pig/pig2.png"])
    assert re_.find_texture_variants(pack, "entity/pig/pig").options[1] == "entity/pig/pig2"
    # a layered stack sees alternatives from any pack
    stack = LayeredResourcePack([_png_pack([]), pack])
    assert len(re_.find_texture_variants(stack, "entity/pig/pig").options) == 2
    print("[ok] test_find_texture_variants")


def test_emissive_suffixes():
    assert re_.emissive_suffixes(_png_pack([])) == ("_e",)
    emit = _png_pack([], {"optifine/emissive.properties": b"suffix.emissive=_emit\n"})
    glow = _png_pack([], {"optifine/emissive.properties": b"# glow\nsuffix.emissive = _glow\n"})
    assert re_.emissive_suffixes(emit) == ("_emit",)
    assert re_.emissive_suffixes(LayeredResourcePack([glow, emit, glow])) == ("_glow", "_emit")
    print("[ok] test_emissive_suffixes")


def main():
    test_emissive_suffixes()
    test_active_overlays()
    test_overlays_in_zip_and_dir()
    test_parse_rules()
    test_resolve_path()
    test_find_texture_variants()
    print("all pack rule tests passed")


if __name__ == "__main__":
    main()
