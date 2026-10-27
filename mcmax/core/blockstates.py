# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Minecraft blockstates (`assets/<ns>/blockstates/<name>.json`).

A blockstate ties a *block state* (a set of properties such as `facing=east,half=bottom`)
to one or more models and their rotations. Two formats:

  * `variants`  - a map "state key" -> model(s). The key lists a subset of the
                  properties; the empty key "" is the default state. A value may be a
                  list (a weighted random choice) - the first one is taken.
  * `multipart` - a list of parts `{when: <condition>, apply: <model>}`; EVERY part whose
                  condition holds applies (a missing condition = always).

Each model reference: `{"model": "...", "x": 0|90|..., "y": ..., "uvlock": bool}`.
`x`/`y` turn the WHOLE model about the block centre in 90-degree steps (unlike the
rotation of a single element inside a model). uvlock keeps the texture aligned with the world.

Works on top of the mc_model core (pure Python, no bpy), tested standalone.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .mc_model import (
    BakedGeometry, ResourcePack, bake_block, face_texture_ref, log, resolve_model,
    resolve_texture_var, split_id,
    _rotation_matrix,
)
from .builtins import bake_builtin_block, has_builtin_block


def _norm_model(m: str) -> str:
    ns, p = split_id(m, "models")
    return f"{ns}:{p}"


def parse_block_id(block_id: str) -> tuple[str, dict[str, str]]:
    """`oak_stairs[facing=east,half=bottom]` -> ('oak_stairs', {'facing':'east',...}).

    Without brackets: `glass` -> ('glass', {}). The namespace is kept as is.
    """
    block_id = block_id.strip()
    props: dict[str, str] = {}
    if block_id.endswith("]") and "[" in block_id:
        name, rest = block_id[:-1].split("[", 1)
        for kv in rest.split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                props[k.strip()] = v.strip()
        name = name.strip()
    else:
        name = block_id
    return name, props


def _variant_props(key: str) -> dict[str, str]:
    """Variant key `facing=east,half=bottom` -> dict. The empty key -> {}."""
    d: dict[str, str] = {}
    for kv in key.split(","):
        kv = kv.strip()
        if "=" in kv:
            k, v = kv.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def _prop_matches(want: str, have: Optional[str]) -> bool:
    """One property of a `when` / variant. A value may be `a|b` (any of them), as in MC."""
    if have is None:
        return False
    return have in want.split("|")


def _when_matches(when, props: dict[str, str]) -> bool:
    """Multipart condition: a dict of properties (all must match), or {OR:[...]} / {AND:[...]}."""
    if when is None:
        return True
    if "OR" in when:
        return any(_when_matches(w, props) for w in when["OR"])
    if "AND" in when:
        return all(_when_matches(w, props) for w in when["AND"])
    return all(_prop_matches(str(v), props.get(k)) for k, v in when.items())


# Values a block takes in its default state for most properties (BlockState defaults: not
# powered/lit/open, straight stairs, bottom slab, lower door half, axis y, facing north...).
# They decide the variant of a property the id leaves out.
_DEFAULT_ORDER = ("false", "none", "0", "straight", "north_south", "bottom", "lower", "floor",
                  "north", "single", "foot", "y", "left", "wall", "normal", "tip", "up")
_DEFAULT_VALUES = frozenset(_DEFAULT_ORDER)
# Vanilla blocks whose default state breaks that rule (Block.registerDefaultState): a campfire
# is placed lit. Applied to the properties an id leaves out.
_GAME_DEFAULTS = {"campfire": {"lit": "true"}, "soul_campfire": {"lit": "true"}}


def with_game_defaults(name: str, props: dict) -> dict:
    """props plus the vanilla default-state exceptions (_GAME_DEFAULTS) of the block that the
    id does not name; other blocks and namespaces are left alone."""
    ns, _, leaf = name.rpartition(":")
    extra = _GAME_DEFAULTS.get(leaf) if ns in ("", "minecraft") else None
    return {**extra, **props} if extra else props


def ranked_variant_keys(variants: dict, props: dict[str, str]) -> list[str]:
    """The `variants` keys a (possibly partial) state matches, best first.

    A key matches when none of its properties contradicts `props`; a property the id leaves
    out matches any value, as an id names only the properties it cares about
    (`furnace[facing=east]` is any lit state of an east furnace). The key that names most of
    the given properties ranks first, then the one whose unnamed properties are default-like
    (`shape=straight` over `shape=inner_left`), then the earlier one."""
    scored = []
    for index, key in enumerate(variants):
        vp = _variant_props(key)
        if any(k in props and not _prop_matches(v, props[k]) for k, v in vp.items()):
            continue
        matched = sum(1 for k in vp if k in props)
        free = [v for k, v in vp.items() if k not in props]
        default_like = sum(1 for v in free if v.split("|")[0] in _DEFAULT_VALUES)
        scored.append(((matched, default_like - (len(free) - default_like), -index), key))
    scored.sort(key=lambda sk: sk[0], reverse=True)
    return [key for _score, key in scored]


def pick_variant_key(variants: dict, props: dict[str, str]) -> Optional[str]:
    """The `variants` key a (possibly partial) state selects (ranked_variant_keys), else the
    first key. None only for an empty `variants`."""
    ranked = ranked_variant_keys(variants, props)
    if ranked:
        return ranked[0]
    return next(iter(variants), None)  # fallback: the first variant


def select_applies(blockstate: dict, props: dict[str, str]) -> list[dict]:
    """The model references (apply objects) of a given state."""
    if "variants" in blockstate:
        variants = blockstate["variants"]
        best_key = pick_variant_key(variants, props)
        if best_key is None:
            return []
        val = variants[best_key]
        if isinstance(val, list):
            val = val[0] if val else {}  # a weighted list -> the first entry
        return [val] if val else []

    if "multipart" in blockstate:
        applies: list[dict] = []
        for part in blockstate["multipart"]:
            if _when_matches(part.get("when"), props):
                ap = part.get("apply")
                if isinstance(ap, list):
                    ap = ap[0] if ap else None
                if ap:
                    applies.append(ap)
        return applies

    return []


# Per face direction: the 3D axes along which its default UV (FaceBakery.defaultFaceUV, the
# element projected onto the face seen from outside) grows in u and in v (v downward).
_UV_AXES = {
    "down": ((1, 0, 0), (0, 0, -1)), "up": ((1, 0, 0), (0, 0, 1)),
    "north": ((-1, 0, 0), (0, -1, 0)), "south": ((1, 0, 0), (0, -1, 0)),
    "west": ((0, 0, 1), (0, -1, 0)), "east": ((0, 0, -1), (0, -1, 0)),
}
_DIR_OF_NORMAL = {(0, -1, 0): "down", (0, 1, 0): "up", (0, 0, -1): "north",
                  (0, 0, 1): "south", (-1, 0, 0): "west", (1, 0, 0): "east"}


def _uvlock_face(face, rot_vec, old_normal, new_normal) -> None:
    """uvlock: keep the texture of a rotated face aligned to the world, as the game does.

    Block rotation is about the block centre and every face projection maps that centre to the
    texture centre, so the UV change of a face is a quarter-turn of its UVs about (8, 8): the
    map from the face's projection before the rotation to its projection after it."""
    d0, d1 = _DIR_OF_NORMAL.get(tuple(old_normal)), _DIR_OF_NORMAL.get(tuple(new_normal))
    if d0 is None or d1 is None:
        return
    (u0, v0), (u1, v1) = _UV_AXES[d0], _UV_AXES[d1]
    ru, rv = rot_vec(u0), rot_vec(v0)

    def dot(a, b):
        return round(a[0] * b[0] + a[1] * b[1] + a[2] * b[2])

    m = ((dot(ru, u1), dot(rv, u1)), (dot(ru, v1), dot(rv, v1)))
    if m == ((1, 0), (0, 1)):
        return
    out = []
    for u, v in face.uvs:       # Blender UV (v up, 0..1) -> MC (v down), turn, and back
        du, dv = u - 0.5, (1.0 - v) - 0.5
        nu = 0.5 + m[0][0] * du + m[0][1] * dv
        nv = 0.5 + m[1][0] * du + m[1][1] * dv
        out.append((nu, 1.0 - nv))
    face.uvs = out


def _apply_block_rotation(geo: BakedGeometry, x: int, y: int, scale: float,
                          uvlock: bool = False) -> None:
    """Turn the whole geometry about the block centre by x (about X), then y (about Y),
    in 90-degree steps. Applied to the vertices and normals in place.

    Direction as in the game (BlockModelRotation: rotateYXZ(-y, -x)): y=90 turns a north
    face east, x=90 turns it down. uvlock keeps the textures world-aligned (_uvlock_face)."""
    if not x and not y:
        return
    c = 8.0 * scale  # block centre in meters (0.5 with 1 block = 1 m)
    fx = _rotation_matrix("x", -x) if x else None
    fy = _rotation_matrix("y", -y) if y else None

    def turn(p):
        if fx:
            p = fx(p)
        if fy:
            p = fy(p)
        return p

    def rot(p):
        px = turn((p[0] - c, p[1] - c, p[2] - c))
        return (px[0] + c, px[1] + c, px[2] + c)

    def rot_normal(nrm):
        p = turn(nrm)
        return (round(p[0]), round(p[1]), round(p[2]))

    for face in geo.faces:
        face.verts = [rot(v) for v in face.verts]
        old = face.normal
        face.normal = rot_normal(face.normal)
        if uvlock:
            _uvlock_face(face, turn, old, face.normal)


def _resolve_blockstate(name: str, pack: ResourcePack) -> Optional[dict]:
    """Load a blockstate by name; when missing and the name has a path (`block/oak_stairs`),
    try its last segment (`oak_stairs`) - blockstates are named after the bare block."""
    bs = pack.load_blockstate(name)
    if bs is None and "/" in name:
        bs = pack.load_blockstate(name.rsplit("/", 1)[-1])
    return bs


def _first_variant(val):
    """A variant value may be a list (weights) - the first apply is taken."""
    if isinstance(val, list):
        return val[0] if val else None
    return val


def bake_apply(ap: dict, pack: ResourcePack, scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Bake one model reference (apply) with its variant rotation (x/y)."""
    model = ap.get("model") if ap else None
    if not model:
        return BakedGeometry()
    part = bake_block(model, pack, scale=scale)
    _apply_block_rotation(part, int(ap.get("x", 0)), int(ap.get("y", 0)), scale,
                          uvlock=bool(ap.get("uvlock", False)))
    return part


def default_props(blockstate: Optional[dict]) -> dict[str, str]:
    """A representative state for a block added without explicit properties.

    `variants` blockstates already fall back to their first variant. A `multipart` blockstate
    has no default: with no properties only unconditional parts apply, so walls (post needs
    up=true), benches/tables (facing + connection), barnacles/clover/leaf litter come out empty.
    Take the condition of the first conditional part as the state (first alternative of an
    OR / `a|b` value), which is the part mod authors list first — the basic single form."""
    if not blockstate or "multipart" not in blockstate:
        return {}
    props: dict[str, str] = {}
    for part in blockstate["multipart"]:
        cond = _flatten_when(part.get("when"))
        if not cond:
            continue
        if not props:
            props = cond
            continue
        # Later parts join only through optional non-directional `...=true` flags, so a table
        # gets its legs (leg_1..4=true) while a wall stays a post and a vine keeps one side.
        new = {k: v for k, v in cond.items() if k not in props}
        if any(props[k] != v for k, v in cond.items() if k in props):
            continue
        if new and all(v == "true" and k not in _DIRECTIONS for k, v in new.items()):
            props.update(new)
    return props


_DIRECTIONS = {"north", "south", "east", "west", "up", "down"}


def _flatten_when(when) -> dict[str, str]:
    """A multipart `when` reduced to one concrete property dict (first OR alternative, merged
    AND terms, first value of `a|b`)."""
    while isinstance(when, dict) and ("OR" in when or "AND" in when):
        group = when.get("OR") or when.get("AND") or []
        if "AND" in when:
            merged: dict = {}
            for w in group:
                if isinstance(w, dict) and "OR" not in w and "AND" not in w:
                    merged.update(w)
            when = merged
        else:
            when = group[0] if group else None
    if not isinstance(when, dict):
        return {}
    return {k: str(v).split("|")[0] for k, v in when.items()}


def effective_props(blockstate: Optional[dict], props: dict) -> dict:
    """The props a block is baked with: the given ones, or — when none are given and the empty
    state would draw nothing (a wall's post needs up=true) — default_props. A fence keeps its
    unconditional post alone. A multipart block given no props also gets the properties its
    parts test filled in (_fill_multipart_defaults)."""
    if props or not blockstate:
        return props
    base = props if select_applies(blockstate, {}) else default_props(blockstate)
    if "multipart" in blockstate:
        return _fill_multipart_defaults(blockstate, base)
    return base


def _when_values(when, acc: dict, single: dict) -> None:
    """Collect every property value a `when` tests (acc) and those tested alone (single)."""
    if not isinstance(when, dict):
        return
    for key in ("OR", "AND"):
        if key in when:
            for w in when[key] or []:
                _when_values(w, acc, {})
            return
    for k, v in when.items():
        vals = str(v).split("|")
        for val in vals:
            acc.setdefault(k, [])
            if val not in acc[k]:
                acc[k].append(val)
        if len(when) == 1:
            single.setdefault(k, set()).update(vals)


def _fill_multipart_defaults(blockstate: dict, props: dict) -> dict:
    """Give the properties a multipart block's parts test, and `props` leaves out, the value
    the block shows by default.

    A block with an always-drawn part (a pane or bars post, a fence post) is a connecting
    block: its connections default to off (`false`, `none`), so a lone pane gets its post and
    the four edge caps the `north=false` parts add — not a bare post. A block drawn only by its
    conditional parts (mushroom blocks and stems, the chorus plant) whose faces have a `true`
    and a `false` form shows its outer `true` faces all round, not just the first one."""
    values: dict = {}
    single: dict = {}
    for part in blockstate.get("multipart") or []:
        _when_values(part.get("when"), values, single)
    connecting = any(part.get("when") is None for part in blockstate.get("multipart") or [])
    out = dict(props)
    for prop, vals in values.items():
        if prop in out:
            continue
        if connecting:
            ranked = [v for v in _DEFAULT_ORDER if v in vals]
            if ranked:
                out[prop] = ranked[0]
        elif {"true", "false"} <= single.get(prop, set()):
            out[prop] = "true"
    return out


def bake_block_state(block_id: str, pack: ResourcePack,
                     scale: float = 1.0 / 16.0, use_defaults: bool = True) -> BakedGeometry:
    """Bake a block by its state id (`glass`, `oak_stairs[facing=east]`).

    If no blockstate exists, `block_id` is treated as a direct model path (`block/glass`) —
    backward compatible with the early behaviour. With use_defaults, a block given without
    properties that would bake empty gets a representative state (effective_props) and a
    `variants` block without a default key skips leading variants with no geometry. The
    composite constructor passes use_defaults=False: there "no props" is a deliberate choice.
    """
    name, props = parse_block_id(block_id)
    blockstate = _resolve_blockstate(name, pack)
    if blockstate is None:
        return bake_block(block_id, pack, scale=scale)
    if use_defaults:
        props = with_game_defaults(name, props)
    if not props and use_defaults:
        props = effective_props(blockstate, props)
        if "variants" in blockstate and "" not in blockstate["variants"]:
            # No default variant: the first key may be an empty helper state (the invisible
            # top/bottom cells of multi-block furniture) — take the first one with geometry.
            for key in ranked_variant_keys(blockstate["variants"], {})[:12]:
                ap = _first_variant(blockstate["variants"][key])
                try:
                    part = bake_apply(ap, pack, scale)
                except FileNotFoundError:
                    continue
                if part.faces:
                    geo = BakedGeometry()
                    geo.add_part(part)
                    return geo

    geo = BakedGeometry()
    applies = select_applies(blockstate, props)
    missing = None
    for ap in applies:
        # every apply model (variant/multipart) is a part of its own: welded inside,
        # never with its neighbours (fence posts and bars do not stick together)
        try:
            geo.add_part(bake_apply(ap, pack, scale))
        except FileNotFoundError as e:
            # a multipart part whose model the jar does not ship (a stale blockstate) is left
            # out; the other parts still draw
            if "multipart" not in blockstate:
                raise
            log.warning("McMax: part %s of %s skipped: %s", ap.get("model"), name, e)
            missing = e
    if missing is not None and not geo.faces:
        if use_defaults and "multipart" in blockstate:
            # the default parts all name missing models: the first part that has one stands
            # for the block
            for part in blockstate["multipart"]:
                apply = part.get("apply") if isinstance(part, dict) else None
                for ap in (apply if isinstance(apply, list) else [apply]):
                    if not isinstance(ap, dict) or not ap.get("model"):
                        continue
                    try:
                        geo.add_part(bake_apply(ap, pack, scale))
                    except FileNotFoundError:
                        continue
                    if geo.faces:
                        return geo
        raise missing
    return geo


# ---------------------------------------------------------------------------
# Double blocks: both cells assembled into one object
# ---------------------------------------------------------------------------

# Offset of the head/upper cell from the foot/lower one by facing (MC cells).
_FACING_OFFSET = {
    "north": (0, 0, -1), "south": (0, 0, 1), "west": (-1, 0, 0), "east": (1, 0, 0),
}


def _translate(geo: BakedGeometry, offset) -> None:
    """Move every vertex of the geometry by offset (meters), in place."""
    ox, oy, oz = offset
    if not (ox or oy or oz):
        return
    for f in geo.faces:
        f.verts = [(x + ox, y + oy, z + oz) for (x, y, z) in f.verts]


def _double_kind(variants: dict) -> Optional[str]:
    """The kind of double block, from the variants' properties:
    'half'  - stacked vertically (doors, tall plants/grass, large fern: upper/lower);
    'part'  - along facing (bed: head/foot);
    None    - not a double block. Note: half=top/bottom (slabs/stairs) is NOT a double block."""
    seen: dict[str, set] = {}
    for k in variants:
        for kk, vv in _variant_props(k).items():
            seen.setdefault(kk, set()).add(vv)
    if {"lower", "upper"} <= seen.get("half", set()):
        return "half"
    if {"foot", "head"} <= seen.get("part", set()):
        return "part"
    return None


def bake_composite(name: str, pack: ResourcePack, scale: float = 1.0 / 16.0,
                   props: Optional[dict] = None) -> Optional[BakedGeometry]:
    """Assemble a double block (both cells) into one geometry by its plain name (`bed`,
    `sunflower`, `oak_door`, `tall_grass`), with the other properties the id names
    (`red_bed[facing=south]`). None when the block is not a double block or the id names a
    single cell (`part=head`, `half=upper`)."""
    props = props or {}
    bs = _resolve_blockstate(name, pack)
    if not bs or "variants" not in bs:
        return None
    variants = bs["variants"]
    kind = _double_kind(variants)
    if kind is None:
        return None

    low_val, up_val = ("lower", "upper") if kind == "half" else ("foot", "head")
    prop = kind  # the property is named like the kind ("half" | "part")
    if prop in props:
        return None

    def others(d):
        return {k: v for k, v in d.items() if k != prop}

    # the default-like lower/foot state (facing north, closed door...), see ranked_variant_keys
    low_key = next(iter(ranked_variant_keys(variants, {**props, prop: low_val})), None)
    if low_key is None or _variant_props(low_key).get(prop) != low_val:
        return None
    ref = _variant_props(low_key)
    # The upper/head half is taken with the same other properties (facing/hinge/...),
    # so the halves line up; otherwise the first matching one.
    up_key = next((k for k in variants
                   if _variant_props(k).get(prop) == up_val
                   and others(_variant_props(k)) == others(ref)), None)
    if up_key is None:
        up_key = next((k for k in variants if _variant_props(k).get(prop) == up_val), None)

    geo = bake_apply(_first_variant(variants[low_key]), pack, scale)
    if up_key is not None:
        up_geo = bake_apply(_first_variant(variants[up_key]), pack, scale)
        block = 16.0 * scale
        if kind == "half":
            _translate(up_geo, (0.0, block, 0.0))          # the upper cell sits above
        else:
            dx, dy, dz = _FACING_OFFSET.get(ref.get("facing", "north"), (0, 0, -1))
            _translate(up_geo, (dx * block, dy * block, dz * block))  # the head, along facing
        geo.add_part(up_geo)   # the second cell is a part of its own (border not welded)
    return geo


def _is_template(model_id: str, pack: ResourcePack) -> bool:
    """True for a model that can't stand on its own: it fails to resolve, or a face texture
    points at a variable nobody fills (`#casing` in a parent template)."""
    try:
        resolved = resolve_model(model_id, pack)
    except Exception:  # noqa: BLE001 — unresolvable = not a usable part
        return True
    for el in resolved.elements:
        for face in (el.get("faces") or {}).values():
            ref = face_texture_ref(face.get("texture"), resolved.textures)
            if isinstance(ref, str) and ref.startswith("#") and \
                    resolve_texture_var(ref, resolved.textures) is None:
                return True
    return False


def discover_parts(name: str, primary_models: list, pack: ResourcePack) -> list[str]:
    """Find block-entity sub-models (Create-style blocks) as DIRECT children of the block's
    own model folder.

    Candidate folders: `block/<block_name>/`, and the primary model's folder when that folder
    is named after the block (`create:block/deployer/...`). A shared folder that merely groups
    models (`mcwfurnitures:block/drawer/` with every wood's drawers, `create:block/
    encased_shaft/` with every casing) is not the block's own and is ignored. Models from the
    primary models' parent chains and templates with unfilled texture variables are skipped.
    Plain blocks (model directly in `block/*.json`) have no such folder and yield no parts.
    """
    ns, bare = split_id(name, "blockstates")
    leaf = bare.rsplit("/", 1)[-1]
    folders = {f"{ns}:block/{bare}"}
    for m in primary_models:
        mns, mp = split_id(m, "models")
        if "/" in mp:
            d = mp.rsplit("/", 1)[0]
            if "/" in d and d.rsplit("/", 1)[-1] == leaf:
                folders.add(f"{mns}:{d}")
    used = {_norm_model(m) for m in primary_models}
    templates = set()
    for m in primary_models:
        try:
            templates.update(_norm_model(p) for p in resolve_model(m, pack).parents if p)
        except Exception:  # noqa: BLE001
            pass
    out = []
    for folder in sorted(folders):
        for mid in pack.list_models(folder):
            nm = _norm_model(mid)
            if nm.rsplit("/", 1)[-1] == "item":
                continue  # the item model (`.../item`) duplicates the block — not a part
            if nm in used or nm in templates or _is_template(mid, pack):
                continue
            used.add(nm)
            out.append(mid)
    return out


# ---------------------------------------------------------------------------
# Block variations: a dropdown that picks one variation (like CIT)
# ---------------------------------------------------------------------------

@dataclass
class BlockVariation:
    """One selectable variation of a block for the dropdown."""
    key: str                     # unique enum identifier
    label: str                   # short readable name
    detail: str                  # enum tooltip
    variant: Optional[str] = None   # blockstate variant key to bake alone
    part: Optional[str] = None      # id of one block-entity sub-model to bake alone
    placed: Optional[str] = None    # key of one part the renderer draws (be_render.part_keys)


def _primary_models(bs: dict, props: dict) -> list[str]:
    return [a.get("model") for a in select_applies(bs, props) if a.get("model")]


def _default_rotation(bs: Optional[dict]) -> dict:
    """The x/y block rotation of the block's default (empty-props) variant, so a single part
    baked on its own lines up with how the whole block sits (facing)."""
    if not bs:
        return {}
    applies = select_applies(bs, {})
    return applies[0] if applies else {}


def _pretty_variant(key: str) -> str:
    """Compact, readable label for a blockstate variant key. Shows just the values
    (`facing=east,half=bottom` -> `East, Bottom`), Title-cased; empty key -> `Default`."""
    if not key:
        return "Default"
    labels = []
    for kv in key.split(","):
        kv = kv.strip()
        val = kv.split("=", 1)[1] if "=" in kv else kv
        labels.append(val.replace("_", " ").title())
    return ", ".join(labels)


def list_block_variations(block_id: str, pack: ResourcePack) -> list[BlockVariation]:
    """List a block's selectable variations: each blockstate variant (facing/heat_level on
    create:deployer, blaze_burner, ...) and each block-entity sub-model on its own.

    Empty when the block has no multiple variants and no separate parts — then the UI shows
    no dropdown (like CIT). Key format: `variant:<key>` / `part:<model>` / `rpart:<key>` (a
    part the block's renderer draws, placed where it draws it — be_render.part_keys).
    """
    name, _ = parse_block_id(block_id)
    if has_builtin_block(name):
        return []   # built-in geometry (banner) owns the shape — its blockstate is empty
    bs = _resolve_blockstate(name, pack)
    out: list[BlockVariation] = []
    if bs and "variants" in bs:
        keys = [k for k in bs["variants"] if k != ""]
        if len(bs["variants"]) > 1 or keys:
            for key in bs["variants"]:
                out.append(BlockVariation(
                    key=f"variant:{key}", label=_pretty_variant(key),
                    detail=key or "default state", variant=key))

    if bs is not None:
        primary = _primary_models(bs, {})
        rec = renderer_recording(name, bs, {}, pack)
        drawn = set()
        if rec is not None:
            # the parts the block's renderer draws, each where it draws it
            from .be_render import part_keys
            for key, label, p in part_keys(rec):
                out.append(BlockVariation(
                    key=f"rpart:{key}", label=f"Part: {label}",
                    detail=f"Only this part, where the block's renderer puts it ({p.ref})",
                    placed=key))
                drawn.add(_norm_model(p.ref))
        if rec is None or not rec.complete:
            for mid in discover_parts(name, primary, pack):
                if _norm_model(mid) in drawn:
                    continue
                base = _norm_model(mid).rsplit("/", 1)[-1]
                out.append(BlockVariation(
                    key=f"part:{mid}", label=f"Part: {base.replace('_', ' ').title()}",
                    detail=f"Only this block-entity sub-model ({mid})", part=mid))

    return out


def bake_variation(block_id: str, variation: BlockVariation, pack: ResourcePack,
                   scale: float = 1.0 / 16.0) -> BakedGeometry:
    """Bake ONE chosen variation: either a specific blockstate variant, or a single
    block-entity sub-model — instead of assembling the whole block with all its parts.

    A lone part inherits the block's default rotation (facing) so it aligns as it would in
    the full assembly.
    """
    name, _ = parse_block_id(block_id)
    bs = _resolve_blockstate(name, pack)
    geo = BakedGeometry()
    if variation.placed:
        rec = renderer_recording(name, bs, {}, pack)
        if rec is not None:
            from .be_render import bake_part, part_keys
            p = next((p for key, _l, p in part_keys(rec) if key == variation.placed), None)
            part = bake_part(p, pack, scale) if p is not None else None
            if part is not None:
                geo.add_part(part)
        return geo
    if variation.part:
        rot = _default_rotation(bs)
        geo.add_part(bake_apply(
            {"model": variation.part, "x": rot.get("x", 0), "y": rot.get("y", 0)},
            pack, scale))
        return geo
    if bs and "variants" in bs and variation.variant is not None:
        ap = _first_variant(bs["variants"].get(variation.variant))
        if ap:
            geo.add_part(bake_apply(ap, pack, scale))
    return geo


def _is_placeholder_cube(geo: BakedGeometry, scale: float) -> bool:
    """A lone full-block cube (<= 6 faces spanning exactly one block): the particle/stand-in
    model that Java-rendered blocks (GeckoLib block-entities, mod chests) keep in their JSON."""
    if not geo.faces or len(geo.faces) > 6:
        return False
    block = 16.0 * scale
    for axis in range(3):
        vals = [v[axis] for f in geo.faces for v in f.verts]
        if abs(min(vals)) > 1e-4 or abs(max(vals) - block) > 1e-4:
            return False
    return True


def _particle_texture(name: str, props: dict, pack: ResourcePack) -> Optional[str]:
    """The particle texture of the block's model in this state (all a Java-drawn block's model
    usually has), or None."""
    bs = _resolve_blockstate(name, pack)
    if not bs:
        return None
    for apply in select_applies(bs, effective_props(bs, props)):
        mid = apply.get("model")
        if not mid:
            continue
        try:
            tex = resolve_model(mid, pack).textures.get("particle")
        except (FileNotFoundError, RecursionError):
            continue
        if isinstance(tex, str) and not tex.startswith("#"):
            return tex
    return None


def _bake_drawn_in_code(name: str, props: dict, pack: ResourcePack,
                        scale: float) -> Optional[BakedGeometry]:
    """Geometry of a block whose model draws nothing at all (not a placeholder cube, which
    stays as it is): a mod fluid, a mod model drawn by its Java renderer, or what its particle
    texture names (java_assets.bake_by_particle), a GeckoLib model of a similar name. None
    when none applies."""
    from .builtins import bake_mod_fluid
    from .entity_import import bake_geo_asset
    from .java_assets import bake_by_particle, bake_java_asset
    particle = _particle_texture(name, props, pack)
    tries = (lambda: bake_mod_fluid(name, props, particle, pack, scale=scale),
             lambda: bake_java_asset(name, pack, props, scale=scale),
             lambda: bake_geo_asset(pack, name, scale=scale, similar=True),
             lambda: bake_by_particle(name, particle, pack, scale=scale))
    for attempt in tries:
        geo = attempt()
        if geo is not None and geo.faces:
            return geo
    return None


def _renderer_props(bs: dict, props: dict) -> dict:
    """Every property of the state a block is baked in: those of the chosen `variants` key
    (`facing=east` for a block given without properties) under the given ones."""
    eff = effective_props(bs, props)
    if "variants" in bs:
        key = pick_variant_key(bs["variants"], eff) or ""
        out = dict(kv.strip().split("=", 1) for kv in key.split(",") if "=" in kv)
        out.update(eff)
        return out
    return dict(eff)


def renderer_recording(name: str, bs: Optional[dict], props: dict, pack: ResourcePack,
                       overrides: Optional[dict] = None):
    """What the block's renderer draws in the state `props` select (be_render.Recording), when
    its parts can stand for the block's: it drew some, or it ran through drawing no model. None
    without a renderer that could be run, or for one that failed before drawing anything.
    `overrides` sets numbers of the block entity first (a constructor's switch)."""
    if not bs or ":" not in name or name.startswith("minecraft:"):
        return None
    from .be_render import record
    rec = record(name, _renderer_props(bs, props), pack, overrides)
    if rec is None or (not rec.parts and not rec.complete):
        return None
    return rec


def _renderer_parts(name: str, props: dict, pack: ResourcePack, scale: float,
                    geo: Optional[BakedGeometry]) -> Optional[BakedGeometry]:
    """The block with the parts its block-entity renderer draws, placed where the game puts
    them (be_render), or None when the block has no renderer that could be run.

    The static model stays unless the renderer draws the block itself (a shaft turning). A
    renderer that stumbled keeps the sub-models of the block's folder it did not get to, as
    they were added before; one that ran through draws every part there is, so the other
    models of the folder (the windows of a tank, alternative states) are not parts."""
    bs = _resolve_blockstate(name, pack)
    if bs is None:
        return None
    from .be_render import assemble
    placed = assemble(name, _renderer_props(bs, props), pack, scale)
    if placed is None:
        return None
    parts, rec = placed
    if not rec.parts and (geo is None or not geo.faces or _is_placeholder_cube(geo, scale)):
        return None          # nothing drawn from models: a Java-drawn block, the old ways apply
    out = BakedGeometry()
    if geo is not None and geo.faces and not rec.covers_block:
        out.add_part(geo)
    out.add_part(parts)
    if not rec.complete:
        applies = select_applies(bs, effective_props(bs, props))
        primary = [a.get("model") for a in applies if a.get("model")]
        rot = applies[0] if applies else {}
        drawn = {_norm_model(p.ref) for p in rec.parts if p.kind == "model"}
        for mid in discover_parts(name, primary, pack):
            if _norm_model(mid) in drawn:
                continue
            try:
                out.add_part(bake_apply(
                    {"model": mid, "x": rot.get("x", 0), "y": rot.get("y", 0)}, pack, scale))
            except Exception as e:  # noqa: BLE001
                log.warning("McMax: part %s of %s skipped: %s", mid, name, e)
    return out if out.faces else None


def bake_block_full(block_id: str, pack: ResourcePack, scale: float = 1.0 / 16.0,
                    include_parts: bool = True,
                    variation: Optional[BlockVariation] = None) -> BakedGeometry:
    """Entry point for the operators.

    * a chosen variation -> only that one is baked (one variant / one part);
    * a block with built-in geometry (banners) -> built whole;
    * a double block without an explicit state -> both cells assembled;
    * otherwise the state/model, plus with include_parts the block-entity parts: placed by
      the mod's own renderer where it can be run (be_render: Create and its add-ons), else
      the sub-models of the block's folder as they are (the deployer's pole/hand).
    """
    name, props = parse_block_id(block_id)
    if variation is not None:
        return bake_variation(block_id, variation, pack, scale=scale)

    builtin = bake_builtin_block(name, props, pack, scale=scale)
    if builtin is not None:
        return builtin

    # a double block named without its half/part: assemble it as a whole
    composite = bake_composite(name, pack, scale=scale, props=props)
    if composite is not None and composite.faces:
        return composite   # doors/plants have no block-entity parts

    try:
        geo = bake_block_state(block_id, pack, scale=scale)
    except FileNotFoundError:
        geo = None
    if include_parts and ":" in name and not name.startswith("minecraft:"):
        assembled = _renderer_parts(name, props, pack, scale, geo)
        if assembled is not None:
            return assembled
    if geo is None or not geo.faces or _is_placeholder_cube(geo, scale):
        # A vanilla block drawn by its block-entity renderer (shulker box, head, conduit...):
        # the entity geometry the Entity tab uses.
        from .entity import bake_block_entity
        entity_geo = bake_block_entity(name, props, pack, scale=scale)
        if entity_geo is not None and entity_geo.faces:
            return entity_geo
        # Block drawn by a GeckoLib block-entity renderer: its model JSON is empty or missing,
        # the shape lives in a `.geo.json` named after the block.
        from .entity_import import bake_geo_asset
        geo_model = bake_geo_asset(pack, name, scale=scale)
        if geo_model.faces:
            return geo_model
        # Signs/chests of mods: vanilla Java renderer shape + the mod's texture.
        from .builtins import bake_java_block_entity
        java = bake_java_block_entity(name, props, pack, scale=scale)
        if java is not None and java.faces:
            return java
        if geo is None or not geo.faces:
            extra = _bake_drawn_in_code(name, props, pack, scale)
            if extra is not None:
                return extra
        if geo is None:
            raise FileNotFoundError(f"Model not found for block: {block_id}")

    if include_parts:
        bs = _resolve_blockstate(name, pack)
        if bs is not None:
            applies = select_applies(bs, effective_props(bs, props))
            primary = [a.get("model") for a in applies if a.get("model")]
            rot = applies[0] if applies else {}
            for mid in discover_parts(name, primary, pack):
                try:   # each block-entity sub-model is its own part; a broken one is skipped
                    geo.add_part(bake_apply(
                        {"model": mid, "x": rot.get("x", 0), "y": rot.get("y", 0)},
                        pack, scale))
                except Exception as e:  # noqa: BLE001
                    log.warning("McMax: part %s of %s skipped: %s", mid, name, e)
    return geo
