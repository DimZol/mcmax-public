# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Entity models read from the mod jars the user loaded, WITH their part hierarchy.

Mods describe the geometry of their mobs in four unrelated ways, and this module reads all of
them into the layer dict `jar_models` already produces for the vanilla jar, so everything
downstream (rig baking, part overrides, variation axes) stays shared:

  * **Vanilla builder code** — the mod's own model class has a static `createBodyLayer()`
    building a `MeshDefinition`/`PartDefinition` tree exactly as vanilla does (Quark's
    foxhound and crab, Aquaculture's fish, Regions Unexplored's ashen, Iron's Spells). The
    bytecode interpreter runs it with the mod jar stacked over the client jar, which supplies
    the builder classes themselves.
  * **Mapped (obfuscated) jars** — a mod compiled for Forge ≤1.20.1 calls those same builders
    under SRG names (`m_171599_`), and a Fabric mod under intermediary names (`method_32117`).
    The names are resolved against the class the client jar declares: by descriptor when that
    is unique, by the small `_OBFUSCATED` table where two members share one descriptor.
  * **Citadel / legacy `ModelRenderer` style** — the model is built in the class constructor
    from box objects of a library the mod does not bundle (`AdvancedModelBox`: Alex's Mobs,
    Ice and Fire). Those box classes are emulated natively here, and the constructor is
    interpreted; the model's own fields give the parts their names (`body`, `WingL3`).
  * **Tabula `.tbl`** — a zip with a `model.json` of nested cubes (Ice and Fire ships one file
    per pose). Pure data, no interpretation.

GeckoLib `.geo.json` and vanilla-format `models/entity/*.json` are data too, but they are
already read by `entity_import`, so they are not repeated here.

Coordinates and units are the vanilla ones (`jar_models`): Y-down model space, part poses in
radians, box origins as the minimum corner. `texture_size` is `None` when the source does not
state it — the caller then takes the size from the texture itself.

Extraction is best-effort per model (a model that fails is reported, the rest are kept) and
cached per (mod jar, client jar) as JSON.
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Optional

from .mc_model import HEAVY_LOCK, write_atomic

log = logging.getLogger("mcmax")

MOD_PREFIX = "modmodel:"
_FORMAT = 2

# Mod metadata files, in the order they identify the loader.
_MOD_META = (("META-INF/neoforge.mods.toml", "neoforge"), ("META-INF/mods.toml", "forge"),
             ("fabric.mod.json", "fabric"), ("quilt.mod.json", "quilt"))

_LAYER_DEFINITION = "net/minecraft/client/model/geom/builders/LayerDefinition"
_CUBE_DEFORMATION = "net/minecraft/client/model/geom/builders/CubeDeformation"

# Members of the vanilla model builders that share a descriptor with another member of the
# same class, so the descriptor alone cannot resolve their obfuscated name. Keyed by the
# obfuscated name (globally unique); mods overwhelmingly use these two.
_OBFUSCATED = {
    "m_171419_": "offset",          # PartPose.offset(FFF) — also rotation/translated/scaled
    "m_171597_": "getChild",        # PartDefinition.getChild(String) — also clearChild
}
# When an obfuscated name is unknown and several members of the class share its descriptor,
# the first of these wins (a model builder calls these, not their rare siblings).
_PREFERRED = ("offset", "getChild", "addBox", "create", "mirror", "texOffs", "getRoot")

_SRG = re.compile(r"^[mf]_\d+_$")
_INTERMEDIARY = re.compile(r"^(method|field|comp)_\d+$")


def is_mapped_name(name: str) -> bool:
    """True for a member name a mapped mod jar uses instead of the Mojang one."""
    return bool(_SRG.match(name) or _INTERMEDIARY.match(name))


# ---------------------------------------------------------------------------
# mod jars
# ---------------------------------------------------------------------------

@dataclass
class ModInfo:
    """What a mod jar says about itself."""
    path: str
    mod_id: str = ""
    name: str = ""
    loader: str = ""
    mc_version: str = ""
    namespaces: tuple = ()

    @property
    def label(self) -> str:
        return self.name or self.mod_id or os.path.splitext(os.path.basename(self.path))[0]


def _toml_value(text: str, key: str) -> str:
    m = re.search(rf'^\s*{key}\s*=\s*"([^"]*)"', text, re.MULTILINE)
    return m.group(1) if m else ""


def _mods_toml_info(text: str) -> tuple:
    """(mod id, display name, minecraft version) of a Forge/NeoForge `mods.toml`.

    The id and name come from the first `[[mods]]` block — a jar may also describe mods it
    bundles. The game version is what the file states (a `minecraft` dependency, else the
    NeoForge range: `[21.1.230,)` is 1.21.1) and stays empty when it states nothing; the mod's
    own version in the file name is no substitute for it."""
    block = re.split(r"\[\[mods\]\]", text)
    own = block[1] if len(block) > 1 else text
    mod_id = _toml_value(own, "modId")
    name = _toml_value(own, "displayName")
    ranges = {}
    for dep in re.split(r"\[\[dependencies[.\]]", text)[1:]:
        key = _toml_value(dep, "modId")
        if key:
            ranges[key] = _toml_value(dep, "versionRange")
    mc = ""
    bound = re.match(r"[\[(]\s*([0-9.]+)", ranges.get("minecraft", ""))
    neo = re.match(r"[\[(]\s*(\d+)\.(\d+)", ranges.get("neoforge", ""))
    if bound:
        mc = bound.group(1)
    elif neo:
        mc = f"1.{neo.group(1)}.{neo.group(2)}"
    return mod_id, name, mc


_INFO_MEMO: dict = {}


def mod_info(jar_path: str) -> Optional[ModInfo]:
    """ModInfo for a mod jar, or None when the file is not one (a client jar, a resource pack,
    an unreadable archive). Memoized per file and modification."""
    key = _stat_key(jar_path)
    if key is not None and key in _INFO_MEMO:
        return _INFO_MEMO[key]
    info = _read_mod_info(jar_path)
    if key is not None:
        _INFO_MEMO[key] = info
    return info


def _read_mod_info(jar_path: str) -> Optional[ModInfo]:
    try:
        with zipfile.ZipFile(jar_path) as z:
            names = set(z.namelist())
            meta = next(((n, ldr) for n, ldr in _MOD_META if n in names), None)
            if meta is None:
                return None
            info = ModInfo(path=jar_path, loader=meta[1])
            raw = z.read(meta[0]).decode("utf-8", "replace")
            if meta[1] in ("fabric", "quilt"):
                data = json.loads(raw)
                quilt = data.get("quilt_loader") or {}
                info.mod_id = data.get("id") or quilt.get("id") or ""
                info.name = data.get("name") or (quilt.get("metadata") or {}).get("name") or ""
                depends = data.get("depends") or {}
                mc = depends.get("minecraft") if isinstance(depends, dict) else None
                info.mc_version = mc if isinstance(mc, str) else ""
            else:
                info.mod_id, info.name, info.mc_version = _mods_toml_info(raw)
            info.namespaces = tuple(sorted({n.split("/")[1] for n in names
                                            if n.startswith("assets/") and n.count("/") > 1}))
            return info
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None


def mod_jars(pack) -> list:
    """Paths of the mod jars in a pack stack, top layer first."""
    out = []
    stack = [pack]
    while stack:
        p = stack.pop(0)
        subs = getattr(p, "packs", None)
        if subs:
            stack[0:0] = list(subs)
            continue
        jar = getattr(p, "jar_path", None)
        if jar and jar not in out and mod_info(jar) is not None:
            out.append(jar)
    return out


# ---------------------------------------------------------------------------
# obfuscated member names
# ---------------------------------------------------------------------------

class MemberAliases:
    """Maps an obfuscated member name to the one the loaded class declares.

    Used as the `aliases` hook of `jvm_interp.Interpreter`: a mapped mod jar calls the
    Minecraft classes of the client jar by names that jar does not have, and the member is
    recovered from its descriptor (plus whether the call site was static)."""

    def __init__(self, interp):
        self._it = interp
        self._memo: dict = {}

    def __call__(self, owner: str, name: str, desc: str,
                 static: Optional[bool] = None) -> Optional[str]:
        if not is_mapped_name(name):
            return None
        known = _OBFUSCATED.get(name)
        if known is not None:
            return known
        key = (owner, name, desc, static)
        if key not in self._memo:
            self._memo[key] = self._resolve(owner, desc, static)
        return self._memo[key]

    def _resolve(self, owner: str, desc: str, static: Optional[bool]) -> Optional[str]:
        names = self._candidates(owner, desc, static)
        if len(names) == 1:
            return names[0]
        for pref in _PREFERRED:
            if pref in names:
                log.debug("McMax: mod models: %s.%s chosen for an unknown mapped %s member",
                          owner, pref, desc)
                return pref
        return None

    def _candidates(self, owner: str, desc: str, static: Optional[bool]) -> list:
        out = []
        seen = set()
        cls = owner
        while cls and cls not in seen:
            seen.add(cls)
            cf = self._it.load(cls)
            if cf is None:
                break
            if desc.startswith("("):
                out += [m.name for m in cf.methods
                        if m.desc == desc and not m.name.startswith("<")
                        and (static is None or m.is_static == static)]
            else:
                out += [n for n, f in cf.fields.items() if f.desc == desc]
            cls = cf.super_name
        return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------
# native box classes (Citadel / legacy ModelRenderer)
# ---------------------------------------------------------------------------

# Field keys of an emulated box that Java code cannot collide with.
_CUBES, _CHILDREN, _CHILD, _NAME, _TEX = "#cubes", "#children", "#child", "#name", "#tex"
# Class names (simple name suffixes) of the box classes a model library provides.
_BOX_SUFFIXES = ("ModelBox", "ModelRenderer", "ModelPart", "ModelCube", "ModelRendererWrapper")
# Calls on a box or model that only matter while the game renders.
_IGNORED_CALLS = frozenset({
    "showModel", "setShouldScaleChildren", "updateDefaultPose", "resetToDefaultPose",
    "setModelAttributes", "copyModelAttributesTo", "render", "compileToRenderer",
    "setOpacity", "setScaleChildren", "postRender", "rotateMatrixStack", "translateAndRotate",
})
# Geometry calls a model class may make *about* a box instead of *on* it: the library declares
# `setRotateAngle(box, x, y, z)` on the model itself, so the box arrives as an argument
# (Alex's Caves does all of its cube rotations this way). Only the setters that read plain
# numbers are safe to redirect — `addChild` takes two boxes and would be ambiguous.
_BOX_HELPERS = frozenset({
    "set_rotate_angle", "set_rotation_angle", "set_rotation", "set_rotation_point",
    "set_pos", "set_scale", "set_texture_offset", "add_box",
})


def _num(v, default=0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


class _Args:
    """Call arguments sorted by what the *descriptor* says they are — the interpreter passes a
    Java boolean as 0/1, so only the descriptor tells `addBox(..., float inflate)` from
    `addBox(..., boolean mirror)`."""
    __slots__ = ("numbers", "text", "flag", "objects")

    def __init__(self, desc: str, args: list):
        from .jvm_class import parse_method_desc
        self.numbers: list = []
        self.text: Optional[str] = None
        self.flag: Optional[bool] = None
        self.objects: list = []
        argt, _ret = parse_method_desc(desc)
        for t, value in zip(argt, args):
            if t == "Z":
                self.flag = bool(value)
            elif t in ("I", "F", "D", "J", "S", "B", "C"):
                self.numbers.append(_num(value))
            elif t == "Ljava/lang/String;":
                if isinstance(value, str):
                    self.text = value
            else:
                self.objects.append(value)


class ModelShim:
    """The `natives` hook that emulates the box classes of a model library the mod expects at
    runtime but does not bundle (Citadel's `AdvancedModelBox`, legacy `ModelRenderer`).

    Only the calls that *describe* geometry are implemented — a box's texture offset, its
    boxes, its pivot, its rotation and its children. Everything else is a no-op, which is what
    a constructor needs: the pose helpers and render calls run at draw time."""

    def __init__(self):
        self.boxes: list = []          # emulated box objects, in creation order
        self._boxish: dict = {}        # class name -> is it (a subclass of) a box class

    # -- the hook ---------------------------------------------------------------------

    def __call__(self, it, ref, recv, args: list):
        from .jvm_interp import NOT_HANDLED, JObject
        if not isinstance(recv, JObject):
            return NOT_HANDLED
        if not self.is_box(recv.cls, it) and not self.is_box(ref.owner, it):
            return self._on_model(it, ref, recv, args)
        if ref.name == "<init>":
            self._init(recv, _Args(ref.desc, args))
            return None
        handler = getattr(self, f"_m_{_snake(ref.name)}", None)
        if handler is not None:
            return handler(recv, _Args(ref.desc, args))
        if ref.name in _IGNORED_CALLS:
            return None
        # an unknown call that hands the box back keeps a builder chain alive; a void one is
        # a no-op, anything else is left to the interpreter (and reported in soft mode)
        if ref.desc.endswith(f"L{recv.cls};"):
            return recv
        return None if ref.desc.endswith(")V") else NOT_HANDLED

    def _on_model(self, it, ref, recv, args: list):
        """A call on the model itself, or on another class of the same missing library."""
        from .jvm_interp import NOT_HANDLED, JObject
        if ref.name == "<init>":
            # not a box of ours: the interpreter's own JDK constructors know better what to do
            # with it (`java/lang/Enum` records the constant's name and ordinal there)
            return NOT_HANDLED
        a = _Args(ref.desc, args)
        name = _snake(ref.name)
        if name in _BOX_HELPERS:
            box = next((o for o in a.objects
                        if isinstance(o, JObject) and self.is_box(o.cls, it)), None)
            if box is not None:
                getattr(self, f"_m_{name}")(box, a)
                return None
        # the pose and render helpers a missing class declares do nothing while the model is built
        if it.load(ref.owner) is None and (ref.name in _IGNORED_CALLS
                                           or ref.desc.endswith(")V")):
            return None
        return NOT_HANDLED

    def is_box(self, cls: str, it=None) -> bool:
        """Is `cls` one of the library's box classes, or a class of the mod extending one?
        Alex's Caves wraps `AdvancedModelBox` in its own `HideableModelBoxWithChildren`, and
        every geometry call on those parts names the subclass."""
        cached = self._boxish.get(cls)
        if cached is None:
            cached = self._is_box(cls) or (it is not None and _extends_box(it, cls))
            self._boxish[cls] = cached
        return cached

    @staticmethod
    def _is_box(cls: str) -> bool:
        return cls.rsplit("/", 1)[-1].split("$")[-1].endswith(_BOX_SUFFIXES)

    def _init(self, box, a: "_Args") -> None:
        box.fields.setdefault(_CUBES, [])
        box.fields.setdefault(_CHILDREN, [])
        box.fields.setdefault(_TEX, [0.0, 0.0])
        if a.text:
            box.fields[_NAME] = a.text
        if len(a.numbers) >= 2:                 # (model, texOffsU, texOffsV)
            box.fields[_TEX] = list(a.numbers[:2])
        self.boxes.append(box)

    # -- geometry calls ---------------------------------------------------------------

    def _m_set_texture_offset(self, box, a):
        if len(a.numbers) >= 2:
            box.fields[_TEX] = list(a.numbers[:2])
        return box

    def _m_add_box(self, box, a):
        """`addBox([name,] x, y, z, w, h, d [, inflate] [, mirror])`, also with a
        `CubeDeformation` instead of the inflate."""
        if len(a.numbers) < 6:
            return box
        x, y, z, w, h, d = a.numbers[:6]
        inflate = a.numbers[6] if len(a.numbers) > 6 else 0.0
        grow = [inflate] * 3
        for obj in a.objects:
            if getattr(obj, "cls", "") == _CUBE_DEFORMATION:
                f = obj.fields
                grow = [_num(f.get("growX")), _num(f.get("growY")), _num(f.get("growZ"))]
        u, v = box.fields.get(_TEX) or (0.0, 0.0)
        box.fields[_CUBES].append({
            "origin": [x, y, z], "size": [w, h, d], "grow": grow,
            "mirror": a.flag if a.flag is not None else bool(box.fields.get("mirror")),
            "uv": [u, v], "uv_scale": [1.0, 1.0], "faces": None,
        })
        return box

    def _m_add_child(self, box, a):
        child = a.objects[0] if a.objects else None
        if getattr(child, "fields", None) is not None:
            box.fields[_CHILDREN].append(child)
            child.fields[_CHILD] = True
        return None

    def _m_set_rotation_point(self, box, a):
        return self._pivot(box, a)

    def _m_set_pos(self, box, a):
        return self._pivot(box, a)

    @staticmethod
    def _pivot(box, a):
        for axis, value in zip(("X", "Y", "Z"), a.numbers):
            box.fields["rotationPoint" + axis] = value
        return None

    def _m_set_rotate_angle(self, box, a):
        return self._angles(box, a)

    def _m_set_rotation_angle(self, box, a):
        return self._angles(box, a)

    def _m_set_rotation(self, box, a):
        return self._angles(box, a)

    @staticmethod
    def _angles(box, a):
        for axis, value in zip(("X", "Y", "Z"), a.numbers):
            box.fields["rotateAngle" + axis] = value
        return None

    def _m_set_scale(self, box, a):
        for axis, value in zip(("X", "Y", "Z"), a.numbers):
            box.fields["scale" + axis] = value
        return None

    def _m_get_name(self, box, _a):
        return box.fields.get(_NAME, "")

    # -- reading the result -----------------------------------------------------------

    def roots(self) -> list:
        """The emulated boxes nothing added as a child, in creation order."""
        return [b for b in self.boxes if not b.fields.get(_CHILD)]

    def part_tree(self, names: dict) -> list:
        """[(name, part dict)] for the roots; `names` maps a box to the model field it sits in."""
        used: dict = {}

        def part_of(box, index: int):
            f = box.fields
            name = names.get(id(box)) or f.get(_NAME) or f"part{index}"
            n = used.get(name, 0)
            used[name] = n + 1
            if n:
                name = f"{name}{n + 1}"
            # the box pivot and angles are the vanilla PartPose convention already
            pose = [_num(f.get("rotationPointX")), _num(f.get("rotationPointY")),
                    _num(f.get("rotationPointZ")),
                    _num(f.get("rotateAngleX")), _num(f.get("rotateAngleY")),
                    _num(f.get("rotateAngleZ")),
                    _num(f.get("scaleX"), 1.0), _num(f.get("scaleY"), 1.0),
                    _num(f.get("scaleZ"), 1.0)]
            children = [part_of(c, i) for i, c in enumerate(f.get(_CHILDREN) or [])]
            return name, {"pose": pose, "cubes": list(f.get(_CUBES) or []),
                          "children": [[n, p] for n, p in children]}

        return [part_of(b, i) for i, b in enumerate(self.roots())]


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _extends_box(it, cls: str) -> bool:
    """Does the loadable class `cls` inherit from one of the library's box classes?"""
    seen = set()
    while cls and cls not in seen:
        seen.add(cls)
        cf = it.load(cls)
        if cf is None:
            return False
        cls = cf.super_name or ""
        if ModelShim._is_box(cls):
            return True
    return False


# ---------------------------------------------------------------------------
# Tabula (.tbl)
# ---------------------------------------------------------------------------

def parse_tabula(raw: bytes) -> Optional[dict]:
    """A Tabula `.tbl` file -> a layer dict, or None when it is not readable.

    A `.tbl` is a zip holding `model.json`: `textureWidth/Height` and nested `cubes` with
    `position` (the pivot), `offset` (the box corner), `dimensions`, `rotation` (degrees),
    `scale`, `txOffset`, `txMirror` and `mcScale` (the inflate). `cubeGroups` hold more cubes.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            name = next((n for n in z.namelist() if n.endswith("model.json")), None)
            if name is None:
                return None
            data = json.loads(z.read(name).decode("utf-8-sig", "replace"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None
    if not isinstance(data, dict):
        return None

    def num3(value, default=0.0) -> list:
        v = value if isinstance(value, list) else []
        return [_num(v[i], default) if i < len(v) else default for i in range(3)]

    def cubes_of(node) -> list:
        """The cubes a model or a cube group holds (groups nest); a cube's own sub-cubes are
        its `children`."""
        out = [c for c in (node.get("cubes") or []) if isinstance(c, dict)]
        for group in node.get("cubeGroups") or []:
            if isinstance(group, dict):
                out += cubes_of(group)
        return out

    def part_of(cube: dict) -> tuple:
        rot = num3(cube.get("rotation"))
        uv = cube.get("txOffset") if isinstance(cube.get("txOffset"), list) else [0, 0]
        inflate = _num(cube.get("mcScale"))
        box = {
            "origin": num3(cube.get("offset")), "size": num3(cube.get("dimensions")),
            "grow": [inflate] * 3, "mirror": bool(cube.get("txMirror")),
            "uv": [_num(uv[0]) if uv else 0.0, _num(uv[1]) if len(uv) > 1 else 0.0],
            "uv_scale": [1.0, 1.0], "faces": None,
        }
        part = {
            "pose": num3(cube.get("position")) + [math.radians(r) for r in rot]
                    + num3(cube.get("scale"), 1.0),
            "cubes": [box],
            "children": [list(part_of(c)) for c in (cube.get("children") or [])
                         if isinstance(c, dict)],
        }
        return str(cube.get("name") or "part"), part

    children = [list(part_of(c)) for c in cubes_of(data)]
    if not children:
        return None
    tw, th = _num(data.get("textureWidth"), 64.0), _num(data.get("textureHeight"), 32.0)
    return {"texture_size": [int(tw), int(th)],
            "root": {"pose": [0.0] * 6 + [1.0] * 3, "cubes": [], "children": children}}


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

# Method names that build the main layer of a model; anything else `create<X>Layer` becomes
# layer `<x>` (Regions Unexplored's ashen has a main and an eyes layer).
_MAIN_METHODS = frozenset({"createbodylayer", "createlayer", "createmesh", "createbodymesh",
                           "createrootlayer", "createlayerdefinition", "gettexturedmodeldata",
                           "createmodeldata", "createbody", "getmodeldata", "createroot"})
_METHOD_NOISE = ("create", "get", "layer", "definition", "mesh", "modeldata", "textured",
                 "body", "cube")


def layer_name(method: str) -> str:
    """`createEyesLayer` -> "eyes", `createBodyLayer` -> "main". A synthetic lambda (a model
    registered inline, as Alex's Mobs and Quark do for their armor layers) says nothing about
    the layer, so it is a main layer of its own."""
    if method.lower() in _MAIN_METHODS or method.startswith("lambda$"):
        return "main"
    tokens = [t for t in _snake(method).split("_") if t and t not in _METHOD_NOISE]
    return "_".join(tokens) or "main"


def model_key(cls: str) -> str:
    """A stable, readable model name for a class: `ModelGrizzlyBear` -> `grizzly_bear`,
    `AshenRenderer` -> `ashen`, `Outer$WingModel` -> `outer_wing`."""
    parts = [_snake(p) for p in cls.rsplit("/", 1)[-1].split("$")]
    tokens = [t for p in parts for t in p.split("_")
              if t and t not in ("model", "renderer", "render", "entity")]
    return "_".join(dict.fromkeys(tokens)) or _snake(cls.rsplit("/", 1)[-1])


@dataclass
class _Extraction:
    layers: dict = field(default_factory=dict)
    failures: list = field(default_factory=list)      # (class.method, message)

    def add(self, key: str, layer: dict) -> None:
        name, sep, lname = key.partition("#")
        n = 2
        while key in self.layers:
            key = f"{name}_{n}{sep}{lname}"
            n += 1
        self.layers[key] = layer


def _chained_loader(mod_zip: zipfile.ZipFile, client_zip: Optional[zipfile.ZipFile]):
    """A class loader reading the mod jar first, the client jar second."""
    mod_names = set(mod_zip.namelist())
    client_names = set(client_zip.namelist()) if client_zip is not None else set()

    def loader(cls: str):
        arc = cls + ".class"
        if arc in mod_names:
            return mod_zip.read(arc)
        if arc in client_names:
            return client_zip.read(arc)
        return None

    return loader


def _interpreter(loader):
    from .jvm_interp import Interpreter
    it = Interpreter(loader)
    it.aliases = MemberAliases(it)
    return it


def _fillable_args(desc: str) -> Optional[list]:
    """Argument values for a layer method, or None when it takes something we cannot supply.
    Only `CubeDeformation` is supplied (as no deformation) — mods use it for slim/armor
    variants of the same mesh."""
    from .jvm_class import parse_method_desc
    argt, _ret = parse_method_desc(desc)
    out = []
    for t in argt:
        if t == f"L{_CUBE_DEFORMATION};":
            out.append(_no_deformation())
        else:
            return None
    return out


def _no_deformation():
    """A `CubeDeformation` that grows nothing."""
    from .jvm_interp import JObject
    none = JObject(_CUBE_DEFORMATION)
    none.fields.update(growX=0.0, growY=0.0, growZ=0.0)
    return none


def _ctor_args(cf) -> Optional[tuple]:
    """(constructor, arguments) to build a model class with, or None when it has none we can
    call. A model constructor may take the inflate its boxes are grown by (Alex's Mobs passes
    a float, which is zero for the base model) or a `CubeDeformation`; an argument of any
    other kind is passed as null and the interpretation simply has to survive it."""
    from .jvm_class import parse_method_desc
    best = None
    for m in cf.methods:
        if m.name != "<init>" or m.code is None:
            continue
        argt, _ret = parse_method_desc(m.desc)
        args = []
        for t in argt:
            if t == f"L{_CUBE_DEFORMATION};":
                args.append(_no_deformation())
            elif t in ("F", "D"):
                args.append(0.0)                    # the inflate of the base model
            elif t in ("I", "J", "S", "B", "C", "Z"):
                args.append(0)
            else:
                args.append(None)
        if best is None or len(args) < len(best[1]):
            best = (m, args, argt)
    return (best[0], best[1]) if best else None


# A model whose constructor takes an enum builds one geometry per constant (Alex's Mobs draws
# its anaconda as a chain of parts, and `ModelAnaconda(AnacondaPartIndex)` switches on which
# part it is). Every constant is worth a model of its own, as long as there are not so many
# that the enum is plainly something else.
_MAX_ENUM_VARIANTS = 8


def _enum_constants(it, cls: str) -> list:
    """The constants of an enum class of the jar, in declaration order ([] for anything else)."""
    from .jvm_class import ACC_ENUM
    cf = it.load(cls)
    if cf is None or cf.super_name != "java/lang/Enum":
        return []
    return [n for n, f in cf.fields.items() if f.flags & ACC_ENUM]


def _ctor_variants(it, cf) -> list:
    """[(name suffix, arguments)] to build a model class with — one entry unless its
    constructor takes an enum, which makes a geometry per constant."""
    from .jvm_class import parse_method_desc
    from .jvm_interp import EnumRef
    found = _ctor_args(cf)
    if found is None:
        return []
    ctor, args = found
    argt, _ret = parse_method_desc(ctor.desc)
    enums = [(i, t[1:-1]) for i, t in enumerate(argt)
             if t.startswith("L") and args[i] is None]
    for i, cls in enums:
        names = _enum_constants(it, cls)
        if not names or len(names) > _MAX_ENUM_VARIANTS:
            continue
        out = []
        for name in names:
            variant = list(args)
            variant[i] = EnumRef(cls, name)
            out.append((f"_{name.lower()}", variant))
        return out                          # one enum decides the geometry; the first wins
    return [("", args)]


def _scan_classes(z: zipfile.ZipFile) -> tuple:
    """One pass over the jar's classes -> ([(class, method, desc)] static layer builders,
    [class] models built from box objects in their constructor).

    Only classes whose bytes mention the builder or a box class are parsed, so the scan costs
    a read per class and a parse for the few that matter."""
    from .jvm_class import parse_class
    layer_marker = _LAYER_DEFINITION.encode()
    box_markers = [s.encode() for s in _BOX_SUFFIXES]
    layer_methods, box_models, supers = [], [], {}
    for name in z.namelist():
        if not name.endswith(".class"):
            continue
        try:
            data = z.read(name)
        except (OSError, KeyError, zipfile.BadZipFile):
            continue
        has_layer = layer_marker in data
        has_box = any(m in data for m in box_markers)
        if not (has_layer or has_box):
            continue
        try:
            cf = parse_class(data)
        except Exception:  # noqa: BLE001 — an unreadable class is simply not a source
            continue
        if has_layer:
            layer_methods += [(cf.name, m.name, m.desc) for m in cf.methods
                              if m.is_static and m.code is not None
                              and m.desc.endswith(f")L{_LAYER_DEFINITION};")]
        supers[cf.name] = cf.super_name or ""
        if has_box and not ModelShim._is_box(cf.name) and _ctor_args(cf) is not None:
            box_models.append(cf.name)
    # a box class of the mod's own (a subclass of the library's) is a part, not a model
    return layer_methods, [c for c in box_models if not _box_subclass(c, supers)]


def _box_subclass(cls: str, supers: dict) -> bool:
    """Walk the jar's own class chain: does `cls` end up at one of the box classes?"""
    seen = set()
    while cls and cls not in seen:
        seen.add(cls)
        cls = supers.get(cls, "")
        if ModelShim._is_box(cls):
            return True
    return False


def _java_layer(it, cls: str, method: str, desc: str) -> Optional[dict]:
    """Run one static layer builder and convert its result to a layer dict."""
    from . import jar_models
    args = _fillable_args(desc)
    if args is None:
        return None
    result = it.invoke_static(cls, method, desc, args, soft=True)
    fields = getattr(result, "fields", None)
    if not fields:
        return None
    mesh = fields.get("mesh")
    root = getattr(mesh, "fields", {}).get("root") if mesh is not None else None
    if root is None:
        return None
    return {"texture_size": jar_models._texture_size(fields.get("material")),
            "root": jar_models._part(root)}


def _lambda_locations(cf) -> dict:
    """{lambda method: the name it is registered under} for a class that registers models
    inline (`consumer.accept(BotaniaModelLayers.AVATAR, () -> LayerDefinition.create(...))`):
    the ModelLayerLocation field read just before the lambda is made (`avatar`), or the string
    the location is built from. Unnamed lambdas are left out."""
    from .jvm_class import decode
    out: dict = {}
    if cf is None:
        return out
    for m in cf.methods:
        if not m.code:
            continue
        last = None
        try:
            code = decode(m.code)
        except Exception:  # noqa: BLE001 - an undecodable method names nothing
            continue
        for _pc, (op, arg, _nxt) in sorted(code.items()):
            try:
                if op == 0xb2:                                  # getstatic
                    ref = cf.member(arg)
                    if ref.desc.endswith("ModelLayerLocation;"):
                        last = ref.name.lower()
                elif op in (0x12, 0x13):                        # ldc
                    value = cf.constant(arg)
                    if isinstance(value, str) and re.fullmatch(r"[a-z0-9_/.:-]+", value):
                        last = value.rsplit(":", 1)[-1].rsplit("/", 1)[-1]
                elif op == 0xba:                                # invokedynamic
                    indy = cf.invoke_dynamic(arg)
                    _handle, args = cf.bootstrap_methods[indy.bootstrap]
                    target = next((a.ref.name for a in args if hasattr(a, "ref")), None)
                    if target and target.startswith("lambda$") and last:
                        out.setdefault(target, last)
                    last = None
            except (IndexError, KeyError, TypeError, ValueError):
                continue
    return out


def _citadel_layers(it, cls: str) -> list:
    """[(name suffix, layer dict)] of a model class built from box objects in its constructor —
    one entry, unless the constructor takes an enum that decides the geometry."""
    cf = it.load(cls)
    if cf is None:
        return []
    found = _ctor_args(cf)
    if found is None:
        return []
    out = []
    for suffix, args in _ctor_variants(it, cf):
        layer = _citadel_layer(it, cls, cf, found[0], args)
        if layer is not None:
            out.append((suffix, layer))
    # every constant built the same geometry, so the enum was not what the model varies by
    if len(out) > 1 and all(l == out[0][1] for _s, l in out[1:]):
        return [("", out[0][1])]
    return out


def _citadel_layer(it, cls: str, cf, ctor, args: list) -> Optional[dict]:
    """Interpret a model class constructor with the box classes emulated, and read the part
    tree out of the boxes it built. The model's own fields name the parts."""
    from .jvm_interp import JObject
    shim = ModelShim()
    previous = it.natives
    it.natives = shim
    try:
        model = JObject(cls)
        it.execute(cf, ctor, [model] + args, soft=True)
    finally:
        it.natives = previous
    if not shim.boxes:
        return None
    ids = {id(b) for b in shim.boxes}
    names = {id(v): k for k, v in model.fields.items() if id(v) in ids}
    children = shim.part_tree(names)
    if not any(p["cubes"] or p["children"] for _n, p in children):
        return None
    tw, th = model.fields.get("texWidth"), model.fields.get("texHeight")
    if not isinstance(tw, (int, float)) or not isinstance(th, (int, float)):
        tw, th = model.fields.get("textureWidth"), model.fields.get("textureHeight")
    size = [int(tw), int(th)] if isinstance(tw, (int, float)) \
        and isinstance(th, (int, float)) and tw and th else None
    return {"texture_size": size,
            "root": {"pose": [0.0] * 6 + [1.0] * 3, "cubes": [],
                     "children": [list(c) for c in children]}}


def extract_layers(jar_path: str, client_jar: Optional[str] = None) -> tuple:
    """({"<model>#<layer>": layer dict}, [(where, error)]) for one mod jar.

    Every layer dict carries `model`, `layer`, `owner` (the class or file it came from),
    `source` ("java" | "citadel" | "tabula"), `texture_size` (or None) and `root`, exactly as
    `jar_models` shapes it. `client_jar` is needed for the two interpreted sources — without
    it only Tabula files are read."""
    out = _Extraction()
    with zipfile.ZipFile(jar_path) as z:
        client_zip = None
        try:
            if client_jar:
                client_zip = zipfile.ZipFile(client_jar)
            if client_zip is not None:
                _extract_interpreted(z, client_zip, out)
            for name in z.namelist():
                if not name.endswith(".tbl"):
                    continue
                try:
                    layer = parse_tabula(z.read(name))
                except (OSError, KeyError, zipfile.BadZipFile):
                    layer = None
                if layer is None:
                    out.failures.append((name, "unreadable Tabula file"))
                    continue
                stem = posixpath.basename(name)[: -len(".tbl")]
                key = model_key(stem)
                # Tabula files come one per pose in a folder named after the mob
                # (`tabula/firedragon/firedragon_attack_bite.tbl`): the folder is the mob and
                # the rest of the file name is the pose, which the pose axis groups by.
                folder = posixpath.basename(posixpath.dirname(name))
                pose = stem[len(folder):].strip("_") if stem.startswith(folder) else ""
                out.add(f"{key}#main", {**layer, "model": key, "layer": "main",
                                        "owner": name, "source": "tabula",
                                        "mob": folder, "pose": pose})
        finally:
            if client_zip is not None:
                client_zip.close()
    return out.layers, out.failures


# Interpretation budget per model: enough for the biggest vanilla mesh, small enough that a
# runaway loop in one exotic model does not stall the extraction of the others.
_MODEL_BUDGET = 20_000_000

# Errors a single model may fail with without stopping the extraction.
_MODEL_ERRORS = (RecursionError, ValueError, TypeError, AttributeError, KeyError, IndexError,
                 ZeroDivisionError, OverflowError)


def _extract_interpreted(z: zipfile.ZipFile, client_zip: zipfile.ZipFile,
                         out: _Extraction) -> None:
    """The two bytecode sources: vanilla-builder layer methods and constructor-built models.
    One interpreter serves the whole jar (the vanilla builder classes are parsed once); each
    model runs on its own budget and its failure is recorded, not raised."""
    from .jvm_interp import JavaError, JavaThrow
    it = _interpreter(_chained_loader(z, client_zip))
    layer_methods, box_models = _scan_classes(z)

    def run(where: str, fn):
        it.budget = _MODEL_BUDGET
        try:
            return fn()
        except (JavaError, JavaThrow) + _MODEL_ERRORS as exc:
            out.failures.append((where, f"{type(exc).__name__}: {exc}"))
            return None

    locations: dict = {}
    for cls, method, desc in layer_methods:
        layer = run(f"{cls}.{method}", lambda: _java_layer(it, cls, method, desc))
        if layer is None:
            continue
        key, name = model_key(cls), layer_name(method)
        extra = {}
        if method.startswith("lambda$"):
            if cls not in locations:
                locations[cls] = _lambda_locations(it.load(cls))
            if method in locations[cls]:
                extra["location"] = locations[cls][method]
        out.add(f"{key}#{name}", {**layer, "model": key, "layer": name,
                                  "owner": cls, "source": "java",
                                  # a lambda is a model another class registered inline, so
                                  # the name it carries is the registrar's, not the model's
                                  "synthetic": method.startswith("lambda$"), **extra})
    built = {l["owner"] for l in out.layers.values()}
    for cls in box_models:
        if cls in built:
            continue
        for suffix, layer in run(cls, lambda: _citadel_layers(it, cls)) or ():
            key = model_key(cls) + suffix
            out.add(f"{key}#main", {**layer, "model": key, "layer": "main",
                                    "owner": cls, "source": "citadel"})


# ---------------------------------------------------------------------------
# caching
# ---------------------------------------------------------------------------

_MEMO: dict = {}


def _stat_key(path: str):
    try:
        st = os.stat(path)
        return (os.path.abspath(path), int(st.st_mtime), st.st_size)
    except OSError:
        return None


def _signature(jar_path: str, client_jar: Optional[str]) -> str:
    import hashlib
    parts = [_stat_key(jar_path), _stat_key(client_jar) if client_jar else None]
    sig = "|".join(str(p) for p in parts)
    base = os.path.splitext(os.path.basename(jar_path))[0]
    return f"{base}_{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:12]}"


def load_layers(jar_path: str, client_jar: Optional[str] = None,
                cache_dir: Optional[str] = None) -> dict:
    """extract_layers for a mod jar, memoized in-process and cached as JSON under cache_dir.
    Extraction failures are logged, never raised: a mod with no readable geometry gives {}."""
    sig = _signature(jar_path, client_jar)
    if sig in _MEMO:
        return _MEMO[sig]
    with HEAVY_LOCK:
        return _load_layers_locked(jar_path, client_jar=client_jar, cache_dir=cache_dir)


def _load_layers_locked(jar_path: str, client_jar: Optional[str] = None,
                       cache_dir: Optional[str] = None) -> dict:
    sig = _signature(jar_path, client_jar)
    if sig in _MEMO:
        return _MEMO[sig]
    path = os.path.join(cache_dir, "mod_models", f"{sig}.json") if cache_dir else None
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("format") == _FORMAT:
                _MEMO[sig] = data["layers"]
                return _MEMO[sig]
        except (OSError, ValueError, KeyError):
            log.warning("McMax: unreadable mod model cache %s — re-extracting", path)
    try:
        layers, failures = extract_layers(jar_path, client_jar)
    except (OSError, zipfile.BadZipFile) as exc:
        log.warning("McMax: mod models: %s could not be read: %s", jar_path, exc)
        layers, failures = {}, []
    for where, msg in failures:
        log.debug("McMax: mod models: %s failed: %s", where, msg)
    _MEMO[sig] = layers
    if path and layers:
        try:
            write_atomic(path, json.dumps({"format": _FORMAT, "layers": layers}))
        except OSError:
            log.warning("McMax: could not write mod model cache %s", path)
    return _MEMO[sig]
