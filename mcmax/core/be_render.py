# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Block-entity parts placed by the mod's own renderer.

Create-style mods draw the moving parts of a block (the arm's joints, the press head, the
shafts of a gearbox) from separate block models — "partial models" — that Java renderer code
places; the JSON only says what a part looks like, never where it goes. This module runs that
renderer, from the mod jar, in the bytecode interpreter (`jvm_interp`) and records which model
it draws with which transform, so the block is assembled the way the game shows it.

  * Class path — the mod jar with the jars it bundles (Flywheel, Ponder/Catnip, Registrate),
    the other mods of the source stack (an add-on needs Create's classes), and JOML, Guava and
    commons-lang3 from the launcher's libraries. Minecraft itself is never executed.
  * Fake runtime — the few Minecraft classes a renderer leans on are emulated here: the block
    state and its properties, Direction, BlockPos / Vec3, PoseStack, Axis, Mth, the block
    entity's base, the level around it (the block itself, air everywhere else), the physical
    side (client), and the JDK pieces mods use (ServiceLoader over `META-INF/services`, so
    Catnip finds its platform helpers). Any other Minecraft call returns a neutral value (0,
    false, empty, a stand-in object), so code that only needs the game to be there runs on.
    A failing call deep in the renderer returns a neutral value too instead of stopping the
    rest of the drawing.
  * Pose — the block entity is built by its own constructor and ticked a while before it is
    drawn, so it settles like a block just placed in the world; the angle Create gives a shaft
    by its position (so neighbours mesh) is left out for a block added alone.
  * Boundary — where a model becomes a vertex buffer and where the buffer is drawn. For the
    Flywheel 1 / Catnip stack (Create 6 and its add-ons): `PartialModel.of/get` name the model,
    `SuperBufferFactory.createForBlock` makes a real Catnip buffer whose transform code runs
    interpreted, and `renderInto` records (model, pose x transforms x pre-transform). The
    Flywheel 0.6 stack (Create 0.5 on Forge/Fabric 1.20.1 and its add-ons) is the same with
    other names: `new PartialModel(location)`, `BakedModelRenderHelper.standardModelRender`
    makes Create's own SuperByteBuffer, and Flywheel's TransformStack, which the game's
    PoseStack implements there, runs its default methods over the emulated PoseStack.
    Minecraft's own draws (`renderModel`, `renderSingleBlock`) are recorded the same way, with
    the models a mod loads into fields when the game bakes them (its bake handler is run).
  * Binding — which block entity and renderer belong to a block, read statically from the
    mod's registration code (Registrate `block("id", Ctor::new)`, `blockEntity(...)
    .validBlocks(...).renderer(() -> R::new)`; DeferredRegister suppliers; renderer
    registration calls), with a block's `getBlockEntityClass()` and the renderers' render
    descriptors as fallbacks. The result is cached per jar.

`record()` gives a Recording: the drawn parts (a model id or a block state, and a 4x4 matrix in
block units, Y up — the space the baker works in). `assemble()` bakes them. Everything is
best-effort: a block whose renderer cannot be run gives None and the caller keeps its old
behaviour.
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from typing import Optional

from . import jvm_interp as J
from .jvm_class import ACC_ENUM, decode, parse_method_desc, MemberRef
from .mc_model import HEAVY_LOCK, BakedGeometry, pack_memo, write_atomic

log = logging.getLogger("mcmax")

_FORMAT = 4

# ---------------------------------------------------------------------------
# class names
# ---------------------------------------------------------------------------

_BLOCK = "net/minecraft/world/level/block/Block"
_BLOCK_ENTITY = "net/minecraft/world/level/block/entity/BlockEntity"
_BER = "net/minecraft/client/renderer/blockentity/BlockEntityRenderer"
_STATE = "net/minecraft/world/level/block/state/BlockState"
_PROPERTY = "net/minecraft/world/level/block/state/properties/Property"
_PROPERTIES_PKG = "net/minecraft/world/level/block/state/properties/"
_STATE_PROPERTIES = _PROPERTIES_PKG + "BlockStateProperties"
_DIR = "net/minecraft/core/Direction"
_AXIS = "net/minecraft/core/Direction$Axis"
_AXIS_DIR = "net/minecraft/core/Direction$AxisDirection"
_PLANE = "net/minecraft/core/Direction$Plane"
_VEC3I = "net/minecraft/core/Vec3i"
_BLOCK_POS = "net/minecraft/core/BlockPos"
_VEC3 = "net/minecraft/world/phys/Vec3"
_LEVEL = "net/minecraft/world/level/Level"
_POSE_STACK = "com/mojang/blaze3d/vertex/PoseStack"
_POSE = "com/mojang/blaze3d/vertex/PoseStack$Pose"
_MATH_AXIS = "com/mojang/math/Axis"
_MTH = "net/minecraft/util/Mth"
_IDS = ("net/minecraft/resources/ResourceLocation", "net/minecraft/resources/Identifier")
_RENDER_SHAPE = "net/minecraft/world/level/block/RenderShape"
_RENDER_TYPE = "net/minecraft/client/renderer/RenderType"
# The chunk layers (RenderType.chunkBufferLayers), as constants a renderer compares
_CHUNK_LAYERS = ("SOLID", "CUTOUT_MIPPED", "CUTOUT", "TRANSLUCENT", "TRIPWIRE")
_CHUNK_LAYER_METHODS = {"solid": "SOLID", "cutoutMipped": "CUTOUT_MIPPED", "cutout": "CUTOUT",
                        "translucent": "TRANSLUCENT", "tripwire": "TRIPWIRE"}
_REGISTRY = "net/minecraft/core/Registry"
_OPAQUE = "mcmax/Opaque"
_ENTRY = "mcmax/RegistryEntry"
_BAKED = "mcmax/BakedModel"
_OPTIONAL = "java/util/Optional"

# Flywheel 1 / Catnip (Create 6)
_PARTIAL = "dev/engine_room/flywheel/lib/model/baked/PartialModel"
_BUFFER_FACTORY = "net/createmod/catnip/render/SuperBufferFactory"
_BUFFER_CACHE = "net/createmod/catnip/render/SuperByteBufferCache"
_BUFFERS = ("net/createmod/catnip/render/ShadeSeparatingSuperByteBuffer",
            "net/createmod/catnip/render/DefaultSuperByteBuffer")
_FLW_LINK = "dev/engine_room/flywheel/lib/internal/FlwLibLink"
_POSE_TRANSFORM_STACK = "dev/engine_room/flywheel/lib/transform/PoseTransformStack"
_VISUALIZATION = "dev/engine_room/flywheel/api/visualization/VisualizationManager"
_TICKS = ("net/createmod/catnip/animation/AnimationTickHolder",
          "com/simibubi/create/foundation/utility/AnimationTickHolder")

# Flywheel 0.6 / Create 0.5 (Forge and Fabric 1.20.1)
_PARTIAL_06 = "com/jozufozu/flywheel/core/PartialModel"
_BUFFER_06 = "com/simibubi/create/foundation/render/SuperByteBuffer"
_BUFFER_CACHE_06 = "com/simibubi/create/foundation/render/SuperByteBufferCache"
_MODEL_HELPER_06 = "com/simibubi/create/foundation/render/BakedModelRenderHelper"
_BACKEND_06 = "com/jozufozu/flywheel/backend/Backend"
_PARTIALS = (_PARTIAL, _PARTIAL_06)
_BUFFER_CACHES = (_BUFFER_CACHE, _BUFFER_CACHE_06)

# The pose a block added alone takes. Create turns a shaft or cog 22.5 degrees about its axis
# on every other block position so that neighbours mesh; at the origin that shows as a tilted
# shaft, while the model (and the item) is drawn straight: the position offset is left out.
_REST_POSE = {("com/simibubi/create/content/kinetics/base/KineticBlockEntityVisual",
               "rotationOffset"): 0.0,
              ("com/simibubi/create/content/kinetics/base/KineticBlockEntityRenderer",
               "getRotationOffsetForPosition"): 0.0}

# What the recorder never executes: Minecraft, its mod loaders and the libraries only the game
# provides at run time.
_FAKE = ("net/minecraft/", "com/mojang/", "net/neoforged/", "net/minecraftforge/",
         "net/fabricmc/", "org/slf4j/", "org/apache/logging/", "io/netty/",
         "it/unimi/dsi/fastutil/", "org/lwjgl/",
         # Create Fabric's port of the Forge API, nested in the mod jar
         "io/github/fabricators_of_create/porting_lib/")
# JDK classes the interpreter has no model of, stubbed like Minecraft (a renderer's jitter).
_FAKE_JDK = frozenset(("java/util/Random", "java/util/Calendar"))

_REGISTRATE = "com/tterrag/registrate/"

# Static fields holding a registry entry (`AllBlocks.SHAFT`): a stand-in that knows its id
# replaces them, so the mod's whole registration code never runs.
_ENTRY_TYPES = ("Lcom/tterrag/registrate/util/entry/", "Lnet/neoforged/neoforge/registries/Deferred",
                "Lnet/minecraftforge/registries/RegistryObject;")

# Minecraft's own ways of drawing a baked model, which a renderer of any mod may use: the
# model (or block state) and the pose they are given are recorded like a Catnip buffer.
_VANILLA_DRAWS = frozenset(("renderModel", "renderSingleBlock", "renderBatched",
                            "tesselateBlock", "tesselateWithAO", "tesselateWithoutAO"))
# Calls that draw a model's quads one by one: the parts they draw are not seen, so a recording
# with them is incomplete.
_FOREIGN_DRAWS = frozenset(("putBulkData",))
_MRL = ("net/minecraft/client/resources/model/ModelResourceLocation",)
_BAKED_MODEL = "Lnet/minecraft/client/resources/model/BakedModel;"
_MODEL_MANAGER = "net/minecraft/client/resources/model/ModelManager"

_NUMERIC = ("F", "D", "I", "J", "Z")

_FULL_BRIGHT = 0xF000F0
_NO_OVERLAY = 655360

# Libraries the renderer code needs besides the mods: (group, artifact, required).
_LIBRARIES = (("org.joml", "joml", True), ("com.google.guava", "guava", False),
              ("org.apache.commons", "commons-lang3", False))

# One renderer run: an instruction budget and a wall-clock limit (a runaway loop in exotic
# code must not freeze Blender).
_RUN_BUDGET = 40_000_000
_RUN_SECONDS = 8.0
# Ticks a block entity gets before it is drawn (_settle), and their time limit.
_SETTLE_TICKS = 20
_SETTLE_SECONDS = 3.0


class _ModelRegistry(J.JMap):
    """ModelManager's baked models by location, read through a mod's accessor: any location
    gives the stand-in of the model it names."""

    def __init__(self, it):
        super().__init__()
        self._it = it

    def get(self, key, default=None):
        m = self._it._model_of_location(key)
        return m if m.fields.get("model") or m.fields.get("state") is not None else default

    def __contains__(self, key) -> bool:
        return self.get(key) is not None


def _is_fake(cls: str) -> bool:
    return isinstance(cls, str) and (cls.startswith(_FAKE) or cls in _FAKE_JDK)


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------

@dataclass
class Part:
    """One drawn part: `kind` "model" (`ref` a model id, `create:block/mechanical_arm/base`)
    or "block" (`ref` a block state id, `create:shaft[axis=y]`), placed by `matrix` (4x4 rows,
    block units, Y up)."""
    kind: str
    ref: str
    matrix: list


@dataclass
class Recording:
    """What a block's renderer drew in one state."""
    block: str
    renderer: str
    parts: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    # The block's own model is drawn by the renderer (Create's shafts and bearings turn it):
    # the chunk does not draw it, so the static model must not be added again.
    covers_block: bool = False
    # The numbers the renderer read from the block entity (and the objects it owns), by field
    # path -> (JVM type, value): `lowerArmAngle.previousValue` -> ("F", 135.0).
    inputs: dict = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        """The renderer ran through without a failing call."""
        return not self.errors


@dataclass
class Binding:
    """The classes behind a block: its block, block entity and block-entity renderer, and the
    static factory that makes the renderer when it is registered through one
    (`WaterWheelRenderer::large`, as "owner.name(desc)")."""
    block: str = ""
    entity: str = ""
    renderer: str = ""
    factory: str = ""


# ---------------------------------------------------------------------------
# class path
# ---------------------------------------------------------------------------

def _nested_jars(zf: zipfile.ZipFile) -> list:
    return [n for n in zf.namelist() if n.endswith(".jar") and
            (n.startswith("META-INF/jarjar/") or n.startswith("META-INF/jars/"))]


class ClassPath:
    """Class bytes from a list of jars and the jars they bundle (jar-in-jar), first wins.
    Bundled jars are read into memory when a class is not found in the ones opened so far."""

    def __init__(self, jars: list):
        self.jars = [j for j in jars if j]
        self._open: list = []           # (ZipFile, names)
        self._pending: list = []        # (ZipFile, name of a bundled jar)
        self._started = False

    def _start(self) -> None:
        self._started = True
        for path in self.jars:
            try:
                zf = zipfile.ZipFile(path)
            except (OSError, zipfile.BadZipFile):
                continue
            self._open.append((zf, set(zf.namelist())))
            self._pending += [(zf, n) for n in _nested_jars(zf)]

    def read(self, cls: str) -> Optional[bytes]:
        if not self._started:
            self._start()
        arc = cls + ".class"
        for zf, names in self._open:
            if arc in names:
                try:
                    return zf.read(arc)
                except (OSError, KeyError, zipfile.BadZipFile):
                    return None
        while self._pending:
            outer, name = self._pending.pop(0)
            try:
                inner = zipfile.ZipFile(io.BytesIO(outer.read(name)))
            except (OSError, KeyError, zipfile.BadZipFile):
                continue
            names = set(inner.namelist())
            self._open.append((inner, names))
            self._pending += [(inner, n) for n in _nested_jars(inner)]
            if arc in names:
                return inner.read(arc)
        return None

    def resource(self, path: str) -> Optional[bytes]:
        """Any file of the class path (`META-INF/services/...`), first wins."""
        if not self._started:
            self._start()
        while True:
            for zf, names in self._open:
                if path in names:
                    try:
                        return zf.read(path)
                    except (OSError, KeyError, zipfile.BadZipFile):
                        return None
            if not self._pending:
                return None
            outer, name = self._pending.pop(0)
            try:
                inner = zipfile.ZipFile(io.BytesIO(outer.read(name)))
            except (OSError, KeyError, zipfile.BadZipFile):
                continue
            self._open.append((inner, set(inner.namelist())))
            self._pending += [(inner, n) for n in _nested_jars(inner)]

    def own_classes(self, jar: str) -> list:
        """(name, bytes) of every class of one jar of the path (not the jars it bundles)."""
        out = []
        try:
            with zipfile.ZipFile(jar) as zf:
                for n in zf.namelist():
                    if n.endswith(".class") and not n.startswith("META-INF/"):
                        try:
                            out.append((n[:-6], zf.read(n)))
                        except (OSError, KeyError, zipfile.BadZipFile):
                            pass
        except (OSError, zipfile.BadZipFile):
            pass
        return out

    def loader(self, cls: str) -> Optional[bytes]:
        if _is_fake(cls):
            return None
        return self.read(cls)


# ---------------------------------------------------------------------------
# matrices
# ---------------------------------------------------------------------------

_IDENTITY = [[1.0 if r == c else 0.0 for c in range(4)] for r in range(4)]


def _mul(a: list, b: list) -> list:
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)] for r in range(4)]


def place(geo: BakedGeometry, matrix: list, scale: float = 1.0 / 16.0) -> None:
    """Move baked geometry by a renderer matrix (block units) in place: vertices, normals and,
    under a mirroring matrix, the winding. Cull faces no longer apply once a part has moved."""
    k = 16.0 * scale                    # meters per block
    m = matrix
    r = [row[:3] for row in m[:3]]
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
           - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))

    def point(p):
        x, y, z = p[0] / k, p[1] / k, p[2] / k
        return tuple((m[i][0] * x + m[i][1] * y + m[i][2] * z + m[i][3]) * k for i in range(3))

    def normal(n):
        v = [r[i][0] * n[0] + r[i][1] * n[1] + r[i][2] * n[2] for i in range(3)]
        ln = math.sqrt(sum(c * c for c in v)) or 1.0
        return tuple(round(c / ln, 6) for c in v)

    for f in geo.faces:
        f.verts = [point(v) for v in f.verts]
        f.normal = normal(f.normal)
        f.cullface = None
        if det < 0:
            f.verts = f.verts[::-1]
            f.uvs = f.uvs[::-1]


# ---------------------------------------------------------------------------
# the recorder: interpreter + fake runtime + boundary
# ---------------------------------------------------------------------------

class _Abort(Exception):
    """A renderer run went over its budget: stop it altogether."""


def _ret(desc: str) -> str:
    return desc[desc.index(")") + 1:]


def _obj(cls: str, **fields) -> J.JObject:
    o = J.JObject(cls)
    o.fields.update(fields)
    return o


def _vec(cls: str, x, y, z) -> J.JObject:
    if cls == _VEC3:
        return _obj(cls, x=J.Double(float(x)), y=J.Double(float(y)), z=J.Double(float(z)))
    return _obj(cls, x=int(x), y=int(y), z=int(z))


def _dir(name: str) -> J.EnumRef:
    return J.EnumRef(_DIR, name)


# Direction: (step, axis, axis direction, 3D data value, 2D data value)
_DIRS = {"DOWN": ((0, -1, 0), "Y", "NEGATIVE", 0, -1), "UP": ((0, 1, 0), "Y", "POSITIVE", 1, -1),
         "NORTH": ((0, 0, -1), "Z", "NEGATIVE", 2, 2), "SOUTH": ((0, 0, 1), "Z", "POSITIVE", 3, 0),
         "WEST": ((-1, 0, 0), "X", "NEGATIVE", 4, 1), "EAST": ((1, 0, 0), "X", "POSITIVE", 5, 3)}
_DIR_ORDER = ("DOWN", "UP", "NORTH", "SOUTH", "WEST", "EAST")
_BY_2D = ("SOUTH", "WEST", "NORTH", "EAST")
_HORIZONTAL = ("NORTH", "EAST", "SOUTH", "WEST")
_OPPOSITE = {"DOWN": "UP", "UP": "DOWN", "NORTH": "SOUTH", "SOUTH": "NORTH", "WEST": "EAST",
             "EAST": "WEST"}
# BlockStateProperties fields named differently from their property
_PROPERTY_NAMES = {"HORIZONTAL_FACING": "facing", "FACING_HOPPER": "facing",
                   "HORIZONTAL_AXIS": "axis", "VERTICAL_DIRECTION": "vertical_direction"}
# Math.Axis constants: unit vectors
_MATH_AXES = {"XP": (1, 0, 0), "XN": (-1, 0, 0), "YP": (0, 1, 0), "YN": (0, -1, 0),
              "ZP": (0, 0, 1), "ZN": (0, 0, -1)}
_PROPS = "net/minecraft/world/level/block/state/properties/"
# Minecraft enums mods iterate or switch over, in their declaration order (values()/ordinal);
# another Minecraft enum gets ordinals in the order its constants are first seen.
_MC_ENUMS = {
    "net/minecraft/world/item/DyeColor": (
        "WHITE", "ORANGE", "MAGENTA", "LIGHT_BLUE", "YELLOW", "LIME", "PINK", "GRAY",
        "LIGHT_GRAY", "CYAN", "PURPLE", "BLUE", "BROWN", "GREEN", "RED", "BLACK"),
    _PROPS + "AttachFace": ("FLOOR", "WALL", "CEILING"),
    _PROPS + "Half": ("TOP", "BOTTOM"),
    _PROPS + "SlabType": ("TOP", "BOTTOM", "DOUBLE"),
    _PROPS + "DoubleBlockHalf": ("UPPER", "LOWER"),
    _PROPS + "BedPart": ("HEAD", "FOOT"),
    _PROPS + "ChestType": ("SINGLE", "LEFT", "RIGHT"),
    _PROPS + "DoorHingeSide": ("LEFT", "RIGHT"),
    _PROPS + "StairsShape": ("STRAIGHT", "INNER_LEFT", "INNER_RIGHT", "OUTER_LEFT",
                             "OUTER_RIGHT"),
    _PROPS + "BellAttachType": ("FLOOR", "CEILING", "SINGLE_WALL", "DOUBLE_WALL"),
    _PROPS + "RedstoneSide": ("UP", "SIDE", "NONE"),
    _PROPS + "WallSide": ("NONE", "LOW", "TALL"),
    "net/minecraft/world/level/block/Rotation": ("NONE", "CLOCKWISE_90", "CLOCKWISE_180",
                                                 "COUNTERCLOCKWISE_90"),
    "net/minecraft/world/level/block/Mirror": ("NONE", "LEFT_RIGHT", "FRONT_BACK"),
    "net/minecraft/world/level/block/RenderShape": ("INVISIBLE", "ENTITYBLOCK_ANIMATED",
                                                    "MODEL"),
    "net/minecraft/world/item/ItemDisplayContext": (
        "NONE", "THIRD_PERSON_LEFT_HAND", "THIRD_PERSON_RIGHT_HAND", "FIRST_PERSON_LEFT_HAND",
        "FIRST_PERSON_RIGHT_HAND", "HEAD", "GUI", "GROUND", "FIXED"),
    _DIR: _DIR_ORDER, _AXIS: ("X", "Y", "Z"), _AXIS_DIR: ("POSITIVE", "NEGATIVE"),
}


# The enum a vanilla property holds, by its name, where its values alone are ambiguous
# (`floor` is an AttachFace and a BellAttachType)
_PROPERTY_ENUMS = {"face": _PROPS + "AttachFace", "attachment": _PROPS + "BellAttachType",
                   "hinge": _PROPS + "DoorHingeSide", "part": _PROPS + "BedPart"}


def _guess_enum(name: str, value: str) -> Optional[str]:
    """The Minecraft enum of a property whose class the code did not tell (a vanilla block's
    static property read through a mod block), from its name and value."""
    v = value.upper()
    hint = _PROPERTY_ENUMS.get(name)
    if hint and v in _MC_ENUMS[hint]:
        return hint
    if v in _DIRS:
        return _DIR
    if value in ("x", "y", "z"):
        return _AXIS
    return next((e for e, names in _MC_ENUMS.items() if v in names), None)


class _Recorder(J.Interpreter):
    """The interpreter a block's renderer runs in (see the module docstring)."""

    def __init__(self, classpath: ClassPath, ids: dict):
        # each interpreted call takes several Python frames: keep well inside Python's limit
        super().__init__(classpath.loader, budget=_RUN_BUDGET, max_depth=64)
        self.natives = self._natives
        self.lazy_static_init = True
        self.classpath = classpath
        # Minecraft names of mapped mods (SRG, intermediary) -> Mojang's (core.mappings)
        self.remapper = None
        # has_model("ns:path") -> whether the packs hold that model (None: assume they do)
        self.has_model = None
        self._services: dict = {}
        # called with the class of a registry entry the indexes do not know yet
        self.index_owner = None
        # `owner.FIELD` of a registry entry -> "ns:id"; block class -> "ns:id"
        self.field_ids: dict = ids.get("fields", {})
        self.class_ids: dict = ids.get("classes", {})
        self.parts: list = []
        self.time = 0.0
        self.deadline = 0.0
        self.deep_soft = False
        self.block_id = ""
        self.block_class = ""
        self._buffer_cls = None
        self._seen_constants: dict = {}       # Minecraft enum -> its constants in first-seen order
        self._clinit_depth = 0
        self.init_errors: list = []
        self.home_state = None                # the block at the origin of the fake level
        self.home_entity = None
        self._pending_partial = None          # the last partial a renderer took a model of
        # while drawing: id(object the block entity owns) -> its field path, and the numbers
        # read from them (Recording.inputs)
        self.owned: dict = {}
        self.reads: dict = {}
        # model fields a mod fills when the game bakes its models (Botania's spreader core):
        # (class, field) whose filling method was run; while one runs, a Map Minecraft hands
        # out is the baked-model registry
        self._bake_hooks: set = set()
        self._baking = False
        self._real_blocks: dict = {}          # block id -> the block its static field holds

    def enum_ordinal(self, owner: str, name: str) -> int:
        known = _MC_ENUMS.get(owner)
        if known and name in known:
            return known.index(name)
        seen = self._seen_constants.setdefault(owner, [])
        if name not in seen:
            seen.append(name)
        return seen.index(name) + (len(known) if known else 0)

    def enum_values(self, owner: str) -> J.JArray:
        """values() of a Minecraft enum: its real constants when known; otherwise the ones
        seen so far, padded so a switch table sized by it has room for every case."""
        names = list(_MC_ENUMS.get(owner) or ())
        if not names:
            names = list(self._seen_constants.get(owner, ()))
            names += [f"${i}" for i in range(len(names), 64)]
        return J.JArray(f"L{owner};", [J.EnumRef(owner, n) for n in names])

    # ---- control --------------------------------------------------------------------------

    def begin(self, block_id: str, block_class: str) -> None:
        self.parts = []
        self.errors = []
        self.init_errors = []
        self.budget = _RUN_BUDGET
        self.deadline = time.monotonic() + _RUN_SECONDS
        self.block_id, self.block_class = block_id, block_class
        self.home_state = None
        self.home_entity = None
        self._pending_partial = None

    @staticmethod
    def _is_home(pos) -> bool:
        """The block's own position (the origin) in the fake level."""
        return isinstance(pos, J.JObject) and pos.cls in (_BLOCK_POS, _VEC3I) and \
            all(int(pos.fields.get(c, 0)) == 0 for c in "xyz")

    def execute(self, cf, m, args, soft=False):
        return super().execute(cf, m, args, soft or self.deep_soft)

    def _invoke_checked(self, op, ref, args, frame):
        """In a soft frame a failing call gives its type's neutral value (the base gives
        FAILED and resets the instruction budget, which would let a runaway loop run on)."""
        if not frame.soft:
            return self._invoke(op, ref, args)
        args = [self._neutral_arg() if a is J.FAILED else a for a in args]
        try:
            return self._invoke(op, ref, args)
        except (J.JavaError, J.JavaThrow, RecursionError) as e:
            if self.budget < 0:
                raise _Abort("instruction budget exhausted") from e
            self._failed(f"{ref.owner}.{ref.name}", str(e))
            return self._neutral(_ret(ref.desc))

    @staticmethod
    def _neutral_arg():
        return _obj(_OPAQUE)

    def ensure_init(self, name):
        if name not in self._init_state and name in _PRESET_STATICS:
            # JOML reads system properties and probes JDK methods by reflection: it gets what a
            # plain JVM without options has (no fastmath, no Unsafe, no fma)
            self.statics.setdefault(name, {}).update(_PRESET_STATICS[name])
            self._init_state[name] = "done"
            return
        if name not in self._init_state and self._registers(name):
            # a registry class (Create's AllBlocks, its main class holding the Registrate):
            # its initializer would build every block of the mod; the entries it holds are
            # stand-ins anyway (entry), so it is left out
            self.statics.setdefault(name, {})
            self._init_state[name] = "done"
            return
        # what fails while a class initializes (a mod's main class setting up its registries)
        # is a side effect of reaching the class, not a failure of the drawing
        before = len(self.errors)
        self._clinit_depth += 1
        try:
            super().ensure_init(name)
        finally:
            self._clinit_depth -= 1
            if len(self.errors) > before:          # the base notes a failed <clinit> there
                self.init_errors += self.errors[before:]
                del self.errors[before:]

    def _registers(self, name: str) -> bool:
        """Whether a class's static initializer registers the mod's content through Registrate
        (calls its builders, or stores a Registrate)."""
        cf = self.load(name)
        m = cf.method("<clinit>") if cf is not None else None
        if m is None or not m.code:
            return False
        try:
            for op, a, _n in decode(m.code).values():
                if 0xb6 <= op <= 0xb9 and cf.member(a).owner.startswith(_REGISTRATE):
                    return True
                if op == 0xb3 and cf.member(a).desc.endswith("Registrate;"):
                    return True
        except Exception:  # noqa: BLE001 — unreadable code: initialize as usual
            return False
        return False

    def _failed(self, where: str, message: str) -> None:
        (self.init_errors if self._clinit_depth else self.errors).append((where, message))

    # ---- neutral values ------------------------------------------------------------------------

    def _neutral(self, t: str):
        """A harmless value of a JVM type: what an unknown Minecraft call returns."""
        if t == "V":
            return None
        if t in ("F",):
            return 0.0
        if t == "D":
            return J.Double(0.0)
        if t == "J":
            return J.Long(0)
        if t in ("I", "S", "B", "C", "Z"):
            return 0
        if t.startswith("["):
            return J.JArray(t[1:], [])
        cls = t[1:-1] if t.startswith("L") else t
        if cls in ("java/util/List", "java/util/Collection", "java/lang/Iterable",
                   "java/util/ArrayList"):
            return J.JList()
        if cls in ("java/util/Set", "java/util/HashSet"):
            return J.JSet()
        if cls in ("java/util/Map", "java/util/HashMap"):
            return J.JMap()
        if cls == _OPTIONAL:
            return _obj(_OPTIONAL, value=None)
        if cls == "java/lang/String":
            return ""
        if cls == _STATE:
            return self.state("minecraft:air", {})
        if cls in (_BLOCK_POS, _VEC3I):
            return _vec(cls, 0, 0, 0)
        if cls == _VEC3:
            return _vec(_VEC3, 0, 0, 0)
        if cls == _DIR:
            return _dir("NORTH")
        if cls == _AXIS:
            return J.EnumRef(_AXIS, "Y")
        if cls in (_LEVEL, "net/minecraft/world/level/BlockGetter",
                   "net/minecraft/world/level/LevelAccessor",
                   "net/minecraft/client/multiplayer/ClientLevel"):
            return self.level()
        return _obj(_OPAQUE, type=cls)

    # ---- stand-ins --------------------------------------------------------------------------

    def state(self, block_id: str, props: dict, block_class: Optional[str] = None) -> J.JObject:
        return _obj(_STATE, id=block_id, props=dict(props), block_class=block_class)

    def level(self) -> J.JObject:
        return _obj(_LEVEL, isClientSide=1)

    def property(self, name: str, enum: Optional[str] = None, kind: str = "") -> J.JObject:
        if enum is None and not kind:
            if "facing" in name or name in ("direction", "vertical_direction"):
                enum = _DIR
            elif name in ("axis", "horizontal_axis"):
                enum = _AXIS
        return _obj(_PROPERTY, name=name, enum=enum, kind=kind)

    def block_object(self, block_id: str, block_class: Optional[str] = None) -> J.JObject:
        """A block: an instance of the mod's own class when known (its methods then run),
        else a stand-in that only knows its id."""
        if block_class is None and block_id == self.block_id:
            block_class = self.block_class
        real = self._registered_block(block_id)
        if real is not None:
            return real
        if block_class and self.load(block_class) is not None:
            return _obj(block_class, **{"$id": block_id})
        return _obj(_BLOCK, **{"$id": block_id})

    def _registered_block(self, block_id: str) -> Optional[J.JObject]:
        """The block a mod keeps in a plain static field, built by its own constructor, so the
        fields it sets are there (Botania's spreaders tell their variant by one). Only for a
        field the index knows; its class initializer runs on its own budget, and a failure
        leaves the stand-in."""
        if block_id in self._real_blocks or self._clinit_depth or self._baking:
            return self._real_blocks.get(block_id)
        self._real_blocks[block_id] = None
        fld = next((f for f, i in self.field_ids.items() if i == block_id), None)
        if not fld:
            return None
        owner, name = fld.rsplit(".", 1)
        cf = self.load(owner)
        f = cf.fields.get(name) if cf is not None else None
        if f is None or not (f.flags & 0x08) or not f.desc.startswith("L") or \
                f.desc.startswith(_ENTRY_TYPES):
            return None
        budget, left = self.budget, self.deadline - time.monotonic()
        self.budget, self.deadline = _RUN_BUDGET, time.monotonic() + _SETTLE_SECONDS
        try:
            v = J.Interpreter._getstatic(self, MemberRef(owner, name, f.desc))
        except (J.JavaError, J.JavaThrow, RecursionError, _Abort):
            v = None
        finally:
            self.budget, self.deadline = budget, time.monotonic() + max(left, 0.0)
        if isinstance(v, J.JObject) and not _is_fake(v.cls) and not v.cls.startswith("mcmax/"):
            v.fields.setdefault("$id", block_id)
            self._real_blocks[block_id] = v
        return self._real_blocks[block_id]

    def load(self, name):
        """A class file, its Minecraft names translated to Mojang's for a mapped mod."""
        if name in self._classes:
            return self._classes[name]
        cf = super().load(name)
        if cf is not None and self.remapper is not None:
            self.remapper.apply(cf)
        return cf

    def _class_of(self, block_id: str) -> Optional[str]:
        return next((c for c, i in self.class_ids.items() if i == block_id), None)

    def entry(self, owner: str, name: str) -> J.JObject:
        key = f"{owner}.{name}"
        if key not in self.field_ids and self.index_owner is not None:
            self.index_owner(owner)       # an entry of another mod (Create's shaft in an add-on)
        return _obj(_ENTRY, owner=owner, name=name, id=self.field_ids.get(key))

    # ---- JOML ------------------------------------------------------------------------------

    def joml(self, owner: str, name: str, desc: str, args: list):
        op = 0xb7 if name == "<init>" else 0xb6
        return self._invoke(op, MemberRef(owner, name, desc), args)

    def new_joml(self, cls: str, copy_of=None):
        o = self._new(cls)
        if copy_of is None:
            self.joml(cls, "<init>", "()V", [o])
        else:
            c = cls.replace("org/joml/", "Lorg/joml/") + "c;"
            self.joml(cls, "<init>", f"({c})V", [o, copy_of])
        return o

    def matrix(self, m) -> list:
        """A JOML Matrix4f as 4x4 rows."""
        if not isinstance(m, J.JObject):
            return [row[:] for row in _IDENTITY]
        return [[float(m.fields.get(f"m{c}{r}", 1.0 if r == c else 0.0)) for c in range(4)]
                for r in range(4)]

    def quaternion(self, x: float, y: float, z: float, angle: float):
        q = self.new_joml("org/joml/Quaternionf")
        return self.joml("org/joml/Quaternionf", "rotationAxis", "(FFFF)Lorg/joml/Quaternionf;",
                         [q, J.f32(angle), J.f32(x), J.f32(y), J.f32(z)])

    # ---- PoseStack (emulated on top of interpreted JOML) ---------------------------------------

    def new_pose(self, src=None) -> J.JObject:
        pose = self.new_joml("org/joml/Matrix4f", src.fields["pose"] if src else None)
        normal = self.new_joml("org/joml/Matrix3f", src.fields["normal"] if src else None)
        return _obj(_POSE, pose=pose, normal=normal)

    def new_pose_stack(self) -> J.JObject:
        return _obj(_POSE_STACK, stack=[self.new_pose()])

    def _pose_stack(self, name: str, ps: J.JObject, args: list, desc: str):
        stack = ps.fields.setdefault("stack", [])
        if not stack:
            stack.append(self.new_pose())
        top = stack[-1]
        m4, m3 = "org/joml/Matrix4f", "org/joml/Matrix3f"
        if name == "pushPose":
            stack.append(self.new_pose(top))
        elif name == "popPose":
            if len(stack) > 1:
                stack.pop()
        elif name == "last":
            return top
        elif name == "translate":
            if len(args) == 1 and isinstance(args[0], J.JObject):      # translate(Vec3)
                v = args[0].fields
                args = [v.get("x", 0.0), v.get("y", 0.0), v.get("z", 0.0)]
            self.joml(m4, "translate", "(FFF)Lorg/joml/Matrix4f;",
                      [top.fields["pose"]] + [J.f32(float(a)) for a in args])
        elif name == "scale":
            self.joml(m4, "scale", "(FFF)Lorg/joml/Matrix4f;",
                      [top.fields["pose"]] + [J.f32(float(a)) for a in args])
        elif name in ("mulPose", "mulPoseMatrix"):
            arg = args[0]
            if isinstance(arg, J.JObject) and arg.cls.startswith("org/joml/Quaternion"):
                self.joml(m4, "rotate", "(Lorg/joml/Quaternionfc;)Lorg/joml/Matrix4f;",
                          [top.fields["pose"], arg])
                self.joml(m3, "rotate", "(Lorg/joml/Quaternionfc;)Lorg/joml/Matrix3f;",
                          [top.fields["normal"], arg])
            elif isinstance(arg, J.JObject):
                self.joml(m4, "mul", "(Lorg/joml/Matrix4fc;)Lorg/joml/Matrix4f;",
                          [top.fields["pose"], arg])
        elif name == "rotateAround":
            q, x, y, z = args
            self.joml(m4, "rotateAround", "(Lorg/joml/Quaternionfc;FFF)Lorg/joml/Matrix4f;",
                      [top.fields["pose"], q, J.f32(x), J.f32(y), J.f32(z)])
            self.joml(m3, "rotate", "(Lorg/joml/Quaternionfc;)Lorg/joml/Matrix3f;",
                      [top.fields["normal"], q])
        elif name == "setIdentity":
            self.joml(m4, "identity", "()Lorg/joml/Matrix4f;", [top.fields["pose"]])
            self.joml(m3, "identity", "()Lorg/joml/Matrix3f;", [top.fields["normal"]])
        elif name in ("clear", "isEmpty"):
            return 1 if len(stack) == 1 else 0
        else:
            return self._neutral(_ret(desc))
        return None

    # ---- the fake Minecraft runtime ---------------------------------------------------------

    def _fake_static(self, ref: MemberRef, args: list):
        o, n, desc = ref.owner, ref.name, ref.desc
        if o in (_DIR, _AXIS, _AXIS_DIR, _PLANE):
            r = self._direction(o, n, None, args)
            if r is not J.NOT_HANDLED:
                return r
        elif o in _MRL:
            rl = args[0] if args else None
            rid = f"{rl.fields['namespace']}:{rl.fields['path']}" \
                if isinstance(rl, J.JObject) and "namespace" in rl.fields else J.java_str(rl)
            variant = J.java_str(args[1]) if len(args) > 1 else \
                ("standalone" if n == "standalone" else "")
            return _obj(_MRL[0], id=rid, variant=variant)
        elif o in _IDS:
            if n == "fromNamespaceAndPath" or (n in ("tryBuild", "of") and len(args) == 2):
                return J._identifier(J.java_str(args[0]), J.java_str(args[1]))
            if n == "withDefaultNamespace":
                return J._identifier("minecraft", J.java_str(args[0]))
            if n in ("parse", "tryParse", "of", "bySeparator"):
                return J._identifier_parse(self, J.java_str(args[0]))
        elif o.startswith(_PROPERTIES_PKG) and n == "create" and args:
            name = J.java_str(args[0])
            if "Boolean" in o:
                return self.property(name, kind="bool")
            if "Integer" in o:
                return self.property(name, kind="int")
            if "Direction" in o:
                return self.property(name, _DIR)
            enum = args[1].name if len(args) > 1 and isinstance(args[1], J.ClassRef) else None
            return self.property(name, enum)
        elif o == _MTH:
            r = _mth(n, desc, args)
            if r is not J.NOT_HANDLED:
                return r
        elif o in (_VEC3, _BLOCK_POS, _VEC3I):
            if n in ("atCenterOf", "atBottomCenterOf", "atLowerCornerOf", "atLowerCornerWithOffset"):
                v = args[0].fields if isinstance(args[0], J.JObject) else {}
                x, y, z = (float(v.get(c, 0)) for c in "xyz")
                if n == "atCenterOf":
                    x, y, z = x + 0.5, y + 0.5, z + 0.5
                elif n == "atBottomCenterOf":
                    x, z = x + 0.5, z + 0.5
                elif n == "atLowerCornerWithOffset":
                    x, y, z = x + args[1], y + args[2], z + args[3]
                return _vec(_VEC3, x, y, z)
            if n == "containing":
                return _vec(_BLOCK_POS, *(math.floor(float(a)) for a in args[:3]))
        elif o == _REGISTRY and n in ("register", "registerForHolder") and args:
            return args[-1]
        elif o == _RENDER_TYPE:
            if n == "chunkBufferLayers":
                return J.JList([J.EnumRef(o, x) for x in _CHUNK_LAYERS])
            if n in _CHUNK_LAYER_METHODS:
                return J.EnumRef(o, _CHUNK_LAYER_METHODS[n])
        if n == "values" and _ret(desc) == f"[L{o};":
            return self.enum_values(o)
        if n == "valueOf" and _ret(desc) == f"L{o};" and args:
            return J.EnumRef(o, J.java_str(args[-1]))
        return self._neutral(_ret(desc))

    def _fake_static_field(self, ref: MemberRef):
        o, n, desc = ref.owner, ref.name, ref.desc
        if o == _STATE_PROPERTIES:
            return self.property(_PROPERTY_NAMES.get(n, n.lower()))
        if o == _MATH_AXIS and n in _MATH_AXES:
            return _obj(_MATH_AXIS, axis=_MATH_AXES[n])
        if o in (_VEC3, _BLOCK_POS, _VEC3I) and n == "ZERO":
            return _vec(o, 0, 0, 0)
        if o == "net/minecraft/world/level/block/Blocks":
            return _obj(_BLOCK, **{"$id": "minecraft:" + n.lower()})
        if desc == f"L{o};":                  # an enum constant (Direction.UP, RenderShape.MODEL)
            return J.EnumRef(o, n)
        if desc.endswith("Property;"):        # a vanilla block's own property (BellBlock.FACING)
            return self.property(_PROPERTY_NAMES.get(n, n.lower()))
        if desc.endswith("/distmarker/Dist;"):  # FMLEnvironment.dist: the renderer is client code
            return J.EnumRef(desc[1:-1], "CLIENT")
        return self._neutral(desc)

    def _direction(self, owner: str, n: str, recv, args: list):
        """Direction, Direction.Axis, AxisDirection and Plane, as EnumRefs."""
        if owner == _DIR or (isinstance(recv, J.EnumRef) and recv.owner == _DIR):
            if recv is None:
                if n == "values":
                    return J.JArray(f"L{_DIR};", [_dir(x) for x in _DIR_ORDER])
                if n in ("get", "fromAxisAndDirection") and len(args) == 2:
                    a, b = args
                    if isinstance(a, J.EnumRef) and isinstance(b, J.EnumRef):
                        axis, sign = (b, a) if a.owner == _AXIS_DIR else (a, b)
                        return _dir(next(k for k, v in _DIRS.items()
                                         if v[1] == axis.name and v[2] == sign.name))
                if n == "from3DDataValue":
                    return _dir(_DIR_ORDER[int(args[0]) % 6])
                if n == "from2DDataValue":
                    return _dir(_BY_2D[int(args[0]) % 4])
                if n == "fromYRot":
                    return _dir(_BY_2D[int(math.floor(float(args[0]) / 90.0 + 0.5)) & 3])
                if n == "getNearest" and len(args) >= 3:
                    v = [float(a) for a in args[:3]]
                    best = max(_DIR_ORDER, key=lambda d: sum(s * c for s, c in zip(_DIRS[d][0], v)))
                    return _dir(best)
                if n == "byName":
                    s = J.java_str(args[0]).upper()
                    return _dir(s) if s in _DIRS else None
                return J.NOT_HANDLED
            if not isinstance(recv, J.EnumRef) or recv.name not in _DIRS:
                return J.NOT_HANDLED
            step, axis, sign, d3, d2 = _DIRS[recv.name]
            if n == "getAxis":
                return J.EnumRef(_AXIS, axis)
            if n == "getAxisDirection":
                return J.EnumRef(_AXIS_DIR, sign)
            if n in ("getStepX", "getStepY", "getStepZ"):
                return step["XYZ".index(n[-1])]
            if n == "getOpposite":
                return _dir(_OPPOSITE[recv.name])
            if n in ("ordinal", "get3DDataValue"):
                return d3
            if n == "get2DDataValue":
                return d2
            if n == "toYRot":
                return float((d2 & 3) * 90)
            if n in ("getNormal", "getUnitVec3i"):
                return _vec(_VEC3I, *step)
            if n == "getUnitVec3":
                return _vec(_VEC3, *step)
            if n == "step":
                v = self._new("org/joml/Vector3f")
                self.joml("org/joml/Vector3f", "<init>", "(FFF)V",
                          [v] + [float(c) for c in step])
                return v
            if n == "getRotation":       # as Direction.getRotation builds it
                xyz = {"DOWN": (math.pi, 0, 0), "UP": (0, 0, 0),
                       "NORTH": (math.pi / 2, 0, math.pi), "SOUTH": (math.pi / 2, 0, 0),
                       "WEST": (math.pi / 2, 0, math.pi / 2),
                       "EAST": (math.pi / 2, 0, -math.pi / 2)}[recv.name]
                q = self.new_joml("org/joml/Quaternionf")
                return self.joml("org/joml/Quaternionf", "rotationXYZ",
                                 "(FFF)Lorg/joml/Quaternionf;", [q] + [J.f32(c) for c in xyz])
            if n in ("getClockWise", "getCounterClockWise") and recv.name in _HORIZONTAL:
                i = _HORIZONTAL.index(recv.name)
                return _dir(_HORIZONTAL[(i + (1 if n == "getClockWise" else -1)) % 4])
            if n in ("getName", "getSerializedName", "toString"):
                return recv.name.lower()
            if n == "name":
                return recv.name
            if n == "isFacingAngle":
                return 0
            return J.NOT_HANDLED
        if owner == _AXIS or (isinstance(recv, J.EnumRef) and recv.owner == _AXIS):
            if recv is None:
                if n == "values":
                    return J.JArray(f"L{_AXIS};", [J.EnumRef(_AXIS, x) for x in "XYZ"])
                return J.NOT_HANDLED
            name = recv.name if isinstance(recv, J.EnumRef) else "Y"
            if n == "isVertical":
                return 1 if name == "Y" else 0
            if n == "isHorizontal":
                return 0 if name == "Y" else 1
            if n == "ordinal":
                return "XYZ".index(name) if name in "XYZ" else 0
            if n == "choose":
                return args["XYZ".index(name)]
            if n in ("getName", "getSerializedName", "toString"):
                return name.lower()
            if n == "name":
                return name
            if n in ("getPositive", "getNegative"):
                sign = "POSITIVE" if n == "getPositive" else "NEGATIVE"
                return _dir(next(k for k, v in _DIRS.items() if v[1] == name and v[2] == sign))
            return J.NOT_HANDLED
        if owner == _AXIS_DIR or (isinstance(recv, J.EnumRef) and recv.owner == _AXIS_DIR):
            if recv is None:
                return J.NOT_HANDLED
            pos = recv.name == "POSITIVE"
            if n == "getStep":
                return 1 if pos else -1
            if n == "opposite":
                return J.EnumRef(_AXIS_DIR, "NEGATIVE" if pos else "POSITIVE")
            if n == "ordinal":
                return 0 if pos else 1
            return J.NOT_HANDLED
        if owner == _PLANE or (isinstance(recv, J.EnumRef) and recv.owner == _PLANE):
            if recv is None:
                return J.NOT_HANDLED
            dirs = _HORIZONTAL if recv.name == "HORIZONTAL" else ("UP", "DOWN")
            if n == "iterator":
                return J.JIterator([_dir(x) for x in dirs])
            if n in ("stream", "faces"):
                return J.JList([_dir(x) for x in dirs]) if n == "faces" else \
                    J.JStream([_dir(x) for x in dirs])
            return J.NOT_HANDLED
        return J.NOT_HANDLED

    def _state_value(self, state: J.JObject, prop):
        if isinstance(prop, J.EnumRef):
            prop = self.property(prop.name.lower())
        if not (isinstance(prop, J.JObject) and "name" in prop.fields):
            return None
        name, enum, kind = prop.fields["name"], prop.fields.get("enum"), prop.fields.get("kind")
        v = state.fields["props"].get(name)
        if v is None:               # not given: a neutral value of the property's kind
            if enum == _DIR:
                return _dir("NORTH")
            if enum == _AXIS:
                return J.EnumRef(_AXIS, "Y")
            if enum:
                consts = self._enum_constants(enum)
                return consts[0] if consts else None
            return 0
        if kind == "bool" or v in ("true", "false"):
            return 1 if v == "true" else 0
        if kind == "int" or re.fullmatch(r"-?\d+", v):
            return int(v)
        if enum is None:
            enum = _guess_enum(name, v)
        if enum in (_DIR, _AXIS) or (enum and _is_fake(enum)):
            return J.EnumRef(enum, v.upper())
        if enum:
            for c in self._enum_constants(enum):
                cname = c.fields.get("$name") if isinstance(c, J.JObject) else \
                    getattr(c, "name", None)
                if isinstance(cname, str) and cname.lower() == v:
                    return c
            consts = self._enum_constants(enum)
            return consts[0] if consts else None
        return J.EnumRef("mcmax/Enum", v.upper())

    def _enum_constants(self, enum: str) -> list:
        cf = self.load(enum)
        if cf is None:
            return []
        return [self._getstatic(MemberRef(enum, k, f"L{enum};"))
                for k, f in cf.fields.items() if f.flags & ACC_ENUM]

    @staticmethod
    def _value_name(v) -> str:
        if isinstance(v, J.EnumRef):
            return v.name.lower()
        if isinstance(v, J.JObject) and "$name" in v.fields:
            return str(v.fields["$name"]).lower()
        if isinstance(v, bool) or v in (0, 1):
            return "true" if v else "false"
        return J.java_str(v)

    def _block_state(self, n: str, st: J.JObject, args: list, desc: str):
        props = st.fields["props"]
        if n == "getValue":
            return self._state_value(st, args[0])
        if n == "getOptionalValue":
            return _obj(_OPTIONAL, value=self._state_value(st, args[0]))
        if n == "hasProperty":
            p = args[0]
            return 1 if isinstance(p, J.JObject) and p.fields.get("name") in props else 0
        if n in ("setValue", "trySetValue"):
            p, v = args[0], args[1]
            name = p.fields.get("name") if isinstance(p, J.JObject) else None
            new = dict(props)
            if name:
                new[name] = "true" if (p.fields.get("kind") == "bool" and v == 1) else \
                    "false" if (p.fields.get("kind") == "bool" and v == 0) else self._value_name(v)
            return self.state(st.fields["id"], new, st.fields.get("block_class"))
        if n == "getBlock":
            return self.block_object(st.fields["id"], st.fields.get("block_class"))
        if n == "is":
            other = args[0] if args else None
            oid = other.fields.get("$id") if isinstance(other, J.JObject) else None
            if isinstance(other, J.JObject) and other.cls == _ENTRY:
                oid = other.fields.get("id")
            return 1 if oid and oid == st.fields["id"] else 0
        if n == "isAir":
            return 1 if st.fields["id"] in ("minecraft:air", "minecraft:cave_air") else 0
        if n == "getRenderShape":
            return J.EnumRef(_RENDER_SHAPE, "MODEL")
        return self._neutral(_ret(desc))

    def _vector(self, n: str, v: J.JObject, args: list, desc: str):
        f = v.fields
        x, y, z = f.get("x", 0), f.get("y", 0), f.get("z", 0)
        cls = v.cls
        if n in ("getX", "getY", "getZ"):
            return int(f.get(n[-1].lower(), 0))
        if n in ("x", "y", "z"):
            return J.Double(float(f.get(n, 0.0)))
        if cls == _VEC3:
            def other(a):
                return (float(a.fields.get("x", 0)), float(a.fields.get("y", 0)),
                        float(a.fields.get("z", 0))) if isinstance(a, J.JObject) else (0, 0, 0)
            if n in ("add", "subtract", "multiply"):
                o = other(args[0]) if len(args) == 1 else tuple(float(a) for a in args)
                s = -1.0 if n == "subtract" else 1.0
                if n == "multiply":
                    return _vec(_VEC3, x * o[0], y * o[1], z * o[2])
                return _vec(_VEC3, x + s * o[0], y + s * o[1], z + s * o[2])
            if n == "scale":
                k = float(args[0])
                return _vec(_VEC3, x * k, y * k, z * k)
            if n in ("length", "lengthSqr"):
                ln2 = x * x + y * y + z * z
                return J.Double(ln2 if n == "lengthSqr" else math.sqrt(ln2))
            if n == "normalize":
                ln = math.sqrt(x * x + y * y + z * z)
                return _vec(_VEC3, x / ln, y / ln, z / ln) if ln > 1e-4 else _vec(_VEC3, 0, 0, 0)
            if n == "reverse":
                return _vec(_VEC3, -x, -y, -z)
            if n in ("xRot", "yRot", "zRot"):
                a = float(args[0])
                c, s = math.cos(a), math.sin(a)
                if n == "xRot":
                    return _vec(_VEC3, x, y * c + z * s, z * c - y * s)
                if n == "yRot":
                    return _vec(_VEC3, x * c + z * s, y, z * c - x * s)
                return _vec(_VEC3, x * c + y * s, y * c - x * s, z)
            if n == "dot":
                o = other(args[0])
                return J.Double(x * o[0] + y * o[1] + z * o[2])
            if n == "lerp":
                o, t = other(args[0]), float(args[1])
                return _vec(_VEC3, x + (o[0] - x) * t, y + (o[1] - y) * t, z + (o[2] - z) * t)
            if n == "toVector3f":
                out = self._new("org/joml/Vector3f")
                self.joml("org/joml/Vector3f", "<init>", "(FFF)V",
                          [out, J.f32(x), J.f32(y), J.f32(z)])
                return out
            return self._neutral(_ret(desc))
        # Vec3i / BlockPos
        if n in ("above", "below", "north", "south", "east", "west"):
            k = int(args[0]) if args else 1
            step = _DIRS[{"above": "UP", "below": "DOWN"}.get(n, n.upper())][0]
            return _vec(cls, x + step[0] * k, y + step[1] * k, z + step[2] * k)
        if n == "relative" and args and isinstance(args[0], J.EnumRef) and args[0].name in _DIRS:
            k = int(args[1]) if len(args) > 1 else 1
            step = _DIRS[args[0].name][0]
            return _vec(cls, x + step[0] * k, y + step[1] * k, z + step[2] * k)
        if n == "offset":
            if len(args) == 1 and isinstance(args[0], J.JObject):
                a = args[0].fields
                return _vec(cls, x + a.get("x", 0), y + a.get("y", 0), z + a.get("z", 0))
            if len(args) == 3:
                return _vec(cls, x + int(args[0]), y + int(args[1]), z + int(args[2]))
        if n == "getCenter":
            return _vec(_VEC3, x + 0.5, y + 0.5, z + 0.5)
        if n in ("immutable", "mutable"):
            return v
        return self._neutral(_ret(desc))

    def _vanilla_draw(self, args: list, desc: str = "") -> None:
        """BlockRenderDispatcher.renderSingleBlock / ModelBlockRenderer.renderModel and their
        kin: the model or block state they are given, placed by the pose they are given. With
        a model parameter, that model is what is drawn (the state only lights it): a model the
        recorder cannot name leaves the recording incomplete instead of drawing the block."""
        params = parse_method_desc(desc)[0] if desc else []
        pose = next((a for a in args if isinstance(a, J.JObject)
                     and a.cls in (_POSE_STACK, _POSE)), None)
        state = next((a for a in args if isinstance(a, J.JObject) and a.cls == _STATE), None)
        has_model = _BAKED_MODEL in params and len(params) == len(args)
        if has_model:
            model = args[params.index(_BAKED_MODEL)]
            model = model if isinstance(model, J.JObject) and model.cls == _BAKED else None
        else:
            model = next((a for a in args if isinstance(a, J.JObject) and a.cls == _BAKED), None)
        if model is not None and model.fields.get("model"):
            part = ("model", model.fields["model"])
        elif model is not None and model.fields.get("state") is not None:
            part = ("block", self._state_ref(model.fields["state"]))
        elif state is not None and not has_model:
            part = ("block", self._state_ref(state))
        else:
            self.errors.append(("vanilla draw", "a model the recorder cannot name"))
            return
        if pose is not None and pose.cls == _POSE_STACK and pose.fields.get("stack"):
            pose = pose.fields["stack"][-1]
        m = self.matrix(pose.fields.get("pose") if pose is not None else None)
        kind, ref = part
        if kind == "block" and ref.split("[", 1)[0] in ("minecraft:air", "minecraft:cave_air"):
            return
        self.parts.append(Part(kind, ref, [[round(v, 6) for v in row] for row in m]))

    @staticmethod
    def _location_id(rl) -> Optional[str]:
        """"ns:path" of a ResourceLocation stand-in (or a string), else None."""
        if isinstance(rl, J.JObject) and "namespace" in rl.fields:
            return f"{rl.fields['namespace']}:{rl.fields.get('path', '')}"
        return rl if isinstance(rl, str) and rl else None

    @staticmethod
    def _state_ref(st: J.JObject) -> str:
        props = st.fields.get("props") or {}
        return st.fields["id"] + ("[" + ",".join(f"{k}={v}" for k, v in sorted(
            props.items())) + "]" if props else "")

    def _model_of_location(self, loc):
        """A baked-model stand-in for a model location: a standalone model id, or a block
        state when the location names a blockstate variant (`id#facing=north`)."""
        if isinstance(loc, J.JObject) and loc.cls in _MRL:
            rl, variant = loc.fields.get("id"), loc.fields.get("variant", "")
        elif isinstance(loc, J.JObject) and "namespace" in loc.fields:
            rl, variant = f"{loc.fields['namespace']}:{loc.fields['path']}", ""
        elif isinstance(loc, str) and loc:
            rl, _, variant = loc.partition("#")
            rl = rl if ":" in rl else "minecraft:" + rl
        else:
            return _obj(_BAKED, model=None)
        if variant and variant not in ("standalone", "inventory") and rl:
            props = dict(kv.split("=", 1) for kv in variant.split(",") if "=" in kv)
            return _obj(_BAKED, state=self.state(rl, props))
        # a location naming no model gets the missing model, as in the game
        exists = rl and (self.has_model is None or self.has_model(rl))
        return _obj(_BAKED, model=rl if exists else None)

    def _fake_call(self, ref: MemberRef, recv, args: list):
        """A virtual call on a fake object: an EnumRef of Minecraft or a stand-in."""
        n, desc = ref.name, ref.desc
        if isinstance(recv, J.JObject) and recv.cls == _OPAQUE \
                and recv.fields.get("type") == _MODEL_MANAGER and _ret(desc) == "Ljava/util/Map;":
            return _ModelRegistry(self)          # its baked models by location (an accessor)
        if n in _VANILLA_DRAWS:
            self._vanilla_draw(args, desc)
            return self._neutral(_ret(desc))
        if self._baking and _ret(desc) == "Ljava/util/Map;":
            return _ModelRegistry(self)          # the models of a bake event
        if n in _FOREIGN_DRAWS:
            self.errors.append((f"{ref.owner}.{n}", "draws a model the recorder cannot place"))
        if n in ("getModel", "getStandaloneModel") and args and _ret(desc).endswith("Model;"):
            return self._model_of_location(args[0])
        if n == "getBlockModel" and args and isinstance(args[0], J.JObject) \
                and args[0].cls == _STATE:
            return _obj(_BAKED, state=args[0])
        if n == "getRenderTypes" and isinstance(recv, J.JObject) and recv.cls == _BAKED:
            # the layers a model draws in (Forge's ChunkRenderTypeSet): the solid one, so a
            # renderer that picks the layer to draw a part in finds it
            return J.JList([J.EnumRef(_RENDER_TYPE, "SOLID")])
        if isinstance(recv, J.EnumRef):
            r = self._direction(recv.owner, n, recv, args)
            if r is not J.NOT_HANDLED:
                return r
            if n == "ordinal":
                return self.enum_ordinal(recv.owner, recv.name)
            if n == "compareTo" and args and isinstance(args[0], J.EnumRef):
                a = self.enum_ordinal(recv.owner, recv.name)
                b = self.enum_ordinal(args[0].owner, args[0].name)
                return (a > b) - (a < b)
            if n in ("name", "toString"):
                return recv.name
            if n == "getSerializedName":
                return recv.name.lower()
            if n in ("isClient", "isDedicatedServer"):     # Dist
                return 1 if (recv.name == "CLIENT") == (n == "isClient") else 0
            if n == "equals":
                return 1 if recv == args[0] else 0
            if n == "hashCode":
                return J.java_hash(recv.name)
            return self._neutral(_ret(desc))
        cls = recv.cls
        if n == "equals" and args:
            return 1 if recv is args[0] else 0
        if n == "hashCode":
            return J.i32(id(recv))
        if cls == _STATE:
            return self._block_state(n, recv, args, desc)
        if cls == _POSE_STACK:
            return self._pose_stack(n, recv, args, desc)
        if cls == _POSE:
            if n == "pose":
                return recv.fields["pose"]
            if n == "normal":
                return recv.fields["normal"]
            if n == "copy":
                return self.new_pose(recv)
            return self._neutral(_ret(desc))
        if cls == _MATH_AXIS:
            if n in ("rotationDegrees", "rotation"):
                a = float(args[0])
                rad = math.radians(a) if n == "rotationDegrees" else a
                return self.quaternion(*recv.fields["axis"], rad)
            return self._neutral(_ret(desc))
        if cls in (_VEC3, _VEC3I, _BLOCK_POS):
            return self._vector(n, recv, args, desc)
        if cls in _IDS:
            f = recv.fields
            if n == "getPath":
                return f.get("path", "")
            if n == "getNamespace":
                return f.get("namespace", "minecraft")
            if n == "toString":
                return f"{f.get('namespace', 'minecraft')}:{f.get('path', '')}"
            if n in ("withPrefix", "withSuffix"):
                p = J.java_str(args[0])
                path = p + f.get("path", "") if n == "withPrefix" else f.get("path", "") + p
                return J._identifier(f.get("namespace", "minecraft"), path)
            if n == "withPath" and isinstance(args[0], str):
                return J._identifier(f.get("namespace", "minecraft"), args[0])
            return self._neutral(_ret(desc))
        if cls == _PROPERTY:
            if n == "getName":
                return recv.fields.get("name", "")
            return self._neutral(_ret(desc))
        if cls == _LEVEL:
            home = self._is_home(args[0]) if args else False
            if n == "getBlockState":
                return self.home_state if home and self.home_state is not None else \
                    self.state("minecraft:air", {})
            if n == "getBlockEntity":
                return self.home_entity if home else None
            if n == "isClientSide":
                return 1
            return self._neutral(_ret(desc))
        if cls == _BLOCK:
            if n == "defaultBlockState":
                return self.state(recv.fields.get("$id") or "minecraft:air", {})
            return self._neutral(_ret(desc))
        if cls == _ENTRY:
            return self._entry_call(n, recv, args, desc)
        if cls == _OPTIONAL:
            v = recv.fields.get("value")
            if n == "isPresent":
                return 0 if v is None else 1
            if n == "isEmpty":
                return 1 if v is None else 0
            if n in ("get", "orElseThrow"):
                return v
            if n == "orElse":
                return args[0] if v is None else v
            fn = args[0] if args and isinstance(args[0], J.Lambda) else None
            if n == "orElseGet":
                return self._call_lambda(fn, []) if v is None and fn else v
            if n == "ifPresent":
                if v is not None and fn:
                    self._call_lambda(fn, [v])
                return None
            if n == "map":
                return _obj(_OPTIONAL, value=self._call_lambda(fn, [v]) if v is not None and fn
                            else None)
            return self._neutral(_ret(desc))
        if n == "isEmpty":
            return 1
        return self._neutral(_ret(desc))

    def _entry_call(self, n: str, e: J.JObject, args: list, desc: str):
        """A registry entry: a block's when its field is known, else nothing in particular."""
        bid = e.fields.get("id")
        if bid is None:
            return 1 if n == "isBound" else self._neutral(_ret(desc))
        if n in ("get", "value", "getEntry"):
            return self.block_object(bid, self._class_of(bid))
        if n in ("getDefaultState", "defaultState", "defaultBlockState"):
            return self.state(bid, {}, self._class_of(bid))
        if n in ("has", "is"):
            o = args[0] if args else None
            oid = o.fields.get("id") or o.fields.get("$id") if isinstance(o, J.JObject) else None
            return 1 if oid == bid else 0
        if n in ("getId", "getKey"):
            return J._identifier_parse(self, bid)
        if n == "isBound":
            return 1
        return self._neutral(_ret(desc))

    # ---- methods a mod class inherits from Minecraft ---------------------------------------

    def _top_fake(self, cls: str) -> Optional[str]:
        for _ in range(40):
            if not cls:
                return None
            if _is_fake(cls):
                return cls
            cf = self.load(cls)
            if cf is None:
                return None
            cls = cf.super_name
        return None

    def _inherited(self, ref: MemberRef, recv: J.JObject, args: list, base: str):
        n = ref.name
        f = recv.fields
        if base.startswith("net/minecraft/world/level/block/entity/"):
            if n == "<init>":           # BlockEntity(type, pos, state)
                for a in args:
                    if isinstance(a, J.JObject) and a.cls == _STATE:
                        f["blockState"] = a
                    elif isinstance(a, J.JObject) and a.cls == _BLOCK_POS:
                        f["worldPosition"] = a
                return None
            if n == "getBlockState":
                return f.get("blockState") or self.state(self.block_id, {})
            if n == "getLevel":
                return f.get("level") or self.level()
            if n == "hasLevel":
                return 1
            if n == "getBlockPos":
                return f.get("worldPosition") or _vec(_BLOCK_POS, 0, 0, 0)
            if n == "isRemoved":
                return 0
        elif base.startswith("net/minecraft/world/level/block/"):
            if n == "defaultBlockState":
                bid = f.get("$id") or self.class_ids.get(recv.cls) or self.block_id
                return self.state(bid, {}, recv.cls)
            if n == "getRenderShape":
                return J.EnumRef(_RENDER_SHAPE, "MODEL")
        if n == "<init>":
            return None
        return self._neutral(_ret(ref.desc))

    # ---- interpreter hooks ----------------------------------------------------------------

    def _boundary(self, op: int, ref: MemberRef, args: list):
        """The rendering library's entry points (Flywheel 1 / Catnip)."""
        o, n = ref.owner, ref.name
        recv = args[0] if op != 0xb8 and args else None
        if (o, n) in _REST_POSE:
            return _REST_POSE[(o, n)]
        if o in _PARTIALS:
            if n == "of" and op == 0xb8:
                a = args[0]
                if isinstance(a, J.JObject) and "namespace" in a.fields:
                    mid = f"{a.fields['namespace']}:{a.fields['path']}"
                else:
                    mid = J.java_str(a)
                return _obj(_PARTIAL, modelLocation=J._identifier_parse(self, mid), model=mid)
            if n == "get" and isinstance(recv, J.JObject):
                mid = recv.fields.get("model") or self._location_id(
                    recv.fields.get("modelLocation"))
                self._pending_partial = mid
                return _obj(_BAKED, model=mid)
            if n == "modelLocation" and isinstance(recv, J.JObject):
                return recv.fields.get("modelLocation")
        elif o == _BUFFER_FACTORY:
            if n == "getInstance":
                return _obj(_BUFFER_FACTORY)
            if n == "createForBlock":
                return self._new_buffer(args[1:])
        elif o == _MODEL_HELPER_06 and n == "standardModelRender":
            return self._new_buffer(args, _BUFFER_06)
        elif o == _BACKEND_06 and n in ("canUseInstancing", "isOn", "isFlywheelWorld"):
            return 0
        elif o in _BUFFER_CACHES and n == "get" and args:
            fn = args[-1]
            if isinstance(fn, J.Lambda):
                return self._call_lambda(fn, [])
            return self._invoke(0xb9, MemberRef("java/util/concurrent/Callable", "call",
                                                "()Ljava/lang/Object;"), [fn])
        elif o in _BUFFER_CACHES and n == "getInstance":
            return _obj(o)
        elif n == "renderInto" and isinstance(recv, J.JObject) and "$part" in recv.fields:
            self._record(recv, args[1] if len(args) > 1 else None)
            return None
        elif o == _VISUALIZATION and n == "supportsVisualization":
            return 0
        elif o == _FLW_LINK and n == "getPoseTransformStackOf":
            pts = self._new(_POSE_TRANSFORM_STACK)
            self._invoke(0xb7, MemberRef(_POSE_TRANSFORM_STACK, "<init>", f"(L{_POSE_STACK};)V"),
                         [pts, args[-1]])
            return pts
        elif o in _TICKS:
            t = _ret(ref.desc)
            return J.f32(self.time) if t == "F" else int(self.time) if t in ("I",) else \
                J.Long(int(self.time)) if t == "J" else self._neutral(t)
        return J.NOT_HANDLED

    def _new_buffer(self, args: list, cls: Optional[str] = None) -> J.JObject:
        """A Catnip buffer for createForBlock(model, state[, pose]) / createForBlock(state), or
        Create 0.5's own (`cls`) for standardModelRender(model, state[, pose]): an instance of
        the real class, so its transform methods run as written; only the vertex data is
        missing, and renderInto is recorded instead."""
        if cls is None and self._buffer_cls is None:
            self._buffer_cls = next((c for c in _BUFFERS if self.load(c) is not None), _OPAQUE)
        if cls is not None and self.load(cls) is None:
            cls = _OPAQUE
        model = args[0] if args else None
        state = next((a for a in args if isinstance(a, J.JObject) and a.cls == _STATE), None)
        pre = next((a for a in args[1:] if isinstance(a, J.JObject) and a.cls == _POSE_STACK),
                   None)
        pending, self._pending_partial = self._pending_partial, None
        if isinstance(model, J.JObject) and model.cls == _BAKED and model.fields.get("model"):
            part = ("model", model.fields["model"])
        elif isinstance(model, J.JObject) and model.cls != _STATE and pending:
            # a model the renderer built from a partial (Create's water wheel swaps the
            # textures of its wheel for the wood it is made of): that partial's geometry
            part = ("model", pending)
        elif state is not None:
            props = state.fields["props"]
            sid = state.fields["id"] + ("[" + ",".join(f"{k}={v}" for k, v in sorted(
                props.items())) + "]" if props else "")
            part = ("block", sid)
        else:
            part = ("", "")
        buf = _obj(cls or self._buffer_cls, transforms=self.new_pose_stack())
        buf.fields["$part"] = part
        buf.fields["$pre"] = self.matrix(pre.fields["stack"][-1].fields["pose"]) \
            if pre is not None else None
        return buf

    def _record(self, buf: J.JObject, pose_stack) -> None:
        kind, ref = buf.fields["$part"]
        if kind == "block" and ref.split("[", 1)[0] in ("minecraft:air", "minecraft:cave_air"):
            return
        if not kind or not ref or ref.endswith(":") or "None" in ref:
            self.errors.append(("renderInto", "a part without a known model"))
            return
        outer = self.matrix(pose_stack.fields["stack"][-1].fields["pose"]) \
            if isinstance(pose_stack, J.JObject) and pose_stack.cls == _POSE_STACK else _IDENTITY
        inner = self.matrix(buf.fields["transforms"].fields["stack"][-1].fields["pose"])
        m = _mul(outer, inner)
        if buf.fields.get("$pre"):
            m = _mul(m, buf.fields["$pre"])
        self.parts.append(Part(kind, ref, [[round(v, 6) for v in row] for row in m]))

    def _invoke(self, op, ref, args):
        if time.monotonic() > self.deadline or self.budget < 0:
            raise _Abort("renderer run over its budget")
        r = self._boundary(op, ref, args)
        if r is not J.NOT_HANDLED:
            return r
        if op == 0xb8:
            if _is_fake(ref.owner):
                return self._fake_static(ref, args)
            return super()._invoke(op, ref, args)
        recv = args[0] if args else None
        if recv is None:
            if ref.name == "<init>":
                return None
            self.errors.append((f"{ref.owner}.{ref.name}", "call on null"))
            return self._neutral(_ret(ref.desc))
        if isinstance(recv, J.EnumRef) and _is_fake(recv.owner):
            return self._fake_call(ref, recv, args[1:])
        if isinstance(recv, J.JObject) and recv.cls == _POSE_STACK and not _is_fake(ref.owner) \
                and ref.name != "<init>":
            return self._pose_stack_iface(ref, recv, args)
        if isinstance(recv, J.JObject) and (_is_fake(recv.cls) or recv.cls.startswith("mcmax/")
                                            or recv.cls in (_OPTIONAL,)):
            if ref.name == "<init>":
                return self._fake_init(recv, args[1:])
            return self._fake_call(ref, recv, args[1:])
        return super()._invoke(op, ref, args)

    def _pose_stack_iface(self, ref: MemberRef, ps: J.JObject, args: list):
        """A PoseStack called through an interface a library adds to it (Flywheel 0.6 makes
        it a TransformStack): the interface's default methods run as written, its abstract
        ones are the PoseStack's own (`multiply` is mulPose), and they return the stack."""
        cf, m = self.find_method(ref.owner, ref.name, ref.desc, static=False)
        if m is not None and m.code:
            return self.execute(cf, m, args)
        name = {"multiply": "mulPose", "translateBack": "translate"}.get(ref.name, ref.name)
        r = self._pose_stack(name, ps, args[1:], ref.desc)
        t = _ret(ref.desc)
        if t.startswith("L") and (r is None or (isinstance(r, J.JObject) and r.cls == _OPAQUE)):
            return ps
        return r

    def _fake_init(self, recv: J.JObject, args: list):
        cls = recv.cls
        if cls in _MRL and args:
            rl = args[0]
            recv.fields["id"] = f"{rl.fields['namespace']}:{rl.fields['path']}" \
                if isinstance(rl, J.JObject) and "namespace" in rl.fields else J.java_str(rl)
            recv.fields["variant"] = J.java_str(args[1]) if len(args) > 1 else ""
            return None
        if cls in (_VEC3, _VEC3I, _BLOCK_POS) and len(args) >= 3:
            recv.fields.update(_vec(cls, *args[:3]).fields)
        elif cls == _POSE_STACK:
            recv.fields["stack"] = [self.new_pose()]
        elif cls in _IDS and args:
            if len(args) >= 2:
                recv.fields.update(namespace=J.java_str(args[0]), path=J.java_str(args[1]))
            else:
                ns, _, path = J.java_str(args[0]).rpartition(":")
                recv.fields.update(namespace=ns or "minecraft", path=path)
        return None

    def _getstatic(self, ref):
        if _is_fake(ref.owner):
            return self._fake_static_field(ref)
        if ref.desc.startswith(_ENTRY_TYPES):
            return self.entry(ref.owner, ref.name)
        bid = self.field_ids.get(f"{ref.owner}.{ref.name}")
        if bid is not None and ref.desc.startswith("L"):
            # a field the index knows holds a block, whatever registry helper fills it (a
            # library's Supplier, a module's register method that never runs here)
            c = ref.desc[1:-1]
            if c == _BLOCK or c in self.class_ids or c.startswith("net/minecraft/world/level/block/"):
                return self.block_object(bid, self._class_of(bid))
            if not c.startswith("net/minecraft/"):
                return self.entry(ref.owner, ref.name)
        v = super()._getstatic(ref)
        if v is None and ref.desc == _BAKED_MODEL and self._fill_baked(ref.owner, ref.name, None):
            v = super()._getstatic(ref)
        if ref.desc.endswith("Property;") and not (isinstance(v, J.JObject) and v.cls == _PROPERTY):
            # the static Property of a mod block whose <clinit> did not get that far
            return self.property(_PROPERTY_NAMES.get(ref.name, ref.name.lower()))
        return v

    def _getfield(self, obj, ref, soft):
        if obj is None or obj is J.FAILED or (isinstance(obj, J.JObject) and obj.cls == _OPAQUE):
            return self._neutral(ref.desc)
        if isinstance(obj, J.JObject) and obj.cls == _LEVEL and ref.name not in obj.fields:
            return self._neutral(ref.desc)
        v = super()._getfield(obj, ref, soft)
        if v is None and ref.desc == _BAKED_MODEL and isinstance(obj, J.JObject) \
                and self._fill_baked(ref.owner, ref.name, obj):
            v = super()._getfield(obj, ref, soft)
        base = self.owned.get(id(obj)) if self.owned else None
        if base is not None:
            path = f"{base}.{ref.name}" if base else ref.name
            if ref.desc in _NUMERIC:
                self.reads.setdefault(path, (ref.desc, v))
            elif isinstance(v, J.JObject) and "$ordinal" in v.fields:   # a mod's enum
                self.reads.setdefault(path, ("E", (v.cls, v.fields.get("$name"))))
        return v

    def _fill_baked(self, owner: str, name: str, recv) -> bool:
        """Fill the empty BakedModel fields of a class the way the game does when it bakes the
        models: run the methods of the class that are handed a Map (a mod's bake-event handler,
        which looks its models up by location — Botania's MiscellaneousModels.onModelBake, which
        feeds each one to the consumer that stores it) with the baked-model registry for it,
        after its model registration handler. Once per class (and receiver); True when a method
        was run."""
        key = (owner, id(recv) if recv is not None else None)
        if key in self._bake_hooks or self._baking:
            return False
        self._bake_hooks.add(key)
        cf = self.load(owner)
        if cf is None:
            return False
        ran = False
        consumers = ("Ljava/util/function/Consumer;", "Ljava/util/function/BiConsumer;")

        def order(m):
            # the handler that registers the extra models comes first (Botania refuses to bake
            # them otherwise), then the ones handed the baked models
            return 0 if "regist" in m.name.lower() else 1
        for m in sorted(cf.methods, key=order):
            if not m.code or m.name in ("<init>", "<clinit>") or \
                    bool(m.flags & 0x08) != (recv is None) or (m.flags & 0x1000):
                continue
            params = parse_method_desc(m.desc)[0]
            if "Ljava/util/Map;" not in params and not (
                    order(m) == 0 and any(t in consumers for t in params)):
                continue
            args = [] if recv is None else [recv]
            args += [_ModelRegistry(self) if t == "Ljava/util/Map;" else self._neutral(t)
                     for t in params]
            # what fails in a handler (models it bakes for other blocks) is not a failure of
            # this drawing
            self._baking, before = True, len(self.errors)
            try:
                self.execute(cf, m, args, soft=True)
                ran = True
            except (J.JavaError, J.JavaThrow, RecursionError):
                pass
            finally:
                self._baking = False
                self.init_errors += self.errors[before:]
                del self.errors[before:]
        return ran

    def _new(self, cls):
        if cls.startswith("it/unimi/dsi/fastutil/"):
            base = cls.rsplit("/", 1)[-1]
            if "Map" in base:
                return J.JMap()
            if "Set" in base:
                return J.JSet()
            if "List" in base:
                return J.JList()
        if cls in _JDK_COLLECTIONS:
            return _JDK_COLLECTIONS[cls]()
        return super()._new(cls)

    def _natives(self, _it, ref: MemberRef, recv, args: list):
        """Calls the loaded classes cannot resolve: JDK gaps, and methods a mod class inherits
        from (fake) Minecraft classes."""
        key = (ref.owner, ref.name)
        if isinstance(recv, J.ClassRef):
            return _class_method(self, ref.name, recv, args)
        if ref.owner == "java/util/ServiceLoader":
            return self._service_loader(ref.name, recv, args)
        if key in _JDK_STATICS:
            return _JDK_STATICS[key](self, *args)
        if ref.owner.startswith("java/util/concurrent/atomic/") or (
                isinstance(recv, J.JObject) and recv.cls.startswith("java/util/concurrent/atomic/")):
            return _atomic(ref.name, recv, args)
        if ref.owner in ("java/lang/ThreadLocal",) or (
                isinstance(recv, J.JObject) and recv.cls == "java/lang/ThreadLocal"):
            return self._thread_local(ref.name, recv, args)
        if isinstance(recv, J.JObject) and recv.cls.startswith("java/lang/ref/"):
            if ref.name == "<init>":
                recv.fields["referent"] = args[0] if args else None
                return None
            if ref.name == "get":
                return recv.fields.get("referent")
            return None if ref.name in ("clear", "enqueue") else J.NOT_HANDLED
        if isinstance(recv, str):
            if ref.name == "isBlank":
                return 1 if not recv.strip() else 0
            if ref.name in ("strip", "stripLeading", "stripTrailing"):
                return {"strip": recv.strip, "stripLeading": recv.lstrip,
                        "stripTrailing": recv.rstrip}[ref.name]()
        if isinstance(recv, J.JObject) and not recv.cls.startswith(("mcmax/", "java/")):
            base = self._top_fake(recv.cls)
            if base is not None:
                return self._inherited(ref, recv, args, base)
        if recv is None and not _is_fake(ref.owner) and self._top_fake(ref.owner):
            return self._neutral(_ret(ref.desc))
        if isinstance(recv, (J.JList, J.JSet, J.JMap, J.JIterator, J.JStream)):
            return J.NOT_HANDLED       # a collection typed as Minecraft's (ChunkRenderTypeSet)
        if _is_fake(ref.owner) or ref.owner.startswith("java/util/concurrent/"):
            return None if ref.name == "<init>" else self._neutral(_ret(ref.desc))
        return J.NOT_HANDLED

    def _service_loader(self, n: str, recv, args: list):
        """ServiceLoader over the class path's `META-INF/services` files: the implementations
        are built with their no-argument constructors (Catnip finds its platform helpers so)."""
        if recv is None and n == "load" and args and isinstance(args[0], J.ClassRef):
            iface = args[0].name
            if iface not in self._services:
                found = J.JList()
                raw = self.classpath.resource("META-INF/services/" + iface.replace("/", "."))
                for line in (raw or b"").decode("utf-8", "replace").splitlines():
                    impl = line.split("#", 1)[0].strip().replace(".", "/")
                    if impl and self.load(impl) is not None:
                        obj = self._new(impl)
                        cf, m = self.find_method(impl, "<init>", "()V")
                        if m is not None and m.code:
                            try:
                                self.execute(cf, m, [obj], soft=True)
                            except (J.JavaError, J.JavaThrow, RecursionError):
                                continue
                        found.append(obj)
                self._services[iface] = found
            return J.JList(self._services[iface])
        if isinstance(recv, list):
            if n == "findFirst":
                return _optional(recv[0] if recv else None)
            if n == "iterator":
                return J.JIterator(list(recv))
            if n == "stream":
                return J.JStream(list(recv))
        return J.NOT_HANDLED

    def _thread_local(self, n: str, recv, args: list):
        if recv is None and n == "withInitial":
            return _obj("java/lang/ThreadLocal", supplier=args[0], value=None, set=0)
        if recv is None:
            return J.NOT_HANDLED
        f = recv.fields
        if n == "get":
            if not f.get("set"):
                sup = f.get("supplier")
                f["value"] = self._call_lambda(sup, []) if isinstance(sup, J.Lambda) else None
                f["set"] = 1
            return f["value"]
        if n == "set":
            f["value"], f["set"] = args[0], 1
            return None
        if n == "<init>":
            f.update(supplier=None, value=None, set=0)
            return None
        return J.NOT_HANDLED


def _class_method(it: _Recorder, n: str, recv: J.ClassRef, args: list):
    nm = recv.name
    if n == "getSimpleName":
        return nm.rsplit("/", 1)[-1].rsplit("$", 1)[-1]
    if n in ("getName", "getCanonicalName", "getTypeName"):
        return nm.replace("/", ".")
    if n == "getEnumConstants":
        return J.JArray(f"L{nm};", it._enum_constants(nm))
    if n == "isInstance":
        return 1 if it._instanceof(args[0], nm) else 0
    if n == "desiredAssertionStatus":
        return 0
    return J.NOT_HANDLED


def _atomic(n: str, recv, args: list):
    if recv is None:
        return J.NOT_HANDLED
    f = recv.fields
    if n == "<init>":
        f["value"] = args[0] if args else 0
        return None
    v = f.get("value", 0)
    if n in ("get", "getPlain", "getAcquire", "intValue", "longValue"):
        return v
    if n in ("set", "lazySet", "setPlain"):
        f["value"] = args[0]
        return None
    if n in ("incrementAndGet", "getAndIncrement", "decrementAndGet", "getAndDecrement"):
        f["value"] = v + (1 if "Increment" in n else -1)
        return f["value"] if n.endswith("AndGet") else v
    if n in ("addAndGet", "getAndAdd"):
        f["value"] = v + args[0]
        return f["value"] if n == "addAndGet" else v
    if n in ("getAndSet",):
        f["value"] = args[0]
        return v
    if n == "compareAndSet":
        if v == args[0]:
            f["value"] = args[1]
            return 1
        return 0
    return J.NOT_HANDLED


_JDK_COLLECTIONS = {
    "java/util/concurrent/ConcurrentHashMap": J.JMap, "java/util/WeakHashMap": J.JMap,
    "java/util/concurrent/CopyOnWriteArrayList": J.JList, "java/util/ArrayDeque": J.JList,
    "java/util/concurrent/ConcurrentLinkedQueue": J.JList, "java/util/Vector": J.JList,
    "java/util/concurrent/ConcurrentHashMap$KeySetView": J.JSet,
}


def _long_bits_to_double(_it, v):
    import struct
    return J.Double(struct.unpack(">d", struct.pack(">q", int(v)))[0])


def _double_to_long_bits(_it, v):
    import struct
    return J.Long(struct.unpack(">q", struct.pack(">d", float(v)))[0])


def _add_all(it, coll, arr):
    for x in arr or ():
        it._invoke(0xb9, MemberRef("java/util/Collection", "add", "(Ljava/lang/Object;)Z"),
                   [coll, x])
    return 1


def _optional(value):
    return _obj(_OPTIONAL, value=value)


def _rotate_left(bits: int):
    def rot(_it, v, n):
        mask = (1 << bits) - 1
        n %= bits
        r = ((int(v) << n) | ((int(v) & mask) >> (bits - n))) & mask
        return J.i32(r) if bits == 32 else J.i64(r)
    return rot


def _bit_op(fn, bits: int = 32):
    return lambda _it, v: fn(int(v) & ((1 << bits) - 1), bits)


_JDK_STATICS = {
    ("java/lang/Integer", "rotateLeft"): _rotate_left(32),
    ("java/lang/Long", "rotateLeft"): _rotate_left(64),
    ("java/lang/Integer", "rotateRight"): lambda it, v, n: _rotate_left(32)(it, v, -n % 32),
    ("java/lang/Integer", "highestOneBit"):
        _bit_op(lambda v, b: J.i32(1 << (v.bit_length() - 1)) if v else 0),
    ("java/lang/Integer", "numberOfLeadingZeros"): _bit_op(lambda v, b: b - v.bit_length()),
    ("java/lang/Integer", "numberOfTrailingZeros"):
        _bit_op(lambda v, b: (v & -v).bit_length() - 1 if v else b),
    ("java/lang/Integer", "bitCount"): _bit_op(lambda v, b: bin(v).count("1")),
    ("java/lang/Double", "longBitsToDouble"): _long_bits_to_double,
    ("java/lang/Double", "doubleToRawLongBits"): _double_to_long_bits,
    ("java/lang/Double", "doubleToLongBits"): _double_to_long_bits,
    ("java/util/Collections", "addAll"): _add_all,
    ("java/util/Collections", "unmodifiableList"): lambda _it, v: v,
    ("java/util/Collections", "unmodifiableSet"): lambda _it, v: v,
    ("java/util/Collections", "unmodifiableMap"): lambda _it, v: v,
    ("java/util/Collections", "unmodifiableCollection"): lambda _it, v: v,
    ("java/util/Collections", "synchronizedMap"): lambda _it, v: v,
    ("java/util/Collections", "synchronizedList"): lambda _it, v: v,
    ("java/util/Collections", "synchronizedSet"): lambda _it, v: v,
    ("java/util/Collections", "emptyList"): lambda _it: J.JList(),
    ("java/util/Collections", "emptyMap"): lambda _it: J.JMap(),
    ("java/util/Collections", "emptySet"): lambda _it: J.JSet(),
    ("java/util/Optional", "of"): lambda _it, v: _optional(v),
    ("java/util/Optional", "ofNullable"): lambda _it, v: _optional(v),
    ("java/util/Optional", "empty"): lambda _it: _optional(None),
    ("java/lang/System", "getProperty"): lambda _it, *a: a[1] if len(a) > 1 else None,
    ("java/lang/System", "nanoTime"): lambda _it: J.Long(0),
    ("java/lang/System", "currentTimeMillis"): lambda _it: J.Long(0),
    ("java/lang/System", "identityHashCode"): lambda _it, v: J.i32(id(v)),
    ("java/lang/Thread", "currentThread"): lambda _it: _obj(_OPAQUE),
}

_PRESET_STATICS = {
    "org/joml/Options": dict(DEBUG=0, NO_UNSAFE=1, FORCE_UNSAFE=0, FASTMATH=0, SIN_LOOKUP=0,
                             SIN_LOOKUP_BITS=14, useNumberFormat=0, USE_MATH_FMA=0,
                             numberFormatDecimals=3, NUMBER_FORMAT=None),
    "org/joml/Runtime": dict(HAS_floatToRawIntBits=1, HAS_doubleToRawLongBits=1,
                             HAS_Long_rotateLeft=1, HAS_Math_fma=0),
    # Flywheel finds its implementation through a service loader; the one call the renderers
    # need from it (TransformStack.of) is answered at the boundary
    _FLW_LINK: dict(INSTANCE=None),
}


def _mth(n: str, desc: str, args: list):
    """Minecraft's Mth, by its plain definitions (the sine table only approximates sin)."""
    t = _ret(desc)

    def out(v):
        if t == "F":
            return J.f32(float(v))
        if t == "D":
            return J.Double(float(v))
        if t == "J":
            return J.Long(int(v))
        if t in ("I", "S", "B", "C"):
            return J.i32(int(v))
        if t == "Z":
            return 1 if v else 0
        return v

    a = [float(x) if isinstance(x, (int, float)) else x for x in args]
    try:
        if n == "sin":
            return out(math.sin(a[0]))
        if n == "cos":
            return out(math.cos(a[0]))
        if n == "sqrt":
            return out(math.sqrt(a[0]))
        if n in ("floor", "lfloor"):
            return out(math.floor(a[0]))
        if n in ("ceil", "lceil"):
            return out(math.ceil(a[0]))
        if n == "abs":
            return out(abs(a[0]))
        if n == "clamp":
            return out(min(max(a[0], a[1]), a[2]))
        if n == "lerp":
            return out(a[1] + a[0] * (a[2] - a[1]))
        if n == "lerpInt":
            return out(a[1] + math.floor(a[0] * (a[2] - a[1])))
        if n == "clampedLerp" and len(a) == 3:          # (start, end, delta)
            d = min(max(a[2], 0.0), 1.0)
            return out(a[0] + d * (a[1] - a[0]))
        if n in ("wrapDegrees",):
            v = math.fmod(a[0], 360.0)
            v = v + 360.0 if v < -180.0 else v - 360.0 if v >= 180.0 else v
            return out(v)
        if n == "degreesDifference":
            v = math.fmod(a[1] - a[0], 360.0)
            v = v + 360.0 if v < -180.0 else v - 360.0 if v >= 180.0 else v
            return out(v)
        if n == "rotLerp":
            d = math.fmod(a[2] - a[1], 360.0)
            d = d + 360.0 if d < -180.0 else d - 360.0 if d >= 180.0 else d
            return out(a[1] + a[0] * d)
        if n == "approach":
            return out(a[0] + min(max(a[1] - a[0], -abs(a[2])), abs(a[2])))
        if n == "frac":
            return out(a[0] - math.floor(a[0]))
        if n == "square":
            return out(a[0] * a[0])
        if n == "positiveModulo":
            return out(a[0] % a[1]) if a[1] else out(0)
        if n == "sign":
            return out((a[0] > 0) - (a[0] < 0))
        if n == "atan2":
            return out(math.atan2(a[0], a[1]))
        if n in ("invSqrt", "fastInvSqrt"):
            return out(1.0 / math.sqrt(a[0])) if a[0] > 0 else out(0.0)
        if n == "inverseLerp":
            return out((a[0] - a[1]) / (a[2] - a[1])) if a[2] != a[1] else out(0.0)
        if n == "map" and len(a) == 5:
            return out(a[3] + (a[0] - a[1]) / (a[2] - a[1]) * (a[4] - a[3]))
        if n == "clampedMap" and len(a) == 5:
            d = min(max((a[0] - a[1]) / (a[2] - a[1]), 0.0), 1.0) if a[2] != a[1] else 0.0
            return out(a[3] + d * (a[4] - a[3]))
        if n == "equal":
            return out(abs(a[1] - a[0]) < 1e-5)
        if n == "floorDiv":
            return out(math.floor(a[0] / a[1]))
        if n == "floorMod":
            return out(a[0] - math.floor(a[0] / a[1]) * a[1])
    except (ValueError, ZeroDivisionError, IndexError, TypeError):
        return out(0)
    return J.NOT_HANDLED


# ---------------------------------------------------------------------------
# binding: registration code read statically
# ---------------------------------------------------------------------------

# Class constant-pool strings that mark registration code worth reading.
_REG_MARKERS = (b"com/tterrag/registrate/builders/", b"DeferredRegister", b"RegistryObject",
                b"DeferredHolder", b"DeferredBlock", b"BlockEntityRenderers",
                b"registerBlockEntityRenderer", b"BlockEntityRendererRegistry",
                # block entity types built the vanilla way, by any registry helper
                b"BlockEntityType$Builder", b"BlockEntityTypeBuilder")
_ID_RE = re.compile(r"^[a-z0-9_./-]+$")


@dataclass
class _Seg:
    """One statement of registration code: what it names and where it is stored."""
    strings: list = field(default_factory=list)
    ctors: list = field(default_factory=list)
    reads: list = field(default_factory=list)
    factories: list = field(default_factory=list)      # "owner.name(desc)" of static factories
    put: Optional[str] = None

    def empty(self) -> bool:
        return not (self.strings or self.ctors or self.reads)


def _lambda_refs(cf, idx: int, seg: _Seg, depth: int) -> None:
    """Constructors and static fields a lambda (or constructor reference) stands for."""
    try:
        indy = cf.invoke_dynamic(idx)
        bsm, bargs = cf.bootstrap_methods[indy.bootstrap]
    except (IndexError, KeyError, TypeError):
        return
    if bsm.ref.owner != "java/lang/invoke/LambdaMetafactory" or len(bargs) < 2:
        return
    impl = bargs[1]
    if not hasattr(impl, "ref"):
        return
    if impl.kind == 8:
        seg.ctors.append(impl.ref.owner)
        return
    if impl.ref.owner != cf.name:
        if impl.kind == 6:             # a static factory of another class (`R::large`)
            seg.ctors.append(impl.ref.owner)
            seg.factories.append(f"{impl.ref.owner}.{impl.ref.name}{impl.ref.desc}")
        return
    if depth >= 3:
        return
    lam = cf.method(impl.ref.name, impl.ref.desc)
    if lam is None or not lam.code:
        return
    for _pc, (op, a, _n) in sorted(decode(lam.code).items()):
        if op == 0xbb:
            seg.ctors.append(cf.class_name(a))
        elif op == 0xb2:
            r = cf.member(a)
            seg.reads.append(f"{r.owner}.{r.name}")
        elif op == 0xba:
            _lambda_refs(cf, a, seg, depth + 1)


def _segments(cf, m, owner=None) -> list:
    """Split a method's code into statements (_Seg). `owner(cls, field)` names the class that
    declares a static field read or written through another (a subclass)."""
    out, seg = [], _Seg()

    def fname(r):
        return f"{owner(r.owner, r.name) if owner else r.owner}.{r.name}"

    def close():
        nonlocal seg
        if not seg.empty():
            out.append(seg)
        seg = _Seg()

    for _pc, (op, a, _n) in sorted(decode(m.code).items()):
        if op in (0x12, 0x13):
            c = cf.constant(a)
            if isinstance(c, str):
                seg.strings.append(c)
        elif op == 0xbb:
            seg.ctors.append(cf.class_name(a))
        elif op == 0xb2:
            seg.reads.append(fname(cf.member(a)))
        elif op == 0xba:
            _lambda_refs(cf, a, seg, 0)
        elif op == 0xb3:
            seg.put = fname(cf.member(a))
            close()
        elif op in (0x57, 0x58) or 0xac <= op <= 0xb1 or 0x36 <= op <= 0x4e:
            close()
        elif 0xb6 <= op <= 0xb9:
            r = cf.member(a)
            if r.desc.endswith(")V") and r.name != "<init>":
                close()
    close()
    return out


class _Index:
    """Which block entity and renderer each block of one mod jar has."""

    def __init__(self, data: dict):
        # path -> [block, entity, renderer, renderer factory]
        self.blocks: dict = data.get("blocks", {})
        self.entities: dict = data.get("entities", {})     # BE id -> [entity, renderer, factory]
        self.fields: dict = data.get("fields", {})         # owner.FIELD -> "ns:path"
        self.classes: dict = data.get("classes", {})       # block class -> "ns:path"

    def to_json(self) -> dict:
        return {"format": _FORMAT, "blocks": self.blocks, "entities": self.entities,
                "fields": self.fields, "classes": self.classes}

    def binding(self, path: str) -> Optional[Binding]:
        b = self.blocks.get(path)
        if b is not None:
            return Binding(*b) if b[1] and b[2] else None
        # a block registered in a loop (`white_toolbox`... from `<color> + "_toolbox"`) is not
        # named in the code: a block entity whose id ends (or starts) its name stands in
        for be_id in sorted(self.entities, key=len, reverse=True):
            ent, rend, factory = self.entities[be_id]
            if rend and (path.endswith("_" + be_id) or path.startswith(be_id + "_")):
                return Binding("", ent, rend, factory)
        return None


def _kind(it: J.Interpreter, cls: str, memo: dict) -> Optional[str]:
    """"block", "entity" or "renderer" for a class, from its superclasses and interfaces."""
    if cls in memo:
        return memo[cls]
    memo[cls] = None
    c, seen = cls, set()
    while c and c not in seen:
        seen.add(c)
        if c.startswith("net/minecraft/client/renderer/blockentity/"):
            memo[cls] = "renderer"
            break
        if c.startswith("net/minecraft/world/level/block/entity/"):
            memo[cls] = "entity"
            break
        if c.startswith("net/minecraft/world/level/block/") and "/state/" not in c:
            memo[cls] = "block"
            break
        if _is_fake(c):
            break
        cf = it.load(c)
        if cf is None:
            break
        if any(_implements(it, i, _BER, set()) for i in cf.interfaces):
            memo[cls] = "renderer"
            break
        c = cf.super_name
    return memo[cls]


def _implements(it, cls: str, iface: str, seen: set) -> bool:
    if cls == iface:
        return True
    if cls in seen or _is_fake(cls):
        return False
    seen.add(cls)
    cf = it.load(cls)
    return cf is not None and any(_implements(it, i, iface, seen) for i in cf.interfaces)


def _field_owner(it, memo: dict):
    """owner(cls, field) -> the class (cls or a superclass) that declares a static field."""
    def owner(cls: str, name: str) -> str:
        key = (cls, name)
        if key not in memo:
            memo[key] = cls
            c = cls
            for _ in range(8):
                if not c or _is_fake(c):
                    break
                cf = it.load(c)
                if cf is None:
                    break
                if name in cf.fields:
                    memo[key] = c
                    break
                c = cf.super_name
        return memo[key]
    return owner


def _own_name(it, block_cls: str) -> Optional[str]:
    """The registry name a block passes to its superclass's constructor (Zeta's
    `super("tiny_potato", module, ...)`): mods whose blocks register themselves."""
    cf = it.load(block_cls)
    if cf is None or not cf.super_name:
        return None
    for m in cf.methods:
        if m.name != "<init>" or not m.code:
            continue
        names = []
        for _pc, (op, a, _n) in sorted(decode(m.code).items()):
            if op in (0x12, 0x13):
                c = cf.constant(a)
                if isinstance(c, str) and _ID_RE.match(c):
                    names.append(c)
            elif op == 0xb7:
                r = cf.member(a)
                if r.name == "<init>" and r.owner == cf.super_name:
                    if names and "Ljava/lang/String;" in r.desc:
                        return names[0]
                    break
    return None


def build_index(it: J.Interpreter, classes: list, namespace: str) -> _Index:
    """Read the registration code of one jar's classes ((name, bytes)): every method of the
    classes that call a registration API, and the static initializer of every other class
    (a mod registering through helpers of its own fills its registry fields there)."""
    segs = []
    owner = _field_owner(it, {})
    renderer_classes = []
    read_whole = set()

    def read(cf, whole: bool) -> list:
        out = []
        for m in cf.methods:
            if m.code and (whole or m.name == "<clinit>"):
                try:
                    out += _segments(cf, m, owner)
                except Exception:  # noqa: BLE001
                    continue
        return out

    for name, data in classes:
        if b"Renderer" in name.encode() or b"Renderer" in data[:4096]:
            renderer_classes.append(name)
        marked = any(mk in data for mk in _REG_MARKERS)
        if not marked and (b"<clinit>" not in data or b"LambdaMetafactory" not in data):
            continue
        try:
            cf = it.load(name)
        except Exception:  # noqa: BLE001 — an unreadable class is skipped
            continue
        if marked:
            read_whole.add(name)
        segs += read(cf, marked)
    memo: dict = {}

    def kinds(seg, k):
        return [c for c in seg.ctors if _kind(it, c, memo) == k]

    idx = _Index({})
    block_of_field = {}
    unnamed = {}                          # field -> block class, built without its name

    def name_block(fld: str, cls: str, path: str) -> None:
        block_of_field[fld] = path
        idx.fields[fld] = f"{namespace}:{path}"
        idx.blocks.setdefault(path, [cls, "", "", ""])
        idx.classes.setdefault(cls, f"{namespace}:{path}")

    for seg in segs:
        blocks = kinds(seg, "block")
        if not (blocks and seg.put):
            continue
        path = seg.strings[0] if seg.strings and _ID_RE.match(seg.strings[0]) \
            else None if seg.strings else _own_name(it, blocks[0])
        if path:
            name_block(seg.put, blocks[0], path)
        elif not seg.strings:
            unnamed[seg.put] = blocks[0]
    # a block built in one statement and named in another (Botania builds `manaPool` in its
    # static initializer and registers it by `r.accept(manaPool, prefix("mana_pool"))` in a
    # method of the same class): a statement that reads exactly one such field, stores nothing
    # and builds no block entity gives its name
    for cls in sorted({f.rsplit(".", 1)[0] for f in unnamed} - read_whole):
        cf = it.load(cls)
        if cf is not None:
            read_whole.add(cls)
            segs += [s for s in read(cf, True) if s not in segs]
    for seg in segs:
        if seg.put or not seg.strings or not _ID_RE.match(seg.strings[0]) or \
                kinds(seg, "entity") or kinds(seg, "block"):
            continue
        hits = {r for r in seg.reads if r in unnamed}
        if len(hits) == 1:
            fld = hits.pop()
            name_block(fld, unnamed.pop(fld), seg.strings[0])
    entity_of_field = {}
    renderer_of_entity = {}
    for seg in segs:
        ents = kinds(seg, "entity")
        rends = kinds(seg, "renderer")
        if ents:
            ent = ents[0]
            rend = rends[0] if rends else ""
            factory = _factory_of(seg, rend)
            if seg.put:
                entity_of_field[seg.put] = ent
            if rend:
                renderer_of_entity.setdefault(ent, (rend, factory))
            if seg.strings and _ID_RE.match(seg.strings[0]):
                idx.entities.setdefault(seg.strings[0], [ent, rend, factory])
            for r in seg.reads:
                path = block_of_field.get(r)
                if path:
                    row = idx.blocks[path]
                    if not row[1]:
                        row[1], row[2], row[3] = ent, rend, factory
        elif rends:
            for r in seg.reads:
                ent = entity_of_field.get(r)
                if ent:
                    renderer_of_entity.setdefault(ent, (rends[0], _factory_of(seg, rends[0])))
    # a block entity's renderer named by a separate registration call, or found by the
    # block entity type its render method takes
    by_type = None
    for path, row in idx.blocks.items():
        if not row[1]:
            row[1] = _entity_of_block(it, row[0], entity_of_field) or ""
        if row[1] and not row[2]:
            row[2], row[3] = renderer_of_entity.get(row[1], ("", ""))
            if not row[2]:
                if by_type is None:
                    by_type = _renderers_by_type(it, renderer_classes, memo)
                row[2] = _renderer_for(it, row[1], by_type) or ""
    for be_id, row in idx.entities.items():
        if not row[1]:
            row[1], row[2] = renderer_of_entity.get(row[0], ("", ""))
    return idx


def _factory_of(seg: _Seg, renderer: str) -> str:
    """The static factory a registration makes its renderer with, when it names one of the
    renderer's own (`WaterWheelRenderer::large`) rather than a constructor."""
    if not renderer:
        return ""
    return next((f for f in seg.factories if f.startswith(renderer + ".")), "")


def _entity_of_block(it, block_cls: str, entity_of_field: dict) -> Optional[str]:
    """A block's block entity from its own code: Create's getBlockEntityClass() names the
    class, newBlockEntity() constructs it or reads its registered type."""
    cf = it.load(block_cls) if block_cls else None
    while cf is not None:
        for mname in ("getBlockEntityClass", "newBlockEntity", "getBlockEntityType"):
            m = cf.method(mname)
            if m is None or not m.code:
                continue
            for _pc, (op, a, _n) in sorted(decode(m.code).items()):
                if op in (0x12, 0x13):
                    c = cf.constant(a)
                    if isinstance(c, tuple) and c[0] == "class":
                        return c[1]
                elif op == 0xbb and _kind(it, cf.class_name(a), {}) == "entity":
                    return cf.class_name(a)
                elif op == 0xb2:
                    r = cf.member(a)
                    ent = entity_of_field.get(f"{r.owner}.{r.name}")
                    if ent:
                        return ent
        if _is_fake(cf.super_name or ""):
            break
        cf = it.load(cf.super_name) if cf.super_name else None
    return None


def _renderers_by_type(it, names: list, memo: dict) -> dict:
    """{block entity class: renderer} from the first parameter of each renderer's own
    render / renderSafe method."""
    out = {}
    for name in names:
        if _kind(it, name, memo) != "renderer":
            continue
        cf = it.load(name)
        for m in cf.methods if cf else ():
            if m.name in ("renderSafe", "render") and m.code and not (m.flags & 0x40) \
                    and m.desc.startswith("(L"):
                out.setdefault(m.desc[2:m.desc.index(";")], name)
    return out


def _renderer_for(it, entity: str, by_type: dict) -> Optional[str]:
    c = entity
    for _ in range(20):
        if not c or _is_fake(c):
            return None
        if c in by_type:
            return by_type[c]
        cf = it.load(c)
        c = cf.super_name if cf else None
    return None


# ---------------------------------------------------------------------------
# running a renderer
# ---------------------------------------------------------------------------

def _construct(it: _Recorder, cls: str, state: J.JObject):
    """An instance built by its own constructor, the arguments filled by type."""
    obj = it._new(cls)
    cf = it.load(cls)
    if cf is None:
        return obj
    ctors = [m for m in cf.methods if m.name == "<init>" and m.code]
    if not ctors:
        return obj
    ctor = max(ctors, key=lambda m: (_STATE in m.desc, -len(parse_method_desc(m.desc)[0])))
    args = [obj]
    for t in parse_method_desc(ctor.desc)[0]:
        args.append(state if t == f"L{_STATE};" else it._neutral(t))
    try:
        it.execute(cf, ctor, args, soft=True)
    except (J.JavaError, J.JavaThrow, RecursionError) as e:
        it.errors.append((f"{cls}.<init>", str(e)))
    return obj


def _make_renderer(it: _Recorder, b: Binding, state: J.JObject):
    """The renderer, made the way its registration makes it: through its static factory
    (`WaterWheelRenderer::large` passes large=true to the constructor) or its constructor."""
    if b.factory and "(" in b.factory:
        head, desc = b.factory[:b.factory.index("(")], b.factory[b.factory.index("("):]
        owner, name = head.rsplit(".", 1)
        cf, m = it.find_method(owner, name, desc, static=True)
        if m is not None and m.code:
            args = [state if t == f"L{_STATE};" else it._neutral(t)
                    for t in parse_method_desc(desc)[0]]
            try:
                rend = it.execute(cf, m, args, soft=True)
            except (J.JavaError, J.JavaThrow, RecursionError) as e:
                it.errors.append((b.factory, str(e)))
                rend = None
            if isinstance(rend, J.JObject) and rend.cls != _OPAQUE:
                return rend
    return _construct(it, b.renderer, state)


def _render_method(it: _Recorder, renderer: str, entity: str):
    """(ClassFile, method): the most specific renderSafe / render taking this block entity."""
    supers, c = [], entity
    while c and not _is_fake(c):
        supers.append(c)
        cf = it.load(c)
        c = cf.super_name if cf else None
    supers.append(_BLOCK_ENTITY)
    best = None
    c = renderer
    while c and not _is_fake(c):
        cf = it.load(c)
        if cf is None:
            break
        for m in cf.methods:
            if m.name not in ("renderSafe", "render") or not m.code or (m.flags & 0x40) or \
                    not m.desc.startswith("(L"):
                continue
            first = m.desc[2:m.desc.index(";")]
            if first not in supers:
                continue
            rank = (supers.index(first), m.name != "renderSafe")
            if best is None or rank < best[0]:
                best = (rank, cf, m)
        if best is not None:
            break
        c = cf.super_name
    return (best[1], best[2]) if best else (None, None)


def _render_shape(it: _Recorder, block_cls: str, state: J.JObject) -> str:
    cf, m = (it.find_method(block_cls, "getRenderShape",
                            f"(L{_STATE};)L{_RENDER_SHAPE};", static=False)
             if block_cls and it.load(block_cls) is not None else (None, None))
    if m is None or not m.code:
        return "MODEL"
    try:
        r = it.execute(cf, m, [it.block_object(it.block_id, block_cls), state], soft=True)
    except (J.JavaError, J.JavaThrow, RecursionError, _Abort):
        return "MODEL"
    return r.name if isinstance(r, J.EnumRef) else "MODEL"


def _settle(it: _Recorder, be: J.JObject) -> None:
    """Tick the block entity a while, the way a block placed in the world settles: its
    constructor values are often a transient pose (Create's ejector starts with its lid
    open and closes it in the first ticks). What fails while ticking is not a drawing
    failure; the ticks have their own short time limit."""
    cf, m = it.find_method(be.cls, "tick", "()V", static=False)
    if m is None or not m.code:
        return
    drawing_errors, it.errors = it.errors, []
    it.deadline = time.monotonic() + _SETTLE_SECONDS
    try:
        for _ in range(_SETTLE_TICKS):
            it.execute(cf, m, [be], soft=True)
    except (_Abort, J.JavaError, J.JavaThrow, RecursionError) as e:
        it.errors.append(("tick", str(e)))
    finally:
        it.init_errors += it.errors
        it.errors = drawing_errors
        it.budget = _RUN_BUDGET
        it.deadline = time.monotonic() + _RUN_SECONDS


def _owned_paths(be: J.JObject, depth: int = 3) -> dict:
    """id(object) -> field path from the block entity, for the block entity and the objects it
    owns (its LerpedFloats, behaviours...), stand-ins of Minecraft left out."""
    out = {id(be): ""}
    frontier = [(be, "")]
    for _ in range(depth):
        nxt = []
        for obj, path in frontier:
            for k, v in list(obj.fields.items()):
                if isinstance(v, J.JObject) and id(v) not in out and \
                        not v.cls.startswith("mcmax/") and not _is_fake(v.cls):
                    p = f"{path}.{k}" if path else k
                    out[id(v)] = p
                    nxt.append((v, p))
        frontier = nxt
    return out


def _set_path(it: _Recorder, be: J.JObject, path: str, desc: str, value) -> bool:
    """Set a number the block entity holds (`lowerArmAngle.previousValue`) to `value`; an enum
    ("E") is given as (class, constant name)."""
    obj = be
    *head, last = path.split(".")
    for h in head:
        obj = obj.fields.get(h)
        if not isinstance(obj, J.JObject):
            return False
    if desc == "E":
        cls, name = value
        obj.fields[last] = it._getstatic(MemberRef(cls, name, f"L{cls};"))
    elif desc == "F":
        obj.fields[last] = J.f32(float(value))
    elif desc == "D":
        obj.fields[last] = J.Double(float(value))
    elif desc == "J":
        obj.fields[last] = J.Long(int(value))
    else:
        obj.fields[last] = int(value)
    return True


def _run(it: _Recorder, b: Binding, block_id: str, props: dict,
         overrides: Optional[dict] = None, ticks: float = 0.0) -> Recording:
    """Draw the block once. `overrides` sets numbers of the settled block entity first
    ({path: (type, value)}), `ticks` is the animation time the renderer sees."""
    it.begin(block_id, b.block)
    rec = Recording(block=block_id, renderer=b.renderer)
    state = it.state(block_id, props, b.block or None)
    try:
        it.deep_soft = True
        be = _construct(it, b.entity, state)
        be.fields.setdefault("blockState", state)
        be.fields.setdefault("level", it.level())
        be.fields.setdefault("worldPosition", _vec(_BLOCK_POS, 0, 0, 0))
        it.home_state, it.home_entity = state, be
        _settle(it, be)
        for path, (desc, value) in (overrides or {}).items():
            _set_path(it, be, path, desc, value)
        it.owned, it.reads, it.time = _owned_paths(be), {}, ticks
        rend = _make_renderer(it, b, state)
        cf, m = _render_method(it, b.renderer, b.entity)
        if m is None:
            rec.errors.append("no render method")
            return rec
        it.errors = []
        args = [rend, be]
        ints = iter((_FULL_BRIGHT, _NO_OVERLAY))        # (..., int light, int overlay)
        for t in parse_method_desc(m.desc)[0][1:]:
            if t == "F":
                args.append(0.0)
            elif t == f"L{_POSE_STACK};":
                args.append(it.new_pose_stack())
            elif t == "I":
                args.append(next(ints, 0))
            else:
                args.append(it._neutral(t))
        it.execute(cf, m, args, soft=True)
    except _Abort as e:
        it.errors.append(("run", str(e)))
    except (J.JavaError, J.JavaThrow, RecursionError) as e:
        it.errors.append(("run", str(e)))
    finally:
        it.deep_soft = False
        rec.inputs = dict(it.reads)
        it.owned, it.reads, it.time = {}, {}, 0.0
    rec.parts = list(it.parts)
    rec.errors = [f"{w}: {e}" for w, e in it.errors if not w.startswith(_FLW_LINK)]
    shape = _render_shape(it, b.block, state) if b.block else "MODEL"
    own = block_id
    rec.covers_block = shape in ("ENTITYBLOCK_ANIMATED", "INVISIBLE") or any(
        p.kind == "block" and p.ref.split("[", 1)[0] == own for p in rec.parts)
    return rec


# ---------------------------------------------------------------------------
# rig: the joints the block entity's numbers move
# ---------------------------------------------------------------------------

@dataclass
class Joint:
    """A joint of a block's parts: one number of the block entity (or the animation time, for
    a turning shaft) turns them about an axis or slides them along it."""
    name: str                       # bone name: `lowerArmAngle`, `spin_cog`
    parent: Optional[str]           # the joint whose parts include all of these, else root
    kind: str                       # "rotate" | "move"
    axis: tuple                     # unit vector, block space (Y up)
    pivot: tuple                    # a point of the axis, block units
    rate: float                     # degrees (rotate) or blocks (move) per unit of `source`
    source: str                     # field path, or "time" (ticks at a speed of 16)
    parts: list = field(default_factory=list)   # indexes into the rest recording's parts


@dataclass
class Switch:
    """A true/false number of the block entity that changes which models are drawn (the arm's
    goggles): offered by the constructor."""
    source: str
    value: int
    label: str


@dataclass
class Rig:
    joints: list = field(default_factory=list)     # parents before children
    bones: dict = field(default_factory=dict)      # part index -> joint name (else root)
    switches: list = field(default_factory=list)


ROOT_BONE = "root"


def _inverse(m: list) -> list:
    """Inverse of a 4x4 matrix (Gauss-Jordan); the identity when it is singular."""
    a = [row[:] + [1.0 if r == c else 0.0 for c in range(4)] for r, row in enumerate(m)]
    for c in range(4):
        piv = max(range(c, 4), key=lambda r: abs(a[r][c]))
        if abs(a[piv][c]) < 1e-12:
            return [row[:] for row in _IDENTITY]
        a[c], a[piv] = a[piv], a[c]
        d = a[c][c]
        a[c] = [v / d for v in a[c]]
        for r in range(4):
            if r != c and a[r][c]:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [row[4:] for row in a]


def _motion(delta: list, ref: tuple):
    """("rotate", axis, pivot, degrees) | ("move", direction, blocks) | None for a rigid
    motion; the pivot is the point of the axis nearest `ref` (where the part sits)."""
    r = [row[:3] for row in delta[:3]]
    t = [delta[i][3] for i in range(3)]
    if any(abs(sum(r[i][k] * r[j][k] for k in range(3)) - (1.0 if i == j else 0.0)) > 2e-3
           for i in range(3) for j in range(3)):
        return None                        # not a rotation (a scale changed)
    skew = (r[2][1] - r[1][2], r[0][2] - r[2][0], r[1][0] - r[0][1])
    sn = math.sqrt(sum(c * c for c in skew))
    angle = math.atan2(sn / 2.0, (r[0][0] + r[1][1] + r[2][2] - 1.0) / 2.0)
    if angle < 1e-4 or sn < 1e-9:
        n = math.sqrt(sum(c * c for c in t))
        return ("move", tuple(c / n for c in t), n) if n > 1e-6 else None
    a = tuple(c / sn for c in skew)
    # screw axis: the point of the axis nearest the origin
    cot = 1.0 / math.tan(angle / 2.0)
    axt = (a[1] * t[2] - a[2] * t[1], a[2] * t[0] - a[0] * t[2], a[0] * t[1] - a[1] * t[0])
    p = tuple(0.5 * t[i] + 0.5 * cot * axt[i] for i in range(3))
    k = sum((ref[i] - p[i]) * a[i] for i in range(3))
    pivot = tuple(p[i] + k * a[i] for i in range(3))
    return ("rotate", a, pivot, math.degrees(angle))


def _moved(rest: list, other: list) -> list:
    """[(delta, [part indexes])] for the parts a second drawing moved, the parts moved alike
    together (the delta of the first one: rounding would lose a small turn)."""
    groups: dict = {}
    for i, (a, b) in enumerate(zip(rest, other)):
        d = _mul(b.matrix, _inverse(a.matrix))
        if max(abs(d[r][c] - _IDENTITY[r][c]) for r in range(4) for c in range(4)) < 1e-5:
            continue
        key = tuple(round(v, 3) for row in d for v in row)
        groups.setdefault(key, (d, []))[1].append(i)
    return list(groups.values())


def _joint_name(label: str, taken: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "part"
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base}_{n}"
    taken.add(name)
    return name


def _input_label(source: str) -> str:
    name = source.rsplit(".", 1)[-1]
    return re.sub(r"(?<!^)(?=[A-Z])", " ", name).replace("_", " ").title()


def _alternatives(it, desc: str, value) -> list:
    """The other values worth trying for a true/false or enum number of the block entity."""
    if desc == "Z":
        return [0 if value else 1]
    if desc == "E":
        cls, name = value
        consts = [c.fields.get("$name") for c in it._enum_constants(cls)
                  if isinstance(c, J.JObject)]
        return [(cls, c) for c in consts if c and c != name][:8]
    return []


_NUDGES = {"F": (1.0, -1.0, 8.0), "D": (1.0, -1.0, 8.0), "I": (1, -1, 8, 40),
           "J": (1, -1, 8, 40)}


def _nest(found: list) -> list:
    """Split motions whose parts overlap without one set holding the other, so the sets nest:
    parts moved by both go to a motion of their own, nested in the other."""
    found = [(s, m, list(idx), st) for s, m, idx, st in found]
    changed = True
    while changed:
        changed = False
        for a in found:
            for b in found:
                sa, sb = set(a[2]), set(b[2])
                if a is b or not (sa & sb) or sa <= sb or sb <= sa:
                    continue
                # split a spin with the animation time (a whisk turning with the cog but
                # sinking with the pole turns inside the pole), else the smaller motion
                if (a[0] == "time") != (b[0] == "time"):
                    small = a if a[0] == "time" else b
                else:
                    small = a if len(sa) <= len(sb) else b
                other = sb if small is a else sa
                inside = [k for k in small[2] if k in other]
                outside = [k for k in small[2] if k not in other]
                found.remove(small)
                found.append((small[0], small[1], inside, small[3]))
                found.append((small[0], small[1], outside, small[3]))
                changed = True
                break
            if changed:
                break
    return found


def _switches(draw, rest: Recording) -> list:
    """The true/false numbers of the block entity that change which models are drawn."""
    refs = [p.ref for p in rest.parts]
    out = []
    for source, (desc, value) in rest.inputs.items():
        if desc != "Z" or not isinstance(value, int):
            continue
        other = draw({source: (desc, 0 if value else 1)}, 0.0)
        if other is not None and [p.ref for p in other.parts] != refs:
            out.append(Switch(source, int(bool(value)), _input_label(source)))
    return out


def _analyze(draw, rest: Recording, it) -> Rig:
    """The rig of a block from its rest drawing. Each number the renderer read is nudged and the
    parts that move alike become a joint. A true/false or enum number that changes the models
    drawn is a switch; one that does not is set to its other values, and the numbers that only
    then get read are nudged in turn (Create's press reads its head's ticks only while it is
    running, a deployer its timer only while it is expanding). A number that moves nothing on its
    own and rests at 0 may be a speed: the parts that then turn with the animation time are
    spinning joints (shafts, cogs). `draw(overrides, ticks)` draws the block again."""
    labels = {i: label for i, (_k, label, _p) in enumerate(part_keys(rest))}
    refs = [p.ref for p in rest.parts]
    found = []                                   # (source, motion, parts, step)
    switches, idle = _switches(draw, rest), []

    def same_models(rec):
        return rec is not None and [p.ref for p in rec.parts] == refs

    def nudge(source, desc, value, base, base_rec):
        for step in _NUDGES.get(desc, ()):
            other = draw({**base, source: (desc, value + step)}, 0.0)
            if not same_models(other):
                return False
            groups = _moved(base_rec.parts, other.parts)
            for delta, idx in groups:
                m = base_rec.parts[idx[0]].matrix
                motion = _motion(delta, (m[0][3], m[1][3], m[2][3]))
                if motion is not None:
                    found.append((source, motion, idx, step))
            if groups:
                return True
        return False

    for source, (desc, value) in rest.inputs.items():
        if desc in ("Z", "E"):
            for alt in _alternatives(it, desc, value):
                cond = {source: (desc, alt)}
                other = draw(cond, 0.0)
                if other is None:
                    continue
                if not same_models(other):
                    continue                        # a switch (_switches)
                for s2, (d2, v2) in other.inputs.items():
                    if s2 not in rest.inputs and d2 in _NUDGES and isinstance(v2, (int, float)):
                        nudge(s2, d2, v2, cond, other)
            continue
        if not isinstance(value, (int, float)) or desc not in _NUDGES:
            continue
        if not nudge(source, desc, value, {}, rest) and desc in ("F", "D") and value == 0:
            idle.append((source, desc))
    # turning with the animation time at some speed: Create's shafts and cogs. A part may
    # change its model once it turns (the saw's blade): the drawings at speed are compared
    # with each other, and their parts match the resting ones in order.
    for source, desc in idle:
        still = draw({source: (desc, 16.0)}, 0.0)
        turned = draw({source: (desc, 16.0)}, 1.0)
        if still is None or turned is None or len(still.parts) != len(refs) or \
                [p.ref for p in still.parts] != [p.ref for p in turned.parts]:
            continue
        for delta, idx in _moved(still.parts, turned.parts):
            m = still.parts[idx[0]].matrix
            motion = _motion(delta, (m[0][3], m[1][3], m[2][3]))
            if motion is not None and motion[0] == "rotate":
                found.append(("time", motion, idx, 1.0))
        if any(f[0] == "time" for f in found):
            break
    found = _nest(found)
    # one joint per set of parts and motion; parents are the smallest strict supersets
    joints, taken, seen = [], {ROOT_BONE}, set()
    for source, motion, idx, step in sorted(found, key=lambda f: -len(f[2])):
        axis = motion[1]
        lead = next((c for c in axis if abs(c) > 1e-6), 1.0)
        sig = (tuple(sorted(idx)), motion[0],
               tuple(round(c if lead > 0 else -c, 3) for c in axis))
        if sig in seen:
            continue                                # the same joint through another number
        seen.add(sig)
        name = _joint_name(labels.get(idx[0], "part"), taken)
        if motion[0] == "rotate":
            _kind, axis, pivot, degrees = motion
            joints.append(Joint(name, None, "rotate", axis, pivot, degrees / step, source, idx))
        else:
            _kind, direction, amount = motion
            m = rest.parts[idx[0]].matrix
            mid = tuple(sum(m[r][c] * 0.5 for c in range(3)) + m[r][3] for r in range(3))
            joints.append(Joint(name, None, "move", direction, mid, amount / step, source, idx))
    for j in joints:
        s = set(j.parts)
        sup = [p for p in joints if p is not j and set(p.parts) > s]
        j.parent = min(sup, key=lambda p: len(p.parts)).name if sup else None
    bones = {}
    for i in range(len(rest.parts)):
        owners = [j for j in joints if i in j.parts]
        if owners:
            bones[i] = min(owners, key=lambda j: len(j.parts)).name
    return Rig(joints, bones, switches)


# ---------------------------------------------------------------------------
# the source stack: one context per pack
# ---------------------------------------------------------------------------

class _Context:
    """The renderer recorder of one source stack: its class path, one interpreter for all its
    mods (classes are parsed once), and the binding index of each mod jar."""

    def __init__(self, mods: list, libraries: list, cache_dir: Optional[str]):
        from .mod_models import mod_info
        self.mods = mods
        self.cache_dir = cache_dir
        self.classpath = ClassPath(mods + libraries)
        self.indexes: dict = {}
        self.ids = {"fields": {}, "classes": {}}
        self.it = _Recorder(self.classpath, self.ids)
        from . import mappings
        self.it.remapper = mappings.for_mods(
            [i for i in (mod_info(j) for j in mods) if i is not None], mods + libraries,
            cache_dir)
        self.namespaces = {}
        for jar in mods:
            info = mod_info(jar)
            if info is not None:
                for ns in (info.mod_id,) + tuple(info.namespaces):
                    if ns:
                        self.namespaces.setdefault(ns, jar)
        self.recordings: dict = {}
        self.rigs: dict = {}
        self._blockstates: Optional[dict] = None
        self._names: dict = {}
        self._owners_seen: set = set()
        self.it.index_owner = self._index_owner

    def _jar_names(self, jar: str) -> set:
        if jar not in self._names:
            try:
                with zipfile.ZipFile(jar) as zf:
                    self._names[jar] = set(zf.namelist())
            except (OSError, zipfile.BadZipFile):
                self._names[jar] = set()
        return self._names[jar]

    def _index_owner(self, owner: str) -> None:
        """Index the mod jar a class belongs to, so the registry entries it declares get
        their ids (an add-on's renderer drawing a shaft of Create's)."""
        if owner in self._owners_seen:
            return
        self._owners_seen.add(owner)
        from .mod_models import mod_info
        for jar in self.mods:
            if owner + ".class" in self._jar_names(jar):
                info = mod_info(jar)
                ns = (info.mod_id or (info.namespaces[0] if info.namespaces else "")) \
                    if info else ""
                if ns:
                    self.index(jar, ns)
                return

    def jar_for(self, namespace: str, path: str) -> Optional[str]:
        """The mod jar that ships the block's blockstate (its code registers the block), else
        the one whose namespace it is."""
        if self._blockstates is None:
            self._blockstates = {}
            for jar in self.mods:
                names = self._jar_names(jar)
                for n in names:
                    parts = n.split("/")
                    if len(parts) >= 4 and parts[0] == "assets" and parts[2] == "blockstates" \
                            and n.endswith(".json"):
                        key = (parts[1], "/".join(parts[3:])[:-5])
                        self._blockstates.setdefault(key, jar)
        return self._blockstates.get((namespace, path)) or self.namespaces.get(namespace)

    def index(self, jar: str, namespace: str) -> _Index:
        key = (jar, namespace)
        if key in self.indexes:
            return self.indexes[key]
        path = self._cache_path(jar, namespace)
        idx = None
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("format") == _FORMAT:
                    idx = _Index(data)
            except (OSError, ValueError):
                idx = None
        if idx is None:
            t0 = time.monotonic()
            idx = build_index(self.it, self.classpath.own_classes(jar), namespace)
            log.info("McMax: block-entity renderers of %s indexed in %.1f s (%d blocks)",
                     os.path.basename(jar), time.monotonic() - t0,
                     sum(1 for r in idx.blocks.values() if r[2]))
            if path:
                try:
                    write_atomic(path, json.dumps(idx.to_json()))
                except OSError:
                    pass
        self.indexes[key] = idx
        self.ids["fields"].update(idx.fields)
        self.ids["classes"].update({c: i for c, i in idx.classes.items()})
        return idx

    def _cache_path(self, jar: str, namespace: str) -> Optional[str]:
        if not self.cache_dir:
            return None
        from .mod_models import _signature
        return os.path.join(self.cache_dir, "be_render",
                            f"{_signature(jar, None)}_{namespace}_v{_FORMAT}.json")

    def binding(self, block_id: str) -> Optional[Binding]:
        ns, _, path = block_id.partition(":")
        if not path or ns == "minecraft":
            return None
        jar = self.jar_for(ns, path)
        return self.index(jar, ns).binding(path) if jar is not None else None

    def record(self, block_id: str, props: dict, overrides: Optional[dict] = None,
               ticks: float = 0.0) -> Optional[Recording]:
        key = (block_id, tuple(sorted(props.items())),
               tuple(sorted((overrides or {}).items())), ticks)
        if key in self.recordings:
            return self.recordings[key]
        rec = None
        b = self.binding(block_id)
        if b is not None:
            t0 = time.monotonic()
            rec = _run(self.it, b, block_id, props, overrides, ticks)
            log.debug("McMax: %s drawn by %s: %d parts, %d errors, %.2f s", block_id,
                      b.renderer, len(rec.parts), len(rec.errors), time.monotonic() - t0)
        self.recordings[key] = rec
        return rec

    def switches(self, block_id: str, props: dict) -> list:
        rest = self.record(block_id, props)
        if rest is None or not rest.parts:
            return []
        return _switches(lambda changes, ticks: self.record(block_id, props, changes, ticks),
                         rest)

    def rig(self, block_id: str, props: dict, overrides: Optional[dict] = None):
        """(rest Recording, Rig) of a block in a state, or None without a recording."""
        key = (block_id, tuple(sorted(props.items())), tuple(sorted((overrides or {}).items())))
        if key in self.rigs:
            return self.rigs[key]
        rest = self.record(block_id, props, overrides)
        out = None
        if rest is not None and rest.parts:
            t0 = time.monotonic()

            def draw(changes, ticks):
                return self.record(block_id, props, {**(overrides or {}), **changes}, ticks)
            out = (rest, _analyze(draw, rest, self.it))
            log.debug("McMax: rig of %s: %d joints, %d switches, %.2f s", block_id,
                      len(out[1].joints), len(out[1].switches), time.monotonic() - t0)
        self.rigs[key] = out
        return out


def _cache_dir_of(pack) -> Optional[str]:
    stack = [pack]
    while stack:
        p = stack.pop(0)
        subs = getattr(p, "packs", None)
        if subs:
            stack[0:0] = list(subs)
            continue
        d = getattr(p, "cache_dir", None)
        if d:
            return d
    return None


def _jars_of(pack) -> list:
    out, stack = [], [pack]
    while stack:
        p = stack.pop(0)
        subs = getattr(p, "packs", None)
        if subs:
            stack[0:0] = list(subs)
            continue
        jar = getattr(p, "jar_path", None)
        if jar:
            out.append(jar)
    return out


_WARNED: set = set()


def _context(pack) -> Optional[_Context]:
    memo = pack_memo(pack, "be_render")
    if "ctx" in memo:
        return memo["ctx"]
    from . import vanilla
    from .mod_models import mod_jars
    mods = mod_jars(pack)
    ctx = None
    if mods:
        near = _jars_of(pack)
        libs = []
        missing = None
        for group, artifact, required in _LIBRARIES:
            jar = vanilla.find_library(group, artifact, near)
            if jar:
                libs.append(jar)
            elif required:
                missing = f"{group}:{artifact}"
        if missing:
            if missing not in _WARNED:
                _WARNED.add(missing)
                log.warning("McMax: %s not found among the launchers' libraries: block-entity "
                            "parts stay where their models put them", missing)
        else:
            ctx = _Context(mods, libs, _cache_dir_of(pack))
            ctx.it.has_model = _model_checker(pack)
    memo["ctx"] = ctx
    return ctx


def _model_checker(pack):
    def has_model(rl: str) -> bool:
        ns, _, path = rl.partition(":") if ":" in rl else ("minecraft", "", rl)
        try:
            return bool(pack.has_asset(ns, f"models/{path}.json"))
        except Exception:  # noqa: BLE001 — an unreadable pack: assume the model is there
            return True
    return has_model


# ---------------------------------------------------------------------------
# public entry points
# ---------------------------------------------------------------------------

def record(block_id: str, props: dict, pack,
           overrides: Optional[dict] = None) -> Optional[Recording]:
    """What the renderer of a mod block draws in the given state (props: every block-state
    property as a string), or None when the block has no block-entity renderer this module
    can run (vanilla, no renderer, no JOML, unreadable code). `overrides` sets numbers of the
    block entity first ({field path: (JVM type, value)}, a Switch of the rig)."""
    if ":" not in block_id or block_id.startswith("minecraft:"):
        return None
    with HEAVY_LOCK:
        ctx = _context(pack)
        if ctx is None:
            return None
        try:
            return ctx.record(block_id, props, overrides)
        except Exception:  # noqa: BLE001 — never let a renderer break the block itself
            log.exception("McMax: running the renderer of %s failed", block_id)
            return None


def switches(block_id: str, props: dict, pack) -> list:
    """The Switches of a mod block in a state (true/false numbers of its block entity that
    change the models drawn, as the arm's goggles), [] without a recording."""
    if ":" not in block_id or block_id.startswith("minecraft:"):
        return []
    with HEAVY_LOCK:
        ctx = _context(pack)
        if ctx is None:
            return []
        try:
            return ctx.switches(block_id, props)
        except Exception:  # noqa: BLE001
            log.exception("McMax: switches of %s failed", block_id)
            return []


def rig(block_id: str, props: dict, pack, overrides: Optional[dict] = None):
    """(rest Recording, Rig) of a mod block in a state — its joints and switches, found by
    drawing it again with each number of its block entity nudged — or None (see record)."""
    if ":" not in block_id or block_id.startswith("minecraft:"):
        return None
    with HEAVY_LOCK:
        ctx = _context(pack)
        if ctx is None:
            return None
        try:
            return ctx.rig(block_id, props, overrides)
        except Exception:  # noqa: BLE001
            log.exception("McMax: rigging %s failed", block_id)
            return None


def part_keys(rec: Recording) -> list:
    """[(key, label, Part)] for the drawn parts. The key names the model (or block) a part
    draws and which of its kind it is (`create:block/shaft_half#2`), so a part keeps its key
    when the state changes (a constructor's choice survives a new facing)."""
    from collections import Counter
    totals = Counter(p.ref.split("[", 1)[0] for p in rec.parts)
    seen: Counter = Counter()
    out = []
    for p in rec.parts:
        base = p.ref.split("[", 1)[0]
        seen[base] += 1
        name = base.split(":", 1)[-1].rsplit("/", 1)[-1].replace("_", " ").title()
        label = f"{name} {seen[base]}" if totals[base] > 1 else name
        out.append((f"{base}#{seen[base]}", label, p))
    return out


def bake_part(p: Part, pack, scale: float = 1.0 / 16.0) -> Optional[BakedGeometry]:
    """One drawn part baked and placed where the renderer put it, or None when it does not
    bake (logged)."""
    from .blockstates import bake_apply, bake_block_state
    try:
        geo = bake_block_state(p.ref, pack, scale=scale) if p.kind == "block" \
            else bake_apply({"model": p.ref}, pack, scale)
    except Exception as e:  # noqa: BLE001 — a part that does not bake is left out
        log.warning("McMax: part %s skipped: %s", p.ref, e)
        return None
    place(geo, p.matrix, scale)
    return geo


def assemble(block_id: str, props: dict, pack, scale: float = 1.0 / 16.0):
    """(BakedGeometry of the drawn parts, Recording), or None (see record). Each part is a
    separate group, so pieces never weld to one another."""
    rec = record(block_id, props, pack)
    if rec is None:
        return None
    geo = BakedGeometry()
    for p in rec.parts:
        part = bake_part(p, pack, scale)
        if part is not None:
            geo.add_part(part)
    return geo, rec
