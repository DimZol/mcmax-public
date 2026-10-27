# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
The mobs a mod adds: one entry per entity, with the geometry and the skins that belong to it.

A mod jar never says "this entity looks like that" in data — the entity type, its renderer,
its model and its textures are wired together in Java. What the jar *does* state can be read
without running the game, and together it is enough to rebuild the link:

  * `lang/en_us.json` lists `entity.<ns>.<id>` with the name the game shows, which is the mob
    list and its labels;
  * `mod_models` gives every model the jar carries, named after the class or file it came from
    (`grizzly_bear`, `fish_small`, `firedragon_idle`);
  * the renderer class of a mob names, in one constant pool, both its model class and the
    textures it draws — `RenderGrizzlyBear` names `ModelGrizzlyBear` and `grizzly_bear.png`,
    `_snowy`, `_freddy`, `_freddy_eyes`;
  * the entity textures of the mod's namespaces, which a resource pack above the mod may
    replace, are found through the normal source stack.

Those signals are scored per (mob, model) and (mob, texture) pair, so a mob keeps *all* its
plausible models and skins, best first: the ambiguity a mod leaves (Aquaculture draws 30 fish
species with 6 shared models) belongs on a Model axis, not in a guess. The texture size a
model declares against the size of the skin's PNG is part of the score — that is what tells a
32x32 fish model from a 64x64 one.

Ids are `modmob:<ns>:<entity id>`. Pure Python, no bpy.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
import struct
import zipfile
from dataclasses import dataclass, field
from typing import Optional

from . import mod_models
from .mc_model import HEAVY_LOCK, ResourcePack, write_atomic

log = logging.getLogger("mcmax")

MOB_PREFIX = "modmob:"
_FORMAT = 3

_ENTITY_KEY = re.compile(r"^entity\.([a-z0-9_.-]+)\.([a-z0-9_/-]+)$")
# Texture paths a class names, with or without a namespace: `alexsmobs:textures/entity/x.png`.
# A mod may keep its entity textures a folder deeper (Quark: `textures/model/entity/...`).
_TEXTURE_IN_CLASS = re.compile(
    r"(?:([a-z0-9_.-]+):)?(textures/(?:[a-z0-9_]+/)?entity/[a-z0-9_/.-]+\.png)")
# Classes worth reading for the model/texture link, and classes whose name says the mod has
# an entity of that name.
_LINK_CLASS = re.compile(r"(Render|Renderer|Model|Layer|Variant)")
_ENTITY_CLASS = re.compile(r"(Entity|Render|Renderer|Model|Mob|Creature|Boss)")
# GeckoLib model paths a class names (`geo/archevoker.geo.json`).
_GEO_IN_CLASS = re.compile(r"(?:([a-z0-9_.-]+):)?(geo/[a-z0-9_/.-]+\.geo\.json)")
# Vanilla model/renderer classes a class names. A mod mob may have no model of its own and
# wear a vanilla one: Quark's forgotten is a skeleton (its renderer extends SkeletonRenderer),
# with a hat model of the mod's own drawn over it. Both spellings name the same vanilla mob.
_VANILLA_IN_CLASS = re.compile(r"net/minecraft/client/(?:renderer/entity/(\w+?)Renderer"
                               r"|model/(\w+?)Model)\b")

# Words in an entity id that make it something other than a mob: a projectile, an egg, a
# multipart hitbox, a spell effect, a seat. A heuristic — an id that survives it still has to
# link to geometry to be listed.
_NOT_MOB_WORDS = frozenset({
    "part", "parts", "multipart", "egg", "arrow", "bolt", "bullet", "missile", "rocket",
    "projectile", "proj", "orb", "ball", "charge", "bomb", "breath", "pool", "aoe", "volley",
    "cloud", "wave", "beam", "shot", "trail", "spell", "shackle", "visual", "effect", "area",
    "boat", "minecart", "seat", "chair", "hook", "bobber", "target", "fang", "portal", "tie",
    "block", "lightning", "explosion", "spit", "shard", "sigil", "rune", "totem", "spike",
    "wall", "vortex", "tornado", "field", "aura", "mount", "statue", "head", "corpse",
    # lang keys that name a variant or a state of another entity, not an entity
    "variant", "command", "chest", "frame",
})

# Texture names that are a map of another texture, never a skin.
_NOT_SKIN_SUFFIXES = ("_normal", "_specular", "_glowmask", "_mer")
# LabPBR and OptiFine emissive maps: `x_n`, `x_s`, `x_e` are maps of `x` only when `x` is
# there too — `critter_eyes` merely ends in `_s`.
_AUX_SUFFIXES = ("_n", "_s", "_e")
# Mods keep mob skins under `textures/entity/`, but also `textures/model/entity/` (Quark) and
# `textures/models/<mob>/` (Ice and Fire), so the whole texture tree is searched except the
# folders that hold something else entirely.
_NOT_ENTITY_DIRS = frozenset({
    "block", "blocks", "item", "items", "gui", "font", "particle", "particle_config",
    "environment", "misc", "attribute", "armor", "colormap", "map", "painting", "mob_effect",
    "effect", "trims", "atlas", "title", "tooltip", "sky", "emi", "jei", "patchouli",
})
# Folders that do hold a file per mob, but as an emblem or a page of it rather than its skin.
_WEAK_DIRS = frozenset({"banner", "banners", "bestiary", "shield", "chest", "bucket_content",
                        "boat", "signs", "hanging", "rod", "icons", "book", "books", "lectern",
                        "trade", "spawn_egg", "advancements", "glint"})
# Top-level texture folders that hold something else, yet may keep a mob's accessory among the
# loose files: a texture directly under one of them whose name starts with an entity id of the
# mod is still a candidate for the mob's layers, though never for its skin. The icon folders
# are not among them — that is where a mob's spawn egg, its bucket and its bestiary picture
# live, hundreds of them per mod. Only the top level counts: `entity/misc/red_merchant` is a
# mob's skin, `misc/forgotten_hat_worn` is an accessory.
_LOOSE_DIRS = frozenset({"misc"})
# Words that make a texture a layer drawn over the mob (its armor, its saddle, its glow)
# rather than the skin underneath. They stay candidates — the layer axes will want them — but
# never win the default.
_LAYER_WORDS = frozenset({"armor", "armour", "saddle", "bridle", "collar", "harness", "chest",
                          "blink", "eye", "eyes", "glow", "glowing", "emissive", "overlay",
                          "layer", "beam", "mask", "decor", "crackiness"})
# A class that draws a layer (`Layer`, `Feature`) whose name says the layer glows. Vanilla
# draws an eyes layer with an emissive render type and mods follow the convention, under every
# spelling: `LayerBasicGlow`, `LayerGenericGlowing`, `RenderGrizzlyBear$LayerFreddyEyes`,
# `AshenEyesLayer`, `DeadKingEmissiveLayer`, `BoundroidRenderer$LayerGlow`.
_LAYER_CLASS = re.compile(r"(Layer|Feature)")
_GLOW_CLASS = re.compile(r"(Glow|Emissive|Emission|Eyes|Lumin)")
# Words of a texture that is part of the mob's effects or items, never its skin.
_NOT_SKIN_WORDS = frozenset({"breath", "egg", "empty", "blank", "spawn", "particle", "icon",
                             "portal", "trail", "projectile", "bar", "health", "arrow"})
# How many of the best skins are worth a PNG header read when re-ranking them by size.
_SIZE_CHECKS = 24


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _tokens(name: str) -> set:
    """Name tokens that carry meaning: numbers are left out, since `crocodile_0` and
    `command_0` share nothing but a counter."""
    return {t for t in re.split(r"[_/.-]+", name.lower()) if t and not t.isdigit()}


def _overlap(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def texture_id(ns: str, rel: str) -> str:
    """`(alexsmobs, textures/entity/x.png)` -> the texture id the resource pack API uses."""
    if rel.startswith("textures/"):
        rel = rel[len("textures/"):]
    if rel.endswith(".png"):
        rel = rel[: -len(".png")]
    return rel if ns in ("", "minecraft") else f"{ns}:{rel}"


def _png_size(data: Optional[bytes]) -> Optional[tuple]:
    """(width, height) from a PNG header. Kept local on purpose: the mob-pack code has its
    own copy and is being reworked."""
    if not data or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    try:
        return struct.unpack(">II", data[16:24])
    except struct.error:
        return None


# ---------------------------------------------------------------------------
# what one mod jar states about its entities
# ---------------------------------------------------------------------------

@dataclass
class JarIndex:
    """The entity facts read straight out of one mod jar."""
    jar: str = ""
    mod_id: str = ""
    mod_label: str = ""
    namespaces: tuple = ()
    entities: dict = field(default_factory=dict)      # "<ns>:<id>" -> display name
    textures: list = field(default_factory=list)      # texture ids the jar ships
    links: list = field(default_factory=list)         # [{"cls", "models", "textures"}]
    # normalized names of the entity/renderer/model classes: a lang key with a class of its
    # own is an entity of the mod, one without is a variant or a state of another entity
    class_names: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"jar": self.jar, "mod_id": self.mod_id, "mod_label": self.mod_label,
                "namespaces": list(self.namespaces), "entities": self.entities,
                "textures": self.textures, "links": self.links,
                "class_names": self.class_names}

    @classmethod
    def from_dict(cls, data: dict) -> "JarIndex":
        return cls(jar=data.get("jar", ""), mod_id=data.get("mod_id", ""),
                   mod_label=data.get("mod_label", ""),
                   namespaces=tuple(data.get("namespaces") or ()),
                   entities=data.get("entities") or {}, textures=data.get("textures") or [],
                   links=data.get("links") or [],
                   class_names=data.get("class_names") or [])


def index_jar(jar_path: str, layers: Optional[dict] = None) -> JarIndex:
    """Read the entity list, the entity textures and the model/texture links out of a mod jar.

    `layers` (from `mod_models`) makes the links exact: only the model classes that actually
    produced geometry are recorded."""
    info = mod_models.mod_info(jar_path)
    if info is None:
        return JarIndex(jar=jar_path)
    index = JarIndex(jar=jar_path, mod_id=info.mod_id, mod_label=info.label,
                     namespaces=info.namespaces)
    # one class can build several layers (a main and an eyes layer), so an owner keeps a list
    owners: dict = {}
    for key, layer in (layers or {}).items():
        if layer.get("source") in ("java", "citadel") and layer.get("owner"):
            owners.setdefault(layer["owner"], []).append(key)
    ns_default = info.mod_id or (info.namespaces[0] if info.namespaces else "minecraft")
    classes = set()
    with zipfile.ZipFile(jar_path) as z:
        for name in z.namelist():
            if re.match(r"assets/[^/]+/lang/en_us\.json$", name):
                index.entities.update(_lang_entities(z, name))
            elif re.match(r"assets/[^/]+/textures/.+\.png$", name):
                ns = name.split("/")[1]
                index.textures.append(texture_id(ns, name.split("/", 2)[2]))
            elif name.endswith(".class"):
                simple = name[: -len(".class")].rsplit("/", 1)[-1]
                if "$" not in simple and _ENTITY_CLASS.search(simple):
                    classes.add(_norm(mod_models.model_key(simple)))
                if _LINK_CLASS.search(simple):
                    link = _class_link(z, name, owners, ns_default, info.namespaces)
                    if link is not None:
                        index.links.append(link)
    index.textures.sort()
    index.class_names = sorted(c for c in classes if c)
    return index


def emissive_textures(index: JarIndex) -> frozenset:
    """The texture ids the mod draws through a glowing layer, from the classes in the index.

    Which of a mob's textures glows in the dark is a render type in Java, but the class that
    draws it is named for what it does (`LayerVoidWormGlow`, `AshenEyesLayer`), and the same
    class names the textures it draws — so the two together say which texture glows."""
    out = set()
    for link in index.links:
        simple = (link.get("cls") or "").rsplit("/", 1)[-1]
        if _LAYER_CLASS.search(simple) and _GLOW_CLASS.search(simple):
            out.update(link.get("textures") or ())
    return frozenset(out)


def _lang_entities(z: zipfile.ZipFile, name: str) -> dict:
    try:
        data = json.loads(z.read(name).decode("utf-8-sig", "replace"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return {}
    out = {}
    for key, value in (data.items() if isinstance(data, dict) else []):
        m = _ENTITY_KEY.match(key)
        if m and isinstance(value, str):
            out[f"{m.group(1)}:{m.group(2)}"] = value
    return out


def _namespace(ns: str, known: tuple, default: str) -> str:
    """The namespace of a resource location found in class bytes.

    A constant pool has no separators between its strings, so a run of printable bytes can
    start a byte or two early and glue the string's own length onto the namespace
    (`4alexsmobs:textures/entity/...`). A namespace the mod does not declare but which ends
    with one it does is that one."""
    if not ns:
        return default
    if ns in known or ns == "minecraft":
        return ns
    return next((k for k in known if ns.endswith(k)), ns)


def _class_link(z: zipfile.ZipFile, name: str, owners: dict, ns_default: str,
                namespaces: tuple = ()) -> Optional[dict]:
    """{"cls", "models", "textures"} of one class, or None when it names neither.

    A class names its model either by referring to the model class (interpreted models) or by
    the path of a `.geo.json` (GeckoLib), and its textures as `textures/entity/...` strings.
    A path without a namespace belongs to the mod, which is how the mod resolves it too."""
    try:
        data = z.read(name)
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    models = [key for owner, keys in owners.items() if owner.encode() in data for key in keys]
    textures = []
    for chunk in re.findall(rb"[\x20-\x7e]{8,}", data):
        text = chunk.decode("ascii", "replace")
        for ns, rel in _TEXTURE_IN_CLASS.findall(text):
            tex = texture_id(_namespace(ns, namespaces, ns_default), rel)
            if tex not in textures:
                textures.append(tex)
        for ns, rel in _GEO_IN_CLASS.findall(text):
            ref = f"{GEO_PREFIX}{_namespace(ns, namespaces, ns_default)}:{rel}"
            if ref not in models:
                models.append(ref)
        for renderer, model in _VANILLA_IN_CLASS.findall(text):
            # the name only becomes a model once the client jar confirms it is a mob's
            ref = VANILLA_PREFIX + mod_models.model_key(renderer or model)
            if ref not in models:
                models.append(ref)
    if not models and not textures:
        return None
    cls = name[: -len(".class")]
    return {"cls": cls, "models": models, "textures": textures}


# ---------------------------------------------------------------------------
# caching
# ---------------------------------------------------------------------------

_INDEX_MEMO: dict = {}


def load_index(jar_path: str, layers: Optional[dict] = None,
               cache_dir: Optional[str] = None) -> JarIndex:
    """index_jar, memoized in-process and cached as JSON under cache_dir."""
    sig = mod_models._signature(jar_path, None)
    if sig in _INDEX_MEMO:
        return _INDEX_MEMO[sig]
    with HEAVY_LOCK:
        return _load_index_locked(jar_path, layers=layers, cache_dir=cache_dir)


def _load_index_locked(jar_path: str, layers: Optional[dict] = None,
                      cache_dir: Optional[str] = None) -> JarIndex:
    sig = mod_models._signature(jar_path, None)
    if sig in _INDEX_MEMO:
        return _INDEX_MEMO[sig]
    path = os.path.join(cache_dir, "mod_mobs", f"{sig}.json") if cache_dir else None
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("format") == _FORMAT:
                _INDEX_MEMO[sig] = JarIndex.from_dict(data["index"])
                return _INDEX_MEMO[sig]
        except (OSError, ValueError, KeyError):
            log.warning("McMax: unreadable mod mob cache %s — rebuilding", path)
    try:
        index = index_jar(jar_path, layers)
    except (OSError, zipfile.BadZipFile) as exc:
        log.warning("McMax: mod mobs: %s could not be read: %s", jar_path, exc)
        index = JarIndex(jar=jar_path)
    _INDEX_MEMO[sig] = index
    if path and index.entities:
        try:
            write_atomic(path, json.dumps({"format": _FORMAT, "index": index.as_dict()}))
        except OSError:
            log.warning("McMax: could not write mod mob cache %s", path)
    return index


# ---------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    """One model or texture a mob may use, with why it was offered."""
    ref: str                  # layer key ("grizzly_bear#main"), geo asset or texture id
    label: str = ""
    score: float = 0.0
    why: str = ""

    def __repr__(self):
        return f"<{self.ref} {self.score:.0f} {self.why}>"


@dataclass
class ModMob:
    """A mob of a mod: the entity it is, and the geometry and skins that fit it."""
    id: str = ""                                      # modmob:<ns>:<entity id>
    ns: str = ""
    entity_id: str = ""
    label: str = ""
    mod_label: str = ""
    jar: str = ""
    models: list = field(default_factory=list)        # [Candidate], best first
    skins: list = field(default_factory=list)         # [Candidate], best first
    extra_layers: list = field(default_factory=list)  # layer keys of the same model
    emissive: frozenset = frozenset()                 # textures the mod draws as glowing

    @property
    def model(self) -> Optional[str]:
        return self.models[0].ref if self.models else None

    @property
    def skin(self) -> Optional[str]:
        return self.skins[0].ref if self.skins else None


# Score weights. An exact name match is decisive; a renderer that names a model and a texture
# together is nearly as strong; the rest only orders the candidates.
_EXACT = 100.0
_LINKED = 80.0
# A renderer names every texture it may draw, the default among them and its variants alike,
# so for a skin the hint only pulls a texture up among its peers — it never beats the texture
# named exactly after the mob.
_LINKED_SKIN = 30.0
_FOLDER = 90.0
_TOKENS = 40.0
_HEAD_NOUN = 20.0
_SIZE_MATCH = 25.0
_CLAIMED_PENALTY = 60.0
# heavier than an exact name match, so a texture from such a folder never wins a default
_WEAK_DIR_PENALTY = 120.0
_LAYER_PENALTY = 45.0
# A model with no pose is the mob as it stands; among the poses of a Tabula library an idle
# one is the closest thing to a rest pose, and a long name means a specific action.
_IDLE_POSES = ("base", "idle", "ground", "rest", "default", "stand")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _name_score(entity_id: str, name: str) -> tuple:
    """(score, why) of a name for an entity id, by exact match then shared tokens. The last
    token of an id is its head noun (`arrau_turtle` is a turtle), so a name that has it
    counts for more than one that shares an adjective."""
    ident, tokens = _norm(entity_id), _tokens(entity_id)
    if _norm(name) == ident:
        return _EXACT, "name"
    share = _overlap(tokens, _tokens(name))
    if not share:
        return 0.0, ""
    score = _TOKENS * share
    head = entity_id.split("_")[-1]
    if head in _tokens(name) and len(head) > 2:
        score += _HEAD_NOUN
    return score, "tokens"


def _model_candidates(entity_id: str, sources: dict, linked: set, claimed: dict) -> list:
    """Rank the models of the mod for one entity id.

    `sources` maps a model ref to its descriptor (see `_model_sources`), `linked` are the refs
    a renderer of this mob names, `claimed` maps a ref to the entity id that matches it
    exactly — a model that is plainly another mob's is demoted, not dropped."""
    out = []
    for ref, src in sources.items():
        score, why = _name_score(entity_id, src["name"])
        if ref in linked:
            score, why = score + _LINKED, f"{why}+renderer" if why else "renderer"
        if score <= 0:
            continue
        owner = claimed.get(ref)
        if owner and owner != entity_id:
            score -= _CLAIMED_PENALTY      # plainly another mob's model: demoted, not dropped
        out.append(Candidate(ref=ref, label=src["label"],
                             score=score + _pose_score(src.get("pose")), why=why))
    out.sort(key=_by_geometry(sources))
    return out


def _pose_score(pose: Optional[str]) -> float:
    """How much a model's pose recommends it as the default: none at all is best, an idle pose
    next, a named action last."""
    if not pose:
        return 12.0
    if any(word in pose for word in _IDLE_POSES):
        return 10.0
    return max(0.0, 6.0 - 0.1 * len(pose))


def _skin_candidates(entity_id: str, textures: list, linked=()) -> list:
    """Rank the textures of the mod for one entity id: the ones a renderer of this mob names,
    the ones named after it (`grizzly_bear`, `grizzly_bear_snowy`, `entity/fish/atlantic_cod`)
    and the ones in a folder named after it (`model/entity/stoneling/basalt`)."""
    ident = _norm(entity_id)
    out = []
    for tex in textures:
        # without the namespace, so the first folder of the path is a folder like the others
        path = _path_of(tex)
        folders, base = posixpath.dirname(path).split("/"), posixpath.basename(path)
        if base.endswith(_NOT_SKIN_SUFFIXES):
            continue
        score, why = _name_score(entity_id, base)
        # `starbuncle_blue` for the starbuncle: a variant of the mob's own name, which beats
        # the token overlap that name also has
        if len(ident) >= 3 and _norm(base).startswith(ident):
            variant = _EXACT - 5 - 0.1 * (len(base) - len(ident))
            if variant > score:
                score, why = variant, "variant"
        if any(_norm(f) == ident for f in folders):
            score, why = max(score, _FOLDER), why or "folder"
        if tex in linked:
            # the renderer hint finds textures whose name says nothing (another folder, a
            # state name); among textures named after the mob it only annotates the reason,
            # since the mob's own name orders those better than the order of a constant pool
            score, why = (_LINKED_SKIN, "renderer") if score <= 0 else (score, f"{why}+renderer")
        if score <= 0:
            continue
        # a texture that belongs to the mob but is not its skin — a layer drawn over it, its
        # banner, its egg — stays on the list (the layer axes want it) but never wins
        if set(folders) & _WEAK_DIRS or (folders and folders[0] in _LOOSE_DIRS):
            score -= _WEAK_DIR_PENALTY
        extra = _tokens(base) - _tokens(entity_id)
        if extra & _LAYER_WORDS:
            score -= _LAYER_PENALTY
        if extra & _NOT_SKIN_WORDS:
            score -= _WEAK_DIR_PENALTY
        out.append(Candidate(ref=tex, label=base.replace("_", " ").title(),
                             score=score, why=why))
    out.sort(key=lambda c: (-c.score, c.ref))
    return out


def _linked_sets(index: JarIndex, entity_id: str, skins: list) -> tuple:
    """(model refs, texture ids) of the classes that belong to this mob.

    A class belongs to the mob when its name is the mob's once the Model/Renderer affixes are
    stripped (`RenderGrizzlyBear` -> `grizzly_bear`). Only if no class matches that exactly do
    looser signals count: the id somewhere inside the class name, or a class naming a texture
    that is already named after the mob — a generic renderer such as Aquaculture's."""
    ident = _norm(entity_id)
    own = {t.ref for t in skins if t.why in ("name", "variant")}
    exact, loose = [], []
    for link in index.links:
        cls = link["cls"].rsplit("/", 1)[-1]
        if _norm(mod_models.model_key(cls)) == ident:
            exact.append(link)
        elif (ident and ident in _norm(cls)) or own.intersection(link["textures"]):
            loose.append(link)
    models: set = set()
    textures: list = []
    for link in exact or loose:
        models.update(link["models"])
        for tex in link["textures"]:
            if tex not in textures:
                textures.append(tex)
    return models, textures


def _is_mob_id(entity_id: str) -> bool:
    return not (_tokens(entity_id) & _NOT_MOB_WORDS)


def _path_of(tex: str) -> str:
    """A texture id without its namespace (`aquaculture:entity/fish/cod` -> the path)."""
    return tex.split(":", 1)[1] if ":" in tex else tex


def _entity_ish(tex: str) -> bool:
    """True for a texture that lies in an entity folder, wherever the mod keeps it
    (`entity/fish/cod`, `model/entity/crab/blue`)."""
    return bool({"entity", "entities"} & set(_path_of(tex).split("/")[:-1]))


def _accept(entity_id: str, skins: list, models: list, class_names) -> bool:
    """Whether a lang key is really an entity of the mod.

    `lang/en_us.json` also names variants and states (`entity.iceandfire.alex` is a hippogryph
    colour, `entity.alexsmobs.variant_black` a lobster's), and those have no geometry of their
    own. An entity has to own its skin — matched by name, by a folder of its name, or by a
    renderer class of its own naming it — and on top of that either a class named after it, a
    model named after it, or a skin sitting in an entity folder under its exact name (how a
    data-driven mob such as an Aquaculture fish species appears)."""
    if not skins:
        return False
    linked_skin = "renderer" in skins[0].why
    if skins[0].score < _FOLDER and not linked_skin:
        return False
    named_class = _norm(entity_id) in class_names
    strong_model = bool(models) and models[0].score >= _EXACT
    own_texture = skins[0].why.split("+")[0] == "name" and _entity_ish(skins[0].ref)
    return named_class or strong_model or own_texture or linked_skin


def _size_of(pack: ResourcePack, tex: str, memo: dict) -> Optional[tuple]:
    """(width, height) of a texture in the source stack, memoized per call of jar_mobs."""
    if tex not in memo:
        ns, rel = tex.split(":", 1) if ":" in tex else ("minecraft", tex)
        try:
            data = pack.open_asset(ns, f"textures/{rel}.png")
        except Exception:  # noqa: BLE001 — a broken source must not break the listing
            data = None
        memo[tex] = _png_size(data)
    return memo[tex]


# ---------------------------------------------------------------------------
# the mob list
# ---------------------------------------------------------------------------

GEO_PREFIX = "geo:"
# A model of the *client jar* a mod mob wears instead of one of its own (`vanilla:skeleton`).
VANILLA_PREFIX = "vanilla:"


def _geo_texture_size(pack: ResourcePack, ns: str, rel: str) -> Optional[list]:
    """The texture size a GeckoLib model is laid out for, from its own description."""
    try:
        raw = pack.open_asset(ns, rel)
        data = json.loads(raw.decode("utf-8-sig", "replace")) if raw else None
        geometry = (data or {}).get("minecraft:geometry") or []
        desc = geometry[0].get("description") if geometry else None
        w, h = (desc or {}).get("texture_width"), (desc or {}).get("texture_height")
        return [int(w), int(h)] if w and h else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None


def _model_sources(layers: dict, geo: list, pack: Optional[ResourcePack] = None) -> dict:
    """Every model the mod offers, as ref -> {"name", "label", "texture_size", "pose",
    "layer"}: the main layers `mod_models` extracted plus the GeckoLib files of the mod
    (`geo:<ns>:<rel>`, read by entity_import when baked)."""
    out = {}
    for key, layer in layers.items():
        if layer.get("layer") != "main":
            continue
        name = layer.get("mob") or layer["model"]
        out[key] = {"name": name, "label": _layer_label(layer), "pose": layer.get("pose"),
                    "texture_size": layer.get("texture_size"), "layer": key,
                    "synthetic": bool(layer.get("synthetic")),
                    "cubes": _count_cubes(layer.get("root"))}
    for ns, rel in geo:
        name = posixpath.basename(rel)[: -len(".geo.json")]
        out[f"{GEO_PREFIX}{ns}:{rel}"] = {
            "name": name, "label": f"{name.replace('_', ' ').title()} (GeckoLib)",
            "pose": None, "layer": None, "synthetic": False,
            # a GeckoLib model states the size it is laid out for, which is what tells its
            # skins from the mod's other textures of the same name
            "texture_size": _geo_texture_size(pack, ns, rel) if pack is not None else None}
    return out


ANIM_SUFFIX = ".animation.json"
# Which file holds a model's animations is decided in Java, so the file name is the only
# signal, and bone names cannot stand in for it: mobs of one mod share `head`, `body`, `torso`,
# so a spider's bite would pose a biped's head just as well. A single animation file has
# nothing to be confused with, and is taken whatever it is called.
_ANIM_FALLBACK_FILES = 1

# model ref -> [GeoPose]. A mod jar does not change while the add-on runs, and the biggest
# animation files are megabytes, so the poses are read once per model.
_POSE_MEMO: dict = {}


def _anim_candidates(pack: ResourcePack, ns: str, name: str) -> list:
    """[(ns, rel)] animation files of the mod that could belong to a model called `name`, best
    first. GeckoLib picks the file in Java, so the file name is all there is to go by."""
    files = _pack_assets(pack, (ns,), ANIM_SUFFIX)
    scored = []
    for a_ns, a_rel in files:
        stem = posixpath.basename(a_rel)[: -len(ANIM_SUFFIX)]
        score, _why = _name_score(name, stem)
        if score > 0:
            scored.append((-score, a_rel, a_ns))
    if not scored and len(files) <= _ANIM_FALLBACK_FILES:
        return list(files)
    scored.sort()
    return [(a_ns, a_rel) for _s, a_rel, a_ns in scored]


def model_poses(pack: ResourcePack, model_ref: str, model=None) -> list:
    """The poses a GeckoLib model can be shown in: every animation of the mod's animation file
    for it, each read at one keyframe (`geo_anim`). [] for any other kind of model.

    A GeckoLib model has exactly one animation file (its `GeoModel` names it in Java), so the
    best-named file wins and the rest are not even read — which also keeps the megabyte-sized
    animation files of other mobs out. A file is only accepted when its animations move the
    bones this model actually has, so a loose name match cannot pose the wrong mob."""
    if not model_ref.startswith(GEO_PREFIX):
        return []
    cached = _POSE_MEMO.get(model_ref)
    if cached is not None:
        return cached
    from . import entity_import, geo_anim
    ns, rel = model_ref[len(GEO_PREFIX):].split(":", 1)
    name = posixpath.basename(rel)[: -len(".geo.json")]
    if model is None:
        try:
            model = entity_import._parse_asset(pack, ns, rel, "geo")
        except Exception:  # noqa: BLE001 — a broken model simply has no poses
            model = None
    names = geo_anim.bone_names(model.bones) if model is not None else set()
    out: list = []
    for a_ns, a_rel in _anim_candidates(pack, ns, name):
        try:
            raw = pack.open_asset(a_ns, a_rel)
        except Exception:  # noqa: BLE001
            continue
        out = [p for p in geo_anim.load_poses(raw) if _pose_fits(p, names)]
        if out:
            break
    _POSE_MEMO[model_ref] = out
    return out


# How much of an animation's bones a model must have for the animation to be its own. Mobs of
# one mod share `head`, `body`, `torso`, so an intersection alone means nothing; most of the
# bones matching does. Not all of them: an animation may move a bone a layer model owns.
_ANIM_BONE_COVERAGE = 0.6


def _pose_fits(pose, names: set) -> bool:
    if not names or not pose.bones:
        return True                     # the model could not be read: nothing to check against
    shared = len(set(pose.bones) & names)
    return shared / len(pose.bones) >= _ANIM_BONE_COVERAGE


def _vanilla_sources(index: JarIndex, client_jar: Optional[str],
                     cache_dir: Optional[str]) -> dict:
    """Model descriptors for the vanilla models the mod's classes name (`vanilla:skeleton`).

    A name is only a model once the client jar confirms it built a mob layer, which is what
    drops the generic base classes every renderer mentions (`EntityRenderer`, `EntityModel`)."""
    wanted = {ref for link in index.links for ref in link.get("models") or ()
              if ref.startswith(VANILLA_PREFIX)}
    if not wanted or not client_jar:
        return {}
    from . import jar_models
    layers = jar_models.load_layers(client_jar, cache_dir)
    out = {}
    for ref in sorted(wanted):
        name = ref[len(VANILLA_PREFIX):]
        layer = layers.get(f"{name}#main")
        if layer is None or not jar_models.is_mob_layer(layer):
            continue
        out[ref] = {"name": name, "pose": None, "layer": None, "synthetic": False,
                    "label": f"{jar_models.label_for(name)} (vanilla)",
                    "texture_size": layer.get("texture_size")}
    return out


def _count_cubes(part) -> int:
    """How much geometry a layer holds — the tie-break between models that score the same (a
    mob drawn as a chain of parts gets one model per part, and the head is the one to show)."""
    if not isinstance(part, dict):
        return 0
    return len(part.get("cubes") or ()) + sum(
        _count_cubes(child) for _name, child in part.get("children") or ())


def _layer_label(layer: dict) -> str:
    name = layer.get("mob") or layer["model"]
    label = name.replace("_", " ").title()
    pose = layer.get("pose")
    return f"{label} ({pose.replace('_', ' ')})" if pose else label


def jar_mobs(jar_path: str, pack: ResourcePack, client_jar: Optional[str] = None,
             cache_dir: Optional[str] = None) -> list:
    """The mobs of one mod jar, with their ranked models and skins."""
    layers = mod_models.load_layers(jar_path, client_jar, cache_dir)
    index = load_index(jar_path, layers, cache_dir)
    if not index.entities:
        return []
    namespaces = tuple(n for n in index.namespaces if n != "minecraft") or index.namespaces
    sources = _model_sources(layers, _pack_assets(pack, namespaces, ".geo.json"), pack)
    sources.update(_vanilla_sources(index, client_jar, cache_dir))
    extra = {}
    for key, layer in layers.items():
        if layer.get("layer") != "main":
            extra.setdefault(layer["model"], []).append(key)

    # a model whose name is exactly an entity id belongs to that entity
    ids = [ns_id.split(":", 1)[1] for ns_id in index.entities]
    claimed = {}
    for ref, src in sources.items():
        owner = next((eid for eid in ids if _norm(eid) == _norm(src["name"])), None)
        if owner:
            claimed[ref] = owner

    # textures the pack stack offers for the mod's namespaces (a pack above the mod may add
    # variants of its own), falling back to what the jar itself ships
    textures = [t for t in _mod_textures(pack, namespaces, ids) or list(index.textures)]
    emissive = emissive_textures(index)
    sizes: dict = {}
    out = []
    for ns_id, label in sorted(index.entities.items()):
        ns, entity_id = ns_id.split(":", 1)
        if not _is_mob_id(entity_id):
            continue
        skins = _skin_candidates(entity_id, textures)
        linked_models, linked_textures = _linked_sets(index, entity_id, skins)
        if linked_textures:
            skins = _skin_candidates(entity_id, textures, linked_textures)
        models = _model_candidates(entity_id, sources, linked_models, claimed)
        if not _accept(entity_id, skins, models, index.class_names):
            continue
        size = _size_of(pack, skins[0].ref, sizes)
        models = _by_texture_size(models, sources, size) or models
        if not models:
            continue
        # now that a model is chosen, its texture size says which of the mob's many textures
        # is a skin of it rather than an effect or an item of the mob (an Ice and Fire dragon
        # folder holds its skins next to its breath and its eggs)
        _prefer_skin_size(skins, pack, sources[models[0].ref]["texture_size"], sizes)
        out.append(ModMob(
            id=f"{MOB_PREFIX}{ns}:{entity_id}", ns=ns, entity_id=entity_id, label=label,
            mod_label=index.mod_label, jar=jar_path, models=models, skins=skins,
            extra_layers=extra.get(sources[models[0].ref]["name"], []),
            emissive=emissive))
    return out


def _by_texture_size(models: list, sources: dict, size: Optional[tuple]) -> list:
    """Re-rank by whether the texture size a model declares is the skin's PNG size — the one
    signal left when the names say nothing, and what tells a 32x32 fish model from a 64x64
    one. When nothing matched the mob by name at all, the models of that size ARE the
    candidates (Aquaculture draws 30 species with 6 shared models)."""
    if not size:
        return models
    fitting = [ref for ref, src in sources.items()
               if src["texture_size"] and tuple(src["texture_size"]) == tuple(size)
               and not src.get("synthetic")]
    rank = _by_geometry(sources)
    if not models:
        return sorted((Candidate(ref=ref, label=sources[ref]["label"],
                                 score=_SIZE_MATCH + _pose_score(sources[ref].get("pose")),
                                 why="size") for ref in fitting), key=rank)
    for c in models:
        if c.ref in fitting:
            c.score += _SIZE_MATCH
            c.why = f"{c.why}+size" if c.why else "size"
    models.sort(key=rank)
    return models


def _by_geometry(sources: dict):
    """Sort key for model candidates: score first, then how much geometry the model holds —
    a tie goes to the model with more of it, not to the alphabet."""
    cubes = {ref: src.get("cubes") or 0 for ref, src in sources.items()}
    return lambda c: (-c.score, -cubes.get(c.ref, 0), c.ref)


def _prefer_skin_size(skins: list, pack: ResourcePack, declared, memo: dict) -> None:
    """Re-rank the best skins by whether their PNG is the size the chosen model is laid out
    for. Only the top candidates are read, since each read decompresses a file."""
    if not declared or len(skins) < 2:
        return
    wanted = tuple(declared)
    for c in skins[:_SIZE_CHECKS]:
        size = _size_of(pack, c.ref, memo)
        if size and tuple(size) == wanted:
            c.score += _SIZE_MATCH
            c.why = f"{c.why}+size" if c.why else "size"
    skins.sort(key=lambda c: (-c.score, c.ref))


def _pack_assets(pack: ResourcePack, namespaces, suffix: str, prefixes: tuple = ()) -> list:
    """[(ns, rel)] assets of the given namespaces, from the whole source stack."""
    if not namespaces:
        return []
    wanted = set(namespaces)
    try:
        return [(ns, rel) for ns, rel in pack.list_assets(suffix, prefixes) if ns in wanted]
    except Exception:  # noqa: BLE001 — a broken source must not break the listing
        log.debug("McMax: mod mobs: listing %s failed", suffix, exc_info=True)
        return []


def _mod_textures(pack: ResourcePack, namespaces, ids=()) -> list:
    """Texture ids of the mod's namespaces that could be a mob skin: the whole texture tree
    minus the folders that hold something else and minus the maps of another texture.

    A texture in a `_LOOSE_DIRS` folder is kept anyway when its name starts with an entity id
    of the mod — a mob's accessory sometimes sits among the loose files (Quark keeps the
    forgotten's hat in `textures/misc/`). Those folders are weak, so such a texture is a
    candidate for the mob's layers without ever winning its skin."""
    named = tuple(i for i in ids if len(i) >= 3) or ("\0",)
    out = set()
    for ns, rel in _pack_assets(pack, namespaces, ".png", ("textures/",)):
        parts = rel.split("/")
        if len(parts) > 1 and parts[1] in _NOT_ENTITY_DIRS and not (
                parts[1] in _LOOSE_DIRS and posixpath.basename(rel).startswith(named)):
            continue
        out.add(texture_id(ns, rel))
    return sorted(t for t in out
                  if not (t.endswith(_AUX_SUFFIXES) and t[:-2] in out))


def mobs(pack: ResourcePack, cache_dir: Optional[str] = None) -> list:
    """Every mod mob the loaded sources offer, sorted by label."""
    from . import jar_models
    client_jar = jar_models.find_client_jar(pack)
    out = []
    for jar in mod_models.mod_jars(pack):
        try:
            out += jar_mobs(jar, pack, client_jar, cache_dir)
        except Exception:  # noqa: BLE001 — one bad jar must not break the list
            log.exception("McMax: mod mobs: %s failed", jar)
    out.sort(key=lambda m: (m.mod_label.lower(), m.label.lower()))
    return out


def available_entities(pack: ResourcePack, cache_dir: Optional[str] = None) -> list:
    """[(modmob:<ns>:<id>, label)] for the entity list."""
    return [(m.id, f"{m.label} ({m.mod_label})") for m in mobs(pack, cache_dir)]


def find_mob(pack: ResourcePack, entity_id: str, cache_dir: Optional[str] = None) \
        -> Optional[ModMob]:
    """The ModMob of a `modmob:` id, or None when no loaded mod has it."""
    if not entity_id.startswith(MOB_PREFIX):
        return None
    return next((m for m in mobs(pack, cache_dir) if m.id == entity_id), None)


def label_for(entity_id: str) -> str:
    """A readable name for a `modmob:` id without touching the sources."""
    if entity_id.startswith(MOB_PREFIX):
        entity_id = entity_id[len(MOB_PREFIX):]
    return entity_id.split(":", 1)[-1].replace("_", " ").title()


# ---------------------------------------------------------------------------
# baking
# ---------------------------------------------------------------------------

def imported_model(mob: ModMob, pack: ResourcePack, model_ref: str, skin: Optional[str],
                   cache_dir: Optional[str] = None, pose: Optional[str] = None):
    """The entity_import.ImportedModel of one of a mob's models, or None.

    A GeckoLib reference is parsed from the asset; every other reference is a layer of the mod
    jar, converted through the vanilla layer -> model conversion. When the source does not
    state the texture size (Citadel and legacy models often do not), the skin's own PNG size
    is used, since that is what the UV layout was drawn for. `pose` names one of the model's
    animation poses (`model_poses`) to bend the bones into before baking."""
    from dataclasses import replace
    from . import entity_import, jar_models
    if model_ref.startswith(VANILLA_PREFIX):
        # the mob wears a model of the client jar (Quark's forgotten is a skeleton)
        client_jar = jar_models.find_client_jar(pack)
        if not client_jar:
            return None
        key = f"{model_ref[len(VANILLA_PREFIX):]}#main"
        layer = jar_models.load_layers(client_jar, cache_dir).get(key)
        return jar_models.to_imported_model(layer) if layer is not None else None
    if model_ref.startswith(GEO_PREFIX):
        ns, rel = model_ref[len(GEO_PREFIX):].split(":", 1)
        model = entity_import._parse_asset(pack, ns, rel, "geo")
        if model is not None and pose:
            from . import geo_anim
            found = next((p for p in model_poses(pack, model_ref, model) if p.id == pose), None)
            if found is not None:
                geo_anim.apply_pose(model.bones, found)
        return model
    client_jar = jar_models.find_client_jar(pack)
    layer = mod_models.load_layers(mob.jar, client_jar, cache_dir).get(model_ref)
    if layer is None:
        return None
    model = jar_models.to_imported_model(layer)
    if layer.get("texture_size") is None and skin:
        size = _size_of(pack, skin, {})
        if size:
            model = replace(model, texture_size=(float(size[0]), float(size[1])))
    return model


def bake(mob: ModMob, pack: ResourcePack, cache_dir: Optional[str] = None,
         model_ref: Optional[str] = None, skin: Optional[str] = None, ground=None,
         pose: Optional[str] = None):
    """(BakedGeometry, [RiggedBone]) of a mod mob with the chosen model and skin (its best
    ones by default), or None when the model cannot be read. `ground` places a layer on the
    body's own ground instead of grounding it on its own; `pose` is an animation pose of a
    GeckoLib model."""
    from .entity_import import bake_rigged_model
    ref = model_ref or mob.model
    texture = skin or mob.skin
    if not ref or not texture:
        return None
    model = imported_model(mob, pack, ref, texture, cache_dir, pose)
    if model is None or not model.bones:
        return None
    return bake_rigged_model(model, texture, ground=ground)


def bake_entity(entity_id: str, pack: ResourcePack, cache_dir: Optional[str] = None,
                selection: Optional[dict] = None):
    """bake() for a `modmob:` id. `selection` may name the model ("model"), the skin ("skin")
    and the pose ("pose") to use instead of the mob's best."""
    mob = find_mob(pack, entity_id, cache_dir)
    if mob is None:
        return None
    selection = selection or {}
    model_ref = selection.get("model")
    skin = selection.get("skin")
    if model_ref and model_ref not in {c.ref for c in mob.models}:
        model_ref = None
    if skin and skin not in {c.ref for c in mob.skins}:
        skin = None
    pose = selection.get("pose")
    ref = model_ref or mob.model
    if pose and not (ref and any(p.id == pose for p in model_poses(pack, ref))):
        pose = None
    return bake(mob, pack, cache_dir, model_ref, skin, pose=pose)
