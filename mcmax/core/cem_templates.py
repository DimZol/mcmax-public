# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Vanilla mob (and other entity) geometry via the **CEM Template Loader** dataset.

Vanilla entity models live in compiled Java, so they are NOT in the jar and cannot be read
there. The Blockbench plugin *CEM Template Loader* ships default OptiFine models for every
vanilla entity; it fetches them from the `wynem` project as a single JSON. We consume that same
public dataset: a map of entity id -> a stringified OptiFine `.jem` (the exact format
`entity_import.parse_jem` reads) plus an embedded base64 texture. We download it once into the
cache and, for a chosen entity, bake it through the shared rig baker so vanilla mobs auto-rig
just like modded (GeckoLib) and resource-pack (CEM) ones. This is also how the previously
un-portable non-mobs (boat, minecart, end_crystal) become addable — they are in the same file.

Textures come from the user's own vanilla jar (version-correct) via the resource-pack stack; the
dataset's embedded base64 is only a fallback for when the jar lacks the texture.

License: the wynem repo carries no explicit license, so we DO NOT redistribute the data — we
fetch and cache it at runtime exactly as the plugin does. Attribution: CEM Template Loader /
wynem by Ewan Howell (https://github.com/ewanhowell5195).

Schema (dataset version 4.x):
  { "categories": [ {"type":"heading","text":..} | {"name":..,"entities":[{"id":..,"name"?}]} ],
    "models": { "<id>": {"texture_data": "<base64 png>", "model": "<stringified .jem>"} } }
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import urllib.request
from typing import Optional

from .mc_model import ResourcePack, write_atomic
from .builtins import find_entity_texture, index_entity_textures

log = logging.getLogger("mcmax")

TEMPLATE_PREFIX = "cemtpl:"
_FILE = "cem_template_models.json"

# Mirrors, in the same fallback order the plugin uses.
TEMPLATE_URLS = (
    "https://ewanhowell.com/assets/json/cem_template_models.json",
    "https://raw.githubusercontent.com/ewanhowell5195/ewanhowell/main/public/assets/json/"
    "cem_template_models.json",
    "https://cdn.jsdelivr.net/gh/ewanhowell5195/ewanhowell/public/assets/json/cem_template_models.json",
)

# The dataset groups entities under named categories; "Unsupported" holds ids with no working
# model, so we skip it. Everything else (Regular, Baby, Custom, Legacy) is exposed.
_SKIP_CATEGORIES = {"Unsupported"}

# Version-pinned duplicates (cow_21.4, chest_14, bat_20.2, axolotl_baby_21.11) — the dataset
# ships one per MC version; we expose only the un-suffixed base to keep the list clean.
_VERSION_RE = re.compile(r"_\d+(\.\d+)?$")


# ---------------------------------------------------------------------------
# cache / network
# ---------------------------------------------------------------------------

def template_cache_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "cem_templates", _FILE)


def is_downloaded(cache_dir: str) -> bool:
    return bool(cache_dir) and os.path.isfile(template_cache_path(cache_dir))


def download_templates(cache_dir: str, timeout: float = 30.0, cancel=None) -> Optional[str]:
    """Fetch the template JSON into the cache, trying mirrors in order. Returns the path or None.

    Network — the caller (operator) runs it off the UI thread / on explicit user action.
    `cancel` (a threading.Event) stops it between chunks; nothing is written then."""
    dest = template_cache_path(cache_dir)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    for url in TEMPLATE_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mcmax (Blender addon)"})
            chunks = []
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                while True:
                    if cancel is not None and cancel.is_set():
                        return None
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    chunks.append(chunk)
            raw = b"".join(chunks)
            json.loads(raw.decode("utf-8"))          # validate before writing
            write_atomic(dest, raw)
            return dest
        except Exception:  # noqa: BLE001 — try the next mirror
            log.warning("McMax: CEM template download failed from %s", url)
    return None


_RAW_MEMO: dict = {}


def load_raw(cache_dir: str) -> Optional[dict]:
    """The cached template dataset, or None if not downloaded / unreadable. Parsed once per
    file state (it is consulted on every mob bake to place resource-pack parts)."""
    if not cache_dir:
        return None
    p = template_cache_path(cache_dir)
    try:
        st = os.stat(p)
    except OSError:
        return None
    key = (os.path.abspath(p), int(st.st_mtime), st.st_size)
    if key in _RAW_MEMO:
        return _RAW_MEMO[key]
    try:
        with open(p, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (ValueError, OSError):
        log.exception("McMax: could not read cached CEM templates")
        return None
    _RAW_MEMO.clear()
    _RAW_MEMO[key] = data
    return data


# ---------------------------------------------------------------------------
# pure parsing
# ---------------------------------------------------------------------------

def _pretty(eid: str) -> str:
    return eid.replace("_", " ").title()


def _model_keys(data: dict) -> dict:
    """entity id -> model key, honoring an entity's explicit `model` alias.

    Many vanilla reskins reuse another entity's geometry and say so in the data (husk ->
    "zombie", cave_spider -> "spider", stray -> "skeleton"); their own id is not a `models`
    key. The texture still resolves per-id (entity/<id>/…), so only the geometry is shared."""
    out = {}
    for cat in data.get("categories") or []:
        if cat.get("type") == "heading":
            continue
        for e in cat.get("entities") or []:
            eid = e.get("id")
            if eid:
                out[eid] = e.get("model") or eid
    return out


def iter_entities(data: dict):
    """Yield (id, label) for every entity in the dataset whose (possibly aliased) model exists —
    skipping heading rows and the Unsupported category. Pure (no I/O)."""
    models = data.get("models") or {}
    keys = _model_keys(data)
    for cat in data.get("categories") or []:
        if cat.get("type") == "heading" or cat.get("name") in _SKIP_CATEGORIES:
            continue
        for e in cat.get("entities") or []:
            eid = e.get("id")
            if eid and not _VERSION_RE.search(eid) and keys.get(eid, eid) in models:
                yield eid, (e.get("name") or _pretty(eid))


def label_for(data: dict, entity_id: str) -> str:
    """Readable name for an id (its dataset name, else prettified)."""
    for eid, label in iter_entities(data):
        if eid == entity_id:
            return label
    return _pretty(entity_id)


def template_model(data: dict, entity_id: str):
    """Parse one entity's stringified JEM into an ImportedModel, or None. Follows the entity's
    `model` alias so reskins (husk, stray, cave_spider…) resolve to their base geometry."""
    from . import entity_import
    model_key = _model_keys(data).get(entity_id, entity_id)
    m = (data.get("models") or {}).get(model_key)
    if not m or "model" not in m:
        return None
    try:
        return entity_import.parse_jem(json.loads(m["model"]))
    except (ValueError, TypeError):
        log.warning("McMax: bad CEM template model for %s", entity_id)
        return None


# ---------------------------------------------------------------------------
# baking
# ---------------------------------------------------------------------------

def bake_template(entity_id: str, pack: ResourcePack, cache_dir: str):
    """(BakedGeometry, [RiggedBone]) for a `cemtpl:<id>` entity, or None.

    Geometry comes from the cached template; the texture is resolved from the pack stack (the
    vanilla jar layer), version-correct. Returns None if the dataset isn't downloaded or the
    entity/model is missing — the caller then reports "download templates"."""
    from . import entity_import
    if entity_id.startswith(TEMPLATE_PREFIX):
        entity_id = entity_id[len(TEMPLATE_PREFIX):]
    data = load_raw(cache_dir)
    if data is None:
        return None
    model = template_model(data, entity_id)
    if model is None or not model.bones:
        return None
    extra = [model.texture] if model.texture else []
    tex = find_entity_texture(pack, entity_id, extra) or f"entity/{entity_id}/{entity_id}"
    # a resource pack's model of the entity (same OptiFine part names) replaces its parts
    from .pack_models import template_overrides
    return entity_import.bake_rigged_model(model, tex,
                                           overrides=template_overrides(pack, entity_id, model))


def _has_boxes(model) -> bool:
    """True if the model has any box geometry (parse_jem keeps only textureOffset boxes, so
    per-face-uv-only models like arrow/decorated_pot come back empty and are skipped)."""
    stack = list(model.bones)
    while stack:
        b = stack.pop()
        if b.boxes:
            return True
        stack.extend(b.children)
    return False


def available_entities(data: dict, pack: ResourcePack):
    """Like iter_entities but only entities the pack can actually build AND texture — individual
    per-model verification so broken ones never appear in the list: no box geometry (arrow,
    decorated_pot use per-face UV we don't read), or no resolvable skin (bed's skin lives under
    block/ on modern versions; anything absent on this MC version). Scans the pack's entity
    textures once."""
    index = index_entity_textures(pack)
    for eid, label in iter_entities(data):
        model = template_model(data, eid)
        if model is None or not _has_boxes(model):
            continue
        extra = [model.texture] if model.texture else []
        if find_entity_texture(pack, eid, extra, index=index) is not None:
            yield eid, label


def embedded_texture_png(data: dict, entity_id: str) -> Optional[bytes]:
    """The dataset's embedded texture as PNG bytes (fallback when the jar lacks it)."""
    m = (data.get("models") or {}).get(entity_id)
    if not m or "texture_data" not in m:
        return None
    try:
        return base64.b64decode(m["texture_data"])
    except (ValueError, TypeError):
        return None
