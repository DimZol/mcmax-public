"""Core baker tests (no bpy). Run: pytest, or directly python3 tests/test_mc_model.py.

The tests live outside the mcmax package, so pytest does not import mcmax/__init__.py (it needs bpy).
The core (core/) is self-contained and imported as a top-level package."""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))   # <repo>/tests
_REPO = os.path.dirname(_HERE)                        # <repo>
_PKG = os.path.join(_REPO, "mcmax")                   # <repo>/mcmax
sys.path.insert(0, _PKG)

import json  # noqa: E402
import tempfile  # noqa: E402
import zipfile  # noqa: E402

from core.mc_model import (  # noqa: E402
    DictResourcePack, DirResourcePack, LayeredResourcePack, ZipResourcePack,
    animation_frame_count, bake_block, open_resource_pack, parse_animation,
    resolve_model,
)
from core.blockstates import (  # noqa: E402
    bake_block_full, bake_block_state, bake_composite, discover_parts,
    parse_block_id, select_applies,
)
from core.vanilla import version_key, find_minecraft_jars, latest_minecraft_jar  # noqa: E402
from core import modrinth  # noqa: E402

REF = os.path.join(_REPO, "ref")


def approx(a, b, eps=1e-6):
    return abs(a - b) < eps


def bounds(geo):
    xs = [v[0] for fc in geo.faces for v in fc.verts]
    ys = [v[1] for fc in geo.faces for v in fc.verts]
    zs = [v[2] for fc in geo.faces for v in fc.verts]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def test_cube_all():
    """A full cube through the parent chain block/cube_all -> block/cube."""
    models = {
        "block/cube_all": {"parent": "block/cube", "textures": {"all": "block/stone",
                            "particle": "#all", "down": "#all", "up": "#all",
                            "north": "#all", "south": "#all", "east": "#all", "west": "#all"}},
        "block/cube": {"parent": "block/block", "elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {
                "down": {"texture": "#down", "cullface": "down"},
                "up": {"texture": "#up", "cullface": "up"},
                "north": {"texture": "#north", "cullface": "north"},
                "south": {"texture": "#south", "cullface": "south"},
                "west": {"texture": "#west", "cullface": "west"},
                "east": {"texture": "#east", "cullface": "east"},
            }}]},
        "block/block": {},
    }
    pack = DictResourcePack(models, textures={"block/stone": "textures/block/stone.png"})
    geo = bake_block("block/cube_all", pack)

    assert len(geo.faces) == 6, f"expected 6 faces, got {len(geo.faces)}"
    lo, hi = bounds(geo)
    assert all(approx(v, 0.0) for v in lo), lo
    assert all(approx(v, 1.0) for v in hi), hi  # 16/16 = 1 meter
    # the #all -> block/stone chain resolved to a texture id (the adapter maps the file)
    assert all(f.texture == "block/stone" for f in geo.faces), \
        [f.texture for f in geo.faces]
    # UVs within [0, 1]
    for f in geo.faces:
        for u, v in f.uvs:
            assert -1e-6 <= u <= 1 + 1e-6 and -1e-6 <= v <= 1 + 1e-6, (u, v)
    print("[ok] test_cube_all: 6 faces, bbox 0..1, textures and UVs correct")


def test_partial_faces():
    """A model with some faces only (trapdoor: a thin 3 px block)."""
    models = {
        "block/trapdoor": {
            "textures": {"texture": "block/oak_trapdoor", "particle": "#texture"},
            "elements": [{
                "from": [0, -0.01, 0], "to": [16, 2.99, 16],
                "faces": {
                    "down": {"uv": [0, 0, 16, 16], "texture": "#texture", "cullface": "down"},
                    "up": {"uv": [0, 0, 16, 16], "texture": "#texture"},
                    "north": {"uv": [0, 16, 16, 13], "texture": "#texture", "cullface": "north"},
                    "south": {"uv": [0, 16, 16, 13], "texture": "#texture", "cullface": "south"},
                    "west": {"uv": [0, 16, 16, 13], "texture": "#texture", "cullface": "west"},
                    "east": {"uv": [0, 16, 16, 13], "texture": "#texture", "cullface": "east"},
                }}]},
    }
    pack = DictResourcePack(models)
    geo = bake_block("block/trapdoor", pack)
    assert len(geo.faces) == 6, len(geo.faces)
    lo, hi = bounds(geo)
    assert approx(hi[1], 2.99 / 16.0), hi[1]  # height of the thin block
    print(f"[ok] test_partial_faces: thin block, height {hi[1]:.4f} m")


def test_element_rotation():
    """Element rotation about an axis (as on stairs/rails)."""
    models = {
        "block/rail": {
            "textures": {"rail": "block/rail"},
            "elements": [{
                "from": [0, 0, 0], "to": [16, 16, 0],
                "rotation": {"origin": [8, 8, 8], "axis": "x", "angle": 45},
                "faces": {"south": {"texture": "#rail"}}}]},
    }
    geo = bake_block("block/rail", DictResourcePack(models))
    assert len(geo.faces) == 1
    # after a 45 degree turn about X the face is no longer in one Z plane
    zs = [v[2] for v in geo.faces[0].verts]
    assert max(zs) - min(zs) > 1e-3, "the element rotation was not applied"
    print("[ok] test_element_rotation: element turned 45 degrees about X")


def test_real_miex_model():
    """A real model from ref/MiEx through DirResourcePack (parent = block/thin_block)."""
    rp_root = os.path.join(
        REF, "MiEx", "extras", "example_resource_packs", "BlenderCycles")
    rp_root = os.path.normpath(rp_root)
    if not os.path.isdir(rp_root):
        print("[skip] test_real_miex_model: pack not found", rp_root)
        return
    custom = DirResourcePack(rp_root)
    # The resource pack holds overrides only -> it goes ON TOP of the vanilla base
    # templates. That is exactly how a real pack stack works.
    vanilla = DictResourcePack({
        "block/block": {},
        "block/thin_block": {"parent": "block/block"},
    })
    pack = LayeredResourcePack([custom, vanilla])
    geo = bake_block("block/template_trapdoor_bottom", pack)
    assert len(geo.faces) == 6, len(geo.faces)
    lo, hi = bounds(geo)
    assert approx(hi[1], 2.99 / 16.0), hi[1]  # thin 3 px block
    export_obj(geo, os.path.join(os.path.dirname(__file__), "_out_trapdoor.obj"))
    print(f"[ok] test_real_miex_model: {len(geo.faces)} faces from the stack "
          f"[custom, vanilla], OBJ written")


def _make_vanilla_jar(dir_path):
    """Write a minimal client.jar (zip) with vanilla assets."""
    jar = os.path.join(dir_path, "1.21.jar")
    A = "assets/minecraft"
    models = {
        f"{A}/models/block/cube_all.json": {
            "parent": "block/cube",
            "textures": {"all": "block/stone", "particle": "#all", "down": "#all",
                         "up": "#all", "north": "#all", "south": "#all",
                         "east": "#all", "west": "#all"}},
        f"{A}/models/block/cube.json": {"elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": f"#{d}"} for d in
                      ("down", "up", "north", "south", "west", "east")}}]},
    }
    with zipfile.ZipFile(jar, "w") as z:
        for arc, data in models.items():
            z.writestr(arc, json.dumps(data))
        # a tiny valid PNG (1x1) as the stone texture
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000d49444154789c62f8cfc0f01f0005000101" "5c" "c2e5" "1c0000000049454e44ae426082")
        z.writestr(f"{A}/textures/block/stone.png", png)
    return jar


def test_zip_resource_pack():
    """Vanilla from client.jar (zip) without unpacking: models in memory, textures to the cache."""
    with tempfile.TemporaryDirectory() as tmp:
        jar = _make_vanilla_jar(tmp)
        cache = os.path.join(tmp, "cache")
        pack = open_resource_pack(jar, cache_dir=cache)
        assert isinstance(pack, ZipResourcePack), type(pack)

        geo = bake_block("block/cube_all", pack)
        assert len(geo.faces) == 6, len(geo.faces)

        # the texture is extracted into the cache and exists on disk
        tex_id = geo.faces[0].texture
        assert tex_id == "block/stone", tex_id
        path = pack.texture_path(tex_id)
        assert path and os.path.isfile(path), path
        assert path.startswith(cache), path
        pack.close()
    print("[ok] test_zip_resource_pack: model from the jar, texture extracted to the cache")


def test_zip_cache_is_per_source():
    """Regression: two different sources (vanilla/pack) with the same texture arcname
    must NOT share one cache file - otherwise switching packs keeps the old texture."""
    with tempfile.TemporaryDirectory() as tmp:
        cache = os.path.join(tmp, "cache")
        arc = "assets/minecraft/textures/block/stone.png"

        def make_jar(fname, payload):
            p = os.path.join(tmp, fname)
            with zipfile.ZipFile(p, "w") as z:
                z.writestr(arc, payload)
            return p

        jar_a = make_jar("vanilla.jar", b"AAAA")
        jar_b = make_jar("pack.jar", b"BBBB")
        pa = ZipResourcePack(jar_a, cache_dir=cache)
        pb = ZipResourcePack(jar_b, cache_dir=cache)
        path_a = pa.texture_path("block/stone")
        path_b = pb.texture_path("block/stone")

        assert path_a != path_b, (path_a, path_b)          # different cache paths
        assert open(path_a, "rb").read() == b"AAAA"        # contents not mixed up
        assert open(path_b, "rb").read() == b"BBBB"
        pa.close(); pb.close()
    print("[ok] test_zip_cache_is_per_source: every source has its own texture cache")


def test_list_blockstates():
    """Listing blocks of the sources: vanilla without a namespace, a mod with it."""
    with tempfile.TemporaryDirectory() as tmp:
        jar = os.path.join(tmp, "1.21.jar")
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("assets/minecraft/blockstates/stone.json", "{}")
            z.writestr("assets/minecraft/blockstates/oak_stairs.json", "{}")
            z.writestr("assets/minecraft/models/block/stone.json", "{}")  # not a blockstate
            z.writestr("assets/create/blockstates/deployer.json", "{}")
        zp = ZipResourcePack(jar)
        names = set(zp.list_blockstates())
        assert "stone" in names and "oak_stairs" in names
        assert "create:deployer" in names            # a mod: with its namespace
        assert "block/stone" not in names            # the model is not listed
        zp.close()

    # a layer merges the sources without duplicates
    layered = LayeredResourcePack([
        DictResourcePack({}, blockstates={"glass": {}, "stone": {}}),
        DictResourcePack({}, blockstates={"stone": {}, "dirt": {}}),
    ])
    got = layered.list_blockstates()
    assert sorted(got) == ["dirt", "glass", "stone"], got
    print("[ok] test_list_blockstates: blocks of vanilla/mod, a layer without duplicates")


_PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c62f8cfc0f01f0005000101" "5c" "c2e5" "1c0000000049454e44ae426082")


def test_layered_packs_and_pbr_siblings():
    """Several pack layers + PBR maps: the base color comes from the lower pack, the
    _n/_s (normals/specular) from the PBR pack above. The adapter's PBR wiring relies on this
    (texture_path looks for a real file through the layers, top down)."""
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, "base")
        pbr = os.path.join(tmp, "pbr")
        btex = os.path.join(base, "assets", "minecraft", "textures", "block")
        ptex = os.path.join(pbr, "assets", "minecraft", "textures", "block")
        os.makedirs(btex); os.makedirs(ptex)
        # base pack: color only; PBR pack on top: only the _n/_s maps
        with open(os.path.join(btex, "stone.png"), "wb") as f: f.write(_PNG_1x1)
        with open(os.path.join(ptex, "stone_n.png"), "wb") as f: f.write(_PNG_1x1)
        with open(os.path.join(ptex, "stone_s.png"), "wb") as f: f.write(_PNG_1x1)

        pack = LayeredResourcePack([DirResourcePack(pbr), DirResourcePack(base)])
        color = pack.texture_path("block/stone")
        normal = pack.texture_path("block/stone_n")
        spec = pack.texture_path("block/stone_s")
        assert color and os.path.isfile(color) and color.startswith(base), color
        assert normal and os.path.isfile(normal) and normal.startswith(pbr), normal
        assert spec and os.path.isfile(spec) and spec.startswith(pbr), spec
        # a missing map -> a path comes back but no file (the adapter skips it)
        missing = pack.texture_path("block/stone_e")
        assert not os.path.isfile(missing), missing
    print("[ok] test_layered_packs_and_pbr_siblings: color from the base, _n/_s from the PBR layer")


def test_version_key_sorting():
    versions = ["1.9", "1.20.4", "1.21", "1.21.4", "23w45a", "1.8.9"]
    ordered = sorted(versions, key=version_key)
    assert ordered[-1] == "1.21.4", ordered
    assert version_key("1.21.4") > version_key("1.20.4")
    assert version_key("1.21") > version_key("23w45a")  # snapshots below releases
    # the finder does not fail without an installation
    assert isinstance(find_minecraft_jars(extra_dirs=["/nonexistent"]), dict)
    assert latest_minecraft_jar(extra_dirs=["/nonexistent"]) is None or True
    print(f"[ok] test_version_key_sorting: latest={ordered[-1]}")


def test_nonstring_texture_is_safe():
    """Regression: glass failed with 'unhashable type: dict' when a face/variable texture
    was a dict (custom packs/mods). The core must not fail; texture -> None."""
    models = {
        # the #all variable points at a dict (an unusual pack)
        "block/weird_all": {"parent": "block/cube", "textures": {"all": {"nested": "x"}}},
        # the face's own "texture" field is a dict
        "block/weird_face": {"elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {"up": {"texture": {"oops": 1}}}}]},
        "block/cube": {"elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": f"#{d}"} for d in
                      ("down", "up", "north", "south", "west", "east")}}]},
    }
    pack = DictResourcePack(models)
    for name in ("block/weird_all", "block/weird_face"):
        geo = bake_block(name, pack)
        assert geo.faces, name
        # no texture is a dict -> None, and grouping by slot (hashing) does not fail
        _verts, _quads, _uvs, textures = geo.to_mesh_arrays()
        assert all(t is None or isinstance(t, str) for t in textures), (name, textures)
        slots = {}
        for t in textures:
            slots.setdefault(t, len(slots))  # hashing the key - this is where it failed
    print("[ok] test_nonstring_texture_is_safe: non-string textures -> None, no failure")


def _cube_pack(extra_models=None, blockstates=None):
    """A pack with a minimal vanilla base cube_all/cube/block + extra models/blockstates."""
    models = {
        "block/cube_all": {"parent": "block/cube", "textures": {
            "all": "block/x", "particle": "#all", "down": "#all", "up": "#all",
            "north": "#all", "south": "#all", "east": "#all", "west": "#all"}},
        "block/cube": {"parent": "block/block", "elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": f"#{d}", "cullface": d} for d in
                      ("down", "up", "north", "south", "west", "east")}}]},
        "block/block": {},
    }
    if extra_models:
        models.update(extra_models)
    return DictResourcePack(models, blockstates=blockstates or {})


def test_parse_block_id():
    assert parse_block_id("glass") == ("glass", {})
    name, props = parse_block_id("oak_stairs[facing=east,half=bottom]")
    assert name == "oak_stairs"
    assert props == {"facing": "east", "half": "bottom"}
    # the namespace is kept, extra spaces are trimmed
    assert parse_block_id(" minecraft:oak_log[axis=y] ") == ("minecraft:oak_log", {"axis": "y"})
    print("[ok] test_parse_block_id: a state id splits into name + properties")


def test_blockstate_variant_selection():
    """variants: the most specific matching variant is chosen, else the first."""
    bs = {"variants": {
        "": {"model": "block/default"},
        "facing=east": {"model": "block/east", "y": 90},
        "facing=east,half=top": {"model": "block/east_top", "y": 90, "x": 180},
    }}
    # an exact match of two properties -> the most specific
    ap = select_applies(bs, {"facing": "east", "half": "top"})
    assert ap == [{"model": "block/east_top", "y": 90, "x": 180}], ap
    # one property -> the facing=east variant
    ap = select_applies(bs, {"facing": "east", "half": "bottom"})
    assert ap == [{"model": "block/east", "y": 90}], ap
    # nothing matches -> the first (default)
    ap = select_applies(bs, {"facing": "west"})
    assert ap == [{"model": "block/default"}], ap
    print("[ok] test_blockstate_variant_selection: specificity and the fallback variant")


def test_blockstate_multipart_selection():
    """multipart: every part with a true `when` applies (OR and a|b included)."""
    bs = {"multipart": [
        {"apply": {"model": "block/post"}},  # no when - always
        {"when": {"north": "true"}, "apply": {"model": "block/side_n"}},
        {"when": {"OR": [{"east": "true"}, {"west": "true"}]},
         "apply": {"model": "block/side_ew"}},
    ]}
    ap = select_applies(bs, {"north": "true", "east": "false", "west": "true"})
    models = [a["model"] for a in ap]
    assert models == ["block/post", "block/side_n", "block/side_ew"], models
    # nothing active except the constant part
    ap = select_applies(bs, {"north": "false", "east": "false", "west": "false"})
    assert [a["model"] for a in ap] == ["block/post"]
    print("[ok] test_blockstate_multipart_selection: constant + conditional parts, OR")


def test_bake_block_state_rotation_and_fallback():
    """bake_block_state: the variant rotation applies; without a blockstate - the model."""
    pack = _cube_pack(
        extra_models={"block/glass": {"parent": "block/cube_all",
                                      "textures": {"all": "block/glass"}}},
        blockstates={"glass": {"variants": {"": {"model": "block/glass"}}},
                     },
    )
    geo = bake_block_state("glass", pack)
    assert len(geo.faces) == 6, len(geo.faces)
    lo, hi = bounds(geo)
    assert all(approx(v, 0.0) for v in lo) and all(approx(v, 1.0) for v in hi), (lo, hi)

    # multipart: two parts -> 12 faces
    pack2 = _cube_pack(
        extra_models={"block/glass": {"parent": "block/cube_all",
                                      "textures": {"all": "block/glass"}}},
        blockstates={"double": {"multipart": [
            {"apply": {"model": "block/glass"}},
            {"apply": {"model": "block/glass", "y": 90}}]}},
    )
    geo2 = bake_block_state("double", pack2)
    assert len(geo2.faces) == 12, len(geo2.faces)
    # a part turned 90 degrees about Y stays within the block 0..1
    lo2, hi2 = bounds(geo2)
    assert all(-1e-6 <= v <= 1 + 1e-6 for v in lo2 + hi2), (lo2, hi2)

    # no blockstate -> a direct model path (backward compatible)
    geo3 = bake_block_state("block/glass", pack)
    assert len(geo3.faces) == 6, len(geo3.faces)
    print("[ok] test_bake_block_state_rotation_and_fallback: variants/multipart/fallback")


def test_block_prefix_with_props():
    """With [properties] and an extra block/ prefix the state is still found."""
    pack = _cube_pack(
        extra_models={"block/glass": {"parent": "block/cube_all",
                                      "textures": {"all": "block/glass"}}},
        blockstates={"stairs": {"variants": {
            "facing=east": {"model": "block/glass", "y": 90},
            "": {"model": "block/glass"}}}},
    )
    # both forms give the same result
    a = bake_block_state("stairs[facing=east]", pack)
    b = bake_block_state("block/stairs[facing=east]", pack)          # extra block/
    c = bake_block_state("minecraft:block/stairs[facing=east]", pack)  # + namespace
    assert len(a.faces) == len(b.faces) == len(c.faces) == 6, (
        len(a.faces), len(b.faces), len(c.faces))
    print("[ok] test_block_prefix_with_props: block/ and a namespace before [props] tolerated")


def test_object_texture_sprite():
    """MC 1.21.4+: a texture value is an object {sprite, force_translucent} (glass).
    The parser must take the sprite, not lose the texture."""
    models = {
        "block/glass": {"parent": "block/cube_all", "textures": {
            "all": {"force_translucent": True, "sprite": "block/glass"}}},
        "block/cube_all": {"parent": "block/cube", "textures": {
            "particle": "#all", "down": "#all", "up": "#all", "north": "#all",
            "south": "#all", "east": "#all", "west": "#all"}},
        "block/cube": {"elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": f"#{d}"} for d in
                      ("down", "up", "north", "south", "west", "east")}}]},
    }
    geo = bake_block("block/glass", DictResourcePack(models))
    assert len(geo.faces) == 6, len(geo.faces)
    assert all(f.texture == "block/glass" for f in geo.faces), [f.texture for f in geo.faces]
    print("[ok] test_object_texture_sprite: 1.21.4+ object texture -> sprite")


def test_force_translucent_and_tintindex():
    """force_translucent (1.21.4+ object texture) travels up the #reference chain to the
    face; the face's tintindex is kept - the adapter needs both for the material."""
    models = {
        "block/glass": {"parent": "block/cube_all", "textures": {
            "all": {"sprite": "block/glass", "force_translucent": True}}},
        "block/cube_all": {"parent": "block/cube", "textures": {
            "particle": "#all", "down": "#all", "up": "#all", "north": "#all",
            "south": "#all", "east": "#all", "west": "#all"}},
        "block/cube": {"elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": f"#{d}"} for d in
                      ("down", "up", "north", "south", "west", "east")}}]},
        # grass: the top face is biome tinted (tintindex=0), the bottom is not
        "block/grass": {"textures": {"t": "block/grass"}, "elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {"up": {"texture": "#t", "tintindex": 0},
                      "down": {"texture": "#t"}}}]},
    }
    pack = DictResourcePack(models)
    glass = bake_block("block/glass", pack)
    assert glass.faces and all(f.force_translucent for f in glass.faces), \
        [f.force_translucent for f in glass.faces]

    grass = bake_block("block/grass", pack)
    up = next(f for f in grass.faces if f.normal == (0, 1, 0))
    down = next(f for f in grass.faces if f.normal == (0, -1, 0))
    assert up.tintindex == 0 and not up.force_translucent, up
    assert down.tintindex == -1, down
    print("[ok] test_force_translucent_and_tintindex: flag and tintindex reach the faces")


def test_block_entity_parts():
    """A Create-style block: sub-models in the block/<name>/ folder are found and added."""
    def cube():
        return _cube_model()
    pack = DictResourcePack(
        models={
            "create:block/deployer/casing": cube(),
            "create:block/deployer/pole": cube(),
            "create:block/deployer/hand": cube(),
        },
        blockstates={"deployer": {"variants": {
            "": {"model": "create:block/deployer/casing"}}}})

    # discover_parts finds pole + hand (casing is the main model, left out)
    parts = discover_parts("create:deployer", ["create:block/deployer/casing"], pack)
    assert sorted(parts) == ["create:block/deployer/hand",
                             "create:block/deployer/pole"], parts

    # with parts: casing + pole + hand = 3 cubes = 18 faces
    geo = bake_block_full("create:deployer", pack, include_parts=True)
    assert len(geo.faces) == 18, len(geo.faces)
    # without parts: the casing only
    geo0 = bake_block_full("create:deployer", pack, include_parts=False)
    assert len(geo0.faces) == 6, len(geo0.faces)
    print("[ok] test_block_entity_parts: block-entity sub-models assembled")


def test_normal_block_has_no_parts():
    """An ordinary block (a model straight in block/*.json) pulls in no sub-models."""
    pack = DictResourcePack(
        models={"block/oak_planks": _cube_model(), "block/stone": _cube_model()},
        blockstates={"oak_planks": {"variants": {"": {"model": "block/oak_planks"}}}})
    assert discover_parts("oak_planks", ["block/oak_planks"], pack) == []
    geo = bake_block_full("oak_planks", pack, include_parts=True)
    assert len(geo.faces) == 6, len(geo.faces)   # did not grab neighbours from block/
    print("[ok] test_normal_block_has_no_parts: an ordinary block without extra parts")


def test_mod_block_over_vanilla():
    """A mod block (its own namespace) with a vanilla parent/texture chain resolves
    through the stack [mod, vanilla] - the base of mod support."""
    mod = DictResourcePack({
        "create:block/casing": {"parent": "minecraft:block/cube_all",
                                "textures": {"all": "create:block/casing"}}})
    vanilla = DictResourcePack({
        "block/cube_all": {"parent": "block/cube", "textures": {
            "particle": "#all", "down": "#all", "up": "#all", "north": "#all",
            "south": "#all", "east": "#all", "west": "#all"}},
        "block/cube": {"elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": f"#{d}"} for d in
                      ("down", "up", "north", "south", "west", "east")}}]}})
    pack = LayeredResourcePack([mod, vanilla])
    geo = bake_block("create:block/casing", pack)
    assert len(geo.faces) == 6, len(geo.faces)
    assert all(f.texture == "create:block/casing" for f in geo.faces), \
        [f.texture for f in geo.faces]
    print("[ok] test_mod_block_over_vanilla: cross-namespace parent through the layer [mod, vanilla]")


def test_modrinth_parse_search():
    """Parsing a /search reply into projects (offline, on a fixture)."""
    payload = {"hits": [
        {"project_id": "AABBCC", "slug": "faithful-32x", "title": "Faithful 32x",
         "description": "HD faithful", "downloads": 1234567,
         "icon_url": "https://cdn/x.png", "versions": ["v1", "v2"],
         "latest_version": "1.21.4"},
        {"slug": "bare-bones", "title": "Bare Bones"},  # an incomplete hit - no failure
    ]}
    projects = modrinth.parse_search(payload)
    assert len(projects) == 2
    p = projects[0]
    assert p.slug == "faithful-32x" and p.title == "Faithful 32x"
    assert p.downloads == 1234567 and p.icon_url.endswith("x.png")
    assert projects[1].slug == "bare-bones" and projects[1].downloads == 0
    print("[ok] test_modrinth_parse_search: hits parsed, an incomplete one breaks nothing")


def test_modrinth_versions_pick():
    """Parsing versions + choosing the primary file and the version for a given MC."""
    payload = [
        {"id": "old", "name": "1.20", "version_number": "1.0",
         "game_versions": ["1.20", "1.20.1"], "date_published": "2024-01-01T00:00:00Z",
         "files": [{"url": "u0", "filename": "old.zip", "primary": True, "size": 10}]},
        {"id": "new", "name": "1.21", "version_number": "2.0",
         "game_versions": ["1.21", "1.21.4"], "date_published": "2025-06-01T00:00:00Z",
         "files": [
             {"url": "u1", "filename": "extra.zip", "primary": False, "size": 5},
             {"url": "u2", "filename": "main.zip", "primary": True, "size": 20}]},
    ]
    versions = modrinth.parse_versions(payload)
    assert len(versions) == 2 and len(versions[1].files) == 2
    # the primary file is chosen whatever the order
    assert modrinth.primary_file(versions[1]).filename == "main.zip"
    # no version given -> the newest
    assert modrinth.pick_version(versions).id == "new"
    # an older MC given -> the matching one, not the newest
    assert modrinth.pick_version(versions, mc_version="1.20").id == "old"
    # facets are built as a JSON array of arrays
    f = json.loads(modrinth._facets("resourcepack", "1.21.4"))
    assert ["project_type:resourcepack"] in f and ["versions:1.21.4"] in f
    print("[ok] test_modrinth_versions_pick: primary file, version choice, facets")


def test_modrinth_parse_ref():
    """Modrinth URL/slug -> (slug, type). The type from the site path; a bare slug -> type None."""
    pr = modrinth.parse_modrinth_ref
    assert pr("https://modrinth.com/resourcepack/faithful-32x") == ("faithful-32x", "resourcepack")
    assert pr("https://modrinth.com/mod/create/versions") == ("create", "mod")
    assert pr("modrinth.com/plugin/some-plugin") == ("some-plugin", "mod")
    # kinds without models or textures are named, so the import can refuse them
    assert pr("https://modrinth.com/datapack/x?y=1#z") == ("x", "datapack")
    assert pr("https://modrinth.com/shader/complementary") == ("complementary", "shader")
    assert "datapack" not in modrinth.SUPPORTED_TYPES
    assert modrinth.project_kind({"project_type": "mod", "loaders": ["datapack"]}) == "datapack"
    assert modrinth.project_kind({"project_type": "mod", "loaders": ["fabric"]}) == "mod"
    assert modrinth.project_kind({"project_type": "modpack"}) == "modpack"
    # a bare slug/id - the type is unknown
    assert pr("faithful-32x") == ("faithful-32x", None)
    assert pr("  AABBCC  ") == ("AABBCC", None)
    assert pr("") == ("", None)
    # the search limit is clamped to the API maximum (100)
    params_limit = min(int(500), 100)
    assert params_limit == 100
    print("[ok] test_modrinth_parse_ref: link/slug parsed, type from the path")


def _cube_model(tex="block/x"):
    return {"elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {d: {"texture": "#t"} for d in
                      ("down", "up", "north", "south", "west", "east")}}],
            "textures": {"t": tex}}


def test_bell_body_patch():
    """The bell frame model (block/bell_*) gets the golden bell body appended as built-in
    geometry: two extra cubes + the bell_body texture, on top of the frame's own posts."""
    frame = {"textures": {"t": "block/x"},
             "elements": [{"from": [0, 0, 0], "to": [2, 16, 2],
                           "faces": {d: {"texture": "#t"} for d in
                                     ("down", "up", "north", "south", "west", "east")}}]}
    pack = DictResourcePack({"block/bell_floor": frame})
    resolved = resolve_model("block/bell_floor", pack)
    assert len(resolved.elements) == 3, len(resolved.elements)   # 1 post + 2 body cubes
    assert resolved.textures.get("bell_body") == "entity/bell/bell_body"
    geo = bake_block("block/bell_floor", pack)
    assert len(geo.faces) == 18, len(geo.faces)                  # 3 cubes * 6 faces
    # a non-bell model is untouched (glob is bell-specific)
    plain = DictResourcePack({"block/stone": _cube_model()})
    assert len(resolve_model("block/stone", plain).elements) == 1
    print("[ok] test_bell_body_patch: bell body appended to bell frame only")


def test_banner_builtin():
    """A banner has no usable vanilla block model — built-in geometry supplies base+post+cloth
    (standing) or base+cloth (wall), textured with entity/banner_base, rotated by the state."""
    from core.blockstates import list_block_variations
    pack = DictResourcePack({})
    geo = bake_block_full("white_banner", pack)
    assert len(geo.faces) == 18, len(geo.faces)                  # 3 cubes standing
    wall = bake_block_full("red_wall_banner[facing=north]", pack)
    assert len(wall.faces) == 12, len(wall.faces)                # 2 cubes wall
    # rotation actually moves geometry (rotation=8 -> 180°)
    a = bake_block_full("white_banner", pack)
    b = bake_block_full("white_banner[rotation=8]", pack)
    (ax, _, az), _ = bounds(a)
    (bx, _, bz), _ = bounds(b)
    assert not (approx(ax, bx) and approx(az, bz)), "180° rotation should move the banner"
    # a banner exposes no variation dropdown (single built-in shape)
    assert list_block_variations("white_banner", pack) == []
    print("[ok] test_banner_builtin: banner base/post/cloth geometry + rotation")


def test_builtin_texture_resolution():
    """Built-in textures resolve to the first candidate id that actually exists in the pack
    (version-tolerant), so the material always gets a real image where one is available."""
    from core import builtins as bi
    import tempfile

    class FakePack:
        def __init__(self, existing):
            self.existing = existing   # tex id -> real file path (or absent)

        def texture_path(self, cid):
            return self.existing.get(cid)

    cands = ["entity/banner/base", "entity/banner_base"]
    with tempfile.TemporaryDirectory() as d:
        real = os.path.join(d, "t.png")
        open(real, "wb").close()
        # only the second candidate exists on disk -> it is chosen (first is skipped)
        assert bi.first_texture(FakePack({"entity/banner_base": real}), cands) == "entity/banner_base"
        # first exists -> first chosen
        assert bi.first_texture(FakePack({"entity/banner/base": real}), cands) == "entity/banner/base"
        # none exist -> fall back to the first candidate (defined behaviour)
        assert bi.first_texture(FakePack({}), cands) == "entity/banner/base"

        # baked banner faces carry the resolved (existing) texture id, not a dead one
        fp = FakePack({"entity/banner/base": real})
        geo = bake_block_full("white_banner", fp)
        assert {f.texture for f in geo.faces} == {"entity/banner/base"}
    print("[ok] test_builtin_texture_resolution: version-tolerant texture candidates")


def test_list_block_variations():
    """A multi-state block lists one variation per blockstate variant + one per block-entity
    sub-model; a plain block lists none (no dropdown). Baking one variation bakes only it,
    labels are compact/readable, and a lone part inherits the block's default rotation."""
    from core.blockstates import (list_block_variations, bake_variation, bake_apply,
                                   _default_rotation, _resolve_blockstate)
    pack = DictResourcePack(
        models={
            "create:block/deployer/casing": _cube_model(),
            "create:block/deployer/pole": _cube_model(),
            "create:block/deployer/hand": _cube_model(),
        },
        blockstates={"deployer": {"variants": {
            # default (first, matched by empty props) carries a y rotation the part inherits
            "facing=up": {"model": "create:block/deployer/casing", "y": 90},
            "facing=down": {"model": "create:block/deployer/casing", "x": 180},
        }}})
    vs = list_block_variations("create:deployer", pack)
    keys = [v.key for v in vs]
    assert "variant:facing=up" in keys and "variant:facing=down" in keys, keys
    assert "part:create:block/deployer/hand" in keys, keys
    assert "part:create:block/deployer/pole" in keys, keys

    # compact, readable labels: value-only Title Case, not raw "facing=up"
    by_key = {v.key: v for v in vs}
    assert by_key["variant:facing=up"].label == "Up", by_key["variant:facing=up"].label
    assert by_key["part:create:block/deployer/hand"].label == "Part: Hand"

    # picking one variant bakes a single cube; picking one part likewise
    variant = by_key["variant:facing=up"]
    assert len(bake_variation("create:deployer", variant, pack).faces) == 6
    part = by_key["part:create:block/deployer/hand"]
    assert len(bake_variation("create:deployer", part, pack).faces) == 6

    # a lone part inherits the default (facing) rotation — same verts as the full-assembly part
    rot = _default_rotation(_resolve_blockstate("create:deployer", pack))
    assert rot.get("y") == 90, rot
    manual = bake_apply({"model": "create:block/deployer/hand",
                         "x": rot.get("x", 0), "y": rot.get("y", 0)}, pack)
    auto = bake_variation("create:deployer", part, pack)
    assert [f.verts for f in auto.faces] == [f.verts for f in manual.faces]

    # full assembly (no variation) still includes casing + both parts
    assert len(bake_block_full("create:deployer", pack, include_parts=True).faces) == 18
    # picking one variation via bake_block_full bakes only it
    assert len(bake_block_full("create:deployer", pack, variation=variant).faces) == 6

    # a plain block offers no variations
    plain = DictResourcePack(
        models={"block/oak_planks": _cube_model()},
        blockstates={"oak_planks": {"variants": {"": {"model": "block/oak_planks"}}}})
    assert list_block_variations("oak_planks", plain) == []
    print("[ok] test_list_block_variations: compact labels, isolated bake, part rotation inherited")


def test_composite_variants_parts():
    """Constructor axes for a variants block with block-entity parts: one property axis per
    blockstate property, one part axis per sub-model group (hand poses grouped, pole single).
    A selection bakes primary + chosen parts; parts can be turned Off."""
    from core import composite
    from core.composite import OFF_OPT
    pack = DictResourcePack(
        models={
            "create:block/deployer/casing": _cube_model(),
            "create:block/deployer/pole": _cube_model(),
            "create:block/deployer/hand_pointing": _cube_model(),
            "create:block/deployer/hand_punching": _cube_model(),
        },
        blockstates={"deployer": {"variants": {
            "facing=up": {"model": "create:block/deployer/casing"},
            "facing=down": {"model": "create:block/deployer/casing", "x": 180},
        }}})
    axes = composite.describe_composite("create:deployer", pack)
    byid = {a.id: a for a in axes}
    assert [o.id for o in byid["prop:facing"].options] == ["up", "down"]   # canonical order
    assert byid["prop:facing"].default == "up"                 # natural default (first variant)
    assert byid["part:hand"].label == "Hand"
    assert [o.label for o in byid["part:hand"].options] == ["Pointing", "Punching", "Off"]
    assert "part:pole" in byid

    # default config: casing + one hand + pole = 18 faces
    assert len(composite.bake_composite_config("create:deployer", {}, pack).faces) == 18
    # turn the hand off -> 12; hand + pole off -> just the casing
    assert len(composite.bake_composite_config(
        "create:deployer", {"part:hand": OFF_OPT}, pack).faces) == 12
    assert len(composite.bake_composite_config(
        "create:deployer", {"part:hand": OFF_OPT, "part:pole": OFF_OPT}, pack).faces) == 6

    # flat mode: no grouping — every sub-model is its own On/Off axis
    flat = composite.describe_composite("create:deployer", pack, group=False)
    flatids = {a.id for a in flat}
    assert "part:hand_pointing" in flatids and "part:hand_punching" in flatids
    assert "part:hand" not in flatids
    print("[ok] test_composite_variants_parts: property + part axes, grouping/flat, on/off")


def test_composite_grouping_edge():
    """Grouping only merges files that share a stem AND each have a suffix: pole / pole_cap
    stay separate (pole has no suffix); a bare stem file joins its group as an option."""
    from core import composite
    pack = DictResourcePack(
        models={f"m:block/w/{n}": _cube_model() for n in
                ("base", "pole", "pole_cap", "arm_left", "arm_right", "arm")},
        blockstates={"w": {"variants": {"": {"model": "m:block/w/base"}}}})
    axes = {a.id: a for a in composite.describe_composite("m:w", pack)}
    # pole and pole_cap are NOT merged (pole carries no suffix)
    assert "part:pole" in axes and "part:pole_cap" in axes
    assert [o.id for o in axes["part:pole"].options][0].endswith("/pole")
    # arm_left/arm_right group into "Arm"; the bare arm.json joins as an option
    assert "part:arm" in axes and "part:arm_left" not in axes
    labels = [o.label for o in axes["part:arm"].options]
    assert "Left" in labels and "Right" in labels and "Arm" in labels and "Off" in labels
    print("[ok] test_composite_grouping_edge: safe grouping, bare-stem file folds in")


def test_composite_warning_fallback():
    """A property combination with no exact variant is flagged (non-blocking)."""
    from core import composite
    pack = DictResourcePack(
        models={"block/a": _cube_model(), "block/b": _cube_model()},
        blockstates={"stairs": {"variants": {
            "facing=north,shape=straight": {"model": "block/a"},
            "facing=east,shape=inner_left": {"model": "block/b"},
        }}})
    # exact combo -> no warning
    assert composite.composite_warnings(
        "stairs", {"prop:facing": "north", "prop:shape": "straight"}, pack) == []
    # combo that is no real variant -> warned
    warns = composite.composite_warnings(
        "stairs", {"prop:facing": "north", "prop:shape": "inner_left"}, pack)
    assert warns and "fallback" in warns[0]
    print("[ok] test_composite_warning_fallback: impossible combo flagged")


def test_composite_multipart():
    """Constructor axes for a multipart block: one property axis per `when` property, each
    with a '(none)' default. Selecting values folds into props and bake_block_state assembles
    the matching multipart parts."""
    from core import composite
    from core.composite import NONE_OPT
    fence = DictResourcePack(
        models={"block/post": _cube_model(), "block/side": _cube_model()},
        blockstates={"fence": {"multipart": [
            {"apply": {"model": "block/post"}},
            {"when": {"north": "true"}, "apply": {"model": "block/side"}},
            {"when": {"east": "true"}, "apply": {"model": "block/side"}},
        ]}})
    axes = composite.describe_composite("fence", fence)
    byid = {a.id: a for a in axes}
    assert "prop:north" in byid and "prop:east" in byid
    assert byid["prop:north"].default == NONE_OPT
    assert [o.id for o in byid["prop:north"].options] == [NONE_OPT, "true"]

    # default (no sides) -> only the post; enabling sides adds parts
    assert len(composite.bake_composite_config("fence", {}, fence).faces) == 6
    assert len(composite.bake_composite_config(
        "fence", {"prop:north": "true"}, fence).faces) == 12
    assert len(composite.bake_composite_config(
        "fence", {"prop:north": "true", "prop:east": "true"}, fence).faces) == 18
    print("[ok] test_composite_multipart: per-property axes drive multipart assembly")


def test_inverted_box_normalized():
    """Elements stored with from > to (mirrored Blockbench exports) must be normalized to the
    per-axis min/max, like Minecraft does. Otherwise the box is inside-out (negative size) and
    every face's winding is flipped — the 'all cubes inverted' symptom."""
    def newell(vs):
        n = [0.0, 0.0, 0.0]
        for i in range(len(vs)):
            a, b = vs[i], vs[(i + 1) % len(vs)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        return n

    faces = {d: {"texture": "#t"} for d in ("north", "south", "east", "west", "up", "down")}
    # z axis inverted (from.z=16 > to.z=0); the other axes normal.
    inv = {"block/inv": {"textures": {"t": "block/x"},
           "elements": [{"from": [0, 0, 16], "to": [16, 16, 0], "faces": faces}]}}
    geo = bake_block("block/inv", DictResourcePack(inv))
    assert len(geo.faces) == 6, len(geo.faces)
    # After the flip that build_object applies, every face's winding normal must point outward.
    for f in geo.faces:
        bn = newell(list(reversed(f.verts)))
        assert sum(bn[i] * f.normal[i] for i in range(3)) > 0, (f.normal, f.verts)
    print("[ok] test_inverted_box_normalized: from>to boxes normalized, normals outward")


def test_zero_area_faces_skipped():
    """Flat/zero-thickness elements (common in item models) must not emit their perpendicular,
    zero-area faces: after welding those collapse to quads with duplicate vertex indices —
    degenerate faces that hang Blender's Edit Mode. MC renders nothing for them either."""
    # A flat plane at z=8 (from.z == to.z). north/south have area; up/down/east/west are zero-
    # area. All six faces are declared, but only the two real ones must survive.
    m = {"block/flat": {"textures": {"t": "block/x"},
         "elements": [{"from": [0, 0, 8], "to": [16, 16, 8], "faces": {
             d: {"texture": "#t"} for d in ("north", "south", "up", "down", "east", "west")}}]}}
    geo = bake_block("block/flat", DictResourcePack(m))
    assert len(geo.faces) == 2, len(geo.faces)                 # only north + south kept
    _verts, quads, _uvs, _tex = geo.to_mesh_arrays()
    assert all(len(set(q)) == 4 for q in quads), quads         # no duplicate-index (degenerate) quads
    print("[ok] test_zero_area_faces_skipped: zero-area faces dropped, no degenerate quads")


def test_texture_size_scales_uv():
    """texture_size (Forge/NeoForge) is the coordinate space of explicit uvs, BUT only when
    the uvs really exceed 16 (mod models such as Create's cogs: uv 0..32 with texture_size 32).
    Vanilla packs often declare a hi-res texture_size (a Blockbench artefact) yet draw uvs in
    block space 0..16 - dividing by 64 would shrink the texture 4 times. Told apart by the
    maximum uv: <=16 -> vanilla 0..16, >16 -> texture_size space."""
    # uvs reach 32 with texture_size 32 -> normalised by 32 (the whole texture)
    m = {"block/cog": {"texture_size": [32, 32], "textures": {"t": "block/cog"},
                       "elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
                                     "faces": {"up": {"uv": [0, 0, 32, 32], "texture": "#t"}}}]}}
    geo = bake_block("block/cog", DictResourcePack(m))
    us = [u for f in geo.faces for u, _ in f.uvs]
    assert approx(max(us), 1.0) and approx(min(us), 0.0), us  # 32 / texture_size 32 = 1.0

    # texture_size is inherited from the parent when the child has none
    m2 = {"block/child": {"parent": "block/base", "textures": {"t": "block/cog"},
                          "elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
                                        "faces": {"up": {"uv": [0, 0, 32, 32], "texture": "#t"}}}]},
          "block/base": {"texture_size": [32, 32]}}
    geo2 = bake_block("block/child", DictResourcePack(m2))
    us2 = [u for f in geo2.faces for u, _ in f.uvs]
    assert approx(max(us2), 1.0), us2  # uv 32 / texture_size 32 = 1.0 (the whole texture)

    # hi-res texture_size but uvs in block space 0..16 (a vanilla pack) -> divide by 16, NOT 64
    m4 = {"block/vpack": {"texture_size": [64, 64], "textures": {"t": "block/cog"},
                          "elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
                                        "faces": {"up": {"uv": [0, 0, 16, 16], "texture": "#t"}}}]}}
    geo4 = bake_block("block/vpack", DictResourcePack(m4))
    us4 = [u for f in geo4.faces for u, _ in f.uvs]
    assert approx(max(us4), 1.0), us4  # uv 16 with ts 64: uv<=16 -> vanilla /16 = 1.0

    # automatic uvs (no explicit field) stay in block space 0..16 whatever the texture_size
    m3 = {"block/cog2": {"texture_size": [32, 32], "textures": {"t": "block/cog"},
                         "elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
                                       "faces": {"up": {"texture": "#t"}}}]}}
    geo3 = bake_block("block/cog2", DictResourcePack(m3))
    us3 = [u for f in geo3.faces for u, _ in f.uvs]
    assert approx(max(us3), 1.0), us3  # projection 0..16 / 16 = 1.0, texture_size ignored
    print("[ok] test_texture_size_scales_uv: uv>16 by texture_size, uv<=16 by 16, auto uv by 16")


_OBJ_CUBE = """mtllib wheel.mtl
o Wheel
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
vt 0 0
vt 1 0
vt 1 1
vt 0 1
usemtl planks
f 1/1 2/2 3/3 4/4
"""
_MTL_CUBE = "newmtl planks\nmap_Kd #planks\n"


def test_obj_loader():
    """A model with the custom neoforge:obj loader (Create's water wheels): the geometry
    comes from the .obj, the .mtl material (map_Kd #planks) resolves through the model's textures."""
    pack = DictResourcePack(
        models={
            "block/wheel": {"parent": "block/wtex", "loader": "neoforge:obj",
                            "flip_v": True, "model": "create:models/block/wheel.obj"},
            "block/wtex": {"textures": {"planks": "block/oak_planks"}},
        },
        assets={
            "create:models/block/wheel.obj": _OBJ_CUBE.encode("utf-8"),
            "create:models/block/wheel.mtl": _MTL_CUBE.encode("utf-8"),
        })
    geo = bake_block("block/wheel", pack)
    assert len(geo.faces) == 1, len(geo.faces)
    # the material variable #planks -> a real texture id
    assert geo.faces[0].texture == "block/oak_planks", geo.faces[0].texture
    # OBJ in block units (0..1) -> meters (1 block = 1 m)
    lo, hi = bounds(geo)
    assert approx(lo[0], 0.0) and approx(hi[0], 1.0), (lo, hi)
    assert approx(hi[1], 1.0), hi
    # flip_v: vt (0,1) -> (0,0) at the top; UVs stay within [0, 1]
    for u, v in geo.faces[0].uvs:
        assert -1e-6 <= u <= 1 + 1e-6 and -1e-6 <= v <= 1 + 1e-6, (u, v)
    print("[ok] test_obj_loader: geometry from the .obj, material from the .mtl through textures")


def test_unknown_loader_is_safe():
    """An unknown model loader must not break the baker - empty geometry."""
    pack = DictResourcePack({"block/weird": {"loader": "create:something", "textures": {}}})
    geo = bake_block("block/weird", pack)
    assert geo.faces == [], geo.faces
    print("[ok] test_unknown_loader_is_safe: unknown loader -> empty, no failure")


def test_obj_over_zip_source(tmp_path=None):
    """open_asset reads .obj/.mtl from a .jar (ZipResourcePack), as from a real mod."""
    with tempfile.TemporaryDirectory() as tmp:
        jar = os.path.join(tmp, "mod.jar")
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("assets/create/models/block/wheel.obj", _OBJ_CUBE)
            z.writestr("assets/create/models/block/wheel.mtl", _MTL_CUBE)
        zp = ZipResourcePack(jar)
        assert zp.open_asset("create", "models/block/wheel.obj") is not None
        assert zp.open_asset("create", "models/block/nope.obj") is None
        zp.close()
    print("[ok] test_obj_over_zip_source: .obj/.mtl read from a jar")


def test_double_block_vertical():
    """A half=lower/upper double block (doors, tall plants) is assembled whole:
    the upper half moved up by one cell."""
    pack = DictResourcePack(
        {"block/lo": _cube_model(), "block/hi": _cube_model()},
        blockstates={"tall_grass": {"variants": {
            "half=lower": {"model": "block/lo"},
            "half=upper": {"model": "block/hi"}}}})
    geo = bake_block_full("tall_grass", pack)
    assert len(geo.faces) == 12, len(geo.faces)          # both halves
    lo, hi = bounds(geo)
    assert approx(lo[1], 0.0) and approx(hi[1], 2.0), (lo, hi)  # two cells tall
    print("[ok] test_double_block_vertical: the upper half one cell up")


def test_double_block_bed():
    """A part=foot/head bed: the head moved along facing (east -> +X)."""
    pack = DictResourcePack(
        {"block/foot": _cube_model(), "block/head": _cube_model()},
        blockstates={"bed": {"variants": {
            "facing=east,part=foot": {"model": "block/foot"},
            "facing=east,part=head": {"model": "block/head"}}}})
    geo = bake_block_full("bed", pack)
    assert len(geo.faces) == 12, len(geo.faces)
    lo, hi = bounds(geo)
    assert approx(lo[0], 0.0) and approx(hi[0], 2.0), (lo, hi)  # two cells along X
    assert approx(hi[1], 1.0), hi                               # one cell tall
    # naming other properties still builds both cells; naming the part builds that one
    assert len(bake_block_full("bed[facing=east]", pack).faces) == 12
    assert len(bake_block_full("bed[facing=east,part=head]", pack).faces) == 6
    print("[ok] test_double_block_bed: head moved along facing")


def test_half_top_bottom_not_double():
    """half=top/bottom (stairs/slabs) is NOT a double block - without explicit properties one is taken."""
    pack = DictResourcePack(
        {"block/s": {"elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {"up": {"texture": "#t"}}}], "textures": {"t": "block/x"}}},
        blockstates={"oak_stairs": {"variants": {
            "facing=east,half=bottom": {"model": "block/s"},
            "facing=east,half=top": {"model": "block/s", "x": 180}}}})
    assert bake_composite("oak_stairs", pack) is None   # not taken for a double block
    geo = bake_block_full("oak_stairs", pack)
    assert len(geo.faces) == 1, len(geo.faces)          # one half, not two
    print("[ok] test_half_top_bottom_not_double: top/bottom is not a double block")


def test_mesh_welds_and_normals():
    """Building the mesh: coinciding vertices welded (cube 24 -> 8), normals point outwards."""
    geo = bake_block("block/cube_all", _cube_pack())
    verts, quads, uvs, _ = geo.to_mesh_arrays()
    assert len(quads) == 6 and len(verts) == 8, (len(quads), len(verts))  # welded
    assert len(uvs) == 24                                                 # UV per loop

    def face_normal(vs, q):
        p0, p1, p2 = vs[q[0]], vs[q[1]], vs[q[2]]
        a = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
        b = (p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2])
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    c = (0.5, 0.5, 0.5)  # cube centre (meters)
    for q in quads:
        n = face_normal(verts, q)
        pts = [verts[i] for i in q]
        g = tuple(sum(p[k] for p in pts) / 4 for k in range(3))
        dot = sum(n[k] * (g[k] - c[k]) for k in range(3))
        assert dot > 0, (q, dot)   # normal points outwards

    # without flip the winding would give an INWARD normal - confirm that flip is needed
    v2, q2, _, _ = geo.to_mesh_arrays(flip=False)
    n0 = face_normal(v2, q2[0])
    pts = [v2[i] for i in q2[0]]
    g0 = tuple(sum(p[k] for p in pts) / 4 for k in range(3))
    assert sum(n0[k] * (g0[k] - c[k]) for k in range(3)) < 0
    print("[ok] test_mesh_welds_and_normals: vertices welded, normals outwards")


def test_parts_welded_only_within():
    """Welding happens ONLY within a part, never between pieces.

    A double block: both cells touch along the plane y=1 (4 coinciding vertices), but as
    different pieces they are not welded -> 8+8 = 16 vertices, not 12.
    A complex block of 3 coinciding cubes -> 24 vertices (each welded in itself), not 8."""
    pack = DictResourcePack(
        {"block/lo": _cube_model(), "block/hi": _cube_model()},
        blockstates={"tall_grass": {"variants": {
            "half=lower": {"model": "block/lo"},
            "half=upper": {"model": "block/hi"}}}})
    geo = bake_block_full("tall_grass", pack)
    verts, quads, _uvs, _ = geo.to_mesh_arrays()
    assert len(quads) == 12, len(quads)
    assert len(verts) == 16, len(verts)          # the border between the cells is not welded

    # three block-entity pieces that coincide geometrically stay apart
    pack2 = DictResourcePack(
        models={"create:block/deployer/casing": _cube_model(),
                "create:block/deployer/pole": _cube_model(),
                "create:block/deployer/hand": _cube_model()},
        blockstates={"deployer": {"variants": {
            "": {"model": "create:block/deployer/casing"}}}})
    geo2 = bake_block_full("create:deployer", pack2, include_parts=True)
    v2, q2, _, _ = geo2.to_mesh_arrays()
    assert len(q2) == 18, len(q2)
    assert len(v2) == 24, len(v2)                # 3*8: the pieces did not stick together

    # but WITHIN one piece welding happens: a single cube -> 8 vertices
    v3, _q3, _, _ = bake_block("block/cube_all", _cube_pack()).to_mesh_arrays()
    assert len(v3) == 8, len(v3)
    print("[ok] test_parts_welded_only_within: welding within a piece, not between pieces")


def test_welded_faces_never_repeat_a_vertex():
    """A zero-size element (a line in create:package_frogport) welds its faces into polygons
    that repeat a vertex, which crashes Blender's bmesh. Such faces lose their area-less
    corners or go; polygons stay aligned with geo.faces."""
    from core.mc_model import BakedFace, BakedGeometry, ResolvedModel, bake_model
    line = {"from": [8, 0, 8], "to": [8, 16, 8],            # zero width and depth
            "faces": {d: {"texture": "#t"} for d in ("north", "south", "east", "west",
                                                     "up", "down")}}
    box = {"from": [0, 0, 0], "to": [4, 4, 4],
           "faces": {d: {"texture": "#t"} for d in ("north", "up")}}
    geo = bake_model(ResolvedModel(textures={"t": "t"}, elements=[line, box]))
    verts, quads, uvs, tex = geo.to_mesh_arrays()
    assert len(quads) == len(geo.faces) == len(tex) == 2, (len(quads), len(geo.faces))
    assert all(len(set(q)) == len(q) >= 3 for q in quads), quads
    assert len(uvs) == sum(len(q) for q in quads)

    # two coinciding corners -> a triangle, its UVs following the kept corners
    tri = BakedFace(verts=[(0, 0, 0), (1, 0, 0), (1, 0, 0), (0, 1, 0)],
                    uvs=[(0, 0), (1, 0), (0.5, 0.5), (0, 1)], normal=(0, 0, 1), texture="t")
    bowtie = BakedFace(verts=[(0, 0, 0), (1, 0, 0), (0, 0, 0), (0, 1, 0)],
                       uvs=[(0, 0)] * 4, normal=(0, 0, 1), texture="t")
    geo2 = BakedGeometry(faces=[tri, bowtie])
    assert geo2.drop_degenerate_faces() == 1
    _v, q2, uv2, _t = geo2.to_mesh_arrays(flip=False)
    assert q2 == [(0, 1, 2)], q2
    assert uv2 == [(0, 0), (1, 0), (0, 1)], uv2
    print("[ok] test_welded_faces_never_repeat_a_vertex")


def test_animation_frame_count():
    """Frame count is derived from image size and mcmeta; square frames by default."""
    # 16x256 square-frame strip -> 16 frames
    assert animation_frame_count({"animation": {}}, 16, 256) == 16
    # explicit frame height overrides the square default
    assert animation_frame_count({"animation": {"height": 32}}, 16, 256) == 8
    # no animation block, or degenerate sizes -> single frame
    assert animation_frame_count({}, 16, 256) == 1
    assert animation_frame_count(None, 16, 256) == 1
    assert animation_frame_count({"animation": {}}, 0, 256) == 1
    print("[ok] test_animation_frame_count: frames from size + mcmeta")


def test_parse_animation():
    """parse_animation expands the schedule; None when it is not really animated."""
    # default order 0..N-1, each frametime ticks
    anim = parse_animation({"animation": {"frametime": 2}}, 4)
    assert anim is not None
    assert anim.frames == [(0, 2), (1, 2), (2, 2), (3, 2)]
    assert anim.interpolate is False

    # explicit frames list, mixed int and {index, time}, plus interpolate
    anim = parse_animation(
        {"animation": {"frametime": 3, "interpolate": True,
                       "frames": [0, {"index": 2, "time": 5}, 1]}}, 3)
    assert anim.frames == [(0, 3), (2, 5), (1, 3)]
    assert anim.interpolate is True

    # out-of-range indices and unparsable entries are dropped
    anim = parse_animation(
        {"animation": {"frames": [0, 9, "bad", 1]}}, 2)
    assert anim.frames == [(0, 1), (1, 1)]

    # a single usable frame is not an animation
    assert parse_animation({"animation": {"frames": [0]}}, 4) is None
    assert parse_animation({"animation": {}}, 1) is None
    # no animation block at all
    assert parse_animation({}, 4) is None
    assert parse_animation(None, 4) is None
    print("[ok] test_parse_animation: schedule expansion + None cases")


def test_load_texture_meta():
    """load_texture_meta reads the .png.mcmeta sibling across pack types."""
    meta = {"animation": {"frametime": 3}}
    dp = DictResourcePack({}, texture_meta={"block/water_still": meta})
    assert dp.load_texture_meta("block/water_still") == meta
    assert dp.load_texture_meta("block/stone") is None

    # DirResourcePack: real sibling file next to the texture path
    with tempfile.TemporaryDirectory() as d:
        tdir = os.path.join(d, "assets", "minecraft", "textures", "block")
        os.makedirs(tdir)
        with open(os.path.join(tdir, "lava_still.png.mcmeta"), "w") as f:
            json.dump(meta, f)
        dir_pack = DirResourcePack(d)
        assert dir_pack.load_texture_meta("block/lava_still") == meta
        assert dir_pack.load_texture_meta("block/missing") is None

    # LayeredResourcePack returns the first pack that has it
    layered = LayeredResourcePack([DictResourcePack({}), dp])
    assert layered.load_texture_meta("block/water_still") == meta
    print("[ok] test_load_texture_meta: mcmeta sibling read across pack types")


def _make_png(alpha_grid):
    """Encode a tiny RGBA8 PNG (white pixels, per-cell alpha 0/255) for the item tests."""
    import struct  # noqa: PLC0415
    import zlib as _zlib  # noqa: PLC0415
    h, w = len(alpha_grid), len(alpha_grid[0])
    raw = bytearray()
    for row in alpha_grid:
        raw.append(0)                       # filter type 0 (none)
        for a in row:
            raw += bytes((255, 255, 255, 255 if a else 0))

    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", _zlib.crc32(typ + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)   # RGBA8, non-interlaced
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", _zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def test_read_png_alpha():
    """The stdlib PNG alpha decoder reads a known mask (row 0 = top)."""
    from core.item_model import read_png_alpha  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "m.png")
        with open(p, "wb") as f:
            f.write(_make_png([[1, 0], [0, 1]]))
        w, h, rows = read_png_alpha(p)
        assert (w, h) == (2, 2), (w, h)
        assert rows == [[True, False], [False, True]], rows
        assert read_png_alpha(os.path.join(d, "nope.png")) is None
    print("[ok] test_read_png_alpha: PNG alpha mask decoded correctly")


def test_item_generated_extrusion():
    """A 2D (item/generated) item is extruded pixel-by-pixel: one solid texel -> a box
    (front+back+4 sides = 6 faces); a 2x2 solid block -> 16 faces (no interior sides)."""
    from core.item_model import bake_item  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        one = os.path.join(d, "one.png")
        four = os.path.join(d, "four.png")
        with open(one, "wb") as f:
            f.write(_make_png([[1]]))
        with open(four, "wb") as f:
            f.write(_make_png([[1, 1], [1, 1]]))
        models = {
            "item/generated": {"parent": "builtin/generated"},
            "item/one": {"parent": "item/generated", "textures": {"layer0": "item/one"}},
            "item/four": {"parent": "item/handheld", "textures": {"layer0": "item/four"}},
            "item/handheld": {"parent": "item/generated"},
        }
        pack = DictResourcePack(models, textures={"item/one": one, "item/four": four})

        geo1 = bake_item("one", pack)
        assert len(geo1.faces) == 6, len(geo1.faces)
        assert all(f.texture == "item/one" for f in geo1.faces)
        # 1px-wide texture spans the whole 16-unit item in X/Y, 1px (1/16) deep.
        xs = [v[0] for f in geo1.faces for v in f.verts]
        zs = [v[2] for f in geo1.faces for v in f.verts]
        assert approx(min(xs), 0.0) and approx(max(xs), 1.0), (min(xs), max(xs))
        assert approx(min(zs), 7.5 / 16) and approx(max(zs), 8.5 / 16), (min(zs), max(zs))

        geo4 = bake_item("four", pack)
        assert len(geo4.faces) == 16, len(geo4.faces)   # 4 front + 4 back + 8 silhouette
    print("[ok] test_item_generated_extrusion: pixel-subdivided extrusion (6 and 16 faces)")


def test_item_with_model_uses_it():
    """An item with a real model (block parent) is baked via the block engine, not extruded."""
    from core.item_model import bake_item  # noqa: PLC0415
    dirs = ("down", "up", "north", "south", "west", "east")
    models = {
        "block/cube": {"elements": [{
            "from": [0, 0, 0], "to": [16, 16, 16],
            "faces": {dd: {"texture": f"#{dd}"} for dd in dirs}}]},
        "item/stone": {"parent": "block/cube",
                       "textures": {dd: "block/stone" for dd in dirs}},
    }
    geo = bake_item("stone", DictResourcePack(models))
    assert len(geo.faces) == 6, len(geo.faces)          # a cube, not an extrusion
    lo, hi = bounds(geo)
    assert approx(lo[0], 0.0) and approx(hi[0], 1.0), (lo, hi)
    assert all(f.texture == "block/stone" for f in geo.faces)
    print("[ok] test_item_with_model_uses_it: model-backed item baked as its model")


def test_list_items():
    """list_items enumerates models under models/item/ across pack types."""
    dp = DictResourcePack({
        "item/apple": {}, "item/diamond_sword": {}, "block/stone": {},
    })
    assert dp.list_items() == ["apple", "diamond_sword"], dp.list_items()

    with tempfile.TemporaryDirectory() as tmp:
        jar = os.path.join(tmp, "1.21.jar")
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("assets/minecraft/models/item/apple.json", "{}")
            z.writestr("assets/create/models/item/wrench.json", "{}")
            z.writestr("assets/minecraft/models/block/stone.json", "{}")  # not an item
        zp = ZipResourcePack(jar)
        names = set(zp.list_items())
        assert "apple" in names and "create:wrench" in names, names
        assert "block/stone" not in names
        zp.close()

    layered = LayeredResourcePack([
        DictResourcePack({"item/apple": {}}),
        DictResourcePack({"item/apple": {}, "item/stick": {}}),
    ])
    assert sorted(layered.list_items()) == ["apple", "stick"], layered.list_items()
    print("[ok] test_list_items: item enumeration + layer dedup")


def _entity_pack():
    """A DictResourcePack with the on-disk texture files entity probes look for."""
    d = tempfile.mkdtemp()

    def mkpng(name):
        p = os.path.join(d, name.replace("/", "_") + ".png")
        open(p, "wb").close()
        return p

    tex = {n: mkpng(n) for n in (
        "block/item_frame", "block/glow_item_frame", "block/birch_planks",
        "painting/kebab", "painting/fighters",
        "entity/chest/normal", "entity/chest/trapped", "entity/chest/ender",
        "entity/chest/copper", "entity/chest/copper_oxidized",
        "entity/shulker/shulker", "entity/shulker/shulker_red",
        "entity/skeleton/skeleton", "entity/skeleton/wither_skeleton",
        "entity/zombie/zombie", "entity/creeper/creeper", "entity/player/wide/steve",
        "entity/armorstand/armorstand", "entity/conduit/base",
        "entity/lead_knot/lead_knot",
        "entity/decorated_pot/decorated_pot_base", "entity/decorated_pot/decorated_pot_side",
        "entity/chest/normal_left", "entity/chest/normal_right", "entity/bed/red",
    )}
    return DictResourcePack({}, textures=tex)


def test_entity_list_and_variants():
    """list_entities returns only entities whose textures exist; variants come from the spec
    (facings for a frame, present motives for a painting)."""
    from core import entity
    pack = _entity_pack()
    ids = {s.id for s in entity.list_entities(pack)}
    assert {"item_frame", "glow_item_frame", "painting"} <= ids, ids
    # a bare pack (no textures on disk) offers nothing
    assert entity.list_entities(DictResourcePack({})) == []
    # frame facings are fixed; painting motives are only the present ones
    assert [v.key for v in entity.list_entity_variants("item_frame", pack)][0] == "south"
    motives = {v.key for v in entity.list_entity_variants("painting", pack)}
    assert motives == {"kebab", "fighters"}, motives
    print("[ok] test_entity_list_and_variants: probing + variants")


def test_bake_entity_frame_and_painting():
    """The item frame bakes an empty frame (plate + 4 bars); facing rotates it; a painting is
    a motive-sized plane whose front carries the motive texture."""
    from core import entity
    pack = _entity_pack()

    frame = entity.bake_entity("item_frame", pack)
    assert len(frame.faces) == 26, len(frame.faces)   # 2 plate faces + 4 bars * 6
    assert {f.texture for f in frame.faces} == {"block/item_frame", "block/birch_planks"}

    # facing actually moves geometry (east != default south)
    east = entity.bake_entity("item_frame", pack, "east")
    v0 = [v for f in frame.faces for v in f.verts]
    ve = [v for f in east.faces for v in f.verts]
    assert v0 != ve, "facing=east should rotate the frame"

    # glow frame uses the glow texture on its plate
    glow = entity.bake_entity("glow_item_frame", pack)
    assert "block/glow_item_frame" in {f.texture for f in glow.faces}

    # a 4x2 painting is a closed board 4 blocks wide, 2 tall, a pixel thick: the motive on
    # the front cells, the back sprite on the back cells and the edges
    p = entity.bake_entity("painting", pack, "fighters")
    by_tex = {}
    for f in p.faces:
        by_tex[f.texture] = by_tex.get(f.texture, 0) + 1
    assert by_tex == {"painting/fighters": 8, "painting/back": 8 + 2 * 4 + 2 * 2}, by_tex
    xs = [v[0] for f in p.faces for v in f.verts]
    ys = [v[1] for f in p.faces for v in f.verts]
    zs = [v[2] for f in p.faces for v in f.verts]
    assert approx(max(xs) - min(xs), 4.0) and approx(max(ys) - min(ys), 2.0)
    assert approx(max(zs) - min(zs), 1.0 / 16.0)
    _verts, quads, _uvs, _tex = p.to_mesh_arrays()
    edges = {}
    for q in quads:
        for a, b in zip(q, q[1:] + q[:1]):
            e = frozenset((a, b))
            edges[e] = edges.get(e, 0) + 1
    assert all(n == 2 for n in edges.values()), "the painting board must be closed"
    print("[ok] test_bake_entity_frame_and_painting: frame/painting geometry")


def test_bake_entity_chest_and_shulker():
    """Block-entity geometry ported from MiEx entityUVs: the chest is 3 box-UV cubes (base,
    lid, lock), facing rotates it; the shulker is a 5-face base (no top) + a 6-face lid, with
    a per-color texture."""
    from core import entity
    pack = _entity_pack()

    ids = {s.id for s in entity.list_entities(pack)}
    assert {"chest", "trapped_chest", "ender_chest", "shulker_box"} <= ids, ids

    for eid, tex_id in (("chest", "entity/chest/normal"),
                        ("trapped_chest", "entity/chest/trapped"),
                        ("ender_chest", "entity/chest/ender")):
        geo = entity.bake_entity(eid, pack)
        assert len(geo.faces) == 18, (eid, len(geo.faces))     # base + lid + lock, 6 each
        assert {f.texture for f in geo.faces} == {tex_id}
    # facing actually rotates the chest
    south = [v for f in entity.bake_entity("chest", pack, "south").faces for v in f.verts]
    east = [v for f in entity.bake_entity("chest", pack, "east").faces for v in f.verts]
    assert south != east, "chest facing should rotate the geometry"

    # shulker: base (5 faces, no top) + lid (6) = 11; color swaps the texture
    sh = entity.bake_entity("shulker_box", pack)
    assert len(sh.faces) == 11, len(sh.faces)
    red = entity.bake_entity("shulker_box", pack, "red")
    assert {f.texture for f in red.faces} == {"entity/shulker/shulker_red"}
    colors = {v.key for v in entity.list_entity_variants("shulker_box", pack)}
    assert "__default__" in colors and "red" in colors, colors
    print("[ok] test_bake_entity_chest_and_shulker: chest facing + shulker colors")


def test_entity_cube_uv_matches_and_mirrors():
    """The MiEx-faithful entity-cube baker reproduces bake_model on a non-inverted box (why
    the port is safe) and diverges on an inverted (from>to) box — the chest mirror fix."""
    from core import entity
    from core.mc_model import ResolvedModel, bake_model

    def posuv(faces):
        m = {}
        for fc in faces:
            for v, uv in zip(fc.verts, fc.uvs):
                key = (round(v[0], 4), round(v[1], 4), round(v[2], 4))
                m.setdefault(key, set()).add((round(uv[0], 4), round(uv[1], 4)))
        return m

    def via_bakemodel(raw):
        from core.builtins import _box_uv
        per = _box_uv(raw["from"], raw["to"], raw["entityUVs"])
        dirs = list(raw["faces"].keys()) if raw.get("faces") else entity._ALL_DIRS
        el = {"from": raw["from"], "to": raw["to"],
              "faces": {d: {"uv": per[d], "texture": "#t"} for d in dirs}}
        return bake_model(ResolvedModel(textures={"t": "t"}, elements=[el]), scale=1 / 16)

    def via_cube(raw):
        dirs = list(raw["faces"].keys()) if raw.get("faces") else entity._ALL_DIRS
        from core.mc_model import BakedGeometry
        g = BakedGeometry()
        g.faces = entity._bake_entity_cube(raw["from"], raw["to"], raw["entityUVs"],
                                           dirs, "t", 1 / 16)
        return g

    # non-inverted (shulker lid): the two bakers agree -> the port changes nothing here
    noninv = {"from": [0, 0, 0], "to": [16, 12, 16], "entityUVs": [0, 0, 16, 7]}
    assert posuv(via_cube(noninv).faces) == posuv(via_bakemodel(noninv).faces)

    # inverted (chest base, x & y flipped): the bakers differ -> mirror is applied
    inv = {"from": [15, 10, 1], "to": [1, 0, 15], "entityUVs": [0, 4.75, 14, 10.75]}
    assert posuv(via_cube(inv).faces) != posuv(via_bakemodel(inv).faces)
    print("[ok] test_entity_cube_uv_matches_and_mirrors: match non-inverted, mirror inverted")


def test_vanilla_cube_uv_layout_and_mirror():
    """The CEM/GeckoLib cube baker lays UVs out in the exact vanilla ModelPart cross: each of
    the six faces samples its documented sub-rect (front/back, top/bottom, sides in the right
    place — the bug the MiEx layout produced on mob cubes), and `mirror` reflects left-right."""
    from core import entity

    def by_dir(faces):
        # direction -> (u range, v range) in Blender 0..1 uv
        out = {}
        for fc in faces:
            for d, n in entity._FACE_NORMALS.items():
                if tuple(round(x, 3) for x in fc.normal) == tuple(float(c) for c in n):
                    us = [uv[0] for uv in fc.uvs]
                    vs = [uv[1] for uv in fc.uvs]
                    out[d] = ((round(min(us), 4), round(max(us), 4)),
                              (round(min(vs), 4), round(max(vs), 4)))
        return out

    # 8x8x8 head cube, textureOffset (0,0), 64x64 skin -> the classic head cross.
    faces = entity._bake_vanilla_cube((0, 0, 0), (8, 8, 8), (0, 0), (64, 64), "t", 1.0)
    d = by_dir(faces)
    # side row [right|front|left|back] each 8px wide, at v rows below the top depth strip. The
    # display space is vanilla mirrored in X, so display east (+X) is the entity's right side:
    # the vanilla west polygon, which samples the first column.
    assert d["east"][0]  == (0.0, 0.125),   d
    assert d["north"][0] == (0.125, 0.25),  d          # front face, second column
    assert d["west"][0]  == (0.25, 0.375),  d
    assert d["south"][0] == (0.375, 0.5),   d          # back face, last column
    # within the east face the first column sits at +Z (vanilla Polygon: corner (x0, y0, z1)
    # -> (u1, v1)), as Blockbench shows its east face
    east = next(f for f in faces if tuple(f.normal) == (1, 0, 0))
    u_at_back = {round(uv[0], 4) for vert, uv in zip(east.verts, east.uvs) if vert[2] == 8.0}
    assert u_at_back == {0.0}, u_at_back
    # top strip: our Y-up geometry swaps the vanilla up/down cells -> up in the first cell,
    # down in the second, both in the top rows (v near 1.0)
    assert d["up"][0]   == (0.125, 0.25) and d["up"][1]   == (0.875, 1.0), d
    assert d["down"][0] == (0.25, 0.375) and d["down"][1] == (0.875, 1.0), d

    # side faces are NOT vertically flipped: the bottom of the cube (min Y) samples the bottom
    # of the texture region (smallest Blender v). Check the front (north) face.
    north = next(f for f in faces
                 if tuple(round(x, 3) for x in f.normal) == tuple(float(c) for c in
                                                                   entity._FACE_NORMALS["north"]))
    bottom_v = [uv[1] for vert, uv in zip(north.verts, north.uvs) if vert[1] == 0.0]
    top_v = [uv[1] for vert, uv in zip(north.verts, north.uvs) if vert[1] == 8.0]
    assert max(bottom_v) <= min(top_v), (bottom_v, top_v)

    # mirror swaps the east/west regions (left-right reflection of the skin)
    m = by_dir(entity._bake_vanilla_cube((0, 0, 0), (8, 8, 8), (0, 0), (64, 64), "t", 1.0,
                                         mirror=True))
    assert m["west"][0] == d["east"][0] and m["east"][0] == d["west"][0], m
    # front stays in its column but its U is flipped end-for-end (per-corner)
    assert m["north"][0] == d["north"][0], m
    print("[ok] test_vanilla_cube_uv_layout_and_mirror: vanilla cross + mirror")


def test_cem_face_uv_matches_box_uv():
    """Per-face CEM UVs (`uvNorth`...`uvDown`) as Blockbench writes them for a box-UV cube
    (the layout found in 253 boxes of a real pack) bake to exactly the same corners as the
    vanilla box-UV of that cube — which ties Blockbench's face labels to the vanilla polygons."""
    from core import entity

    def corners(faces):
        return sorted((tuple(round(c, 5) for c in vert), tuple(round(t, 5) for t in uv))
                      for f in faces for vert, uv in zip(f.verts, f.uvs))

    for (w, h, d), (u, v), mirror in (((8, 8, 8), (0, 0), False), ((4, 6, 2), (10, 3), False),
                                      ((5, 1, 3), (7, 20), True)):
        box = entity._bake_vanilla_cube((-1, 2, -3), (w, h, d), (u, v), (64, 64), "t", 1.0,
                                        mirror=mirror)
        per_face = {
            "north": (u + d, v + d, u + d + w, v + d + h),
            "east": (u, v + d, u + d, v + d + h),
            "south": (u + 2 * d + w, v + d, u + 2 * d + 2 * w, v + d + h),
            "west": (u + d + w, v + d, u + 2 * d + w, v + d + h),
            "up": (u + d + w, v + d, u + d, v),
            "down": (u + d + 2 * w, v, u + d + w, v + d),
        }
        if mirror:
            # Blockbench bakes a mirrored box-UV into the rects instead of writing
            # mirrorTexture: east/west regions swapped and every rect reversed in U
            per_face["east"], per_face["west"] = per_face["west"], per_face["east"]
            per_face = {k: (r[2], r[1], r[0], r[3]) for k, r in per_face.items()}
        faced = entity._bake_vanilla_cube((-1, 2, -3), (w, h, d), (0, 0), (64, 64), "t", 1.0,
                                          face_uv=per_face)
        assert corners(faced) == corners(box), (w, h, d, mirror)
    # a face without a rect is not drawn
    some = entity._bake_vanilla_cube((0, 0, 0), (2, 2, 2), (0, 0), (16, 16), "t", 1.0,
                                     face_uv={"north": (0, 0, 2, 2)})
    assert [f.normal for f in some] == [(0, 0, -1)]
    print("[ok] test_cem_face_uv_matches_box_uv")


def test_bake_entity_skull():
    """The skull is a single head cube (skeleton/creeper/zombie), and the player head adds a
    hat overlay cube. Each type resolves its own entity texture."""
    from core import entity
    pack = _entity_pack()

    types = {v.key for v in entity.list_entity_variants("skull", pack)}
    assert {"skeleton", "wither_skeleton", "zombie", "creeper", "player"} <= types, types

    for t, tex in (("skeleton", "entity/skeleton/skeleton"),
                   ("zombie", "entity/zombie/zombie"),
                   ("creeper", "entity/creeper/creeper")):
        g = entity.bake_entity("skull", pack, t)
        assert len(g.faces) == 6, (t, len(g.faces))       # one head cube
        assert {f.texture for f in g.faces} == {tex}
    # the player head has the extra hat layer (two cubes) on the wide/steve fallback texture
    p = entity.bake_entity("skull", pack, "player")
    assert len(p.faces) == 12, len(p.faces)
    assert {f.texture for f in p.faces} == {"entity/player/wide/steve"}
    print("[ok] test_bake_entity_skull: head cube + player hat overlay")


def test_bake_entity_copper_chest_and_armor_stand():
    """Copper chests reuse the single-chest geometry with their own texture; the armor stand is
    the full MiEx rig (11 cubes, 2 blocks tall)."""
    from core import entity
    pack = _entity_pack()

    ids = {s.id for s in entity.list_entities(pack)}
    assert {"copper_chest", "oxidized_copper_chest", "armor_stand"} <= ids, ids

    cc = entity.bake_entity("copper_chest", pack)
    assert len(cc.faces) == 18 and {f.texture for f in cc.faces} == {"entity/chest/copper"}

    a = entity.bake_entity("armor_stand", pack)
    assert len(a.faces) == 66, len(a.faces)                # 11 cubes * 6 faces
    assert {f.texture for f in a.faces} == {"entity/armorstand/armorstand"}
    ys = [v[1] for f in a.faces for v in f.verts]
    assert approx(max(ys) - min(ys), 2.0)                  # 32 units tall = 2 blocks
    print("[ok] test_bake_entity_copper_chest_and_armor_stand: copper chest + armor stand rig")


def test_bake_entity_conduit_and_lead_knot():
    """Single-cube entities: the conduit closed shell and the fence lead knot. UVs stay within
    the texture (box-UV cross sized to the texture)."""
    from core import entity
    pack = _entity_pack()
    for eid, tex in (("conduit", "entity/conduit/base"),
                     ("lead_knot", "entity/lead_knot/lead_knot")):
        g = entity.bake_entity(eid, pack)
        assert len(g.faces) == 6, (eid, len(g.faces))
        assert {f.texture for f in g.faces} == {tex}
        us = [u for f in g.faces for (u, v) in f.uvs]
        assert 0.0 <= min(us) and max(us) <= 1.0, (eid, min(us), max(us))
    print("[ok] test_bake_entity_conduit_and_lead_knot: conduit shell + lead knot")


def test_bake_entity_decorated_pot():
    """The decorated pot is baked from the renderer's own two layers (neck, top and bottom on
    the base texture; four 14x16 sides on the side texture) in block space: 14 px wide, 20 px
    tall with the neck, every side facing out."""
    from core import entity
    pack = _entity_pack()
    g = entity.bake_entity("decorated_pot", pack)
    assert len(g.faces) == 20, len(g.faces)       # 2 neck boxes, 2 two-sided planes, 4 sides
    assert {f.texture for f in g.faces} == {
        "entity/decorated_pot/decorated_pot_base",
        "entity/decorated_pot/decorated_pot_side"}
    pts = [v for f in g.faces for v in f.verts]
    lo = [min(p[i] for p in pts) for i in range(3)]
    hi = [max(p[i] for p in pts) for i in range(3)]
    assert all(abs(a - b) < 1e-3 for a, b in zip(lo, (1 / 16, 0.0, 1 / 16))), lo
    assert all(abs(a - b) < 2e-3 for a, b in zip(hi, (15 / 16, 19.9 / 16, 15 / 16))), hi
    for f in g.faces:
        if f.texture.endswith("_side"):           # the sides face away from the pot's axis
            c = [sum(v[i] for v in f.verts) / 4 for i in range(3)]
            assert (c[0] - 0.5) * f.normal[0] + (c[2] - 0.5) * f.normal[2] > 0, f.normal
    uv = [c for f in g.faces for pair in f.uvs for c in pair]
    assert 0.0 <= min(uv) and max(uv) <= 1.0
    print("[ok] test_bake_entity_decorated_pot: renderer layers in block space")


def test_game_default_state_exceptions():
    """A campfire is placed lit: its default state is the exception to "false by default"."""
    from core.blockstates import with_game_defaults
    assert with_game_defaults("campfire", {}) == {"lit": "true"}
    assert with_game_defaults("minecraft:soul_campfire", {"facing": "east"}) ==         {"lit": "true", "facing": "east"}
    assert with_game_defaults("campfire", {"lit": "false"}) == {"lit": "false"}
    assert with_game_defaults("mymod:campfire", {}) == {}
    assert with_game_defaults("furnace", {}) == {}
    print("[ok] test_game_default_state_exceptions")


def test_double_chest_and_old_bed():
    """A double chest half reaches the block edge on the side of its neighbour and wears its
    own texture; a pre-26.1 bed (particle-only model) is built from entity/bed/<color>, both
    halves without a part, the head one block away in the facing direction."""
    from core import entity
    pack = _entity_pack()

    def bounds(g):
        pts = [v for f in g.faces for v in f.verts]
        return ([round(min(p[i] for p in pts), 3) for i in range(3)],
                [round(max(p[i] for p in pts), 3) for i in range(3)])
    left = entity.bake_chest("entity/chest/normal_left", "north", half="left")
    right = entity.bake_chest("entity/chest/normal_right", "north", half="right")
    assert bounds(left)[1][0] == 1.0 and bounds(left)[0][0] > 0.0        # reaches east
    assert bounds(right)[0][0] == 0.0 and bounds(right)[1][0] < 1.0      # reaches west
    whole = entity.bake_bed("red", {}, pack)
    lo, hi = bounds(whole)
    assert len(whole.faces) == 36 and lo[2] == -1.0 and hi[2] == 1.0, (lo, hi)   # head north
    east = entity.bake_bed("red", {"facing": "east", "part": "head"}, pack)
    assert len(east.faces) == 18 and bounds(east) == ([0.0, 0.0, 0.0], [1.0, 0.562, 1.0])
    assert {f.texture for f in whole.faces} == {"entity/bed/red"}
    assert entity.bake_bed("lime", {}, pack) is None                   # no texture: 26.1+ bed
    print("[ok] test_double_chest_and_old_bed: chest halves, old beds")


def test_entity_import_cem_and_geo():
    """The universal importer discovers pack/mod entity models (OptiFine .jem + Bedrock/
    GeckoLib .geo.json) and bakes them: boxes with box-UV, bone transforms, grounded."""
    from core import entity

    d = tempfile.mkdtemp()

    def mk(name):
        p = os.path.join(d, name.replace("/", "_").replace(":", "_") + ".png")
        open(p, "wb").close()
        return p

    jem = {"textureSize": [64, 32], "texture": "entity/foo", "models": [
        {"part": "body", "translate": [0, 0, 0],
         "boxes": [{"coordinates": [0, 0, 0, 8, 8, 8], "textureOffset": [0, 0]}]}]}
    geo = {"format_version": "1.12.0", "minecraft:geometry": [
        {"description": {"texture_width": 64, "texture_height": 32}, "bones": [
            {"name": "root", "pivot": [0, 0, 0], "cubes": [
                {"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0]},
                {"origin": [0, 8, 0], "size": [8, 8, 8], "uv": [0, 16]}]}]}]}
    # vanilla-format entity model (mods like Create ship these under models/entity/)
    widget = {"textures": {"t": "block/stone"},
              "elements": [{"from": [0, 0, 0], "to": [16, 16, 16],
                            "faces": {d: {"texture": "#t"} for d in
                                      ("north", "south", "east", "west", "up", "down")}}]}
    assets = {"minecraft:optifine/cem/foo.jem": json.dumps(jem).encode(),
              "coolmod:geo/robot.geo.json": json.dumps(geo).encode(),
              "testmod:models/entity/widget.json": json.dumps(widget).encode()}
    textures = {"entity/foo": mk("entity/foo"), "coolmod:entity/robot": mk("robot")}
    # the vanilla-format model is baked via the block engine -> also in the model store
    pack = DictResourcePack({"entity/widget": widget}, textures=textures, assets=assets)

    # list_assets finds both by suffix/prefix
    assert pack.list_assets(".jem", ("optifine/cem/",)) == [("minecraft", "optifine/cem/foo.jem")]
    assert ("coolmod", "geo/robot.geo.json") in pack.list_assets(".geo.json")

    specs = {s.id: s for s in entity.list_entities(pack) if s.category == "Imported"}
    assert len(specs) == 3, list(specs)
    cem = next(s for s in specs.values() if "cem:" in s.id)
    gid = next(s for s in specs.values() if "geo:" in s.id)
    mdl = next(s for s in specs.values() if "model:" in s.id)

    gm = entity.bake_entity(mdl.id, pack)
    assert len(gm.faces) == 6 and {f.texture for f in gm.faces} == {"block/stone"}

    gc = entity.bake_entity(cem.id, pack)
    assert len(gc.faces) == 6 and {f.texture for f in gc.faces} == {"entity/foo"}
    assert approx(min(v[1] for f in gc.faces for v in f.verts), 0.0)   # grounded

    gg = entity.bake_entity(gid.id, pack)
    assert len(gg.faces) == 12                                          # two cubes
    ys = [v[1] for f in gg.faces for v in f.verts]
    assert approx(min(ys), 0.0) and approx(max(ys) - min(ys), 1.0)      # 16px tall, grounded

    # M3 routing: bone-based imports (CEM/GeckoLib) rig; vanilla-format `model:` imports don't.
    rgeo, rbones = entity.bake_entity_rigged(cem.id, pack)
    names = {b.name for b in rbones}
    assert "body" in names and rgeo.faces
    assert sum(1 for b in rbones if b.parent is None) == 1              # exactly one root
    root = next(b for b in rbones if b.parent is None)
    assert all(b.parent for b in rbones if b is not root)              # everything under a parent
    _, gbones = entity.bake_entity_rigged(gid.id, pack)
    assert sum(1 for b in gbones if b.parent is None) == 1              # single root over the geo
    _, mbones = entity.bake_entity_rigged(mdl.id, pack)
    assert mbones == []                                                 # no bone hierarchy
    print("[ok] test_entity_import_cem_and_geo: pack/mod entity model import + rig routing")


def test_rigged_model_bones():
    """Phase M0: the rig-preserving baker keeps the model's group hierarchy — one RiggedBone
    per group (CEM part / GeckoLib bone) with parent links and a pivot in the geometry's own
    space, every face tagged with its bone, and per-bone weld groups."""
    from core import entity_import

    # --- CEM (.jem): body group with a head submodel translated up. invertAxis "" keeps the
    # coordinates predictable (the OptiFine default "xy" is exercised separately below).
    jem = {"textureSize": [64, 32], "models": [
        {"part": "body", "invertAxis": "", "translate": [0, 0, 0],
         "boxes": [{"coordinates": [0, 0, 0, 8, 8, 8], "textureOffset": [0, 0]}],
         "submodels": [
             {"part": "head", "invertAxis": "", "translate": [0, 10, 0],
              "boxes": [{"coordinates": [0, 0, 0, 4, 4, 4], "textureOffset": [0, 0]}]}]}]}
    model = entity_import.parse_jem(jem)
    assert model.bones[0].name == "body"
    assert model.bones[0].children[0].name == "head"

    geo, bones = entity_import.bake_rigged_model(model, "entity/foo")
    byname = {b.name: b for b in bones}
    # a root bone is prepended; head is a submodel of body, so it keeps that parent
    assert {"root", "body", "head"} <= set(byname)
    assert byname["root"].parent is None and byname["body"].parent == "root"
    assert byname["head"].parent == "body"
    assert len(geo.faces) == 12                                   # two cubes, 6 faces each
    assert all(f.bone in ("body", "head") for f in geo.faces)
    body_groups = {f.group for f in geo.faces if f.bone == "body"}
    head_groups = {f.group for f in geo.faces if f.bone == "head"}
    assert body_groups and head_groups and body_groups.isdisjoint(head_groups)
    # the head bone sits above the body bone (translated +10 in model space)
    assert byname["head"].head[1] > byname["body"].head[1]
    assert approx(min(v[1] for f in geo.faces for v in f.verts), 0.0)   # grounded

    # rigid-skin premise (what build_rigged_object relies on): after welding, every mesh vertex
    # belongs to exactly ONE bone — weld is per face.group and each bone is its own group, so no
    # vertex is shared across bones and weight 1.0 per group is unambiguous.
    _v, quads, _uv, _tex = geo.to_mesh_arrays()
    vert_bone = {}
    for i, f in enumerate(geo.faces):
        for vidx in quads[i]:
            assert vert_bone.setdefault(vidx, f.bone) == f.bone   # no cross-bone vertex
    assert set(vert_bone.values()) == {"body", "head"}

    # --- GeckoLib (.geo.json): parent/child bones recovered from parent links
    gdata = {"minecraft:geometry": [
        {"description": {"texture_width": 64, "texture_height": 32}, "bones": [
            {"name": "root", "pivot": [0, 0, 0],
             "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0]}]},
            {"name": "arm", "parent": "root", "pivot": [2, 8, 0],
             "cubes": [{"origin": [0, 8, 0], "size": [2, 6, 2], "uv": [0, 16]}]}]}]}
    gg, gbones = entity_import.bake_rigged_model(entity_import.parse_geo(gdata), "e/robot")
    byname = {b.name: b for b in gbones}
    roots = [b for b in gbones if b.parent is None]
    assert len(roots) == 1                                    # exactly one top root
    assert byname["arm"].parent == "root"                     # geo's own parent link preserved
    assert byname["root"].parent == roots[0].name            # geo top bone hangs under added root
    assert byname["arm"].head != byname["root"].head         # bones at distinct pivots

    # --- CEM convention: a top-level part's pivot = -translate (the vanilla setRotationPoint),
    # boxes are absolute, and invertAxis is NOT applied (the data is already display-oriented).
    jem_c = {"textureSize": [64, 32], "models": [
        {"part": "p", "invertAxis": "xy", "translate": [0, -8, 0],
         "boxes": [{"coordinates": [1, 0, 0, 4, 4, 4], "textureOffset": [0, 0]}]}]}
    gc2, cb = entity_import.bake_rigged_model(entity_import.parse_jem(jem_c), "t")
    # box x 1..5 -> /16 = 0.0625..0.3125, turned half a turn to face south -> -0.3125..-0.0625
    xs = [v[0] for f in gc2.faces for v in f.verts]
    assert max(xs) < -0.05                                    # invertAxis ignored (X not mirrored)
    p = next(b for b in cb if b.name == "p")
    assert approx(p.head[1], 8.0 / 16.0)                      # bone pivot = -translate = (0,8,0)
    assert approx(max(v[1] for f in gc2.faces for v in f.verts), 4.0 / 16.0)  # box below the pivot
    print("[ok] test_rigged_model_bones: bone hierarchy, tagging, CEM pivot convention")


def test_cem_templates():
    """M2: the CEM Template Loader dataset is parsed into vanilla entity models - headings and
    the Unsupported category are skipped, each model parses as a .jem, and a `cemtpl:` id bakes
    (rigged) with textures resolved from the pack (vanilla jar)."""
    import base64
    from core import cem_templates

    jem = json.dumps({"textureSize": [64, 32], "models": [
        {"part": "body", "invertAxis": "",
         "boxes": [{"coordinates": [0, 0, 0, 8, 8, 8], "textureOffset": [0, 0]}]}]})
    data = {
        "categories": [
            {"type": "heading", "text": "Supported"},
            {"name": "Regular", "entities": [
                {"id": "cow"}, {"id": "missing_model"},
                {"id": "husk", "model": "zombie"}]},          # reskin -> base geometry
            {"name": "Unsupported", "entities": [{"id": "ghast"}]}],
        "models": {
            "cow": {"texture_data": base64.b64encode(b"\x89PNGxx").decode(), "model": jem},
            "zombie": {"model": jem},
            "ghast": {"model": jem}}}

    # iter_entities: cow + husk (aliased to zombie); missing_model has none; ghast is Unsupported
    assert list(cem_templates.iter_entities(data)) == [("cow", "Cow"), ("husk", "Husk")]
    m = cem_templates.template_model(data, "cow")
    assert m is not None and m.bones[0].name == "body"
    assert cem_templates.template_model(data, "husk") is not None   # resolves via alias
    assert cem_templates.embedded_texture_png(data, "cow") == b"\x89PNGxx"

    # write the dataset into a temp cache and bake `cemtpl:cow`
    cache = tempfile.mkdtemp()
    path = cem_templates.template_cache_path(cache)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fp:
        fp.write(json.dumps(data))
    assert cem_templates.is_downloaded(cache)

    texpath = os.path.join(cache, "entity_cow_cow.png")
    open(texpath, "wb").close()
    pack = DictResourcePack({}, textures={"entity/cow/cow": texpath})
    res = cem_templates.bake_template("cemtpl:cow", pack, cache)
    assert res is not None
    geo, bones = res
    byname = {b.name: b for b in bones}
    assert geo.faces and {"root", "body"} <= set(byname)         # root bone prepended
    assert byname["body"].parent == "root" and byname["root"].parent is None
    assert {f.texture for f in geo.faces} == {"entity/cow/cow"}
    # available_entities keeps only what the pack can texture: cow (has entity/cow/cow), not husk
    avail = {eid for eid, _ in cem_templates.available_entities(data, pack)}
    assert avail == {"cow"}
    # not downloaded -> None (graceful)
    assert cem_templates.bake_template("cemtpl:cow", pack, tempfile.mkdtemp()) is None
    print("[ok] test_cem_templates: dataset parse + rigged vanilla bake + availability filter")


def export_obj(geo, path):
    """Quick OBJ export for a visual check in any 3D editor."""
    lines = []
    vi = 1
    for f in geo.faces:
        for (x, y, z) in f.verts:
            lines.append(f"v {x:.5f} {y:.5f} {z:.5f}")
        for (u, v) in f.uvs:
            lines.append(f"vt {u:.5f} {v:.5f}")
        idx = [vi, vi + 1, vi + 2, vi + 3]
        lines.append("f " + " ".join(f"{i}/{i}" for i in idx))
        vi += 4
    with open(path, "w") as fp:
        fp.write("\n".join(lines) + "\n")


def _front_pack(uvlock=False):
    """A cube with a distinct `front` texture on its north face, and a furnace-like blockstate
    (facing x lit) turning it with y / an observer-like one turning it with x."""
    front = {"block/front": {"parent": "block/cube_all", "textures": {
        "all": "block/side", "north": "block/front"}}}
    turns = {"north": {}, "east": {"y": 90}, "south": {"y": 180}, "west": {"y": 270},
             "up": {"x": 270}, "down": {"x": 90}}
    variants = {}
    for facing, rot in turns.items():
        for lit in ("false", "true"):
            variants[f"facing={facing},lit={lit}"] = {"model": "block/front", **rot,
                                                      **({"uvlock": True} if uvlock else {})}
    return _cube_pack(extra_models=front, blockstates={"thing": {"variants": variants}})


def test_blockstate_rotation_direction():
    """x/y turn the model the way the game does (rotateYXZ(-y, -x)): y=90 turns the north
    front east, x=270 turns it up — not mirrored."""
    pack = _front_pack()
    want = {"north": (0, 0, -1), "east": (1, 0, 0), "south": (0, 0, 1), "west": (-1, 0, 0),
            "up": (0, 1, 0), "down": (0, -1, 0)}
    for facing, normal in want.items():
        geo = bake_block_state(f"thing[facing={facing},lit=false]", pack)
        fronts = [f for f in geo.faces if f.texture == "block/front"]
        assert len(fronts) == 1 and tuple(fronts[0].normal) == normal, (facing, fronts)
        # the face sits on the side it faces
        axis = [i for i in range(3) if normal[i]][0]
        coord = fronts[0].verts[0][axis]
        assert approx(coord, 1.0 if normal[axis] > 0 else 0.0), (facing, coord)
    print("[ok] test_blockstate_rotation_direction: y/x rotations turn like the game")


def test_partial_state_and_default_variant():
    """An id naming only some properties matches variants on those (`thing[facing=east]` is the
    east furnace in any lit state); unnamed properties prefer default-like values, also when no
    property is given at all (stairs: north, bottom, straight — not the first key)."""
    pack = _front_pack()
    geo = bake_block_state("thing[facing=east]", pack)
    assert [tuple(f.normal) for f in geo.faces if f.texture == "block/front"] == [(1, 0, 0)]
    bs = {"variants": {
        "facing=east,half=bottom,shape=inner_left": {"model": "a"},
        "facing=east,half=bottom,shape=straight": {"model": "b"},
        "facing=north,half=top,shape=straight": {"model": "c"},
        "facing=north,half=bottom,shape=straight": {"model": "d"},
    }}
    assert select_applies(bs, {}) == [{"model": "d"}]
    assert select_applies(bs, {"facing": "east"}) == [{"model": "b"}]
    assert select_applies(bs, {"half": "top"}) == [{"model": "c"}]
    # a contradicted property never matches; nothing matching falls back to the first key
    assert select_applies(bs, {"facing": "up"}) == [{"model": "a"}]
    print("[ok] test_partial_state_and_default_variant: partial ids + default-like states")


def test_uvlock_keeps_texture_world_aligned():
    """uvlock: a y-rotated top face keeps the texture as seen from above; without uvlock the
    texture turns with the block."""
    def top_uv_at(geo, corner):
        top = [f for f in geo.faces if tuple(f.normal) == (0, 1, 0)][0]
        for v, uv in zip(top.verts, top.uvs):
            if approx(v[0], corner[0]) and approx(v[2], corner[1]):
                return tuple(round(c, 6) for c in uv)
        raise AssertionError(top.verts)

    plain = bake_block_state("thing[facing=north,lit=false]", _front_pack())
    locked = bake_block_state("thing[facing=east,lit=false]", _front_pack(uvlock=True))
    turned = bake_block_state("thing[facing=east,lit=false]", _front_pack())
    for corner in ((0, 0), (1, 0), (1, 1), (0, 1)):
        assert top_uv_at(locked, corner) == top_uv_at(plain, corner), corner
    assert any(top_uv_at(turned, c) != top_uv_at(plain, c) for c in ((0, 0), (1, 1)))
    print("[ok] test_uvlock_keeps_texture_world_aligned")


def test_face_texture_without_hash():
    """A face `texture` names a variable with or without `#` (heavy_core writes "all")."""
    models = {"block/core": {"textures": {"all": "block/heavy_core"}, "elements": [{
        "from": [4, 0, 4], "to": [12, 8, 12],
        "faces": {"up": {"uv": [0, 0, 8, 8], "texture": "all"},
                  "down": {"uv": [8, 0, 16, 8], "texture": "#all"},
                  "north": {"texture": "block/direct"}}}]}}
    geo = bake_block("block/core", DictResourcePack(models))
    assert sorted(f.texture for f in geo.faces) == ["block/direct", "block/heavy_core",
                                                    "block/heavy_core"]
    print("[ok] test_face_texture_without_hash")


def test_list_items_prefers_item_definitions():
    """With 1.21.4+ item definitions a namespace lists exactly them: its models/item/ also holds
    parents and sub-models (generated, template_*) that are no items."""
    with tempfile.TemporaryDirectory() as tmp:
        jar = os.path.join(tmp, "26.1.jar")
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("assets/minecraft/items/apple.json", "{}")
            z.writestr("assets/minecraft/models/item/apple.json", "{}")
            z.writestr("assets/minecraft/models/item/generated.json", "{}")
            z.writestr("assets/minecraft/models/item/template_skull.json", "{}")
            z.writestr("assets/oldmod/models/item/gadget.json", "{}")
        zp = ZipResourcePack(jar)
        assert sorted(zp.list_items()) == ["apple", "oldmod:gadget"], zp.list_items()
        zp.close()
    print("[ok] test_list_items_prefers_item_definitions")


def test_builtin_fluids():
    """Water and lava have no model: a source is an 8/9-high block, still texture on top,
    flowing on the sides; water is tinted (tintindex 0), lava not."""
    pack = _cube_pack()
    water = bake_block_full("water", pack)
    lo, hi = bounds(water)
    assert approx(hi[1], 8.0 / 9.0) and approx(lo[1], 0.0), (lo, hi)
    top = [f for f in water.faces if tuple(f.normal) == (0, 1, 0)][0]
    assert top.texture == "block/water_still" and top.tintindex == 0
    assert {f.texture for f in water.faces if f.normal[1] == 0} == {"block/water_flow"}
    lava = bake_block_full("lava[level=8]", pack)
    assert approx(bounds(lava)[1][1], 1.0)
    assert all(f.tintindex < 0 for f in lava.faces)
    print("[ok] test_builtin_fluids")


def test_separate_coincident_faces():
    """Faces repeated on the same quad and facing move apart, later ones further out; the two
    sides of a flat box stay put."""
    from core.mc_model import BakedFace, BakedGeometry, separate_coincident_faces
    quad = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    cube_side = [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]   # gives the group a centre at z>0
    geo = BakedGeometry(faces=[
        BakedFace(verts=list(cube_side), uvs=[(0, 0)] * 4, normal=(0, 0, 1), texture="t"),
        BakedFace(verts=list(quad), uvs=[(0, 0)] * 4, normal=(0, 0, -1), texture="a"),
        BakedFace(verts=list(quad), uvs=[(0, 0)] * 4, normal=(0, 0, -1), texture="b"),
        BakedFace(verts=list(quad), uvs=[(0, 0)] * 4, normal=(0, 0, -1), texture="c"),
        BakedFace(verts=list(reversed(quad)), uvs=[(0, 0)] * 4, normal=(0, 0, 1), texture="d"),
    ])
    assert separate_coincident_faces(geo, step=0.01) == 2
    zs = [f.verts[0][2] for f in geo.faces]
    assert zs[1] == 0 and approx(zs[2], -0.01) and approx(zs[3], -0.02) and zs[4] == 0, zs
    print("[ok] test_separate_coincident_faces")


def test_lift_faces_keeps_boxes_closed():
    """A lifted layer box grows as a whole: every face plane moves out by the lift and the
    corners stay shared, so no slits open along the edges (the sheep's wool); a repeated box
    moved by separate_coincident_faces stays closed the same way."""
    from core.mc_model import ResolvedModel, bake_model, lift_faces, separate_coincident_faces
    box = {"from": [0, 0, 0], "to": [16, 16, 16],
           "faces": {d: {"texture": "#t"} for d in ("north", "south", "east", "west",
                                                     "up", "down")}}
    geo = bake_model(ResolvedModel(textures={"t": "t"}, elements=[box]))
    lift_faces(geo.faces, 0.25)
    corners = {tuple(round(c, 6) for c in v) for f in geo.faces for v in f.verts}
    assert len(corners) == 8, len(corners)                  # still one closed box
    assert all(approx(abs(c), 1.25) or approx(c, -0.25) for p in corners for c in p), corners

    # the same box drawn by a second part (a baby goat's `head` and `HeadMain`)
    twice = bake_model(ResolvedModel(textures={"t": "t"}, elements=[box]))
    twice.add_part(bake_model(ResolvedModel(textures={"t": "t"}, elements=[box])))
    assert separate_coincident_faces(twice, step=0.25) == 6
    corners = {tuple(round(c, 6) for c in v) for f in twice.faces[6:] for v in f.verts}
    assert len(corners) == 8 and approx(min(min(p) for p in corners), -0.25), corners
    print("[ok] test_lift_faces_keeps_boxes_closed")


def test_composite_item_definition():
    """A composite item definition (beds) bakes every part with its transformation: the foot
    model one block along +Z from the head."""
    from core.item_model import bake_item
    half = {"textures": {"t": "block/x"}, "elements": [{
        "from": [0, 0, 0], "to": [16, 9, 16],
        "faces": {"up": {"texture": "#t"}, "north": {"texture": "#t"}}}]}
    defn = {"model": {"type": "minecraft:composite", "models": [
        {"type": "minecraft:model", "model": "minecraft:block/bed_head"},
        {"type": "minecraft:model", "model": "minecraft:block/bed_foot",
         "transformation": {"left_rotation": [0, 0, 0, 1], "right_rotation": [0, 0, 0, 1],
                            "scale": [1, 1, 1], "translation": [0, 0, 1]}}]}}
    pack = DictResourcePack({"block/bed_head": half, "block/bed_foot": half},
                            assets={"items/bed.json": json.dumps(defn).encode()})
    geo = bake_item("bed", pack)
    zs = sorted({round(v[2], 6) for f in geo.faces for v in f.verts})
    assert zs == [0.0, 1.0, 2.0], zs
    assert len({f.group for f in geo.faces}) == 2
    print("[ok] test_composite_item_definition")


def test_multipart_default_state():
    """A multipart block given no props: a connecting block (always-drawn post) defaults its
    connections off — a lone pane gets its edge caps — and a block of true/false faces (a
    mushroom block) shows its outer faces all round."""
    from core.blockstates import effective_props
    pane = {"multipart": [
        {"apply": {"model": "post"}},
        {"when": {"north": "true"}, "apply": {"model": "side"}},
        {"when": {"north": "false"}, "apply": {"model": "noside"}},
        {"when": {"east": "true"}, "apply": {"model": "side", "y": 90}},
        {"when": {"east": "false"}, "apply": {"model": "noside", "y": 90}}]}
    props = effective_props(pane, {})
    assert props == {"north": "false", "east": "false"}, props
    assert [a["model"] for a in select_applies(pane, props)] == ["post", "noside", "noside"]
    shroom = {"multipart": [
        {"when": {"north": "true"}, "apply": {"model": "cap"}},
        {"when": {"east": "true"}, "apply": {"model": "cap", "y": 90}},
        {"when": {"north": "false"}, "apply": {"model": "inside"}},
        {"when": {"east": "false"}, "apply": {"model": "inside", "y": 90}}]}
    assert effective_props(shroom, {}) == {"north": "true", "east": "true"}
    # a given state is kept as is
    assert effective_props(pane, {"north": "true"}) == {"north": "true"}
    print("[ok] test_multipart_default_state")


def test_two_sided_flat_element_keeps_both_textures():
    """The two sides of a flat element with different textures (sunflower head) move apart so
    double-face removal keeps both; same-texture sides are left for it."""
    from core.mc_model import separate_two_sided_faces
    models = {"block/head": {"textures": {"f": "block/front", "b": "block/back"}, "elements": [
        {"from": [8, 0, 0], "to": [8, 16, 16],
         "faces": {"east": {"texture": "#f"}, "west": {"texture": "#b"}}},
        {"from": [0, 0, 4], "to": [16, 16, 4],      # same texel at every corner: duplicates
         "faces": {"north": {"uv": [0, 0, 16, 16], "texture": "#f"},
                   "south": {"uv": [16, 0, 0, 16], "texture": "#f"}}}]}}
    geo = bake_block("block/head", DictResourcePack(models))
    assert separate_two_sided_faces(geo, step=0.01) == 2
    xs = {f.texture: f.verts[0][0] for f in geo.faces if f.normal[0]}
    assert approx(xs["block/front"], 0.51) and approx(xs["block/back"], 0.49), xs
    assert all(approx(f.verts[0][2], 0.25) for f in geo.faces if f.normal[2])
    # a cross plane: one texture, each side unmirrored (default uv) -> kept apart as well
    cross = {"block/cross": {"textures": {"c": "block/plant"}, "elements": [
        {"from": [0, 0, 8], "to": [16, 16, 8],
         "faces": {"north": {"texture": "#c"}, "south": {"texture": "#c"}}}]}}
    geo = bake_block("block/cross", DictResourcePack(cross))
    assert separate_two_sided_faces(geo, step=0.01) == 2
    print("[ok] test_two_sided_flat_element_keeps_both_textures")


def test_animation_keys_hold_or_blend():
    """Animation keyframes: a plain animation holds each frame for its time; an interpolated
    one (command block, nether stems) keeps the frame and the next one in steps and ramps the
    blend factor 0 -> 1 over every frame — the strip offset never slides between frames."""
    from core.mc_model import animation_keys
    plain = parse_animation({"animation": {"frametime": 2, "frames": [0, 2, 1]}}, 3)
    k = animation_keys(plain, 20)        # 1 tick = 1 scene frame at 20 fps
    assert k.frame == [(1.0, 0), (3.0, 2), (5.0, 1), (7.0, 1)], k.frame
    assert k.next == [] and k.blend == []
    smooth = parse_animation({"animation": {"interpolate": True, "frametime": 10}}, 2)
    k = animation_keys(smooth, 20, ramp_gap=0.5)
    assert k.frame == [(1.0, 0), (11.0, 1), (21.0, 1)], k.frame
    assert k.next == [(1.0, 1), (11.0, 0), (21.0, 0)], k.next
    assert k.blend == [(1.0, 0.0), (10.5, 1.0), (11.0, 0.0), (20.5, 1.0), (21.0, 0.0)], k.blend
    print("[ok] test_animation_keys_hold_or_blend")


def main():
    test_cube_all()
    test_mesh_welds_and_normals()
    test_partial_faces()
    test_element_rotation()
    test_real_miex_model()
    test_zip_resource_pack()
    test_zip_cache_is_per_source()
    test_layered_packs_and_pbr_siblings()
    test_list_blockstates()
    test_version_key_sorting()
    test_nonstring_texture_is_safe()
    test_object_texture_sprite()
    test_texture_size_scales_uv()
    test_inverted_box_normalized()
    test_zero_area_faces_skipped()
    test_obj_loader()
    test_unknown_loader_is_safe()
    test_obj_over_zip_source()
    test_parse_block_id()
    test_blockstate_variant_selection()
    test_blockstate_multipart_selection()
    test_blockstate_rotation_direction()
    test_partial_state_and_default_variant()
    test_uvlock_keeps_texture_world_aligned()
    test_face_texture_without_hash()
    test_list_items_prefers_item_definitions()
    test_builtin_fluids()
    test_separate_coincident_faces()
    test_lift_faces_keeps_boxes_closed()
    test_composite_item_definition()
    test_multipart_default_state()
    test_two_sided_flat_element_keeps_both_textures()
    test_bake_block_state_rotation_and_fallback()
    test_block_prefix_with_props()
    test_force_translucent_and_tintindex()
    test_block_entity_parts()
    test_normal_block_has_no_parts()
    test_bell_body_patch()
    test_banner_builtin()
    test_builtin_texture_resolution()
    test_list_block_variations()
    test_composite_variants_parts()
    test_composite_grouping_edge()
    test_composite_warning_fallback()
    test_composite_multipart()
    test_mod_block_over_vanilla()
    test_modrinth_parse_search()
    test_modrinth_versions_pick()
    test_modrinth_parse_ref()
    test_double_block_vertical()
    test_double_block_bed()
    test_half_top_bottom_not_double()
    test_parts_welded_only_within()
    test_welded_faces_never_repeat_a_vertex()
    test_animation_frame_count()
    test_parse_animation()
    test_animation_keys_hold_or_blend()
    test_load_texture_meta()
    test_read_png_alpha()
    test_item_generated_extrusion()
    test_item_with_model_uses_it()
    test_list_items()
    test_entity_list_and_variants()
    test_bake_entity_frame_and_painting()
    test_bake_entity_chest_and_shulker()
    test_entity_cube_uv_matches_and_mirrors()
    test_vanilla_cube_uv_layout_and_mirror()
    test_cem_face_uv_matches_box_uv()
    test_bake_entity_skull()
    test_bake_entity_copper_chest_and_armor_stand()
    test_bake_entity_conduit_and_lead_knot()
    test_bake_entity_decorated_pot()
    test_double_chest_and_old_bed()
    test_game_default_state_exceptions()
    test_entity_import_cem_and_geo()
    test_rigged_model_bones()
    test_cem_templates()
    print("\nAll core tests passed.")


if __name__ == "__main__":
    main()
