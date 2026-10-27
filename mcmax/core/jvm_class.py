# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Minimal Java class-file reader (pure Python, no dependencies).

Parses just what the jar model extractor (`jar_models`) needs: the constant pool, fields with
their `ConstantValue`, methods with their `Code` bytes, and the class `BootstrapMethods` table
(for `invokedynamic` string concatenation and lambdas). Instructions are decoded lazily by
`decode()` into (pc, opcode, operands) tuples.

Reference: JVM Specification, chapter 4 (class file format) and chapter 6 (instruction set).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional


class ClassFormatError(ValueError):
    pass


# constant pool tags
CONSTANT_Utf8 = 1
CONSTANT_Integer = 3
CONSTANT_Float = 4
CONSTANT_Long = 5
CONSTANT_Double = 6
CONSTANT_Class = 7
CONSTANT_String = 8
CONSTANT_Fieldref = 9
CONSTANT_Methodref = 10
CONSTANT_InterfaceMethodref = 11
CONSTANT_NameAndType = 12
CONSTANT_MethodHandle = 15
CONSTANT_MethodType = 16
CONSTANT_Dynamic = 17
CONSTANT_InvokeDynamic = 18
CONSTANT_Module = 19
CONSTANT_Package = 20

ACC_STATIC = 0x0008
ACC_ENUM = 0x4000       # on a field: one of its class's enum constants


@dataclass
class MemberRef:
    """A resolved Fieldref / Methodref / InterfaceMethodref."""
    owner: str        # internal class name, e.g. net/minecraft/client/model/geom/PartPose
    name: str
    desc: str


@dataclass
class MethodHandle:
    kind: int
    ref: MemberRef


@dataclass
class InvokeDynamic:
    bootstrap: int    # index into ClassFile.bootstrap_methods
    name: str
    desc: str


@dataclass
class Method:
    name: str
    desc: str
    flags: int
    code: Optional[bytes] = None
    max_locals: int = 0
    handlers: list = field(default_factory=list)   # (start, end, handler, catch_type or None)

    @property
    def is_static(self) -> bool:
        return bool(self.flags & ACC_STATIC)


@dataclass
class Field:
    name: str
    desc: str
    flags: int
    constant: object = None


@dataclass
class ClassFile:
    name: str
    super_name: Optional[str]
    interfaces: list
    cp: list
    fields: dict             # name -> Field
    methods: list            # [Method]
    bootstrap_methods: list  # [(MethodHandle, [args])]

    def method(self, name: str, desc: Optional[str] = None) -> Optional[Method]:
        for m in self.methods:
            if m.name == name and (desc is None or m.desc == desc):
                return m
        return None

    def methods_named(self, name: str) -> list:
        return [m for m in self.methods if m.name == name]

    # constant pool accessors -------------------------------------------------------------

    def utf8(self, i: int) -> str:
        return self.cp[i][1]

    def class_name(self, i: int) -> str:
        return self.utf8(self.cp[i][1])

    def member(self, i: int) -> MemberRef:
        _, (ci, nti) = self.cp[i]
        n, d = self.cp[nti][1]
        return MemberRef(self.class_name(ci), self.utf8(n), self.utf8(d))

    def constant(self, i: int):
        """A loadable constant (ldc): int/float/long/double as Python numbers, String as str,
        Class as ("class", name), MethodType/MethodHandle as their resolved records."""
        tag, val = self.cp[i]
        if tag in (CONSTANT_Integer, CONSTANT_Float, CONSTANT_Long, CONSTANT_Double):
            return val
        if tag == CONSTANT_String:
            return self.utf8(val)
        if tag == CONSTANT_Class:
            return ("class", self.utf8(val))
        if tag == CONSTANT_MethodType:
            return ("methodtype", self.utf8(val))
        if tag == CONSTANT_MethodHandle:
            return self.method_handle(i)
        return None

    def method_handle(self, i: int) -> MethodHandle:
        _, (kind, ref) = self.cp[i]
        return MethodHandle(kind, self.member(ref))

    def invoke_dynamic(self, i: int) -> InvokeDynamic:
        _, (bsm, nti) = self.cp[i]
        n, d = self.cp[nti][1]
        return InvokeDynamic(bsm, self.utf8(n), self.utf8(d))


def parse_class(data: bytes) -> ClassFile:
    if data[:4] != b"\xca\xfe\xba\xbe":
        raise ClassFormatError("not a class file")
    try:
        return _parse(data)
    except (struct.error, IndexError) as e:
        raise ClassFormatError(f"truncated class file: {e}") from e


def _parse(b: bytes) -> ClassFile:
    p = 8
    (n,) = struct.unpack_from(">H", b, p)
    p += 2
    cp: list = [None] * n
    i = 1
    while i < n:
        tag = b[p]
        p += 1
        if tag == CONSTANT_Utf8:
            (ln,) = struct.unpack_from(">H", b, p)
            cp[i] = (tag, _modified_utf8(b[p + 2:p + 2 + ln]))
            p += 2 + ln
        elif tag == CONSTANT_Integer:
            cp[i] = (tag, struct.unpack_from(">i", b, p)[0])
            p += 4
        elif tag == CONSTANT_Float:
            cp[i] = (tag, struct.unpack_from(">f", b, p)[0])
            p += 4
        elif tag == CONSTANT_Long:
            cp[i] = (tag, struct.unpack_from(">q", b, p)[0])
            p += 8
            i += 1
        elif tag == CONSTANT_Double:
            cp[i] = (tag, struct.unpack_from(">d", b, p)[0])
            p += 8
            i += 1
        elif tag in (CONSTANT_Class, CONSTANT_String, CONSTANT_MethodType, CONSTANT_Module,
                     CONSTANT_Package):
            cp[i] = (tag, struct.unpack_from(">H", b, p)[0])
            p += 2
        elif tag in (CONSTANT_Fieldref, CONSTANT_Methodref, CONSTANT_InterfaceMethodref,
                     CONSTANT_NameAndType, CONSTANT_Dynamic, CONSTANT_InvokeDynamic):
            cp[i] = (tag, struct.unpack_from(">HH", b, p))
            p += 4
        elif tag == CONSTANT_MethodHandle:
            cp[i] = (tag, (b[p], struct.unpack_from(">H", b, p + 1)[0]))
            p += 3
        else:
            raise ClassFormatError(f"bad constant tag {tag} at #{i}")
        i += 1

    def utf8(k):
        return cp[k][1]

    _flags, this_i, super_i, icount = struct.unpack_from(">HHHH", b, p)
    p += 8
    name = utf8(cp[this_i][1])
    super_name = utf8(cp[super_i][1]) if super_i else None
    interfaces = [utf8(cp[struct.unpack_from(">H", b, p + 2 * k)[0]][1]) for k in range(icount)]
    p += 2 * icount

    fields = {}
    (count,) = struct.unpack_from(">H", b, p)
    p += 2
    for _ in range(count):
        flags, ni, di, ac = struct.unpack_from(">HHHH", b, p)
        p += 8
        f = Field(utf8(ni), utf8(di), flags)
        for _ in range(ac):
            an, al = struct.unpack_from(">HI", b, p)
            if utf8(an) == "ConstantValue":
                (ci,) = struct.unpack_from(">H", b, p + 6)
                tag, val = cp[ci]
                f.constant = utf8(val) if tag == CONSTANT_String else val
            p += 6 + al
        fields[f.name] = f

    methods = []
    (count,) = struct.unpack_from(">H", b, p)
    p += 2
    for _ in range(count):
        flags, ni, di, ac = struct.unpack_from(">HHHH", b, p)
        p += 8
        m = Method(utf8(ni), utf8(di), flags)
        for _ in range(ac):
            an, al = struct.unpack_from(">HI", b, p)
            if utf8(an) == "Code":
                q = p + 6
                _max_stack, max_locals, code_len = struct.unpack_from(">HHI", b, q)
                q += 8
                m.code = bytes(b[q:q + code_len])
                m.max_locals = max_locals
                q += code_len
                (hc,) = struct.unpack_from(">H", b, q)
                q += 2
                for _ in range(hc):
                    s, e, h, ct = struct.unpack_from(">HHHH", b, q)
                    q += 8
                    m.handlers.append((s, e, h, utf8(cp[ct][1]) if ct else None))
            p += 6 + al
        methods.append(m)

    bootstrap = []
    (count,) = struct.unpack_from(">H", b, p)
    p += 2
    for _ in range(count):
        an, al = struct.unpack_from(">HI", b, p)
        if utf8(an) == "BootstrapMethods":
            q = p + 6
            (nb,) = struct.unpack_from(">H", b, q)
            q += 2
            for _ in range(nb):
                ref, na = struct.unpack_from(">HH", b, q)
                q += 4
                args = list(struct.unpack_from(f">{na}H", b, q))
                q += 2 * na
                bootstrap.append((ref, args))
        p += 6 + al

    cf = ClassFile(name, super_name, interfaces, cp, fields, methods, [])
    cf.bootstrap_methods = [(cf.method_handle(ref), [cf.constant(a) for a in args])
                            for ref, args in bootstrap]
    return cf


def _modified_utf8(raw: bytes) -> str:
    """Java 'modified UTF-8': NUL as C0 80, supplementary chars as surrogate pairs."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.replace(b"\xc0\x80", b"\x00").decode("utf-8", "surrogatepass")


# ---------------------------------------------------------------------------
# descriptors
# ---------------------------------------------------------------------------

def parse_method_desc(desc: str) -> "tuple[list[str], str]":
    """`(IFLjava/lang/String;[F)V` -> (['I', 'F', 'Ljava/lang/String;', '[F'], 'V')."""
    args = []
    i = 1
    while desc[i] != ")":
        j = i
        while desc[j] == "[":
            j += 1
        if desc[j] == "L":
            j = desc.index(";", j)
        args.append(desc[i:j + 1])
        i = j + 1
    return args, desc[i + 1:]


def slot_size(t: str) -> int:
    """Local-variable slots a value of descriptor type `t` occupies (long/double take two)."""
    return 2 if t in ("J", "D") else 1


# ---------------------------------------------------------------------------
# instruction decoding
# ---------------------------------------------------------------------------

# operand byte lengths for fixed-size opcodes (everything absent is 0)
_OPERANDS = {
    0x10: 1, 0x11: 2, 0x12: 1, 0x13: 2, 0x14: 2,
    0x15: 1, 0x16: 1, 0x17: 1, 0x18: 1, 0x19: 1,
    0x36: 1, 0x37: 1, 0x38: 1, 0x39: 1, 0x3a: 1,
    0x84: 2, 0xa9: 1,
    0xb2: 2, 0xb3: 2, 0xb4: 2, 0xb5: 2, 0xb6: 2, 0xb7: 2, 0xb8: 2, 0xb9: 4, 0xba: 4,
    0xbb: 2, 0xbc: 1, 0xbd: 2, 0xc0: 2, 0xc1: 2, 0xc5: 3,
    0xc8: 4, 0xc9: 4,
}
for _op in range(0x99, 0xa9):            # if* / if_icmp* / goto / jsr
    _OPERANDS[_op] = 2
_OPERANDS[0xc6] = _OPERANDS[0xc7] = 2    # ifnull / ifnonnull


def decode(code: bytes) -> dict:
    """pc -> (opcode, operands, next_pc). Operands:
      * branches: absolute target pc
      * tableswitch: (default, low, [targets]); lookupswitch: (default, {key: target})
      * iinc: (index, delta); wide: (opcode, index[, delta])
      * everything else: the raw unsigned/signed immediate(s)."""
    out = {}
    pc = 0
    n = len(code)
    while pc < n:
        op = code[pc]
        if op == 0xaa:                                         # tableswitch
            q = (pc + 4) & ~3
            default, low, high = struct.unpack_from(">iii", code, q)
            targets = [pc + t for t in struct.unpack_from(f">{high - low + 1}i", code, q + 12)]
            nxt = q + 12 + 4 * (high - low + 1)
            out[pc] = (op, (pc + default, low, targets), nxt)
        elif op == 0xab:                                       # lookupswitch
            q = (pc + 4) & ~3
            default, npairs = struct.unpack_from(">ii", code, q)
            pairs = struct.unpack_from(f">{2 * npairs}i", code, q + 8)
            table = {pairs[2 * k]: pc + pairs[2 * k + 1] for k in range(npairs)}
            nxt = q + 8 + 8 * npairs
            out[pc] = (op, (pc + default, table), nxt)
        elif op == 0xc4:                                       # wide
            wop = code[pc + 1]
            (idx,) = struct.unpack_from(">H", code, pc + 2)
            if wop == 0x84:
                (delta,) = struct.unpack_from(">h", code, pc + 4)
                out[pc] = (op, (wop, idx, delta), pc + 6)
            else:
                out[pc] = (op, (wop, idx), pc + 4)
        else:
            ln = _OPERANDS.get(op, 0)
            nxt = pc + 1 + ln
            if op == 0x10:
                operands = struct.unpack_from(">b", code, pc + 1)[0]
            elif op == 0x11:
                operands = struct.unpack_from(">h", code, pc + 1)[0]
            elif op == 0x12 or op in (0x15, 0x16, 0x17, 0x18, 0x19,
                                      0x36, 0x37, 0x38, 0x39, 0x3a, 0xa9, 0xbc):
                operands = code[pc + 1]
            elif op == 0x84:
                operands = (code[pc + 1], struct.unpack_from(">b", code, pc + 2)[0])
            elif 0x99 <= op <= 0xa8 or op in (0xc6, 0xc7):
                operands = pc + struct.unpack_from(">h", code, pc + 1)[0]
            elif op in (0xc8, 0xc9):
                operands = pc + struct.unpack_from(">i", code, pc + 1)[0]
            elif op == 0xc5:
                operands = (struct.unpack_from(">H", code, pc + 1)[0], code[pc + 3])
            elif ln >= 2:
                operands = struct.unpack_from(">H", code, pc + 1)[0]
            else:
                operands = None
            out[pc] = (op, operands, nxt)
        pc = out[pc][2]
    return out
