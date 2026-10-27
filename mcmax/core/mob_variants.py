# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Variation constructor for mobs: every way a vanilla mob can look with the loaded packs, as
independent axes — the mob counterpart of the block composite constructor.

Resource packs such as Planet of Mobs combine many choices per entity: an alternative model
(`cem/<mob>.properties` `models.N`), and for every texture the model uses — the skin and each
part texture — a random alternative (`random/.../<texture>.properties`). Enumerating the
combinations is hopeless (billions for one zombie), so each choice is an axis of its own and
only the chosen options are baked:

  * `model` — vanilla, the pack's default model and every alternative, labelled with the
    titles/conditions of the rules that use it;
  * `skin` — vanilla skins of the mob (coats, colours, states) found next to its texture;
  * `baby` — the baby model, when the jar has one;
  * `tex:<texture>` — one axis per texture of the baked model, with its random alternatives.

Every axis also has Auto: the option the game would pick for an entity with the given random
seed in the given context (biome, height, name). All Auto axes share the seed's random value,
like the game shares an entity's. An option chosen explicitly from a conditional rule (a Swamp
model, a Desert texture) moves the context of the Auto axes to where that rule applies, so the
model and its textures still belong together.

Pure Python (no bpy): `configure` returns the axes for the current selection and the baked
rig for it.
"""

from __future__ import annotations

import logging
import os
import posixpath
import random
import struct
from dataclasses import dataclass, field
from typing import Optional

from . import random_entities as R
from .composite import AxisOption, VariationAxis
from .mc_model import ResourcePack, lift_faces, pack_memo

log = logging.getLogger("mcmax")

AUTO = "__auto__"
VANILLA = "__vanilla__"
PACK_DEFAULT = "__pack__"

# The context Auto assumes when none is given: an adult on the overworld surface.
DEFAULT_CONTEXT = {"biome": "plains", "height": 64.0, "name": ""}

# Words of texture names that are layers, states or effects of a mob, not skins of it.
_LAYER_WORDS = frozenset({"markings", "collar", "armor", "crackiness", "overlay", "outer",
                          "eyes", "saddle", "pattern", "wool", "stinger", "spark", "decor",
                          "harness", "undercoat", "layer", "emissive", "glow", "e", "emit",
                          "n", "s", "ropes", "exploding", "fireball", "tendrils", "heart",
                          "inner", "bioluminescent", "pulsating"})
# Parts the game dyes: mob -> {dye slot: (label, default dye, layers and overlay groups it
# colors, "sheep" for the sheep's darkened wool colors)}. The "skin" target is the body texture
# itself (a tropical fish's base color).
_DYED = {
    "sheep": {"wool": ("Wool Color", "white", ("wool", "wool_undercoat"), "sheep")},
    "wolf": {"collar": ("Collar Color", "red", ("collar",), "")},
    "cat": {"collar": ("Collar Color", "red", ("collar",), "")},
    "tropical_fish_small": {"base": ("Base Color", "white", ("skin",), ""),
                            "pattern": ("Pattern Color", "white", ("pattern",), "")},
    "tropical_fish_large": {"base": ("Base Color", "white", ("skin",), ""),
                            "pattern": ("Pattern Color", "white", ("pattern",), "")},
}


def _overlay(texture: str, glows: bool, tintindex: Optional[int]) -> tuple:
    """A BakedFace.overlays entry: (texture, glows), plus the tintindex of a dyed overlay."""
    return (texture, glows) if tintindex is None else (texture, glows, tintindex)


def _dye_axes(cfg: "MobConfig", mob: str, selection: dict) -> dict:
    """Add the dye axes of a mob; returns {layer, overlay group or "skin": tintindex}."""
    from .tints import DYE_COLORS, color_tintindex, sheep_color
    targets = {}
    for slot, (label, default, parts, style) in _DYED.get(mob, {}).items():
        axis_id = f"dye:{slot}"
        cfg.axes.append(VariationAxis(
            id=axis_id, kind="dye", label=label, default=default,
            options=[AxisOption(d, _title(d)) for d in DYE_COLORS]))
        chosen = selection.get(axis_id, default)
        if chosen not in DYE_COLORS:
            chosen = default
        cfg.resolved[axis_id] = chosen
        rgb = sheep_color(chosen) if style == "sheep" else DYE_COLORS[chosen]
        for part in parts:
            targets[part] = color_tintindex(rgb)
    return targets


# Suffixes of textures that belong to another texture: LabPBR normal/specular maps and
# OptiFine emissive maps (`creeper_n`, `creeper_s`, `creeper_e`).
_AUX_SUFFIXES = ("_n", "_s", "_e")


@dataclass
class MobConfig:
    """The axes for a selection and the rig baked for it."""
    axes: list = field(default_factory=list)          # list[VariationAxis]
    geo: object = None                                # BakedGeometry
    bones: list = field(default_factory=list)         # list[RiggedBone]
    resolved: dict = field(default_factory=dict)      # axis id -> option id actually used
    # The context fields that change what Auto picks: "seed" when an axis has Auto, "biome",
    # "height" and "name" when a rule of the mob tests them. The UI hides the others.
    context: set = field(default_factory=set)
    biomes: list = field(default_factory=list)        # biomes the rules name, first seen first


# Rule conditions -> the context field they test.
_CONDITION_FIELDS = {"biomes": "biome", "heights": "height", "minHeight": "height",
                     "maxHeight": "height", "name": "name", "names": "name"}


def biome_id(name: str) -> str:
    """A rule's biome as the context uses it: `minecraft:swamp` -> `swamp`, other namespaces
    kept (`biomesoplenty:bayou`)."""
    name = name.strip().lower()
    return name[len("minecraft:"):] if name.startswith("minecraft:") else name


def _note_rules(cfg: "MobConfig", rules: list) -> None:
    """Record the context fields `rules` test, and the biomes they name, on cfg."""
    for rule in rules:
        for key, value in rule.conditions.items():
            name = _CONDITION_FIELDS.get(key)
            if name is None:
                continue
            cfg.context.add(name)
            if name == "biome":
                for biome in (value or "").split():
                    if not biome.startswith("#") and biome_id(biome) not in cfg.biomes:
                        cfg.biomes.append(biome_id(biome))


def _title(text: str) -> str:
    return text.replace("_", " ").strip().title()


def _rule_label(rules: list, choice) -> str:
    """Titles (or conditions) of the rules that offer a choice."""
    labels = []
    for rule in rules:
        if choice in rule.choices:
            label = rule.title or R.describe_conditions(rule) or f"rule {rule.index}"
            if label not in labels:
                labels.append(label)
    return ", ".join(labels)


def _context(selection: dict, baby: bool) -> dict:
    ctx = dict(DEFAULT_CONTEXT)
    if selection.get("biome"):
        ctx["biome"] = selection["biome"]
    try:
        if selection.get("height") not in (None, ""):
            ctx["height"] = float(selection["height"])
    except ValueError:
        pass
    ctx["name"] = selection.get("name") or ""
    ctx["baby"] = baby
    return ctx


def _random_value(selection: dict) -> float:
    return random.Random(str(selection.get("seed") or 0)).random()


def without_aux_maps(index) -> set:
    """Texture ids minus the maps that belong to another texture of the index (LabPBR `_n`/`_s`,
    emissive `_e`): they are never a skin, layer or overlay on their own."""
    index = set(index)
    return {t for t in index
            if not (t.endswith(_AUX_SUFFIXES) and t[:-2] in index)}


def _png_size(pack: ResourcePack, tex: str) -> Optional[tuple]:
    """(width, height) of a texture from its PNG header, or None when unreadable. Memoized
    on the source stack itself (core.mc_model.pack_memo)."""
    memo = pack_memo(pack, "png_sizes")
    key = tex
    if key not in memo:
        size = None
        try:
            ns, rel = R.texture_rel(tex)
            data = pack.open_asset(ns, rel)
            if data and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
                size = struct.unpack(">II", data[16:24])
        except Exception:  # noqa: BLE001 — an unreadable texture simply is not compared
            size = None
        memo[key] = size
    return memo[key]


# ---------------------------------------------------------------------------
# skins
# ---------------------------------------------------------------------------

_CLAIMED_MEMO: dict = {}


def _claimed_skins(pack: ResourcePack, layers: dict, index) -> dict:
    """texture id -> mob ids whose own skin it is."""
    from . import jar_models
    key = (id(layers), hash(tuple(sorted(index))))
    if key not in _CLAIMED_MEMO:
        out: dict = {}
        for mob in jar_models.mob_ids(layers):
            tex = jar_models.find_texture(pack, mob, index)
            if tex:
                out.setdefault(tex, set()).add(mob)
        _CLAIMED_MEMO.clear()
        _CLAIMED_MEMO[key] = out
    return _CLAIMED_MEMO[key]


def _has_layer_name(name: str, layer_names) -> bool:
    padded = f"_{name}_"
    return any(f"_{layer}_" in padded for layer in layer_names)


def skin_options(pack: ResourcePack, mob: str, layers: dict, index=None, exclude=()) -> list:
    """Vanilla skins of a mob: textures next to its own skin that share its name's first
    token, minus babies, overlay layers, the textures of the mob's jar layers (warden_heart),
    the skins of other mobs (horse_zombie, donkey), coats of a relative the mob's own name does
    not cover (horse_black for the skeleton horse) and textures of another layout (an old
    64x32 pig.png next to a 64x64 skin)."""
    from . import jar_models
    index = without_aux_maps(index if index is not None else jar_models.texture_index(pack))
    base = jar_models.find_texture(pack, mob, index)
    if base is None:
        return []
    folder, name = posixpath.split(base)
    prefix = name.split("_")[0]
    claimed = _claimed_skins(pack, layers, index)
    layer_names = [k.split("#", 1)[1] for k in layers if k.startswith(mob + "#") and not k.endswith("#main")]
    mob_tokens = set(mob.split("_"))
    base_tokens = set(name.split("_"))
    base_size = _png_size(pack, base)
    out = []
    for tex in sorted(index):
        f, n = posixpath.split(tex)
        tokens = set(n.split("_"))
        if f != folder or n.split("_")[0] != prefix or n.endswith("_baby") or tokens & _LAYER_WORDS:
            continue
        if tex in exclude or _has_layer_name(n, layer_names):
            continue
        if tex != base and claimed.get(tex, set()) - {mob}:
            continue
        if mob_tokens <= base_tokens and not mob_tokens <= tokens:
            continue
        if tex != base and base_size:
            size = _png_size(pack, tex)
            if size and size[0] * base_size[1] != size[1] * base_size[0]:
                continue
        out.append(tex)
    return out if len(out) > 1 else []


def baby_skin(skin: str, index) -> Optional[str]:
    """The baby texture of an adult skin: `<skin>_baby`, or a rotated name
    (panda_aggressive -> aggressive_panda_baby)."""
    from .jar_models import _name_candidates
    folder, name = posixpath.split(skin)
    for cand in _name_candidates(name):
        tex = f"{folder}/{cand}_baby"
        if tex in index:
            return tex
    return None


# ---------------------------------------------------------------------------
# layers and overlays
# ---------------------------------------------------------------------------

OFF = "__off__"
# Other words texture names use for a jar layer (`outer` -> drowned_outer_layer / stray_overlay,
# the llama `decor` carpet -> equipment/llama_body).
_LAYER_TEXTURE_WORDS = {"outer": ("outer_layer", "overlay", "outer"), "decor": ("body", "decor")}
# Texture-name words of overlays drawn on the model itself (no geometry of their own).
_OVERLAY_WORDS = ("markings", "crackiness", "eyes", "collar", "overlay")
# Layers and overlays the game always draws; the others are situational (saddle, charged
# armor, carpet, markings, profession...) and start off.
_ON_BY_DEFAULT = frozenset({"outer", "eyes", "wool", "pattern", "inner", "bioluminescent", "heart",
                            "pulsating_spots", "wind", "type"})
_DEFAULT_TYPE = "plains"
# Words of vanilla part names the game only draws in some situations (chests of pack animals).
_SITUATIONAL_PART_WORDS = frozenset({"chest"})
# Overlay groups a baby never shows (a baby villager has no profession).
_ADULT_ONLY_GROUPS = frozenset({"profession", "profession_level"})


def layer_textures(index, model: str, layer: str, skin: Optional[str], baby: bool,
                   other_layers=()) -> list:
    """Textures for a jar layer `<model>#<layer>`: `<mob>_<layer>` next to the skin (and names
    starting so: warden_pulsating_spots_1), `entity/equipment/<mob>_<layer>/*` (saddles,
    carpets); an `outer` layer without its own texture uses the skin (slime). Names of another
    layer of the model that extends this one (`wool_undercoat` for `wool`) are left out."""
    mob = model[:-len("_baby")] if model.endswith("_baby") else model
    folder, skin_name = posixpath.split(skin) if skin else ("", "")
    if skin_name.endswith("_baby"):
        skin_name = skin_name[:-len("_baby")]
    words = _LAYER_TEXTURE_WORDS.get(layer, (layer,))
    prefixes = list(dict.fromkeys(p for p in (mob, skin_name, skin_name.split("_")[0]) if p))
    names = [f"{p}_{w}" for p in prefixes for w in words]
    longer = [f"{p}_{o}" for p in prefixes for o in other_layers
              if o != layer and o.startswith(layer + "_")]
    out = []
    for tex in sorted(index):
        f, n = posixpath.split(tex)
        if f == folder and not n.endswith("_baby") \
                and any(n == nm or n.startswith(nm + "_") for nm in names) \
                and not any(n == lg or n.startswith(lg + "_") for lg in longer):
            out.append(tex)
    folders = [f"entity/equipment/{m}_{w}/" for m in dict.fromkeys((mob, mob.split("_")[-1]))
               for w in words]
    out += [t for t in sorted(index) if t.startswith(tuple(folders)) and t not in out]
    if baby:
        out = [baby_skin(t, index) or t for t in out]
    if not out and layer == "outer" and skin:
        out = [skin]
    return list(dict.fromkeys(out))


def overlay_groups(index, skin: str, exclude=(), baby: bool = False,
                   exclude_folders=()) -> dict:
    """Overlay textures of a skin, by group: subfolders of its folder (villager `type`,
    `profession`, `profession_level`) and siblings named with an overlay word
    (horse_markings_white, iron_golem_crackiness_low, enderman_eyes).

    A skin lying directly in `entity/` has no subfolder groups (they are other mobs). A baby
    whose folder has a `baby/` subfolder takes its type overlays from there and none of the
    adult groups (a baby villager wears no profession). Textures in `exclude` and anything in
    `exclude_folders` (parts of a pack's models) are left out."""
    folder, name = posixpath.split(skin)
    prefix = name.split("_")[0]
    subfolders = posixpath.basename(folder) != "entity"
    baby_dir = f"{folder}/baby"
    has_baby_dir = any(posixpath.dirname(t) == baby_dir for t in index)
    groups: dict = {}
    for tex in sorted(index):
        if tex in exclude:
            continue
        f, n = posixpath.split(tex)
        if f in exclude_folders or any(f.startswith(x + "/") for x in exclude_folders):
            continue
        if subfolders and posixpath.dirname(f) == folder:
            group = posixpath.basename(f)
            if baby and has_baby_dir:
                if group == "baby":
                    groups.setdefault("type", []).append(tex)
                continue
            if group == "baby" or (baby and group in _ADULT_ONLY_GROUPS):
                continue
            if n.endswith("_baby"):
                continue
            groups.setdefault(group, []).append(tex)
        elif f == folder and n.split("_")[0] == prefix and not n.endswith("_baby"):
            tokens = n.split("_")[1:]
            if "armor" in tokens:
                continue            # belongs to the mob's armor (wolf armor cracks), not to it
            word = next((w for w in tokens if w in _OVERLAY_WORDS), None)
            if word:
                groups.setdefault(word, []).append(tex)
    return groups


def _option_label(tex: str, *strip: str) -> str:
    """Readable option name of a texture, without the mob's name in front."""
    name = posixpath.basename(tex)
    for prefix in strip:
        if prefix and name.startswith(prefix + "_"):
            name = name[len(prefix) + 1:]
            break
    return _title(name)


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------

def _model_options(pack: ResourcePack, family, vanilla: bool = True) -> tuple:
    """([(option id, label, ref)], rules, choice -> option id) for a ModelFamily."""
    from .entity_import import _load_json
    rules = []
    if family.properties:
        raw = pack.open_asset(family.ns, family.properties)
        rules = R.parse_rules(raw.decode("utf-8", "replace")) if raw else []

    def choice_id(choice) -> Optional[str]:
        if isinstance(choice, int):
            if choice == 1:
                return PACK_DEFAULT if family.base else (VANILLA if vanilla else None)
            rel = family.numbered.get(choice)
            return f"{family.ns}:{rel}" if rel else None
        ns, rel = R.resolve_path(str(choice), family.folder, ".jem", family.ns)
        return f"{ns}:{rel}" if _load_json(pack, ns, rel) is not None else None

    options = [(VANILLA, "Vanilla", None)] if vanilla else []
    if family.base:
        options.append((PACK_DEFAULT, "Pack model", family.ref(family.base)))
    seen = {VANILLA, PACK_DEFAULT}
    choices = sorted(family.numbered) + [c for r in rules for c in r.choices]
    for choice in choices:
        oid = choice_id(choice)
        if oid is None or oid in seen:
            continue
        seen.add(oid)
        ns, rel = oid.split(":", 1)
        name = posixpath.basename(rel)[:-len(".jem")]
        label = _rule_label(rules, choice)
        options.append((oid, f"{label} · {name}" if label else name, (ns, rel, family.stem)))
    return options, rules, choice_id


def model_texture_refs(pack: ResourcePack, family) -> tuple:
    """(texture ids, their folders) named by the models of a ModelFamily — part textures of the
    pack's models (faces, masks, backpacks), which are not skins or overlays of the vanilla
    mob."""
    from .entity_import import _load_json, _normalize_texture
    memo = pack_memo(pack, "model_texture_refs")
    key = (family.ns, family.folder, family.stem)
    if key in memo:
        return memo[key]
    rels = ([family.base] if family.base else []) + sorted(family.numbered.values())
    textures: set = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            for k, val in node.items():
                if k == "texture" and isinstance(val, str):
                    tex = _normalize_texture(val)
                    if tex and tex.startswith("entity/"):
                        textures.add(tex)
                else:
                    walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for rel in rels:
        data = _load_json(pack, family.ns, rel)
        if data is not None:
            walk(data)
    result = (frozenset(textures), frozenset(posixpath.dirname(t) for t in textures))
    memo[key] = result
    return result


def _overrides_jar_texture(pack: ResourcePack, tex: Optional[str]) -> bool:
    """True when a resource pack above the client jar replaces a texture."""
    from . import jar_models
    packs = getattr(pack, "packs", None)
    if not tex or not packs:
        return False
    jar = jar_models.find_client_jar(pack)
    for p in packs:
        try:
            path = p.texture_path(tex)
        except Exception:  # noqa: BLE001 — a broken source does not count
            continue
        if path and os.path.isfile(path):
            own = getattr(p, "jar_path", None)
            return not (own and jar and os.path.normcase(os.path.abspath(own)) ==
                        os.path.normcase(os.path.abspath(jar)))
    return False


# ---------------------------------------------------------------------------
# textures
# ---------------------------------------------------------------------------

def _slot_label(slot: str) -> str:
    """A readable texture slot name: the file, with its folder when the texture sits deeper
    than the mob's own folder (`Pants: Blue Pants Legs`)."""
    _ns, rel = R.texture_rel(slot)
    parts = [p for p in rel[:-len(".png")].split("/")
             if p not in ("textures", "entity", "optifine", "random", "cem", "..")]
    if not parts:
        return slot
    if len(parts) >= 3 and not parts[-1].startswith(parts[-2].rstrip("s")):
        return f"{_title(parts[-2])}: {_title(parts[-1])}"
    return _title(parts[-1])


def _texture_axis(pack: ResourcePack, slot: str, selection: dict, r: float, ctx: dict,
                  cfg: Optional[MobConfig] = None):
    """(axis, chosen texture id) for one texture of the model; axis None without
    alternatives. The rules of the texture are noted on cfg, when given."""
    tv = R.find_texture_variants(pack, slot)
    present = [i for i in range(1, len(tv.options) + 1) if tv.option(i)]
    if len(present) < 2:
        return None, slot
    if cfg is not None:
        _note_rules(cfg, tv.rules)
    options = [AxisOption(AUTO, "Auto")]
    for i in present:
        label = "Default" if i == 1 else str(i)
        extra = _rule_label(tv.rules, i)
        options.append(AxisOption(str(i), f"{label} · {extra}" if extra and extra != label
                                  else label))
    axis_id = f"tex:{slot}"
    axis = VariationAxis(id=axis_id, kind="texture", label=_slot_label(slot), options=options,
                         default=AUTO)
    chosen = selection.get(axis_id, AUTO)
    if chosen == AUTO:
        if tv.rules:
            index = R.pick_choice(tv.rules, set(present), r, **ctx) or 1
        else:
            index = present[min(int(r * len(present)), len(present) - 1)]
    else:
        try:
            index = int(chosen)
        except ValueError:
            index = 1
    return axis, tv.option(index) or slot


def _explicit_texture_context(pack: ResourcePack, selection: dict, ctx: dict) -> Optional[dict]:
    """The context of the rule an explicitly chosen texture alternative comes from, or None."""
    for key, value in selection.items():
        if not key.startswith("tex:") or value in (None, "", AUTO):
            continue
        try:
            choice = int(value)
        except ValueError:
            continue
        rules = R.find_texture_variants(pack, key[len("tex:"):]).rules
        rule = next((ru for ru in rules if choice in ru.choices and R.rule_context(ru)), None)
        if rule is not None:
            return {**ctx, **R.rule_context(rule)}
    return None


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def configure(pack: ResourcePack, mob: str, layers: dict, selection: Optional[dict] = None,
              cache_dir: Optional[str] = None, baby_default: bool = False) -> MobConfig:
    """Axes and baked rig of a jar mob for a selection {axis id: option id, plus "seed",
    "biome", "height", "name"}; missing axes use their default. baby_default: the Age axis
    starts at Baby (the entity was named by its baby model)."""
    from . import jar_models, pack_models
    selection = dict(selection or {})
    cfg = MobConfig()
    r = _random_value(selection)

    # baby
    baby_key = f"{mob}_baby#main"
    age_default = "baby" if baby_default else "adult"
    baby = selection.get("baby", age_default) == "baby" and baby_key in layers
    if baby_key in layers:
        cfg.axes.append(VariationAxis(id="baby", kind="toggle", label="Age", default=age_default,
                                      options=[AxisOption("adult", "Adult"),
                                               AxisOption("baby", "Baby")]))
        cfg.resolved["baby"] = "baby" if baby else "adult"
    layer_key = baby_key if baby else f"{mob}#main"
    model_name = layer_key.split("#")[0]
    ctx = _context(selection, baby)
    index = without_aux_maps(jar_models.texture_index(pack))

    # model (an explicit texture alternative from a conditional rule moves the context there)
    texture_ctx = _explicit_texture_context(pack, selection, ctx)
    tex_ctx = texture_ctx or ctx
    pack_model = None
    refs: tuple = (frozenset(), frozenset())
    family = pack_models.find_model_family(pack, layer_key, layers, model_name)
    if family is not None:
        own_skin = jar_models.find_texture(pack, model_name, index)
        # With a pack model and a pack skin, the vanilla geometry would wear a texture laid out
        # for another model — a state the game never shows.
        vanilla = not (family.base and _overrides_jar_texture(pack, own_skin))
        options, rules, choice_id = _model_options(pack, family, vanilla)
        if len(options) > 1:
            _note_rules(cfg, rules)
        refs = model_texture_refs(pack, family)
        refs_by_id = {oid: ref for oid, _label, ref in options}
        if len(options) > 1:
            cfg.axes.append(VariationAxis(
                id="model", kind="model", label="Model", default=AUTO,
                options=[AxisOption(AUTO, "Auto")] + [AxisOption(o, l) for o, l, _r in options]))
        chosen = selection.get("model", AUTO)
        if chosen != AUTO and chosen in refs_by_id:
            rule = next((ru for ru in rules
                         if any(choice_id(c) == chosen for c in ru.choices) and R.rule_context(ru)),
                        None)
            if rule is not None:
                tex_ctx = {**ctx, **R.rule_context(rule)}
        else:
            model_ctx = texture_ctx or ctx
            available = {c for rule in rules for c in rule.choices if choice_id(c) in refs_by_id}
            picked = R.pick_choice(rules, available, r, **model_ctx)
            chosen = choice_id(picked) if picked is not None else \
                (PACK_DEFAULT if family.base else VANILLA)
            if chosen not in refs_by_id:
                chosen = PACK_DEFAULT if family.base else VANILLA
        pack_model = refs_by_id.get(chosen)
        cfg.resolved["model"] = chosen

    # skin
    skin = None
    skins = skin_options(pack, mob, layers, index, exclude=refs[0])
    default = jar_models.find_texture(pack, mob, index)
    if baby:
        skins = [s for s in skins if s == default or baby_skin(s, index)]
        skins = skins if len(skins) > 1 else []
    if skins:
        skin_axis = VariationAxis(
            id="skin", kind="skin", label="Skin", default=default,
            options=[AxisOption(t, _title(posixpath.basename(t))) for t in skins])
        cfg.axes.append(skin_axis)
        skin = selection.get("skin") if selection.get("skin") in skins else default
        cfg.resolved["skin"] = skin
    if skin and baby:
        skin = baby_skin(skin, index) or skin

    baked = jar_models.bake_layer(layers, layer_key, pack, cache_dir, pack_model, skin,
                                  entity=model_name)
    if baked is None:
        return cfg
    cfg.geo, cfg.bones = baked
    base_skin = skin or jar_models.find_texture(pack, model_name, index)
    _apply_layers(cfg, pack, layers, layer_key, base_skin, baby, selection, cache_dir, refs)

    # A pack model that dresses every part in its own textures leaves nothing for the skin and
    # its overlays to change.
    if base_skin and not any(f.texture == base_skin for f in cfg.geo.faces):
        cfg.axes = [a for a in cfg.axes if a.kind not in ("skin", "overlay")]

    # textures of the baked model, in the order they first appear
    remap = {}
    for slot in dict.fromkeys(f.texture for f in cfg.geo.faces if f.texture):
        axis, chosen_tex = _texture_axis(pack, slot, selection, r, tex_ctx, cfg)
        if axis is not None:
            cfg.axes.append(axis)
            cfg.resolved[axis.id] = chosen_tex
        if chosen_tex != slot:
            remap[slot] = chosen_tex
    for f in cfg.geo.faces:
        if f.texture in remap:
            f.texture = remap[f.texture]
    if any(o.id == AUTO for axis in cfg.axes for o in axis.options):
        cfg.context.add("seed")
    return cfg


# How far (meters, a sixteenth of a pixel) layer faces are moved out along their normals. Many
# layers reuse the body's own boxes (a horse saddle is the horse model with a saddle texture): the
# game draws them over the body, while coincident faces in Blender fight for depth and shadow the
# body black.
LAYER_LIFT = 1.0 / 256.0


def _lift_layer(faces) -> None:
    """Move every face of a layer outwards by LAYER_LIFT, away from the center of its part; a
    box of the layer grows as a whole and stays closed (mc_model.lift_faces)."""
    lift_faces(faces, LAYER_LIFT)


def _vanilla_part_names(layer: dict) -> set:
    names: set = set()
    stack = list(layer["root"]["children"])
    while stack:
        name, part = stack.pop()
        names.add(name)
        stack.extend(part["children"])
    return names


def _apply_layers(cfg: MobConfig, pack: ResourcePack, layers: dict, layer_key: str,
                  skin: Optional[str], baby: bool, selection: dict,
                  cache_dir: Optional[str], refs: tuple = (frozenset(), frozenset())) -> None:
    """Add the layer and overlay axes and bake the chosen ones into cfg.geo: jar layers with
    geometry of their own (wool, drowned outer layer, saddle, carpet...) become extra faces on
    the same bones, placed on the body's ground; overlay textures (villager clothes, markings,
    eyes) and layers without geometry of their own (copper golem eyes) stack on the skin's
    faces."""
    from . import jar_models
    from .builtins import index_entity_textures
    index = without_aux_maps(index_entity_textures(pack))
    model = layer_key.split("#")[0]
    mob = model[:-len("_baby")] if model.endswith("_baby") else model
    dyes = _dye_axes(cfg, mob, selection)
    if "skin" in dyes and skin:
        for f in cfg.geo.faces:
            if f.texture == skin:
                f.tintindex = dyes["skin"]
    root = next((b.name for b in cfg.bones if b.parent is None), None)
    bone_names = {b.name for b in cfg.bones}
    used_layer_textures = set()
    stacked = []
    layer_keys = sorted(k for k in layers if k.startswith(model + "#") and k != layer_key)
    layer_names = [k.split("#", 1)[1] for k in layer_keys]

    for key in layer_keys:
        layer = key.split("#", 1)[1]
        textures = [t for t in layer_textures(index, model, layer, skin, baby, layer_names)
                    if t not in refs[0]]
        used_layer_textures.update(textures)
        if not textures:
            continue
        axis_id = f"layer:{layer}"
        default = textures[0] if layer in _ON_BY_DEFAULT else OFF
        cfg.axes.append(VariationAxis(
            id=axis_id, kind="layer", label=_title(layer), default=default,
            options=[AxisOption(OFF, "Off")] +
                    [AxisOption(t, _option_label(t, posixpath.basename(skin or ""), model))
                     for t in textures]))
        chosen = selection.get(axis_id, default)
        if chosen not in textures:
            chosen = default if selection.get(axis_id) != OFF else OFF
        cfg.resolved[axis_id] = chosen
        if chosen == OFF:
            continue
        baked = jar_models.bake_layer(layers, key, pack, cache_dir, jar_models.DEFAULT_MODEL, chosen,
                                      ground=cfg.geo.ground, entity=model)
        if baked is None or not baked[0].faces:
            stacked.append(_overlay(chosen, "eyes" in layer, dyes.get(layer)))  # drawn on the body
            continue
        geo, _bones = baked
        _lift_layer(geo.faces)
        offset = max((f.group for f in cfg.geo.faces), default=-1) + 1
        for f in geo.faces:
            f.group += offset
            if f.bone not in bone_names:
                f.bone = root
            if layer in dyes:
                f.tintindex = dyes[layer]
        cfg.geo.faces.extend(geo.faces)

    # Parts the game only shows in some situations: a llama's or donkey's chests when it
    # carries them. Only vanilla parts count (a pack's skeleton may name its strap `chest`), and
    # babies never carry any.
    # A pack model may hang the boxes under a submodel of the part (a chest inside a rotated
    # child), so a part counts with its descendants.
    vanilla_parts = _vanilla_part_names(layers[layer_key])
    parent = {b.name: b.parent for b in cfg.bones}
    # Objects (a chest boat) always draw theirs: the chest is what makes it that object.
    situational = {b.name for b in cfg.bones
                   if b.name in vanilla_parts
                   and set(b.name.lower().split("_")) & _SITUATIONAL_PART_WORDS
                   } if not jar_models.is_object_model(layers[layer_key]) else set()
    hidden = set()
    for bone in {f.bone for f in cfg.geo.faces}:
        up = bone
        while up is not None and up not in situational:
            up = parent.get(up)
        if up is not None:
            hidden.add(bone)
    if hidden:
        shown = False
        if not baby:
            axis_id = "parts:chest"
            cfg.axes.append(VariationAxis(id=axis_id, kind="toggle", label="Chests", default=OFF,
                                          options=[AxisOption(OFF, "Off"), AxisOption("on", "On")]))
            shown = selection.get(axis_id, OFF) == "on"
            cfg.resolved[axis_id] = "on" if shown else OFF
        if not shown:
            cfg.geo.faces = [f for f in cfg.geo.faces if f.bone not in hidden]

    if not skin:
        return
    groups = overlay_groups(index, skin, used_layer_textures | refs[0], baby=baby,
                            exclude_folders=refs[1])
    for group in sorted(groups, key=lambda g: (g != "type", g)):
        textures = groups[group]
        axis_id = f"overlay:{group}"
        default = OFF
        if group in _ON_BY_DEFAULT:
            default = next((t for t in textures if posixpath.basename(t) == _DEFAULT_TYPE),
                           textures[0])
        cfg.axes.append(VariationAxis(
            id=axis_id, kind="overlay", label=_title(group), default=default,
            options=[AxisOption(OFF, "Off")] +
                    [AxisOption(t, _option_label(t, posixpath.basename(skin), model,
                                                 posixpath.basename(skin).split("_")[0]))
                     for t in textures]))
        chosen = selection.get(axis_id, default)
        if chosen not in textures:
            chosen = OFF if selection.get(axis_id) == OFF else default
        cfg.resolved[axis_id] = chosen
        if chosen != OFF:
            stacked.append(_overlay(chosen, group == "eyes", dyes.get(group)))
    if stacked:
        for f in cfg.geo.faces:
            if f.texture == skin:
                f.overlays = tuple(stacked)


def configure_entity(pack: ResourcePack, entity_id: str, selection: Optional[dict] = None,
                     cache_dir: Optional[str] = None) -> Optional[MobConfig]:
    """configure() for a `jarmodel:<id>` entity using the pack's client jar; None without one."""
    from . import jar_models
    mob = entity_id[len(jar_models.JAR_PREFIX):] if entity_id.startswith(jar_models.JAR_PREFIX) \
        else entity_id
    jar = jar_models.find_client_jar(pack)
    if jar is None:
        return None
    layers = jar_models.load_layers(jar, cache_dir)
    # A baby model's id (from an older scene, a typed id) is its adult at the age of a baby.
    adult = jar_models.adult_of(mob, layers)
    if adult is not None:
        return configure(pack, adult, layers, selection, cache_dir, baby_default=True)
    return configure(pack, mob, layers, selection, cache_dir)
