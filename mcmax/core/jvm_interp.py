# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
A small, concrete-value JVM bytecode interpreter (pure Python).

Purpose: run the *data-building* code of Minecraft's client jar — the static
`createBodyLayer()` / `createRoots()` methods that describe entity models as a tree of
`PartDefinition`s — without a JVM. Those methods are plain arithmetic, builder calls and a
few collection operations, so interpreting them with real values reproduces exactly the model
the game builds, including loops (squid tentacles), shared helper methods (QuadrupedModel)
and mesh transformers (baby scaling).

Scope and model:
  * Classes present in the jar are interpreted from their bytecode: objects are `JObject`s
    with a field dict, statics live per class, `<clinit>` runs lazily on first use.
  * JDK / Guava / JOML classes are not in the jar; the handful the model code uses
    (collections, boxing, Math, string concat, lambdas) are emulated by intrinsics here.
  * Anything unsupported raises `JavaError`. A caller can run a method in *soft* mode: calls
    made directly from that method that fail are replaced by a `FAILED` marker instead of
    aborting, so one exotic model does not stop the extraction of all the others.

Values: int (32-bit, wrapped), `Long` (64-bit), float (float32-rounded), `Double`, str,
None (null), `JObject`, `JArray`, `Lambda`, `EnumRef` and the Python-backed collections below.
"""

from __future__ import annotations

import math
import re
import struct
from typing import Callable, Optional

from .jvm_class import ClassFile, ClassFormatError, MemberRef, decode, parse_class, \
    parse_method_desc, CONSTANT_Long


# Returned by a native handler that does not want the call: the interpreter goes on resolving
# it as it would without the handler.
NOT_HANDLED = object()
_NOT_HANDLED = NOT_HANDLED          # the intrinsics below use the private spelling


class JavaError(Exception):
    """Interpretation cannot continue (unsupported feature, missing class, budget...)."""


# The most elements one array may hold. Model code builds small arrays (a few parts, a
# vertex list); a mod class that allocates a big buffer in its static initializer would
# otherwise make a Python list of that many items.
MAX_ARRAY = 1 << 20


def _array_size(cnt) -> int:
    if not isinstance(cnt, int) or cnt < 0:
        raise JavaError(f"bad array size {cnt!r}")
    if cnt > MAX_ARRAY:
        raise JavaError(f"array of {cnt} elements is too large to interpret")
    return cnt


class JavaThrow(Exception):
    """A Java exception object thrown by interpreted code."""

    def __init__(self, obj):
        super().__init__(getattr(obj, "cls", obj))
        self.obj = obj


# ---------------------------------------------------------------------------
# values
# ---------------------------------------------------------------------------

class Long(int):
    """A Java long (category-2 value; occupies two local slots)."""


class Double(float):
    """A Java double (category-2 value)."""


def _wide(v) -> bool:
    return isinstance(v, (Long, Double))


def i32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def i64(v: int) -> Long:
    v &= 0xFFFFFFFFFFFFFFFF
    return Long(v - 0x10000000000000000 if v & 0x8000000000000000 else v)


def f32(v: float) -> float:
    try:
        return struct.unpack(">f", struct.pack(">f", v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


def _f2i(v: float, bits: int) -> int:
    if v != v:
        return 0
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    if v == math.inf or v >= hi:
        return hi
    if v == -math.inf or v <= lo:
        return lo
    return int(v)


class JObject:
    __slots__ = ("cls", "fields")

    def __init__(self, cls: str):
        self.cls = cls
        self.fields: dict = {}

    def __repr__(self):
        return f"<{self.cls.rsplit('/', 1)[-1]} {self.fields}>"


class JArray(list):
    __slots__ = ("elem",)

    def __init__(self, elem: str, items):
        super().__init__(items)
        self.elem = elem


class Lambda:
    """An `invokedynamic` LambdaMetafactory result: calling any interface method runs impl."""
    __slots__ = ("iface", "impl", "captured")

    def __init__(self, iface: str, impl, captured: list):
        self.iface = iface
        self.impl = impl          # jvm_class.MethodHandle
        self.captured = captured


class PyFunc(Lambda):
    """A functional object of the JDK's own (Function.identity()): a Python callable stands
    for its method."""
    __slots__ = ("fn",)

    def __init__(self, iface: str, fn):
        super().__init__(iface, None, [])
        self.fn = fn


class EnumRef:
    """A static constant of a class we do not initialize (enum constants such as
    Direction.UP): identity is (owner, name), which is all builder code needs."""
    __slots__ = ("owner", "name")

    def __init__(self, owner: str, name: str):
        self.owner = owner
        self.name = name

    def __eq__(self, other):
        return isinstance(other, EnumRef) and (self.owner, self.name) == (other.owner, other.name)

    def __hash__(self):
        return hash((self.owner, self.name))

    def __repr__(self):
        return f"{self.owner.rsplit('/', 1)[-1]}.{self.name}"


class _Failed:
    """Result of a failed call in soft mode."""

    def __repr__(self):
        return "FAILED"


FAILED = _Failed()


class JList(list):
    pass


class JMap(dict):
    pass


class JSet(dict):
    """Insertion-ordered set (dict keys)."""

    def add(self, v) -> bool:
        if v in self:
            return False
        self[v] = None
        return True


class MapBuilder(JMap):
    pass


class JIterator:
    __slots__ = ("items", "i")

    def __init__(self, items):
        self.items = list(items)
        self.i = 0


class MapEntry:
    __slots__ = ("key", "value")

    def __init__(self, key, value):
        self.key = key
        self.value = value


class JStream:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = list(items)


class JStringBuilder:
    __slots__ = ("parts",)

    def __init__(self, init=""):
        self.parts = [init]


class JPattern:
    """java.util.regex.Pattern over Python's re: the two share the syntax mods use (classes,
    groups, quantifiers, anchors); what re cannot compile throws."""
    __slots__ = ("source", "rx")

    def __init__(self, source: str, flags: int = 0):
        self.source = source
        f = (re.IGNORECASE if flags & 2 else 0) | (re.MULTILINE if flags & 8 else 0) \
            | (re.DOTALL if flags & 32 else 0)
        try:
            self.rx = re.compile(source, f)
        except re.error as e:
            raise JavaError(f"regex {source!r} not supported: {e}") from None


class JMatcher:
    """java.util.regex.Matcher: the last match of find / matches / lookingAt."""
    __slots__ = ("pattern", "text", "m", "pos")

    def __init__(self, pattern: JPattern, text: str):
        self.pattern, self.text, self.m, self.pos = pattern, text, None, 0


def _java_replacement(repl: str):
    """A Java replacement string (`$1`, `${name}`, `\\$`) as a function of the match."""
    def sub(m):
        out, i = [], 0
        while i < len(repl):
            c = repl[i]
            if c == "\\" and i + 1 < len(repl):
                out.append(repl[i + 1])
                i += 2
            elif c == "$" and i + 1 < len(repl) and repl[i + 1] == "{":
                k = repl.index("}", i)
                out.append(m.group(repl[i + 2:k]) or "")
                i = k + 1
            elif c == "$":
                k = i + 1
                while k < len(repl) and repl[k].isdigit():
                    k += 1
                out.append(m.group(int(repl[i + 1:k])) or "")
                i = k
            else:
                out.append(c)
                i += 1
        return "".join(out)
    return sub


def _java_split(rx, text: str, limit: int = 0) -> list:
    """String.split / Pattern.split: no captured groups in the result, no leading empty
    string from a zero-width match, trailing empty strings dropped when limit is 0."""
    out, last = [], 0
    for m in rx.finditer(text):
        if limit > 0 and len(out) == limit - 1:
            break
        if m.end() == 0:
            continue
        out.append(text[last:m.start()])
        last = m.end()
    if not out:
        return [text]
    out.append(text[last:])
    if limit == 0:
        while out and out[-1] == "":
            out.pop()
    return out


_REGEX_CACHE: dict = {}


def _regex(_it, source: str) -> JPattern:
    p = _REGEX_CACHE.get(source)
    if p is None:
        if len(_REGEX_CACHE) > 256:
            _REGEX_CACHE.clear()
        p = _REGEX_CACHE[source] = JPattern(source)
    return p


class ClassRef:
    __slots__ = ("name",)

    def __init__(self, name: str):
        self.name = name

    def __eq__(self, other):
        return isinstance(other, ClassRef) and other.name == self.name

    def __hash__(self):
        return hash(("class", self.name))


def java_str(v) -> str:
    """String conversion as Java's `String.valueOf` does it (for concatenation)."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v in (math.inf, -math.inf):
            return "Infinity" if v > 0 else "-Infinity"
        if v == int(v) and abs(v) < 1e7:
            return f"{v:.1f}"
        return repr(v)
    if isinstance(v, JStringBuilder):
        return "".join(v.parts)
    if isinstance(v, EnumRef):
        return v.name
    return str(v)


def java_hash(s: str) -> int:
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return i32(h)


# JDK classes whose `new` creates a Python-backed collection
_NEW_NATIVE = {
    "java/util/ArrayList": JList, "java/util/LinkedList": JList,
    "java/util/HashMap": JMap, "java/util/LinkedHashMap": JMap, "java/util/TreeMap": JMap,
    "java/util/EnumMap": JMap, "java/util/IdentityHashMap": JMap,
    "java/util/HashSet": JSet, "java/util/LinkedHashSet": JSet, "java/util/TreeSet": JSet,
    "java/lang/StringBuilder": JStringBuilder,
}

# instanceof for Python-backed values
_NATIVE_TYPES = {
    "java/util/List": (JList, JArray), "java/util/Collection": (JList, JSet),
    "java/lang/Iterable": (JList, JSet), "java/util/Map": (JMap,), "java/util/Set": (JSet,),
    "java/lang/String": (str,), "java/lang/CharSequence": (str,),
    "java/lang/Integer": (int,), "java/lang/Float": (float,), "java/lang/Number": (int, float),
}

# Classes whose <clinit> is skipped: expensive tables or runtime services the model code never
# needs (Mth's sine table, Util's executors). Their non-constant statics come back as EnumRef.
NO_CLINIT = frozenset({
    "net/minecraft/util/Mth", "net/minecraft/Util", "net/minecraft/util/Util",
    "net/minecraft/core/Direction", "net/minecraft/resources/Identifier",
    "net/minecraft/SharedConstants",
})


# Minecraft 26.1 renamed ResourceLocation to Identifier (same members).
_OLD_ID = "Lnet/minecraft/resources/ResourceLocation;"
_NEW_ID = "Lnet/minecraft/resources/Identifier;"


class _Frame:
    __slots__ = ("cf", "method", "soft")

    def __init__(self, cf, method, soft):
        self.cf = cf
        self.method = method
        self.soft = soft


class Interpreter:
    """Interprets methods of classes loaded by `loader(name) -> bytes | None`."""

    def __init__(self, loader: Callable[[str], Optional[bytes]], budget: int = 50_000_000,
                 max_depth: int = 200):
        self._loader = loader
        self._classes: dict = {}
        self._decoded: dict = {}
        self.statics: dict = {}
        self._init_state: dict = {}         # class -> "running" | "done" | "failed"
        self.budget = budget
        self.max_depth = max_depth
        self._depth = 0
        self.errors: list = []              # soft-mode failures: (owner.name, message)
        # soft-mode hooks, called for calls made directly by the soft method:
        self.on_map_put: Optional[Callable] = None    # (key, value) on Map/Builder.put
        self.on_root_call: Optional[Callable] = None  # (MemberRef, args, result) otherwise
        # Optional extensions for jars other than the client jar (see mod_models); both are
        # off by default, so the vanilla extraction runs exactly as before.
        # natives(it, ref, recv, args): handle a call the loaded classes cannot resolve —
        #   a library the mod expects at runtime but does not bundle. NOT_HANDLED falls back.
        # aliases(owner, name, desc): the name the loaded class really declares for an
        #   obfuscated member (a mod jar compiled against mapped Minecraft names).
        self.natives: Optional[Callable] = None
        # Run a static method without initializing its class when the method reads no static
        # state of that class but its constants (a mod's `Create.asResource(path)` must not set
        # up all of Create's registries). Off by default: code that relies on a class
        # initializer's side effects (registrations caught by on_map_put) keeps them.
        self.lazy_static_init = False
        self._init_free: dict = {}
        self.aliases: Optional[Callable] = None

    # -- classes --------------------------------------------------------------------------

    def load(self, name: str) -> Optional[ClassFile]:
        if name in self._classes:
            return self._classes[name]
        cf = None
        if not name.startswith(("java/", "javax/", "jdk/", "sun/", "[")):
            data = self._loader(name)
            if data is not None:
                try:
                    cf = parse_class(data)
                except ClassFormatError as e:
                    raise JavaError(f"bad class {name}: {e}") from e
        self._classes[name] = cf
        return cf

    def has_class(self, name: str) -> bool:
        return self.load(name) is not None

    def is_subclass(self, name: str, parent: str) -> bool:
        seen = set()
        stack = [name]
        while stack:
            c = stack.pop()
            if c == parent:
                return True
            if c in seen:
                continue
            seen.add(c)
            cf = self.load(c)
            if cf is not None:
                if cf.super_name:
                    stack.append(cf.super_name)
                stack.extend(cf.interfaces)
        return parent == "java/lang/Object"

    def ensure_init(self, name: str) -> None:
        if name in self._init_state:
            return
        cf = self.load(name)
        if cf is None:
            self._init_state[name] = "done"
            return
        self._init_state[name] = "running"
        self.statics.setdefault(name, {})
        if cf.super_name:
            self.ensure_init(cf.super_name)
        if name in NO_CLINIT:
            self._init_state[name] = "done"
            return
        m = cf.method("<clinit>")
        if m is not None and m.code is not None:
            try:
                self.execute(cf, m, [])
            except (JavaError, JavaThrow, RecursionError) as e:
                self._init_state[name] = "failed"
                self.errors.append((f"{name}.<clinit>", str(e)))
                return
        self._init_state[name] = "done"

    def _decoded_code(self, cf: ClassFile, m) -> dict:
        key = (cf.name, m.name, m.desc)
        d = self._decoded.get(key)
        if d is None:
            d = self._decoded[key] = decode(m.code)
        return d

    def find_method(self, cls: str, name: str, desc: str, static: Optional[bool] = None):
        """(ClassFile, Method) resolving through superclasses, then interface defaults.
        `static` (when known) only helps the alias hook tell two members apart."""
        seen = set()
        c = cls
        ifaces = []
        while c and c not in seen:
            seen.add(c)
            cf = self.load(c)
            if cf is None:
                break
            m = cf.method(name, desc)
            if m is not None:
                return cf, m
            ifaces.extend(cf.interfaces)
            c = cf.super_name
        while ifaces:
            i = ifaces.pop(0)
            if i in seen:
                continue
            seen.add(i)
            cf = self.load(i)
            if cf is None:
                continue
            m = cf.method(name, desc)
            if m is not None and m.code is not None:
                return cf, m
            ifaces.extend(cf.interfaces)
        alias = self._alias(cls, name, desc, static)
        if alias:
            return self.find_method(cls, alias, desc)
        # a mod made before 26.1 names ResourceLocation where the client jar now has
        # Identifier (`new ModelLayerLocation(ResourceLocation, String)`): the same member
        if _OLD_ID in desc:
            return self.find_method(cls, name, desc.replace(_OLD_ID, _NEW_ID), static)
        return None, None

    def _alias(self, owner: str, name: str, desc: str,
               static: Optional[bool] = None) -> Optional[str]:
        """The name the loaded class declares for an obfuscated member, or None."""
        if self.aliases is None:
            return None
        other = self.aliases(owner, name, desc, static)
        return other if other and other != name else None

    def _field_owner(self, cls: str, name: str) -> "tuple[str, object]":
        seen = set()
        stack = [cls]
        while stack:
            c = stack.pop(0)
            if c in seen:
                continue
            seen.add(c)
            cf = self.load(c)
            if cf is None:
                continue
            f = cf.fields.get(name)
            if f is not None:
                return c, f
            stack.extend(cf.interfaces)
            if cf.super_name:
                stack.append(cf.super_name)
        return cls, None

    # -- public entry points ------------------------------------------------------------

    def invoke_static(self, owner: str, name: str, desc: Optional[str] = None, args=(),
                      soft: bool = False):
        cf = self.load(owner)
        if cf is None:
            raise JavaError(f"class not found: {owner}")
        m = cf.method(name, desc) if desc else (cf.methods_named(name) or [None])[0]
        if m is None:
            raise JavaError(f"method not found: {owner}.{name}{desc or ''}")
        self.ensure_init(owner)
        return self.execute(cf, m, list(args), soft=soft)

    def call(self, fn, args: list):
        """Invoke a functional object (Lambda) with the given interface-call arguments."""
        if isinstance(fn, Lambda):
            return self._call_lambda(fn, args)
        if isinstance(fn, JObject):
            # an object implementing a functional interface: find its single abstract impl
            cf = self.load(fn.cls)
            if cf is not None:
                for m in cf.methods:
                    if (m.code is not None and not m.is_static and not m.name.startswith("<")
                            and len(parse_method_desc(m.desc)[0]) == len(args)
                            and not m.name.startswith("lambda$")):
                        return self.execute(cf, m, [fn] + list(args))
        raise JavaError(f"not callable: {fn!r}")

    # -- execution ----------------------------------------------------------------------

    def execute(self, cf: ClassFile, m, args: list, soft: bool = False):
        if m.code is None:
            raise JavaError(f"no code: {cf.name}.{m.name}{m.desc}")
        self._depth += 1
        if self._depth > self.max_depth:
            self._depth -= 1
            raise JavaError("call depth exceeded")
        try:
            return self._run(cf, m, args, soft)
        finally:
            self._depth -= 1

    def _run(self, cf: ClassFile, m, args: list, soft: bool):
        code = self._decoded_code(cf, m)
        locals_ = [None] * max(m.max_locals, 1)
        slot = 0
        for a in args:
            locals_[slot] = a
            slot += 2 if _wide(a) else 1
        stack: list = []
        push = stack.append
        pop = stack.pop
        frame = _Frame(cf, m, soft)
        pc = 0

        while True:
            self.budget -= 1
            if self.budget < 0:
                raise JavaError("instruction budget exhausted")
            op, a, nxt = code[pc]
            try:
                # ---- constants ----
                if op == 0x00:
                    pass
                elif op == 0x01:
                    push(None)
                elif 0x02 <= op <= 0x08:
                    push(op - 0x03)
                elif op in (0x09, 0x0a):
                    push(Long(op - 0x09))
                elif 0x0b <= op <= 0x0d:
                    push(float(op - 0x0b))
                elif op in (0x0e, 0x0f):
                    push(Double(op - 0x0e))
                elif op in (0x10, 0x11):
                    push(a)
                elif op in (0x12, 0x13):
                    c = cf.constant(a)
                    if isinstance(c, tuple) and c[0] == "class":
                        c = ClassRef(c[1])
                    push(c)
                elif op == 0x14:
                    tag = cf.cp[a][0]
                    push(Long(cf.cp[a][1]) if tag == CONSTANT_Long else Double(cf.cp[a][1]))
                # ---- loads / stores ----
                elif 0x15 <= op <= 0x19:
                    push(locals_[a])
                elif 0x1a <= op <= 0x2d:
                    push(locals_[(op - 0x1a) % 4])
                elif 0x2e <= op <= 0x35:
                    idx = pop()
                    arr = pop()
                    if arr is FAILED and soft:
                        push(FAILED)
                    else:
                        if arr is None:
                            raise JavaError("null array load")
                        push(arr[idx])
                elif 0x36 <= op <= 0x3a:
                    locals_[a] = pop()
                elif 0x3b <= op <= 0x4e:
                    locals_[(op - 0x3b) % 4] = pop()
                elif 0x4f <= op <= 0x56:
                    v = pop()
                    idx = pop()
                    arr = pop()
                    if arr is None:
                        raise JavaError("null array store")
                    if arr is not FAILED:
                        if op == 0x54:
                            v = i32(v) if v < 128 else i32(((v + 128) & 0xFF) - 128)
                        arr[idx] = v
                # ---- stack ----
                elif op == 0x57:
                    pop()
                elif op == 0x58:
                    if _wide(pop()) is False:
                        pop()
                elif op == 0x59:
                    push(stack[-1])
                elif op == 0x5a:
                    v1 = pop()
                    v2 = pop()
                    stack.extend((v1, v2, v1))
                elif op == 0x5b:
                    v1 = pop()
                    v2 = pop()
                    if _wide(v2):
                        stack.extend((v1, v2, v1))
                    else:
                        v3 = pop()
                        stack.extend((v1, v3, v2, v1))
                elif op == 0x5c:
                    v1 = stack[-1]
                    if _wide(v1):
                        push(v1)
                    else:
                        stack.extend((stack[-2], v1))
                elif op == 0x5d:
                    v1 = pop()
                    if _wide(v1):
                        v2 = pop()
                        stack.extend((v1, v2, v1))
                    else:
                        v2 = pop()
                        v3 = pop()
                        stack.extend((v2, v1, v3, v2, v1))
                elif op == 0x5e:
                    v1 = pop()
                    if _wide(v1):
                        v2 = pop()
                        if _wide(v2):
                            stack.extend((v1, v2, v1))
                        else:
                            v3 = pop()
                            stack.extend((v1, v3, v2, v1))
                    else:
                        v2 = pop()
                        v3 = pop()
                        if _wide(v3):
                            stack.extend((v2, v1, v3, v2, v1))
                        else:
                            v4 = pop()
                            stack.extend((v2, v1, v4, v3, v2, v1))
                elif op == 0x5f:
                    v1 = pop()
                    v2 = pop()
                    stack.extend((v1, v2))
                # ---- arithmetic ----
                elif 0x60 <= op <= 0x73:
                    b = pop()
                    x = pop()
                    push(self._arith((op - 0x60) // 4, (op - 0x60) % 4, x, b))
                elif 0x74 <= op <= 0x77:
                    x = pop()
                    k = op - 0x74
                    push(i32(-x) if k == 0 else i64(-x) if k == 1 else
                         -x if k == 2 else Double(-x))
                elif 0x78 <= op <= 0x7d:
                    s = pop()
                    x = pop()
                    k = op - 0x78
                    if k % 2 == 0:           # int
                        s &= 0x1F
                        push(i32(x << s) if k == 0 else (x >> s) if k == 2 else
                             i32((x & 0xFFFFFFFF) >> s))
                    else:
                        s &= 0x3F
                        push(i64(x << s) if k == 1 else Long(x >> s) if k == 3 else
                             i64((x & 0xFFFFFFFFFFFFFFFF) >> s))
                elif 0x7e <= op <= 0x83:
                    b = pop()
                    x = pop()
                    k = (op - 0x7e) // 2
                    r = (x & b) if k == 0 else (x | b) if k == 1 else (x ^ b)
                    push(i32(r) if (op - 0x7e) % 2 == 0 else i64(r))
                elif op == 0x84:
                    idx, delta = a
                    locals_[idx] = i32(locals_[idx] + delta)
                # ---- conversions ----
                elif 0x85 <= op <= 0x93:
                    push(self._convert(op, pop()))
                elif op == 0x94:
                    b = pop()
                    x = pop()
                    push((x > b) - (x < b))
                elif 0x95 <= op <= 0x98:
                    b = pop()
                    x = pop()
                    if x != x or b != b:
                        push(-1 if op in (0x95, 0x97) else 1)
                    else:
                        push((x > b) - (x < b))
                # ---- branches ----
                elif 0x99 <= op <= 0x9e:
                    x = pop()
                    if x is FAILED:
                        x = 0
                    if (x == 0, x != 0, x < 0, x >= 0, x > 0, x <= 0)[op - 0x99]:
                        nxt = a
                elif 0x9f <= op <= 0xa4:
                    b = pop()
                    x = pop()
                    if (x == b, x != b, x < b, x >= b, x > b, x <= b)[op - 0x9f]:
                        nxt = a
                elif op in (0xa5, 0xa6):
                    b = pop()
                    x = pop()
                    same = x is b or (isinstance(x, (EnumRef, str)) and x == b)
                    if same == (op == 0xa5):
                        nxt = a
                elif op in (0xa7, 0xc8):
                    nxt = a
                elif op == 0xaa:
                    default, low, targets = a
                    k = pop() - low
                    nxt = targets[k] if 0 <= k < len(targets) else default
                elif op == 0xab:
                    default, table = a
                    nxt = table.get(pop(), default)
                elif 0xac <= op <= 0xb0:
                    return pop()
                elif op == 0xb1:
                    return None
                # ---- fields ----
                elif op == 0xb2:
                    push(self._getstatic(cf.member(a)))
                elif op == 0xb3:
                    ref = cf.member(a)
                    owner, _f = self._field_owner(ref.owner, ref.name)
                    self.ensure_init(owner)
                    self.statics.setdefault(owner, {})[ref.name] = pop()
                elif op == 0xb4:
                    ref = cf.member(a)
                    obj = pop()
                    push(self._getfield(obj, ref, soft))
                elif op == 0xb5:
                    ref = cf.member(a)
                    v = pop()
                    obj = pop()
                    if isinstance(obj, JObject):
                        # an obfuscated name is stored under the one the class declares, so a
                        # later read by either spelling finds the value
                        obj.fields[self._alias(ref.owner, ref.name, ref.desc) or ref.name] = v
                    elif not (soft and obj is FAILED):
                        raise JavaError(f"putfield {ref.name} on {obj!r}")
                # ---- invokes ----
                elif 0xb6 <= op <= 0xb9:
                    ref = cf.member(a)
                    argt, rett = parse_method_desc(ref.desc)
                    n = len(argt) + (0 if op == 0xb8 else 1)
                    call_args = stack[len(stack) - n:] if n else []
                    del stack[len(stack) - n:]
                    r = self._invoke_checked(op, ref, call_args, frame)
                    if rett != "V":
                        push(r)
                elif op == 0xba:
                    push_val = self._invokedynamic(cf, a, stack)
                    push(push_val)
                # ---- objects / arrays ----
                elif op == 0xbb:
                    push(self._new(cf.class_name(a)))
                elif op == 0xbc:
                    cnt = _array_size(pop())
                    zero = 0.0 if a in (6, 7) else 0
                    push(JArray({4: "Z", 5: "C", 6: "F", 7: "D", 8: "B", 9: "S", 10: "I",
                                 11: "J"}[a], [zero] * cnt))
                elif op == 0xbd:
                    cnt = _array_size(pop())
                    push(JArray(cf.class_name(a), [None] * cnt))
                elif op == 0xbe:
                    arr = pop()
                    push(len(arr) if arr is not FAILED else 0)
                elif op == 0xbf:
                    raise JavaThrow(pop())
                elif op == 0xc0:
                    pass
                elif op == 0xc1:
                    v = pop()
                    push(1 if self._instanceof(v, cf.class_name(a)) else 0)
                elif op in (0xc2, 0xc3):
                    pop()
                elif op == 0xc4:
                    wop = a[0]
                    if wop == 0x84:
                        locals_[a[1]] = i32(locals_[a[1]] + a[2])
                    elif 0x15 <= wop <= 0x19:
                        push(locals_[a[1]])
                    elif 0x36 <= wop <= 0x3a:
                        locals_[a[1]] = pop()
                    else:
                        raise JavaError(f"wide opcode {wop:#x}")
                elif op == 0xc5:
                    ci, dims = a
                    counts = stack[len(stack) - dims:]
                    del stack[len(stack) - dims:]
                    push(self._multi_array(cf.class_name(ci), counts))
                elif op in (0xc6, 0xc7):
                    v = pop()
                    if (v is None) == (op == 0xc6):
                        nxt = a
                else:
                    raise JavaError(f"unsupported opcode {op:#x}")
            except JavaThrow as t:
                handler = self._find_handler(cf, m, pc, t.obj)
                if handler is None:
                    raise
                stack.clear()
                push(t.obj)
                nxt = handler
            except (ZeroDivisionError, IndexError, TypeError, KeyError, AttributeError,
                    ValueError, OverflowError, MemoryError) as e:
                raise JavaError(f"{cf.name}.{m.name}@{pc}: {type(e).__name__}: {e}") from e
            pc = nxt

    def _find_handler(self, cf, m, pc, obj):
        cls = obj.cls if isinstance(obj, JObject) else "java/lang/Throwable"
        for start, end, handler, ctype in m.handlers:
            if start <= pc < end and (ctype is None or self.is_subclass(cls, ctype)
                                      or not self.has_class(cls)):
                return handler
        return None

    @staticmethod
    def _arith(kind: int, t: int, x, b):
        # kind: 0 add 1 sub 2 mul 3 div 4 rem; t: 0 int 1 long 2 float 3 double
        if t == 0 or t == 1:
            if kind == 0:
                r = x + b
            elif kind == 1:
                r = x - b
            elif kind == 2:
                r = x * b
            else:
                if b == 0:
                    raise JavaError("integer division by zero")
                q = abs(x) // abs(b)
                q = q if (x >= 0) == (b >= 0) else -q
                r = q if kind == 3 else x - q * b
            return i32(r) if t == 0 else i64(r)
        try:
            if kind == 0:
                r = x + b
            elif kind == 1:
                r = x - b
            elif kind == 2:
                r = x * b
            elif kind == 3:
                if b == 0:
                    r = math.nan if (x == 0 or x != x) else math.copysign(math.inf, x) * \
                        math.copysign(1.0, b)
                else:
                    r = x / b
            else:
                r = math.fmod(x, b) if b != 0 else math.nan
        except OverflowError:
            r = math.inf
        return f32(r) if t == 2 else Double(r)

    @staticmethod
    def _convert(op: int, v):
        if op == 0x85:
            return Long(v)
        if op == 0x86:
            return f32(float(v))
        if op == 0x87:
            return Double(float(v))
        if op == 0x88:
            return i32(v)
        if op == 0x89:
            return f32(float(v))
        if op == 0x8a:
            return Double(float(v))
        if op == 0x8b:
            return _f2i(v, 32)
        if op == 0x8c:
            return Long(_f2i(v, 64))
        if op == 0x8d:
            return Double(v)
        if op == 0x8e:
            return _f2i(v, 32)
        if op == 0x8f:
            return Long(_f2i(v, 64))
        if op == 0x90:
            return f32(float(v))
        if op == 0x91:
            return i32(((v + 128) & 0xFF) - 128)
        if op == 0x92:
            return v & 0xFFFF
        return i32(((v + 32768) & 0xFFFF) - 32768)

    def _multi_array(self, desc: str, counts: list):
        elem = desc[1:]
        total = 1
        for c in counts:
            total *= _array_size(c) or 1
            _array_size(total)
        if len(counts) == 1:
            zero = 0.0 if elem in ("F", "D") else 0 if elem in ("I", "J", "S", "B", "C", "Z") \
                else None
            return JArray(elem, [zero] * counts[0])
        return JArray(elem, [self._multi_array(elem, counts[1:]) for _ in range(counts[0])])

    def _instanceof(self, v, cls: str) -> bool:
        if v is None:
            return False
        if isinstance(v, JObject):
            return self.is_subclass(v.cls, cls)
        if isinstance(v, EnumRef):
            return v.owner == cls or self.is_subclass(v.owner, cls)
        types = _NATIVE_TYPES.get(cls)
        if types is not None:
            return isinstance(v, types)
        return cls == "java/lang/Object"

    def _new(self, cls: str):
        native = _NEW_NATIVE.get(cls)
        if native is not None:
            return native()
        if self.load(cls) is not None:
            self.ensure_init(cls)
        return JObject(cls)

    def _getfield(self, obj, ref: MemberRef, soft: bool):
        if isinstance(obj, JObject):
            if ref.name in obj.fields:
                return obj.fields[ref.name]
            alias = self._alias(ref.owner, ref.name, ref.desc)
            if alias is not None and alias in obj.fields:
                return obj.fields[alias]
            t = ref.desc
            return 0.0 if t in ("F", "D") else 0 if t in ("I", "J", "S", "B", "C", "Z") else None
        if soft and obj is FAILED:
            return FAILED
        raise JavaError(f"getfield {ref.owner}.{ref.name} on {obj!r}")

    def _getstatic(self, ref: MemberRef):
        v = _JDK_STATICS.get((ref.owner, ref.name))
        if v is not None:
            return v
        owner, f = self._field_owner(ref.owner, ref.name)
        if f is None:
            alias = self._alias(ref.owner, ref.name, ref.desc)
            if alias is not None:
                return self._getstatic(MemberRef(ref.owner, alias, ref.desc))
        if f is not None and f.constant is not None:
            return f.constant
        cf = self.load(owner)
        if cf is None:
            if ref.desc == f"L{ref.owner};":
                return EnumRef(ref.owner, ref.name)
            raise JavaError(f"getstatic on missing class {ref.owner}.{ref.name}")
        self.ensure_init(owner)
        store = self.statics.get(owner, {})
        if ref.name in store:
            return store[ref.name]
        if owner in NO_CLINIT or self._init_state.get(owner) == "failed" or \
                ref.desc == f"L{owner};":
            return EnumRef(owner, ref.name)
        t = ref.desc
        return 0.0 if t in ("F", "D") else 0 if t in ("I", "J", "S", "B", "C", "Z") else None

    # -- invocation -----------------------------------------------------------------------

    def _invoke_checked(self, op: int, ref: MemberRef, args: list, frame: _Frame):
        if not frame.soft:
            return self._invoke(op, ref, args)
        if (ref.owner, ref.name) in (("com/google/common/collect/ImmutableMap$Builder", "put"),
                                     ("java/util/Map", "put")) and self.on_map_put is not None:
            receiver, key, value = args
            if value is FAILED or key is FAILED:
                return receiver
            self.on_map_put(key, value)
            return self._invoke(op, ref, args)
        if any(x is FAILED for x in args):
            return FAILED
        budget = self.budget
        try:
            result = self._invoke(op, ref, args)
        except (JavaError, JavaThrow, RecursionError) as e:
            if self.budget < 0:
                self.budget = max(budget, 0)
            self.errors.append((f"{ref.owner}.{ref.name}", str(e)))
            return FAILED
        if self.on_root_call is not None:
            self.on_root_call(ref, args, result)
        return result

    def _init_free_method(self, cf: ClassFile, m) -> bool:
        """Whether a static method touches no static state of its own class but constants (no
        field it writes, no non-constant field it reads, no own static method or instance it
        makes), so running it needs no class initialization."""
        key = (cf.name, m.name, m.desc)
        if key in self._init_free:
            return self._init_free[key]
        free = cf.name in self._init_state
        if not free:
            free = True
            try:
                for op, a, _n in decode(m.code).values():
                    if op in (0xb2, 0xb3, 0xb8, 0xbb):
                        owner = cf.class_name(a) if op == 0xbb else cf.member(a).owner
                        if owner != cf.name:
                            continue
                        if op != 0xb2:
                            free = False
                            break
                        f = cf.fields.get(cf.member(a).name)
                        if f is None or f.constant is None:
                            free = False
                            break
            except Exception:  # noqa: BLE001 — unreadable code: initialize as usual
                free = False
        self._init_free[key] = free
        return free

    def _invoke(self, op: int, ref: MemberRef, args: list):
        intr = _STATIC_INTRINSICS.get((ref.owner, ref.name))
        if op == 0xb8:
            if intr is not None:
                return intr(self, *args)
            cf, m = self.find_method(ref.owner, ref.name, ref.desc, static=True)
            if m is None or m.code is None:
                if self.natives is not None:
                    res = self.natives(self, ref, None, args)
                    if res is not NOT_HANDLED:
                        return res
                raise JavaError(f"no static method {ref.owner}.{ref.name}{ref.desc}")
            if not (self.lazy_static_init and self._init_free_method(cf, m)):
                self.ensure_init(cf.name)
            return self.execute(cf, m, args)

        recv = args[0]
        if recv is None:
            raise JavaError(f"NullPointerException calling {ref.owner}.{ref.name}")
        if op == 0xb7:                                   # invokespecial
            if ref.name == "<init>":
                if isinstance(recv, JObject) and self.load(ref.owner) is not None:
                    cf, m = self.find_method(ref.owner, ref.name, ref.desc)
                    if m is None:
                        raise JavaError(f"no constructor {ref.owner}{ref.desc}")
                    return self.execute(cf, m, args)
                if self.natives is not None:
                    res = self.natives(self, ref, recv, args[1:])
                    if res is not NOT_HANDLED:
                        return res
                return _native_init(self, ref, recv, args[1:])
            if self.load(ref.owner) is not None:
                cf, m = self.find_method(ref.owner, ref.name, ref.desc, static=False)
                if m is not None and m.code is not None:
                    return self.execute(cf, m, args)
            return self._native_virtual(ref, recv, args[1:])

        if isinstance(recv, JObject) and self.load(recv.cls) is not None:
            cf, m = self.find_method(recv.cls, ref.name, ref.desc, static=False)
            if m is not None and m.code is not None:
                return self.execute(cf, m, args)
        if isinstance(recv, Lambda):
            if ref.name in ("equals", "hashCode", "toString"):
                return self._native_virtual(ref, recv, args[1:])
            return self._call_lambda(recv, args[1:])
        return self._native_virtual(ref, recv, args[1:])

    def _call_lambda(self, fn: Lambda, args: list):
        if isinstance(fn, PyFunc):
            return fn.fn(*args)
        h = fn.impl
        full = list(fn.captured) + list(args)
        if h.kind == 8:                                      # constructor reference
            obj = self._new(h.ref.owner)
            self._invoke(0xb7, h.ref, [obj] + full)
            return obj
        if h.kind == 6:
            return self._invoke(0xb8, h.ref, full)
        if h.kind in (5, 9):
            return self._invoke(0xb6, h.ref, full)
        if h.kind == 7:
            return self._invoke(0xb7, h.ref, full)
        raise JavaError(f"unsupported method handle kind {h.kind}")

    def _invokedynamic(self, cf: ClassFile, index: int, stack: list):
        indy = cf.invoke_dynamic(index)
        bsm, bargs = cf.bootstrap_methods[indy.bootstrap]
        argt, _ret = parse_method_desc(indy.desc)
        n = len(argt)
        dyn_args = stack[len(stack) - n:] if n else []
        del stack[len(stack) - n:]
        owner, name = bsm.ref.owner, bsm.ref.name
        if owner == "java/lang/invoke/LambdaMetafactory":
            return Lambda(indy.name, bargs[1], dyn_args)
        if owner == "java/lang/invoke/StringConcatFactory":
            if name == "makeConcatWithConstants":
                recipe = bargs[0]
                consts = iter(bargs[1:])
                vals = iter(dyn_args)
                out = []
                for ch in recipe:
                    if ch == "\x01":
                        out.append(java_str(next(vals)))
                    elif ch == "\x02":
                        out.append(java_str(next(consts)))
                    else:
                        out.append(ch)
                return "".join(out)
            return "".join(java_str(v) for v in dyn_args)
        raise JavaError(f"unsupported invokedynamic bootstrap {owner}.{name}")

    def _native_virtual(self, ref: MemberRef, recv, args: list):
        name = ref.name
        if recv is FAILED:
            raise JavaError("call on failed value")
        if self.natives is not None:
            res = self.natives(self, ref, recv, args)
            if res is not NOT_HANDLED:
                return res
        handler = _VIRTUAL_BY_TYPE.get(type(recv))
        if handler is None:
            for t, h in _VIRTUAL_BY_TYPE.items():
                if isinstance(recv, t):
                    handler = h
                    break
        if handler is not None:
            res = handler(self, recv, name, args)
            if res is not _NOT_HANDLED:
                return res
        if name == "hashCode":
            return i32(hash(recv) if not isinstance(recv, str) else java_hash(recv))
        if name == "equals":
            o = args[0]
            return 1 if (recv is o or (isinstance(recv, (EnumRef, str, int, float)) and recv == o)) \
                else 0
        if name == "toString":
            return java_str(recv)
        if name == "getClass":
            return ClassRef(recv.cls if isinstance(recv, JObject) else "java/lang/Object")
        raise JavaError(f"unsupported call {ref.owner}.{name}{ref.desc} on "
                        f"{type(recv).__name__}")


# ---------------------------------------------------------------------------
# intrinsics
# ---------------------------------------------------------------------------

def _iterable(v):
    if isinstance(v, (JList, JArray, list, tuple)):
        return list(v)
    if isinstance(v, JSet):
        return list(v.keys())
    if isinstance(v, JMap):
        return [MapEntry(k, x) for k, x in v.items()]
    if isinstance(v, JStream):
        return list(v.items)
    raise JavaError(f"not iterable: {v!r}")


_PRIMITIVES = frozenset("ZCFDBSIJ")


def _varargs(args):
    """Guava/JDK `of(...)` overloads: fixed args, possibly ending in a varargs array."""
    out = []
    for i, a in enumerate(args):
        # the varargs array of objects (anewarray names the class bare, `java/lang/Object`;
        # an array of primitives is one element)
        if i == len(args) - 1 and isinstance(a, JArray) and a.elem not in _PRIMITIVES:
            out.extend(a)
        else:
            out.append(a)
    return out


def _list_of(_it, *args):
    return JList(_varargs(args))


def _set_of(_it, *args):
    s = JSet()
    for a in _varargs(args):
        s.add(a)
    return s


def _map_of(_it, *args):
    m = JMap()
    for i in range(0, len(args) - 1, 2):
        m[args[i]] = args[i + 1]
    return m


def _copy_list(_it, src=None):
    return JList(_iterable(src)) if src is not None else JList()


def _copy_set(_it, src=None):
    s = JSet()
    if src is not None and not isinstance(src, ClassRef):
        for a in _iterable(src):
            s.add(a)
    return s


def _copy_map(_it, src=None):
    return JMap(src) if isinstance(src, dict) else JMap()


def _enum_all(it, cls):
    """EnumSet.allOf(Class): the enum's constants as EnumRefs, from its static fields."""
    name = cls.name if isinstance(cls, ClassRef) else None
    s = JSet()
    cf = it.load(name) if name else None
    if cf is not None:
        for f in cf.fields.values():
            if f.desc == f"L{name};" and f.flags & 0x4000:
                s.add(EnumRef(name, f.name))
    return s


def _util_make(it, obj, fn=None):
    if fn is None:                                  # make(Supplier)
        return it.call(obj, [])
    it.call(fn, [obj])
    return obj


def _arrays_set_all(it, arr, fn):
    for i in range(len(arr)):
        arr[i] = it.call(fn, [i])
    return None


def _arrays_fill(_it, arr, *rest):
    v = rest[-1]
    if len(rest) == 3:
        for i in range(rest[0], rest[1]):
            arr[i] = v
    else:
        for i in range(len(arr)):
            arr[i] = v
    return None


def _identifier(ns: str, path: str) -> JObject:
    o = JObject("net/minecraft/resources/Identifier")
    o.fields["namespace"] = ns
    o.fields["path"] = path
    return o


def _identifier_parse(_it, s):
    ns, _, path = s.rpartition(":")
    return _identifier(ns or "minecraft", path)


def _m1(fn):
    return lambda _it, x: fn(x)


def _float_to_int_bits(_it, v):
    return struct.unpack(">i", struct.pack(">f", v))[0]


def _int_bits_to_float(_it, v):
    return struct.unpack(">f", struct.pack(">i", i32(v)))[0]


def _clamp(_it, v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _floor_div(_it, a, b):
    return type(a)(a // b)


def _floor_mod(_it, a, b):
    return type(a)(a % b)


def _math_round(_it, v):
    return _f2i(math.floor(v + 0.5), 64 if isinstance(v, Double) else 32)


def _dbl(fn):
    return lambda _it, *xs: Double(fn(*xs))


def _sin_f(_it, v):
    return f32(math.sin(v))


def _cos_f(_it, v):
    return f32(math.cos(v))


def _typed_minmax(fn):
    def impl(_it, a, b):
        r = fn(a, b)
        return Double(r) if isinstance(a, Double) or isinstance(b, Double) else r
    return impl


def _abs(_it, v):
    r = abs(v)
    return Double(r) if isinstance(v, Double) else Long(r) if isinstance(v, Long) else r


class _Collector:
    """A java.util.stream.Collector of Collectors: what collect() builds."""
    __slots__ = ("kind", "args")

    def __init__(self, kind: str, args=()):
        self.kind, self.args = kind, list(args)


def _stream_of(_it, *args):
    if len(args) == 1 and isinstance(args[0], JArray):
        return JStream(args[0])
    return JStream(args)


def _int_range(closed: bool):
    def rng(_it, a, b):
        return JStream(range(int(a), int(b) + (1 if closed else 0)))
    return rng


_STATIC_INTRINSICS: dict = {
    # java.lang.Math
    ("java/lang/Math", "sin"): _dbl(math.sin), ("java/lang/Math", "cos"): _dbl(math.cos),
    ("java/lang/Math", "tan"): _dbl(math.tan), ("java/lang/Math", "asin"): _dbl(math.asin),
    ("java/lang/Math", "acos"): _dbl(math.acos), ("java/lang/Math", "atan"): _dbl(math.atan),
    ("java/lang/Math", "atan2"): _dbl(math.atan2), ("java/lang/Math", "sqrt"): _dbl(math.sqrt),
    ("java/lang/Math", "pow"): _dbl(math.pow), ("java/lang/Math", "floor"): _dbl(math.floor),
    ("java/lang/Math", "ceil"): _dbl(math.ceil),
    ("java/lang/Math", "toRadians"): _dbl(math.radians),
    ("java/lang/Math", "toDegrees"): _dbl(math.degrees),
    ("java/lang/Math", "abs"): _abs,
    ("java/lang/Math", "max"): _typed_minmax(max), ("java/lang/Math", "min"): _typed_minmax(min),
    ("java/lang/Math", "clamp"): _clamp, ("java/lang/Math", "round"): _math_round,
    ("java/lang/Math", "floorDiv"): _floor_div, ("java/lang/Math", "floorMod"): _floor_mod,
    ("java/lang/Math", "signum"): lambda _it, v: type(v)((v > 0) - (v < 0)),
    # Mth: only the table-based trig (Mth's <clinit> is skipped); the rest is interpreted
    ("net/minecraft/util/Mth", "sin"): _sin_f, ("net/minecraft/util/Mth", "cos"): _cos_f,
    # boxing / number helpers
    ("java/lang/Float", "valueOf"): lambda _it, v: v,
    ("java/lang/Integer", "valueOf"): lambda _it, v: v,
    ("java/lang/Double", "valueOf"): lambda _it, v: v,
    ("java/lang/Long", "valueOf"): lambda _it, v: v,
    ("java/lang/Boolean", "valueOf"): lambda _it, v: v,
    ("java/lang/Float", "floatToIntBits"): _float_to_int_bits,
    ("java/lang/Float", "floatToRawIntBits"): _float_to_int_bits,
    ("java/lang/Float", "intBitsToFloat"): _int_bits_to_float,
    ("java/lang/Float", "isNaN"): lambda _it, v: 1 if v != v else 0,
    ("java/lang/Double", "isNaN"): lambda _it, v: 1 if v != v else 0,
    ("java/lang/Float", "compare"): lambda _it, a, b: (a > b) - (a < b),
    ("java/lang/Integer", "compare"): lambda _it, a, b: (a > b) - (a < b),
    ("java/lang/String", "valueOf"): lambda _it, v: java_str(v),
    ("java/util/Objects", "requireNonNull"): lambda _it, v, *_: v,
    ("java/util/Objects", "toString"):
        lambda _it, v, *d: java_str(v) if v is not None else (d[0] if d else "null"),
    ("java/util/regex/Pattern", "compile"): lambda _it, src, flags=0: JPattern(src, flags),
    ("java/util/regex/Pattern", "matches"):
        lambda it, src, text: 1 if _regex(it, src).rx.fullmatch(java_str(text)) else 0,
    ("java/util/regex/Pattern", "quote"): lambda _it, text: re.escape(text),
    ("java/util/Objects", "equals"): lambda _it, a, b: 1 if (a is b or a == b) else 0,
    # collections
    ("com/google/common/collect/Lists", "newArrayList"): _copy_list,
    ("com/google/common/collect/Maps", "newHashMap"): _copy_map,
    ("com/google/common/collect/Maps", "newLinkedHashMap"): _copy_map,
    ("com/google/common/collect/Maps", "newEnumMap"): _copy_map,
    ("com/google/common/collect/Sets", "newHashSet"): _copy_set,
    ("com/google/common/collect/Sets", "newLinkedHashSet"): _copy_set,
    ("com/google/common/collect/ImmutableList", "of"): _list_of,
    ("com/google/common/collect/ImmutableList", "copyOf"): _copy_list,
    ("com/google/common/collect/ImmutableSet", "of"): _set_of,
    ("com/google/common/collect/ImmutableSet", "copyOf"): _copy_set,
    ("com/google/common/collect/ImmutableMap", "of"): _map_of,
    ("com/google/common/collect/ImmutableMap", "copyOf"): _copy_map,
    ("com/google/common/collect/ImmutableMap", "builder"): lambda _it: MapBuilder(),
    ("java/util/List", "of"): _list_of, ("java/util/List", "copyOf"): _copy_list,
    ("java/util/Set", "of"): _set_of, ("java/util/Set", "copyOf"): _copy_set,
    ("java/util/Map", "of"): _map_of, ("java/util/Map", "copyOf"): _copy_map,
    ("java/util/EnumSet", "allOf"): _enum_all,
    ("java/util/EnumSet", "of"): _set_of,
    ("java/util/EnumSet", "noneOf"): lambda _it, _cls: JSet(),
    ("java/util/EnumSet", "copyOf"): _copy_set,
    ("java/util/Collections", "emptyList"): lambda _it: JList(),
    ("java/util/Collections", "emptyMap"): lambda _it: JMap(),
    ("java/util/Collections", "emptySet"): lambda _it: JSet(),
    ("java/util/Arrays", "setAll"): _arrays_set_all,
    ("java/util/Arrays", "fill"): _arrays_fill,
    ("java/util/Arrays", "asList"): lambda _it, arr: JList(arr),
    ("java/util/Arrays", "stream"): lambda _it, arr, *r: JStream(arr[r[0]:r[1]] if r else arr),
    ("java/util/function/Function", "identity"):
        lambda _it: PyFunc("java/util/function/Function", lambda v: v),
    ("java/util/function/UnaryOperator", "identity"):
        lambda _it: PyFunc("java/util/function/UnaryOperator", lambda v: v),
    ("java/util/stream/Stream", "of"): _stream_of,
    ("java/util/stream/Stream", "empty"): lambda _it: JStream(()),
    ("java/util/stream/IntStream", "of"): _stream_of,
    ("java/util/stream/IntStream", "range"): _int_range(False),
    ("java/util/stream/IntStream", "rangeClosed"): _int_range(True),
    ("java/util/stream/IntStream", "empty"): lambda _it: JStream(()),
    ("java/util/stream/Collectors", "toList"): lambda _it: _Collector("toList"),
    ("java/util/stream/Collectors", "toSet"): lambda _it: _Collector("toSet"),
    ("java/util/stream/Collectors", "toUnmodifiableList"): lambda _it: _Collector("toList"),
    ("java/util/stream/Collectors", "toUnmodifiableSet"): lambda _it: _Collector("toSet"),
    ("java/util/stream/Collectors", "toMap"): lambda _it, *a: _Collector("toMap", a),
    ("java/util/stream/Collectors", "toUnmodifiableMap"): lambda _it, *a: _Collector("toMap", a),
    ("java/util/stream/Collectors", "joining"): lambda _it, *a: _Collector("joining", a),
    # Minecraft runtime helpers whose classes are not initialized
    ("net/minecraft/Util", "make"): _util_make,
    ("net/minecraft/util/Util", "make"): _util_make,
    ("net/minecraft/resources/Identifier", "withDefaultNamespace"):
        lambda _it, p: _identifier("minecraft", p),
    ("net/minecraft/resources/Identifier", "fromNamespaceAndPath"):
        lambda _it, ns, p: _identifier(ns, p),
    ("net/minecraft/resources/Identifier", "parse"): _identifier_parse,
    # the same before 26.1, when it was ResourceLocation: a mod made for 1.21 calls these from
    # the static fields of its model classes, and a 26.x client jar no longer has the class
    ("net/minecraft/resources/ResourceLocation", "withDefaultNamespace"):
        lambda _it, p: _identifier("minecraft", p),
    ("net/minecraft/resources/ResourceLocation", "fromNamespaceAndPath"):
        lambda _it, ns, p: _identifier(ns, p),
    ("net/minecraft/resources/ResourceLocation", "tryBuild"):
        lambda _it, ns, p: _identifier(ns, p),
    ("net/minecraft/resources/ResourceLocation", "parse"): _identifier_parse,
    ("net/minecraft/resources/ResourceLocation", "tryParse"): _identifier_parse,
    ("java/util/Collections", "newSetFromMap"): lambda _it, _m: JSet(),
}

_JDK_STATICS = {
    ("java/util/Locale", "ROOT"): EnumRef("java/util/Locale", "ROOT"),
    ("java/lang/Float", "MAX_VALUE"): 3.4028234663852886e38,
    ("java/lang/Float", "MIN_VALUE"): 1.401298464324817e-45,
    ("java/lang/Integer", "MAX_VALUE"): 2147483647,
    ("java/lang/Integer", "MIN_VALUE"): -2147483648,
}


def _native_init(it: Interpreter, ref: MemberRef, recv, args: list):
    """Constructors of JDK classes: collections copy their argument, JOML vectors store
    components, everything else (Object, Record, Enum, exceptions) is a no-op."""
    owner = ref.owner
    if isinstance(recv, JList) and args and not isinstance(args[0], int):
        recv.extend(_iterable(args[0]))
    elif isinstance(recv, JMap) and args and isinstance(args[0], dict):
        recv.update(args[0])
    elif isinstance(recv, JSet) and args and not isinstance(args[0], int):
        for a in _iterable(args[0]):
            recv.add(a)
    elif isinstance(recv, JStringBuilder) and args and isinstance(args[0], str):
        recv.parts = [args[0]]
    elif isinstance(recv, JObject) and owner.startswith("org/joml/Vector"):
        comps = "xyzw"
        if len(args) == 1 and isinstance(args[0], JObject):
            recv.fields.update(args[0].fields)
        else:
            vals = args if len(args) > 1 else list(args) * 3
            for c, v in zip(comps, vals):
                recv.fields[c] = v
    elif owner == "java/lang/Enum" and isinstance(recv, JObject) and len(args) >= 2:
        # every enum constructor ends here: `super(name, ordinal)`. Keeping both lets a
        # `switch` over the enum work, since javac compiles one into a lookup by ordinal.
        recv.fields["$name"], recv.fields["$ordinal"] = args[0], args[1]
    elif isinstance(recv, JObject) and args and isinstance(args[0], str):
        recv.fields.setdefault("message", args[0])
    return None


def _v_list(it: Interpreter, recv, name: str, args: list):
    if name == "clone":
        # `values()` of an enum hands out a copy of its private $VALUES array
        return JArray(recv.elem, recv) if isinstance(recv, JArray) else JList(recv)
    if name == "add":
        if len(args) == 2:
            recv.insert(args[0], args[1])
            return None
        recv.append(args[0])
        return 1
    if name == "get":
        return recv[args[0]]
    if name == "set":
        old = recv[args[0]]
        recv[args[0]] = args[1]
        return old
    if name == "size":
        return len(recv)
    if name == "isEmpty":
        return 0 if recv else 1
    if name == "iterator":
        return JIterator(recv)
    if name == "contains":
        return 1 if args[0] in recv else 0
    if name == "addAll":
        recv.extend(_iterable(args[-1]))
        return 1
    if name == "clear":
        recv.clear()
        return None
    if name == "remove":
        if isinstance(args[0], int) and not isinstance(args[0], bool):
            return recv.pop(args[0])
        if args[0] in recv:
            recv.remove(args[0])
            return 1
        return 0
    if name == "indexOf":
        return recv.index(args[0]) if args[0] in recv else -1
    if name == "forEach":
        for v in list(recv):
            it.call(args[0], [v])
        return None
    if name == "stream":
        return JStream(recv)
    if name in ("toArray",):
        return JArray("Ljava/lang/Object;", recv)
    if name in ("getFirst",):
        return recv[0]
    if name in ("getLast",):
        return recv[-1]
    return _NOT_HANDLED


def _v_map(it: Interpreter, recv, name: str, args: list):
    if name == "put":
        old = recv.get(args[0])
        recv[args[0]] = args[1]
        return recv if isinstance(recv, MapBuilder) else old
    if name in ("build", "buildOrThrow", "buildKeepingLast"):
        return JMap(recv)
    if name == "get":
        return recv.get(args[0])
    if name == "getOrDefault":
        return recv.get(args[0], args[1])
    if name == "containsKey":
        return 1 if args[0] in recv else 0
    if name == "remove":
        return recv.pop(args[0], None)
    if name == "putAll":
        recv.update(args[0])
        return recv if isinstance(recv, MapBuilder) else None
    if name == "entrySet":
        s = JSet()
        for k, v in recv.items():
            s.add(MapEntry(k, v))
        return s
    if name == "keySet":
        s = JSet()
        for k in recv:
            s.add(k)
        return s
    if name == "values":
        return JList(recv.values())
    if name == "isEmpty":
        return 0 if recv else 1
    if name == "size":
        return len(recv)
    if name == "forEach":
        for k, v in list(recv.items()):
            it.call(args[0], [k, v])
        return None
    if name == "computeIfAbsent":
        if args[0] not in recv:
            recv[args[0]] = it.call(args[1], [args[0]])
        return recv[args[0]]
    if name == "clear":
        recv.clear()
        return None
    return _NOT_HANDLED


def _v_set(it: Interpreter, recv, name: str, args: list):
    if name == "add":
        return 1 if recv.add(args[0]) else 0
    if name == "contains":
        return 1 if args[0] in recv else 0
    if name == "size":
        return len(recv)
    if name == "isEmpty":
        return 0 if recv else 1
    if name == "iterator":
        return JIterator(recv.keys())
    if name == "remove":
        return 1 if recv.pop(args[0], _NOT_HANDLED) is not _NOT_HANDLED else 0
    if name == "addAll":
        for a in _iterable(args[0]):
            recv.add(a)
        return 1
    if name == "stream":
        return JStream(recv.keys())
    if name == "forEach":
        for v in list(recv.keys()):
            it.call(args[0], [v])
        return None
    if name == "containsAll":
        return 1 if all(a in recv for a in _iterable(args[0])) else 0
    return _NOT_HANDLED


def _v_iterator(_it, recv, name: str, _args):
    if name == "hasNext":
        return 1 if recv.i < len(recv.items) else 0
    if name == "next":
        if recv.i >= len(recv.items):
            raise JavaError("NoSuchElementException")
        v = recv.items[recv.i]
        recv.i += 1
        return v
    return _NOT_HANDLED


def _v_entry(_it, recv, name: str, _args):
    if name == "getKey":
        return recv.key
    if name == "getValue":
        return recv.value
    return _NOT_HANDLED


def _v_stream(it: Interpreter, recv, name: str, args: list):
    """Stream / IntStream / DoubleStream over a materialized list (the streams mods build in
    static initializers are short and finite)."""
    items = recv.items
    if name in ("map", "mapToObj", "mapToInt", "mapToLong", "mapToDouble", "asDoubleStream"):
        return JStream([it.call(args[0], [v]) for v in items] if args else items)
    if name in ("boxed", "sequential", "parallel", "unordered", "onClose"):
        return recv
    if name == "filter":
        return JStream([v for v in items if it.call(args[0], [v])])
    if name == "flatMap":
        out = []
        for v in items:
            sub = it.call(args[0], [v])
            out += sub.items if isinstance(sub, JStream) else []
        return JStream(out)
    if name == "peek":
        for v in items:
            it.call(args[0], [v])
        return recv
    if name in ("forEach", "forEachOrdered"):
        for v in items:
            it.call(args[0], [v])
        return None
    if name == "limit":
        return JStream(items[:int(args[0])])
    if name == "skip":
        return JStream(items[int(args[0]):])
    if name == "distinct":
        out = []
        for v in items:
            if v not in out:
                out.append(v)
        return JStream(out)
    if name == "sorted" and not args:
        try:
            return JStream(sorted(items))
        except TypeError:
            return recv
    if name in ("anyMatch", "allMatch", "noneMatch"):
        hits = [bool(it.call(args[0], [v])) for v in items]
        r = any(hits) if name == "anyMatch" else all(hits) if name == "allMatch" else \
            not any(hits)
        return 1 if r else 0
    if name == "count":
        return Long(len(items))
    if name == "sum":
        return sum(items) if items else 0
    if name in ("toList",):
        return JList(items)
    if name == "toArray":
        arr = it.call(args[0], [len(items)]) if args else None
        elem = arr.elem if isinstance(arr, JArray) else "Ljava/lang/Object;"
        return JArray(elem, items)
    if name == "iterator":
        return JIterator(items)
    if name == "collect" and len(args) == 1 and isinstance(args[0], _Collector):
        c = args[0]
        if c.kind == "toSet":
            return JSet(items)
        if c.kind == "toList":
            return JList(items)
        if c.kind == "toMap":
            out = JMap()
            for v in items:
                out[it.call(c.args[0], [v])] = it.call(c.args[1], [v])
            return out
        if c.kind == "joining":
            sep = c.args[0] if c.args else ""
            return sep.join(java_str(v) for v in items)
    if name == "reduce" and len(args) == 2:
        acc = args[0]
        for v in items:
            acc = it.call(args[1], [acc, v])
        return acc
    return _NOT_HANDLED



def _v_str(_it, recv, name: str, args: list):
    if name == "length":
        return len(recv)
    if name == "charAt":
        return ord(recv[args[0]])
    if name == "equals":
        return 1 if recv == args[0] else 0
    if name == "hashCode":
        return java_hash(recv)
    if name == "isEmpty":
        return 0 if recv else 1
    if name == "startsWith":
        return 1 if recv.startswith(args[0]) else 0
    if name == "endsWith":
        return 1 if recv.endswith(args[0]) else 0
    if name == "contains":
        return 1 if args[0] in recv else 0
    if name == "concat":
        return recv + args[0]
    if name == "substring":
        return recv[args[0]:args[1]] if len(args) == 2 else recv[args[0]:]
    if name == "indexOf" and isinstance(args[0], str):
        return recv.find(args[0])
    if name == "toLowerCase":
        return recv.lower()
    if name == "toUpperCase":
        return recv.upper()
    if name == "trim":
        return recv.strip("".join(chr(c) for c in range(33)))
    if name == "matches":
        return 1 if _regex(_it, args[0]).rx.fullmatch(recv) else 0
    if name in ("replaceAll", "replaceFirst"):
        return _regex(_it, args[0]).rx.sub(_java_replacement(java_str(args[1])), recv,
                                           count=1 if name == "replaceFirst" else 0)
    if name == "split":
        return JArray("java/lang/String",
                      _java_split(_regex(_it, args[0]).rx, recv, args[1] if len(args) > 1 else 0))
    if name in ("strip", "isBlank"):
        return recv.strip() if name == "strip" else (0 if recv.strip() else 1)
    if name == "lastIndexOf" and isinstance(args[0], str):
        return recv.rfind(args[0])
    if name == "replace" and len(args) == 2:
        a, b = args
        return recv.replace(chr(a) if isinstance(a, int) else java_str(a),
                            chr(b) if isinstance(b, int) else java_str(b))
    if name == "toString" or name == "intern":
        return recv
    return _NOT_HANDLED


def _v_number(_it, recv, name: str, _args):
    if name in ("intValue", "shortValue", "byteValue"):
        return _f2i(recv, 32) if isinstance(recv, float) else i32(recv)
    if name == "floatValue":
        return f32(float(recv))
    if name == "doubleValue":
        return Double(float(recv))
    if name == "longValue":
        return Long(_f2i(recv, 64)) if isinstance(recv, float) else Long(recv)
    if name == "booleanValue":
        return recv
    return _NOT_HANDLED


def _v_builder(_it, recv, name: str, args: list):
    if name == "append":
        recv.parts.append(java_str(args[0]))
        return recv
    if name == "toString":
        return "".join(recv.parts)
    if name == "length":
        return len("".join(recv.parts))
    return _NOT_HANDLED


def _v_enum(it, recv, name: str, args: list):
    if name == "name" or name == "toString" or name == "getSerializedName":
        return recv.name.lower() if name == "getSerializedName" else recv.name
    if name == "equals":
        return 1 if recv == args[0] else 0
    if name == "hashCode":
        return java_hash(recv.name)
    if name == "ordinal":
        return _enum_ordinal(it, recv)
    return _NOT_HANDLED


def _enum_ordinal(it: Interpreter, ref: EnumRef) -> int:
    """The declaration index of an enum constant we never built: its class lists its constants
    as fields in order, which is what an ordinal is."""
    from .jvm_class import ACC_ENUM
    cf = it.load(ref.owner)
    names = [n for n, f in (cf.fields.items() if cf is not None else ())
             if f.flags & ACC_ENUM]
    return names.index(ref.name) if ref.name in names else 0


def _v_pattern(_it, recv: JPattern, name: str, args: list):
    if name == "matcher":
        return JMatcher(recv, java_str(args[0]))
    if name == "split":
        return JArray("java/lang/String", _java_split(recv.rx, java_str(args[0]),
                                                      args[1] if len(args) > 1 else 0))
    if name in ("pattern", "toString"):
        return recv.source
    return _NOT_HANDLED


def _v_matcher(_it, recv: JMatcher, name: str, args: list):
    rx, text = recv.pattern.rx, recv.text
    if name in ("matches", "lookingAt", "find"):
        if name == "find" and args:
            recv.pos = args[0]
        recv.m = rx.fullmatch(text) if name == "matches" else rx.match(text) \
            if name == "lookingAt" else rx.search(text, recv.pos)
        if recv.m is not None:
            recv.pos = recv.m.end() + (1 if recv.m.end() == recv.m.start() else 0)
        return 1 if recv.m is not None else 0
    if name in ("replaceAll", "replaceFirst"):
        return rx.sub(_java_replacement(java_str(args[0])), text,
                      count=1 if name == "replaceFirst" else 0)
    if name == "reset":
        recv.m, recv.pos = None, 0
        if args:
            recv.text = java_str(args[0])
        return recv
    if name == "groupCount":
        return rx.groups
    if recv.m is None:
        raise JavaError("no match found")
    if name == "group":
        return recv.m.group(args[0] if args else 0)
    if name in ("start", "end"):
        return getattr(recv.m, name)(args[0] if args else 0)
    return _NOT_HANDLED


def _v_jobject(it: Interpreter, recv, name: str, args: list):
    if recv.cls.startswith("org/joml/Vector"):
        if name in ("x", "y", "z", "w"):
            return recv.fields.get(name, 0.0)
    if recv.cls == "net/minecraft/resources/Identifier":
        if name == "getPath":
            return recv.fields["path"]
        if name == "getNamespace":
            return recv.fields["namespace"]
        if name == "toString":
            return f"{recv.fields['namespace']}:{recv.fields['path']}"
    if "$ordinal" in recv.fields:                    # an enum constant we did build
        if name == "ordinal":
            return recv.fields["$ordinal"]
        if name in ("name", "toString"):
            return recv.fields.get("$name", "")
        if name == "getSerializedName":
            return str(recv.fields.get("$name", "")).lower()
    return _NOT_HANDLED


_VIRTUAL_BY_TYPE = {
    MapBuilder: _v_map, JMap: _v_map, JList: _v_list, JArray: _v_list, JSet: _v_set,
    JIterator: _v_iterator, MapEntry: _v_entry, JStream: _v_stream, str: _v_str,
    int: _v_number, float: _v_number, Long: _v_number, Double: _v_number,
    JStringBuilder: _v_builder, EnumRef: _v_enum, JObject: _v_jobject,
    JPattern: _v_pattern, JMatcher: _v_matcher,
}
