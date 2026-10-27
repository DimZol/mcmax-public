"""Tests for mapped mod jars (core.mappings) and the JDK pieces their renderers need: Mojang's
ProGuard mappings joined with MCP's SRG and Fabric's intermediary names, a class file
rewritten to Mojang's names (its lambdas' bootstrap handles included), which loader and game
version map how, and the java.util.regex emulation of the bytecode interpreter."""

import os
import sys

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import jvm_interp as J  # noqa: E402
from core import mappings as M  # noqa: E402
from core.jvm_class import ClassFile, Field, Method, MethodHandle, MemberRef  # noqa: E402

_MOJANG = """# comment
com.mojang.blaze3d.vertex.PoseStack -> eij:
    java.util.Deque poseStack -> a
    12:14:void pushPose() -> a
    void translate(float,float,float) -> a
    void mulPose(org.joml.Quaternionf) -> a
net.minecraft.world.level.block.state.BlockState -> dtc:
    boolean is(net.minecraft.world.level.block.state.BlockState) -> a
"""

_TSRG = """tsrg2 obf srg id
eij com/mojang/blaze3d/vertex/PoseStack
\ta f_85834_ 1
\ta ()V m_85836_ 2
\t\tstatic
\ta (FFF)V m_252880_ 3
\ta (Lorg/joml/Quaternionf;)V m_252781_ 4
dtc net/minecraft/world/level/block/state/BlockState
\ta (Ldtc;)Z m_60713_ 5
"""

_TINY = "\n".join([
    "v1\tofficial\tintermediary",
    "CLASS\teij\tnet/minecraft/class_4587",
    "CLASS\tdtc\tnet/minecraft/class_2680",
    "FIELD\teij\tLjava/util/Deque;\ta\tfield_20898",
    "METHOD\teij\t()V\ta\tmethod_22903",
    "METHOD\teij\t(FFF)V\ta\tmethod_46416",
    "METHOD\tdtc\t(Ldtc;)Z\ta\tmethod_27852",
])


def test_joins():
    """Each name the obfuscated game shares with SRG or intermediary maps to Mojang's; the
    three `a` methods of PoseStack are told apart by their descriptors."""
    moj = M.parse_mojang(_MOJANG)
    classes, methods, fields = moj
    assert classes["eij"] == "com/mojang/blaze3d/vertex/PoseStack"
    assert methods[("eij", "a", "()V")] == "pushPose"
    assert methods[("eij", "a", "(Lorg/joml/Quaternionf;)V")] == "mulPose"
    assert methods[("dtc", "a", "(Ldtc;)Z")] == "is"
    assert fields[("eij", "a")] == "poseStack"
    srg = M.join_srg(_TSRG, moj)
    assert srg == {"f_85834_": "poseStack", "m_85836_": "pushPose", "m_252880_": "translate",
                   "m_252781_": "mulPose", "m_60713_": "is"}
    cls, mem = M.join_intermediary(_TINY, moj)
    assert cls == {"net/minecraft/class_4587": "com/mojang/blaze3d/vertex/PoseStack",
                   "net/minecraft/class_2680": "net/minecraft/world/level/block/state/BlockState"}
    assert mem["method_22903"] == "pushPose" and mem["method_46416"] == "translate"
    assert mem["field_20898"] == "poseStack" and mem["method_27852"] == "is"
    print("[ok] test_joins")


def test_remapper_rewrites_a_class():
    """Constant-pool strings, member names and descriptors, the superclass, the interfaces
    and the lambdas' bootstrap handles of a Fabric class all end up with Mojang's names."""
    cls, mem = M.join_intermediary(_TINY, M.parse_mojang(_MOJANG))
    rm = M.Remapper(cls, mem)
    assert rm.name("(Lnet/minecraft/class_2680;[Lnet/minecraft/class_4587;)V") \
        == "(Lnet/minecraft/world/level/block/state/BlockState;" \
           "[Lcom/mojang/blaze3d/vertex/PoseStack;)V"
    assert rm.name("method_22903") == "pushPose" and rm.name("render") == "render"
    lam = MemberRef("mod/Renderer", "lambda$render$0", "(Lnet/minecraft/class_2680;)V")
    meta = MemberRef("java/lang/invoke/LambdaMetafactory", "metafactory", "()V")
    cf = ClassFile(
        name="mod/Renderer", super_name="net/minecraft/class_4587",
        interfaces=["net/minecraft/class_2680"],
        cp=[None, (1, "net/minecraft/class_4587"), (1, "method_22903"), (1, "()V"),
            (1, "Lnet/minecraft/class_2680;")],
        fields={"state": Field("state", "Lnet/minecraft/class_2680;", 0)},
        methods=[Method("method_27852", "(Lnet/minecraft/class_2680;)Z", 0)],
        bootstrap_methods=[(MethodHandle(6, meta),
                            [("methodtype", "(Ljava/lang/Object;)V"), MethodHandle(6, lam),
                             ("methodtype", "(Lnet/minecraft/class_2680;)V")])])
    rm.apply(cf)
    assert cf.cp[1] == (1, "com/mojang/blaze3d/vertex/PoseStack")
    assert cf.cp[2] == (1, "pushPose") and cf.cp[3] == (1, "()V")
    assert cf.cp[4] == (1, "Lnet/minecraft/world/level/block/state/BlockState;")
    assert cf.super_name == "com/mojang/blaze3d/vertex/PoseStack"
    assert cf.interfaces == ["net/minecraft/world/level/block/state/BlockState"]
    assert cf.fields["state"].desc == "Lnet/minecraft/world/level/block/state/BlockState;"
    assert cf.methods[0].name == "is"
    _bsm, args = cf.bootstrap_methods[0]
    assert args[1].ref.desc == "(Lnet/minecraft/world/level/block/state/BlockState;)V"
    assert args[1].ref.name == "lambda$render$0"
    assert args[2] == ("methodtype", "(Lnet/minecraft/world/level/block/state/BlockState;)V")
    print("[ok] test_remapper_rewrites_a_class")


def test_mapped_kind():
    assert M.mapped_kind("forge", "1.20.1") == "srg"
    assert M.mapped_kind("forge", "1.19.2") == "srg"
    assert M.mapped_kind("forge", "1.20.6") is None
    assert M.mapped_kind("neoforge", "1.20.1") is None
    assert M.mapped_kind("fabric", "1.20.1") == "intermediary"
    assert M.mapped_kind("quilt", "1.21.4") == "intermediary"
    assert M.mapped_kind("fabric", "26.1.2") is None           # the game is not obfuscated
    assert M.game_version(">=1.20.1") == "1.20.1"
    assert M.game_version("[1.20.1,1.21)") == "1.20.1"
    assert M.game_version("~26.1") == "26.1"
    assert M.for_mods([]) is None
    print("[ok] test_mapped_kind")


def test_version_and_kind_without_metadata():
    """Botania, Alex's Mobs and Ice and Fire state no game version in mods.toml, Waystones
    states `1.20`: the version comes from the file name or the manifest (`1.22.9` is a mod's
    own version, Minecraft never had it), the kind from what the classes call, and a version
    without mapping files of its own takes the nearest one there is."""
    import tempfile
    import zipfile
    from types import SimpleNamespace
    assert M.game_version("Botania-1.20.1-455-FORGE.jar") == "1.20.1"
    assert M.game_version("alexsmobs-1.22.9.jar") == ""
    assert M.game_version("iceandfire-2.1.13-1.20.1-beta-5") == "1.20.1"
    assert M.game_version("[1.20,1.21)") == "1.20"
    tmp = tempfile.mkdtemp()
    srg = os.path.join(tmp, "alexsmobs-1.22.9.jar")
    with zipfile.ZipFile(srg, "w") as z:
        z.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nImplementation-Version: 1.22.9\n")
        z.writestr("a/B.class", b"\xca\xfe\x00\x08m_85836_\x01\x00")
    fab = os.path.join(tmp, "thing.jar")
    with zipfile.ZipFile(fab, "w") as z:
        z.writestr("META-INF/MANIFEST.MF", "Implementation-Version: 2.1.13-1.20.1\n")
        z.writestr("a/C.class", b"\x00net/minecraft/class_4587\x00")
    assert M.detect_kind(srg) == "srg" and M.detect_kind(fab) == "intermediary"
    assert M._version_hint(fab) == "1.20.1" and M._version_hint(srg) == ""
    assert M.mod_kind(SimpleNamespace(loader="forge", mc_version="", path=srg)) == ("srg", "")
    assert M.mod_kind(SimpleNamespace(loader="forge", mc_version="[1.20,1.21)", path=srg)) == \
        ("srg", "1.20")
    assert M.mod_kind(SimpleNamespace(loader="neoforge", mc_version="1.21.1", path=srg))[0] \
        is None
    real = M.available_versions
    M.available_versions = lambda kind, near=(): ["1.19.2", "1.20.1"] if kind == "srg" else []
    try:
        assert M.pick_version("srg", "1.20.1") == "1.20.1"
        assert M.pick_version("srg", "1.20") == "1.20.1"
        assert M.pick_version("srg", "1.19.4") == "1.19.2"
        assert M.pick_version("srg", "") == "1.20.1"
        assert M.pick_version("intermediary", "1.20.1") is None
    finally:
        M.available_versions = real
    print("[ok] test_version_and_kind_without_metadata")


def test_streams():
    """The streams mods build in static initializers (Botania's model lists):
    IntStream.range -> mapToObj -> toArray, Stream.of -> collect(toMap), Function.identity."""
    it = J.Interpreter(lambda c: None)
    S = J._STATIC_INTRINSICS
    double = J.PyFunc("java/util/function/IntFunction", lambda i: i * 2)
    arr = J._v_stream(it, J._v_stream(it, S[("java/util/stream/IntStream", "range")](it, 0, 3),
                                      "mapToObj", [double]),
                      "toArray", [J.PyFunc("x", lambda n: J.JArray("Ljava/lang/String;", [None] * n))])
    assert list(arr) == [0, 2, 4] and arr.elem == "Ljava/lang/String;"
    ident = S[("java/util/function/Function", "identity")](it)
    keyed = J._v_stream(it, S[("java/util/stream/Stream", "of")](it, J.JArray("I", [1, 2])),
                        "collect", [S[("java/util/stream/Collectors", "toMap")](
                            it, ident, J.PyFunc("f", lambda v: v * 10))])
    assert dict(keyed) == {1: 10, 2: 20}
    closed = S[("java/util/stream/IntStream", "rangeClosed")](it, 1, 3)
    assert J._v_stream(it, closed, "count", []) == 3
    assert J._v_stream(it, closed, "anyMatch", [J.PyFunc("p", lambda v: v == 2)]) == 1
    print("[ok] test_streams")


def _str(name, recv, *args):
    return J._v_str(None, recv, name, list(args))


def test_regex():
    """String.split / replaceAll / matches and Pattern / Matcher, with Java's rules: no
    trailing empty strings, `$1` group references, find() walking the matches."""
    assert list(_str("split", "a,b,,c,,", ",")) == ["a", "b", "", "c"]
    assert list(_str("split", ",", ",")) == []
    assert list(_str("split", "abc", ",")) == ["abc"]
    assert list(_str("split", "a1b22c", r"\d+", 2)) == ["a", "b22c"]
    assert list(_str("split", "abc", "")) == ["a", "b", "c"]
    assert list(_str("split", "x(y)z", r"([()])")) == ["x", "y", "z"]
    assert _str("replaceAll", "Tiny Tater!", "[^a-z0-9_]", "_") == "_iny__ater_"
    assert _str("replaceAll", "ab-cd", r"(\w+)-(\w+)", "$2-$1") == "cd-ab"
    assert _str("replaceFirst", "aaa", "a", "b") == "baa"
    assert _str("matches", "tiny_potato", "[a-z_]+") == 1
    assert _str("matches", "tiny potato", "[a-z_]+") == 0
    assert _str("trim", "  x \t") == "x"
    assert _str("replace", "a.b.c", ord("."), ord("/")) == "a/b/c"
    pat = J._STATIC_INTRINSICS[("java/util/regex/Pattern", "compile")](None, r"(\d)(\w)")
    m = J._v_pattern(None, pat, "matcher", ["1a 2b"])
    found = []
    while J._v_matcher(None, m, "find", []):
        found.append((J._v_matcher(None, m, "group", [1]), J._v_matcher(None, m, "group", [2]),
                      J._v_matcher(None, m, "start", [])))
    assert found == [("1", "a", 0), ("2", "b", 3)]
    assert J._v_matcher(None, J._v_pattern(None, pat, "matcher", ["9z"]), "matches", []) == 1
    flags = J._STATIC_INTRINSICS[("java/util/regex/Pattern", "compile")](None, "ab", 2)
    assert J._v_matcher(None, J._v_pattern(None, flags, "matcher", ["AB"]), "matches", []) == 1
    print("[ok] test_regex")


if __name__ == "__main__":
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
    print("\nAll mappings tests passed.")
