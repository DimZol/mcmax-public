# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""`minecraft:` assets the game version in use no longer has, read from the other versions
installed next to it.

A mod or a pack is made against one game version and names that version's vanilla models and
textures: a 1.21.1 mod's farmland-like block takes `block/template_farmland` as its parent and
its spawn eggs `item/template_spawn_egg`; 26.x renamed the first and dropped the second, along
with textures like `block/quartz_pillar`. Played on its own version the asset is whole, so the
files exist — just in another client jar. Every launcher keeps the jars of the versions it has
run, and `vanilla.find_minecraft_jars` finds them.

`LegacyVanillaPack` sits at the bottom of the source stack and answers only what every source
above it missed, only in the `minecraft` namespace, and never lists anything: the asset lists
stay those of the version in use. The jars are tried closest to that version first — older
ones newest first (the most recent form of a file that was removed), then newer ones.
A small table also renames the templates 26.x moved, so they resolve with no other jar at all.
"""

from __future__ import annotations

import json
import logging
import os
import zipfile
from typing import Optional

from .mc_model import ResourcePack, ZipResourcePack, split_id

log = logging.getLogger("mcmax")

# Vanilla parents that moved, as the model JSON that stands in for the old id: the new
# template with the old texture variables mapped onto its own.
RENAMED_MODELS = {
    # 26.x: farmland is one of the indented cube templates (15 px high, dirt sides and bottom)
    "block/template_farmland": {
        "parent": "minecraft:block/template_cube_bottom_top_indented",
        "textures": {"particle": "#dirt", "bottom": "#dirt", "side": "#dirt"}},
}

_VERSION_MEMO: dict = {}


def _world_version(jar: str) -> Optional[int]:
    """The data version of a client jar (`version.json` `world_version`), which orders
    releases and snapshots alike; None for a jar without one (not a client jar)."""
    try:
        key = (jar, os.path.getmtime(jar))
    except OSError:
        return None
    if key not in _VERSION_MEMO:
        value = None
        try:
            with zipfile.ZipFile(jar) as z:
                info = json.loads(z.read("version.json").decode("utf-8"))
            v = info.get("world_version") if isinstance(info, dict) else None
            value = v if isinstance(v, int) else None
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            value = None
        _VERSION_MEMO[key] = value
    return _VERSION_MEMO[key]


def legacy_jars(active_jar: str, installed: Optional[dict] = None) -> list:
    """The client jars installed besides `active_jar`, in the order they are consulted: older
    versions newest first, then newer versions oldest first. `installed` ({version: jar}) is
    found with vanilla.find_minecraft_jars when not given."""
    if installed is None:
        try:
            from .vanilla import find_minecraft_jars
            installed = find_minecraft_jars()
        except Exception:  # noqa: BLE001 - no launcher folders is just no legacy jars
            installed = {}
    active = _world_version(active_jar) if active_jar else None
    try:
        same = os.path.normcase(os.path.abspath(active_jar)) if active_jar else ""
    except (TypeError, ValueError):
        same = ""
    found = []
    for jar in installed.values():
        if os.path.normcase(os.path.abspath(jar)) == same:
            continue
        v = _world_version(jar)
        if v is None or v == active:
            continue
        found.append((v, jar))
    if active is None:
        return [j for _v, j in sorted(found, reverse=True)]
    older = sorted((x for x in found if x[0] < active), reverse=True)
    newer = sorted(x for x in found if x[0] > active)
    return [j for _v, j in older + newer]


# Opened older jars, shared by every stack built in the session (one per Add): a jar's name
# list is read once, not on every add.
_OPEN: dict = {}


def _open_jar(jar: str, cache_dir: Optional[str]) -> Optional[ZipResourcePack]:
    try:
        key = (jar, os.path.getmtime(jar), cache_dir)
    except OSError:
        return None
    if key not in _OPEN:
        pack = ZipResourcePack(jar, cache_dir=cache_dir)
        try:
            pack._ensure_open()
        except (OSError, zipfile.BadZipFile) as exc:
            log.warning("McMax: older Minecraft %s unreadable: %s", jar, exc)
            pack = None
        _OPEN[key] = pack
    return _OPEN[key]


def close_all() -> None:
    """Close the older jars every stack shares (before the cache is cleared, when the add-on
    stops): on Windows an open file cannot be deleted or replaced. They open again on the next
    miss."""
    for pack in list(_OPEN.values()):
        if pack is not None:
            pack.close()
    _OPEN.clear()


class LegacyVanillaPack(ResourcePack):
    """The `minecraft:` models, textures and files of other installed versions, for what the
    sources above miss (see the module docstring). Jars open on the first miss."""

    def __init__(self, jars: list, cache_dir: Optional[str] = None):
        self._jars = list(jars)
        self._cache_dir = cache_dir
        self._opened: Optional[list] = None

    def _each(self) -> list:
        if self._opened is None:
            self._opened = []
            for jar in self._jars:
                pack = _open_jar(jar, self._cache_dir)
                if pack is not None:
                    self._opened.append(pack)
        return self._opened

    @staticmethod
    def _vanilla(name: str, category: str) -> bool:
        return split_id(name, category)[0] == "minecraft"

    def load_model(self, name: str) -> Optional[dict]:
        if not self._vanilla(name, "models"):
            return None
        path = split_id(name, "models")[1]
        if path in RENAMED_MODELS:
            return json.loads(json.dumps(RENAMED_MODELS[path]))
        for pack in self._each():
            model = pack.load_model(name)
            if model is not None:
                return model
        return None

    def texture_path(self, name: str) -> Optional[str]:
        if not self._vanilla(name, "textures") or not self._cache_dir:
            return None
        for pack in self._each():
            path = pack.texture_path(name)
            if path and os.path.isfile(path):
                return path
        return None

    def load_texture_meta(self, name: str) -> Optional[dict]:
        if not self._vanilla(name, "textures"):
            return None
        for pack in self._each():
            meta = pack.load_texture_meta(name)
            if meta is not None:
                return meta
        return None

    def open_asset(self, ns: str, rel: str) -> Optional[bytes]:
        if ns != "minecraft":
            return None
        for pack in self._each():
            data = pack.open_asset(ns, rel)
            if data is not None:
                return data
        return None

    def has_asset(self, ns: str, rel: str) -> bool:
        return ns == "minecraft" and any(p.has_asset(ns, rel) for p in self._each())

    def namespaces(self) -> set:
        return set()

    def close(self):
        """Forget the jars; they stay open for the next stack (see _OPEN)."""
        self._opened = None
