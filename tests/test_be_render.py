"""Tests for block-entity parts placed by the mod's own renderer (core.be_render), without
Blender: moving baked parts by a renderer matrix, the fake Minecraft runtime renderers run on
(Direction, block states and their properties, enums, Mth), the binding index, and — when
Create and the launcher's JOML are installed — Create's mechanical arm assembled for real."""

import glob
import math
import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import be_render as B  # noqa: E402
from core import jvm_interp as J  # noqa: E402
from core.jvm_class import MemberRef  # noqa: E402
from core.mc_model import BakedFace, BakedGeometry  # noqa: E402


def _recorder():
    return B._Recorder(B.ClassPath([]), {"fields": {}, "classes": {}})


def _static(it, owner, name, desc, *args):
    return it._fake_static(MemberRef(owner, name, desc), list(args))


def _call(it, recv, owner, name, desc, *args):
    return it._fake_call(MemberRef(owner, name, desc), recv, list(args))


def test_place_moves_parts():
    """A renderer matrix (block units) moves vertices and turns normals; a part that has
    moved no longer culls; a mirroring matrix keeps the faces facing out."""
    face = BakedFace(verts=[(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
                     uvs=[(0, 0), (1, 0), (1, 1), (0, 1)], normal=(0, 0, -1), texture="t",
                     cullface="north")
    geo = BakedGeometry([face])
    c, s = math.cos(math.radians(90)), math.sin(math.radians(90))
    # turn 90 degrees about Y, then move up by half a block
    m = [[c, 0, s, 0], [0, 1, 0, 0.5], [-s, 0, c, 0], [0, 0, 0, 1]]
    B.place(geo, m)
    f = geo.faces[0]
    assert [tuple(round(x, 6) for x in v) for v in f.verts] == \
        [(0, 0.5, 0), (0, 0.5, -1), (0, 1.5, -1), (0, 1.5, 0)]
    assert tuple(round(x, 6) for x in f.normal) == (-1, 0, 0) and f.cullface is None
    # at another scale (1 pixel = 1 cm) the matrix still moves by blocks
    g2 = BakedGeometry([BakedFace(verts=[(0.16, 0, 0)] * 4, uvs=[(0, 0)] * 4,
                                  normal=(0, 1, 0), texture=None)])
    B.place(g2, [[1, 0, 0, 1], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], scale=0.01)
    assert round(g2.faces[0].verts[0][0], 6) == 0.32
    mirror = BakedGeometry([BakedFace(verts=[(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
                                      uvs=[(0, 0), (1, 0), (1, 1), (0, 1)], normal=(0, 0, 1),
                                      texture=None)])
    B.place(mirror, [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]])
    first = mirror.faces[0].verts[0]
    assert (abs(first[0]), first[1]) == (0, 1)      # winding reversed: the last corner first
    assert mirror.faces[0].uvs[0] == (0, 1)         # with its UV
    print("[ok] test_place_moves_parts")


def test_fake_direction():
    it = _recorder()
    up = _static(it, B._DIR, "get", "(LAD;LAxis;)LDir;", J.EnumRef(B._AXIS_DIR, "POSITIVE"),
                 J.EnumRef(B._AXIS, "Y"))
    assert up == J.EnumRef(B._DIR, "UP")
    north = J.EnumRef(B._DIR, "NORTH")
    assert _call(it, north, B._DIR, "getOpposite", "()LDir;") == J.EnumRef(B._DIR, "SOUTH")
    assert _call(it, north, B._DIR, "getAxis", "()LAxis;") == J.EnumRef(B._AXIS, "Z")
    assert _call(it, north, B._DIR, "getStepZ", "()I") == -1
    assert _call(it, north, B._DIR, "toYRot", "()F") == 180.0
    assert _call(it, north, B._DIR, "ordinal", "()I") == 2       # DOWN, UP, NORTH, ...
    assert _call(it, J.EnumRef(B._AXIS, "X"), B._AXIS, "choose", "(III)I", 7, 8, 9) == 7
    values = _static(it, B._DIR, "values", f"()[L{B._DIR};")
    assert [v.name for v in values] == ["DOWN", "UP", "NORTH", "SOUTH", "WEST", "EAST"]
    print("[ok] test_fake_direction")


def test_fake_block_state():
    """Properties come from the state the block is baked in: booleans, numbers, Direction,
    and a vanilla enum guessed from the property's name (face=floor is an AttachFace)."""
    it = _recorder()
    st = it.state("mod:lever", {"powered": "true", "power": "7", "facing": "east",
                                "face": "floor"})
    get = "(LProp;)Ljava/lang/Comparable;"
    assert _call(it, st, B._STATE, "getValue", get, it.property("powered")) == 1
    assert _call(it, st, B._STATE, "getValue", get, it.property("power")) == 7
    assert _call(it, st, B._STATE, "getValue", get, it.property("facing")) == \
        J.EnumRef(B._DIR, "EAST")
    face = _call(it, st, B._STATE, "getValue", get, it.property("face"))
    assert face == J.EnumRef(B._PROPS + "AttachFace", "FLOOR")
    # a property the state does not name: a neutral value of its kind
    assert _call(it, st, B._STATE, "getValue", get, it.property("axis")) == \
        J.EnumRef(B._AXIS, "Y")
    turned = _call(it, st, B._STATE, "setValue", "(LProp;Ljava/lang/Comparable;)LState;",
                   it.property("facing"), J.EnumRef(B._DIR, "WEST"))
    assert turned.fields["props"]["facing"] == "west" and st.fields["props"]["facing"] == "east"
    # a property read through a vanilla block class (BellBlock.FACING) is still a property
    p = it._fake_static_field(MemberRef("net/minecraft/world/level/block/BellBlock", "FACING",
                                        f"L{B._PROPS}EnumProperty;"))
    assert p.fields["name"] == "facing"
    print("[ok] test_fake_block_state")


def test_fake_enums_switch_tables():
    """A switch over a Minecraft enum is compiled into a table sized by values() and indexed
    by ordinal(): both must agree, also for an enum the runtime does not know."""
    it = _recorder()
    owner = "net/minecraft/world/level/block/state/properties/SomeShape"
    table = _static(it, owner, "values", f"()[L{owner};")
    a = _call(it, J.EnumRef(owner, "WIDE"), owner, "ordinal", "()I")
    b = _call(it, J.EnumRef(owner, "NARROW"), owner, "ordinal", "()I")
    assert a != b and a < len(table) and b < len(table)
    assert _call(it, J.EnumRef(owner, "WIDE"), owner, "ordinal", "()I") == a
    dye = "net/minecraft/world/item/DyeColor"
    colors = _static(it, dye, "values", f"()[L{dye};")
    assert len(colors) == 16 and colors[0].name == "WHITE"
    print("[ok] test_fake_enums_switch_tables")


def test_mth():
    assert B._mth("lerp", "(FFF)F", [0.5, 2.0, 4.0]) == 3.0
    assert B._mth("clampedLerp", "(DDD)D", [2.0, 4.0, 1.5]) == 4.0
    assert B._mth("wrapDegrees", "(F)F", [270.0]) == -90.0
    assert B._mth("clamp", "(III)I", [12, 0, 10]) == 10
    assert B._mth("floor", "(D)I", [-0.5]) == -1
    print("[ok] test_mth")


def test_index_binding():
    """A block whose registration names its block entity and renderer is bound; one without
    a renderer is not; a block registered in a loop (`white_toolbox`, from `<color> +
    "_toolbox"`) takes the block entity whose id ends its name."""
    idx = B._Index({
        "blocks": {"arm": ["m/ArmBlock", "m/ArmBE", "m/ArmRenderer", ""],
                   "casing": ["m/Casing", "", "", ""],
                   "wheel": ["m/Wheel", "m/WheelBE", "m/WheelRenderer",
                             "m/WheelRenderer.large(LCtx;)Lm/WheelRenderer;"]},
        "entities": {"toolbox": ["m/ToolboxBE", "m/ToolboxRenderer", ""]}})
    assert idx.binding("arm") == B.Binding("m/ArmBlock", "m/ArmBE", "m/ArmRenderer", "")
    assert idx.binding("casing") is None
    assert idx.binding("wheel").factory.startswith("m/WheelRenderer.large")
    assert idx.binding("white_toolbox") == B.Binding("", "m/ToolboxBE", "m/ToolboxRenderer", "")
    assert idx.binding("stone") is None
    print("[ok] test_index_binding")


def _class(name, super_name, cp=(), fields=(), methods=()):
    from core.jvm_class import ClassFile, Field
    return ClassFile(name=name, super_name=super_name, interfaces=[], cp=[None, *cp],
                     fields={f: Field(f, "Ljava/lang/Object;", 8) for f in fields},
                     methods=list(methods), bootstrap_methods=[])


def test_self_named_blocks_and_inherited_fields():
    """Zeta's blocks name themselves (`super("tiny_potato", module, ...)`): the name passed
    to the superclass constructor is the registry name. A module reads its static field
    through a subclass (`TinyPotatoModule$Client.blockEntityType`): the declaring class owns
    it."""
    from core.jvm_class import Method
    it = _recorder()
    cp = [(1, "tiny_potato"), (8, 1), (1, "zeta/ZetaBlock"), (7, 3), (1, "<init>"),
          (1, "(Ljava/lang/String;Lzeta/Module;)V"), (12, (5, 6)), (10, (4, 7))]
    code = bytes([0x2a, 0x12, 2, 0x2b, 0xb7, 0, 8, 0xb1])     # aload_0 ldc aload_1 invokespecial
    it._classes["quark/TinyPotatoBlock"] = _class(
        "quark/TinyPotatoBlock", "zeta/ZetaBlock", cp,
        methods=[Method("<init>", "(Lzeta/Module;)V", 0, code)])
    it._classes["zeta/ZetaBlock"] = None
    assert B._own_name(it, "quark/TinyPotatoBlock") == "tiny_potato"
    it._classes["quark/Plain"] = _class("quark/Plain", "zeta/ZetaBlock", cp[:1] + [(1, "x")],
                                        methods=[Method("<init>", "()V", 0, bytes([0xb1]))])
    assert B._own_name(it, "quark/Plain") is None
    it._classes["quark/Module"] = _class("quark/Module", "java/lang/Object",
                                         fields=["blockEntityType"])
    it._classes["quark/Module$Client"] = _class("quark/Module$Client", "quark/Module")
    owner = B._field_owner(it, {})
    assert owner("quark/Module$Client", "blockEntityType") == "quark/Module"
    assert owner("quark/Module$Client", "missing") == "quark/Module$Client"
    print("[ok] test_self_named_blocks_and_inherited_fields")


def test_vanilla_draws_and_models():
    """renderSingleBlock / renderModel record the state or model they are given; a model
    location the packs lack is the missing model; a mod's accessor to the baked-model map
    finds models by location; a registry field of a library's own type holds its block."""
    it = _recorder()
    st = it.state("mod:head", {"facing": "east"})
    it._vanilla_draw([st, None, 0xF000F0])
    assert it.parts[-1].kind == "block" and it.parts[-1].ref == "mod:head[facing=east]"
    it._vanilla_draw([it.state("minecraft:air", {})])
    assert len(it.parts) == 1                                   # air draws nothing
    it.has_model = lambda rl: rl == "mod:tater/default"
    mrl = B._obj(B._MRL[0], id="mod:tater/default", variant="standalone")
    it._vanilla_draw([B._obj(B._POSE), it._model_of_location(mrl)])
    assert it.parts[-1].kind == "model" and it.parts[-1].ref == "mod:tater/default"
    missing = B._obj(B._MRL[0], id="mod:tater/nope", variant="standalone")
    assert it._model_of_location(missing).fields["model"] is None
    variant = B._obj(B._MRL[0], id="mod:lamp", variant="lit=true")
    assert it._model_of_location(variant).fields["state"].fields["props"] == {"lit": "true"}
    mm = B._obj(B._OPAQUE, type=B._MODEL_MANAGER)
    reg = it._fake_call(MemberRef("mod/AccessorModelManager", "getBakedRegistry",
                                  "()Ljava/util/Map;"), mm, [])
    assert reg.get(mrl).fields["model"] == "mod:tater/default"
    assert reg.get(missing, "dflt") == "dflt" and missing not in reg and mrl in reg
    it.field_ids["mod/Reg.HEAD"] = "mod:head"
    e = it._getstatic(MemberRef("mod/Reg", "HEAD", "Ljava/util/function/Supplier;"))
    assert e.cls == B._ENTRY and e.fields["id"] == "mod:head"
    b = it._getstatic(MemberRef("mod/Reg", "HEAD", "Lnet/minecraft/world/level/block/Block;"))
    assert b.fields["$id"] == "mod:head"
    print("[ok] test_vanilla_draws_and_models")


def test_block_named_apart():
    """Botania builds `manaPool` in its static initializer and names it in a method of the same
    class (`r.accept(manaPool, prefix("mana_pool"))`), a class the index reads only for its
    static initializer: the method is read too, the block takes its name, and the block entity
    registered over the field binds to it."""
    from core.jvm_class import Method
    it = _recorder()
    ber = "net/minecraft/client/renderer/blockentity/BlockEntityRenderer"
    ret = bytes([0xb1])
    it._classes["mod/Blocks"] = _class("mod/Blocks", "java/lang/Object", methods=[
        Method("<clinit>", "()V", 8, ret), Method("register", "(Ljava/util/function/BiConsumer;)V",
                                                  8, ret)])
    it._classes["mod/BEs"] = _class("mod/BEs", "java/lang/Object",
                                    methods=[Method("<clinit>", "()V", 8, ret)])
    it._classes["mod/PoolBlock"] = _class("mod/PoolBlock", "net/minecraft/world/level/block/Block")
    it._classes["mod/PoolBE"] = _class("mod/PoolBE",
                                       "net/minecraft/world/level/block/entity/BlockEntity")
    rend = _class("mod/PoolRenderer", "java/lang/Object", methods=[
        Method("render", "(Lmod/PoolBE;FLPose;LBuf;II)V", 1, ret)])
    rend.interfaces = [ber]
    it._classes["mod/PoolRenderer"] = rend
    segs = {("mod/Blocks", "<clinit>"): [B._Seg(ctors=["mod/PoolBlock"], put="mod/Blocks.pool")],
            ("mod/Blocks", "register"): [B._Seg(strings=["mana_pool"], reads=["mod/Blocks.pool"])],
            ("mod/BEs", "<clinit>"): [B._Seg(strings=["mana_pool"], ctors=["mod/PoolBE"],
                                             reads=["mod/Blocks.pool"], put="mod/BEs.POOL")]}
    real = B._segments
    B._segments = lambda cf, m, owner=None: list(segs.get((cf.name, m.name), []))
    try:
        idx = B.build_index(it, [("mod/Blocks", b"<clinit> LambdaMetafactory"),
                                 ("mod/BEs", b"<clinit> LambdaMetafactory"),
                                 ("mod/PoolRenderer", b"Renderer")], "mod")
    finally:
        B._segments = real
    assert idx.fields["mod/Blocks.pool"] == "mod:mana_pool"
    assert idx.binding("mana_pool") == B.Binding("mod/PoolBlock", "mod/PoolBE",
                                                 "mod/PoolRenderer", "")
    print("[ok] test_block_named_apart")


def test_model_field_filled_by_bake_handler():
    """A model a mod stores in a field when the game bakes its models (Botania's spreader
    core): the field is empty until the class's handler that is handed the baked models runs;
    reading it runs that handler with the registry, and the field names the model."""
    from core.jvm_class import Method
    it = _recorder()
    it.has_model = lambda rl: rl == "mod:block/core"
    cp = [(1, "mod/Models"), (7, 1), (1, "core"), (1, B._BAKED_MODEL), (12, (3, 4)),
          (9, (2, 5)), (1, "java/util/Map"), (7, 7), (1, "get"),
          (1, "(Ljava/lang/Object;)Ljava/lang/Object;"), (12, (9, 10)), (11, (8, 11)),
          (1, "mod:block/core"), (8, 13)]
    # aload_0; ldc "mod:block/core"; invokeinterface Map.get; putstatic core; return
    code = bytes([0x2a, 0x12, 14, 0xb9, 0, 12, 2, 0, 0xb3, 0, 6, 0xb1])
    cls = _class("mod/Models", "java/lang/Object", cp, fields=["core"],
                 methods=[Method("onBake", "(Ljava/util/Map;)V", 8, code, max_locals=1)])
    it._classes["mod/Models"] = cls
    it.begin("mod:spreader", "")
    m = it._getstatic(MemberRef("mod/Models", "core", B._BAKED_MODEL))
    assert isinstance(m, J.JObject) and m.cls == B._BAKED and m.fields["model"] == "mod:block/core"
    # the draw that takes it names that model, not the block it lights
    st = it.state("mod:spreader", {})
    it._vanilla_draw([B._obj(B._POSE), None, st, m, 1.0, 1.0, 1.0, 0, 0],
                     "(LPose;LVC;" f"L{B._STATE};{B._BAKED_MODEL}FFFII)V")
    assert it.parts[-1].kind == "model" and it.parts[-1].ref == "mod:block/core"
    # a model it cannot name leaves the drawing incomplete instead of drawing the block
    it._vanilla_draw([B._obj(B._POSE), None, st, B._obj(B._OPAQUE), 1.0, 1.0, 1.0, 0, 0],
                     "(LPose;LVC;" f"L{B._STATE};{B._BAKED_MODEL}FFFII)V")
    assert len(it.parts) == 1 and it.errors
    print("[ok] test_model_field_filled_by_bake_handler")


def test_joint_from_a_motion():
    """The screw axis of a part's matrix change: a turn of 30 degrees about X through the
    point (0, 1, 0) gives that axis, a pivot on it next to the part, and the angle; a pure
    shift is a slide."""
    a = math.radians(30)
    c, s = math.cos(a), math.sin(a)
    rot = [[1, 0, 0, 0], [0, c, -s, 0], [0, s, c, 0], [0, 0, 0, 1]]
    to = [[1, 0, 0, 0], [0, 1, 0, 1], [0, 0, 1, 0], [0, 0, 0, 1]]
    back = [[1, 0, 0, 0], [0, 1, 0, -1], [0, 0, 1, 0], [0, 0, 0, 1]]
    delta = B._mul(B._mul(to, rot), back)
    kind, axis, pivot, degrees = B._motion(delta, (0.5, 3.0, 0.0))
    assert kind == "rotate" and round(degrees, 6) == 30.0
    assert tuple(round(v, 6) for v in axis) == (1, 0, 0)
    assert tuple(round(v, 6) for v in pivot) == (0.5, 1, 0)   # on the axis, by the part
    kind, direction, amount = B._motion([[1, 0, 0, 0], [0, 1, 0, -0.25], [0, 0, 1, 0],
                                         [0, 0, 0, 1]], (0, 0, 0))
    assert kind == "move" and direction == (0, -1, 0) and amount == 0.25
    # a scale is no joint
    assert B._motion([[2, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], (0, 0, 0)) \
        is None
    print("[ok] test_joint_from_a_motion")


def test_motions_nest():
    """A whisk that turns with the cog and sinks with the pole: the spin is split, so the
    whisk's spin sits inside the pole's slide and the cog keeps a spin of its own."""
    slide = ("runningTicks", ("move", (0, -1, 0), 1.0), [1, 2], 1)
    spin = ("time", ("rotate", (0, 1, 0), (0.5, 0, 0.5), 4.8), [0, 2], 1.0)
    out = B._nest([slide, spin])
    sets = sorted((src, tuple(idx)) for src, _m, idx, _s in out)
    assert sets == [("runningTicks", (1, 2)), ("time", (0,)), ("time", (2,))]
    print("[ok] test_motions_nest")


def test_vanilla_blocks_are_left_alone():
    assert B.record("minecraft:chest", {}, None) is None
    assert B.record("chest", {}, None) is None
    print("[ok] test_vanilla_blocks_are_left_alone")


# ---------------------------------------------------------------------------
# with Create installed
# ---------------------------------------------------------------------------

def _create_setup():
    """(Create jar, a 1.21.1 client jar) from the launchers, or None."""
    from core import vanilla
    jar = os.environ.get("MCMAX_TEST_CREATE")
    if not jar:
        base = vanilla._base_dir()
        pattern = os.path.join(base, "PrismLauncher", "instances", "*", "minecraft", "mods",
                               "create-1.21.1-6.*.jar")
        found = sorted(glob.glob(pattern))
        jar = found[-1] if found else None
    client = vanilla.find_minecraft_jars().get("1.21.1")
    if not (jar and os.path.isfile(jar) and client):
        return None
    if not vanilla.find_library("org.joml", "joml", [jar, client]):
        return None
    return jar, client


def test_real_create_arm():
    setup = _create_setup()
    if setup is None:
        print("[skip] test_real_create_arm: Create 6 for 1.21.1, its client jar or JOML "
              "not installed")
        return
    import tempfile
    from core.blockstates import bake_block_full
    from core.mc_model import LayeredResourcePack, open_resource_pack
    jar, client = setup
    with tempfile.TemporaryDirectory() as tmp:
        pack = LayeredResourcePack([open_resource_pack(jar, cache_dir=tmp),
                                    open_resource_pack(client, cache_dir=tmp)])
        rec = B.record("create:mechanical_arm", {"ceiling": "false"}, pack)
        assert rec is not None and rec.complete, rec and rec.errors
        parts = {p.ref.rsplit("/", 1)[-1]: p.matrix for p in rec.parts}
        assert set(parts) >= {"cog", "base", "lower_body", "upper_body", "claw_base"}
        # ArmRenderer: centre, up 4 px (base), up 2 px and 135 degrees about X (lower arm)
        assert [round(parts["base"][r][3], 4) for r in range(3)] == [0.5, 0.75, 0.5]
        low = parts["lower_body"]
        assert [round(low[r][3], 4) for r in range(3)] == [0.5, 0.875, 0.5]
        assert round(low[1][1], 3) == round(math.cos(math.radians(135)), 3)
        # in the Block tab: the parts stand above the base slab instead of inside it
        geo = bake_block_full("create:mechanical_arm", pack)
        top = max(v[1] for f in geo.faces for v in f.verts)
        assert top > 1.5, top
        # a shaft is drawn by its renderer only (it turns): the static model is not added
        shaft = B.record("create:shaft", {"axis": "y", "waterlogged": "false"}, pack)
        assert shaft is not None and shaft.covers_block

        # the composite constructor: one On/Off axis per drawn part, the same block by
        # default, the whole arm turned over for a ceiling, a part left out
        from core import composite
        from core.blockstates import bake_variation, list_block_variations
        axes = {a.id: a for a in composite.describe_composite("create:mechanical_arm", pack)}
        upper = "rpart:create:block/mechanical_arm/upper_body#1"
        assert "prop:ceiling" in axes and upper in axes
        assert not any(a.startswith("part:") for a in axes)       # no loose folder models
        default = composite.bake_composite_config("create:mechanical_arm", {}, pack)
        assert len(default.faces) == len(geo.faces)
        hung = composite.bake_composite_config("create:mechanical_arm",
                                               {"prop:ceiling": "true"}, pack)
        assert min(v[1] for f in hung.faces for v in f.verts) < -0.5   # hangs below
        less = composite.bake_composite_config("create:mechanical_arm",
                                               {upper: composite.OFF_OPT}, pack)
        assert 0 < len(less.faces) < len(geo.faces)
        lone = next(v for v in list_block_variations("create:mechanical_arm", pack)
                    if v.placed == upper[len(composite.RENDER_PART):])
        part = bake_variation("create:mechanical_arm", lone, pack)
        assert min(v[1] for f in part.faces for v in f.verts) > 1.0    # up where it belongs

        # the rig: nudging the arm's angles finds its joints, nested base -> claw, the cog
        # turning with time, and the goggles as a switch of the constructor
        rest, rg = B.rig("create:mechanical_arm", {"ceiling": "false"}, pack)
        joints = {j.name: j for j in rg.joints}
        assert {"base", "lower_body", "upper_body", "claw_base", "cog"} <= set(joints)
        assert [joints[n].parent for n in ("base", "lower_body", "upper_body", "claw_base")] \
            == [None, "base", "lower_body", "upper_body"]
        assert tuple(round(v, 3) for v in joints["base"].axis) == (0, 1, 0)
        assert tuple(round(abs(v), 3) for v in joints["lower_body"].axis) == (1, 0, 0)
        assert [round(v, 3) for v in joints["lower_body"].pivot[1:]] == [0.875, 0.5]
        assert joints["cog"].source == "time"
        goggles = composite.RENDER_SWITCH + "goggles"
        axes = {a.id: a for a in composite.describe_composite("create:mechanical_arm", pack)}
        assert axes[goggles].default == composite.OFF_OPT
        on = B.record("create:mechanical_arm", {"ceiling": "false"}, pack,
                      {"goggles": ("Z", 1)})
        assert any(p.ref.endswith("claw_base_goggles") for p in on.parts)
        geo_r, bones = composite.bake_block_rigged("create:mechanical_arm", pack)
        names = {b.name: b for b in bones}
        assert names["root"].parent is None and names["claw_base"].parent == "upper_body"
        assert names["base"].joint == "rotate" and names["base"].axis is not None
        assert all(f.bone in names for f in geo_r.faces)
        assert len(geo_r.faces) == len(geo.faces)
        # a part that turns inside one that slides: the mixer's whisk spins in its pole
        _rest, mix = B.rig("create:mechanical_mixer", {}, pack)
        parents = {j.name: j.parent for j in mix.joints}
        assert parents.get("head") == "pole", parents
    print("[ok] test_real_create_arm: the arm assembled by ArmRenderer, in the constructor "
          "too, and rigged")


def test_real_create_05():
    """Create 0.5 on Forge 1.20.1: SRG names translated by the launchers' mapping files, the
    Flywheel 0.6 stack (`new PartialModel`, Create's own SuperByteBuffer, TransformStack over
    the PoseStack), and the registry classes' initializers left out. The arm stands assembled
    and rigs like Create 6's; a shaft is drawn by its renderer."""
    from core import mappings, vanilla
    jar = os.environ.get("MCMAX_TEST_CREATE05")
    if not jar:
        found = sorted(glob.glob(os.path.join(
            vanilla._base_dir(), "PrismLauncher", "instances", "*", "minecraft", "mods",
            "create-1.20.1-0.5*.jar")))
        jar = found[-1] if found else None
    client = vanilla.find_minecraft_jars().get("1.20.1")
    if not (jar and os.path.isfile(jar) and client and mappings.pick_version("srg", "1.20.1")
            and vanilla.find_library("org.joml", "joml", [jar, client])):
        print("[skip] test_real_create_05: Create 0.5 for Forge 1.20.1, its client jar, SRG "
              "mappings or JOML not installed")
        return
    import tempfile
    from core.mc_model import LayeredResourcePack, open_resource_pack
    with tempfile.TemporaryDirectory() as tmp:
        pack = LayeredResourcePack([open_resource_pack(jar, cache_dir=tmp),
                                    open_resource_pack(client, cache_dir=tmp)])
        rec = B.record("create:mechanical_arm", {"ceiling": "false"}, pack)
        assert rec is not None and rec.complete, rec and rec.errors
        parts = {p.ref.rsplit("/", 1)[-1]: p.matrix for p in rec.parts}
        assert set(parts) >= {"base", "lower_body", "upper_body", "claw_base"}, set(parts)
        assert [round(parts["base"][r][3], 4) for r in range(3)] == [0.5, 0.75, 0.5]
        assert round(parts["lower_body"][1][1], 3) == round(math.cos(math.radians(135)), 3)
        shaft = B.record("create:shaft", {"axis": "y", "waterlogged": "false"}, pack)
        assert shaft is not None and len(shaft.parts) == 1 and shaft.covers_block
        assert shaft.parts[0].ref.startswith("create:shaft[axis=y"), shaft.parts[0].ref
        _rest, rg = B.rig("create:mechanical_arm", {"ceiling": "false"}, pack)
        joints = {j.name: j.parent for j in rg.joints}
        assert [joints.get(n) for n in ("lower_body", "upper_body", "claw_base")] == \
            ["base", "lower_body", "upper_body"], joints
    print("[ok] test_real_create_05: Create 0.5 (Forge 1.20.1, Flywheel 0.6) assembled and "
          "rigged")


if __name__ == "__main__":
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
    print("\nAll be_render tests passed.")
