# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Core of the Minecraft block model baker.

Pure Python (stdlib only), no dependency on bpy, so the logic is tested
standalone. Ported from MiEx (its model/ package); the model format is the standard
Minecraft Java Edition (models/*.json).

Pipeline:
    resolver = DirResourcePack(path)           # asset source (folder / unpacked pack)
    model    = resolve_model(name, resolver)   # expands parent + textures
    geom     = bake_model(model)               # -> BakedGeometry (verts/faces/uv/textures)

Minecraft model coordinates live in 0..16 (one block). bake_model turns them into
meters (/16). The coordinate system is Y up, as in Minecraft; the blender_mesh adapter
converts to Blender's Z up (the object is rotated -90 degrees about X).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import posixpath
import re
import threading
import zipfile
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("mcmax")

# ---------------------------------------------------------------------------
# Asset sources (resource pack / mod jar / vanilla)
# ---------------------------------------------------------------------------


class ResourcePack:
    """Abstract asset source. Ids are `namespace:path` or `path` (namespace minecraft
    by default)."""

    def load_model(self, name: str) -> Optional[dict]:
        raise NotImplementedError

    def texture_path(self, name: str) -> Optional[str]:
        """Path / identifier of a texture (to be loaded into Blender later)."""
        raise NotImplementedError

    def load_blockstate(self, name: str) -> Optional[dict]:
        """Load blockstates/<name>.json (variants/multipart). None when missing."""
        return None

    def load_texture_meta(self, name: str) -> Optional[dict]:
        """Loads `<texture>.png.mcmeta` (JSON) next to the texture — the animation
        description (water/lava/fire, etc.). None if there is no such file."""
        return None

    def list_models(self, folder_id: str) -> list[str]:
        """Model ids that are DIRECT children of the folder (e.g. 'create:block/deployer'),
        for finding block-entity sub-models (Create and the like). Empty by default."""
        return []

    def list_blockstates(self) -> list[str]:
        """Every block id (blockstate name) of the source: `stone`, `oak_stairs`,
        `create:deployer`. Without a namespace for minecraft. Empty by default."""
        return []

    def list_items(self) -> list[str]:
        """Every item id of the source: model names under `models/item/` without the
        `item/` prefix (`apple`, `diamond_sword`, `create:wrench`); minecraft without a
        namespace. Empty by default."""
        return []

    def open_asset(self, ns: str, rel: str) -> Optional[bytes]:
        """Read any asset file `assets/<ns>/<rel>` as bytes.

        Needed for non-JSON resources (the `.obj`/`.mtl` of mod models with the
        neoforge:obj loader). None when the file is missing. Unsupported by default."""
        return None

    def has_asset(self, ns: str, rel: str) -> bool:
        """True when the source has the file `assets/<ns>/<rel>`."""
        return self.open_asset(ns, rel) is not None

    def namespaces(self) -> set:
        """The namespaces the source has assets under (`assets/<ns>/`)."""
        return {ns for ns, _rel in self.list_assets(".json", ("lang/",))} | \
            {b.rpartition(":")[0] or "minecraft" for b in self.list_blockstates()}

    def list_cit(self) -> list[tuple[str, str]]:
        """CIT properties files as `(ns, rel)` pairs, `rel` relative to `assets/<ns>/`
        (e.g. `('minecraft', 'optifine/cit/swords/king.properties')`). Read the content via
        `open_asset(ns, rel)`. Used for OptiFine Custom Item Textures. Default empty."""
        return []

    def list_assets(self, suffix: str, prefixes: tuple = ()) -> list[tuple[str, str]]:
        """Every asset whose path ends with `suffix` (and starts with one of `prefixes`,
        if given), as `(ns, rel)` pairs with `rel` relative to `assets/<ns>/`. Read the bytes
        via `open_asset(ns, rel)`. Used to discover entity models (`.jem`, `.geo.json`).
        Default empty."""
        return []

    def close(self) -> None:
        """Release the files the source holds open. It opens them again when asked for
        something after that. Nothing to do by default."""


def pack_memo(pack, name: str) -> dict:
    """A memo dict that lives on the source object itself, for results that depend on what
    the source holds: it goes away with the source, and a new source never sees the results
    of an old one (as a module dict keyed by `id(pack)` would once the id is reused)."""
    attr = "_mcmax_memo_" + name
    memo = getattr(pack, attr, None)
    if memo is None:
        memo = {}
        try:
            setattr(pack, attr, memo)
        except AttributeError:             # an object without a __dict__: no memo, no harm
            pass
    return memo


def inside(root: str, path: str) -> bool:
    """True when `path` is `root` or lies under it, after resolving `..` (and, on Windows,
    backslashes and case). File names taken from an archive or a pack — a zip entry named
    `../x.png`, a texture id with `..` in it — must never lead a write out of the cache."""
    try:
        r = os.path.normcase(os.path.abspath(root))
        p = os.path.normcase(os.path.abspath(path))
        return os.path.commonpath([r, p]) == r
    except ValueError:                     # another drive, or a mix of absolute and relative
        return False


# Held while a jar is extracted or indexed (jar_models, mod_models, mod_mobs): the background
# source scan and the UI may ask for the same jar at once, and the second asker then waits for
# the first result instead of interpreting the same classes twice. Re-entrant, because one
# extraction may need another (a mod's models need the client jar's).
HEAVY_LOCK = threading.RLock()


def write_atomic(path: str, data) -> None:
    """Write bytes (or text, as UTF-8) to `path` through a temporary file and a rename, so a
    reader on another thread never sees half a file (the source scan runs in the background
    while the UI reads the same caches). When another writer won the race and the target is
    in use, its file is kept."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if not os.path.isfile(path):
            raise


def split_id(name: str, category: str) -> tuple[str, str]:
    """`minecraft:block/stone` -> ('minecraft', 'block/stone').
    A bare `block/stone` -> ('minecraft', 'block/stone').
    A texture id without a category prefix already arrives as 'block/...'."""
    if ":" in name:
        ns, path = name.split(":", 1)
    else:
        ns, path = "minecraft", name
    return ns, path


def _format_bounds(entry: dict) -> tuple:
    """(min, max) pack format of a pack.mcmeta overlay entry; None = unbounded. Reads the old
    `formats` (int, [min, max] or {min_inclusive, max_inclusive}) and the newer
    `min_format`/`max_format` (int or [major, minor])."""
    def major(x):
        return x[0] if isinstance(x, list) and x else x

    lo = hi = None
    f = entry.get("formats")
    if isinstance(f, int):
        lo = hi = f
    elif isinstance(f, list) and f:
        lo, hi = f[0], f[-1]
    elif isinstance(f, dict):
        lo, hi = f.get("min_inclusive"), f.get("max_inclusive")
    if entry.get("min_format") is not None:
        lo = major(entry["min_format"])
    if entry.get("max_format") is not None:
        hi = major(entry["max_format"])
    lo = lo if isinstance(lo, (int, float)) else None
    hi = hi if isinstance(hi, (int, float)) else None
    return lo, hi


def active_overlays(meta: Optional[dict], pack_format: Optional[int]) -> list[str]:
    """Overlay directories of a pack.mcmeta that apply to `pack_format`, in declaration order
    (later ones take priority). An unknown format means the newest game version: the highest
    upper bound any entry declares."""
    entries = ((meta or {}).get("overlays") or {}).get("entries") or []
    bounds = [(e["directory"],) + _format_bounds(e) for e in entries
              if isinstance(e, dict) and isinstance(e.get("directory"), str)]
    if pack_format is None:
        tops = [hi for _d, _lo, hi in bounds if hi is not None]
        pack_format = max(tops) if tops else None
    return [d for d, lo, hi in bounds
            if pack_format is None
            or ((lo is None or pack_format >= lo) and (hi is None or pack_format <= hi))]


_JSON_STRING = r'"(?:\\.|[^"\\])*"'
_JSON_COMMENT = re.compile(_JSON_STRING + r'|//[^\n]*|/\*.*?\*/', re.S)
_TRAILING_COMMA = re.compile(_JSON_STRING + r'|,(\s*[}\]])')


def read_json(text: str):
    """A model or blockstate JSON read the way the game reads it: leniently. The game's parser
    takes comments, trailing commas and text after the value, which mod files do have
    (Alex's Caves' `grottoceratops_egg` blockstate ends with a stray brace)."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    text = text.lstrip("\ufeff")
    text = _JSON_COMMENT.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", text)
    text = _TRAILING_COMMA.sub(lambda m: m.group(0) if m.group(0).startswith('"')
                               else m.group(1), text)
    value, _end = json.JSONDecoder().raw_decode(text.strip())
    return value


def _read_mcmeta(raw: Optional[bytes]) -> Optional[dict]:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8-sig", "replace"))
    except ValueError:
        return None


def _item_ids(found: dict) -> list[str]:
    """Item ids of a source from {ns: {"items": [...], "models": [...]}}. A namespace with
    item definitions (MC 1.21.4+ `items/`) lists exactly those: its `models/item/` then also
    holds parents and sub-models (`generated`, `template_*`, `trident_in_hand`) that are no
    items. Older namespaces (and most mods) list their item models."""
    out, seen = [], set()
    for ns, kinds in found.items():
        for path in kinds.get("items") or kinds.get("models") or []:
            iid = path if ns == "minecraft" else f"{ns}:{path}"
            if iid not in seen:
                seen.add(iid)
                out.append(iid)
    return out


class DirResourcePack(ResourcePack):
    """A resource pack / asset folder on disk (`assets/<ns>/...`), with the pack.mcmeta
    overlays active for `pack_format` layered over its root."""

    def __init__(self, root: str, pack_format: Optional[int] = None):
        self.root = root
        self.pack_format = pack_format
        self._roots: Optional[list] = None

    def _pack_roots(self) -> list:
        """The active overlay folders (highest priority first), then the pack root."""
        if self._roots is None:
            raw = None
            try:
                with open(os.path.join(self.root, "pack.mcmeta"), "rb") as f:
                    raw = f.read()
            except OSError:
                pass
            dirs = [os.path.join(self.root, *d.split("/"))
                    for d in active_overlays(_read_mcmeta(raw), self.pack_format)]
            self._roots = [d for d in reversed(dirs) if os.path.isdir(d)] + [self.root]
        return self._roots

    def _assets(self, ns: str) -> str:
        return os.path.join(self.root, "assets", ns)

    def _file(self, ns: str, *parts: str) -> Optional[str]:
        """assets/<ns>/<parts> in the highest-priority root that has it, else the path it
        would have in the pack root. None for an id that climbs out of the pack folder
        (`minecraft:../../../x`): a pack only ever reads its own files."""
        for root in self._pack_roots():
            fp = os.path.normpath(os.path.join(root, "assets", ns, *parts))
            if os.path.isfile(fp) and inside(self.root, fp):
                return fp
        fp = os.path.normpath(os.path.join(self._assets(ns), *parts))
        return fp if inside(self.root, fp) else None

    def _assets_roots(self) -> list:
        return [a for a in (os.path.join(r, "assets") for r in self._pack_roots())
                if os.path.isdir(a)]

    def load_model(self, name: str) -> Optional[dict]:
        ns, path = split_id(name, "models")
        fp = self._file(ns, "models", path + ".json")
        if not fp or not os.path.isfile(fp):
            return None
        with open(fp, "r", encoding="utf-8") as f:
            return read_json(f.read())

    def texture_path(self, name: str) -> Optional[str]:
        ns, path = split_id(name, "textures")
        # the expected path is returned even when the file is missing
        return self._file(ns, "textures", path + ".png")

    def load_blockstate(self, name: str) -> Optional[dict]:
        ns, path = split_id(name, "blockstates")
        fp = self._file(ns, "blockstates", path + ".json")
        if not fp or not os.path.isfile(fp):
            return None
        with open(fp, "r", encoding="utf-8") as f:
            return read_json(f.read())

    def load_texture_meta(self, name: str) -> Optional[dict]:
        ns, path = split_id(name, "textures")
        fp = self._file(ns, "textures", path + ".png.mcmeta")
        if not fp or not os.path.isfile(fp):
            return None
        try:
            with open(fp, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def list_models(self, folder_id: str) -> list[str]:
        ns, folder = split_id(folder_id, "models")
        found = set()
        for assets_root in self._assets_roots():
            d = os.path.join(assets_root, ns, "models", *folder.split("/"))
            if os.path.isdir(d):
                found.update(fn[:-5] for fn in os.listdir(d) if fn.endswith(".json"))
        return [f"{ns}:{folder}/{name}" for name in sorted(found)]

    def namespaces(self) -> set:
        out = set()
        for assets_root in self._assets_roots():
            out.update(d for d in os.listdir(assets_root)
                       if os.path.isdir(os.path.join(assets_root, d)))
        return out

    def open_asset(self, ns: str, rel: str) -> Optional[bytes]:
        fp = self._file(ns, *rel.split("/"))
        if not fp or not os.path.isfile(fp):
            return None
        with open(fp, "rb") as f:
            return f.read()

    def list_blockstates(self) -> list[str]:
        out, seen = [], set()
        for assets_root in self._assets_roots():
            for ns in os.listdir(assets_root):
                bsdir = os.path.join(assets_root, ns, "blockstates")
                if not os.path.isdir(bsdir):
                    continue
                for dp, _dirs, files in os.walk(bsdir):
                    for fn in files:
                        if fn.endswith(".json"):
                            rel = os.path.relpath(os.path.join(dp, fn), bsdir)[:-5]
                            rel = rel.replace(os.sep, "/")
                            bid = rel if ns == "minecraft" else f"{ns}:{rel}"
                            if bid not in seen:
                                seen.add(bid)
                                out.append(bid)
        return out

    def list_items(self) -> list[str]:
        found: dict = {}     # ns -> {"items": [...], "models": [...]}
        for assets_root in self._assets_roots():
            for ns in os.listdir(assets_root):
                # MC 1.21.4+ item definitions under items/, else the models/item/ models
                for kind, idir in (("models", os.path.join(assets_root, ns, "models", "item")),
                                   ("items", os.path.join(assets_root, ns, "items"))):
                    if not os.path.isdir(idir):
                        continue
                    for dp, _dirs, files in os.walk(idir):
                        for fn in files:
                            if fn.endswith(".json"):
                                rel = os.path.relpath(os.path.join(dp, fn), idir)[:-5]
                                found.setdefault(ns, {}).setdefault(kind, []).append(
                                    rel.replace(os.sep, "/"))
        return _item_ids(found)

    def list_cit(self) -> list[tuple[str, str]]:
        return [pair for pair in self.list_assets(".properties")
                if pair[1].startswith(("optifine/cit/", "mcpatcher/cit/"))]

    def list_assets(self, suffix: str, prefixes: tuple = ()) -> list[tuple[str, str]]:
        out, seen = [], set()
        for assets_root in self._assets_roots():
            for ns in os.listdir(assets_root):
                ns_root = os.path.join(assets_root, ns)
                if not os.path.isdir(ns_root):
                    continue
                for dp, _dirs, files in os.walk(ns_root):
                    for fn in files:
                        if not fn.endswith(suffix):
                            continue
                        rel = os.path.relpath(os.path.join(dp, fn), ns_root).replace(os.sep, "/")
                        if (not prefixes or rel.startswith(prefixes)) and (ns, rel) not in seen:
                            seen.add((ns, rel))
                            out.append((ns, rel))
        return out


_EMBEDDED_PACK = re.compile(r"^assets/[^/]+/custom/[^/]+/(assets/.+)$")


class ZipResourcePack(ResourcePack):
    """A .jar/.zip source read without unpacking (the vanilla client.jar, a downloaded pack).

    Models are read from the archive in memory. Textures are extracted lazily into cache_dir
    (bpy.data.images.load needs a file on disk), keeping the arcname.
    Without a cache_dir textures are unavailable (geometry still bakes).
    """

    def __init__(self, jar_path: str, cache_dir: Optional[str] = None,
                 pack_format: Optional[int] = None):
        self.jar_path = jar_path
        self.cache_dir = cache_dir
        self.pack_format = pack_format
        self._zip: Optional[zipfile.ZipFile] = None
        self._names: set[str] = set()
        # virtual archive name (as if the active overlays were merged into the root) -> real name
        self._real: dict[str, str] = {}
        self.overlays: list[str] = []
        self._cache_ns: Optional[str] = None
        self._assets_memo: dict = {}          # list_assets results by (suffix, prefixes)
        self._open_lock = threading.Lock()    # the source scan and the UI may share a source

    def _cache_root(self) -> str:
        """Cache folder unique to THIS source (jar path + mtime + size + active overlays).

        Otherwise the same arcname of vanilla and a resource pack would be extracted to one
        file and the packs' textures would overwrite each other; mtime/size make an updated
        pack re-extract, the overlays a different game version."""
        if self._cache_ns is None:
            self._ensure_open()
            try:
                st = os.stat(self.jar_path)
                sig = f"{os.path.abspath(self.jar_path)}|{int(st.st_mtime)}|{st.st_size}"
            except OSError:
                sig = os.path.abspath(self.jar_path)
            if self.overlays:
                sig += "|" + ",".join(self.overlays)
            h = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:12]
            base = os.path.splitext(os.path.basename(self.jar_path))[0]
            self._cache_ns = f"{base}_{h}"
        return os.path.join(self.cache_dir, self._cache_ns)

    def _ensure_open(self):
        if self._zip is not None:
            return
        with self._open_lock:
            if self._zip is not None:
                return
            zf = zipfile.ZipFile(self.jar_path, "r")
            names = [n for n in zf.namelist() if not n.endswith("/")]
            real = {n: n for n in names}
            meta = _read_mcmeta(zf.read("pack.mcmeta")) if "pack.mcmeta" in real else None
            overlays = active_overlays(meta, self.pack_format)
            for d in overlays:
                prefix = d.strip("/") + "/"
                for n in names:
                    if n.startswith(prefix + "assets/"):
                        real[n[len(prefix):]] = n
            # a pack the mod ships inside its own assets (TaCZ's gun packs,
            # `assets/tacz/custom/<pack>/assets/...`) is the lowest layer of the mod
            for n in names:
                m = _EMBEDDED_PACK.match(n)
                if m and m.group(1) not in real:
                    real[m.group(1)] = n
            # the archive is published last: another thread that sees it open sees it whole
            self._real, self.overlays, self._names = real, overlays, set(real)
            self._zip = zf

    def _open(self, arc: str):
        return self._zip.open(self._real.get(arc, arc))

    def load_model(self, name: str) -> Optional[dict]:
        ns, path = split_id(name, "models")
        arc = f"assets/{ns}/models/{path}.json"
        self._ensure_open()
        if arc not in self._names:
            return None
        with self._open(arc) as f:
            return read_json(f.read().decode("utf-8"))

    def texture_path(self, name: str) -> Optional[str]:
        ns, path = split_id(name, "textures")
        # ids may point outside textures/ (`../optifine/random/...`)
        arc = posixpath.normpath(f"assets/{ns}/textures/{path}.png")
        self._ensure_open()
        if not self.cache_dir:
            return None
        root = self._cache_root()
        out = os.path.join(root, arc)
        if not inside(root, out):
            return None  # an entry named `../x.png` (or an id with `..`): never written
        if arc not in self._names:
            return out  # the expected path; no file, so a layered stack moves on
        if not os.path.isfile(out):
            with self._open(arc) as src:
                write_atomic(out, src.read())
        return out

    def load_blockstate(self, name: str) -> Optional[dict]:
        ns, path = split_id(name, "blockstates")
        arc = f"assets/{ns}/blockstates/{path}.json"
        self._ensure_open()
        if arc not in self._names:
            return None
        with self._open(arc) as f:
            return read_json(f.read().decode("utf-8"))

    def load_texture_meta(self, name: str) -> Optional[dict]:
        ns, path = split_id(name, "textures")
        arc = posixpath.normpath(f"assets/{ns}/textures/{path}.png.mcmeta")
        self._ensure_open()
        if arc not in self._names:
            return None
        try:
            with self._open(arc) as f:
                return read_json(f.read().decode("utf-8"))
        except (KeyError, ValueError):
            return None

    def list_models(self, folder_id: str) -> list[str]:
        ns, folder = split_id(folder_id, "models")
        self._ensure_open()
        prefix = f"assets/{ns}/models/{folder}/"
        out = []
        for n in self._names:
            if n.startswith(prefix) and n.endswith(".json"):
                rest = n[len(prefix):-5]
                if "/" not in rest:  # direct children of the folder only
                    out.append(f"{ns}:{folder}/{rest}")
        return sorted(out)

    def has_asset(self, ns: str, rel: str) -> bool:
        self._ensure_open()
        return posixpath.normpath(f"assets/{ns}/{rel}") in self._names

    def namespaces(self) -> set:
        self._ensure_open()
        return {n.split("/")[1] for n in self._names
                if n.startswith("assets/") and n.count("/") >= 2}

    def open_asset(self, ns: str, rel: str) -> Optional[bytes]:
        arc = posixpath.normpath(f"assets/{ns}/{rel}")
        self._ensure_open()
        if arc not in self._names:
            return None
        with self._open(arc) as f:
            return f.read()

    def list_blockstates(self) -> list[str]:
        self._ensure_open()
        out = []
        for n in self._names:
            parts = n.split("/")
            if (len(parts) >= 4 and parts[0] == "assets"
                    and parts[2] == "blockstates" and n.endswith(".json")):
                ns = parts[1]
                path = "/".join(parts[3:])[:-5]
                out.append(path if ns == "minecraft" else f"{ns}:{path}")
        return out

    def list_items(self) -> list[str]:
        self._ensure_open()
        found: dict = {}     # ns -> {"items": [...], "models": [...]}
        for n in self._names:
            parts = n.split("/")
            if len(parts) < 4 or parts[0] != "assets" or not n.endswith(".json"):
                continue
            ns = parts[1]
            if len(parts) >= 5 and parts[2] == "models" and parts[3] == "item":
                kind, path = "models", "/".join(parts[4:])[:-5]
            elif parts[2] == "items":        # MC 1.21.4+ item definitions
                kind, path = "items", "/".join(parts[3:])[:-5]
            else:
                continue
            found.setdefault(ns, {}).setdefault(kind, []).append(path)
        return _item_ids(found)

    def list_cit(self) -> list[tuple[str, str]]:
        self._ensure_open()
        out = []
        for n in self._names:
            parts = n.split("/")
            if len(parts) < 3 or parts[0] != "assets" or not n.endswith(".properties"):
                continue
            rel = "/".join(parts[2:])
            if rel.startswith(("optifine/cit/", "mcpatcher/cit/")):
                out.append((parts[1], rel))
        return out

    def list_assets(self, suffix: str, prefixes: tuple = ()) -> list[tuple[str, str]]:
        self._ensure_open()
        # the archive does not change while it is open: every lookup by name (GeckoLib
        # models, textures of Java-drawn assets) is answered from one pass over it
        key = (suffix, tuple(prefixes))
        memo = self._assets_memo
        if key in memo:
            return list(memo[key])
        out = []
        for n in self._names:
            parts = n.split("/")
            if len(parts) < 3 or parts[0] != "assets" or not n.endswith(suffix):
                continue
            rel = "/".join(parts[2:])
            if not prefixes or rel.startswith(prefixes):
                out.append((parts[1], rel))
        memo[key] = out
        return list(out)

    def close(self):
        with self._open_lock:
            if self._zip is not None:
                self._zip.close()
                self._zip = None
                self._names = set()
                self._real = {}
                self._assets_memo = {}


def open_resource_pack(path: str, cache_dir: Optional[str] = None,
                       pack_format: Optional[int] = None) -> ResourcePack:
    """Factory: .jar/.zip -> ZipResourcePack, folder -> DirResourcePack. pack_format selects
    the pack.mcmeta overlays (the resource format of the game version in use)."""
    lower = path.lower()
    if lower.endswith(".jar") or lower.endswith(".zip"):
        return ZipResourcePack(path, cache_dir=cache_dir, pack_format=pack_format)
    return DirResourcePack(path, pack_format=pack_format)


class LayeredResourcePack(ResourcePack):
    """A stack of packs: the first one holding an asset wins (upper packs override lower ones)."""

    def __init__(self, packs: list[ResourcePack]):
        self.packs = packs

    def close(self) -> None:
        for p in self.packs:
            close = getattr(p, "close", None)
            if close is not None:
                close()

    def load_model(self, name: str) -> Optional[dict]:
        for p in self.packs:
            m = p.load_model(name)
            if m is not None:
                return m
        return None

    def texture_path(self, name: str) -> Optional[str]:
        for p in self.packs:
            t = p.texture_path(name)
            if t and os.path.isfile(t):
                return t
        # no pack has a real file: return the expected path in the top one
        return self.packs[0].texture_path(name) if self.packs else None

    def load_blockstate(self, name: str) -> Optional[dict]:
        for p in self.packs:
            bs = p.load_blockstate(name)
            if bs is not None:
                return bs
        return None

    def load_texture_meta(self, name: str) -> Optional[dict]:
        for p in self.packs:
            m = p.load_texture_meta(name)
            if m is not None:
                return m
        return None

    def list_models(self, folder_id: str) -> list[str]:
        seen, out = set(), []
        for p in self.packs:
            for m in p.list_models(folder_id):
                if m not in seen:
                    seen.add(m)
                    out.append(m)
        return out

    def open_asset(self, ns: str, rel: str) -> Optional[bytes]:
        for p in self.packs:
            data = p.open_asset(ns, rel)
            if data is not None:
                return data
        return None

    def list_blockstates(self) -> list[str]:
        seen, out = set(), []
        for p in self.packs:
            for b in p.list_blockstates():
                if b not in seen:
                    seen.add(b)
                    out.append(b)
        return out

    def list_items(self) -> list[str]:
        seen, out = set(), []
        for p in self.packs:
            for it in p.list_items():
                if it not in seen:
                    seen.add(it)
                    out.append(it)
        return out

    def list_cit(self) -> list[tuple[str, str]]:
        # Dedup by (ns, rel): the top pack's file wins (open_asset returns it), so a lower
        # pack's same-path override is dropped, while distinct files from all packs unite.
        seen, out = set(), []
        for p in self.packs:
            for pair in p.list_cit():
                if pair not in seen:
                    seen.add(pair)
                    out.append(pair)
        return out

    def list_assets(self, suffix: str, prefixes: tuple = ()) -> list[tuple[str, str]]:
        # Dedup by (ns, rel): the top pack's file wins (open_asset returns it).
        seen, out = set(), []
        for p in self.packs:
            for pair in p.list_assets(suffix, prefixes):
                if pair not in seen:
                    seen.add(pair)
                    out.append(pair)
        return out


class DictResourcePack(ResourcePack):
    """An in-memory source (for tests): {model_name: dict}, {texture_name: path}."""

    def __init__(self, models: dict[str, dict], textures: Optional[dict[str, str]] = None,
                 blockstates: Optional[dict[str, dict]] = None,
                 assets: Optional[dict[str, bytes]] = None,
                 texture_meta: Optional[dict[str, dict]] = None):
        self.models = models
        self.textures = textures or {}
        self.blockstates = blockstates or {}
        # assets: key `<ns>:<rel>` or a bare `<rel>` (ns=minecraft) -> bytes (obj/mtl)
        self.assets = assets or {}
        self.texture_meta = texture_meta or {}

    def load_model(self, name: str) -> Optional[dict]:
        _, path = split_id(name, "models")
        return self.models.get(path) or self.models.get(name)

    def texture_path(self, name: str) -> Optional[str]:
        _, path = split_id(name, "textures")
        return self.textures.get(path, path)

    def load_blockstate(self, name: str) -> Optional[dict]:
        _, path = split_id(name, "blockstates")
        return self.blockstates.get(path) or self.blockstates.get(name)

    def load_texture_meta(self, name: str) -> Optional[dict]:
        _, path = split_id(name, "textures")
        return self.texture_meta.get(path) or self.texture_meta.get(name)

    def list_models(self, folder_id: str) -> list[str]:
        _, folder = split_id(folder_id, "models")
        pref = folder + "/"
        out = []
        for k in self.models:
            _, kp = split_id(k, "models")
            if kp.startswith(pref) and "/" not in kp[len(pref):]:
                out.append(k)
        return sorted(out)

    def list_blockstates(self) -> list[str]:
        return sorted(self.blockstates)

    def list_items(self) -> list[str]:
        out = []
        for k in self.models:
            _, kp = split_id(k, "models")
            if kp.startswith("item/"):
                out.append(kp[len("item/"):])
        return sorted(out)

    def open_asset(self, ns: str, rel: str) -> Optional[bytes]:
        return self.assets.get(f"{ns}:{rel}") or self.assets.get(rel)

    def list_cit(self) -> list[tuple[str, str]]:
        out = []
        for k in self.assets:
            ns, rel = k.split(":", 1) if ":" in k else ("minecraft", k)
            if rel.endswith(".properties") and rel.startswith(("optifine/cit/", "mcpatcher/cit/")):
                out.append((ns, rel))
        return out

    def list_assets(self, suffix: str, prefixes: tuple = ()) -> list[tuple[str, str]]:
        out = []
        for k in self.assets:
            ns, rel = k.split(":", 1) if ":" in k else ("minecraft", k)
            if rel.endswith(suffix) and (not prefixes or rel.startswith(prefixes)):
                out.append((ns, rel))
        return out


# ---------------------------------------------------------------------------
# Expanding a model: parent + textures
# ---------------------------------------------------------------------------


@dataclass
class ResolvedModel:
    textures: dict[str, str]              # var -> texture id (#reference chains resolved)
    elements: list[dict]                  # elements (from/to/rotation/faces) as in the JSON
    parents: list[str] = field(default_factory=list)  # the parent chain (for debugging)
    # texture_size (a Forge/NeoForge extension): the coordinate space of the UVs. Vanilla is always
    # 16x16, but detailed mod models (Create's cogs) declare e.g. [32, 32] - then explicit
    # uvs are divided by texture_size instead of 16. Inherited through the parent chain.
    texture_size: tuple[float, float] = (16.0, 16.0)
    # Custom loader (Forge/NeoForge/mod model loaders). The loader and its extra fields come
    # from the nearest model in the parent chain that declares one (NeoForge inherits custom
    # geometry from parents), unless a model below it defines its own elements.
    loader: Optional[str] = None          # e.g. "neoforge:obj", "neoforge:composite"
    obj_model: Optional[str] = None       # .obj reference (`create:models/block/.../x.obj`)
    flip_v: bool = False                  # OBJ loader flag: flip the texture V
    loader_data: Optional[dict] = None    # raw JSON of the model that declared the loader
    name: str = ""                        # model id (inline sub-models get a `#suffix`)
    # Parents that could not be found (e.g. loader-provided `neoforge:item/bucket`); the model
    # is still resolved from what exists so a missing template doesn't abort the whole bake.
    missing_parents: list = field(default_factory=list)


def resolve_model(name: str, pack: ResourcePack, _depth: int = 0) -> ResolvedModel:
    """Load a model by id and merge it with its parent chain (see resolve_model_data)."""
    if _depth > 32:
        raise RecursionError(f"Parent chain too deep for model {name}")

    data = pack.load_model(name)
    if data is None:
        raise FileNotFoundError(f"Model not found: {name}")
    return resolve_model_data(data, name, pack, _depth)


def resolve_model_data(data: dict, name: str, pack: ResourcePack, _depth: int = 0,
                       base_textures: Optional[dict] = None,
                       apply_patches: bool = True) -> ResolvedModel:
    """Merge one model JSON object with its parent chain.

    Minecraft rules:
      * textures: dicts merge, child keys override the parent's.
      * elements: a model that defines its own elements REPLACES the parent's entirely;
        otherwise they are inherited.

    base_textures: textures of an enclosing model, visible to an inline sub-model (the
    children of a composite model, the `base` of separate_transforms) under its own keys.
    A parent that does not exist is skipped with a warning (recorded in missing_parents).
    """
    parent_name = data.get("parent")
    own_textures = data.get("textures", {}) or {}
    own_elements = data.get("elements")
    own_ts = data.get("texture_size")

    parent = None
    missing = []
    if isinstance(parent_name, str) and parent_name \
            and not split_id(parent_name, "models")[1].startswith("builtin/"):
        try:
            parent = resolve_model(parent_name, pack, _depth + 1)
        except FileNotFoundError:
            log.warning("McMax: parent model %s of %s not found — skipped", parent_name, name)
            missing.append(parent_name)

    if parent is not None:
        textures = dict(parent.textures)
        textures.update(own_textures)
        elements = own_elements if own_elements is not None else parent.elements
        parents = [parent_name] + parent.parents
        texture_size = tuple(own_ts) if own_ts else parent.texture_size
        missing += parent.missing_parents
    else:
        textures = dict(own_textures)
        elements = own_elements if own_elements is not None else []
        parents = [parent_name] if isinstance(parent_name, str) and parent_name else []
        texture_size = tuple(own_ts) if own_ts else (16.0, 16.0)
    if base_textures:
        textures = {**base_textures, **textures}

    if _depth == 0 and apply_patches:  # built-in geometry patches (bell body etc.) — leaf only
        from . import builtins
        elements = builtins.apply_model_patches(name, parents, textures, elements, pack)

    if data.get("loader"):
        loader_data = data
    elif parent is not None and own_elements is None:
        loader_data = parent.loader_data
    else:
        loader_data = None

    resolved = ResolvedModel(textures=textures, elements=elements, parents=parents,
                             texture_size=texture_size, loader_data=loader_data, name=name,
                             missing_parents=missing)
    if loader_data is not None:
        resolved.loader = loader_data.get("loader")
        obj = loader_data.get("model")
        resolved.obj_model = obj if isinstance(obj, str) else None
        resolved.flip_v = bool(loader_data.get("flip_v", False))
    return resolved


def _texture_value(val) -> tuple[Optional[str], bool]:
    """Normalise one texture value to (id string, force_translucent).

    Since MC 1.21.4 a value may be an object instead of a string:
    `{"sprite": "minecraft:block/glass", "force_translucent": true}` - the `sprite` is taken
    with the force_translucent flag (render the texture translucent regardless).
    A string comes back as is; anything else (a number, an object without sprite, None) -> None.
    """
    ft = False
    if isinstance(val, dict):
        ft = bool(val.get("force_translucent", False))
        val = val.get("sprite")
    return (val if isinstance(val, str) else None), ft


def _texture_sprite(val) -> Optional[str]:
    """The texture id string of one value (a wrapper over _texture_value)."""
    return _texture_value(val)[0]


def resolve_texture(ref, textures: dict, *, _where: str = "") -> tuple[Optional[str], bool]:
    """`#all` -> follows the chain of references to a real texture id.

    Returns (texture id | None, force_translucent). A texture value may be a string
    OR an object (MC 1.21.4+: `{"sprite": "<id>", "force_translucent": true}`); from an object
    the sprite is taken, and a force_translucent flag met anywhere along the chain is passed
    up. None for an unresolved/cyclic reference or an unrecognised value; the latter
    logs a warning naming where it came from (_where)."""
    seen = set()
    cur = ref
    ft = False
    while True:
        sprite, cur_ft = _texture_value(cur)
        ft = ft or cur_ft
        if sprite is None:
            if cur not in (None, ""):  # an unset variable is normal; an object/garbage is not
                log.warning("McMax: unrecognized texture value %r%s — skipped",
                            cur, _where)
            return None, ft
        if not sprite.startswith("#"):
            return sprite, ft
        key = sprite[1:]
        if key in seen:
            return None, ft  # cyclic reference
        seen.add(key)
        cur = textures.get(key)
        if cur is None:
            return None, ft


def face_texture_ref(ref, textures: dict):
    """A face's `texture` as a texture reference. The game reads it as a variable name with an
    optional leading `#` (`"texture": "all"` is `#all`, as in heavy_core); a bare value that
    names no variable is kept as a direct sprite id, which mod models sometimes write."""
    if isinstance(ref, str) and ref and not ref.startswith("#") and ref in textures:
        return "#" + ref
    return ref


def resolve_texture_var(ref, textures: dict, *, _where: str = "") -> Optional[str]:
    """Only the texture id (a wrapper over resolve_texture where the flag is not needed)."""
    return resolve_texture(ref, textures, _where=_where)[0]


# ---------------------------------------------------------------------------
# Texture animation (.mcmeta) — pure logic, tested offline
# ---------------------------------------------------------------------------


@dataclass
class TextureAnimation:
    """Expanded animation schedule: a list of (frame_index, duration_in_ticks) in
    playback order + an inter-frame interpolation flag."""
    frames: list[tuple[int, int]]  # (frame_index, ticks); 1 tick = 1/20 s
    interpolate: bool = False


def animation_frame_count(meta: Optional[dict], img_w: int, img_h: int) -> int:
    """Number of frames in the vertical texture strip, from its size and .mcmeta.

    A frame is square by default (height = image width); mcmeta may set its own
    `animation.height`. Without animation/sizes -> 1."""
    anim = (meta or {}).get("animation")
    if anim is None or img_w <= 0 or img_h <= 0:
        return 1
    frame_h = int(anim.get("height", 0) or 0) or img_w  # square by default
    if frame_h <= 0:
        return 1
    return max(1, img_h // frame_h)


def parse_animation(meta: Optional[dict], frame_count: int) -> Optional[TextureAnimation]:
    """Parse `animation` from .mcmeta into a schedule. None if there is no/empty animation.

    `frames` (optional) sets order and timing: an item is a frame index or {index, time}.
    Without `frames`, frames run in order 0..N-1, each for `frametime` ticks. Frames with
    an invalid index / zero duration are dropped."""
    anim = (meta or {}).get("animation")
    if anim is None or frame_count < 1:
        return None
    default_time = int(anim.get("frametime", 1) or 1)
    if default_time < 1:
        default_time = 1
    interp = bool(anim.get("interpolate", False))
    raw = anim.get("frames")
    seq: list[tuple[int, int]] = []
    if raw:
        for fr in raw:
            if isinstance(fr, dict):
                idx = int(fr.get("index", 0))
                ticks = int(fr.get("time", default_time) or default_time)
            else:
                try:
                    idx = int(fr)
                except (TypeError, ValueError):
                    continue
                ticks = default_time
            if 0 <= idx < frame_count and ticks > 0:
                seq.append((idx, ticks))
    else:
        seq = [(i, default_time) for i in range(frame_count)]
    if len(seq) < 2:                       # one frame (or fewer) — not an animation
        return None
    return TextureAnimation(frames=seq, interpolate=interp)


TICK_SECONDS = 0.05  # one game tick = 1/20 s


@dataclass
class AnimationKeys:
    """Keyframes (scene frame, value) that play a TextureAnimation, one loop long.

    frame — the frame index shown (held until the next key); next — the frame it blends into,
    for an interpolated animation; blend — the blend factor 0 -> 1 across each frame, linear
    (interpolated animations only, else empty). The last key of each list closes the loop, so
    a cyclic modifier repeats it with the right period."""
    frame: list
    next: list
    blend: list


def animation_keys(anim: TextureAnimation, fps: float, start: float = 1.0,
                   ramp_gap: float = 0.01) -> AnimationKeys:
    """Scene-frame keys for an animation schedule at `fps` frames per second.

    Without interpolation the game shows each frame whole for its time: hold keys. With
    `interpolate` it blends every frame into the next over the frame's time (the command block,
    crimson and warped stems, magma): the shown frame and the next one change in steps while
    the blend factor ramps 0 -> 1 and drops back at each frame change (`ramp_gap` frames
    before it). Moving one strip offset linearly between frames would slide the texture."""
    per_tick = TICK_SECONDS * fps
    starts, t = [], 0
    for _idx, ticks in anim.frames:
        starts.append(start + t * per_tick)
        t += ticks
    end = start + t * per_tick
    n = len(anim.frames)
    frame = [(s, idx) for s, (idx, _t) in zip(starts, anim.frames)]
    frame.append((end, anim.frames[-1][0]))
    nxt, blend = [], []
    if anim.interpolate:
        nxt = [(s, anim.frames[(i + 1) % n][0]) for i, s in enumerate(starts)]
        nxt.append((end, anim.frames[0][0]))
        for i, s in enumerate(starts):
            stop = starts[i + 1] if i + 1 < n else end
            blend.append((s, 0.0))
            blend.append((max(s, stop - ramp_gap), 1.0))
        blend.append((end, 0.0))
    return AnimationKeys(frame=frame, next=nxt, blend=blend)


# ---------------------------------------------------------------------------
# Face geometry
# ---------------------------------------------------------------------------

# Per face: the 4 cube corners (in terms of min=from, max=to) in CCW order seen from outside,
# and which corner of the UV rectangle [u1, v1, u2, v2] each vertex corner maps to.
# uv: v1 is the top of the texture, v2 the bottom (v grows downwards in MC). Conversion to
# Blender UVs (v up) happens in bake_model.
#
# Corner notation: a tuple (ix, iy, iz), where 0 => take from `from`, 1 => from `to`.
# uv_corner: (iu, iv), where 0 => u1/v1, 1 => u2/v2.

_FACE_DEFS: dict[str, list[tuple[tuple[int, int, int], tuple[int, int]]]] = {
    "down":  [((0, 0, 1), (0, 0)), ((1, 0, 1), (1, 0)), ((1, 0, 0), (1, 1)), ((0, 0, 0), (0, 1))],
    "up":    [((0, 1, 0), (0, 0)), ((1, 1, 0), (1, 0)), ((1, 1, 1), (1, 1)), ((0, 1, 1), (0, 1))],
    "north": [((1, 1, 0), (0, 0)), ((0, 1, 0), (1, 0)), ((0, 0, 0), (1, 1)), ((1, 0, 0), (0, 1))],
    "south": [((0, 1, 1), (0, 0)), ((1, 1, 1), (1, 0)), ((1, 0, 1), (1, 1)), ((0, 0, 1), (0, 1))],
    "west":  [((0, 1, 0), (0, 0)), ((0, 1, 1), (1, 0)), ((0, 0, 1), (1, 1)), ((0, 0, 0), (0, 1))],
    "east":  [((1, 1, 1), (0, 0)), ((1, 1, 0), (1, 0)), ((1, 0, 0), (1, 1)), ((1, 0, 1), (0, 1))],
}

_FACE_NORMALS = {
    "down": (0, -1, 0), "up": (0, 1, 0),
    "north": (0, 0, -1), "south": (0, 0, 1),
    "west": (-1, 0, 0), "east": (1, 0, 0),
}


def _default_uv(direction: str, f: list[float], t: list[float]) -> list[float]:
    """UV of a face without `uv`, as the game computes it (FaceBakery.defaultFaceUV): the
    element projected onto the face as seen from outside, in 0..16 with v growing downward —
    so a side face of a partial element takes the texture rows at its height (16 - y), and
    north/east/down read their horizontal axis mirrored."""
    x0, y0, z0 = f
    x1, y1, z1 = t
    if direction == "down":
        return [x0, 16.0 - z1, x1, 16.0 - z0]
    if direction == "up":
        return [x0, z0, x1, z1]
    if direction == "north":
        return [16.0 - x1, 16.0 - y1, 16.0 - x0, 16.0 - y0]
    if direction == "south":
        return [x0, 16.0 - y1, x1, 16.0 - y0]
    if direction == "west":
        return [z0, 16.0 - y1, z1, 16.0 - y0]
    return [16.0 - z1, 16.0 - y1, 16.0 - z0, 16.0 - y0]      # east


def merge_overlay_faces(geo: "BakedGeometry") -> None:
    """Fold coincident faces into overlays, in place.

    Models draw a texture over another by repeating a face on the same quad: the grass block's
    tinted side overlay, redstone dust's line under its overlay, and many pack/mod models. The
    game draws both quads and the later one wins the depth tie, so it lies on top. As two
    faces in one mesh they z-fight, and removing double faces keeps just one of them. So a face
    that covers an earlier face of the same part exactly — same corners, same facing, same UV
    at each corner — becomes an overlay of that face (`(texture, glows, tintindex)`, drawn by
    its alpha over the base with its own tint; an element with `light_emission` glows, like
    the open eyeblossom's emissive layer). Faces whose UVs differ stay separate faces.
    """
    def pos(v):
        return (round(v[0], 5), round(v[1], 5), round(v[2], 5))

    kept: list = []
    base_of: dict = {}
    for face in geo.faces:
        corners = {pos(v): (round(uv[0], 5), round(uv[1], 5))
                   for v, uv in zip(face.verts, face.uvs)}
        key = (face.group, face.bone, tuple(face.normal), frozenset(corners.items()))
        base = base_of.get(key)
        if base is not None and face.texture and base.texture and len(corners) == 4:
            base.overlays = tuple(base.overlays) + (
                (face.texture, face.glows, face.tintindex),) + tuple(face.overlays)
            continue
        base_of.setdefault(key, face)
        kept.append(face)
    geo.faces[:] = kept


def _outward_normals(faces) -> list:
    """Per face, its unit normal turned away from the centre of its part (face.group), or None
    for a degenerate face. The centre is the mean of the part's corners, as the layer lift and
    the coincident-face separation have always judged "outward"."""
    centers: dict = {}
    for f in faces:
        c = centers.setdefault(f.group, [0.0, 0.0, 0.0, 0])
        for v in f.verts:
            c[0] += v[0]
            c[1] += v[1]
            c[2] += v[2]
            c[3] += 1
    out = []
    for f in faces:
        if len(f.verts) < 3:
            out.append(None)
            continue
        a, b, c = f.verts[0], f.verts[1], f.verts[2]
        u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        w = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        length = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
        if length < 1e-12:
            out.append(None)
            continue
        n = (n[0] / length, n[1] / length, n[2] / length)
        g = centers[f.group]
        center = (g[0] / g[3], g[1] / g[3], g[2] / g[3])
        k = len(f.verts)
        mid = tuple(sum(v[i] for v in f.verts) / k for i in range(3))
        if sum(n[i] * (mid[i] - center[i]) for i in range(3)) < 0:
            n = (-n[0], -n[1], -n[2])
        out.append(n)
    return out


def push_faces_out(moves) -> None:
    """Move faces along their normals without opening the edges between them, in place.

    moves: (face, unit normal, distance) triples. Moving every face of a box along its own
    normal on its own detaches it from its neighbours: each edge splits into two edges
    `distance` apart and the box shows thin see-through slits along all of them (a sheep's
    wool layer, a lifted saddle). So a corner shared by several moved faces of one part, moved
    the same distance, goes along the sum of their (distinct) normals instead — for the
    perpendicular faces of a box that moves every face plane by exactly `distance` and keeps
    the box closed: the box grows like an inflated Minecraft cube. Corners where the normals
    are not perpendicular (two boxes meeting face to face, a sloped mesh) fall back to each
    face's own normal."""
    def key(f, v, d):
        return (f.group, round(v[0], 5), round(v[1], 5), round(v[2], 5), round(d, 9))

    normals: dict = {}
    for f, n, d in moves:
        nk = (round(n[0], 3), round(n[1], 3), round(n[2], 3))
        for v in f.verts:
            normals.setdefault(key(f, v, d), {})[nk] = n
    offsets: dict = {}
    for k, found in normals.items():
        ns = list(found.values())
        if all(abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) < 1e-3
               for i, a in enumerate(ns) for b in ns[i + 1:]):
            d = k[-1]
            offsets[k] = (sum(n[0] for n in ns) * d, sum(n[1] for n in ns) * d,
                          sum(n[2] for n in ns) * d)
    for f, n, d in moves:
        new = []
        for v in f.verts:
            o = offsets.get(key(f, v, d)) or (n[0] * d, n[1] * d, n[2] * d)
            new.append((v[0] + o[0], v[1] + o[1], v[2] + o[2]))
        f.verts = new


def lift_faces(faces, dist: float) -> None:
    """Move faces `dist` (meters) outwards from the centre of their parts, keeping every box
    closed (push_faces_out): a layer drawn over the body (wool, saddle, outer skin layer) lies
    just above it instead of fighting it for depth."""
    push_faces_out([(f, n, dist) for f, n in zip(faces, _outward_normals(faces))
                    if n is not None])


def separate_coincident_faces(geo: "BakedGeometry", step: float = 1.0 / 1024.0) -> int:
    """Move apart faces that cover the same quad facing the same way, in place; returns how
    many moved.

    Entity models draw such faces on purpose — a part repeated by another part (the baby goat's
    `head` and `HeadMain`, the breeze's `head` and `eyes`, the closed book's pages) or two
    overlay layers at the same lift (the warden's bioluminescent layer and pulsating spots).
    The game draws them in order and the later one wins the depth tie; in one Blender mesh they
    z-fight. Each repeat is pushed `step` (meters) further out than the previous one, away from
    the centre of its weld group, so the later face lies on top; a repeated box moves as a
    whole and stays closed (push_faces_out). Faces of opposite facing (the two sides of a flat
    box) are left alone."""
    seen: dict = {}
    moves = []
    for f, n in zip(geo.faces, _outward_normals(geo.faces)):
        if n is None:
            continue
        # the winding's own facing (before the outward turn) tells the two sides apart
        s = _winding_sign(f, n)
        key = (frozenset((round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in f.verts),
               (round(n[0] * s, 3), round(n[1] * s, 3), round(n[2] * s, 3)))
        count = seen.get(key, 0)
        seen[key] = count + 1
        if count:
            moves.append((f, n, step * count))
    push_faces_out(moves)
    return len(moves)


def _winding_sign(f, n) -> int:
    """+1 when the face's corners wind around `n`, -1 when around -n."""
    a, b, c = f.verts[0], f.verts[1], f.verts[2]
    u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    w = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    x = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
    return 1 if x[0] * n[0] + x[1] * n[1] + x[2] * n[2] >= 0 else -1


def separate_two_sided_faces(geo: "BakedGeometry", step: float = 1.0 / 1024.0) -> int:
    """Move apart the two sides of a flat element when they look different, in place; returns
    how many faces moved.

    A zero-thickness element often paints its two sides differently: another texture (the
    sunflower head: yellow front, green back) or the same texture laid the other way (a plant
    cross: each side shows the sprite unmirrored). Removing double faces keeps one face of such a
    pair — the plane shows one side's look from both, and which one depends on the merge order.
    Pushing each side `step` (meters) out along its own facing keeps both, each seen from its
    own side, and the merge no longer treats them as duplicates. Pairs that map the same texel
    to every corner are true duplicates, left for the merge. Block-model winding: the outward normal is
    the reverse of the corners' winding normal (see BakedGeometry.to_mesh_arrays)."""
    def winding(f):
        a, b, c = f.verts[0], f.verts[1], f.verts[2]
        u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        w = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        length = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
        return None if length < 1e-12 else (n[0] / length, n[1] / length, n[2] / length)

    sides: dict = {}
    for f in geo.faces:
        if len(f.verts) < 3:
            continue
        n = winding(f)
        if n is None:
            continue
        key = (f.group, frozenset((round(v[0], 5), round(v[1], 5), round(v[2], 5))
                                  for v in f.verts))
        sides.setdefault(key, []).append((f, n))
    moved = 0
    for faces in sides.values():
        if len(faces) < 2:
            continue
        normals = {tuple(round(c, 3) for c in n) for _f, n in faces}
        if len(normals) < 2:
            continue
        looks = {(f.texture, tuple(f.overlays), f.tintindex,
                  frozenset(((round(v[0], 5), round(v[1], 5), round(v[2], 5)),
                             (round(uv[0], 5), round(uv[1], 5)))
                            for v, uv in zip(f.verts, f.uvs)))
                 for f, _n in faces}
        if len(looks) < 2:
            continue
        for f, n in faces:
            f.verts = [(v[0] - n[0] * step, v[1] - n[1] * step, v[2] - n[2] * step)
                       for v in f.verts]
            moved += 1
    return moved


@dataclass
class BakedFace:
    verts: list[tuple[float, float, float]]  # 4 vertices (meters, Y up)
    uvs: list[tuple[float, float]]           # 4 UVs (Blender convention: v up, 0..1)
    normal: tuple[float, float, float]
    texture: Optional[str]                   # resolved texture id or None
    tintindex: int = -1
    cullface: Optional[str] = None
    # force_translucent (MC 1.21.4+ object texture): render translucent regardless
    # (glass), even when the PNG's alpha does not suggest it.
    force_translucent: bool = False
    # Part number. Vertex welding (to_mesh_arrays) happens only within one part:
    # the faces of one model weld into a connected mesh, while the separate pieces of a
    # complex block (create:deployer and the like) stay apart - see add_part.
    group: int = 0
    # Bone name for rigging: set by the rig baker (entity_import.bake_rigged_model), so
    # the bpy adapter knows which vertex group / armature bone the face belongs to.
    # None for ordinary static models.
    bone: Optional[str] = None
    # Textures drawn over this face's texture on the same geometry, in order, as
    # (texture id, glows) — a villager's biome/profession clothes, horse markings, eyes — or
    # (texture id, glows, tintindex) for a model face repeated over another (grass block side
    # overlay, see merge_overlay_faces).
    overlays: tuple = ()
    # The element sets `light_emission` (a glowing layer); used when the face becomes an overlay.
    glows: bool = False


@dataclass
class BakedGeometry:
    faces: list[BakedFace] = field(default_factory=list)
    # Height (meters) subtracted to put the lowest vertex on the ground, for rigged entity bakes:
    # layers of the same mob (wool, saddles, eyes) are baked with the body's value so they stay
    # aligned with it.
    ground: float = 0.0

    def add_part(self, other: "BakedGeometry") -> None:
        """Append the faces of another geometry as a SEPARATE part.

        Vertex welding (to_mesh_arrays) joins only faces of the same group, so the border
        between parts (the pieces of a complex model: the deployer's pole/hand, both
        halves of a double block) is NOT welded - the pieces stay independent.
        The other geometry's own grouping is kept with an offset, so its nested parts
        stick neither to each other nor to the parts already collected.
        """
        base = max((f.group for f in self.faces), default=-1) + 1
        for f in other.faces:
            f.group += base
            self.faces.append(f)

    def drop_degenerate_faces(self) -> int:
        """Make every face a valid polygon once its corners are welded, in place; returns how
        many faces were removed.

        A zero-size element (a line or a point in a mod's model — create:package_frogport) has
        faces whose corners coincide. Welded, such a face would repeat a vertex, which is an
        invalid mesh polygon: Blender's bmesh operators crash on it (split_edges in the double
        face removal). Coinciding neighbour corners collapse into one (a quad with two equal
        corners becomes a triangle); a face left with fewer than three distinct corners, or
        one that comes back to a corner it already passed, has no area and is removed —
        Minecraft draws nothing there either.
        """
        def key(p):
            return (round(p[0], 5), round(p[1], 5), round(p[2], 5))

        kept: list[BakedFace] = []
        for f in self.faces:
            keys = [key(p) for p in f.verts]
            idx = [i for i in range(len(keys)) if keys[i] != keys[i - 1]]
            if len(idx) < 3 or len({keys[i] for i in idx}) != len(idx):
                continue
            if len(idx) < len(keys):
                f.verts = [f.verts[i] for i in idx]
                f.uvs = [f.uvs[i] for i in idx]
            kept.append(f)
        dropped = len(self.faces) - len(kept)
        if dropped:
            self.faces[:] = kept
        return dropped

    # --- convenient views for the adapters / tests ---
    def to_mesh_arrays(self, weld: bool = True, flip: bool = True):
        """Flat arrays for building a mesh: (verts, quads, uv_per_loop, tex_per_face).

        weld: merge coinciding vertices (by rounded coordinates) WITHIN ONE part
              (face.group), so the faces of a model form one connected mesh instead of
              a set of loose quads. Vertices of different parts (pieces of a complex
              block) are never welded, even when they coincide - see add_part.
              Faces that welding would make invalid are fixed or removed from the
              geometry first (drop_degenerate_faces), so the i-th polygon still matches
              self.faces[i] and no polygon ever repeats a vertex.
        flip: reverse the winding of every face - the _FACE_DEFS winding gives an INWARD
              normal, so it is reversed by default to make the normals point outwards.
        uv/tex stay per face (UV per loop); welding vertices does not touch them.
        A "quad" has 3 corners where two corners of the face coincided.
        """
        if weld:
            self.drop_degenerate_faces()
        verts: list[tuple[float, float, float]] = []
        quads: list[tuple[int, int, int, int]] = []
        uvs: list[tuple[float, float]] = []
        textures: list[Optional[str]] = []
        index: dict[tuple, int] = {}

        def vid(p, group) -> int:
            if not weld:
                verts.append(p)
                return len(verts) - 1
            key = (group, round(p[0], 5), round(p[1], 5), round(p[2], 5))
            i = index.get(key)
            if i is None:
                i = len(verts)
                index[key] = i
                verts.append(p)
            return i

        for face in self.faces:
            fv, fuv = face.verts, face.uvs
            if flip:                       # flipping the normal = reversing the winding
                fv, fuv = list(reversed(fv)), list(reversed(fuv))
            quads.append(tuple(vid(p, face.group) for p in fv))
            uvs.extend(fuv)
            textures.append(face.texture)
        return verts, quads, uvs, textures


def _rotation_matrix(axis: str, angle_deg: float):
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    if axis == "x":
        return lambda p: (p[0], c * p[1] - s * p[2], s * p[1] + c * p[2])
    if axis == "y":
        return lambda p: (c * p[0] + s * p[2], p[1], -s * p[0] + c * p[2])
    # z
    return lambda p: (c * p[0] - s * p[1], s * p[0] + c * p[1], p[2])


def _apply_element_rotation(p, rot):
    """Rotate a vertex around the element origin following Minecraft rules.

    Two syntaxes: the classic single-axis `{axis, angle, origin, rescale}` and the MC 26.x+
    multi-axis `{x, y, z, origin}` (Euler angles in degrees, e.g. the hanging-sign templates).
    The multi-axis form is applied like JOML `rotationXYZ` (Z first, then Y, then X)."""
    if not rot:
        return p
    origin = rot.get("origin", [8, 8, 8])
    if "axis" not in rot and any(k in rot for k in ("x", "y", "z")):
        q = (p[0] - origin[0], p[1] - origin[1], p[2] - origin[2])
        for axis in ("z", "y", "x"):
            angle = float(rot.get(axis, 0) or 0)
            if angle:
                q = _rotation_matrix(axis, angle)(q)
        return (q[0] + origin[0], q[1] + origin[1], q[2] + origin[2])
    axis = rot.get("axis", "y")
    angle = rot.get("angle", 0)
    rescale = rot.get("rescale", False)
    fn = _rotation_matrix(axis, angle)
    px = (p[0] - origin[0], p[1] - origin[1], p[2] - origin[2])
    rx = fn(px)
    out = (rx[0] + origin[0], rx[1] + origin[1], rx[2] + origin[2])
    if rescale and angle % 90 != 0:
        # MC rescales so that the rotated element still reaches the block's borders
        scale = 1.0 / math.cos(math.radians(angle))
        # the scaling is applied in the plane perpendicular to the axis
        cx, cy, cz = out[0] - origin[0], out[1] - origin[1], out[2] - origin[2]
        if axis == "x":
            cy, cz = cy * scale, cz * scale
        elif axis == "y":
            cx, cz = cx * scale, cz * scale
        else:
            cx, cy = cx * scale, cy * scale
        out = (cx + origin[0], cy + origin[1], cz + origin[2])
    return out


def _rotate_uv(uv_corners: list[tuple[float, float]], rotation: int) -> list[tuple[float, float]]:
    """Rotate the UV assignment over the face corners (0/90/180/270), as MC does."""
    rotation = rotation % 360
    steps = rotation // 90
    for _ in range(steps):
        uv_corners = [uv_corners[-1]] + uv_corners[:-1]
    return uv_corners


def bake_model(model: ResolvedModel, scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Build the geometry of a resolved model.

    scale: conversion from MC space (0..16) to meters (1 block = 1 m by default).
    The model's texture_size is the coordinate space of explicit uvs (usually 16x16, but
    detailed mod models declare 32x32 and the like). A face without uv takes the element's
    projection in 0..16 (vanilla behaviour), normalised by 16 whatever the texture_size.
    """
    geo = BakedGeometry()
    tw, th = model.texture_size

    # Decide the coordinate space of EXPLICIT uv. texture_size (Forge/NeoForge) declares that
    # UVs live in that space (Create's cogwheels: uv 0..32 with texture_size 32). But many
    # *vanilla* packs declare a hi-res texture_size (e.g. 64x64, a Blockbench artefact) while
    # still authoring UVs in the vanilla 0..16 block space — vanilla Minecraft ignores
    # texture_size. Dividing those by 64 shrinks the UV 4x. Tell the cases apart by whether
    # the UVs actually reach past 16: only then are they in texture_size space.
    max_u = max_v = 0.0
    for el in model.elements:
        for face in el.get("faces", {}).values():
            uv = face.get("uv")
            if uv:
                max_u = max(max_u, float(uv[0]), float(uv[2]))
                max_v = max(max_v, float(uv[1]), float(uv[3]))
    eps = 1e-4
    uv_w = 16.0 if (tw > 16.0 and max_u <= 16.0 + eps) else tw
    uv_h = 16.0 if (th > 16.0 and max_v <= 16.0 + eps) else th

    for el in model.elements:
        raw_f = [float(v) for v in el["from"]]
        raw_t = [float(v) for v in el["to"]]
        # Normalize inverted boxes: some Blockbench exports store a mirrored element with
        # from > to on an axis. Minecraft builds the box from the per-axis min/max, so leaving
        # it as-is would give a negative-size (inside-out) cube with flipped normals — the
        # "all cubes inverted" symptom. Face names and explicit UVs are unaffected.
        f = [min(a, b) for a, b in zip(raw_f, raw_t)]
        t = [max(a, b) for a, b in zip(raw_f, raw_t)]
        rot = el.get("rotation")
        # Supplementaries' `extra_rotation` loader: an element-level extra angle (degrees) on
        # the element's rotation axis, to exceed vanilla's 22.5-degree steps (awnings).
        if isinstance(rot, dict) and "axis" in rot and el.get("extra_rotation"):
            try:
                rot = {**rot, "angle": float(rot.get("angle", 0)) + float(el["extra_rotation"])}
            except (TypeError, ValueError):
                pass
        faces = el.get("faces", {})

        # precompute the 8 corners (min/max per axis) with the element's rotation applied
        def corner(ix, iy, iz):
            p = (f[0] if ix == 0 else t[0],
                 f[1] if iy == 0 else t[1],
                 f[2] if iz == 0 else t[2])
            p = _apply_element_rotation(p, rot)
            return (p[0] * scale, p[1] * scale, p[2] * scale)

        for direction, face in faces.items():
            if direction not in _FACE_DEFS:
                continue
            explicit_uv = face.get("uv")
            uv = explicit_uv or _default_uv(direction, f, t)
            u1, v1, u2, v2 = [float(x) for x in uv]
            # explicit uvs are in texture_size space (or 16 for vanilla packs, see above);
            # automatic uvs in block space 0..16.
            norm_w, norm_h = (uv_w, uv_h) if explicit_uv else (16.0, 16.0)

            tex_ref = face_texture_ref(face.get("texture", ""), model.textures)
            tex, force_tl = (
                resolve_texture(tex_ref, model.textures, _where=f" (face {direction})")
                if tex_ref else (None, False))

            defs = _FACE_DEFS[direction]
            verts = [corner(*d[0]) for d in defs]

            # Skip zero-area faces — the sides of a flat/zero-thickness element (common in item
            # models). Their 4 corners collapse to fewer than 4 unique points, so after the
            # weld the quad gets duplicate vertex indices: a degenerate face that hangs
            # Blender's Edit Mode. MC renders nothing for such faces either. Rounding matches
            # the weld precision so near-zero faces are caught too.
            if len({(round(v[0], 5), round(v[1], 5), round(v[2], 5)) for v in verts}) < 4:
                continue

            # UV: gather the 4 corners in the MC convention (v down, 0..16) -> Blender (v up, 0..1)
            uv_pick = {(0, 0): (u1, v1), (1, 0): (u2, v1),
                       (1, 1): (u2, v2), (0, 1): (u1, v2)}
            uv_corners = [uv_pick[d[1]] for d in defs]
            uv_corners = _rotate_uv(uv_corners, int(face.get("rotation", 0)))
            uvs = [(uc / norm_w, 1.0 - vc / norm_h) for (uc, vc) in uv_corners]

            geo.faces.append(BakedFace(
                verts=verts,
                uvs=uvs,
                normal=_FACE_NORMALS[direction],
                texture=tex,
                tintindex=int(face.get("tintindex", -1)),
                cullface=face.get("cullface"),
                force_translucent=force_tl,
                glows=bool(el.get("light_emission", 0)),
            ))

    merge_overlay_faces(geo)
    return geo


_OBJ_LOADERS = ("neoforge:obj", "forge:obj")
# Single inline/referenced sub-model keys of wrapper loaders: separate_transforms `base`,
# mantle:retextured / supplementaries:jar `model`, and the like.
_SUBMODEL_KEYS = ("base", "model", "default")


def is_layer_loader(loader: Optional[str]) -> bool:
    """Loaders that only add per-layer render data to an ordinary generated item
    (`neoforge:item_layers`, `mantle:item_layer`): the item is still its layer textures."""
    return bool(loader) and loader.split(":")[-1] in ("item_layers", "item_layer")


def loader_submodels(resolved: ResolvedModel) -> list[tuple[str, object]]:
    """(key, model) pairs a custom loader assembles its geometry from; a model is an id string
    or an inline model object. Covers composite `children` (honoring `visibility`), Forge 1.18
    `parts`, `multi_layer` `layers`, separate_transforms `base`, wrapper `model`s and Botania's
    floating flowers (island + flower). Empty when the loader has no data-driven sub-models."""
    data = resolved.loader_data or {}
    loader = resolved.loader or ""
    if loader == "botania:floating_flower":
        out = [("island", data.get("island") or "botania:block/islands/island_grass")]
        if isinstance(data.get("flower"), (dict, str)):
            out.append(("flower", data["flower"]))
        return out
    for key in ("children", "parts", "layers"):
        group = data.get(key)
        if isinstance(group, dict):
            visibility = data.get("visibility") or {}
            out = [(k, v) for k, v in group.items()
                   if isinstance(v, (dict, str)) and visibility.get(k, True) is not False]
            if out:
                return out
    for key in _SUBMODEL_KEYS:
        v = data.get(key)
        if isinstance(v, dict) or (isinstance(v, str) and v
                                   and ".obj" not in v.rsplit("/", 1)[-1]):
            return [(key, v)]
    return []


def resolve_submodel(parent: ResolvedModel, key: str, ref, pack: ResourcePack) -> ResolvedModel:
    """Resolve one loader sub-model: an id is loaded normally, an inline object inherits the
    enclosing model's textures."""
    if isinstance(ref, str):
        return resolve_model(ref, pack)
    return resolve_model_data(ref, f"{parent.name}#{key}", pack,
                              base_textures=parent.textures, apply_patches=False)


def bake_resolved(resolved: ResolvedModel, pack: ResourcePack, scale: float = 1.0 / 16.0,
                  _depth: int = 0) -> BakedGeometry:
    """Bake a resolved model, dispatching on its custom loader.

    * no loader -> the ordinary element baker;
    * `neoforge:obj`/`forge:obj` -> the OBJ baker (Create wheels, valve handles);
    * loaders built from sub-models (composite, separate_transforms, retextured, Botania
      floating flowers...) -> each sub-model baked as its own composite part;
    * any other loader that still carries elements (connected textures, emissive layers,
      Supplementaries `extra_rotation`) -> its elements, since the loader doesn't change shape;
    * otherwise a warning and empty geometry (the shape is built in Java).
    """
    loader = resolved.loader
    if not loader:
        return bake_model(resolved, scale=scale)
    if loader in _OBJ_LOADERS:
        from .obj_model import bake_obj_model
        return bake_obj_model(resolved, pack, scale=scale)
    subs = loader_submodels(resolved) if _depth < 8 else []
    if subs:
        geo = BakedGeometry()
        top = None
        for key, ref in subs:
            try:
                part = bake_resolved(resolve_submodel(resolved, key, ref, pack), pack, scale,
                                     _depth + 1)
            except (FileNotFoundError, RecursionError) as e:
                log.warning("McMax: sub-model %r of %s skipped: %s", key, resolved.name, e)
                continue
            if not part.faces:
                continue
            if loader == "botania:floating_flower":
                ys = [v[1] for f in part.faces for v in f.verts]
                if key == "island":
                    top = max(ys)
                elif top is not None:       # stand the flower on the island
                    dy = top - min(ys)
                    for f in part.faces:
                        f.verts = [(v[0], v[1] + dy, v[2]) for v in f.verts]
            geo.add_part(part)
        return geo
    if resolved.elements:
        return bake_model(resolved, scale=scale)
    geo = _bake_loose_loader(resolved, pack, scale, _depth)
    if geo.faces:
        return geo
    log.warning("McMax: unknown model loader %r on %s — geometry skipped", loader, resolved.name)
    return BakedGeometry()


# Fields of a model JSON that are never geometry, whatever loader declares them.
_MODEL_FIELDS = frozenset({"loader", "parent", "textures", "display", "render_type",
                           "gui_light", "ambientocclusion", "texture_size", "overrides",
                           "credit", "groups", "flip_v", "particle", "transform"})


def _is_element_list(value) -> bool:
    return isinstance(value, list) and bool(value) and all(
        isinstance(e, dict) and "from" in e and "to" in e for e in value)


def loose_submodels(resolved: ResolvedModel, pack: ResourcePack) -> list[tuple[str, object]]:
    """The geometry an unknown loader's JSON still names, read by shape: inline models and
    element lists under keys of the loader's own (Mekanism's energy cube `frame`/`topPort`,
    Supplementaries' rope `knot`) are all parts of the shape; model ids are alternatives the
    Java code picks between (Botania's mana gun `gun_noclip`/`gun_clip`, Supplementaries'
    blackboard `frame`), so only the first that exists is taken. An OBJ file reference (any
    extension after `.obj`, Mekanism's `.obj.mek`) goes to the OBJ baker as a `#obj` part."""
    data = resolved.loader_data or {}
    parts, alternative = [], None
    for key, value in data.items():
        if key in _MODEL_FIELDS:
            continue
        if isinstance(value, str) and value:
            if ".obj" in value.rsplit("/", 1)[-1]:
                parts.append((key, {"#obj": value}))
            elif alternative is None and (":" in value or "/" in value):
                try:
                    if pack.load_model(value) is not None:
                        alternative = (key, value)
                except Exception:  # noqa: BLE001 - a malformed id is just not a model
                    pass
        elif isinstance(value, dict) and (value.get("elements") or value.get("parent")
                                          or value.get("loader")):
            parts.append((key, value))
        elif _is_element_list(value):
            parts.append((key, {"elements": value}))
    return parts + ([alternative] if alternative is not None else [])


def _loader_model_id(resolved: ResolvedModel, pack: ResourcePack) -> Optional[str]:
    """The id of the model in the chain that declares the loader (`block/backpack` for a
    `block/copper_backpack` that only changes its textures)."""
    for mid in [resolved.name] + list(resolved.parents):
        if not isinstance(mid, str) or not mid or mid.startswith("builtin/"):
            continue
        try:
            data = pack.load_model(mid)
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict) and data.get("loader") == resolved.loader:
            return mid
    return None


def sibling_parts(resolved: ResolvedModel, pack: ResourcePack) -> list[str]:
    """Part models of an unknown loader that names none in its JSON: the models next to the one
    declaring the loader and named after it (`block/backpack` -> `block/backpack_base`,
    `_straps`, `_left_pouch`...). The Java model adds optional pieces from the same files
    (tanks, a battery, fluid) in place of others, so only the parts made of the common
    material set are kept: the texture variables most of them share."""
    mid = _loader_model_id(resolved, pack)
    if not mid:
        return []
    ns, path = split_id(mid, "models")
    folder, _, leaf = path.rpartition("/")
    if not folder:
        return []
    found = []
    for cand in pack.list_models(f"{ns}:{folder}"):
        cleaf = split_id(cand, "models")[1].rsplit("/", 1)[-1]
        if not cleaf.startswith(leaf + "_"):
            continue
        try:
            data = pack.load_model(cand)
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict) and data.get("elements") and not data.get("loader"):
            found.append((cand, frozenset((data.get("textures") or {}).keys()) - {"particle"}))
    if not found:
        return []
    counts: dict = {}
    for _cand, keys in found:
        counts[keys] = counts.get(keys, 0) + 1
    common = max(counts, key=lambda k: (counts[k], len(k)))
    return [cand for cand, keys in found if keys == common]


def _state_variant_model(resolved: ResolvedModel, pack: ResourcePack) -> Optional[str]:
    """A model the Java loader picks per block state from a folder of the mod's own, named
    after the loader's model (Supplementaries' `way_sign` -> `special_models/block/way_signs/
    way_sign_oak`, one per wood): the oak one when there is one, else the first. Only folders
    outside the plain block/item models are looked in."""
    mid = _loader_model_id(resolved, pack)
    if not mid:
        return None
    ns, path = split_id(mid, "models")
    leaf = path.rsplit("/", 1)[-1]
    try:
        found = sorted(rel for n, rel in pack.list_assets(".json", ("models/",))
                       if n == ns and not rel.startswith(("models/block/", "models/item/"))
                       and rel.rsplit("/", 1)[-1].startswith(leaf + "_"))
    except Exception:  # noqa: BLE001
        return None
    if not found:
        return None
    oak = [r for r in found if r.rsplit("/", 1)[-1] == f"{leaf}_oak.json"]
    rel = (oak or found)[0]
    return f"{ns}:{rel[len('models/'):-len('.json')]}"


def _bake_loose_loader(resolved: ResolvedModel, pack: ResourcePack, scale: float,
                       _depth: int) -> BakedGeometry:
    """Bake an unknown loader from the sub-models its JSON names (loose_submodels), each one a
    part, or else from its named part files (sibling_parts), which take the textures the
    model sets (a copper backpack's clips). Empty when there are none: the shape is then
    built in Java."""
    geo = BakedGeometry()
    if _depth >= 8:
        return geo
    subs = loose_submodels(resolved, pack)
    if not subs:
        variant = _state_variant_model(resolved, pack)
        if variant is not None:
            try:
                return bake_resolved(resolve_model(variant, pack), pack, scale, _depth + 1)
            except (FileNotFoundError, RecursionError):
                pass
        for cand in sibling_parts(resolved, pack):
            try:
                part = resolve_model(cand, pack)
            except (FileNotFoundError, RecursionError):
                continue
            part.textures.update({k: v for k, v in resolved.textures.items()
                                  if k != "particle" and k in part.textures})
            baked = bake_model(part, scale=scale)
            if baked.faces:
                geo.add_part(baked)
        return geo
    for key, ref in subs:
        try:
            if isinstance(ref, dict) and "#obj" in ref:
                from .obj_model import bake_obj_model
                sub = ResolvedModel(textures=resolved.textures, elements=[],
                                    name=f"{resolved.name}#{key}", obj_model=ref["#obj"],
                                    flip_v=bool((resolved.loader_data or {}).get("flip_v")))
                part = bake_obj_model(sub, pack, scale=scale)
            else:
                part = bake_resolved(resolve_submodel(resolved, key, ref, pack), pack, scale,
                                     _depth + 1)
        except (FileNotFoundError, RecursionError, ValueError, TypeError) as e:
            log.warning("McMax: sub-model %r of %s skipped: %s", key, resolved.name, e)
            continue
        if part.faces:
            geo.add_part(part)
    return geo


def bake_block(name: str, pack: ResourcePack, scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Convenience wrapper: model id -> geometry (loader-aware, see bake_resolved)."""
    return bake_resolved(resolve_model(name, pack), pack, scale=scale)
