"""Tests for linking a mod's entities to their geometry and skins (no Blender, no game files):
the index read out of a jar, the scoring of model and skin candidates, the rule that tells a
real entity from a lang key naming a variant, and the whole list over a synthetic mod."""

import json
import os
import struct
import sys
import tempfile
import zipfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import mod_mobs as MM  # noqa: E402
from core.mc_model import ZipResourcePack  # noqa: E402


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _png(width: int, height: int) -> bytes:
    """A PNG header with the given size — enough for the size checks."""
    ihdr = struct.pack(">II", width, height) + b"\x08\x06\x00\x00\x00"
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr
            + b"\x00\x00\x00\x00IEND\xaeB`\x82")


def _class(name: str, strings=()) -> bytes:
    """Not a real class file: the index only greps the bytes for names and paths."""
    return b"\x00" + name.encode() + b"\x00" + b"\x00".join(s.encode() for s in strings)


def _mod_jar(entries: dict) -> str:
    fd, path = tempfile.mkstemp(suffix=".jar")
    os.close(fd)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def _critter_jar() -> str:
    """A mod with two mobs: a critter with its own model class and skins, and a data-driven
    `pond_fish` that shares a model with other fish and only owns a texture."""
    return _mod_jar({
        "META-INF/neoforge.mods.toml": b'[[mods]]\nmodId="critters"\ndisplayName="Critters"\n',
        "assets/critters/lang/en_us.json": json.dumps({
            "entity.critters.critter": "Critter",
            "entity.critters.pond_fish": "Pond Fish",
            "entity.critters.variant_blue": "Blue Critter",       # a variant, not an entity
            "entity.critters.critter_egg": "Critter Egg",         # not a mob
            "item.critters.thing": "Thing",
        }).encode(),
        "assets/critters/textures/entity/critter.png": _png(64, 32),
        "assets/critters/textures/entity/critter_snowy.png": _png(64, 32),
        "assets/critters/textures/entity/critter_eyes.png": _png(64, 32),
        "assets/critters/textures/entity/fish/pond_fish.png": _png(32, 32),
        "assets/critters/textures/entity/banner/critter.png": _png(64, 64),
        "assets/critters/textures/item/thing.png": _png(16, 16),
        "com/example/critters/client/model/CritterModel.class": _class("CritterModel"),
        "com/example/critters/client/render/CritterRenderer.class": _class(
            "CritterRenderer", ["com/example/critters/client/model/CritterModel",
                                "critters:textures/entity/critter_snowy.png"]),
        "com/example/critters/client/render/FishRenderer.class": _class(
            "FishRenderer", ["geo/fish_small.geo.json"]),
    })


_LAYERS = {
    "critter#main": {"model": "critter", "layer": "main", "source": "java",
                     "owner": "com/example/critters/client/model/CritterModel",
                     "texture_size": [64, 32], "root": {}},
    "critter#eyes": {"model": "critter", "layer": "eyes", "source": "java",
                     "owner": "com/example/critters/client/model/CritterModel",
                     "texture_size": [64, 32], "root": {}},
    "fish_small#main": {"model": "fish_small", "layer": "main", "source": "java",
                        "owner": "com/example/critters/client/model/FishSmallModel",
                        "texture_size": [32, 32], "root": {}},
    "registry_2#main": {"model": "registry_2", "layer": "main", "source": "java",
                        "owner": "com/example/critters/Registry", "synthetic": True,
                        "texture_size": [32, 32], "root": {}},
}


# ---------------------------------------------------------------------------
# index
# ---------------------------------------------------------------------------

def test_index_jar():
    jar = _critter_jar()
    try:
        index = MM.index_jar(jar, _LAYERS)
    finally:
        os.unlink(jar)
    assert index.mod_id == "critters" and index.mod_label == "Critters"
    assert index.namespaces == ("critters",)
    assert set(index.entities) == {"critters:critter", "critters:pond_fish",
                                   "critters:variant_blue", "critters:critter_egg"}
    assert "critters:entity/critter" in index.textures
    assert "critters:item/thing" in index.textures            # filtered later, not here
    assert "critter" in index.class_names and "fish" in index.class_names
    link = next(l for l in index.links if l["cls"].endswith("CritterRenderer"))
    assert link["models"] == ["critter#main", "critter#eyes"]
    assert link["textures"] == ["critters:entity/critter_snowy"]
    # a GeckoLib path is a model reference too, in the mod's own namespace
    fish = next(l for l in index.links if l["cls"].endswith("FishRenderer"))
    assert fish["models"] == ["geo:critters:geo/fish_small.geo.json"]
    print("[ok] test_index_jar")


def test_vanilla_model_reference():
    """A class that names a vanilla renderer or model says the mob wears a model of the client
    jar; whether that name really is a mob's is checked against the jar later."""
    jar = _mod_jar({
        "META-INF/neoforge.mods.toml": b'[[mods]]\nmodId="crypt"\n',
        "assets/crypt/lang/en_us.json": b'{"entity.crypt.wight": "Wight"}',
        "com/x/client/render/WightRenderer.class": _class(
            "WightRenderer", ["net/minecraft/client/renderer/entity/SkeletonRenderer",
                              # the generic bases every renderer mentions come along, and are
                              # dropped later because the client jar has no such mob
                              "net/minecraft/client/renderer/entity/EntityRenderer",
                              "crypt:textures/model/entity/wight/main.png"]),
        "com/x/client/layer/WightHatLayer.class": _class(
            "WightHatLayer", ["net/minecraft/client/model/SkeletonModel"]),
    })
    try:
        index = MM.index_jar(jar, {})
    finally:
        os.unlink(jar)
    renderer = next(l for l in index.links if l["cls"].endswith("WightRenderer"))
    assert renderer["models"] == ["vanilla:skeleton", "vanilla:entity"]
    # a mod may keep its entity textures a folder deeper than vanilla does
    assert renderer["textures"] == ["crypt:model/entity/wight/main"]
    hat = next(l for l in index.links if l["cls"].endswith("WightHatLayer"))
    assert hat["models"] == ["vanilla:skeleton"]
    print("[ok] test_vanilla_model_reference")


def test_namespace_of_a_class_string():
    """A constant pool has no separators, so a printable run can glue the string's own length
    byte onto the namespace of a resource location."""
    known = ("alexsmobs",)
    assert MM._namespace("alexsmobs", known, "alexsmobs") == "alexsmobs"
    assert MM._namespace("4alexsmobs", known, "alexsmobs") == "alexsmobs"
    assert MM._namespace(".alexsmobs", known, "alexsmobs") == "alexsmobs"
    assert MM._namespace("", known, "alexsmobs") == "alexsmobs"
    assert MM._namespace("minecraft", known, "alexsmobs") == "minecraft"
    assert MM._namespace("othermod", known, "alexsmobs") == "othermod"
    print("[ok] test_namespace_of_a_class_string")


def test_emissive_textures():
    """A class that draws a layer and is named for a glow says its textures glow — which is the
    only way to know for a texture whose own name does not say it (`soul_vulture_flames_0`)."""
    index = MM.JarIndex(links=[
        {"cls": "com/x/client/layer/LayerSoulVultureGlow",
         "models": [], "textures": ["mod:entity/soul_vulture_flames_0"]},
        {"cls": "com/x/client/render/RenderSoulVulture$SpectreEyesLayer",
         "models": [], "textures": ["mod:entity/spectre_eyes"]},
        {"cls": "com/x/client/render/RenderSoulVulture",       # the mob's own skin: not a glow
         "models": [], "textures": ["mod:entity/soul_vulture"]},
        {"cls": "com/x/client/particle/GlowParticleProvider",  # a glow, but not a layer
         "models": [], "textures": ["mod:entity/spark"]},
    ])
    assert MM.emissive_textures(index) == frozenset({"mod:entity/soul_vulture_flames_0",
                                                     "mod:entity/spectre_eyes"})
    print("[ok] test_emissive_textures")


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------

def test_name_score():
    assert MM._name_score("grizzly_bear", "grizzly_bear")[0] == MM._EXACT
    assert MM._name_score("grizzly_bear", "GrizzlyBear".lower())[0] == MM._EXACT
    # the head noun counts for more than a shared adjective
    turtle = MM._name_score("arrau_turtle", "turtle_land")[0]
    box = MM._name_score("box_turtle", "tackle_box")[0]
    assert turtle > box
    # a counter is not a shared token
    assert MM._name_score("command_0", "crocodile_0")[0] == 0.0
    print("[ok] test_name_score")


def test_skin_candidates():
    textures = ["critters:entity/critter", "critters:entity/critter_snowy",
                "critters:entity/critter_eyes", "critters:entity/banner/critter",
                "critters:entity/fish/pond_fish", "critters:model/entity/critter/stone"]
    skins = MM._skin_candidates("critter", textures)
    best = [c.ref for c in skins]
    assert best[0] == "critters:entity/critter"
    # a layer of the mob and its banner stay offered, but below its skins
    assert best.index("critters:entity/critter_snowy") < best.index("critters:entity/critter_eyes")
    assert best.index("critters:entity/critter_eyes") < best.index("critters:entity/banner/critter")
    # a folder named after the mob counts even outside entity/
    assert "critters:model/entity/critter/stone" in best
    # another mob's texture is not offered at all
    assert "critters:entity/fish/pond_fish" not in best
    # what a renderer of the mob names is pulled up among its peers, but the texture named
    # exactly after the mob stays the default
    linked = [c.ref for c in
              MM._skin_candidates("critter", textures, ["critters:entity/critter_snowy"])]
    assert linked[0] == "critters:entity/critter"
    assert linked.index("critters:entity/critter_snowy") < \
        linked.index("critters:entity/critter_eyes")
    print("[ok] test_skin_candidates")


def test_model_candidates():
    sources = MM._model_sources(_LAYERS, [("critters", "geo/fish_small.geo.json")])
    assert "critter#main" in sources and "critter#eyes" not in sources     # main layers only
    assert "geo:critters:geo/fish_small.geo.json" in sources
    models = MM._model_candidates("critter", sources, set(), {})
    assert models[0].ref == "critter#main"
    # a model that is plainly another entity's is demoted, not dropped
    claimed = {"fish_small#main": "pond_fish"}
    demoted = MM._model_candidates("fish", sources, set(), claimed)
    assert [c.ref for c in demoted][-1] == "fish_small#main"
    # with nothing matching by name, the models laid out for the skin's size are the candidates
    by_size = MM._by_texture_size([], sources, (32, 32))
    assert [c.ref for c in by_size] == ["fish_small#main"]   # the synthetic one is left out
    print("[ok] test_model_candidates")


def test_pose_score():
    assert MM._pose_score(None) > MM._pose_score("ground_idle")
    assert MM._pose_score("ground_idle") > MM._pose_score("attack_blast_breath")
    print("[ok] test_pose_score")


def test_accept():
    names = ["critter"]
    strong = [MM.Candidate(ref="critters:entity/critter", score=MM._EXACT, why="name")]
    weak = [MM.Candidate(ref="critters:entity/other", score=10.0, why="tokens")]
    model = [MM.Candidate(ref="critter#main", score=MM._EXACT, why="name")]
    # a class of its own, a model of its own, or an entity texture of its exact name
    assert MM._accept("critter", strong, [], names)
    assert MM._accept("pond_fish", strong, [], [])
    assert MM._accept("whatever", strong, model, [])
    # a lang key that owns nothing is not an entity
    assert not MM._accept("variant_blue", weak, [], names)
    assert not MM._accept("critter", [], model, names)
    # an exact texture outside an entity folder is not enough on its own
    outside = [MM.Candidate(ref="critters:models/critter/alex", score=MM._EXACT, why="name")]
    assert not MM._accept("alex", outside, [], [])
    print("[ok] test_accept")


# ---------------------------------------------------------------------------
# the whole list
# ---------------------------------------------------------------------------

def test_jar_mobs():
    jar = _critter_jar()
    extract = tempfile.mkdtemp(prefix="mcmax_mod_mobs_")
    try:
        pack = ZipResourcePack(jar, cache_dir=extract)
        # the jar has no client jar here, so the layers are injected
        MM.mod_models._MEMO[MM.mod_models._signature(jar, None)] = _LAYERS
        found = MM.jar_mobs(jar, pack, None, None)
    finally:
        MM.mod_models._MEMO.clear()
        MM._INDEX_MEMO.clear()
        if pack._zip is not None:                 # Windows keeps the file locked otherwise
            pack._zip.close()
        os.unlink(jar)
    by_id = {m.entity_id: m for m in found}
    assert set(by_id) == {"critter", "pond_fish"}
    critter = by_id["critter"]
    assert critter.id == "modmob:critters:critter"
    assert (critter.label, critter.mod_label) == ("Critter", "Critters")
    assert critter.model == "critter#main"
    assert critter.skin == "critters:entity/critter"
    assert [c.ref for c in critter.skins][:2] == ["critters:entity/critter",
                                                  "critters:entity/critter_snowy"]
    assert critter.extra_layers == ["critter#eyes"]
    # the fish has no model of its own name, so the one laid out for its texture size wins
    fish = by_id["pond_fish"]
    assert fish.skin == "critters:entity/fish/pond_fish"
    assert fish.model == "fish_small#main"
    assert fish.models[0].why.endswith("size")
    print("[ok] test_jar_mobs")


def _part(cubes, children=(), pose=(0.0,) * 6 + (1.0,) * 3):
    return {"pose": list(pose), "cubes": list(cubes), "children": [list(c) for c in children]}


def _cube(origin=(-2.0, -2.0, -2.0), size=(4.0, 4.0, 4.0), uv=(0.0, 0.0)):
    return {"origin": list(origin), "size": list(size), "grow": [0.0, 0.0, 0.0],
            "mirror": False, "uv": list(uv), "uv_scale": [1.0, 1.0], "faces": None}


def test_bake():
    """A mob bakes through the shared entity baker, with its part tree as the rig."""
    layers = {
        "critter#main": {
            "model": "critter", "layer": "main", "source": "citadel",
            "owner": "com/example/critters/client/model/CritterModel",
            "texture_size": None,                 # Citadel models often do not say
            "root": _part([], [("body", _part([_cube()],
                                              [("head", _part([_cube(uv=(8.0, 0.0))]))],
                                              pose=(0.0, 12.0, 0.0) + (0.0,) * 3 + (1.0,) * 3))]),
        },
    }
    jar = _critter_jar()
    extract = tempfile.mkdtemp(prefix="mcmax_mod_bake_")
    pack = None
    try:
        pack = ZipResourcePack(jar, cache_dir=extract)
        MM.mod_models._MEMO[MM.mod_models._signature(jar, None)] = layers
        found = MM.jar_mobs(jar, pack, None, None)
        critter = next(m for m in found if m.entity_id == "critter")
        # the texture size the model does not state comes from the skin's PNG (64x32 here)
        model = MM.imported_model(critter, pack, critter.model, critter.skin)
        assert model.texture_size == (64.0, 32.0)
        assert [b.name for b in model.bones] == ["body"]
        geo, bones = MM.bake(critter, pack)
        assert len(geo.faces) == 12                       # two cubes, six faces each
        assert {"body", "head"} <= {b.name for b in bones}   # plus the rig's own root
        assert {f.texture for f in geo.faces} == {"critters:entity/critter"}
        # an explicit choice from the mob's own candidates is honoured
        snowy = MM.bake_entity(critter.id, pack, None, {"skin": "critters:entity/critter_snowy"})
        assert {f.texture for f in snowy[0].faces} == {"critters:entity/critter_snowy"}
        # an unknown choice falls back to the mob's best instead of failing
        odd = MM.bake_entity(critter.id, pack, None, {"skin": "nope", "model": "nope"})
        assert {f.texture for f in odd[0].faces} == {"critters:entity/critter"}
    finally:
        MM.mod_models._MEMO.clear()
        MM._INDEX_MEMO.clear()
        if pack is not None and pack._zip is not None:
            pack._zip.close()
        os.unlink(jar)
    print("[ok] test_bake")


def main():
    test_index_jar()
    test_vanilla_model_reference()
    test_namespace_of_a_class_string()
    test_emissive_textures()
    test_name_score()
    test_skin_candidates()
    test_model_candidates()
    test_pose_score()
    test_accept()
    test_jar_mobs()
    test_bake()
    print("all mod mob tests passed")


if __name__ == "__main__":
    main()
