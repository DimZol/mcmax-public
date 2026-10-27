# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Auto-detection of Minecraft installations (client.jar) across launchers.

Ported from MiBlend's Resource_Packs.py (find_mc / Launchers), without bpy.
Returns the versions found and the paths of their .jar files, so the user can pick the source
of the vanilla assets. Plain stdlib, tested standalone.
"""

from __future__ import annotations

import os
import platform
import re
from typing import Optional

# Relative paths of the version folders inside the home directory (or %APPDATA%).
LAUNCHERS = {
    "Windows": {
        "Mojang": ".minecraft\\versions",
        "Prism Launcher": "PrismLauncher\\libraries\\com\\mojang\\minecraft",
        "New_Modrinth": "ModrinthApp\\meta\\versions",
        "Old_Modrinth": "com.modrinth.theseus\\meta\\versions",
        "TL Legacy": ".tlauncher\\legacy\\Minecraft\\game\\versions",
    },
    "Linux": {
        "Mojang": ".minecraft/versions",
        "Prism Launcher": ".local/share/PrismLauncher/libraries/com/mojang/minecraft",
        "New_Modrinth": ".local/share/ModrinthApp/meta/versions",
    },
    "Darwin": {
        "Mojang": "Library/Application Support/minecraft/versions",
        "Prism Launcher": "Library/Application Support/PrismLauncher/libraries/com/mojang/minecraft",
        "New_Modrinth": "Library/Application Support/ModrinthApp/meta/versions",
    },
}

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?")


def version_key(version: str) -> tuple:
    """Sort key of versions: releases (1.21.4) compare by their numbers, snapshots go last,
    by name. Keeps names of different shapes comparable."""
    m = _VERSION_RE.match(version)
    if m:
        return (1, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), "")
    return (0, 0, 0, 0, version)  # snapshots / unparsable names: below releases, alphabetical


def _base_dir() -> str:
    if platform.system() == "Windows":
        return os.getenv("APPDATA") or os.path.expanduser("~")
    return os.path.expanduser("~")


def find_minecraft_jars(extra_dirs: Optional[list[str]] = None) -> dict[str, str]:
    """Find client.jar files of the known launchers.

    The layout is the same everywhere: <versions>/<version>/<...>.jar. Returns
    {version: jar_path}; on a version clash the first one found wins.
    extra_dirs: more version folders to look in (a custom instance, say).
    """
    result: dict[str, str] = {}
    base = _base_dir()
    launchers = LAUNCHERS.get(platform.system(), {})

    search_dirs = [os.path.join(base, rel.replace("\\", os.sep)) for rel in launchers.values()]
    if extra_dirs:
        search_dirs = list(extra_dirs) + search_dirs

    for versions_dir in search_dirs:
        try:
            entries = os.listdir(versions_dir)
        except OSError:                  # missing, or a folder the user may not read
            continue
        for entry in entries:
            inst_dir = os.path.join(versions_dir, entry)
            try:
                jar = next((f for f in sorted(os.listdir(inst_dir)) if f.endswith(".jar")),
                           None)
            except OSError:              # a file, or a folder the user may not read
                continue
            if not jar:
                continue
            version = entry
            if version not in result:
                result[version] = os.path.join(inst_dir, jar)
    return result


_FORMATS: dict = {}


def resource_pack_format(jar_path: str) -> Optional[int]:
    """The resource pack format of a client jar (`version.json` `pack_version`): an int in
    older versions, `resource_major` since the split into major/minor. None when unknown.
    Cached per file state: opening the jar costs a tenth of a second, and every source stack
    asks."""
    import json
    import zipfile
    try:
        st = os.stat(jar_path)
        key = (os.path.abspath(jar_path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    if key in _FORMATS:
        return _FORMATS[key]
    value = None
    try:
        with zipfile.ZipFile(jar_path) as z:
            info = json.loads(z.read("version.json").decode("utf-8"))
        pv = info.get("pack_version") if isinstance(info, dict) else None
        value = pv.get("resource_major", pv.get("resource")) if isinstance(pv, dict) else pv
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        value = None
    _FORMATS[key] = value if isinstance(value, int) else None
    return _FORMATS[key]


_VERSION_IDS: dict = {}


def jar_version(path: str) -> Optional[str]:
    """The game version of a client jar or unpacked assets folder: `version.json` `id`
    (`1.21.4`, `26.1`), else None. Cached per file and modification time — the UI asks on
    every redraw."""
    import json
    import zipfile
    try:
        key = (os.path.abspath(path), os.path.getmtime(path))
    except OSError:
        return None
    if key not in _VERSION_IDS:
        version = None
        try:
            if os.path.isdir(path):
                with open(os.path.join(path, "version.json"), "rb") as f:
                    info = json.loads(f.read().decode("utf-8"))
            else:
                with zipfile.ZipFile(path) as z:
                    info = json.loads(z.read("version.json").decode("utf-8"))
            value = info.get("id") if isinstance(info, dict) else None
            version = value if isinstance(value, str) and value else None
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            version = None
        _VERSION_IDS[key] = version
    return _VERSION_IDS[key]


def latest_minecraft_jar(extra_dirs: Optional[list[str]] = None) -> Optional[tuple[str, str]]:
    """(version, jar_path) of the newest version found, or None."""
    jars = find_minecraft_jars(extra_dirs)
    if not jars:
        return None
    version = max(jars, key=version_key)
    return version, jars[version]


# The launchers' library folders (Maven layout: <group>/<artifact>/<version>/<jar>), relative
# to the home directory (or %APPDATA%).
LIBRARY_DIRS = {
    "Windows": (".minecraft\\libraries", "PrismLauncher\\libraries",
                "ModrinthApp\\meta\\libraries", "com.modrinth.theseus\\meta\\libraries",
                ".tlauncher\\legacy\\Minecraft\\game\\libraries"),
    "Linux": (".minecraft/libraries", ".local/share/PrismLauncher/libraries",
              ".local/share/ModrinthApp/meta/libraries"),
    "Darwin": ("Library/Application Support/minecraft/libraries",
               "Library/Application Support/PrismLauncher/libraries",
               "Library/Application Support/ModrinthApp/meta/libraries"),
}


def _library_roots(near) -> list:
    """`libraries` folders: the ones above the given files first (the client jar of the
    sources, a mod jar in a launcher instance), then those of the known launchers."""
    roots = []
    for path in near:
        d = os.path.dirname(os.path.abspath(path)) if path else ""
        for _ in range(8):
            if not d:
                break
            for cand in ((d,) if os.path.basename(d).lower() == "libraries" else ()) + \
                    (os.path.join(d, "libraries"), os.path.join(d, "meta", "libraries")):
                if cand not in roots and os.path.isdir(cand):
                    roots.append(cand)
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    base = _base_dir()
    for rel in LIBRARY_DIRS.get(platform.system(), ()):
        cand = os.path.join(base, rel.replace("\\", os.sep))
        if cand not in roots and os.path.isdir(cand):
            roots.append(cand)
    return roots


def _library_version_key(version: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:4])


def find_library(group: str, artifact: str, near=()) -> Optional[str]:
    """The newest `<artifact>-<version>.jar` of a library the launchers download with the game
    (`org.joml`, `joml`), looking in the `libraries` folders near `near` first. None when no
    launcher has it."""
    rel = os.path.join(*group.split("."), artifact)
    for root in _library_roots(near):
        folder = os.path.join(root, rel)
        try:
            versions = sorted(os.listdir(folder), key=_library_version_key, reverse=True)
        except OSError:
            continue
        for version in versions:
            jar = os.path.join(folder, version, f"{artifact}-{version}.jar")
            if os.path.isfile(jar):
                return jar
    return None
