"""Tests for the McMax Extras pack (no Blender, no game files): the scrambled file keeps no
readable trace of its models and decodes back, and the models of extras/ convert into assets
the shared pipeline lists and bakes (GeckoLib entities, the OBJ item, the animations)."""

import json
import os
import shutil
import sys
import tempfile

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO, "mcmax"))
sys.path.insert(0, os.path.join(_REPO, "scripts"))

from core import entity_import, extras_pack, geo_anim  # noqa: E402
from core.item_model import bake_item  # noqa: E402
from core.mc_model import open_resource_pack  # noqa: E402

import build_extras  # noqa: E402

_SRC = os.path.join(_REPO, "extras")


def test_scrambled_round_trip():
    """Nothing of the pack reads in the file, the same files give the same bytes, and they
    come back as they went in; anything else is refused."""
    files = {"pack.mcmeta": b"{}", "assets/mcmax_extras/geo/secret.geo.json": b'{"x": 1}'}
    blob = extras_pack.encode(files)
    assert blob == extras_pack.encode(dict(reversed(list(files.items()))))
    for word in (b"secret", b"geo.json", b"assets", b"PK\x03\x04"):
        assert word not in blob, word
    assert extras_pack.decode(blob) == files
    for bad in (b"PK\x03\x04", blob[:-7]):
        try:
            extras_pack.decode(bad)
        except ValueError:
            continue
        raise AssertionError("a damaged pack was accepted")
    print("[ok] test_scrambled_round_trip")


def test_extract_stays_inside():
    """A name that climbs out of the folder is not written."""
    blob = extras_pack.encode({"assets/a.txt": b"a", "../escape.txt": b"x"})
    tmp = tempfile.mkdtemp()
    try:
        dest = os.path.join(tmp, "pack")
        extras_pack.extract(blob, dest)
        assert os.path.isfile(os.path.join(dest, "assets", "a.txt"))
        assert not os.path.exists(os.path.join(tmp, "escape.txt"))
    finally:
        shutil.rmtree(tmp)
    print("[ok] test_extract_stays_inside")


def test_blockbench_cube_export():
    """Blockbench's Bedrock export: X mirrored, rotations (-x, -y, z); box UV when every face
    is drawn, per-face UV (up/down flipped) when a face is hidden."""
    el = {"from": [1, 2, 3], "to": [4, 6, 8], "box_uv": True, "uv_offset": [8, 4],
          "mirror_uv": True, "origin": [2, 2, 2], "rotation": [10, 20, 30],
          "faces": {d: {"uv": [0, 0, 1, 1], "texture": 0} for d in build_extras._DIRS}}
    cube = build_extras._cube(el)
    assert cube["origin"] == [-4, 2, 3] and cube["size"] == [3, 4, 5]
    assert cube["uv"] == [8, 4] and cube["mirror"] is True
    assert cube["pivot"] == [-2, 2, 2] and cube["rotation"] == [-10, -20, 30]
    el["faces"]["west"]["texture"] = None
    el["faces"]["up"]["uv"] = [10, 0, 13, 5]
    cube = build_extras._cube(el)
    assert "west" not in cube["uv"] and "mirror" not in cube
    assert cube["uv"]["up"] == {"uv": [13, 5], "uv_size": [-3, -5]}
    print("[ok] test_blockbench_cube_export")


def test_models_of_extras():
    """Every model of extras/ is listed (entities tagged as extras, the item by its id) and
    bakes into faces through the shared pipeline; Mrk's animations read as poses."""
    if not os.path.isdir(_SRC):
        print("[skip] test_models_of_extras (no extras/)")
        return
    files = build_extras.build_files(_SRC)
    tmp = tempfile.mkdtemp()
    try:
        extras_pack.extract(extras_pack.encode(files), tmp)
        pack = open_resource_pack(tmp)
        specs = {s.id: s for s in entity_import.discover_specs(pack)}
        geo_ids = sorted(f[:-len(".bbmodel")] for f in os.listdir(_SRC) if f.endswith(".bbmodel"))
        assert geo_ids
        for ident in geo_ids:
            eid = f"import:geo:{extras_pack.NAMESPACE}:geo/{ident}.geo.json"
            assert eid in specs, eid
            assert specs[eid].label == f"{ident} (extras)"
            geo, _offset = specs[eid].build(pack, None)
            assert len(geo.faces) > 0, ident
            assert all(f.texture == f"{extras_pack.NAMESPACE}:entity/{ident}" for f in geo.faces)
            rigged = entity_import.bake_rigged(eid, pack)
            assert rigged is not None and rigged[1], ident

        items = [f[:-len(".obj")] for f in os.listdir(_SRC) if f.endswith(".obj")]
        listed = pack.list_items()
        for ident in items:
            assert f"{extras_pack.NAMESPACE}:{ident}" in listed, ident
            geo = bake_item(f"{extras_pack.NAMESPACE}:{ident}", pack)
            with open(os.path.join(_SRC, ident + ".obj"), encoding="utf-8") as fh:
                n_faces = sum(1 for line in fh if line.startswith("f "))
            assert len(geo.faces) == n_faces, (ident, len(geo.faces), n_faces)

        anim = os.path.join(tmp, "assets", extras_pack.NAMESPACE, "animations", "mrk.animation.json")
        if os.path.isfile(anim):
            with open(anim, "rb") as fh:
                poses = geo_anim.load_poses(fh.read())
            assert poses, "no pose read from Mrk's animations"
            with open(os.path.join(tmp, "assets", extras_pack.NAMESPACE, "geo", "mrk.geo.json"),
                      encoding="utf-8") as fh:
                bones = {b["name"] for b in json.load(fh)["minecraft:geometry"][0]["bones"]}
            assert all(set(p.bones) <= bones for p in poses)
    finally:
        shutil.rmtree(tmp)
    print("[ok] test_models_of_extras")


def main():
    test_scrambled_round_trip()
    test_extract_stays_inside()
    test_blockbench_cube_export()
    test_models_of_extras()
    print("all McMax Extras tests passed")


if __name__ == "__main__":
    main()
