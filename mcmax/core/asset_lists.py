# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""The asset lists of the Add panel (blocks, items, entities), collected from a set of sources.

Pure Python (no bpy): the add-on runs `collect` on a background thread, so reading every source
— including the expensive first look at a mod jar, whose Java model classes are interpreted —
never freezes Blender. A source that cannot be read is skipped and reported in
`AssetLists.problems` instead of breaking the lists.
"""

from __future__ import annotations

import logging
import os
import threading
import zipfile
from dataclasses import dataclass, field
from typing import Optional

from .mc_model import LayeredResourcePack, ResourcePack, open_resource_pack

log = logging.getLogger("mcmax")

# CEM Template Loader entries a 26.1+ client jar already provides under another name, or the
# Block tab draws (see collect_entities).
TEMPLATES_COVERED = frozenset({
    "banner", "bell", "copper_golem_statue", "dragon", "puffer_fish_big", "chest_raft",
    "chest_old_uv", "ender_chest_old_uv", "trapped_chest_old_uv", "iron_golem_destroy_stages"})


@dataclass(frozen=True)
class SourceSet:
    """Everything the asset lists depend on: the vanilla jar, the resource packs (top first),
    the mods, the cache folder and whether mod jars are scanned for mobs."""
    vanilla: str = ""
    packs: tuple = ()
    mods: tuple = ()
    cache_dir: str = ""
    mod_mobs: bool = True

    def signature(self) -> tuple:
        """Changes whenever a source is added, removed, reordered or its file changes."""
        def stamp(path):
            try:
                st = os.stat(path)
                return (path, int(st.st_mtime), st.st_size)
            except OSError:
                return (path, None, None)
        return (stamp(self.vanilla) if self.vanilla else None,
                tuple(stamp(p) for p in self.packs), tuple(stamp(m) for m in self.mods),
                self.cache_dir, self.mod_mobs)


@dataclass(frozen=True)
class SourceInfo:
    """One source of the stack, as Add Many lists it: its path (the key), a label and its
    kind ("vanilla", "pack" or "mod")."""
    key: str
    label: str
    kind: str


@dataclass
class AssetLists:
    blocks: list = field(default_factory=list)      # [(id, label)]
    items: list = field(default_factory=list)
    entities: list = field(default_factory=list)
    problems: list = field(default_factory=list)    # human-readable, one per failure
    sources: list = field(default_factory=list)     # [SourceInfo], top of the stack first
    # "BLOCK" / "ITEM" / "ENTITY" -> {asset id: (source keys that define it)}
    owners: dict = field(default_factory=dict)


def _name(path: str) -> str:
    return os.path.basename(path.rstrip("/\\")) or path


def open_sources(sources: SourceSet, problems: Optional[list] = None
                 ) -> Optional[LayeredResourcePack]:
    """The source stack [*packs, *mods, vanilla] (top wins), or None without any source. A
    source that does not exist or cannot be opened is left out and described in `problems`."""
    opened = open_each(sources, problems)
    return stack_of(opened, sources) if opened else None


# The stack the UI works with, kept open between uses: opening every archive again (the client
# jar's name list alone takes a tenth of a second) on each Add, each click in a constructor and
# each dropdown made the panel lag. Rebuilt when the sources or their files change; the old stack
# is closed then (a closed source opens itself again if someone still holds it).
_SHARED = {"sig": None, "stack": None}
_SHARED_LOCK = threading.Lock()


def shared_stack(sources: SourceSet) -> Optional[LayeredResourcePack]:
    """open_sources for the UI thread, reused while `sources.signature()` stays the same."""
    sig = sources.signature()
    with _SHARED_LOCK:
        if _SHARED["sig"] != sig or _SHARED["stack"] is None:
            old = _SHARED["stack"]
            _SHARED["sig"], _SHARED["stack"] = sig, open_sources(sources)
            if old is not None:
                old.close()
        return _SHARED["stack"]


def release_shared() -> None:
    """Close the shared stack's files (before the cache is cleared, when the add-on stops)."""
    with _SHARED_LOCK:
        old = _SHARED["stack"]
        _SHARED["sig"], _SHARED["stack"] = None, None
    if old is not None:
        old.close()


def stack_of(opened: list, sources: SourceSet) -> LayeredResourcePack:
    """The opened sources as one stack, with the other installed game versions at the bottom
    for the vanilla files the version in use no longer has (core.legacy)."""
    packs = [pack for _info, pack in opened]
    if sources.vanilla:
        from .legacy import LegacyVanillaPack, legacy_jars
        try:
            jars = legacy_jars(sources.vanilla)
        except Exception:  # noqa: BLE001 - older versions are a bonus, never a failure
            log.exception("McMax: older Minecraft versions not read")
            jars = []
        packs.append(LegacyVanillaPack(jars, cache_dir=sources.cache_dir or None))
    return LayeredResourcePack(packs)


def open_each(sources: SourceSet, problems: Optional[list] = None) -> list:
    """[(SourceInfo, ResourcePack)] of the sources that open, top of the stack first."""
    pack_format = None
    if sources.vanilla:
        try:
            from .vanilla import resource_pack_format
            pack_format = resource_pack_format(sources.vanilla)
        except Exception:  # noqa: BLE001 — overlays are optional
            pack_format = None
    stack = []
    entries = ([(p, pack_format, "pack") for p in sources.packs]
               + [(m, pack_format, "mod") for m in sources.mods]
               + ([(sources.vanilla, None, "vanilla")] if sources.vanilla else []))
    for path, fmt, kind in entries:
        if not path:
            continue
        if not os.path.exists(path):
            if problems is not None:
                problems.append(f"{_name(path)}: file not found")
            continue
        if path.lower().endswith((".zip", ".jar")) and not zipfile.is_zipfile(path):
            if problems is not None:
                problems.append(f"{_name(path)}: not a zip archive (damaged download?)")
            continue
        try:
            pack = open_resource_pack(path, cache_dir=sources.cache_dir or None,
                                      pack_format=fmt)
        except Exception as exc:  # noqa: BLE001 — a broken archive must not hide the rest
            log.warning("McMax: could not open %s: %s", path, exc)
            if problems is not None:
                problems.append(f"{_name(path)}: cannot be opened ({exc})")
            continue
        stack.append((SourceInfo(path, _source_label(path, kind), kind), pack))
    return stack


def _source_label(path: str, kind: str) -> str:
    if kind != "vanilla":
        return _name(path)
    try:
        from .vanilla import jar_version
        version = jar_version(path)
    except Exception:  # noqa: BLE001
        version = None
    return f"Minecraft {version}" if version else "Minecraft"


def _entity_owners(eid: str, opened: list, namespaces: dict) -> tuple:
    """The sources an entity of the list comes from: a mod mob's mod (by namespace), an
    imported model's file, else the vanilla jar (built-in entities, jar and dataset mobs)."""
    if eid.startswith("modmob:"):
        ns = eid.split(":")[1]
        return tuple(info.key for info, _p in opened
                     if info.kind != "vanilla" and ns in namespaces[info.key])
    if eid.startswith("import:"):
        _imp, _kind, ns, rel = (eid.split(":", 3) + ["", "", ""])[:4]
        found = []
        for info, pack in opened:
            try:
                if pack.has_asset(ns, rel):
                    found.append(info.key)
            except Exception:  # noqa: BLE001
                pass
        return tuple(found)
    return tuple(info.key for info, _p in opened if info.kind == "vanilla")


def _model_ref(ref, ns: str) -> Optional[str]:
    """An item model reference (`minecraft:item/generated`, `item/handheld`) -> the list id it
    would have (`generated`, `mymod:base_sword`), or None when it is not an item model."""
    if not isinstance(ref, str) or not ref:
        return None
    rns, _, path = ref.rpartition(":")
    rns = rns or "minecraft"
    if not path.startswith("item/"):
        return None
    leaf = path[len("item/"):]
    return leaf if rns == "minecraft" else f"{rns}:{leaf}"


def _has_content(model: dict) -> bool:
    """A model that draws something of its own: textures besides the particle, elements, a
    custom loader, or overrides that pick other models."""
    textures = model.get("textures") or {}
    return bool(set(textures) - {"particle"} or model.get("elements") or model.get("loader")
                or model.get("overrides"))


def without_internal_items(pack: ResourcePack, names, blocks=()) -> list:
    """Item ids minus the models other item models are made of. Before Minecraft 1.21.4 the
    item list is every file of models/item/, and those are among them:

      * override targets (`bow_pulling_0`, `clock_01`, armor trims, `shield_blocking`) — the
        states of another item, unless they pick models of their own — and the hand models
        the item renderer swaps in (`trident_in_hand`, `spyglass_in_hand`);
      * parents that draw nothing themselves (`generated`, `handheld`, `template_banner`,
        `amethyst_bud`), unless a block of that name exists (a builtin chest item);
      * Bedrock geometry a mod keeps among its item models (`dead_king.geo.json`).

    An item definition list (items/, 1.21.4+) contains none of them and passes unchanged."""
    names = list(names)
    blocks = set(blocks)
    models: dict = {}
    for name in names:
        ns, _, leaf = name.rpartition(":")
        try:
            model = pack.load_model(f"{ns or 'minecraft'}:item/{leaf}")
        except Exception:  # noqa: BLE001 - an unreadable model just references nothing
            model = None
        if isinstance(model, dict):
            models[name] = model
    parents, targets = set(), set()
    for name, model in models.items():
        ns = name.rpartition(":")[0] or "minecraft"
        ref = _model_ref(model.get("parent"), ns)
        if ref and ref != name:
            parents.add(ref)
        for override in model.get("overrides") or []:
            ref = _model_ref(override.get("model"), ns) if isinstance(override, dict) else None
            if ref and ref != name:
                targets.add(ref)

    listed = set(names)

    def internal(name: str) -> bool:
        model = models.get(name) or {}
        if "minecraft:geometry" in model or "format_version" in model:
            return True                      # a Bedrock model filed among the item models
        if name.endswith("_in_hand") and name[:-len("_in_hand")] in listed:
            return True                      # the hand model the item renderer swaps in
        if name in targets and not model.get("overrides"):
            return True
        return name in parents and not _has_content(model) and name not in blocks
    return [n for n in names if not internal(n)]


def _labelled(names) -> list:
    return [(n, n.replace("_", " ")) for n in sorted(set(names))]


def collect_entities(pack: ResourcePack, cache_dir: Optional[str], mod_mobs_on: bool = True,
                     problems: Optional[list] = None) -> list:
    """[(entity id, label)] of everything the Entity tab can add from these sources: the
    built-in entities, the client jar's models (26.1+), the mobs of the loaded mods, the
    CEM Template Loader dataset when downloaded, and the pack/mod imports that are not already
    one of those."""
    from . import entity as entity_mod
    problems = problems if problems is not None else []
    specs = entity_mod.list_entities(pack)
    names = [s.id for s in specs]
    labels = {s.id: s.label for s in specs}
    # Vanilla mobs read from the client jar (Minecraft 26.1+), rigged by their vanilla part
    # hierarchy. Extracted once per jar and cached.
    jar_ids, layer_keys, data = set(), set(), None
    try:
        from . import jar_models
        found = jar_models.available_entities(pack, cache_dir)
        names += [eid for eid, _label in found]
        labels.update(found)
        jar_ids = {eid[len(jar_models.JAR_PREFIX):] for eid, _label in found}
        # the dataset's single `boat` / `chest_boat` / `chest_raft` are the jar's per-wood
        # boat/<wood> models
        jar_ids |= {i.split("/")[0] for i in jar_ids if "/" in i}
        if "chest_boat/bamboo" in jar_ids:
            jar_ids.add("chest_raft")
        jar = jar_models.find_client_jar(pack)
        if jar is not None:
            layer_keys = set(jar_models.load_layers(jar, cache_dir))
    except Exception as exc:  # noqa: BLE001 — an unreadable jar must not break the list
        log.exception("McMax: vanilla mob models failed")
        problems.append(f"Vanilla mob models: {exc}")
    # Mobs of the loaded mods: their models come from the mod jar's own geometry (Java layer
    # builders, Citadel-style constructors, Tabula files) or its GeckoLib assets, linked to the
    # mod's entities by core.mod_mobs. Cached per jar like the vanilla extraction.
    mod_mob_models = set()
    if mod_mobs_on:
        try:
            from . import mod_mobs
            found = mod_mobs.available_entities(pack, cache_dir)
            names += [eid for eid, _label in found]
            labels.update(found)
            for mob in mod_mobs.mobs(pack, cache_dir):
                mod_mob_models.update(c.ref for c in mob.models)
        except Exception as exc:  # noqa: BLE001 — an unreadable mod must not break the list
            log.exception("McMax: mod mobs failed")
            problems.append(f"Mobs of mods: {exc}")
    # Vanilla entities (and boat/minecart/end_crystal) from the downloaded CEM Template Loader
    # dataset. Mobs the jar already provides are not listed twice.
    try:
        from . import cem_templates
        data = cem_templates.load_raw(cache_dir) if cache_dir else None
        if data is not None:
            covered = set(jar_ids)
            if jar_ids:
                # With a readable 26.1+ jar the dataset only adds what nothing else draws: its
                # block-entity entries are the built-in entities or Block-tab blocks, its
                # dragon / big pufferfish the jar's own, its `_old_uv` / destroy-stage entries
                # legacy layouts.
                covered |= set(entity_mod.ENTITY_REGISTRY) | TEMPLATES_COVERED
            for eid, label in cem_templates.available_entities(data, pack):
                if eid not in covered:
                    names.append(f"{cem_templates.TEMPLATE_PREFIX}{eid}")
                    labels[names[-1]] = label
    except Exception as exc:  # noqa: BLE001 — a bad dataset must not break the list
        log.exception("McMax: CEM template dataset failed")
        problems.append(f"Vanilla mob model dataset: {exc}")
    # A resource pack's model of a vanilla entity is applied to that entity's own entry, so its
    # separate `import:` entry would only duplicate it.
    try:
        from . import cem_templates, pack_models
        template_ids = {eid for eid, _label in cem_templates.iter_entities(data)} if data else set()
        names = [n for n in names
                 if not pack_models.is_vanilla_model_import(n, layer_keys, template_ids)]
    except Exception:  # noqa: BLE001 — keeping a duplicate is harmless
        log.exception("McMax: pack model filter failed")
    # A GeckoLib model that belongs to a mod mob is offered on that mob's entry (with its
    # skins), so its own `import:` entry would only duplicate it.
    if mod_mob_models:
        names = [n for n in names
                 if not (n.startswith("import:geo:")
                         and "geo:" + n[len("import:geo:"):] in mod_mob_models)]
    return [(n, labels.get(n) or n) for n in names]


def collect(sources: SourceSet) -> AssetLists:
    """All three lists for a set of sources. Never raises. The archives it opened are closed
    again before it returns (on Windows an open file cannot be deleted: the cache could not be
    cleared, a mod jar not replaced)."""
    out = AssetLists()
    opened = open_each(sources, out.problems)
    if not opened:
        return out
    pack = stack_of(opened, sources)
    try:
        return _collect(out, opened, pack, sources)
    finally:
        pack.close()


def _collect(out: AssetLists, opened: list, pack, sources: SourceSet) -> AssetLists:
    out.sources = [info for info, _p in opened]
    for attr, label, fn in (("blocks", "Blocks", pack.list_blockstates),
                            ("items", "Items",
                             lambda: without_internal_items(pack, set(pack.list_items()),
                                                            [b for b, _l in out.blocks]))):
        try:
            setattr(out, attr, _labelled(fn()))
        except Exception as exc:  # noqa: BLE001
            log.exception("McMax: %s list failed", label.lower())
            out.problems.append(f"{label}: {exc}")
    try:
        out.entities = collect_entities(pack, sources.cache_dir or None, sources.mod_mobs,
                                        out.problems)
    except Exception as exc:  # noqa: BLE001
        log.exception("McMax: entity list failed")
        out.problems.append(f"Entities: {exc}")
    try:
        out.owners = _owners(out, opened)
    except Exception as exc:  # noqa: BLE001 - Add Many then just sees no sources
        log.exception("McMax: source ownership failed")
        out.problems.append(f"Sources of the assets: {exc}")
    return out


def _owners(out: AssetLists, opened: list) -> dict:
    """Which sources define each listed asset (Add Many filters by them): a block by its
    blockstate, an item by its model or item definition, an entity by _entity_owners."""
    blocks, items = {}, {}
    for info, pack in opened:
        for b in pack.list_blockstates():
            blocks.setdefault(b, []).append(info.key)
        for i in pack.list_items():
            items.setdefault(i, []).append(info.key)
    namespaces = {}
    for info, pack in opened:
        try:
            namespaces[info.key] = pack.namespaces()
        except Exception:  # noqa: BLE001
            namespaces[info.key] = set()
    return {
        "BLOCK": {b: tuple(blocks.get(b, ())) for b, _l in out.blocks},
        "ITEM": {i: tuple(items.get(i, ())) for i, _l in out.items},
        "ENTITY": {e: _entity_owners(e, opened, namespaces) for e, _l in out.entities},
    }
