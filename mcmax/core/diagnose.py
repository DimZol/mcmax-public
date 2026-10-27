# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Why an asset baked to nothing, in words a user can act on.

Everything the files allow is built; what is left empty is empty in the files too: a model or
texture the mod does not ship (a leftover of an older version), a block drawn by Java code
with no model of it in the jar, a technical block the game never draws. Add Many reports these
as failures with the reason instead of placing an empty object. Pure Python, no bpy.
"""

from __future__ import annotations

import os
from typing import Optional

from .mc_model import ResourcePack, resolve_model, split_id


def _texture_exists(pack: ResourcePack, tex: str) -> bool:
    try:
        p = pack.texture_path(tex)
    except Exception:  # noqa: BLE001
        return False
    return bool(p and os.path.isfile(p))


def _textures_used(resolved) -> list:
    """Texture ids the model's faces or item layers draw (particle excluded)."""
    from .mc_model import resolve_texture_var
    out = []
    if resolved.elements:
        for el in resolved.elements:
            for face in (el.get("faces") or {}).values():
                ref = face.get("texture") if isinstance(face, dict) else None
                if isinstance(ref, str):
                    tex = resolve_texture_var(ref, resolved.textures) if ref.startswith("#") \
                        else ref
                    if tex and tex not in out:
                        out.append(tex)
    else:
        for key in sorted(resolved.textures):
            if key.startswith("layer"):
                tex = resolved.textures[key]
                if isinstance(tex, str) and not tex.startswith("#") and tex not in out:
                    out.append(tex)
    return out


def _model_reason(model_id: str, pack: ResourcePack, kind: str) -> Optional[str]:
    try:
        resolved = resolve_model(model_id, pack)
    except FileNotFoundError:
        return f"its model {model_id} is not in the files"
    except RecursionError:
        return f"its model {model_id} is its own parent"
    parents = [p for p in resolved.parents if isinstance(p, str)]
    if any(split_id(p, "models")[1].startswith("builtin/entity") for p in parents):
        return "drawn by Java code (builtin/entity) and no model of it was found in the jar"
    if resolved.missing_parents:
        return f"its parent model {resolved.missing_parents[0]} is not in the files"
    if resolved.loader and not resolved.elements:
        return f"its shape is built in Java by the model loader {resolved.loader}"
    used = _textures_used(resolved)
    missing = [t for t in used if not _texture_exists(pack, t)]
    if used and len(missing) == len(used):
        return f"its texture {missing[0]} is not in the files"
    if used:
        return "its textures are fully transparent"
    if kind == "ITEM":
        return "its model names no texture (an internal model, not an item)"
    return ("drawn by Java code (a block entity) with no model of it in the jar, or never "
            "drawn at all (a technical block)")


def why_empty(kind: str, asset_id: str, pack: ResourcePack) -> str:
    """A one-line reason a block or item baked to no geometry."""
    try:
        if kind == "BLOCK":
            from .blockstates import _resolve_blockstate, effective_props, parse_block_id, \
                select_applies
            name, props = parse_block_id(asset_id)
            bs = _resolve_blockstate(name, pack)
            if not bs:
                return "it has no blockstate file"
            models = [a.get("model") for a in select_applies(bs, effective_props(bs, props))
                      if a.get("model")]
            if not models:
                return "its blockstate names no model for the default state"
            reasons = [_model_reason(m, pack, kind) for m in models]
            return next((r for r in reasons if r), "it draws nothing")
        if kind == "ITEM":
            from .item_model import _item_model_path
            return _model_reason(_item_model_path(asset_id, pack), pack, kind) or \
                "it draws nothing"
    except Exception as exc:  # noqa: BLE001 - a diagnosis must never fail the caller
        return f"it draws nothing ({exc})"
    return "it draws nothing (no model of it was found)"
