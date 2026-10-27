"""Tests for the variation axes of a mod mob (no Blender, no game files): the model/pose/skin
axes, the layers a mod builds beside the main one, the overlays drawn on the skin, and what a
selection changes in the baked result."""

import os
import sys
import tempfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import mod_mobs as MM, mod_variants as MV  # noqa: E402
from core.mc_model import LayeredResourcePack, ZipResourcePack  # noqa: E402
from test_mod_mobs import _class, _cube, _mod_jar, _part, _png  # noqa: E402


_GEO = {"format_version": "1.12.0", "minecraft:geometry": [{
    "description": {"identifier": "geometry.sprite", "texture_width": 64,
                    "texture_height": 32},
    "bones": [
        {"name": "body", "pivot": [0, 8, 0],
         "cubes": [{"origin": [-4, 4, -4], "size": [8, 8, 8], "uv": [0, 0]}]},
        {"name": "wing", "parent": "body", "pivot": [4, 8, 0],
         "cubes": [{"origin": [4, 6, -4], "size": [8, 0, 8], "uv": [0, 16]}]},
    ]}]}

_ANIM = {"format_version": "1.8.0", "animations": {
    "animation.sprite.flap": {"loop": True, "animation_length": 1.0, "bones": {
        "wing": {"rotation": {"0.0": [0, 0, 0], "0.5": [0, 0, 60], "1.0": [0, 0, 0]}}}},
    # an animation of another mob of the same mod: its bones are not this model's
    "animation.golem.stomp": {"bones": {"leg": {"rotation": {"0.5": [30, 0, 0]}},
                                        "foot": {"rotation": {"0.5": [30, 0, 0]}}}},
    # never leaves the rest pose, so it is not a pose
    "animation.sprite.hold": {"bones": {"wing": {"rotation": {"0.0": [0, 0, 0]}}}},
}}


def _critter_jar() -> str:
    """A mob with skins, an eyes layer of its own and a glow overlay, a dragon shipped as a
    library of poses, and a GeckoLib mob with an animation file."""
    import json
    return _mod_jar({
        "META-INF/neoforge.mods.toml": b'[[mods]]\nmodId="critters"\ndisplayName="Critters"\n',
        "assets/critters/lang/en_us.json": json.dumps({
            "entity.critters.critter": "Critter",
            "entity.critters.wyvern": "Wyvern",
            "entity.critters.sprite": "Sprite",
        }).encode(),
        "assets/critters/geo/sprite.geo.json": json.dumps(_GEO).encode(),
        "assets/critters/animations/sprite.animation.json": json.dumps(_ANIM).encode(),
        "assets/critters/textures/entity/sprite.png": _png(64, 32),
        "assets/critters/textures/entity/critter.png": _png(64, 32),
        "assets/critters/textures/entity/critter_snowy.png": _png(64, 32),
        "assets/critters/textures/entity/critter_eyes.png": _png(64, 32),
        "assets/critters/textures/entity/critter_snowy_eyes.png": _png(64, 32),
        "assets/critters/textures/entity/critter_glowing.png": _png(64, 32),
        "assets/critters/textures/entity/wyvern.png": _png(64, 32),
        "com/example/critters/client/model/CritterModel.class": b"CritterModel",
        "com/example/critters/client/model/WyvernModel.class": b"WyvernModel",
    })


def _layers() -> dict:
    body = _part([], [("body", _part([_cube()], [("head", _part([_cube(uv=(8.0, 0.0))]))]))])
    eyes = _part([], [("body", _part([_cube()]))])
    return {
        "critter#main": {"model": "critter", "layer": "main", "source": "java",
                         "owner": "com/example/critters/client/model/CritterModel",
                         "texture_size": [64, 32], "root": body},
        "critter#eyes": {"model": "critter", "layer": "eyes", "source": "java",
                         "owner": "com/example/critters/client/model/CritterModel",
                         "texture_size": [64, 32], "root": eyes},
        "wyvern_idle#main": {"model": "wyvern_idle", "layer": "main", "source": "tabula",
                             "owner": "assets/critters/models/tabula/wyvern/wyvern_idle.tbl",
                             "mob": "wyvern", "pose": "idle",
                             "texture_size": [64, 32], "root": body},
        "wyvern_flying#main": {"model": "wyvern_flying", "layer": "main", "source": "tabula",
                               "owner": "assets/critters/models/tabula/wyvern/wyvern_flying.tbl",
                               "mob": "wyvern", "pose": "flying",
                               "texture_size": [64, 32], "root": body},
    }


class _Fixture:
    """A pack over the synthetic jar, with the extracted layers injected."""

    def __init__(self):
        self.jar = _critter_jar()
        self.extract = tempfile.mkdtemp(prefix="mcmax_mod_variants_")
        self.pack = ZipResourcePack(self.jar, cache_dir=self.extract)
        MM.mod_models._MEMO[MM.mod_models._signature(self.jar, None)] = _layers()
        self.mobs = {m.entity_id: m for m in MM.jar_mobs(self.jar, self.pack, None, None)}

    def close(self):
        MM.mod_models._MEMO.clear()
        MM._INDEX_MEMO.clear()
        MM._POSE_MEMO.clear()
        if self.pack._zip is not None:
            self.pack._zip.close()
        os.unlink(self.jar)


def _axis(cfg, axis_id):
    return next((a for a in cfg.axes if a.id == axis_id), None)


class _VanillaFixture:
    """A mob with no model of its own: its renderer names a vanilla one, and the model the mod
    does ship for it is an accessory. The client jar is faked by seeding jar_models' caches —
    the test needs no game files."""

    def __init__(self):
        import json
        from core import jar_models
        self.jar = _mod_jar({
            "META-INF/neoforge.mods.toml": b'[[mods]]\nmodId="crypt"\ndisplayName="Crypt"\n',
            "assets/crypt/lang/en_us.json": json.dumps({"entity.crypt.wight": "Wight"}).encode(),
            "assets/crypt/textures/entity/wight.png": _png(64, 32),
            # an accessory among the loose files, in the size its own model was drawn for
            "assets/crypt/textures/misc/wight_hat_worn.png": _png(64, 64),
            "com/x/client/render/WightRenderer.class": _class(
                "WightRenderer", ["net/minecraft/client/renderer/entity/SkeletonRenderer",
                                  "crypt:textures/entity/wight.png"]),
            "com/x/client/model/WightHatModel.class": _class("WightHatModel"),
        })
        self.client = _mod_jar({"dummy": b""})          # stands in for the client jar
        self.extract = tempfile.mkdtemp(prefix="mcmax_mod_vanilla_")
        self.mod_pack = ZipResourcePack(self.jar, cache_dir=self.extract)
        self.client_pack = ZipResourcePack(self.client, cache_dir=self.extract)
        self.pack = LayeredResourcePack([self.mod_pack, self.client_pack])
        hat = _part([], [("hat", _part([_cube(uv=(0.0, 0.0))]))])
        MM.mod_models._MEMO[MM.mod_models._signature(self.jar, self.client)] = {
            "wight_hat#main": {"model": "wight_hat", "layer": "main", "source": "java",
                               "owner": "com/x/client/model/WightHatModel",
                               "texture_size": [64, 64], "root": hat},
        }
        body = _part([], [("body", _part([_cube()], [("head", _part([_cube()]))]))])
        jar_models._SUPPORT_MEMO[jar_models._stat_key(self.client)] = True
        jar_models._MEMO[jar_models._jar_signature(self.client)] = {
            "skeleton#main": {"model": "skeleton", "layer": "main",
                              "owner": "net/minecraft/client/model/SkeletonModel",
                              "texture_size": [64, 32], "root": body},
        }
        self.mobs = {m.entity_id: m
                     for m in MM.jar_mobs(self.jar, self.pack, self.client, None)}

    def close(self):
        from core import jar_models
        MM.mod_models._MEMO.clear()
        MM._INDEX_MEMO.clear()
        MM._POSE_MEMO.clear()
        jar_models._MEMO.clear()
        jar_models._SUPPORT_MEMO.clear()
        for p in (self.mod_pack, self.client_pack):
            if p._zip is not None:
                p._zip.close()
        os.unlink(self.jar)
        os.unlink(self.client)


def test_axes_and_defaults():
    fix = _Fixture()
    try:
        cfg = MV.configure(fix.pack, fix.mobs["critter"], {}, None)
        skin = _axis(cfg, "skin")
        assert skin is not None and skin.default == "critters:entity/critter"
        assert [o.id for o in skin.options][:2] == ["critters:entity/critter",
                                                    "critters:entity/critter_snowy"]
        # the layer the model builds beside the main one is on, with its own texture
        eyes = _axis(cfg, "layer:eyes")
        assert eyes is not None and eyes.default == "critters:entity/critter_eyes"
        assert eyes.options[0].id == MV.OFF
        assert cfg.resolved["layer:eyes"] == "critters:entity/critter_eyes"
        # its faces are baked on top of the body's
        assert len(cfg.geo.faces) == 18            # 12 body + 6 eyes layer
        # an eyes layer is drawn emissive in the game, so its faces glow with their own texture
        eyes_faces = [f for f in cfg.geo.faces
                      if f.texture == "critters:entity/critter_eyes"]
        assert len(eyes_faces) == 6
        assert all(f.overlays == (("critters:entity/critter_eyes", True),) for f in eyes_faces)
        # a glow texture of the mob is an overlay of the skin, and it glows
        glow = _axis(cfg, "overlay:glowing")
        assert glow is not None and glow.default == "critters:entity/critter_glowing"
        assert ("critters:entity/critter_glowing", True) in \
            next(f for f in cfg.geo.faces if f.texture == "critters:entity/critter").overlays
    finally:
        fix.close()
    print("[ok] test_axes_and_defaults")


def test_selection_changes_the_bake():
    fix = _Fixture()
    try:
        cfg = MV.configure(fix.pack, fix.mobs["critter"],
                           {"skin": "critters:entity/critter_snowy", "layer:eyes": MV.OFF,
                            "overlay:glowing": MV.OFF}, None)
        assert cfg.resolved["skin"] == "critters:entity/critter_snowy"
        assert cfg.resolved["layer:eyes"] == MV.OFF
        assert len(cfg.geo.faces) == 12                       # the layer is gone
        assert {f.texture for f in cfg.geo.faces} == {"critters:entity/critter_snowy"}
        assert all(not f.overlays for f in cfg.geo.faces)
        # the eyes layer follows the chosen skin: snowy eyes belong to the snowy skin
        assert _axis(cfg, "layer:eyes").default == "critters:entity/critter_snowy_eyes"
    finally:
        fix.close()
    print("[ok] test_selection_changes_the_bake")


def test_pack_random_textures_over_a_mod_mob():
    """A resource pack's OptiFine random textures under the mod's namespace give the mod mob a
    texture axis, with Auto following the pack's rules."""
    fix = _Fixture()
    rp = _mod_jar({
        "assets/critters/optifine/random/entity/critter2.png": _png(64, 32),
        "assets/critters/optifine/random/entity/critter3.png": _png(64, 32),
        "assets/critters/optifine/random/entity/critter.properties":
            b"#Swamp\ntextures.1=2\nbiomes.1=swamp\n#Rest\ntextures.2=1 3\n",
    })
    rp_pack = ZipResourcePack(rp, cache_dir=fix.extract)
    try:
        pack = LayeredResourcePack([rp_pack, fix.pack])
        cfg = MV.configure(pack, fix.mobs["critter"], {"overlay:glowing": MV.OFF,
                                                       "layer:eyes": MV.OFF}, None)
        axis = _axis(cfg, "tex:critters:entity/critter")
        assert axis is not None, [a.id for a in cfg.axes]
        assert [o.id for o in axis.options] == ["__auto__", "1", "2", "3"]
        assert {"seed", "biome"} <= cfg.context and "swamp" in cfg.biomes
        swamp = MV.configure(pack, fix.mobs["critter"], {"biome": "swamp", "layer:eyes": MV.OFF,
                                                         "overlay:glowing": MV.OFF}, None)
        assert {f.texture for f in swamp.geo.faces} == \
            {"critters:../optifine/random/entity/critter2"}
        third = MV.configure(pack, fix.mobs["critter"], {"tex:critters:entity/critter": "3",
                                                         "layer:eyes": MV.OFF,
                                                         "overlay:glowing": MV.OFF}, None)
        assert {f.texture for f in third.geo.faces} == \
            {"critters:../optifine/random/entity/critter3"}
    finally:
        if rp_pack._zip is not None:
            rp_pack._zip.close()
        os.unlink(rp)
        fix.close()
    print("[ok] test_pack_random_textures_over_a_mod_mob")


def test_pose_axis():
    fix = _Fixture()
    try:
        cfg = MV.configure(fix.pack, fix.mobs["wyvern"], {}, None)
        assert _axis(cfg, "model") is None          # one model, so no axis for it
        pose = _axis(cfg, "pose")
        assert pose is not None
        assert {o.id for o in pose.options} == {"idle", "flying"}
        assert pose.default == "idle"               # an idle pose is the default one
        assert cfg.resolved["pose"] == "idle"
        flying = MV.configure(fix.pack, fix.mobs["wyvern"], {"pose": "flying"}, None)
        assert flying.resolved["pose"] == "flying"
    finally:
        fix.close()
    print("[ok] test_pose_axis")


def test_animation_pose_axis():
    """A GeckoLib model's poses come from the mod's animation file for it: rest plus one frame
    of every animation that moves the model's own bones."""
    fix = _Fixture()
    try:
        cfg = MV.configure(fix.pack, fix.mobs["sprite"], {}, None)
        pose = _axis(cfg, "pose")
        assert pose is not None
        # the animation of another mob and the one that holds the rest pose are not offered
        assert [o.id for o in pose.options] == ["default", "animation.sprite.flap"]
        assert [o.label for o in pose.options] == ["Default", "Flap"]
        assert pose.default == "default" and cfg.resolved["pose"] == "default"
        rest = [tuple(round(c, 4) for c in v) for f in cfg.geo.faces for v in f.verts]

        flapping = MV.configure(fix.pack, fix.mobs["sprite"],
                                {"pose": "animation.sprite.flap"}, None)
        assert flapping.resolved["pose"] == "animation.sprite.flap"
        assert len(flapping.geo.faces) == len(cfg.geo.faces)      # same geometry, bent
        posed = [tuple(round(c, 4) for c in v) for f in flapping.geo.faces for v in f.verts]
        assert posed != rest
        # the pose bends the bone the animation names, and only that one
        ref = next(o.id for o in _axis(cfg, "model").options) if _axis(cfg, "model") \
            else fix.mobs["sprite"].model
        model = MM.imported_model(fix.mobs["sprite"], fix.pack, ref,
                                  "critters:entity/sprite", None, "animation.sprite.flap")
        bones = {b.name: b for b in [model.bones[0]] + list(model.bones[0].children)}
        assert bones["wing"].rotate == (0.0, 0.0, 60.0)
        assert bones["body"].rotate == (0.0, 0.0, 0.0)
    finally:
        fix.close()
    print("[ok] test_animation_pose_axis")


def test_vanilla_body_with_an_accessory():
    """A mob whose renderer names a vanilla model wears it, and the model the mod ships for it
    becomes a layer over that body (Quark's forgotten: a skeleton with a hat)."""
    fix = _VanillaFixture()
    try:
        mob = fix.mobs["wight"]
        assert [c.ref for c in mob.models] == ["vanilla:skeleton", "wight_hat#main"]
        cfg = MV.configure(fix.pack, mob, {}, None)
        assert cfg.resolved["model"] == "vanilla:skeleton"
        # the accessory is on by default (the game always draws it) and wears the texture of
        # its own size, not the mob's skin
        hat = _axis(cfg, "layer:hat")
        assert hat is not None and hat.default == "crypt:misc/wight_hat_worn"
        assert cfg.resolved["layer:hat"] == "crypt:misc/wight_hat_worn"
        # a loose-folder texture is a layer's, never a skin's
        assert _axis(cfg, "skin") is None
        assert cfg.resolved["skin"] == "crypt:entity/wight"
        assert {f.texture for f in cfg.geo.faces} == {"crypt:entity/wight",
                                                      "crypt:misc/wight_hat_worn"}
        assert len(cfg.geo.faces) == 18                 # 2 body cubes + 1 hat cube
        assert {b.name for b in cfg.bones} >= {"body", "head"}
        # the mod's own model stays on the Model axis as the alternative it is
        assert [o.id for o in _axis(cfg, "model").options] == ["vanilla:skeleton",
                                                               "wight_hat#main"]
    finally:
        fix.close()
    print("[ok] test_vanilla_body_with_an_accessory")


def test_configure_entity():
    fix = _Fixture()
    try:
        cfg = MV.configure_entity(fix.pack, "modmob:critters:critter", None, None)
        assert cfg is not None and cfg.geo is not None and cfg.bones
        assert MV.configure_entity(fix.pack, "modmob:critters:nope", None, None) is None
        # no rules to evaluate, so the constructor asks for no world context
        assert cfg.context == set() and cfg.biomes == []
    finally:
        fix.close()
    print("[ok] test_configure_entity")


def main():
    test_axes_and_defaults()
    test_selection_changes_the_bake()
    test_pack_random_textures_over_a_mod_mob()
    test_pose_axis()
    test_animation_pose_axis()
    test_vanilla_body_with_an_accessory()
    test_configure_entity()
    print("all mod variant tests passed")


if __name__ == "__main__":
    main()
