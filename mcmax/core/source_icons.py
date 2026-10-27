# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
The picture that stands for a resource pack or a mod on disk (a .zip/.jar or a folder):

  * a mod's logo from its metadata — Fabric `fabric.mod.json` / Quilt `quilt.mod.json` `icon`
    (a path, or sizes -> paths), (Neo)Forge `META-INF/(neoforge.)mods.toml` `logoFile`;
  * a pack's `pack.png`;
  * conventional files: `assets/<mod id>/icon.png` / `logo.png` (also under `textures/`),
    `icon.png` / `logo.png`, else the only picture in the source's root (Quark's
    `proxypack.png`).

The first candidate that exists wins; metadata pointing at a missing file (a template's
`examplemod.png`) just falls through. Pure Python (stdlib), no bpy.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import zipfile
from typing import Callable, Optional

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
# Bump when the lookup finds pictures it did not before, so cached "no picture" results expire.
RULES_VERSION = 2
_TOML_LOGO = re.compile(r"""^\s*logoFile\s*=\s*["']([^"']+)["']""", re.M)
_TOML_MOD_ID = re.compile(r"""^\s*modId\s*=\s*["']([^"']+)["']""", re.M)
_LARGEST_ICON = 128          # of the sizes a mod offers, the largest up to this one


def _json(raw: bytes) -> Optional[dict]:
    try:
        data = json.loads(raw.decode("utf-8-sig", "replace"), strict=False)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def pick_sized(icon) -> Optional[str]:
    """A Fabric/Quilt `icon` value -> one path: the path itself, or of {"16": path, "128": path}
    the largest size up to 128 (else the smallest)."""
    if isinstance(icon, str):
        return icon
    if not isinstance(icon, dict):
        return None
    sizes = []
    for key, value in icon.items():
        try:
            if isinstance(value, str):
                sizes.append((int(key), value))
        except (TypeError, ValueError):
            continue
    if not sizes:
        return None
    fitting = [s for s in sizes if s[0] <= _LARGEST_ICON]
    return (max(fitting) if fitting else min(sizes))[1]


def icon_candidates(read: Callable[[str], Optional[bytes]], root_names=()) -> list:
    """Paths (relative to the source root) that may hold the source's picture, best first.
    root_names: the file names in the source's root, for the only-picture fallback."""
    out: list = []
    ids: list = []
    raw = read("fabric.mod.json")
    data = _json(raw) if raw else None
    if data:
        out.append(pick_sized(data.get("icon")))
        ids.append(data.get("id"))
    raw = read("quilt.mod.json")
    data = _json(raw) if raw else None
    if data:
        loader = data.get("quilt_loader") if isinstance(data.get("quilt_loader"), dict) else {}
        metadata = loader.get("metadata") if isinstance(loader.get("metadata"), dict) else {}
        out.append(pick_sized(metadata.get("icon")))
        ids.append(loader.get("id"))
    for toml in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
        raw = read(toml)
        if raw:
            text = raw.decode("utf-8", "replace")
            out += _TOML_LOGO.findall(text)
            ids += _TOML_MOD_ID.findall(text)
    out.append("pack.png")
    for mod_id in ids:
        if isinstance(mod_id, str) and mod_id:
            out += [f"assets/{mod_id}/icon.png", f"assets/{mod_id}/logo.png",
                    f"assets/{mod_id}/textures/logo.png", f"assets/{mod_id}/textures/icon.png"]
    out += ["icon.png", "logo.png"]
    root_images = [n for n in root_names if n.lower().endswith(IMAGE_EXTS)]
    if len(root_images) == 1:
        out += root_images
    clean = []
    for cand in out:
        if isinstance(cand, str) and cand.strip():
            rel = cand.strip().replace("\\", "/").lstrip("/")
            if rel.lower().endswith(IMAGE_EXTS) and rel not in clean:
                clean.append(rel)
    return clean


def _find(read: Callable[[str], Optional[bytes]], root_names=()) -> Optional[tuple]:
    for rel in icon_candidates(read, root_names):
        data = read(rel)
        if data:
            return data, posixpath.basename(rel)
    return None


def source_icon(path: str) -> Optional[tuple]:
    """(image bytes, file name) of the picture for a resource pack or mod — a .zip/.jar or a
    folder — or None when it has none."""
    if os.path.isdir(path):
        def read_file(rel: str) -> Optional[bytes]:
            try:
                with open(os.path.join(path, *rel.split("/")), "rb") as f:
                    return f.read()
            except OSError:
                return None
        try:
            root = sorted(n for n in os.listdir(path) if os.path.isfile(os.path.join(path, n)))
        except OSError:
            root = []
        return _find(read_file, root)
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())

            def read_member(rel: str) -> Optional[bytes]:
                return z.read(rel) if rel in names else None
            return _find(read_member, sorted(n for n in names if "/" not in n))
    except (OSError, zipfile.BadZipFile, KeyError):
        return None
