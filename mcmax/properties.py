# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Add-on scene properties."""

import bpy
from bpy.props import (
    BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
    IntProperty, PointerProperty, StringProperty,
)
from bpy.types import PropertyGroup


class MCMAX_ModrinthResult(PropertyGroup):
    """A single Modrinth search result for the UIList."""
    slug: StringProperty()
    title: StringProperty()
    description: StringProperty()
    downloads: IntProperty()
    icon_url: StringProperty()                   # project logo shown in the results list
    follows: IntProperty()
    date_created: StringProperty()               # ISO dates — the sort orders read them
    date_modified: StringProperty()


# Everything a result row carries, so a re-sort can copy the rows around.
MR_RESULT_FIELDS = ("slug", "title", "description", "downloads", "icon_url", "follows",
                    "date_created", "date_modified")


class MCMAX_ModPath(PropertyGroup):
    """Path to a mod .jar — a source of mod assets layered over vanilla."""
    path: StringProperty(name="Mod .jar", subtype="FILE_PATH")


class MCMAX_PackPath(PropertyGroup):
    """Path to a resource pack (folder/.zip). Multiple packs stack as layers:
    the top one in the list overrides those below (e.g. a PBR pack over a texture pack)."""
    path: StringProperty(name="Resource Pack", subtype="FILE_PATH")


class MCMAX_BlockName(PropertyGroup):
    """An asset of the Add panel's lists (block, item or entity id, filled by the source scan)."""
    name: StringProperty()
    label: StringProperty()          # shown in the list; the id when empty


def runtime(context):
    """The window manager's runtime lists (MCMAX_Runtime): asset lists and search results,
    derived from the sources and never saved into the .blend."""
    return context.window_manager.mcmax_rt


def _sources_key(context):
    """What the dropdowns and constructors below depend on besides the asset: the whole
    source set (vanilla jar, packs and mods as read, the cache folder, mod mobs on/off), so
    a new vanilla jar or a cache folder that switches packs on rebuilds them too."""
    try:
        from .scan import sources_of
        return sources_of(context)
    except Exception:  # noqa: BLE001 — a key must never break drawing
        return None


def sync_list_index(rt, list_prop: str, index_prop: str, value: str) -> None:
    """Point a runtime list's active row at the asset `value` (typed or picked); a state id
    (`oak_stairs[facing=east]`) points at its block."""
    items = getattr(rt, list_prop)
    index = items.find(value.strip())
    if index < 0 and "[" in value:
        index = items.find(value.split("[", 1)[0].strip())
    if index >= 0 and getattr(rt, index_prop) != index:
        setattr(rt, index_prop, index)


def _pick_from_list(list_prop: str, index_prop: str, id_prop: str):
    """Update callback of a runtime list index: clicking a row selects that asset in the
    scene's settings."""
    def update(self, context):
        items = getattr(self, list_prop)
        index = getattr(self, index_prop)
        props = context.scene.mcmax
        if not 0 <= index < len(items):
            return
        current = getattr(props, id_prop)
        # a typed state id (`campfire[lit=true]`) already points at its block's row: keep it
        if current.split("[", 1)[0].strip() != items[index].name:
            setattr(props, id_prop, items[index].name)
    return update


# CIT state dropdown: a dynamic enum scanned from the active resource packs for the
# current item. The items callback fires on every redraw, so results are cached and only
# recomputed when the item id or the source stack changes. Blender also requires we keep a
# reference to the returned list (otherwise the strings are freed and the UI crashes).
_CIT_DEFAULT = [("__default__", "Default", "The item's own model/texture (no CIT override)")]
_cit_cache = {"key": None, "items": list(_CIT_DEFAULT)}


def _cit_state_items(self, context):
    """Enum items: Default + one entry per CIT state that targets the current item."""
    props = context.scene.mcmax
    key = (props.item_id.strip(), _sources_key(context))
    if _cit_cache["key"] != key:
        _cit_cache["key"] = key
        items = list(_CIT_DEFAULT)
        try:
            from . import operators
            from .core import cit as cit_mod
            pack = operators.build_pack(context)
            if pack is not None and props.item_id.strip():
                for s in cit_mod.list_item_states(pack, props.item_id.strip()):
                    items.append((s.key, s.label, s.detail))
        except Exception:  # noqa: BLE001 — a bad pack must never break the UI enum
            pass
        _cit_cache["items"] = items
    return _cit_cache["items"]


def cit_has_states(context) -> bool:
    """True when the current item has at least one CIT override (drives the UI)."""
    return len(_cit_state_items(None, context)) > 1


# Block-variation dropdown: same idea as CIT but for blocks — one entry per blockstate
# variant / block-entity sub-model, so a multi-state block (create:deployer, blaze_burner)
# adds one chosen variation instead of the whole assembly. Cached like the CIT enum.
_BLOCK_DEFAULT = [("__default__", "Default", "The whole block (default state + all parts)")]
_block_cache = {"key": None, "items": list(_BLOCK_DEFAULT)}


def _block_state_items(self, context):
    """Enum items: Default + one entry per selectable variation of the current block."""
    props = context.scene.mcmax
    key = (props.block_id.strip(), _sources_key(context))
    if _block_cache["key"] != key:
        _block_cache["key"] = key
        items = list(_BLOCK_DEFAULT)
        try:
            from . import operators
            from .core import blockstates as bs_mod
            pack = operators.build_pack(context)
            if pack is not None and props.block_id.strip():
                for v in bs_mod.list_block_variations(props.block_id.strip(), pack):
                    items.append((v.key, v.label, v.detail))
        except Exception:  # noqa: BLE001 — a bad pack must never break the UI enum
            pass
        _block_cache["items"] = items
    return _block_cache["items"]


def block_has_variations(context) -> bool:
    """True when the current block has more than one selectable variation (drives the UI)."""
    return len(_block_state_items(None, context)) > 1


# Entity-variant dropdown: same cached-enum pattern as CIT/block above, for the Entity mode —
# one entry per selectable form of the current entity (an item-frame facing, a painting
# motive). Unlike blocks it has no "Default" sentinel: the first variant IS the default.
_entity_cache = {"key": None, "items": [("__none__", "-", "")]}


def _entity_variant_items(self, context):
    """Enum items: one per variant of the current entity (facing/motive)."""
    props = context.scene.mcmax
    key = (props.entity_id.strip(), _sources_key(context))
    if _entity_cache["key"] != key:
        _entity_cache["key"] = key
        items = []
        try:
            from . import operators
            from .core import entity as entity_mod
            pack = operators.build_pack(context)
            if pack is not None and props.entity_id.strip():
                for v in entity_mod.list_entity_variants(props.entity_id.strip(), pack):
                    items.append((v.key, v.label, v.detail))
        except Exception:  # noqa: BLE001 — a bad pack must never break the UI enum
            pass
        _entity_cache["items"] = items or [("__none__", "-", "")]
    return _entity_cache["items"]


def entity_has_variants(context) -> bool:
    """True when the current entity offers selectable variants (drives the UI)."""
    items = _entity_variant_items(None, context)
    return bool(items) and items[0][0] != "__none__"


def cem_templates_ready(context) -> bool:
    """True when the CEM Template Loader dataset (vanilla mob models) is downloaded."""
    try:
        from .preferences import get_prefs, resolve_cache_dir
        from .core import cem_templates
        return cem_templates.is_downloaded(resolve_cache_dir(get_prefs(context)))
    except Exception:  # noqa: BLE001 — UI predicate must never raise
        return False


def jar_models_ready(context) -> bool:
    """True when the vanilla jar is recent enough (26.1+) to read mob models from directly."""
    try:
        import bpy
        from .preferences import get_prefs
        from .core import jar_models
        path = get_prefs(context).vanilla_path
        return bool(path) and jar_models.supports_jar(bpy.path.abspath(path))
    except Exception:  # noqa: BLE001 — UI predicate must never raise
        return False


# Composite constructor: one row per configuration axis (blockstate property or block-entity
# part). Unlike the flat enum above the axis count is dynamic, so the rows live in a
# CollectionProperty rebuilt when the block/sources change. Each row's dropdown is a per-item
# EnumProperty whose options come from a module cache keyed by axis id (kept alive so Blender
# doesn't free the strings — same requirement as the other dynamic enums).
_axis_options = {}                       # axis_id -> [(id, label, detail), ...]
_constructor_sig = {"key": None}


def _choice_items(self, context):
    return _axis_options.get(self.axis_id) or [("__none__", "-", "")]


def _choice_update(self, _context):
    self.chosen = self.choice


class MCMAX_PartChoice(PropertyGroup):
    """One configuration axis of a composite block (a blockstate property or a part)."""
    axis_id: StringProperty()
    axis_label: StringProperty()
    kind: StringProperty()
    default: StringProperty()
    choice: EnumProperty(name="Choice", items=_choice_items, update=_choice_update)
    # The choice by its id. The dropdown stores a position in options that are rebuilt with
    # the sources (and are not saved at all); this is what a rebuild reads the choice back from.
    chosen: StringProperty()


def rebuild_part_choices(context, force=False):
    """(Re)populate the constructor rows for the current block. No-op if the block/sources/
    grouping are unchanged (unless forced). Safe to call from a property update callback.

    The choices made for this block are kept wherever the axis and the option still exist:
    a rebuild after a new source or a reopened file must not reset the constructor."""
    props = context.scene.mcmax
    block_id = props.block_id.strip()
    sig = (block_id, bool(props.constructor_group_parts), _sources_key(context))
    if not force and _constructor_sig["key"] == sig:
        return
    _constructor_sig["key"] = sig
    kept = ({pc.axis_id: pc.chosen for pc in props.part_choices if pc.chosen}
            if props.constructor_block == block_id else {})
    _axis_options.clear()
    props.part_choices.clear()
    props.constructor_block = block_id
    try:
        from . import operators
        from .core import composite
        pack = operators.build_pack(context)
        if pack is not None and block_id:
            for ax in composite.describe_composite(block_id, pack,
                                                   group=props.constructor_group_parts):
                # cache options BEFORE adding the row so assigning `choice` resolves
                _axis_options[ax.id] = [(o.id, o.label, o.detail) for o in ax.options]
                row = props.part_choices.add()
                row.axis_id = ax.id
                row.axis_label = ax.label
                row.kind = ax.kind
                row.default = ax.default
                wanted = kept.get(ax.id, ax.default)
                row.choice = wanted if any(o.id == wanted for o in ax.options) else ax.default
    except Exception:  # noqa: BLE001 — a bad pack must never break the UI
        import logging
        logging.getLogger("mcmax").exception("McMax: constructor rows failed")


# Mob variation constructor (Entity mode, vanilla jar mobs): one row per axis of
# core.mob_variants. Axes depend on the choices — another model brings other texture slots —
# so every change re-runs the configuration and rebuilds the rows, keeping the choices of the
# axes that still exist. Options are cached per axis id like the block constructor's.
_mob_axis_options = {}                   # axis_id -> [(id, label, detail), ...]
_mob_state = {"key": None, "busy": False, "context": set(), "biomes": []}
_MOB_CONTEXT_KEYS = ("seed", "biome", "height", "name")
_MOB_DEFAULT_BIOME = "plains"


def _mob_choice_items(self, context):
    return _mob_axis_options.get(self.axis_id) or [("__none__", "-", "")]


def _mob_choice_update(self, context):
    rebuild_mob_choices(context, force=True)


class MCMAX_MobChoice(PropertyGroup):
    """One variation axis of a mob (model, skin, age or one texture)."""
    axis_id: StringProperty()
    axis_label: StringProperty()
    kind: StringProperty()
    default: StringProperty()
    choice: EnumProperty(name="Choice", items=_mob_choice_items, update=_mob_choice_update)


def is_variable_mob(props) -> bool:
    """True for entities a mob variation constructor handles: vanilla jar mobs
    (core.mob_variants) and the mobs of a loaded mod (core.mod_variants)."""
    return props.entity_id.strip().startswith(("jarmodel:", "modmob:"))


def _mob_configure(entity_id: str):
    """The configure_entity of the constructor that owns this entity id."""
    if entity_id.startswith("modmob:"):
        from .core import mod_variants
        return mod_variants.configure_entity
    from .core import mob_variants
    return mob_variants.configure_entity


def mob_selection(props) -> dict:
    """The constructor rows and the context fields as a core.mob_variants selection."""
    selection = {row.axis_id: row.choice for row in props.mob_choices}
    selection.update(seed=str(props.mob_seed), biome=props.mob_biome.strip(),
                     height=str(props.mob_height), name=props.mob_name.strip())
    return selection


def rebuild_mob_choices(context, force=False):
    """(Re)build the mob constructor rows for the current entity and sources. No-op when
    nothing changed (unless forced) or while a batch of choices is being applied."""
    if _mob_state["busy"]:
        return
    props = context.scene.mcmax
    entity_id = props.entity_id.strip()
    key = (entity_id, _sources_key(context))
    if not force and _mob_state["key"] == key:
        return
    selection = mob_selection(props)
    if _mob_state["key"] is None or _mob_state["key"][0] != entity_id:
        selection = {k: v for k, v in selection.items() if k in _MOB_CONTEXT_KEYS}
    _mob_state["key"] = key
    _mob_state["busy"] = True
    try:
        axes = []
        fields, biomes = set(), []
        if is_variable_mob(props):
            from . import operators
            from .preferences import get_prefs, resolve_cache_dir
            pack = operators.build_pack(context)
            if pack is not None:
                cfg = _mob_configure(entity_id)(pack, entity_id, selection,
                                                resolve_cache_dir(get_prefs(context)))
                if cfg is not None:
                    axes, fields, biomes = cfg.axes, set(cfg.context), list(cfg.biomes)
        _mob_state["context"], _mob_state["biomes"] = fields, biomes
        props.mob_choices.clear()
        _mob_axis_options.clear()
        for ax in axes:
            # cache options BEFORE adding the row so assigning `choice` resolves
            _mob_axis_options[ax.id] = [(o.id, o.label, o.detail) for o in ax.options]
            row = props.mob_choices.add()
            row.axis_id = ax.id
            row.axis_label = ax.label
            row.kind = ax.kind
            row.default = ax.default
            wanted = selection.get(ax.id, ax.default)
            row.choice = wanted if any(o.id == wanted for o in ax.options) else ax.default
    except Exception:  # noqa: BLE001 — a bad pack must never break the UI
        import logging
        logging.getLogger("mcmax").exception("McMax: mob variations failed")
    finally:
        _mob_state["busy"] = False


def apply_mob_choices(context, changes: dict, seed=None):
    """Set several rows (and optionally the seed) at once, then rebuild a single time."""
    props = context.scene.mcmax
    _mob_state["busy"] = True
    try:
        for row in props.mob_choices:
            if row.axis_id in changes:
                try:
                    row.choice = changes[row.axis_id]
                except TypeError:
                    pass       # the option is not valid for this axis any more
        if seed is not None:
            props.mob_seed = seed
    finally:
        _mob_state["busy"] = False
    rebuild_mob_choices(context, force=True)


def mob_context_fields():
    """The context fields that change what the mob's Auto options pick ("seed", "biome",
    "height", "name"), or None before its variations were built this session (show all)."""
    return None if _mob_state["key"] is None else _mob_state["context"]


def biome_label(biome: str) -> str:
    """`lush_caves` -> `Lush Caves`, `biomesoplenty:bayou` -> `Bayou (biomesoplenty)`."""
    ns, _, name = biome.rpartition(":")
    label = name.replace("_", " ").title()
    return f"{label} ({ns})" if ns else label


def _mob_biome_ids(props) -> list:
    """Biome dropdown ids: the default, the biomes the mob's rules name, the current value."""
    from .core.mob_variants import biome_id
    current = biome_id(props.mob_biome) or _MOB_DEFAULT_BIOME
    ids = [_MOB_DEFAULT_BIOME] + sorted(_mob_state["biomes"], key=biome_label) + [current]
    return list(dict.fromkeys(ids))


_mob_biome_enum = []                     # keeps the dropdown strings alive (see _cit_cache)


def _mob_biome_items(self, context):
    ruled = set(_mob_state["biomes"])
    items = []
    for i, biome in enumerate(_mob_biome_ids(self)):
        if biome in ruled:
            detail = "The pack has variants for this biome"
        elif biome == _MOB_DEFAULT_BIOME:
            detail = "A biome without special variants"
        else:
            detail = ""
        items.append((biome, biome_label(biome), detail, "NONE", i))
    _mob_biome_enum[:] = items
    return _mob_biome_enum


def _get_mob_biome(self):
    from .core.mob_variants import biome_id
    ids = _mob_biome_ids(self)
    current = biome_id(self.mob_biome) or _MOB_DEFAULT_BIOME
    return ids.index(current) if current in ids else 0


def _set_mob_biome(self, value):
    ids = _mob_biome_ids(self)
    if 0 <= value < len(ids) and ids[value] != self.mob_biome:
        self.mob_biome = ids[value]


def _mob_context_update(self, context):
    rebuild_mob_choices(context, force=True)


def _asset_suggestions(context, kind, list_prop, current, edit_text):
    """Suggestions of an asset id field: the assets of its list that the source filter shows,
    those whose label or id has the typed text ("oak stairs" finds oak_stairs too). Opened on
    the current value, the field suggests every shown asset, as the list does."""
    from . import scan
    shown = scan.source_filter(context)
    owned = scan.owners(kind) if shown is not None else {}
    needle = "" if edit_text == current else edit_text.strip().lower().replace("_", " ")
    found = []
    for it in getattr(runtime(context), list_prop):
        if shown is not None and shown.isdisjoint(owned.get(it.name, ())):
            continue
        if needle and needle not in f"{it.label} {it.name}".lower().replace("_", " "):
            continue
        # The label goes beside the id unless it only spells the id with spaces.
        plain = not it.label or it.label == it.name.replace("_", " ")
        found.append(it.name if plain else (it.name, it.label))
    return found


def _block_id_search(self, context, edit_text):
    return _asset_suggestions(context, "BLOCK", "block_list", self.block_id, edit_text)


def _item_id_search(self, context, edit_text):
    return _asset_suggestions(context, "ITEM", "item_list", self.item_id, edit_text)


def _entity_id_search(self, context, edit_text):
    return _asset_suggestions(context, "ENTITY", "entity_list", self.entity_id, edit_text)


def _entity_id_update(self, context):
    sync_list_index(runtime(context), "entity_list", "entity_index", self.entity_id)
    rebuild_mob_choices(context)


def _item_id_update(self, context):
    sync_list_index(runtime(context), "item_list", "item_index", self.item_id)


def _block_id_update(self, context):
    sync_list_index(runtime(context), "block_list", "block_index", self.block_id)
    if getattr(self, "use_constructor", False):
        rebuild_part_choices(context)


def _use_constructor_update(self, context):
    """Force a rebuild when the constructor is turned on or its grouping option changes."""
    if self.use_constructor:
        rebuild_part_choices(context, force=True)


def _pixel_geometry_update(self, _context):
    """Subdividing and removing alpha faces together imply the UV inset: without it a pixel
    face's UV still touches its neighbours, and a single opaque pixel next door would keep a
    fully transparent face alive."""
    if self.pixel_subdivide and self.remove_alpha_faces:
        self.scale_uv_faces = True


# Animated-texture probe for the alpha-face cleanup: a frame where a pixel is transparent says
# nothing about the frames around it, so the cleanup is not offered for an animated texture at
# all. The test is the frame count of the texture itself, not the "Animate textures" checkbox —
# playback is a rendering choice, the frames are what the geometry would be cut against.
# Resolving an asset's texture costs a model lookup, so the answer is cached and only redone
# when the asset or the source stack changes, like the dynamic enums above.
_anim_cache = {"key": None, "animated": False}
_ANIM_ID_PROP = {"BLOCK": "block_id", "ITEM": "item_id", "ENTITY": "entity_id"}


def _probe_animated(context, kind: str, asset_id: str) -> bool:
    """True when the texture that stands for this asset holds more than one frame. Unknown
    (False) without sources, which is safe: the mesh builder's per-material check still
    protects the animated textures themselves."""
    if not asset_id:
        return False
    try:
        from . import icons
        from .core.asset_icons import texture_frames
        textures = icons.asset_textures(context)
        if textures is None:
            return False
        return texture_frames(textures.pack, textures.texture(kind, asset_id) or "") > 1
    except Exception:  # noqa: BLE001 — a UI predicate must never raise
        return False


def asset_is_animated(context) -> bool:
    """True when the asset the panel is about has an animated texture (drives the UI, and
    switches the alpha-face cleanup off in mesh_cleanup)."""
    props = context.scene.mcmax
    kind = props.add_mode
    asset_id = getattr(props, _ANIM_ID_PROP.get(kind, "block_id")).strip()
    key = (kind, asset_id, _sources_key(context))
    if _anim_cache["key"] != key:
        _anim_cache["key"] = key
        _anim_cache["animated"] = _probe_animated(context, kind, asset_id)
    return _anim_cache["animated"]


def mesh_cleanup(context, per_asset: bool = False):
    """The panel's geometry checkboxes as a core.blender_mesh.MeshCleanup.

    Two dependencies the panel also draws are resolved here, so the options that run are
    exactly the ones shown: alpha removal is dropped for an animated asset, and the UV inset
    is forced on when subdivision and alpha removal run together (see _pixel_geometry_update)
    but ignored entirely without subdivision — insetting a whole block face would only shrink
    its texture. The mesh builder additionally skips alpha removal per material, which is what
    catches an asset whose other textures are animated.
    """
    from .core.blender_mesh import MeshCleanup
    props = context.scene.mcmax
    subdivide = props.pixel_subdivide
    # per_asset: options for any asset (Add many), not the one the panel shows; the mesh
    # builder's per-material check keeps animated textures safe
    alpha = props.remove_alpha_faces and (per_asset or not asset_is_animated(context))
    return MeshCleanup(
        remove_double_faces=props.remove_double_faces,
        subdivide_pixels=subdivide,
        scale_uv=subdivide and (props.scale_uv_faces or alpha),
        uv_scale=props.uv_face_scale,
        remove_alpha_faces=alpha,
        alpha_threshold=props.alpha_face_threshold,
    )


def _mr_sort_update(self, context):
    """Re-order the results already on screen (the next search asks the site for this order).
    The selected project keeps its selection wherever it lands."""
    from types import SimpleNamespace
    from .core.modrinth import sort_projects
    rt = runtime(context)
    rows = [SimpleNamespace(**{f: getattr(r, f) for f in MR_RESULT_FIELDS})
            for r in rt.mr_results]
    if not rows:
        return
    chosen = rows[rt.mr_index] if 0 <= rt.mr_index < len(rows) else None
    rows = sort_projects(rows, self.mr_sort)
    rt.mr_results.clear()
    for row in rows:
        item = rt.mr_results.add()
        for f in MR_RESULT_FIELDS:
            setattr(item, f, getattr(row, f))
    rt.mr_index = rows.index(chosen) if chosen is not None else 0


# Biome tint presets: a dynamic enum of every biome of the source stack (core.tints). Each item
# has a stable number (a hash of the biome id), so the stored choice keeps pointing at the same
# biome when the list changes. Picking one writes its colors; editing a color afterwards turns
# the choice into "Custom".
def _tint_number(biome_id: str) -> int:
    import zlib
    return (zlib.crc32(biome_id.encode("utf-8")) & 0x3FFFFFFF) + 1


_TINT_CUSTOM = ("CUSTOM", "Custom", "Colors set by hand", "NONE", 0)
_TINT_DEFAULT_ID = "minecraft:plains"
_TINT_DEFAULT_NUMBER = _tint_number(_TINT_DEFAULT_ID)
_TINT_KINDS = ("grass", "foliage", "dry_foliage", "water")


def _plains_defaults() -> dict:
    from .core import tints
    return tints.PLAINS.colors()


_TINT_DEFAULTS = _plains_defaults()
_tint_cache = {"key": None, "items": [_TINT_CUSTOM], "presets": {}}
_tint_applying = [False]


def _tint_presets(context) -> dict:
    """{biome id: BiomePreset} of the current sources (cached with the enum items)."""
    _tint_biome_items(None, context)
    return _tint_cache["presets"]


def _tint_biome_items(self, context):
    """Enum items: Custom, the vanilla biomes, then (after a separator) the mods' biomes."""
    key = _sources_key(context)
    if _tint_cache["key"] != key:
        _tint_cache["key"] = key
        presets = []
        try:
            from . import operators
            from .core import tints
            presets = tints.biome_presets(operators.build_pack(context))
        except Exception:  # noqa: BLE001 — a bad pack must never break the UI enum
            pass
        if not presets:
            from .core import tints
            presets = [tints.PLAINS]
        items = [_TINT_CUSTOM]
        vanilla_done = False
        for p in presets:
            if not p.id.startswith("minecraft:") and not vanilla_done:
                vanilla_done = True
                items.append(None)
            items.append((p.id, p.label,
                          f"{p.id}: grass #{p.grass:06X}, foliage #{p.foliage:06X}, "
                          f"dry foliage #{p.dry_foliage:06X}, water #{p.water:06X}",
                          "NONE", _tint_number(p.id)))
        _tint_cache["items"] = items
        _tint_cache["presets"] = {p.id: p for p in presets}
    return _tint_cache["items"]


def _tint_biome_update(self, context):
    preset = _tint_presets(context).get(self.tint_biome)
    if preset is None:
        return
    colors = preset.colors()
    _tint_applying[0] = True
    try:
        for kind in _TINT_KINDS:
            setattr(self, "tint_" + kind, colors[kind])
    finally:
        _tint_applying[0] = False


def _tint_color_update(self, context):
    """A color edited by hand: the colors no longer are the chosen biome's -> Custom."""
    if _tint_applying[0] or self.tint_biome == "CUSTOM":
        return
    preset = _tint_presets(context).get(self.tint_biome)
    if preset is None:
        return
    colors = preset.colors()
    if any(abs(a - b) > 1e-4 for kind in _TINT_KINDS
           for a, b in zip(getattr(self, "tint_" + kind), colors[kind])):
        self.tint_biome = "CUSTOM"


def tint_colors(props) -> dict:
    """{tint kind: sRGB floats} of the panel, for blender_mesh.add_block / add_entity."""
    return {kind: tuple(getattr(props, "tint_" + kind)) for kind in _TINT_KINDS}


class MCMAX_Props(PropertyGroup):
    add_mode: EnumProperty(
        name="Add",
        description="What kind of asset the Add panel builds",
        items=[
            ("BLOCK", "Block", "Add a block (blockstate / model)", "MESH_CUBE", 0),
            ("ITEM", "Item", "Add an item (extruded 2D texture or its model)",
             "OBJECT_DATA", 1),
            ("ENTITY", "Entity", "Add an entity: a mob (rigged) or an object (item frame, "
             "painting, boat...)", "EMPTY_AXIS", 2),
        ],
        default="BLOCK",
    )
    block_id: StringProperty(
        name="Block",
        description=("Block state id (glass, oak_stairs[facing=east]) "
                     "or a direct model path (block/stone, minecraft:block/oak_planks)"),
        default="glass",
        update=_block_id_update,
        search=_block_id_search,
    )
    item_id: StringProperty(
        name="Item",
        description=("Item id (apple, diamond_sword, create:wrench). A 2D item is extruded "
                     "pixel-by-pixel; an item with a model uses that model"),
        default="apple",
        update=_item_id_update,
        search=_item_id_search,
    )
    # Resource-pack layers: the top one overrides those below (textures/PBR maps), then
    # mods, then vanilla. Empty — pure vanilla.
    pack_paths: CollectionProperty(type=MCMAX_PackPath)
    pack_index: IntProperty(default=0)
    # The hidden source (extras.py): read under the resource packs once it is found and on.
    use_extras: BoolProperty(
        name="McMax Extras",
        description="Use the McMax Extras source",
        default=False,
    )
    include_parts: BoolProperty(
        name="Include parts",
        description=("Add the block-entity parts of mod machines, placed by the mod's own "
                     "renderer where it can be run (Create and its add-ons), else the "
                     "sub-models of the block's folder as they are"),
        default=True,
    )
    use_pbr: BoolProperty(
        name="PBR materials",
        description="Hook up PBR maps from packs by suffix (_n normals, _s LabPBR specular: "
                    "roughness/metallic/emission). Turn off if a pack is not LabPBR",
        default=True,
    )
    animate_textures: BoolProperty(
        name="Animate textures",
        description="Play animated textures (.mcmeta: water, lava, fire...). Off shows the "
                    "first frame only (still fixes the squashed-strip look)",
        default=True,
    )
    remove_double_faces: BoolProperty(
        name="Remove double faces",
        description="Clean up duplicate coincident faces on import, such as the two opposite "
                    "faces of a zero-thickness Blockbench cube (edge split + merge by distance, "
                    "as MiBlend's Remove Double Faces). Parts and rig bones are never merged "
                    "together",
        default=True,
    )
    # --- pixel geometry: subdivide -> inset UVs -> drop transparent faces, in that order ---
    pixel_subdivide: BoolProperty(
        name="Subdivide by pixels",
        description="Cut every face along its texture's pixel grid, so one face covers one "
                    "texture pixel. The base for a pixel-exact alpha cleanup, and what makes "
                    "per-pixel edits (displacement, deletions) possible at all. Uncapped: a "
                    "high-resolution pack gives one face per pixel of it too",
        default=False,
        update=_pixel_geometry_update,
    )
    scale_uv_faces: BoolProperty(
        name="Scale UV faces",
        description="Shrink each face's UVs towards its own centre (MCprep's Scale UV Faces), "
                    "pulling them inside their pixel: no bleeding from neighbouring pixels "
                    "through filtering or mip-maps. Needs subdivision, and is applied "
                    "automatically when alpha faces are removed from a subdivided mesh",
        default=False,
    )
    uv_face_scale: FloatProperty(
        name="UV scale",
        description="How much of its pixel a face's UV keeps. 1.0 is the full pixel (no "
                    "inset), 0.75 leaves an eighth of a pixel free on every side",
        default=0.75,
        min=0.01,
        max=1.0,
        subtype="FACTOR",
    )
    remove_alpha_faces: BoolProperty(
        name="Remove alpha faces",
        description="Delete faces that show nothing: every texture pixel under the face is "
                    "more transparent than the threshold. Without subdivision only whole "
                    "faces that are transparent end to end go. Not available for an animated "
                    "texture, where a pixel transparent in one frame is drawn in the next",
        default=False,
        update=_pixel_geometry_update,
    )
    alpha_face_threshold: FloatProperty(
        name="Alpha threshold",
        description="A pixel counts as visible from this alpha up. A face goes when none of "
                    "its pixels reaches it — over all its textures and all animation frames",
        default=0.1,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )
    mark_asset: BoolProperty(
        name="Mark as asset",
        description="Mark an added asset for the Asset Browser, with a rendered preview, so it "
                    "can be dragged in from there (save the file into an asset library to "
                    "reuse it in other files)",
        default=False,
    )
    batch_group: EnumProperty(
        name="Group",
        description="Add Many: which assets of the enabled sources to add - all of them, or "
                    "the ones whose name has a word (stairs, leaves, ore...). The words are "
                    "collected from the assets themselves, most common first",
        items=lambda self, context: _batch_group_items(context),
    )
    batch_filter: StringProperty(
        name="Search",
        description="Add Many: optionally, only the assets whose id or name also contains this",
        default="",
    )
    batch_block_items: BoolProperty(
        name="Block items",
        description="Add Many in the Item tab: also add the items of blocks (they look like the "
                    "block itself); off adds only the items that are not blocks",
        default=False,
    )
    show_batch: BoolProperty(name="Add Many", description="Show the batch options",
                             default=False)
    pack_textures: BoolProperty(
        name="Pack textures",
        description="Pack the textures of an added asset into the .blend. Otherwise they are "
                    "linked from the add-on's cache folder: smaller files, but the scene loses "
                    "its textures when the cache is cleared or the file is opened elsewhere",
        default=False,
    )
    use_rig: BoolProperty(
        name="Auto-rig (armature)",
        description="Build a Blender armature and skin the mesh to it: for mobs from the bone "
                    "hierarchy they ship (OptiFine CEM, GeckoLib, the vanilla CEM-template set), "
                    "for mod machines from the joints their renderer moves (Create's arm, press "
                    "head, turning shafts). No effect on entities and blocks without moving parts",
        default=True,
    )
    use_variation: BoolProperty(
        name="All variations",
        description="Show a flat list of every variation (each blockstate variant and each "
                    "block-entity part) and add a single one instead of the whole assembly. "
                    "For per-part configuration use the composite constructor instead",
        default=False,
    )
    block_state: EnumProperty(
        name="Variation",
        description="Which variation of the block to add (a blockstate variant or a single "
                    "block-entity sub-model). Options come from the block's blockstate/parts",
        items=_block_state_items,
    )
    use_constructor: BoolProperty(
        name="Composite constructor",
        description="Configure each part of a multi-part block independently (facing, which "
                    "hand pose, drop the pole...) and add the chosen combination. Rows below "
                    "update automatically for the current block",
        default=False,
        update=_use_constructor_update,
    )
    constructor_group_parts: BoolProperty(
        name="Group parts",
        description="Fold block-entity sub-models that share a name (hand_pointing / "
                    "hand_punching -> one 'Hand' axis). Turn off for one axis per file",
        default=True,
        update=_use_constructor_update,
    )
    # The block the constructor rows were built for (their choices are kept for it alone).
    constructor_block: StringProperty(options={"HIDDEN"})
    constructor_preset: StringProperty(
        name="Config",
        description="Serialized constructor selection. Copy it to save the current setup, "
                    "paste one and Apply to restore it (also survives in the .blend)",
        default="",
    )
    use_cit: BoolProperty(
        name="CIT",
        description="OptiFine Custom Item Textures: swap an item's model/texture based on "
                    "extra properties (custom name, NBT, damage...). Pick a state below",
        default=False,
    )
    cit_state: EnumProperty(
        name="State",
        description="Which CIT state (alternate texture/model) of the item to add. "
                    "States come from the active resource packs' optifine/cit files",
        items=_cit_state_items,
    )
    # Biome tint: the four biome colors the game multiplies tinted faces by. Which one a face
    # takes (or a fixed color: spruce/birch leaves, lily pad, redstone...) is the game's logic
    # per block and tintindex (core.tints). A biome preset fills all four; each stays editable.
    show_tints: BoolProperty(
        name="Biome Tint",
        description="Show the biome tint colors",
        default=False,
    )
    tint_biome: EnumProperty(
        name="Biome",
        description=("Fill the tint colors with a biome's grass, foliage, dry foliage and water "
                     "colors, as the game computes them (biome data of the game/mod jars and "
                     "the packs' colormaps). The colors stay editable"),
        items=_tint_biome_items,
        default=_TINT_DEFAULT_NUMBER,
        update=_tint_biome_update,
    )
    tint_grass: FloatVectorProperty(
        name="Grass",
        description=("Grass color: grass block, short/tall grass, ferns, bushes, sugar cane, "
                     "pink petals and wildflowers stems"),
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=_TINT_DEFAULTS["grass"],
        update=_tint_color_update,
    )
    tint_foliage: FloatVectorProperty(
        name="Foliage",
        description=("Foliage color: oak, jungle, acacia, dark oak and mangrove leaves, vines. "
                     "Spruce and birch leaves have fixed colors"),
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=_TINT_DEFAULTS["foliage"],
        update=_tint_color_update,
    )
    tint_dry_foliage: FloatVectorProperty(
        name="Dry Foliage",
        description="Dry foliage color: leaf litter",
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=_TINT_DEFAULTS["dry_foliage"],
        update=_tint_color_update,
    )
    tint_water: FloatVectorProperty(
        name="Water",
        description=("Water color: water in a cauldron (the water block itself is drawn by the "
                     "fluid renderer, it has no model)"),
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=_TINT_DEFAULTS["water"],
        update=_tint_color_update,
    )
    # --- entities (non-mob) ---
    entity_id: StringProperty(
        name="Entity",
        description="Entity id: a mob from the vanilla jar or a pack/mod model, or a non-mob "
                    "entity (item_frame, painting)",
        default="item_frame",
        update=_entity_id_update,
        search=_entity_id_search,
    )
    entity_variant: EnumProperty(
        name="Variant",
        description="Which form of the entity to add (an item-frame facing, a painting "
                    "motive). Options come from the entity and the active sources",
        items=_entity_variant_items,
    )
    # Mob variation constructor rows (rebuilt by rebuild_mob_choices) and the context the Auto
    # options assume.
    mob_choices: CollectionProperty(type=MCMAX_MobChoice)
    mob_seed: IntProperty(
        name="Seed",
        description="The mob's random value: Auto options pick what the game would for an "
                    "entity with this seed in the context below",
        default=0,
        min=0,
        update=_mob_context_update,
    )
    mob_biome: StringProperty(
        name="Biome",
        description="Biome Auto options assume (resource packs pick variants by biome: "
                    "swamp, lush_caves, deep_dark...)",
        default="plains",
        update=_mob_context_update,
    )
    mob_biome_pick: EnumProperty(
        name="Biome",
        description="Biome Auto options assume: the biomes the loaded packs have variants for "
                    "(swamp, lush caves, deep dark...) and a biome without special variants",
        items=_mob_biome_items,
        get=_get_mob_biome,
        set=_set_mob_biome,
    )
    mob_height: IntProperty(
        name="Height",
        description="Height (Y) Auto options assume (cave variants appear below the surface)",
        default=64,
        update=_mob_context_update,
    )
    mob_name: StringProperty(
        name="Name",
        description="Name tag Auto options assume (packs have named variants)",
        default="",
        update=_mob_context_update,
    )

    # Composite constructor rows (rebuilt per block by rebuild_part_choices).
    part_choices: CollectionProperty(type=MCMAX_PartChoice)

    # --- mods (asset sources layered over vanilla) ---
    mod_paths: CollectionProperty(type=MCMAX_ModPath)
    mod_index: IntProperty(default=0)

    # --- online source (Modrinth) ---
    mr_query: StringProperty(
        name="Search",
        description="Search query",
        default="",
    )
    mr_sort: EnumProperty(
        name="Sort",
        description="How to order the results. Modrinth is asked for this order, so it also "
                    "decides which projects the result page holds; changing it re-orders the "
                    "page already found",
        items=[
            ("downloads", "Downloads", "Most downloaded first"),
            ("relevance", "Relevance", "Best match for the search query (the site's own order)"),
            ("follows", "Followers", "Most followed first"),
            ("updated", "Updated", "Most recently updated first"),
            ("newest", "Newest", "Newest project first"),
            ("name", "Name (A-Z)", "Alphabetical (Modrinth has no name order — it ranks by "
                                   "relevance, and the page is then ordered by name)"),
        ],
        default="downloads",
        update=_mr_sort_update,
    )
    mr_project_type: EnumProperty(
        name="Type",
        description="What to search for",
        items=[
            ("resourcepack", "Resource Pack", "Resource packs (textures)"),
            ("mod", "Mod", "Mods (blocks/assets)"),
        ],
        default="resourcepack",
    )
    mr_use_mc_filter: BoolProperty(
        name="Match MC version",
        description="Only show and download files made for the Minecraft version of the "
                    "vanilla jar set in Preferences",
        default=False,
    )
    mr_import: StringProperty(
        name="Link",
        description=("Modrinth link or project slug for a direct import: "
                     "https://modrinth.com/resourcepack/faithful-32x"),
        default="",
    )


def _redraw_lists(_self, context):
    from . import scan
    scan.redraw(context)


class MCMAX_BatchSource(PropertyGroup):
    """A source of the stack in the source filter: on, the asset lists show the assets it
    defines and Add Many adds them."""
    key: StringProperty()            # the source's path
    label: StringProperty()
    kind: StringProperty()           # vanilla | pack | mod
    enabled: BoolProperty(name="Show",
                          description="Show the assets this source defines in the list "
                                      "(Add Many adds them too)",
                          default=True, update=_redraw_lists)


_BATCH_ALL = ("__all__", "All", "Every asset of the enabled sources", "NONE", 0)
_batch_group_cache = {"key": None, "items": [_BATCH_ALL]}
_BATCH_GROUPS = 60


def batch_tokens(asset_id: str) -> set:
    """The words of an asset's name (`create:andesite_casing` -> andesite, casing)."""
    leaf = asset_id.rpartition(":")[2].rsplit("/", 1)[-1]
    return {t for t in leaf.split("_") if len(t) > 1 and not t.isdigit()}


def _batch_group_items(context):
    """The Group dropdown: All, then the words most assets of the enabled sources share."""
    from .operators import batch_candidates
    from . import scan
    props = context.scene.mcmax
    rt = context.window_manager.mcmax_rt
    key = (props.add_mode, tuple((s.key, s.enabled) for s in rt.batch_sources),
           props.batch_block_items, scan._state["applied"])
    if _batch_group_cache["key"] != key:
        _batch_group_cache["key"] = key
        counts: dict = {}
        for asset_id in batch_candidates(context, props.add_mode):
            for token in batch_tokens(asset_id):
                counts[token] = counts.get(token, 0) + 1
        common = sorted((t for t, n in counts.items() if n > 1), key=lambda t: (-counts[t], t))
        items = [_BATCH_ALL]
        for t in sorted(common[:_BATCH_GROUPS]):
            items.append((t, f"{t.title()} ({counts[t]})", f"Assets whose name has '{t}'",
                          "NONE", _tint_number(t)))
        _batch_group_cache["items"] = items
    return _batch_group_cache["items"]


class MCMAX_Runtime(PropertyGroup):
    """Lists derived from the sources (filled by the source scan) and the Modrinth search
    results. Lives on the window manager: never saved into the .blend, rebuilt on load."""
    block_list: CollectionProperty(type=MCMAX_BlockName)
    block_index: IntProperty(default=0,
                             update=_pick_from_list("block_list", "block_index", "block_id"))
    item_list: CollectionProperty(type=MCMAX_BlockName)
    item_index: IntProperty(default=0,
                            update=_pick_from_list("item_list", "item_index", "item_id"))
    entity_list: CollectionProperty(type=MCMAX_BlockName)
    entity_index: IntProperty(default=0,
                              update=_pick_from_list("entity_list", "entity_index", "entity_id"))
    mr_results: CollectionProperty(type=MCMAX_ModrinthResult)
    mr_index: IntProperty(default=0)
    mr_busy: BoolProperty(
        name="Modrinth busy",
        description="A background Modrinth request is running (search/download)",
        default=False,
    )
    batch_sources: CollectionProperty(type=MCMAX_BatchSource)
    batch_source_index: IntProperty(default=0)


_classes = (MCMAX_ModrinthResult, MCMAX_ModPath, MCMAX_PackPath,
            MCMAX_BlockName, MCMAX_PartChoice, MCMAX_MobChoice, MCMAX_Props,
            MCMAX_BatchSource, MCMAX_Runtime)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.mcmax = PointerProperty(type=MCMAX_Props)
    bpy.types.WindowManager.mcmax_rt = PointerProperty(type=MCMAX_Runtime)


def unregister():
    del bpy.types.WindowManager.mcmax_rt
    del bpy.types.Scene.mcmax
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
