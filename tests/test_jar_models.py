"""Tests for reading vanilla entity models from the client jar (no Blender needed):
the class-file reader + bytecode interpreter on a hand-assembled class, the layer -> rig
conversion on a synthetic model, and — when a Minecraft 26.1+ jar is installed — a real
extraction."""

import os
import struct
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core.jvm_class import parse_class  # noqa: E402
from core.jvm_interp import Interpreter, JList  # noqa: E402
from core import jar_models  # noqa: E402
from core.entity_import import bake_rigged_model  # noqa: E402


class _ClassWriter:
    """Just enough of a class-file writer to assemble test methods by hand."""

    def __init__(self):
        self.pool = []
        self.index = {}

    def _const(self, key, raw: bytes) -> int:
        if key not in self.index:
            self.pool.append(raw)
            self.index[key] = len(self.pool)
        return self.index[key]

    def utf8(self, s: str) -> int:
        b = s.encode("utf-8")
        return self._const(("utf8", s), b"\x01" + struct.pack(">H", len(b)) + b)

    def cls(self, name: str) -> int:
        return self._const(("class", name), b"\x07" + struct.pack(">H", self.utf8(name)))

    def string(self, s: str) -> int:
        return self._const(("str", s), b"\x08" + struct.pack(">H", self.utf8(s)))

    def method_ref(self, owner: str, name: str, desc: str) -> int:
        nat = self._const(("nat", name, desc), b"\x0c" + struct.pack(
            ">HH", self.utf8(name), self.utf8(desc)))
        return self._const(("mref", owner, name, desc), b"\x0a" + struct.pack(
            ">HH", self.cls(owner), nat))

    def build(self, name: str, methods) -> bytes:
        this_i, super_i = self.cls(name), self.cls("java/lang/Object")
        code_i = self.utf8("Code")
        body = b""
        for mname, desc, code, max_locals in methods:
            attr = struct.pack(">HHI", 8, max_locals, len(code)) + code + b"\x00\x00\x00\x00"
            body += struct.pack(">HHHH", 0x0009, self.utf8(mname), self.utf8(desc), 1)
            body += struct.pack(">HI", code_i, len(attr)) + attr
        out = b"\xca\xfe\xba\xbe\x00\x00\x00\x41"
        out += struct.pack(">H", len(self.pool) + 1) + b"".join(self.pool)
        out += struct.pack(">HHHH", 0x0021, this_i, super_i, 0)
        out += struct.pack(">H", 0)                       # fields
        out += struct.pack(">H", len(methods)) + body
        out += struct.pack(">H", 0)                       # attributes
        return out


def _demo_class() -> bytes:
    w = _ClassWriter()
    of = w.method_ref("com/google/common/collect/ImmutableList", "of",
                      "(Ljava/lang/Object;Ljava/lang/Object;)Lcom/google/common/collect/ImmutableList;")
    a, b = w.string("a"), w.string("b")
    # static int sum(int n) { int s = 0; for (int i = 0; i < n; i++) s += i; return s; }
    sum_code = bytes([0x03, 0x3c, 0x03, 0x3d, 0x1c, 0x1a, 0xa2, 0x00, 0x0d, 0x1b, 0x1c, 0x60,
                      0x3c, 0x84, 0x02, 0x01, 0xa7, 0xff, 0xf4, 0x1b, 0xac])
    # static float half(float f) { return f / 2f; }
    half_code = bytes([0x22, 0x0d, 0x6e, 0xae])
    # static List pair() { return ImmutableList.of("a", "b"); }
    pair_code = bytes([0x12, a, 0x12, b, 0xb8]) + struct.pack(">H", of) + bytes([0xb0])
    # static int twice(int n) { return sum(n) + sum(n); }  -- a call into the same class
    s = w.method_ref("t/Demo", "sum", "(I)I")
    twice_code = bytes([0x1a, 0xb8]) + struct.pack(">H", s) + bytes([0x1a, 0xb8]) + \
        struct.pack(">H", s) + bytes([0x60, 0xac])
    return w.build("t/Demo", [("sum", "(I)I", sum_code, 3), ("half", "(F)F", half_code, 1),
                              ("pair", "()Ljava/util/List;", pair_code, 0),
                              ("twice", "(I)I", twice_code, 1)])


def test_interpreter_runs_bytecode():
    data = _demo_class()
    cf = parse_class(data)
    assert cf.name == "t/Demo" and {m.name for m in cf.methods} == {"sum", "half", "pair",
                                                                     "twice"}
    it = Interpreter(lambda name: data if name == "t/Demo" else None)
    assert it.invoke_static("t/Demo", "sum", "(I)I", [5]) == 10
    assert it.invoke_static("t/Demo", "half", "(F)F", [3.0]) == 1.5
    pair = it.invoke_static("t/Demo", "pair", "()Ljava/util/List;")
    assert isinstance(pair, JList) and list(pair) == ["a", "b"]
    assert it.invoke_static("t/Demo", "twice", "(I)I", [4]) == 12
    print("[ok] test_interpreter_runs_bytecode")


def _part(pose=(0, 0, 0), cubes=(), children=()):
    return {"pose": list(pose) + [0.0, 0.0, 0.0][:6 - len(pose)] + [1.0, 1.0, 1.0]
            if len(pose) <= 6 else list(pose),
            "cubes": list(cubes), "children": [list(c) for c in children]}


def _cube(origin, size, uv=(0, 0), grow=(0, 0, 0)):
    return {"origin": list(origin), "size": list(size), "grow": list(grow), "mirror": False,
            "uv": list(uv), "uv_scale": [1.0, 1.0], "faces": None}


def test_layer_to_rig():
    """A camel-like vanilla tree: ears are children of the head, the head of the body, and the
    top-level legs get attached to the body; vanilla X is mirrored and the Y-down pose becomes
    a Y-up bone head; a grown cube keeps the box-UV of its ungrown size."""
    ear = _part((2.5, -21.0, -9.5), [_cube((-0.5, 0.5, -1.0), (3, 1, 2))])
    head = _part((0.0, -3.0, -19.5), [_cube((-3.5, -7.0, -15.0), (7, 8, 19))],
                 [("left_ear", ear), ("empty", _part())])
    body = _part((0.0, 4.0, 9.5), [_cube((-7.5, -12.0, -23.5), (15, 12, 27), grow=(0.5, 0.5, 0.5))],
                 [("head", head)])
    leg = _part((4.9, 9.5, 9.5), [_cube((-2.5, -2.5, -2.5), (5, 21, 5))])
    layer = {"model": "camelish", "layer": "main", "owner": "", "texture_size": [128, 128],
             "root": _part(children=[("body", body), ("left_hind_leg", leg)])}

    model = jar_models.to_imported_model(layer)
    assert [b.name for b in model.bones] == ["body", "left_hind_leg"]
    assert [c.name for c in model.bones[0].children[0].children] == ["left_ear"]  # empty pruned
    geo, bones = bake_rigged_model(model, "t")
    parent = {b.name: b.parent for b in bones}
    assert parent == {"root": None, "body": "root", "head": "body", "left_ear": "head",
                      "left_hind_leg": "body"}
    heads = {b.name: b.head for b in bones}
    # the model faces south (+Z) like the entity at yaw 0, so its left (vanilla +X) is at +X:
    # the CEM display space (X mirrored) turned half a turn
    assert heads["left_hind_leg"][0] > 0 > -heads["left_hind_leg"][0]
    # the grown body box is 16x13x28 but its UV still spans the 15x12x27 layout
    body_faces = [f for f in geo.faces if f.bone == "body"]
    xs = [v[0] * 16 for f in body_faces for v in f.verts]
    assert abs((max(xs) - min(xs)) - 16.0) < 1e-6
    us = [u * 128 for f in body_faces for u, _v in f.uvs]
    assert abs(max(us) - (2 * 27 + 2 * 15)) < 1e-6
    print("[ok] test_layer_to_rig")


def test_flat_boxes_have_no_degenerate_faces():
    """Zero-thickness vanilla boxes (bogged mushrooms, dragon wings) keep their two visible
    sides but drop the collapsed edge faces: a welded quad with repeated vertex indices hangs
    Blender."""
    plane = _part((0.0, 0.0, 0.0), [_cube((-3.0, -4.0, 0.0), (6, 4, 0))])
    wing = _part((0.0, 0.0, 0.0), [_cube((-56.0, -4.0, -4.0), (56, 0, 56))])
    layer = {"model": "flat", "layer": "main", "owner": "", "texture_size": [256, 256],
             "root": _part(children=[("mushroom", plane), ("wing", wing)])}
    geo, _bones = bake_rigged_model(jar_models.to_imported_model(layer), "t")
    _verts, quads, _uvs, _tex = geo.to_mesh_arrays()
    assert len(quads) == 4                               # front + back of each plane
    assert all(len(set(q)) == 4 for q in quads)
    # the two sides no longer share vertices (no duplicate polygons) nor a plane (no z-fighting)
    assert len({frozenset(q) for q in quads}) == 4
    sides = [frozenset(tuple(round(c, 6) for c in v) for v in f.verts) for f in geo.faces]
    assert len(set(sides)) == 4
    print("[ok] test_flat_boxes_have_no_degenerate_faces")


def test_numbered_parts_chain():
    """Touching numbered parts in a line become a chain (neck0 -> ... -> neck3 -> head), while
    a ring of numbered parts around the body (tentacles) stays attached to the body."""
    import math
    body = _part((0.0, 0.0, 0.0), [_cube((-8.0, -4.0, -8.0), (16, 8, 16))])
    children = [("body", body)]
    for i in range(4):                                   # 10 px cubes, 10 px apart along -Z
        children.append((f"neck{i}", _part((0.0, 0.0, -13.0 - 10.0 * i),
                                           [_cube((-5.0, -5.0, -5.0), (10, 10, 10))])))
    # the head box starts where neck3 ends (z = -48)
    children.append(("head", _part((0.0, 0.0, -48.0), [_cube((-6.0, -6.0, -12.0), (12, 12, 12))])))
    for i in range(8):                                   # 2 px rods on a radius-6 ring below
        a = i * math.pi / 4
        children.append((f"tentacle{i}", _part((6 * math.cos(a), 4.0, 6 * math.sin(a)),
                                               [_cube((-1.0, 0.0, -1.0), (2, 10, 2))])))
    for i in range(5):                                   # a tail whose pivots bob up and down
        children.append((f"tail{i}", _part((0.0, (-1.0) ** i, 12.0 + 3.0 * i),
                                           [_cube((-1.0, -1.5, -1.5), (2, 3, 3))])))
    # a plate sitting inside neck1 (like silverfish fuzz on a segment)
    children.append(("fuzz", _part((0.0, -6.0, -23.0), [_cube((-6.0, 0.0, -3.0), (12, 3, 6))])))
    layer = {"model": "chainy", "layer": "main", "owner": "", "texture_size": [64, 64],
             "root": _part(children=children)}
    _geo, bones = bake_rigged_model(jar_models.to_imported_model(layer), "t")
    parent = {b.name: b.parent for b in bones}
    assert [parent[f"neck{i}"] for i in range(4)] == ["body", "neck0", "neck1", "neck2"]
    assert parent["head"] == "neck3"
    assert all(parent[f"tentacle{i}"] == "body" for i in range(8))
    assert [parent[f"tail{i}"] for i in range(5)] == ["body", "tail0", "tail1", "tail2", "tail3"]
    assert parent["fuzz"] == "neck1"

    # no body to hang from: a tapering segment run starts at its thick end, whatever its index
    segs = [(f"segment{i}", _part((0.0, 0.0, 3.0 * i), [_cube((-s, 0.0, -1.5), (2 * s, 2, 3))]))
            for i, s in enumerate((0.5, 1.0, 1.5, 2.0))]
    worm = {"model": "worm", "layer": "main", "owner": "", "texture_size": [64, 32],
            "root": _part(children=segs)}
    _geo, bones = bake_rigged_model(jar_models.to_imported_model(worm), "t")
    parent = {b.name: b.parent for b in bones}
    assert [parent[f"segment{i}"] for i in range(3)] == ["segment1", "segment2", "segment3"]
    assert parent["segment3"] == "root"
    print("[ok] test_numbered_parts_chain")


def test_root_pose_and_tex_scale():
    """The root's own pose (a 26.1+ mesh transformer: the ghast x4.5, the arrow x0.9) sizes the
    whole model; a cube's texScale divides its box-UV by the texture size times the scale (the
    arrow's planes show 5 texel rows on 4 units); a baby model is its adult's Age axis."""
    box = _part((0.0, 0.0, 0.0), [_cube((-4.0, -8.0, -4.0), (8, 8, 8))])
    plain = {"model": "m", "layer": "main", "owner": "", "texture_size": [64, 64],
             "root": _part(children=[("body", box)])}
    big = dict(plain, root=_part((0.0, -12.0, 0.0, 0.0, 0.0, 0.0, 4.5, 4.5, 4.5),
                                 children=[("body", box)]))

    def width(layer):
        geo, _bones = bake_rigged_model(jar_models.to_imported_model(layer), "t")
        xs = [v[0] * 16 for f in geo.faces for v in f.verts]
        return max(xs) - min(xs)
    assert abs(width(plain) - 8.0) < 1e-6 and abs(width(big) - 36.0) < 1e-6

    cross = _cube((-12.0, -2.0, 0.0), (16, 4, 0))
    cross["uv_scale"] = [1.0, 0.8]
    arrow = {"model": "arrow", "layer": "main", "owner": "", "texture_size": [32, 32],
             "root": _part(children=[("cross", _part(cubes=[cross]))])}
    geo, _bones = bake_rigged_model(jar_models.to_imported_model(arrow), "t")
    vs = [v * 32 for f in geo.faces for _u, v in f.uvs]
    assert abs((max(vs) - min(vs)) - 5.0) < 1e-6, (min(vs), max(vs))

    mob = {"layer": "main", "owner": jar_models._MODEL_PKG + "monster/zombie/ZombieVillagerModel",
           "texture_size": [64, 64], "root": _part(children=[("body", box)])}
    layers = {"zombie_villager#main": dict(mob, model="zombie_villager"),
              "zombie_villager_baby#main": dict(mob, model="zombie_villager_baby")}
    assert jar_models.adult_of("zombie_villager_baby", layers) == "zombie_villager"
    assert jar_models.adult_of("zombie_villager", layers) is None
    assert jar_models.adult_of("elytra_baby", layers) is None
    print("[ok] test_root_pose_and_tex_scale")


def test_real_jar_camel():
    """Extract from an installed 26.1+ client jar when there is one (skipped otherwise)."""
    from core.vanilla import find_minecraft_jars, version_key
    found = find_minecraft_jars()
    jars = [found[v] for v in sorted(found, key=version_key) if jar_models.supports_jar(found[v])]
    if not jars:
        print("[skip] test_real_jar_camel: no Minecraft 26.1+ jar installed")
        return
    layers = jar_models.extract_layers(jars[-1])
    mobs = set(jar_models.mob_ids(layers))
    assert {"camel", "pig", "wolf", "zombie", "creeper"} <= mobs
    assert not {"horse_armor", "llama_spit", "shulker_box"} & mobs
    _geo, bones = bake_rigged_model(jar_models.to_imported_model(layers["camel#main"]), "t")
    parent = {b.name: b.parent for b in bones}
    assert parent["left_ear"] == "head" and parent["head"] == "body"
    print(f"[ok] test_real_jar_camel ({len(mobs)} mobs from {os.path.basename(jars[-1])})")


def main():
    test_interpreter_runs_bytecode()
    test_layer_to_rig()
    test_flat_boxes_have_no_degenerate_faces()
    test_numbered_parts_chain()
    test_root_pose_and_tex_scale()
    test_real_jar_camel()
    print("\nJar model tests passed.")


if __name__ == "__main__":
    main()
