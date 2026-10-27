# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Minecraft's names in mapped mod jars, translated to Mojang's.

A mod built for Forge up to 1.20.x calls Minecraft's members by their SRG names
(`m_85836_`) while the classes keep Mojang's names; a Fabric or Quilt mod uses Fabric's
intermediary names for both (`net/minecraft/class_4587`, `method_22903`). Code that emulates
Minecraft by Mojang's names (be_render's fake runtime) needs those names translated, which
takes the mapping files the launchers keep for the game version:

  * Mojang's own mappings (`client-<version>-mappings.txt`, ProGuard format: Mojang name ->
    obfuscated name), downloaded by the Forge and NeoForge installers;
  * MCP config (`mcp_config-<version>-*`: obfuscated -> SRG, tsrg2) for Forge;
  * intermediary (`intermediary-<version>.jar`: obfuscated <-> intermediary, tiny v1) for
    Fabric and Quilt.

Joined on the obfuscated names, they give {SRG or intermediary member name: Mojang name} and,
for intermediary, {intermediary class: Mojang class}. Member names of both are unique across
the game, so a member maps by its name alone. The result is cached as JSON per version and
kind. `Remapper.apply` rewrites a parsed class file in place. Pure Python, no bpy.
"""

from __future__ import annotations

import json
import logging
import os
import re
import zipfile
from typing import Optional

from .mc_model import write_atomic

log = logging.getLogger("mcmax")

_FORMAT = 1
_PRIMITIVES = {"void": "V", "boolean": "Z", "byte": "B", "char": "C", "short": "S", "int": "I",
               "long": "J", "float": "F", "double": "D"}
_INTERMEDIARY_CLASS = re.compile(r"net/minecraft/class_\d+(?:\$class_\d+)*")
_SRG_MEMBER = re.compile(r"^[mf]_\d+_$")
_INTERMEDIARY_MEMBER = re.compile(r"^(?:method|field|comp)_\d+$")


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------

def _desc(type_name: str, to_obf: dict) -> str:
    dims = 0
    while type_name.endswith("[]"):
        dims += 1
        type_name = type_name[:-2]
    prim = _PRIMITIVES.get(type_name)
    if prim is not None:
        return "[" * dims + prim
    cls = type_name.replace(".", "/")
    return "[" * dims + f"L{to_obf.get(cls, cls)};"


def parse_mojang(text: str):
    """Mojang's ProGuard mappings -> (classes {obf: mojang}, methods {(obf class, obf name,
    obf descriptor): mojang name}, fields {(obf class, obf name): mojang name})."""
    classes, raw_methods, fields = {}, [], {}
    cur = None
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        if not line[0].isspace():
            moj, _, obf = line.rstrip(":").partition(" -> ")
            cur = obf.replace(".", "/")
            classes[cur] = moj.replace(".", "/")
            continue
        left, _, obf_name = line.strip().partition(" -> ")
        if "(" in left:
            left = re.sub(r"^\d+:\d+:", "", left)
            ret, _, rest = left.partition(" ")
            name = rest[:rest.index("(")]
            params = rest[rest.index("(") + 1:rest.rindex(")")]
            raw_methods.append((cur, obf_name, name, params, ret))
        else:
            _type, _, name = left.partition(" ")
            fields[(cur, obf_name)] = name
    to_obf = {m: o for o, m in classes.items()}
    methods = {}
    for cls, obf_name, name, params, ret in raw_methods:
        desc = "(" + "".join(_desc(p, to_obf) for p in params.split(",") if p) + ")" + \
            _desc(ret, to_obf)
        methods[(cls, obf_name, desc)] = name
    return classes, methods, fields


def join_srg(tsrg: str, mojang) -> dict:
    """{SRG member name: Mojang name} from a tsrg2 file (obfuscated -> SRG)."""
    _classes, methods, fields = mojang
    out = {}
    cur = None
    for line in tsrg.splitlines():
        if not line or line.startswith("tsrg"):
            continue
        if not line.startswith("\t"):
            cur = line.split()[0]
            continue
        if line.startswith("\t\t"):
            continue                                   # parameters, `static`
        parts = line.split()
        if len(parts) >= 3 and parts[1].startswith("("):           # method
            name = methods.get((cur, parts[0], parts[1]))
            srg = parts[2]
        elif len(parts) >= 2:                                      # field
            name = fields.get((cur, parts[0]))
            srg = parts[1]
        else:
            continue
        if name and _SRG_MEMBER.match(srg):
            out[srg] = name
    return out


def join_intermediary(tiny: str, mojang) -> tuple:
    """({intermediary class: Mojang class}, {intermediary member: Mojang name}) from a tiny v1
    file (official -> intermediary)."""
    classes, methods, fields = mojang
    cls_out, mem_out = {}, {}
    for line in tiny.splitlines():
        parts = line.split("\t")
        if parts[0] == "CLASS" and len(parts) >= 3:
            moj = classes.get(parts[1])
            if moj:
                cls_out[parts[2]] = moj
        elif parts[0] == "METHOD" and len(parts) >= 5:
            name = methods.get((parts[1], parts[3], parts[2]))
            if name:
                mem_out[parts[4]] = name
        elif parts[0] == "FIELD" and len(parts) >= 5:
            name = fields.get((parts[1], parts[3]))
            if name:
                mem_out[parts[4]] = name
    return cls_out, mem_out


# ---------------------------------------------------------------------------
# finding the files
# ---------------------------------------------------------------------------

def _find(roots: list, rel_dir: str, version: str, pattern: str) -> Optional[str]:
    rx = re.compile(pattern)
    for root in roots:
        base = os.path.join(root, *rel_dir.split("/"))
        try:
            dirs = sorted(d for d in os.listdir(base) if d == version or
                          d.startswith(version + "-"))
        except OSError:
            continue
        for d in dirs:
            try:
                names = sorted(os.listdir(os.path.join(base, d)))
            except OSError:
                continue
            for n in names:
                if rx.match(n):
                    return os.path.join(base, d, n)
    return None


def mapping_files(version: str, near=()) -> dict:
    """{"mojang", "srg", "intermediary": path or None} for a game version."""
    from .vanilla import _library_roots
    roots = _library_roots(near)
    v = re.escape(version)
    return {
        "mojang": _find(roots, "net/minecraft/client", version,
                        rf"^client-{v}(-[\d.]+)?-mappings\.txt$"),
        "srg": _find(roots, "de/oceanlabs/mcp/mcp_config", version,
                     rf"^mcp_config-{v}-[\d.]+(-mappings\.txt|\.zip)$"),
        "intermediary": _find(roots, "net/fabricmc/intermediary", version,
                              rf"^intermediary-{v}\.jar$"),
    }


def _read_srg(path: str) -> Optional[str]:
    if path.endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as z:
                return z.read("config/joined.tsrg").decode("utf-8", "replace")
        except (OSError, KeyError, zipfile.BadZipFile):
            return None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _read_tiny(path: str) -> Optional[str]:
    try:
        with zipfile.ZipFile(path) as z:
            return z.read("mappings/mappings.tiny").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


# ---------------------------------------------------------------------------
# loading (cached) and applying
# ---------------------------------------------------------------------------

class Remapper:
    """Rewrites the Minecraft names of a parsed class file to Mojang's."""

    def __init__(self, classes: Optional[dict] = None, members: Optional[dict] = None):
        self.classes = dict(classes or {})
        self.members = dict(members or {})

    def __bool__(self) -> bool:
        return bool(self.classes or self.members)

    def merge(self, other: "Remapper") -> None:
        self.classes.update(other.classes)
        self.members.update(other.members)

    def name(self, s: str) -> str:
        """A class name, member name or descriptor, translated."""
        if not isinstance(s, str):
            return s
        if s in self.classes:
            return self.classes[s]
        if s in self.members:
            return self.members[s]
        if "net/minecraft/class_" in s:
            return _INTERMEDIARY_CLASS.sub(lambda m: self.classes.get(m.group(0), m.group(0)), s)
        return s

    def apply(self, cf) -> None:
        """Translate a jvm_class.ClassFile in place: its constant pool strings, its methods'
        and fields' names and types, its superclass and interfaces."""
        for i, entry in enumerate(cf.cp):
            if isinstance(entry, tuple) and entry and entry[0] == 1:
                new = self.name(entry[1])
                if new is not entry[1] and new != entry[1]:
                    cf.cp[i] = (1, new)
        for m in cf.methods:
            m.name = self.name(m.name)
            m.desc = self.name(m.desc)
        fields = {}
        for name, f in cf.fields.items():
            f.name = self.name(name)
            f.desc = self.name(f.desc)
            fields[f.name] = f
        cf.fields.clear()
        cf.fields.update(fields)
        cf.super_name = self.name(cf.super_name) if cf.super_name else cf.super_name
        cf.interfaces[:] = [self.name(i) for i in cf.interfaces]
        # the BootstrapMethods table is resolved when the class is read: its method handles
        # (lambda bodies, constructor references) and method types are translated too
        for handle, args in cf.bootstrap_methods:
            self._handle(handle)
            for k, a in enumerate(args):
                if hasattr(a, "ref"):
                    self._handle(a)
                elif isinstance(a, tuple) and len(a) == 2 and a[0] in ("methodtype", "class"):
                    args[k] = (a[0], self.name(a[1]))

    def _handle(self, handle) -> None:
        ref = handle.ref
        ref.owner, ref.name, ref.desc = self.name(ref.owner), self.name(ref.name), \
            self.name(ref.desc)


def mapped_kind(loader: str, mc_version: str) -> Optional[str]:
    """"srg" (Forge up to 1.20.x), "intermediary" (Fabric, Quilt) or None (Mojang's names:
    NeoForge, Forge 1.20.5+, and every loader from 26.1 on, whose game is not obfuscated)."""
    if re.match(r"\d{2}\.", mc_version or ""):
        return None
    if loader in ("fabric", "quilt"):
        return "intermediary"
    if loader == "forge":
        m = re.match(r"1\.(\d+)(?:\.(\d+))?", mc_version or "")
        if m and (int(m.group(1)), int(m.group(2) or 0)) < (20, 5):
            return "srg"
    return None


# A game version as it appears in a range, a file name or a manifest. Minecraft went from
# 1.21.x to 26.x, so `1.22.9` and above are mods' own versions, never the game's.
_GAME_VERSION = re.compile(r"(?<![\d.])(1\.(?:[0-9]|1[0-9]|2[01])(?:\.\d+)?|\d{2}\.\d+(?:\.\d+)?)"
                           r"(?![\d.])")


def game_version(text: str) -> str:
    """The first plain game version a mod's dependency range names (`>=1.20.1`, `[1.20.1,
    1.21)`, `~1.20.1`)."""
    m = _GAME_VERSION.search(text or "")
    return m.group(1) if m else ""


def _version_hint(path: str) -> str:
    """The game version a jar's file name or manifest names (`Botania-1.20.1-455-FORGE`,
    `Implementation-Version: 2.1.13-1.20.1`), for mods whose metadata states none."""
    v = game_version(re.sub(r"\d{2}\.\d+", "", os.path.basename(path or "")))
    if v:
        return v
    try:
        with zipfile.ZipFile(path) as z:
            mf = z.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    m = re.search(r"^Implementation-Version:\s*(.+)$", mf, re.MULTILINE)
    return game_version(m.group(1)) if m else ""


def detect_kind(path: str, limit: int = 300) -> Optional[str]:
    """"srg" or "intermediary" from what a mod jar's own classes call (`m_85836_`,
    `net/minecraft/class_4587`), None when they call Minecraft by Mojang's names."""
    srg = re.compile(rb"[^A-Za-z0-9_][mf]_\d{4,6}_[^A-Za-z0-9_]")
    try:
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith(".class")
                     and not n.startswith("META-INF/")][:limit]
            for n in names:
                data = z.read(n)
                if b"net/minecraft/class_" in data:
                    return "intermediary"
                if srg.search(data):
                    return "srg"
    except (OSError, KeyError, zipfile.BadZipFile):
        pass
    return None


def _key(version: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def available_versions(kind: str, near=()) -> list:
    """Game versions whose mapping files of a kind the launchers keep (both Mojang's and the
    other), oldest first."""
    from .vanilla import _library_roots

    def versions(rel_dir: str) -> set:
        out = set()
        for root in _library_roots(near):
            try:
                names = os.listdir(os.path.join(root, *rel_dir.split("/")))
            except OSError:
                continue
            for d in names:
                v = re.match(r"^(1\.\d+(?:\.\d+)?|\d{2}\.\d+(?:\.\d+)?)(?:-|$)", d)
                if v:
                    out.add(v.group(1))
        return out
    other = "de/oceanlabs/mcp/mcp_config" if kind == "srg" else "net/fabricmc/intermediary"
    found = versions("net/minecraft/client") & versions(other)
    if kind == "srg":
        found = {v for v in found if _key(v) < (1, 20, 5)}
    return sorted(found, key=_key)


def pick_version(kind: str, hint: str, near=()) -> Optional[str]:
    """The mapping version to use for a mod made for `hint`: that version when its files are
    there, else the nearest one (`1.20` -> `1.20.1`). SRG and intermediary names stay the same
    for a member across game versions, so a near version translates almost every name."""
    have = available_versions(kind, near)
    if not have:
        return None
    if hint in have:
        return hint
    if not hint:
        return have[-1]
    same = [v for v in have if v.startswith(hint + ".")]
    if same:
        return same[0]
    h = _key(hint)

    def dist(v):
        k = _key(v)
        return (abs(k[1] - h[1]) if len(k) > 1 and len(h) > 1 else 99,
                abs((k[2] if len(k) > 2 else 0) - (h[2] if len(h) > 2 else 0)))
    return min(have, key=dist)


_MEMO: dict = {}


def load(kind: str, version: str, near=(), cache_dir: Optional[str] = None) \
        -> Optional[Remapper]:
    """The Remapper of one kind ("srg" | "intermediary") for a game version, or None when the
    launchers lack its mapping files (logged once)."""
    key = (kind, version)
    if key in _MEMO:
        return _MEMO[key]
    path = os.path.join(cache_dir, "mappings", f"{version}_{kind}_v{_FORMAT}.json") \
        if cache_dir else None
    rm = None
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            rm = Remapper(data.get("classes"), data.get("members"))
        except (OSError, ValueError):
            rm = None
    if rm is None:
        rm = _build(kind, version, near)
        if rm is not None and path:
            try:
                write_atomic(path, json.dumps({"classes": rm.classes, "members": rm.members}))
            except OSError:
                pass
    _MEMO[key] = rm
    return rm


def _build(kind: str, version: str, near) -> Optional[Remapper]:
    files = mapping_files(version, near)
    other = files.get(kind)
    if not files["mojang"] or not other:
        log.warning("McMax: no %s mappings for Minecraft %s among the launchers' libraries "
                    "(Mojang's: %s, %s: %s): code of mods mapped so cannot be run", kind,
                    version, files["mojang"] or "missing", kind, other or "missing")
        return None
    try:
        with open(files["mojang"], encoding="utf-8", errors="replace") as f:
            mojang = parse_mojang(f.read())
    except OSError:
        return None
    if kind == "srg":
        text = _read_srg(other)
        return Remapper({}, join_srg(text, mojang)) if text else None
    text = _read_tiny(other)
    if not text:
        return None
    classes, members = join_intermediary(text, mojang)
    return Remapper(classes, members)


def mod_kind(info) -> tuple:
    """(kind, game version hint) of a mod (ModInfo): what its metadata states, else what its
    file name, manifest and classes tell."""
    stated = game_version(info.mc_version)
    hint = stated or _version_hint(getattr(info, "path", ""))
    if info.loader in ("neoforge",):
        return None, hint
    if hint:
        kind = mapped_kind(info.loader, hint)
        if kind is not None or stated:
            return kind, hint
    if info.loader in ("forge", "fabric", "quilt") and getattr(info, "path", ""):
        return detect_kind(info.path), hint
    return None, hint


def for_mods(infos: list, near=(), cache_dir: Optional[str] = None) -> Optional[Remapper]:
    """One Remapper for every mapped mod among `infos` (ModInfo): their game versions' SRG
    and intermediary names together (the two never clash). None when no mod is mapped."""
    out = Remapper()
    done = set()
    for info in infos:
        kind, hint = mod_kind(info)
        if kind is None:
            continue
        version = pick_version(kind, hint, near)
        if version is None:
            if (kind, hint) not in done:
                log.warning("McMax: no %s mappings among the launchers' libraries (%s needs "
                            "Minecraft %s's): its code cannot be run", kind, info.mod_id,
                            hint or "its game version")
            done.add((kind, hint))
            continue
        if (kind, version) in done:
            continue
        done.add((kind, version))
        rm = load(kind, version, near, cache_dir)
        if rm is not None:
            out.merge(rm)
    return out or None


__all__ = ["Remapper", "for_mods", "load", "mapped_kind", "mod_kind", "detect_kind",
           "pick_version", "available_versions", "game_version", "mapping_files",
           "parse_mojang", "join_srg", "join_intermediary"]
