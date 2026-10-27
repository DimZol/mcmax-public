"""Tests for reading entity models out of mod jars (no Blender, no game files needed):
mod metadata, the Tabula `.tbl` reader, the emulated box classes of a model library, the
resolution of obfuscated member names, and the model/layer naming."""

import io
import json
import math
import os
import sys
import tempfile
import zipfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import mod_models as M  # noqa: E402
from core.jvm_class import MemberRef  # noqa: E402
from core.jvm_interp import JObject, NOT_HANDLED  # noqa: E402

BOX = "com/github/alexthe666/citadel/client/model/AdvancedModelBox"
MODEL = "com/example/mod/client/model/ModelTestCritter"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _jar(entries: dict) -> str:
    """Write a jar with the given entries to a temp file and return its path."""
    fd, path = tempfile.mkstemp(suffix=".jar")
    os.close(fd)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def _tbl(model: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("model.json", json.dumps(model))
    return buf.getvalue()


class _FakeInterp:
    """Enough of an Interpreter for the shim: a class loader that finds nothing."""

    def __init__(self, classes=None):
        self.classes = classes or {}

    def load(self, cls):
        return self.classes.get(cls)


class _FakeMethod:
    def __init__(self, name, desc, static=False):
        self.name, self.desc, self.is_static = name, desc, static


class _FakeField:
    def __init__(self, desc, flags=0):
        self.desc = desc
        self.flags = flags


class _FakeClass:
    def __init__(self, methods=(), fields=None, super_name=None):
        self.methods = list(methods)
        self.fields = fields or {}
        self.super_name = super_name


# ---------------------------------------------------------------------------
# mod metadata
# ---------------------------------------------------------------------------

def test_mod_info():
    forge = _jar({
        "META-INF/mods.toml": b'modLoader = "javafml"\n'
                              b'[[mods]]\nmodId = "critters"\ndisplayName = "Critters"\n'
                              b'[[dependencies.critters]]\nmodId = "minecraft"\n'
                              b'versionRange = "[1.20.1,1.21)"\n',
        "assets/critters/textures/entity/critter.png": b"",
    })
    neo = _jar({
        "META-INF/neoforge.mods.toml": b'[[mods]]\nmodId="critters"\n'
                                       b'displayName="Critters"\n'
                                       b'[[dependencies.critters]]\nmodId="neoforge"\n'
                                       b'versionRange="[21.1.230,)"\n'
                                       # a bundled mod must not become the jar's own id
                                       b'[[mods]]\nmodId="bundled"\n',
        "assets/critters/lang/en_us.json": b"{}",
    })
    fabric = _jar({"fabric.mod.json": json.dumps(
        {"id": "critters", "name": "Critters", "depends": {"minecraft": "1.20.1"}}
    ).encode()})
    plain = _jar({"pack.mcmeta": b"{}"})
    try:
        f, n, fab = M.mod_info(forge), M.mod_info(neo), M.mod_info(fabric)
        assert (f.loader, f.mod_id, f.name, f.mc_version) == \
               ("forge", "critters", "Critters", "1.20.1")
        assert f.namespaces == ("critters",)
        assert (n.loader, n.mod_id, n.mc_version) == ("neoforge", "critters", "1.21.1")
        assert (fab.loader, fab.mod_id, fab.mc_version) == ("fabric", "critters", "1.20.1")
        assert M.mod_info(plain) is None
        assert M.mod_info(os.path.join(os.path.dirname(plain), "nope.jar")) is None
    finally:
        for p in (forge, neo, fabric, plain):
            os.unlink(p)
    print("[ok] test_mod_info")


def test_names():
    assert M.model_key("com/x/ModelGrizzlyBear") == "grizzly_bear"
    assert M.model_key("com/x/FoxhoundModel") == "foxhound"
    assert M.model_key("com/x/AshenRenderer") == "ashen"
    assert M.model_key("com/x/Outer$WingModel") == "outer_wing"
    assert M.layer_name("createBodyLayer") == "main"
    assert M.layer_name("getTexturedModelData") == "main"
    assert M.layer_name("createEyesLayer") == "eyes"
    assert M.layer_name("createInnerArmorLayer") == "inner_armor"
    assert M.layer_name("lambda$register$3") == "main"
    assert M.is_mapped_name("m_171599_") and M.is_mapped_name("method_32117")
    assert not M.is_mapped_name("addOrReplaceChild")
    print("[ok] test_names")


# ---------------------------------------------------------------------------
# Tabula
# ---------------------------------------------------------------------------

def test_parse_tabula():
    data = {
        "textureWidth": 128, "textureHeight": 64,
        "cubes": [{
            "name": "Body", "position": [0.0, 12.0, -3.0], "offset": [-3.0, -2.0, 0.0],
            "dimensions": [6, 4, 8], "rotation": [90.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0],
            "txOffset": [10, 20], "txMirror": True, "mcScale": 0.25,
            "children": [{
                "name": "Tail", "position": [0.0, 0.0, 8.0], "offset": [-1.0, -1.0, 0.0],
                "dimensions": [2, 2, 6], "rotation": [0.0, 0.0, 0.0],
                "txOffset": [0, 40], "children": [],
            }],
        }],
        "cubeGroups": [{"cubes": [{
            "name": "Fin", "position": [2.0, 10.0, 0.0], "offset": [0.0, 0.0, 0.0],
            "dimensions": [1, 3, 3], "txOffset": [50, 50], "children": [],
        }]}],
    }
    layer = M.parse_tabula(_tbl(data))
    assert layer["texture_size"] == [128, 64]
    children = layer["root"]["children"]
    assert [name for name, _part in children] == ["Body", "Fin"]
    body = dict(children)["Body"]
    assert body["pose"][:3] == [0.0, 12.0, -3.0]
    assert abs(body["pose"][3] - math.radians(90.0)) < 1e-6
    cube = body["cubes"][0]
    assert cube["origin"] == [-3.0, -2.0, 0.0] and cube["size"] == [6.0, 4.0, 8.0]
    assert cube["uv"] == [10.0, 20.0] and cube["mirror"] is True
    assert cube["grow"] == [0.25, 0.25, 0.25]
    assert [n for n, _p in body["children"]] == ["Tail"]
    assert M.parse_tabula(b"not a zip") is None
    assert M.parse_tabula(_tbl({"cubes": []})) is None
    print("[ok] test_parse_tabula")


def test_tabula_in_a_jar():
    """A jar with only Tabula models needs no client jar: the pose name comes from the folder."""
    jar = _jar({
        "META-INF/mods.toml": b'[[mods]]\nmodId = "dragons"\n',
        "assets/dragons/models/tabula/wyvern/wyvern_idle.tbl": _tbl({
            "textureWidth": 64, "textureHeight": 32,
            "cubes": [{"name": "Body", "position": [0, 8, 0], "offset": [-2, -2, -2],
                       "dimensions": [4, 4, 4], "txOffset": [0, 0], "children": []}],
        }),
    })
    try:
        layers, failures = M.extract_layers(jar, client_jar=None)
    finally:
        os.unlink(jar)
    assert failures == []
    assert list(layers) == ["wyvern_idle#main"]
    layer = layers["wyvern_idle#main"]
    assert (layer["source"], layer["mob"], layer["pose"]) == ("tabula", "wyvern", "idle")
    assert layer["root"]["children"][0][0] == "Body"
    print("[ok] test_tabula_in_a_jar")


# ---------------------------------------------------------------------------
# emulated box classes
# ---------------------------------------------------------------------------

def _box(shim, it, name=None, tex=None):
    box = JObject(BOX)
    if name is not None:
        shim(it, MemberRef(BOX, "<init>", f"(L{MODEL};Ljava/lang/String;)V"), box,
             [JObject(MODEL), name])
    else:
        u, v = tex or (0, 0)
        shim(it, MemberRef(BOX, "<init>", f"(L{MODEL};II)V"), box, [JObject(MODEL), u, v])
    return box


def test_model_shim():
    shim, it = M.ModelShim(), _FakeInterp()
    body = _box(shim, it, name="body")
    leg = _box(shim, it, tex=(16, 8))
    # texOffs + a box with an inflate, then a mirrored box without one
    shim(it, MemberRef(BOX, "setTextureOffset", "(II)L" + BOX + ";"), body, [4, 2])
    shim(it, MemberRef(BOX, "addBox", "(FFFFFFF)V"), body,
         [-3.0, -2.0, -4.0, 6.0, 5.0, 8.0, 0.5])
    shim(it, MemberRef(BOX, "addBox", "(FFFFFFZ)V"), leg,
         [-1.0, 0.0, -1.0, 2.0, 6.0, 2.0, 1])
    shim(it, MemberRef(BOX, "setRotationPoint", "(FFF)V"), body, [0.0, 12.0, 0.0])
    shim(it, MemberRef(BOX, "setPos", "(FFF)V"), leg, [2.0, 18.0, 1.0])
    shim(it, MemberRef(BOX, "setRotateAngle", "(FFF)V"), leg, [0.5, 0.0, 0.0])
    shim(it, MemberRef(BOX, "addChild", f"(L{BOX};)V"), body, [leg])
    # calls that only matter at draw time are silently accepted
    assert shim(it, MemberRef(BOX, "showModel", "(Z)V"), body, [0]) is None
    assert shim(it, MemberRef(MODEL, "updateDefaultPose", "()V"), JObject(MODEL), []) is None
    # a call on a class the jar does have is none of the shim's business
    known = _FakeInterp({"net/minecraft/client/model/geom/ModelPart": _FakeClass()})
    assert shim(known, MemberRef("net/minecraft/client/Minecraft", "getInstance", "()F"),
                JObject("net/minecraft/client/Minecraft"), []) is NOT_HANDLED

    assert shim.roots() == [body]
    tree = shim.part_tree({id(body): "body", id(leg): "left_leg"})
    assert len(tree) == 1
    name, part = tree[0]
    assert name == "body"
    assert part["pose"][:3] == [0.0, 12.0, 0.0]
    cube = part["cubes"][0]
    assert cube["origin"] == [-3.0, -2.0, -4.0] and cube["size"] == [6.0, 5.0, 8.0]
    assert cube["uv"] == [4.0, 2.0] and cube["grow"] == [0.5, 0.5, 0.5]
    assert cube["mirror"] is False
    child_name, child = part["children"][0]
    assert child_name == "left_leg"
    assert child["pose"][:6] == [2.0, 18.0, 1.0, 0.5, 0.0, 0.0]
    assert child["cubes"][0]["uv"] == [16.0, 8.0]      # from the constructor's texture offset
    assert child["cubes"][0]["mirror"] is True         # the trailing boolean, not an inflate
    print("[ok] test_model_shim")


def test_model_shim_model_helpers_and_box_subclasses():
    """Alex's Caves geometry: the rotations go through a `setRotateAngle(box, x, y, z)` the
    model inherits from the missing library, and half of its parts are a box class of the
    mod's own (`HideableModelBoxWithChildren extends AdvancedModelBox`)."""
    sub = "com/x/client/model/misc/HideableModelBoxWithChildren"
    it = _FakeInterp({MODEL: _FakeClass(), sub: _FakeClass(super_name=BOX)})
    shim = M.ModelShim()
    model = JObject(MODEL)
    torso = JObject(sub)
    shim(it, MemberRef(BOX, "<init>", f"(L{MODEL};)V"), torso, [model])   # the super call
    spike = _box(shim, it, tex=(8, 4))
    # a subclass box takes the same calls as the library's own, under its own class name
    shim(it, MemberRef(sub, "setRotationPoint", "(FFF)V"), torso, [0.0, -51.0, 0.0])
    shim(it, MemberRef(sub, "addBox", "(FFFFFFFZ)V"), torso,
         [-26.0, -31.0, -28.0, 52.0, 62.0, 56.0, 0.0, 0])
    shim(it, MemberRef(sub, "addChild", f"(L{BOX};)V"), torso, [spike])
    # and the rotation the model sets on a box, not on itself
    shim(it, MemberRef(MODEL, "setRotateAngle", f"(L{BOX};FFF)V"), model,
         [spike, 0.3927, -0.7854, 0.0])
    # a helper that is not a geometry setter stays the interpreter's business
    assert shim(it, MemberRef(MODEL, "animate", f"(L{BOX};)F"), model, [spike]) is NOT_HANDLED

    assert shim.roots() == [torso]
    _name, part = shim.part_tree({id(torso): "torso", id(spike): "spike"})[0]
    assert part["pose"][:3] == [0.0, -51.0, 0.0]
    assert part["cubes"][0]["size"] == [52.0, 62.0, 56.0]
    child_name, child = part["children"][0]
    assert child_name == "spike"
    assert child["pose"][3:6] == [0.3927, -0.7854, 0.0]
    print("[ok] test_model_shim_model_helpers_and_box_subclasses")


def test_model_shim_names_unnamed_parts():
    shim, it = M.ModelShim(), _FakeInterp()
    first, second = _box(shim, it, tex=(0, 0)), _box(shim, it, tex=(0, 0))
    shim(it, MemberRef(BOX, "addBox", "(FFFFFF)V"), first, [0, 0, 0, 1, 1, 1])
    shim(it, MemberRef(BOX, "addBox", "(FFFFFF)V"), second, [0, 0, 0, 1, 1, 1])
    names = [name for name, _p in shim.part_tree({id(first): "wing", id(second): "wing"})]
    assert names == ["wing", "wing2"]                  # a field name reused stays unique
    assert [n for n, _p in shim.part_tree({})] == ["part0", "part1"]
    print("[ok] test_model_shim_names_unnamed_parts")


def test_ctor_variants_over_an_enum():
    """A model whose constructor takes an enum builds one geometry per constant (Alex's Mobs
    draws its anaconda as a chain of parts, and the constructor switches on which part it is).
    Anything else is built once, and an enum with too many constants is not a part index."""
    from core.jvm_class import ACC_ENUM
    index = _FakeClass(super_name="java/lang/Enum", fields={
        "HEAD": _FakeField("LPartIndex;", ACC_ENUM),
        "BODY": _FakeField("LPartIndex;", ACC_ENUM),
        "TAIL": _FakeField("LPartIndex;", ACC_ENUM),
        "$VALUES": _FakeField("[LPartIndex;"),          # synthetic, not a constant
    })
    huge = _FakeClass(super_name="java/lang/Enum", fields={
        f"C{i}": _FakeField("LBig;", ACC_ENUM) for i in range(M._MAX_ENUM_VARIANTS + 1)})
    it = _FakeInterp({"PartIndex": index, "Big": huge})

    model = _FakeClass(methods=[_FakeMethod("<init>", "(LPartIndex;)V")])
    model.methods[0].code = b"\x00"
    variants = M._ctor_variants(it, model)
    assert [s for s, _a in variants] == ["_head", "_body", "_tail"]
    assert [a[0].name for _s, a in variants] == ["HEAD", "BODY", "TAIL"]

    # a float argument is the inflate of the base model, not a variant
    plain = _FakeClass(methods=[_FakeMethod("<init>", "(F)V")])
    plain.methods[0].code = b"\x00"
    assert M._ctor_variants(it, plain) == [("", [0.0])]
    big = _FakeClass(methods=[_FakeMethod("<init>", "(LBig;)V")])
    big.methods[0].code = b"\x00"
    assert M._ctor_variants(it, big) == [("", [None])]
    print("[ok] test_ctor_variants_over_an_enum")


def test_interpreter_enum_support():
    """What a `switch` over an enum needs from the interpreter: an ordinal for a constant it
    never built, one for a constant it did, and a copy of the private array `values()` hands
    out (the switch map javac emits is built from all three)."""
    from core import jvm_interp as JI
    from core.jvm_class import ACC_ENUM
    index = _FakeClass(super_name="java/lang/Enum", fields={
        "HEAD": _FakeField("LPartIndex;", ACC_ENUM),
        "TAIL": _FakeField("LPartIndex;", ACC_ENUM),
        "$VALUES": _FakeField("[LPartIndex;"),
    })
    it = _FakeInterp({"PartIndex": index})
    assert JI._enum_ordinal(it, JI.EnumRef("PartIndex", "HEAD")) == 0
    assert JI._enum_ordinal(it, JI.EnumRef("PartIndex", "TAIL")) == 1
    assert JI._enum_ordinal(it, JI.EnumRef("Missing", "TAIL")) == 0
    # every enum constructor ends in `super(name, ordinal)`
    obj = JObject("PartIndex")
    JI._native_init(it, MemberRef("java/lang/Enum", "<init>", "(Ljava/lang/String;I)V"),
                    obj, ["TAIL", 1])
    assert JI._v_jobject(it, obj, "ordinal", []) == 1
    assert JI._v_jobject(it, obj, "name", []) == "TAIL"
    array = JI.JArray("LPartIndex;", [7, 8])
    copy = JI._v_list(it, array, "clone", [])
    assert copy == [7, 8] and copy is not array and copy.elem == "LPartIndex;"
    print("[ok] test_interpreter_enum_support")


# ---------------------------------------------------------------------------
# obfuscated names
# ---------------------------------------------------------------------------

def test_member_aliases():
    part_pose = _FakeClass(methods=[
        _FakeMethod("offset", "(FFF)Lnet/minecraft/client/model/geom/PartPose;", True),
        _FakeMethod("rotation", "(FFF)Lnet/minecraft/client/model/geom/PartPose;", True),
        _FakeMethod("offsetAndRotation", "(FFFFFF)Lnet/minecraft/client/model/geom/PartPose;",
                    True),
    ], fields={"ZERO": _FakeField("Lnet/minecraft/client/model/geom/PartPose;")})
    cubes = _FakeClass(methods=[
        _FakeMethod("create", "()LCubeListBuilder;", True),
        _FakeMethod("mirror", "()LCubeListBuilder;", False),
        _FakeMethod("texOffs", "(II)LCubeListBuilder;", False),
    ])
    aliases = M.MemberAliases(_FakeInterp({"PartPose": part_pose, "CubeListBuilder": cubes}))

    # a plain Mojang name is never aliased
    assert aliases("PartPose", "offset", "(FFF)L;", True) is None
    # unique by descriptor
    assert aliases("PartPose", "m_171423_",
                   "(FFFFFF)Lnet/minecraft/client/model/geom/PartPose;", True) \
        == "offsetAndRotation"
    assert aliases("CubeListBuilder", "m_171514_", "(II)LCubeListBuilder;", False) == "texOffs"
    # static and instance members that share a descriptor are told apart by the call site
    assert aliases("CubeListBuilder", "method_32117", "()LCubeListBuilder;", True) == "create"
    assert aliases("CubeListBuilder", "method_32118", "()LCubeListBuilder;", False) == "mirror"
    # two static members share this one, so the table decides
    assert aliases("PartPose", "m_171419_",
                   "(FFF)Lnet/minecraft/client/model/geom/PartPose;", True) == "offset"
    # a field by its descriptor
    assert aliases("PartPose", "f_171404_",
                   "Lnet/minecraft/client/model/geom/PartPose;") == "ZERO"
    # nothing matches
    assert aliases("PartPose", "m_999999_", "(J)V", False) is None
    print("[ok] test_member_aliases")


def main():
    test_mod_info()
    test_names()
    test_parse_tabula()
    test_tabula_in_a_jar()
    test_model_shim()
    test_model_shim_model_helpers_and_box_subclasses()
    test_model_shim_names_unnamed_parts()
    test_ctor_variants_over_an_enum()
    test_interpreter_enum_support()
    test_member_aliases()
    print("all mod model tests passed")


if __name__ == "__main__":
    main()
