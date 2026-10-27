# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Resource-pack entity models (OptiFine CEM `.jem`) applied over the vanilla mobs.

A pack replaces a mob's model with `optifine/cem/<entity>.jem` (or
`optifine/cem/<entity>/<entity>.jem`). OptiFine names entities and parts its own way — `dragon`,
`sheep_wool`, parts `leg1`..`leg4`, `headwear` — while the jar models use the vanilla layer and
part names (`ender_dragon`, `sheep#wool`, `right_hind_leg`, `hat`). This module finds a mob's
pack model and maps its parts onto the jar parts without per-mob tables:

  * entity names: `<name>#main`, `<mob>_<layer>` -> `<mob>#<layer>`, underscore-insensitive
    names, and the few OptiFine names that are different words (_ENTITY_ALIASES);
  * part names: equal names, then equal name tokens (`front_left_leg` = `left_front_leg`,
    `back` = `hind`), then — when the CEM Template Loader dataset is downloaded — OptiFine's
    default model of that entity, whose parts carry the OptiFine names with vanilla geometry:
    each is matched to the jar part with the same box sizes at the nearest pivot.

OptiFine semantics are kept: a listed part replaces the vanilla part's boxes and is drawn in
that part's frame (the vanilla pose still applies), `attach` adds to it, unlisted parts stay
vanilla and unknown part names are ignored. Pure Python, no bpy.
"""

from __future__ import annotations

import logging
import math
import posixpath
import re
import statistics
from dataclasses import dataclass, field, replace
from typing import Optional

from .entity_import import (
    _CEM_PREFIXES, IMPORT_PREFIX, ROOT_PART, ImportedModel, PartOverride, _Bone, _parse_asset,
)
from .mc_model import ResourcePack

log = logging.getLogger("mcmax")

# OptiFine entity names that are not the vanilla model name with other punctuation.
_ENTITY_ALIASES = {
    "dragon": "ender_dragon",
    "head_dragon": "dragon_skull",
    "head_creeper": "creeper_head",
    "head_piglin": "piglin_head",
    "head_player": "player_head",
    "head_skeleton": "skeleton_skull",
    "head_wither_skeleton": "wither_skeleton_skull",
    "head_zombie": "zombie_head",
    "tropical_fish_a": "tropical_fish_small",
    "tropical_fish_b": "tropical_fish_large",
    "tropical_fish_pattern_a": "tropical_fish_small#pattern",
    "tropical_fish_pattern_b": "tropical_fish_large#pattern",
    "lead_knot": "leash_knot",
    "wolf_collar": "wolf",
}
# OptiFine's harness parts of a horse model -> the parts of the 26.x saddle layer.
_HARNESS = {"saddle": "saddle", "headpiece": "head_saddle", "noseband": "mouth_saddle_wrap",
            "left_bit": "left_saddle_mouth", "right_bit": "right_saddle_mouth",
            "left_rein": "left_saddle_line", "right_rein": "right_saddle_line"}
# Words OptiFine and vanilla use for the same thing in part names.
_PART_SYNONYMS = {"back": "hind", "rear": "hind", "headwear": "hat", "bodywear": "jacket",
                  "hand": "arm"}
# Pivot distances (model units): a name match whose template part sits farther than
# _NAME_TOLERANCE from the jar part is wrong (OptiFine numbers some parts from 1, vanilla from
# 0); parts with equal boxes farther apart than _MAX_PIVOT_DISTANCE are not the same part;
# parts with different boxes are still the same part when their pivots coincide.
_NAME_TOLERANCE = 2.0
_MAX_PIVOT_DISTANCE = 16.0
_SAME_PIVOT = 1.0


# ---------------------------------------------------------------------------
# entity names
# ---------------------------------------------------------------------------

def layer_key_for(cem_name: str, layer_keys) -> Optional[str]:
    """The jar layer key (`<model>#<layer>`) an OptiFine CEM entity name stands for, or None."""
    name = cem_name.lower()
    alias = _ENTITY_ALIASES.get(name)
    if alias is not None:
        key = alias if "#" in alias else f"{alias}#main"
        return key if key in layer_keys else None
    if f"{name}#main" in layer_keys:
        return f"{name}#main"
    tokens = name.split("_")
    for i in range(len(tokens) - 1, 0, -1):
        layer = "_".join(tokens[i:])
        for j in range(i):                    # trader_llama_decor -> llama#decor
            key = f"{'_'.join(tokens[j:i])}#{layer}"
            if key in layer_keys:
                return key
    squashed = name.replace("_", "")
    for key in layer_keys:
        model, _, layer = key.partition("#")
        if layer == "main" and model.replace("_", "") == squashed:
            return key
    return None


def _pack_jems(pack: ResourcePack):
    """(ns, rel, stem) of every base model location — `optifine/cem/<stem>.jem` or
    `optifine/cem/<stem>/<stem>.jem` — in pack priority order."""
    try:
        assets = pack.list_assets(".jem", _CEM_PREFIXES)
    except Exception:  # noqa: BLE001 — a broken source must not break baking
        log.exception("McMax: CEM model discovery failed")
        return
    for ns, rel in assets:
        stem = posixpath.basename(rel)[:-len(".jem")]
        folder = posixpath.dirname(rel)
        if folder.rstrip("/") in ("optifine/cem", "mcpatcher/cem") or \
                posixpath.basename(folder) == stem:
            yield ns, rel, stem


@dataclass
class ModelFamily:
    """The CEM files of one entity in the top pack that has any: the default model
    `<stem>.jem`, alternatives `<stem>K.jem` and the rule file `<stem>.properties`."""
    ns: str
    folder: str
    stem: str
    base: Optional[str] = None            # rel of <stem>.jem
    properties: Optional[str] = None      # rel of <stem>.properties
    numbered: dict = field(default_factory=dict)   # K -> rel of <stem>K.jem (K >= 2)

    def ref(self, rel: str) -> tuple:
        return (self.ns, rel, self.stem)


def _in_cem_location(folder: str, stem: str) -> bool:
    return folder.rstrip("/") in ("optifine/cem", "mcpatcher/cem") or \
        posixpath.basename(folder) == stem


def _stem_entity_ok(stem: str, layer_key: str, entity: Optional[str], layer_keys) -> bool:
    """False when a CEM name of a layer belongs to another mob sharing that layer: the llama
    and the trader llama both draw `llama#decor`, from `llama_decor` and `trader_llama_decor`."""
    if not entity:
        return True
    layer = layer_key.partition("#")[2]
    owner = stem[:-len(layer) - 1] if layer != "main" and stem.endswith("_" + layer) else stem
    return owner == entity or f"{owner}#main" not in layer_keys


def find_model_family(pack: ResourcePack, layer_key: str, layer_keys,
                      entity: Optional[str] = None) -> Optional[ModelFamily]:
    """The ModelFamily of a jar layer (None when no pack models that entity). entity, when
    given, is the mob drawing the layer: other mobs' models of a shared layer are skipped."""
    try:
        files = pack.list_assets(".jem", _CEM_PREFIXES) + \
            pack.list_assets(".properties", _CEM_PREFIXES)
    except Exception:  # noqa: BLE001 — a broken source must not break baking
        log.exception("McMax: CEM model discovery failed")
        return None
    families: dict = {}
    for ns, rel in files:
        if ns != "minecraft":
            continue
        folder = posixpath.dirname(rel)
        name, _, ext = posixpath.basename(rel).rpartition(".")
        if ext == "properties":
            stem, num = name, ""
        else:
            m = re.match(r"^(.*?)(\d*)$", name)
            stem, num = m.group(1), m.group(2)
        if not stem or not _in_cem_location(folder, stem) \
                or layer_key_for(stem, layer_keys) != layer_key \
                or not _stem_entity_ok(stem, layer_key, entity, layer_keys):
            continue
        fam = families.setdefault((folder, stem), ModelFamily(ns, folder, stem))
        if ext == "properties":
            fam.properties = rel
        elif not num:
            fam.base = rel
        elif int(num) >= 2:
            fam.numbered[int(num)] = rel
    return next(iter(families.values()), None)


def find_pack_model(pack: ResourcePack, layer_key: str, layer_keys,
                    entity: Optional[str] = None) -> Optional[tuple]:
    """(ns, rel, stem) of the top pack's CEM model for a jar layer, or None (entity: see
    find_model_family)."""
    for ns, rel, stem in _pack_jems(pack):
        if ns == "minecraft" and layer_key_for(stem, layer_keys) == layer_key \
                and _stem_entity_ok(stem, layer_key, entity, layer_keys):
            return ns, rel, stem
    return None


# ---------------------------------------------------------------------------
# part names
# ---------------------------------------------------------------------------

def _tokens(name: str) -> frozenset:
    return frozenset(_PART_SYNONYMS.get(t, t) for t in name.lower().split("_") if t)


def _signature(bone: _Bone) -> tuple:
    """Rotation-free shape of a part: the sorted sizes of its (ungrown) boxes."""
    return tuple(sorted(tuple(sorted(round(c, 2) for c in (b.uv_size or b.size)))
                        for b in bone.boxes))


def _base_parts(model: ImportedModel) -> dict:
    """Part name -> (rest pivot in absolute CEM coordinates, signature) for every part."""
    out: dict = {}
    start = (0.0, 24.0, 0.0) if model.kind == "java" else (0.0, 0.0, 0.0)

    def walk(bone: _Bone, off: tuple) -> None:
        off = (off[0] + bone.translate[0], off[1] + bone.translate[1],
               off[2] + bone.translate[2])
        pivot = (off[0] + bone.pivot[0], off[1] + bone.pivot[1], off[2] + bone.pivot[2])
        out.setdefault(bone.name, (pivot, _signature(bone)))
        for child in bone.children:
            walk(child, off)

    for b in model.bones:
        walk(b, start)
    return out


def _assign(cost: list) -> list:
    """Minimum-cost assignment (Hungarian algorithm): for each row of a rows x cols cost
    matrix with rows <= cols, the column it gets."""
    n, m = len(cost), len(cost[0]) if cost else 0
    inf = float("inf")
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    owner, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        owner[0] = i
        j0 = 0
        minv, used = [inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = owner[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if owner[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            owner[j0] = owner[j1]
            j0 = j1
    out = [-1] * n
    for j in range(1, m + 1):
        if owner[j]:
            out[owner[j] - 1] = j - 1
    return out


def map_parts(names, base: ImportedModel, template: Optional[ImportedModel] = None,
              check_names: bool = True) -> dict:
    """OptiFine part name -> part name of `base`, for the names that can be placed.

    Names and name tokens give the first pairs. With the OptiFine default model of the entity
    (template), every pair is checked against its geometry (unless check_names is False — a
    template borrowed from another entity, such as the adult of a baby, says nothing about the
    names), and the remaining parts are assigned by shape: among parts with the same boxes, the
    assignment with the least total pivot distance (after the offset between the two models,
    measured on parts whose boxes are unique); a part whose boxes changed still pairs with a
    part at the same pivot."""
    parts = _base_parts(base)
    free = dict(parts)
    out: dict = {}
    pending = []
    for n in dict.fromkeys(names):
        if n in free:
            out[n] = n
            del free[n]
            continue
        hits = [p for p in free if _tokens(p) == _tokens(n)]
        if len(hits) == 1:
            out[n] = hits[0]
            del free[hits[0]]
        else:
            pending.append(n)
    if template is None:
        return out

    tpl = {b.name: (b.pivot, _signature(b)) for b in template.bones}
    shape_count: dict = {}
    for _pivot, sig in parts.values():
        shape_count[sig] = shape_count.get(sig, 0) + 1

    def pairs_with(require_unique: bool) -> list:
        return [(tpl[n][0], parts[p][0]) for n, p in out.items()
                if n in tpl and tpl[n][1] and tpl[n][1] == parts[p][1]
                and (not require_unique or shape_count.get(parts[p][1]) == 1)]

    pairs = pairs_with(True) or pairs_with(False)
    offset = tuple(statistics.median(bp[i] - tp[i] for tp, bp in pairs) for i in range(3)) \
        if pairs else (0.0, 0.0, 0.0)

    def at(n: str) -> tuple:
        p = tpl[n][0]
        return (p[0] + offset[0], p[1] + offset[1], p[2] + offset[2])

    def elsewhere(n: str, p: str) -> bool:
        """Another part has the shape OptiFine's part has: the name may be numbered off
        (tentacle1 is the jar's tentacle0). Without one the name stands (the dragon's head,
        whose jar model adds boxes and moved it)."""
        return any(s == tpl[n][1] for q, (_pv, s) in parts.items() if q != p)

    for n, p in list(out.items()) if check_names else ():
        if n in tpl and tpl[n][1] and elsewhere(n, p) and (
                tpl[n][1] != parts[p][1] or math.dist(at(n), parts[p][0]) > _NAME_TOLERANCE):
            del out[n]
            free[p] = parts[p]
            pending.append(n)

    groups: dict = {}
    for n in pending:
        if n in tpl and tpl[n][1]:
            groups.setdefault(tpl[n][1], []).append(n)
    for sig, rows in groups.items():
        cols = [p for p, (_pv, s) in free.items() if s == sig]
        if not cols:
            continue
        cost = [[math.dist(at(n), free[p][0]) for p in cols] for n in rows]
        if len(rows) <= len(cols):
            picks = list(zip(rows, (cols[j] for j in _assign(cost))))
        else:
            transposed = [list(col) for col in zip(*cost)]
            picks = [(rows[i], p) for p, i in zip(cols, _assign(transposed))]
        for n, p in picks:
            if math.dist(at(n), free[p][0]) <= _MAX_PIVOT_DISTANCE:
                out[n] = p
        for n, p in picks:
            if out.get(n) == p:
                free.pop(p, None)

    for n in pending:
        if n in out or n not in tpl or not free:
            continue
        p = min(free, key=lambda q: math.dist(at(n), free[q][0]))
        if math.dist(at(n), free[p][0]) <= _SAME_PIVOT:
            out[n] = p
            del free[p]
    return out


def part_overrides(pack_model: ImportedModel, base: ImportedModel,
                   template: Optional[ImportedModel] = None, check_names: bool = True) -> dict:
    """Base part name -> [PartOverride] for the parts of a pack model."""
    chains = _chains(pack_model, base, template) if check_names else {}
    mapping = map_parts([b.name for b in pack_model.bones if b.name not in chains], base,
                        template, check_names)
    parts = _base_parts(base)
    out: dict = {}
    for b in pack_model.bones:
        target = mapping.get(b.name)
        if target is None and b.name == ROOT_PART and ROOT_PART not in parts:
            target = ROOT_PART        # the vanilla root has no boxes, so it is not a bone
        if target is None and b.name in chains:
            targets, origin = chains[b.name]
            for t in targets:
                out.setdefault(t, []).append(PartOverride(
                    bone=b, texture=pack_model.texture, texture_size=pack_model.texture_size,
                    origin=origin))
            continue
        if target is None:
            log.info("McMax: pack model part %r matches no vanilla part — ignored", b.name)
            continue
        out.setdefault(target, []).append(
            PartOverride(bone=b, texture=pack_model.texture, texture_size=pack_model.texture_size))
    return out


def _chains(pack_model: ImportedModel, base: ImportedModel,
            template: Optional[ImportedModel]) -> dict:
    """OptiFine part name -> ([jar parts], origin) for a part that stands for a whole chain of
    jar parts: OptiFine's dragon has one `spine` its renderer draws at every neck and tail
    segment, the jar has neck0..4 and tail0..11. A pack part whose OptiFine default shape no
    other OptiFine part has, while three or more jar parts have it (none named by the pack),
    replaces each of them; `origin` is the rest offset of the one nearest the pack part, so
    every segment draws it as that one does."""
    if template is None:
        return {}
    tpl = {b.name: _signature(b) for b in template.bones}
    count: dict = {}
    for sig in tpl.values():
        count[sig] = count.get(sig, 0) + 1
    parts = _base_parts(base)
    names = {b.name for b in pack_model.bones}
    out = {}
    for b in pack_model.bones:
        sig = tpl.get(b.name)
        if not sig or count.get(sig) != 1 or b.name in parts:
            continue
        same = [p for p, (_pv, s) in parts.items() if s == sig]
        if len(same) < 3 or names & set(same):
            continue
        first = min(same, key=lambda p: math.dist(parts[p][0], b.pivot))
        out[b.name] = (same, _part_offsets(base)[first])
    return out


def _part_offsets(model: ImportedModel) -> dict:
    """Part name -> its rest offset (the sum of the part translations down to it, from where
    jar parts sit), the frame a pack part replacing it is drawn in."""
    out: dict = {}
    start = (0.0, 24.0, 0.0) if model.kind == "java" else (0.0, 0.0, 0.0)

    def walk(bone: _Bone, off: tuple) -> None:
        off = (off[0] + bone.translate[0], off[1] + bone.translate[1],
               off[2] + bone.translate[2])
        out.setdefault(bone.name, off)
        for child in bone.children:
            walk(child, off)

    for b in model.bones:
        walk(b, start)
    return out


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------

def fix_moved_textures(pack: ResourcePack, model: ImportedModel) -> None:
    """Packs made for older versions name textures that have moved since
    (`textures/entity/witch.png` is `entity/witch/witch` now). A missing texture of the model
    or a part becomes the entity texture with the same file name, or is dropped so the part
    uses the mob's own skin."""
    from .builtins import index_entity_textures
    from .random_entities import texture_rel
    index = None

    def fix(tex):
        nonlocal index
        if not tex:
            return tex
        ns, rel = texture_rel(tex)
        try:
            if pack.open_asset(ns, rel) is not None:
                return tex
        except Exception:  # noqa: BLE001 — treat an unreadable source as missing
            pass
        if index is None:
            index = index_entity_textures(pack)
        name = posixpath.basename(tex)
        hits = sorted(t for t in index if posixpath.basename(t) == name)
        if hits:
            log.info("McMax: pack texture %s moved to %s", tex, hits[0])
        return min(hits, key=len) if hits else None

    model.texture = fix(model.texture)
    stack = list(model.bones)
    while stack:
        bone = stack.pop()
        bone.texture = fix(bone.texture)
        stack.extend(bone.children)


def _template(stem: str, cache_dir: Optional[str]) -> tuple:
    """(OptiFine's default model, exact) for a CEM name — or, not exact, for the entity a name
    derives from (`trader_llama_decor` -> `trader_llama`, `sheep_wool_undercoat` -> `sheep`,
    `cow_baby` -> `cow`): layers and babies reuse the part names of their mob. (None, False)
    when the dataset is not downloaded or has neither."""
    if not cache_dir:
        return None, False
    from . import cem_templates
    data = cem_templates.load_raw(cache_dir)
    if not data:
        return None, False
    tokens = stem.split("_")
    names = [stem] + ["_".join(tokens[:i]) for i in range(len(tokens) - 1, 0, -1)]
    alias = _ENTITY_ALIASES.get(stem)
    if alias is not None and "#" not in alias:
        names.append(alias)
    for name in names:
        model = cem_templates.template_model(data, name)
        if model is not None and model.bones:
            return model, name == stem
    return None, False


def is_vanilla_model_import(entity_id: str, layer_keys, template_ids) -> bool:
    """True for an `import:` entry of a pack's CEM model of a vanilla entity (a jar layer or a
    CEM Template Loader entity, alternative models `<name>K.jem` included). Such models are
    applied to the vanilla entity's own entry, so the separate entry is left out of the list."""
    prefix = f"{IMPORT_PREFIX}cem:minecraft:"
    if not entity_id.startswith(prefix):
        return False
    stem = posixpath.basename(entity_id[len(prefix):])
    if stem.endswith(".jem"):
        stem = stem[:-len(".jem")]
    for name in dict.fromkeys((stem, stem.rstrip("0123456789"))):
        if name and (name in template_ids or (layer_keys and layer_key_for(name, layer_keys))):
            return True
    return False


def jar_overrides(pack: ResourcePack, layer_key: str, layer_keys, base: ImportedModel,
                  cache_dir: Optional[str] = None, found: Optional[tuple] = None,
                  entity: Optional[str] = None) -> Optional[dict]:
    """PartOverrides of a pack model for a jar layer: `found` (ns, rel, stem) when given,
    else the top pack's default model of `entity`. None when there is none."""
    found = found or find_pack_model(pack, layer_key, layer_keys, entity)
    harness = False
    if found is None and layer_key.endswith("#saddle"):
        # 26.x draws a horse's saddle and bridle as a layer of their own; packs keep them in
        # the horse's model under OptiFine's names: that model gives the layer its harness
        main = layer_key.rsplit("#", 1)[0] + "#main"
        found = find_pack_model(pack, main, layer_keys, entity) if main in layer_keys else None
        harness = found is not None
    if found is None:
        return None
    ns, rel, stem = found
    model = _parse_asset(pack, ns, rel, "cem")
    if model is None or not model.bones:
        return None
    fix_moved_textures(pack, model)
    if harness:
        bones = [replace(b, name=_HARNESS[b.name]) for b in model.bones if b.name in _HARNESS]
        return part_overrides(replace(model, bones=bones), base) if bones else None
    template, exact = _template(stem, cache_dir)
    return part_overrides(model, base, template, check_names=exact)


def template_overrides(pack: ResourcePack, entity_id: str,
                       base: ImportedModel) -> Optional[dict]:
    """PartOverrides of the pack model for a CEM Template Loader entity (same part names)."""
    for ns, rel, stem in _pack_jems(pack):
        if ns == "minecraft" and stem == entity_id:
            model = _parse_asset(pack, ns, rel, "cem")
            if model is not None and model.bones:
                return part_overrides(model, base)
            return None
    return None
