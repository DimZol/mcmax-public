# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Variation constructor for the mobs a mod adds — the mod counterpart of the vanilla one.

A mod states its variations in Java, not in data, so there are no rules to read and nothing to
pick "the way the game would". What a mod jar *does* leave behind is a set of choices, and
`mod_mobs` has already scored them per mob; this module turns them into independent axes and
bakes the chosen combination:

  * `model` — every model that plausibly belongs to the mob, best first, including a model of
    the client jar when the mob's renderer says it wears one. Where a model comes as a library
    of poses (Ice and Fire ships one Tabula file per pose of a dragon), the poses collapse into
    one entry with a `pose` axis of its own.
  * `pose` — the poses of the chosen model: the files of a Tabula library, or, for a GeckoLib
    model, its rest pose plus one frame of every animation the mod ships for it (`geo_anim`).
  * `skin` — the textures named after the mob: its colours, its states, its variants.
  * `layer:<name>` — a layer the mod's model class builds beside the main one (Regions
    Unexplored's ashen eyes, Iron's Spells' dead king crown): off, or drawn with one of the
    textures that belong to it. A mob that wears a *vanilla* body (Quark's forgotten is a
    skeleton) gets the models the mod does ship for it here, as its accessories.
  * `overlay:<word>` — a texture drawn over the skin on the same geometry (`_eyes`, `_glow`,
    `_glowing`, `_emissive`), off or on, and emissive when its name or the mod's own layer
    class says it glows.
  * `tex:<texture>` — random alternatives a resource pack adds to a texture of the mob
    (OptiFine / ETF rules under the mod's namespace), with Auto picking by seed, biome,
    height and name exactly as for a vanilla mob.

Pure Python (no bpy): `configure` returns the axes for the current selection and the baked rig
for it, in the shape the N-panel's mob constructor already consumes.
"""

from __future__ import annotations

import logging
import posixpath
from dataclasses import dataclass, field
from typing import Optional

from . import mod_mobs, mod_models
from .composite import AxisOption, VariationAxis
from .mc_model import ResourcePack, lift_faces

log = logging.getLogger("mcmax")

OFF = "__off__"

# Layers and overlays the game always draws; anything else starts off (a saddle, an armor, a
# state texture is situational).
_ON_BY_DEFAULT = frozenset({"eyes", "glow", "glowing", "emissive", "outer", "inner", "wool",
                            "crown", "pattern", "coat"})
# Words that make a layer or an overlay glow in the dark. `eyes` is one of them: vanilla draws
# an eyes layer with an emissive render type and mods keep the convention (the glowing eyes of
# a mob in the dark), which is also what their layer classes are named for.
_GLOW_WORDS = frozenset({"glow", "glowing", "glowmask", "emissive", "emission", "emit",
                         "eye", "eyes", "lumin", "luminous", "shine", "lit"})
# How far (meters, a sixteenth of a pixel) a layer's faces move out along their normals. A
# layer usually reuses the body's own boxes, and coincident faces fight for depth in Blender.
# (The vanilla mob code lifts its layers the same way; kept separate on purpose.)
LAYER_LIFT = 1.0 / 256.0


@dataclass
class ModMobConfig:
    """The axes for a selection and the rig baked for it (same shape as the vanilla one)."""
    axes: list = field(default_factory=list)          # list[VariationAxis]
    geo: object = None                                # BakedGeometry
    bones: list = field(default_factory=list)         # list[RiggedBone]
    resolved: dict = field(default_factory=dict)      # axis id -> option id actually used
    context: set = field(default_factory=set)         # no world context: a mod has no rules
    biomes: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# model groups and poses
# ---------------------------------------------------------------------------

def _model_groups(mob: mod_mobs.ModMob, layers: dict) -> list:
    """[(group id, label, [(pose id, pose label, model ref, animation pose or None)])] for the
    mob's models, best first. A pose library (one Tabula file per pose) becomes one group."""
    groups: dict = {}
    for cand in mob.models:
        layer = layers.get(cand.ref) or {}
        group = layer.get("mob") or cand.ref
        pose = layer.get("pose") or ""
        entry = groups.setdefault(group, {"label": cand.label, "poses": []})
        if pose:
            entry["label"] = (layer.get("mob") or "").replace("_", " ").title() or cand.label
        entry["poses"].append((pose or "default", _pose_label(pose), cand.ref, None))
    return [(gid, data["label"], data["poses"]) for gid, data in groups.items()]


def _with_animation_poses(pack: ResourcePack, poses: list) -> list:
    """A GeckoLib model has one geometry and its poses come from the mod's animation files
    instead of from separate files, so they are added to the model's own rest pose."""
    if len(poses) != 1 or not poses[0][2].startswith(mod_mobs.GEO_PREFIX):
        return poses
    ref = poses[0][2]
    rest = (poses[0][0], _pose_label(""), ref, None)
    return [rest] + [(p.id, p.label, ref, p.id) for p in mod_mobs.model_poses(pack, ref)]


def _pose_label(pose: str) -> str:
    return pose.replace("_", " ").title() if pose else "Default"


# A candidate this far below the best one is another mob's texture that happens to share a
# word, not a skin of this one.
_WEAK_RATIO = 0.45


def _options(pairs: list) -> list:
    """AxisOptions for (id, label) pairs, numbering labels that repeat — a mod may ship two
    models of the same name in different folders."""
    seen: dict = {}
    out = []
    for oid, label in pairs:
        n = seen.get(label, 0)
        seen[label] = n + 1
        out.append(AxisOption(oid, label if not n else f"{label} {n + 1}"))
    return out


def _strong(candidates: list) -> list:
    """The candidates close enough to the best one to be the same mob's."""
    if not candidates:
        return []
    cutoff = candidates[0].score * _WEAK_RATIO
    return [c for c in candidates if c.score >= cutoff and c.score > 0]


# ---------------------------------------------------------------------------
# layers and overlays
# ---------------------------------------------------------------------------

def _layer_word(layer_key: str) -> str:
    return layer_key.split("#", 1)[1] if "#" in layer_key else layer_key


def _layer_textures(word: str, skins: list, skin: Optional[str], pack=None,
                    size=None) -> list:
    """The mob's textures that belong to a layer called `word` (`ashen_eyes` for the eyes
    layer), best first; the skin itself when the layer has no texture of its own (a layer that
    only re-draws the body, such as a glowing outer shell).

    A layer that declares the texture size it was drawn for puts the textures of that size
    first — which is how a mob's accessory is told from its icon of the same name."""
    words = set(mod_mobs._tokens(word))
    hits = [c.ref for c in skins
            if words & mod_mobs._tokens(posixpath.basename(c.ref))]
    hits = list(dict.fromkeys(hits))
    if size and pack is not None and len(hits) > 1:
        memo: dict = {}
        hits.sort(key=lambda t: 0 if mod_mobs._size_of(pack, t, memo) == tuple(size) else 1)
    if not hits and skin:
        hits = [skin]
    return hits


def _accessory_layers(mob: mod_mobs.ModMob, model_ref: str, layers: dict) -> list:
    """[(layer key, word)] the mod draws over a vanilla body.

    A mob that wears a model of the client jar (Quark's forgotten is a skeleton) still gets
    the models the mod ships for it, and those are its accessories: `forgotten_hat` over the
    skeleton, under the name the mob's own tokens leave over — `hat`."""
    if not model_ref.startswith(mod_mobs.VANILLA_PREFIX):
        return []
    mine = mod_mobs._tokens(mob.entity_id)
    out = []
    for cand in mob.models:
        layer = layers.get(cand.ref)
        if layer is None or layer.get("layer") != "main":
            continue
        name = layer.get("model") or ""
        word = "_".join(t for t in name.replace("/", "_").split("_") if t and t not in mine)
        out.append((cand.ref, word or name))
    return out


def _overlay_words(skins: list, entity_id: str) -> dict:
    """{word: [texture ids]} of the mob's textures that are drawn over its skin rather than
    being a skin of their own (`grizzly_bear_freddy_eyes`, `dead_king_glowing`)."""
    out: dict = {}
    mob_tokens = mod_mobs._tokens(entity_id)
    for cand in skins:
        extra = mod_mobs._tokens(posixpath.basename(cand.ref)) - mob_tokens
        for word in sorted(extra & mod_mobs._LAYER_WORDS):
            out.setdefault(word, []).append(cand.ref)
    return out


def _overlay_of(skin: Optional[str], word: str, textures: list) -> Optional[str]:
    """The texture among `textures` that is exactly the chosen skin plus the overlay's word
    (`bronze_1` + `eyes` -> `bronze_1_eyes`), or None."""
    if not skin:
        return None
    base = posixpath.basename(skin)
    wanted = {f"{base}_{word}", f"{word}_{base}"}
    return next((t for t in textures if posixpath.basename(t) in wanted), None)


def _glows(name: str, mob: Optional[mod_mobs.ModMob] = None) -> bool:
    """Does a layer of this name, or a texture of this name, glow in the dark?

    Two signals: the name itself (`dead_king_glowing`, the `eyes` layer of a model class), and
    the mod's own layer classes, which say which textures they draw as glowing."""
    base = posixpath.basename(name)
    if mod_mobs._tokens(base) & _GLOW_WORDS or base.lower().endswith("_e"):
        return True
    return bool(mob is not None and name in mob.emissive)


def _lift(faces) -> None:
    """Move every face of a layer outwards from the center of its part, so it draws over the
    body instead of fighting it for depth; its boxes stay closed (mc_model.lift_faces)."""
    lift_faces(faces, LAYER_LIFT)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def configure(pack: ResourcePack, mob: mod_mobs.ModMob, selection: Optional[dict] = None,
              cache_dir: Optional[str] = None) -> ModMobConfig:
    """Axes and baked rig of a mod mob for a selection {axis id: option id}; missing axes use
    their default (the best candidate `mod_mobs` scored)."""
    from . import jar_models
    selection = dict(selection or {})
    cfg = ModMobConfig()
    client_jar = jar_models.find_client_jar(pack)
    layers = mod_models.load_layers(mob.jar, client_jar, cache_dir)

    # model (+ pose, for a model that comes as a library of poses)
    groups = _model_groups(mob, layers)
    if len(groups) > 1:
        cfg.axes.append(VariationAxis(
            id="model", kind="model", label="Model", default=groups[0][0],
            options=_options([(gid, label) for gid, label, _poses in groups])))
    chosen_group = selection.get("model")
    group = next((g for g in groups if g[0] == chosen_group), groups[0] if groups else None)
    if group is None:
        return cfg
    cfg.resolved["model"] = group[0]
    poses = _with_animation_poses(pack, group[2])
    if len(poses) > 1:
        cfg.axes.append(VariationAxis(
            id="pose", kind="pose", label="Pose", default=poses[0][0],
            options=_options([(pid, plabel) for pid, plabel, _ref, _anim in poses])))
    chosen_pose = selection.get("pose")
    pose = next((p for p in poses if p[0] == chosen_pose), poses[0])
    cfg.resolved["pose"] = pose[0]
    model_ref, anim_pose = pose[2], pose[3]

    # skin (only the textures that really are skins of this mob: a name that merely shares a
    # word with it — a blue lobster for a blue jay — is not one)
    skins = _strong(mob.skins)
    if len(skins) > 1:
        cfg.axes.append(VariationAxis(
            id="skin", kind="skin", label="Skin", default=skins[0].ref,
            options=_options([(c.ref, c.label) for c in skins])))
    skin = selection.get("skin")
    if skin not in {c.ref for c in skins}:
        skin = skins[0].ref if skins else None
    cfg.resolved["skin"] = skin

    baked = mod_mobs.bake(mob, pack, cache_dir, model_ref, skin, pose=anim_pose)
    if baked is None:
        return cfg
    cfg.geo, cfg.bones = baked
    _apply_layers(cfg, pack, mob, layers, model_ref, skin, selection, cache_dir)
    _apply_random_textures(cfg, pack, selection)
    return cfg


def _apply_random_textures(cfg: ModMobConfig, pack: ResourcePack, selection: dict) -> None:
    """One axis per texture of the baked mob that a resource pack gives random alternatives
    (OptiFine/ETF rules or numbered textures under the mod's namespace); the chosen ones
    replace the textures on the faces. The same machinery as the vanilla mob constructor."""
    from .mob_variants import AUTO, _context, _random_value, _texture_axis
    r = _random_value(selection)
    ctx = _context(selection, False)
    remap = {}
    for slot in dict.fromkeys(f.texture for f in cfg.geo.faces if f.texture):
        axis, chosen = _texture_axis(pack, slot, selection, r, ctx, cfg)
        if axis is not None:
            cfg.axes.append(axis)
            cfg.resolved[axis.id] = chosen
        if chosen != slot:
            remap[slot] = chosen
    for f in cfg.geo.faces:
        if f.texture in remap:
            f.texture = remap[f.texture]
    if any(o.id == AUTO for axis in cfg.axes for o in axis.options):
        cfg.context.add("seed")


def _apply_layers(cfg: ModMobConfig, pack: ResourcePack, mob: mod_mobs.ModMob, layers: dict,
                  model_ref: str, skin: Optional[str], selection: dict,
                  cache_dir: Optional[str]) -> None:
    """Add the layer and overlay axes and bake the chosen ones into cfg.geo: a layer the mod
    builds separately becomes extra faces on the same bones, an overlay texture stacks on the
    faces that wear the skin."""
    model_name = (layers.get(model_ref) or {}).get("model")
    bone_names = {b.name for b in cfg.bones}
    root = next((b.name for b in cfg.bones if b.parent is None), None)
    stacked = []
    used = set()

    # the layers the model class builds beside the main one, then the models the mod draws
    # over a vanilla body — the game always draws an accessory, so it starts on
    parts = [(key, _layer_word(key), _layer_word(key) in _ON_BY_DEFAULT)
             for key, layer in sorted(layers.items())
             if model_name and layer.get("model") == model_name
             and layer.get("layer") != "main"]
    parts += [(key, word, True) for key, word in _accessory_layers(mob, model_ref, layers)]
    for key, word, on_by_default in parts:
        textures = _layer_textures(word, mob.skins, skin, pack,
                                   layers[key].get("texture_size"))
        if not textures:
            continue
        used.update(textures)
        axis_id = f"layer:{word}"
        # the layer wears the texture of the chosen skin when there is one per skin
        own = _overlay_of(skin, word, textures)
        default = (own or textures[0]) if on_by_default else OFF
        cfg.axes.append(VariationAxis(
            id=axis_id, kind="layer", label=word.replace("_", " ").title(), default=default,
            options=[AxisOption(OFF, "Off")]
                    + _options([(t, posixpath.basename(t).replace("_", " ").title())
                                for t in textures])))
        chosen = selection.get(axis_id, default)
        if chosen not in textures:
            chosen = OFF if selection.get(axis_id) == OFF else default
        cfg.resolved[axis_id] = chosen
        if chosen == OFF:
            continue
        # a glow/eyes layer is drawn with an emissive render type in the game; a layer that
        # merely re-draws the body with the body's own texture is not one unless it says so
        glows = _glows(word) or (chosen != skin and _glows(chosen, mob))
        baked = mod_mobs.bake(mob, pack, cache_dir, key, chosen,
                              ground=cfg.geo.ground)
        if baked is None or not baked[0].faces:
            stacked.append((chosen, glows))               # no geometry: drawn on the body
            continue
        geo, _bones = baked
        _lift(geo.faces)
        offset = max((f.group for f in cfg.geo.faces), default=-1) + 1
        for f in geo.faces:
            f.group += offset
            if f.bone not in bone_names:
                f.bone = root
            if glows:
                # the same texture as an overlay of itself: the material then emits it, which
                # is the path a glowing overlay already takes
                f.overlays = ((chosen, True),)
        cfg.geo.faces.extend(geo.faces)

    # overlays: textures of the mob drawn over its skin on the same geometry
    for word, textures in sorted(_overlay_words(mob.skins, mob.entity_id).items()):
        textures = [t for t in textures if t not in used and t != skin]
        if not textures:
            continue
        axis_id = f"overlay:{word}"
        # an overlay is drawn by default only when it belongs to the chosen skin: the
        # dragon's `bronze_1_eyes` over `bronze_1`, not the bear's `freddy_eyes` over the
        # plain bear
        own = _overlay_of(skin, word, textures)
        default = own if own and word in _ON_BY_DEFAULT else OFF
        cfg.axes.append(VariationAxis(
            id=axis_id, kind="overlay", label=word.replace("_", " ").title(), default=default,
            options=[AxisOption(OFF, "Off")]
                    + _options([(t, posixpath.basename(t).replace("_", " ").title())
                                for t in textures])))
        chosen = selection.get(axis_id, default)
        if chosen not in textures:
            chosen = OFF if selection.get(axis_id) == OFF else default
        cfg.resolved[axis_id] = chosen
        if chosen != OFF:
            stacked.append((chosen, _glows(word) or _glows(chosen, mob)))
    if stacked and skin:
        for f in cfg.geo.faces:
            if f.texture == skin:
                f.overlays = tuple(stacked)


def configure_entity(pack: ResourcePack, entity_id: str, selection: Optional[dict] = None,
                     cache_dir: Optional[str] = None) -> Optional[ModMobConfig]:
    """configure() for a `modmob:` id; None when no loaded mod has that mob."""
    mob = mod_mobs.find_mob(pack, entity_id, cache_dir)
    if mob is None:
        return None
    return configure(pack, mob, selection, cache_dir)
