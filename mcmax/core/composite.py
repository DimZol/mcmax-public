# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Composite constructor: configure each part of a multi-part / multi-state block
independently, then assemble the chosen combination.

The flat picker (blockstates.list_block_variations) only touches ONE part at a time. This
module models a block as a set of independent **axes**, each with its own options, so you can
e.g. set a deployer's facing, pick which hand pose to show and drop the pole — all at once.

Two axis sources (pure Minecraft asset facts, no curated DB):

  * property axes — from the blockstate. `variants` keys expose one axis per property
    (facing, half, shape, heat_level...) with its observed values; `multipart` `when`
    conditions expose one axis per referenced property (plus a "(none)" option, since a
    multipart part is conditional). Selected values fold into a props dict and the existing
    `bake_block_state` resolves the primary geometry — no new baking logic.
  * part axes — the parts the block's own renderer draws, when it can be run (be_render:
    Create and its add-ons): one On/Off axis per drawn part, placed where the renderer puts it
    in the chosen state (the arm's joints, a gearbox's shafts). Otherwise the block-entity
    sub-models of the block's folder (`discover_parts`), as they are: files are grouped into a
    logical part by name stem (hand_pointing/hand_punching -> "Hand"); each part can be set to
    one of its models or turned Off, baked with `bake_apply` + `add_part` (per-part weld
    preserved), inheriting the chosen state's rotation.

`describe_composite` enumerates the axes (drives the UI); `bake_composite_config` bakes a
selection {axis_id: option_id}. The default selection reproduces a sensible whole block.
Pure Python (no bpy) — tested standalone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .mc_model import BakedGeometry, ResourcePack
from .blockstates import (
    parse_block_id, _variant_props, _prop_matches, _resolve_blockstate, select_applies,
    pick_variant_key, renderer_recording,
    discover_parts, bake_apply, bake_block_state, _norm_model,
)
from .builtins import bake_builtin_block, has_builtin_block

# Sentinel option ids.
NONE_OPT = "__none__"   # a property axis whose condition is unmet (multipart)
OFF_OPT = "__off__"     # a part axis turned off (part omitted)
ON_OPT = "__on__"       # a part the block's renderer draws, kept

# Axis ids of the parts a block's renderer draws: `rpart:` + be_render.part_keys key.
RENDER_PART = "rpart:"
# Axis ids of a true/false number of the block entity that changes the models drawn (the
# arm's goggles): `rswitch:` + its field path (be_render.Switch).
RENDER_SWITCH = "rswitch:"


@dataclass
class AxisOption:
    """One choice on an axis."""
    id: str
    label: str
    detail: str = ""


@dataclass
class VariationAxis:
    """One independent configuration axis of a composite block."""
    id: str                 # stable key: "prop:<name>" | "part:<stem>" | "rpart:..." | ...
    kind: str               # "property" | "part" | "switch"
    label: str              # readable, e.g. "Facing", "Hand"
    options: list = field(default_factory=list)   # list[AxisOption]
    default: str = ""       # id of the default option
    prop: Optional[str] = None   # property axes: the blockstate property name


def _title(v: str) -> str:
    return v.replace("_", " ").title()


# Canonical ordering so the constructor rows read naturally instead of alphabetically.
_PROP_ORDER = ("facing", "axis", "orientation", "rotation", "half", "type", "shape",
               "part", "hinge", "open", "powered", "lit", "level", "age")
_VALUE_ORDER = {
    "facing": ("north", "east", "south", "west", "up", "down"),
    "half": ("bottom", "top"),
    "axis": ("x", "y", "z"),
    "type": ("bottom", "top", "double"),
}


def _prop_sort_key(name: str):
    return (_PROP_ORDER.index(name) if name in _PROP_ORDER else len(_PROP_ORDER), name)


def _sort_values(prop: str, vals) -> list:
    order = _VALUE_ORDER.get(prop)
    if order:
        return sorted(vals, key=lambda v: (order.index(v) if v in order else len(order), v))
    return sorted(vals)


# ---------------------------------------------------------------------------
# Property axes (from the blockstate)
# ---------------------------------------------------------------------------

def _collect_when_props(when, acc: dict) -> None:
    """Gather {property: {values}} referenced by a multipart `when` (incl OR/AND, `a|b`)."""
    if when is None:
        return
    if "OR" in when:
        for w in when["OR"]:
            _collect_when_props(w, acc)
        return
    if "AND" in when:
        for w in when["AND"]:
            _collect_when_props(w, acc)
        return
    for k, v in when.items():
        for val in str(v).split("|"):
            acc.setdefault(k, set()).add(val)


def _default_variant_key(variants: dict) -> Optional[str]:
    """The variant key `select_applies` picks for empty props (the block's natural default)."""
    return pick_variant_key(variants, {})


def _property_axes(bs: Optional[dict], base_props: dict) -> list[VariationAxis]:
    axes: list[VariationAxis] = []
    if not bs:
        return axes
    if "variants" in bs:
        variants = bs["variants"]
        pv: dict[str, set] = {}
        for key in variants:
            for k, v in _variant_props(key).items():
                pv.setdefault(k, set()).add(v)
        dprops = _variant_props(_default_variant_key(variants) or "")
        for name in sorted(pv, key=_prop_sort_key):
            vals = _sort_values(name, pv[name])
            if len(vals) < 2:
                continue   # a single fixed value is not a choice
            default = base_props.get(name) or dprops.get(name) or vals[0]
            axes.append(VariationAxis(
                f"prop:{name}", "property", _title(name),
                [AxisOption(v, _title(v)) for v in vals], default, prop=name))
    elif "multipart" in bs:
        pv = {}
        for part in bs["multipart"]:
            _collect_when_props(part.get("when"), pv)
        for name in sorted(pv, key=_prop_sort_key):
            vals = _sort_values(name, pv[name])
            # multipart parts are conditional -> "(none)" means the condition is unmet
            opts = [AxisOption(NONE_OPT, "(none)")] + [AxisOption(v, _title(v)) for v in vals]
            default = base_props.get(name, NONE_OPT)
            axes.append(VariationAxis(
                f"prop:{name}", "property", _title(name), opts, default, prop=name))
    return axes


# ---------------------------------------------------------------------------
# Part axes (from block-entity sub-models)
# ---------------------------------------------------------------------------

def _single_part_axis(base: str, mid: str) -> VariationAxis:
    return VariationAxis(f"part:{base}", "part", _title(base),
                         [AxisOption(mid, "On"), AxisOption(OFF_OPT, "Off")], mid)


def _part_axes(name: str, bs: Optional[dict], pack: ResourcePack,
               group: bool = True) -> list[VariationAxis]:
    primary = [a.get("model") for a in select_applies(bs or {}, {}) if a.get("model")]
    parts = discover_parts(name, primary, pack)
    items = [(_norm_model(m).rsplit("/", 1)[-1], m) for m in parts]

    if not group:
        # flat: every sub-model is its own On/Off part (safe, no name guessing)
        return [_single_part_axis(base, mid) for base, mid in sorted(items)]

    # Group files that share a stem AND each carry a real suffix after `stem_`
    # (hand_pointing/hand_punching -> "Hand"). Files with no suffix (pole) stay single,
    # so unrelated names like pole / pole_cap are NOT force-merged.
    stems: dict[str, list] = {}
    for base, mid in items:
        if "_" in base:
            stems.setdefault(base.rsplit("_", 1)[0], []).append((base, mid))
    group_stems = {s for s, m in stems.items() if len(m) >= 2}

    axes: list[VariationAxis] = []
    consumed: set[str] = set()
    for stem in sorted(group_stems):
        members = sorted(stems[stem])
        opts = [AxisOption(mid, _title(base[len(stem):].strip("_"))) for base, mid in members]
        consumed.update(base for base, _ in members)
        # a folder with both `stem.json` and `stem_x.json` -> the bare file joins as an option
        extra = next((mid for base, mid in items if base == stem), None)
        if extra is not None:
            opts.insert(0, AxisOption(extra, _title(stem)))
            consumed.add(stem)
        opts.append(AxisOption(OFF_OPT, "Off"))
        axes.append(VariationAxis(f"part:{stem}", "part", _title(stem), opts, opts[0].id))

    for base, mid in sorted(items):
        if base not in consumed:
            axes.append(_single_part_axis(base, mid))
    return axes


def _renderer_part_axes(rec) -> list[VariationAxis]:
    """One On/Off axis per part the block's renderer draws (be_render.part_keys)."""
    from .be_render import part_keys
    return [VariationAxis(RENDER_PART + key, "part", label,
                          [AxisOption(ON_OPT, "On", p.ref), AxisOption(OFF_OPT, "Off")], ON_OPT)
            for key, label, p in part_keys(rec)]


def _switch_axes(name: str, bs: Optional[dict], props: dict,
                  pack: ResourcePack) -> list[VariationAxis]:
    """One On/Off axis per switch of the block's renderer (be_render.switches)."""
    from .be_render import switches
    from .blockstates import _renderer_props
    return [VariationAxis(RENDER_SWITCH + sw.source, "switch", sw.label,
                          [AxisOption(ON_OPT, "On"), AxisOption(OFF_OPT, "Off")],
                          ON_OPT if sw.value else OFF_OPT)
            for sw in switches(name, _renderer_props(bs, props), pack)]


def _switch_overrides(selection: dict) -> dict:
    """The block-entity numbers a selection's switch axes set ({path: ("Z", 0|1)})."""
    return {k[len(RENDER_SWITCH):]: ("Z", 0 if v == OFF_OPT else 1)
            for k, v in selection.items() if k.startswith(RENDER_SWITCH)}


def _leftover_axes(name: str, bs: Optional[dict], pack: ResourcePack, group: bool,
                   rec) -> list[VariationAxis]:
    """The folder sub-model axes a renderer that stumbled did not draw (none when it ran
    through: then the folder's other models are not parts — a tank's windows)."""
    if rec.complete:
        return []
    drawn = {_norm_model(p.ref) for p in rec.parts if p.kind == "model"}
    return [ax for ax in _part_axes(name, bs, pack, group=group)
            if not any(_norm_model(o.id) in drawn for o in ax.options if o.id != OFF_OPT)]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def describe_composite(block_id: str, pack: ResourcePack,
                       group: bool = True) -> list[VariationAxis]:
    """Enumerate the configurable axes of a block (property axes + part axes). Empty when
    there is nothing to configure — then the constructor UI shows nothing. `group` folds
    block-entity sub-models sharing a name stem into one part; off = one axis per file."""
    name, props = parse_block_id(block_id)
    bs = _resolve_blockstate(name, pack)
    axes = _property_axes(bs, props)
    rec = renderer_recording(name, bs, props, pack)
    if rec is not None:
        return (axes + _switch_axes(name, bs, props, pack) + _renderer_part_axes(rec)
                + _leftover_axes(name, bs, pack, group, rec))
    return axes + _part_axes(name, bs, pack, group=group)


def _compose_id(name: str, props: dict) -> str:
    if not props:
        return name
    return f"{name}[{','.join(f'{k}={v}' for k, v in props.items())}]"


def _rotation_for(bs: Optional[dict], props: dict) -> dict:
    """The x/y block rotation of the variant selected by `props`, so parts baked on their own
    line up with the configured facing."""
    if not bs:
        return {}
    applies = select_applies(bs, props)
    return applies[0] if applies else {}


def _selected_props(block_id: str, selection: dict, axes: list) -> dict:
    _, base_props = parse_block_id(block_id)
    props = dict(base_props)
    for ax in axes:
        if ax.kind == "property":
            val = selection.get(ax.id, ax.default)
            if val and val != NONE_OPT:
                props[ax.prop] = val
    return props


def _has_exact_variant(bs: dict, props: dict) -> bool:
    """True if some `variants` key is fully satisfied by props (a real placed state) — i.e.
    select_applies won't silently fall back to an unrelated first variant."""
    for key in bs.get("variants", {}):
        vp = _variant_props(key)
        if all(_prop_matches(v, props.get(k)) for k, v in vp.items()):
            return True
    return False


def composite_warnings(block_id: str, selection: dict, pack: ResourcePack,
                       group: bool = True) -> list[str]:
    """Non-blocking warnings about a selection — currently: a property combination that maps
    to no exact blockstate variant (the bake falls back to another model)."""
    name, _ = parse_block_id(block_id)
    if has_builtin_block(name):
        return []
    axes = describe_composite(block_id, pack, group=group)
    props = _selected_props(block_id, selection, axes)
    bs = _resolve_blockstate(name, pack)
    if bs and "variants" in bs and props and not _has_exact_variant(bs, props):
        return ["No exact variant for this combination — a fallback model is used"]
    return []


def bake_composite_config(block_id: str, selection: dict, pack: ResourcePack,
                          scale: float = 1.0 / 16.0, group: bool = True) -> BakedGeometry:
    """Bake a configured composite. `selection` maps axis id -> chosen option id; any axis
    missing from the selection uses its default. Property axes drive the primary geometry
    (via bake_block_state / built-in); the block's renderer, run in that state, places the
    parts left on; without one, part axes add the chosen sub-models as they are."""
    name, base_props = parse_block_id(block_id)
    bs = _resolve_blockstate(name, pack)
    props = _selected_props(block_id, selection, _property_axes(bs, base_props))

    builtin = bake_builtin_block(name, props, pack, scale=scale)
    if builtin is not None:
        geo = builtin
    else:
        geo = bake_block_state(_compose_id(name, props), pack, scale=scale, use_defaults=False)

    rec = renderer_recording(name, bs, props, pack, _switch_overrides(selection))
    if rec is not None:
        geo = _renderer_assembly(geo, rec, selection, pack, scale)
        part_axes = _leftover_axes(name, bs, pack, group, rec)
    else:
        part_axes = _part_axes(name, bs, pack, group=group)
    _add_folder_parts(geo, part_axes, selection, _rotation_for(bs, props), pack, scale)
    return geo


def _renderer_assembly(geo: BakedGeometry, rec, selection: dict, pack: ResourcePack,
                       scale: float, bones: Optional[dict] = None) -> BakedGeometry:
    """The static model (unless the renderer draws the block itself, a turning shaft) with
    the parts the selection keeps, each placed by the renderer; with `bones` (part index ->
    bone, be_render.Rig) every face is tagged with its bone, the static model with the root."""
    from .be_render import ROOT_BONE, bake_part, part_keys
    if rec.covers_block:
        geo = BakedGeometry()
    if bones is not None:
        for f in geo.faces:
            f.bone = ROOT_BONE
    for i, (key, _label, p) in enumerate(part_keys(rec)):
        if selection.get(RENDER_PART + key, ON_OPT) == OFF_OPT:
            continue
        part = bake_part(p, pack, scale)
        if part is None:
            continue
        if bones is not None:
            for f in part.faces:
                f.bone = bones.get(i, ROOT_BONE)
        geo.add_part(part)
    return geo


def _add_folder_parts(geo: BakedGeometry, part_axes: list, selection: dict, rot: dict,
                      pack: ResourcePack, scale: float, bone: Optional[str] = None) -> None:
    """The folder sub-models the selection keeps, as they are (with the state's rotation)."""
    for ax in part_axes:
        if ax.kind == "part":
            val = selection.get(ax.id, ax.default)
            if val and val != OFF_OPT:
                part = bake_apply(
                    {"model": val, "x": rot.get("x", 0), "y": rot.get("y", 0)}, pack, scale)
                if bone is not None:
                    for f in part.faces:
                        f.bone = bone
                geo.add_part(part)


def bake_block_rigged(block_id: str, pack: ResourcePack, scale: float = 1.0 / 16.0,
                      selection: Optional[dict] = None, group: bool = True):
    """(geometry, [RiggedBone]) of a block whose renderer moves its parts — the joints be_render
    finds by drawing it with each number of its block entity nudged (the arm's base, arms and
    head; a press head; a turning shaft) — built as the constructor builds it (`selection`
    None: the block's defaults, as Add builds it). Each part is skinned to its joint, the rest
    to a root bone; every joint bone points along its axis. None when nothing moves."""
    from .be_render import ROOT_BONE, rig
    from .blockstates import _renderer_props
    from .entity_import import RiggedBone
    selection = selection or {}
    name, base_props = parse_block_id(block_id)
    bs = _resolve_blockstate(name, pack)
    if not bs or ":" not in name or name.startswith("minecraft:"):
        return None
    props = _selected_props(block_id, selection, _property_axes(bs, base_props))
    res = rig(name, _renderer_props(bs, props), pack, _switch_overrides(selection) or None)
    if res is None or not res[1].joints:
        return None
    rest, rg = res
    builtin = bake_builtin_block(name, props, pack, scale=scale)
    geo = builtin if builtin is not None else \
        bake_block_state(_compose_id(name, props), pack, scale=scale, use_defaults=False)
    geo = _renderer_assembly(geo, rest, selection, pack, scale, bones=rg.bones)
    if not rest.complete:
        _add_folder_parts(geo, _leftover_axes(name, bs, pack, group, rest), selection,
                          _rotation_for(bs, props), pack, scale, bone=ROOT_BONE)
    k = 16.0 * scale
    bones = [RiggedBone(ROOT_BONE, None, (0.5 * k, 0.0, 0.5 * k))]
    centers = _part_centers(rest, pack, scale)
    for j in rg.joints:
        head = tuple(c * k for c in j.pivot)
        c = centers.get(j.parts[0])
        if c is not None:
            if j.kind == "move":
                head = c
            else:   # the point of the axis nearest the middle of the joint's own part
                d = sum((c[i] - head[i]) * j.axis[i] for i in range(3))
                head = tuple(head[i] + d * j.axis[i] for i in range(3))
        info = {"mcmax_source": j.source, "mcmax_rate": round(j.rate, 4),
                "mcmax_rate_unit": ("degrees" if j.kind == "rotate" else "blocks")
                + (" per tick at speed 16" if j.source == "time" else " per unit")}
        bones.append(RiggedBone(j.name, j.parent or ROOT_BONE, head, axis=tuple(j.axis),
                                joint=j.kind, info=info))
    return geo, bones


def _part_centers(rec, pack: ResourcePack, scale: float) -> dict:
    """{part index: the middle of its placed geometry} (meters)."""
    from .be_render import bake_part
    out = {}
    for i, p in enumerate(rec.parts):
        part = bake_part(p, pack, scale)
        pts = [v for f in part.faces for v in f.verts] if part is not None else []
        if pts:
            out[i] = tuple((min(q[a] for q in pts) + max(q[a] for q in pts)) / 2.0
                           for a in range(3))
    return out
