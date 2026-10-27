# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""The two colors of a mod's spawn eggs, read from the mod's bytecode.

Before Minecraft 1.21.5 a spawn egg is one shared model (`item/template_spawn_egg`: a grey egg
and its spots, tintindex 0 and 1) colored in code: the mod registers each egg as
`new SpawnEggItem(type, 0xPRIMARY, 0xSECONDARY, properties)` (or Forge's/NeoForge's
`ForgeSpawnEggItem` / `DeferredSpawnEggItem`). The colors are two integer constants in the
class that registers it, and the egg's registry name is a string next to them. Two shapes
cover the mods seen in practice:

  * the registry name, then a lambda that builds the item with the two colors in its body
    (`register("pyromancer_spawn_egg", () -> new DeferredSpawnEggItem(PYROMANCER, 0x.., 0x..,
    new Item.Properties()))`) — Iron's Spells, Ars Nouveau, Alex's Mobs, Supplementaries;
  * a helper of the mod taking the colors as arguments, called with the mob's name and both
    constants (`registerMob("box_turtle", 0x7F8439, 0x5D612A, ...)`) — Aquaculture.

Pure Python, no bpy; cached per jar in memory.
"""

from __future__ import annotations

import logging
import zipfile
from typing import Optional

log = logging.getLogger("mcmax")

_MEMO: dict = {}


def _int_const(cf, op: int, arg) -> Optional[int]:
    if 0x02 <= op <= 0x08:                      # iconst_m1 .. iconst_5
        return op - 0x03
    if op in (0x10, 0x11):                      # bipush / sipush
        return arg
    if op in (0x12, 0x13):                      # ldc / ldc_w
        value = cf.constant(arg)
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    return None


def _events(cf, method) -> list:
    """The method's constants and calls in order: ("int", v), ("str", s), ("call", owner,
    name, desc), ("lambda", method name)."""
    from .jvm_class import decode
    out = []
    for _pc, (op, arg, _nxt) in sorted(decode(method.code).items()):
        value = _int_const(cf, op, arg)
        if value is not None:
            out.append(("int", value))
        elif op in (0x12, 0x13):
            value = cf.constant(arg)
            if isinstance(value, str):
                out.append(("str", value))
        elif op in (0xb6, 0xb7, 0xb8, 0xb9):
            ref = cf.member(arg)
            out.append(("call", ref.owner, ref.name, ref.desc))
        elif op == 0xba:
            try:
                indy = cf.invoke_dynamic(arg)
                _handle, args = cf.bootstrap_methods[indy.bootstrap]
            except (IndexError, KeyError, TypeError, ValueError):
                continue
            target = next((a.ref.name for a in args if hasattr(a, "ref")), None)
            if target:
                out.append(("lambda", target))
    return out


def _is_egg_ctor(event) -> bool:
    """A call that makes a spawn egg from two colors: the constructor of a `*SpawnEgg*` class,
    or a library factory named for it (Moonlight's `newSpawnEgg`)."""
    return (event[0] == "call" and "II" in event[3].split(")")[0]
            and (("SpawnEgg" in event[1] and event[2] == "<init>")
                 or "SpawnEgg" in event[2] or event[2] in ("addEgg", "registerEgg")))


def _int_args(desc: str) -> int:
    from .jvm_class import parse_method_desc
    try:
        args, _ret = parse_method_desc(desc)
    except (ValueError, IndexError):
        return 0
    return sum(1 for a in args if a in ("I", "S", "B"))


def _ctor_colors(events: list) -> Optional[tuple]:
    """The two color constants of the spawn egg call in a method body: the last two integer
    constants not taken by another call before it (`stacksTo(64)` on the properties)."""
    ints: list = []
    for ev in events:
        if _is_egg_ctor(ev):
            if len(ints) >= 2:
                return ints[-2] & 0xFFFFFF, ints[-1] & 0xFFFFFF
            return None
        if ev[0] == "int":
            ints.append(ev[1])
        elif ev[0] == "call":
            taken = _int_args(ev[3])
            if taken:
                del ints[-taken:]
    return None


def jar_egg_colors(jar_path: str) -> dict:
    """{registry name or mob name: (primary, secondary)} of the spawn eggs a mod jar
    registers (see the module docstring)."""
    if jar_path in _MEMO:
        return _MEMO[jar_path]
    from .jvm_class import parse_class
    out: dict = {}
    try:
        with zipfile.ZipFile(jar_path) as z:
            for name in z.namelist():
                if not name.endswith(".class"):
                    continue
                data = z.read(name)
                if b"SpawnEgg" not in data and b"Egg" not in data:
                    continue
                try:
                    cf = parse_class(data)
                except Exception:  # noqa: BLE001 - an unreadable class registers nothing
                    continue
                _scan_class(cf, out)
    except (OSError, zipfile.BadZipFile) as exc:
        log.warning("McMax: spawn egg colors of %s not read: %s", jar_path, exc)
    _MEMO[jar_path] = out
    return out


def _scan_class(cf, out: dict) -> None:
    bodies = {m.name: _events(cf, m) for m in cf.methods if m.code}
    lambdas = {}      # lambda method name -> colors its body constructs an egg with
    helpers = set()   # methods taking the colors as arguments
    for mname, events in bodies.items():
        if not any(_is_egg_ctor(e) for e in events):
            continue
        colors = _ctor_colors(events)
        if colors is None:
            helpers.add(mname)
        elif mname.startswith("lambda$"):
            lambdas[mname] = colors
        else:
            _named_in_place(events, out)
    # a helper may build the egg in a lambda of its own: the helper is the one whose body
    # creates that lambda
    for mname, events in bodies.items():
        if any(e[0] == "lambda" and e[1] in helpers for e in events):
            helpers.add(mname)
    for events in bodies.values():
        last_str = None
        pending: list = []        # (string, ints after it)
        for ev in events:
            if ev[0] == "str":
                last_str = ev[1]
                pending.append([ev[1], []])
            elif ev[0] == "int" and pending:
                pending[-1][1].append(ev[1])
            elif ev[0] == "lambda" and ev[1] in lambdas and last_str:
                out.setdefault(last_str, lambdas[ev[1]])
            elif ev[0] == "call" and ev[1] == cf.name and ev[2] in helpers and pending:
                text, ints = pending[-1]
                if len(ints) >= 2:
                    out.setdefault(text, (ints[0] & 0xFFFFFF, ints[1] & 0xFFFFFF))
                pending = []


def _named_in_place(events: list, out: dict) -> None:
    """A method that makes its eggs itself (Quark's `addEgg(module, type, 0x.., 0x.., ...)`
    after registering the mob): each egg's colors go to every string the method names since
    the previous egg — the mob's name among them."""
    seen: list = []
    ints: list = []
    for ev in events:
        if ev[0] == "str":
            seen.append(ev[1])
        elif ev[0] == "int":
            ints.append(ev[1])
        elif _is_egg_ctor(ev):
            if len(ints) >= 2:
                for text in seen:
                    out.setdefault(text, (ints[-2] & 0xFFFFFF, ints[-1] & 0xFFFFFF))
            seen, ints = [], []
        elif ev[0] == "call":
            taken = _int_args(ev[3])
            if taken:
                del ints[-taken:]


def egg_colors(item_id: str, jars: list) -> Optional[tuple]:
    """(primary, secondary) of a mod's spawn egg item (`ns:box_turtle_spawn_egg`,
    `ns:spawn_egg_grizzly_bear`, `ns:drygmy_se`), or None when no jar says."""
    name = item_id.rpartition(":")[2].rsplit("/", 1)[-1]
    keys = [name]
    for suffix in ("_spawn_egg", "_se"):
        if name.endswith(suffix):
            keys.append(name[: -len(suffix)])
    if name.startswith("spawn_egg_"):
        keys.append(name[len("spawn_egg_"):])
    for jar in jars:
        table = jar_egg_colors(jar)
        for key in keys:
            if key in table:
                return table[key]
    return None
