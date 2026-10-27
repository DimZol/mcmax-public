# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Viewport N-panel (category "McMax").

Layout is organised around the two things you actually do, in order:

  * "Add to Scene" (MCMAX_PT_add) — pick Block, Item or Entity, tweak the options that apply
    to that choice, hit Add. This is the panel you touch every time.
  * "Sources" (MCMAX_PT_sources) — Resource Packs, Mods and Modrinth as collapsible
    sub-panels. This is configuration you set up once.

The vanilla Minecraft source and the cache tools live in the add-on Preferences.
"""

import os

import bpy
from bpy.types import Panel, UIList

from .preferences import ADDON_ID, cache_is_set, cache_problem, get_prefs, is_configured


def _draw_setup_notice(layout):
    """Setup prompt shown in place of the tools until the vanilla path is set."""
    box = layout.box()
    box.label(text="Set up required", icon="ERROR")
    col = box.column(align=True)
    col.label(text="McMax needs Minecraft's vanilla assets")
    col.label(text="before it can add anything.")

    col = box.column(align=True)
    col.label(text="1. Open the Preferences below.")
    col.label(text="2. Set \"Vanilla Assets\" to client.jar")
    col.label(text="   (or use the auto-detect button).")

    box.operator("mcmax.detect_vanilla", text="Find Minecraft automatically", icon="VIEWZOOM")
    box.operator("preferences.addon_show", text="Open Preferences",
                 icon="PREFERENCES").module = ADDON_ID


def _label_with_picture(layout, text, picture, plain_icon):
    """A label with a preview icon, or with a plain icon while there is none."""
    if picture:
        layout.label(text=text, icon_value=picture)
    else:
        layout.label(text=text, icon=plain_icon)


class MCMAX_UL_modrinth(UIList):
    """List of Modrinth search results."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        from . import icons
        row = layout.row()
        _label_with_picture(row, item.title or item.slug,
                            icons.picture_icon(context, item.icon_url), "TEXTURE")
        # each row shows the number the list is sorted by, so the order is readable
        sort = getattr(context.scene.mcmax, "mr_sort", "downloads")
        if sort == "follows" and item.follows:
            row.label(text=f"{item.follows:,}".replace(",", " "), icon="FUND")
        elif sort in ("updated", "newest"):
            date = item.date_modified if sort == "updated" else item.date_created
            row.label(text=date[:10], icon="TIME")
        elif item.downloads:
            row.label(text=f"{item.downloads:,}".replace(",", " "), icon="IMPORT")


# Add-mode kind -> (id prop, list prop, index prop, plain icon).
_PICKERS = {
    "BLOCK": ("block_id", "block_list", "block_index", "MESH_CUBE"),
    "ITEM": ("item_id", "item_list", "item_index", "OBJECT_DATA"),
    "ENTITY": ("entity_id", "entity_list", "entity_index", "EMPTY_AXIS"),
}


class MCMAX_UL_assets(UIList):
    """Blocks, items or entities of the current sources, each with a preview of its texture.
    The list id is the kind: BLOCK, ITEM or ENTITY."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        from . import icons
        text = item.label or item.name
        preview = icons.icon(context, self.list_id, item.name)
        if preview:
            layout.label(text=text, icon_value=preview)
        else:
            layout.label(text=text, icon=_PICKERS.get(self.list_id, _PICKERS["BLOCK"])[3])

    def filter_items(self, context, data, propname):
        # Match the label and the id alike: "oak stairs" and "oak_stairs" find the same row.
        # The source filter above the list hides the assets of the sources switched off.
        from . import scan
        needle = self.filter_name.strip("* ").lower().replace("_", " ")
        shown = scan.source_filter(context)
        if not needle and shown is None:
            return [], []
        owned = scan.owners(self.list_id) if shown is not None else {}
        bit = self.bitflag_filter_item
        flags = []
        for it in getattr(data, propname):
            keep = shown is None or not shown.isdisjoint(owned.get(it.name, ()))
            if keep and needle:
                keep = needle in f"{it.label} {it.name}".lower().replace("_", " ")
            flags.append(bit if keep else 0)
        return flags, []


class MCMAX_UL_mods(UIList):
    """List of attached mod .jars."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        from . import icons
        name = os.path.basename(item.path) or "(empty)"
        _label_with_picture(layout, name, icons.picture_icon(context, item.path), "MODIFIER_DATA")


class MCMAX_UL_packs(UIList):
    """List of resource-pack layers (the top one overrides those below)."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        from . import icons
        name = os.path.basename(item.path.rstrip("/\\")) or "(empty)"
        _label_with_picture(layout, name, icons.picture_icon(context, item.path), "TEXTURE")


# ---------------------------------------------------------------------------
# Add to Scene
# ---------------------------------------------------------------------------


def _draw_scan_status(layout):
    """While the sources are being read: a progress line. After a scan that could not read
    something: what failed (the full messages are in the system console)."""
    from . import scan
    if scan.is_scanning():
        layout.label(text=f"Reading sources… {scan.scan_seconds():.0f} s", icon="SORTTIME")
    problems = scan.problems()
    if problems:
        box = layout.box()
        col = box.column(align=True)
        col.label(text=f"{len(problems)} source problem(s):", icon="ERROR")
        for line in problems[:3]:
            col.label(text=line[:70])
        if len(problems) > 3:
            col.label(text=f"… and {len(problems) - 3} more (system console)")


def _draw_asset_picker(layout, context, props, kind):
    """The chosen asset: its texture preview, a search field and Refresh; below, the whole
    list with a preview on every row."""
    from . import icons, scan
    scan.ensure_current(context)
    rt = context.window_manager.mcmax_rt
    id_prop, list_prop, index_prop, plain_icon = _PICKERS[kind]
    has_list = len(getattr(rt, list_prop)) > 0
    row = layout.row(align=True)
    preview = icons.icon(context, kind, getattr(props, id_prop))
    if preview:
        row.label(text="", icon_value=preview)
    else:
        row.label(text="", icon=plain_icon)
    # The field's suggestions come from its search callback, which honours the source filter.
    row.prop(props, id_prop, text="", icon="VIEWZOOM" if has_list else "NONE")
    row.operator("mcmax.refresh_lists", text="", icon="FILE_REFRESH")
    if not cache_is_set(context) and (len(props.pack_paths) or len(props.mod_paths)):
        notice = layout.row()
        notice.alert = True
        notice.label(text="Packs and mods off: no usable cache folder", icon="ERROR")
    _draw_scan_status(layout)
    if has_list and len(rt.batch_sources) > 1:
        _draw_source_filter(layout, rt)
    if has_list:
        layout.template_list("MCMAX_UL_assets", kind, rt, list_prop, rt, index_prop,
                             rows=5)


def _sub_row(layout):
    """An indented row, for a setting that belongs to the checkbox above it. The N-panel is
    narrow, so a setting gets its own line rather than half of the checkbox's."""
    row = layout.row(align=True)
    row.separator(factor=2.0)
    return row


def _draw_pixel_geometry(layout, context, props):
    """The three pixel-level geometry options, drawn in the order they run: cut the faces to
    the texture's pixels, pull each face's UV inside its pixel, then drop the faces nothing
    shows on. Each setting appears under its own checkbox once that is on; the inset is greyed
    out while subdivision is off, and shows as forced on when the other two make it mandatory.

    Alpha removal is greyed out for an asset with an animated texture — a pixel transparent in
    one frame is drawn in the next, so no face is safe to delete.
    """
    from .properties import asset_is_animated
    box = layout.box()
    box.label(text="Pixel Geometry", icon="TEXTURE_DATA")
    col = box.column(align=True)
    animated = asset_is_animated(context)
    forced = props.pixel_subdivide and props.remove_alpha_faces and not animated

    col.prop(props, "pixel_subdivide")
    if props.pixel_subdivide:
        _sub_row(col).label(text="A face per texture pixel: heavy on HD packs", icon="INFO")

    row = col.row(align=True)
    row.enabled = props.pixel_subdivide and not forced
    row.prop(props, "scale_uv_faces")
    if props.pixel_subdivide and props.scale_uv_faces:
        _sub_row(col).prop(props, "uv_face_scale", text="Scale")

    row = col.row(align=True)
    row.enabled = not animated
    row.prop(props, "remove_alpha_faces")
    if props.remove_alpha_faces and not animated:
        _sub_row(col).prop(props, "alpha_face_threshold", text="Threshold")

    if animated:
        box.label(text="Animated texture — faces kept", icon="INFO")
    elif forced:
        box.label(text="Inset on — the alpha test is exact", icon="INFO")


def _draw_tints(layout, props):
    """Collapsible biome tint: a biome preset and the four colors it fills (still editable).
    Collapsed, the header shows a swatch of each color."""
    box = layout.box()
    head = box.row(align=True)
    head.prop(props, "show_tints", text="Biome Tint", emboss=False,
              icon="TRIA_DOWN" if props.show_tints else "TRIA_RIGHT")
    if not props.show_tints:
        swatches = head.row(align=True)
        swatches.scale_x = 0.35
        for kind in ("grass", "foliage", "dry_foliage", "water"):
            swatches.prop(props, "tint_" + kind, text="")
        return
    box.prop(props, "tint_biome", text="Biome", icon="WORLD")
    col = box.column(align=True)
    for kind in ("grass", "foliage", "dry_foliage", "water"):
        col.prop(props, "tint_" + kind)


def _draw_mob_variations(layout, props):
    """Mob variation constructor: the context Auto assumes, the seed, one row per axis. Context
    fields no rule of the loaded packs tests are hidden (a vanilla mob has none)."""
    from .properties import mob_context_fields
    box = layout.box()
    box.label(text="Variations", icon="MOD_ARRAY")
    if not len(props.mob_choices):
        box.operator("mcmax.mob_reset", text="Load variations", icon="FILE_REFRESH")
        return
    fields = mob_context_fields()

    def shown(name):
        return fields is None or name in fields

    ctx = box.column(align=True)
    if shown("biome") or shown("height"):
        row = ctx.row(align=True)
        if shown("biome"):
            row.prop(props, "mob_biome_pick", text="Biome")
        if shown("height"):
            row.prop(props, "mob_height", text="Y")
    if shown("name"):
        ctx.prop(props, "mob_name", text="Name")
    if shown("seed"):
        row = ctx.row(align=True)
        row.prop(props, "mob_seed", text="Seed")
        row.operator("mcmax.mob_randomize", text="Random", icon="FILE_REFRESH").axis_id = ""
    rows = box.column(align=True)
    for mc in props.mob_choices:
        r = rows.row(align=True)
        split = r.split(factor=0.35, align=True)
        split.label(text=mc.axis_label)
        split.prop(mc, "choice", text="")
        op = r.operator("mcmax.mob_step", text="", icon="TRIA_LEFT")
        op.axis_id, op.delta = mc.axis_id, -1
        op = r.operator("mcmax.mob_step", text="", icon="TRIA_RIGHT")
        op.axis_id, op.delta = mc.axis_id, 1
        r.operator("mcmax.mob_randomize", text="", icon="SHADERFX").axis_id = mc.axis_id
    box.operator("mcmax.mob_reset", text="Reset", icon="LOOP_BACK")


_SOURCE_ICONS = {"vanilla": "WORLD", "pack": "TEXTURE", "mod": "MODIFIER_DATA"}


class MCMAX_UL_batch_sources(UIList):
    """The source filter: a switch per source of the stack, how many assets of the current
    tab it defines, and a button that shows that source alone."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        from . import icons, scan
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        picture = icons.picture_icon(context, item.key) if item.kind != "vanilla" else 0
        _label_with_picture(row, item.label, picture, _SOURCE_ICONS.get(item.kind, "FILE"))
        count = scan.source_counts(context.scene.mcmax.add_mode).get(item.key, 0)
        row.label(text=str(count))
        op = row.operator("mcmax.source_filter", text="", icon="SOLO_ON", emboss=False)
        op.action, op.key = "SOLO", item.key


def _source_filter_text(rt) -> str:
    """The filter button's caption: all sources, the one shown, or how many of them."""
    on = [s for s in rt.batch_sources if s.enabled]
    if len(on) == len(rt.batch_sources):
        return "All Sources"
    if not on:
        return "No Sources"
    if len(on) == 1:
        return on[0].label
    return f"{len(on)} of {len(rt.batch_sources)} Sources"


def _draw_source_filter(layout, rt):
    """Above the asset list: which sources' assets it shows (a popover of switches), and a
    quick way back to all of them."""
    row = layout.row(align=True)
    filtered = any(not s.enabled for s in rt.batch_sources)
    row.popover("MCMAX_PT_source_filter", text=_source_filter_text(rt), icon="FILTER")
    if filtered:
        row.operator("mcmax.source_filter", text="", icon="X").action = "ALL"


class MCMAX_PT_source_filter(Panel):
    """The popover of the source filter: a switch per source of the stack."""
    bl_label = "Sources"
    bl_idname = "MCMAX_PT_source_filter"
    bl_space_type = "VIEW_3D"
    bl_region_type = "HEADER"
    bl_ui_units_x = 14

    def draw(self, context):
        layout = self.layout
        rt = context.window_manager.mcmax_rt
        layout.label(text="Show assets of:")
        layout.template_list("MCMAX_UL_batch_sources", "", rt, "batch_sources",
                             rt, "batch_source_index",
                             rows=min(max(len(rt.batch_sources), 1), 10))
        row = layout.row(align=True)
        row.operator("mcmax.source_filter", text="All", icon="CHECKBOX_HLT").action = "ALL"
        row.operator("mcmax.source_filter", text="Mods", icon="MODIFIER_DATA").action = "MODS"
        row.operator("mcmax.source_filter", text="Invert", icon="ARROW_LEFTRIGHT").action = \
            "INVERT"


def _draw_batch(layout, context, props):
    """Collapsible "Add Many": every asset the sources of the list's filter define, all of
    them or one group, in a grid."""
    box = layout.box()
    box.prop(props, "show_batch", text="Add Many", emboss=False,
             icon="TRIA_DOWN" if props.show_batch else "TRIA_RIGHT")
    if not props.show_batch:
        return
    from .operators import batch_ids
    rt = context.window_manager.mcmax_rt
    if len(rt.batch_sources) > 1:
        row = box.row(align=True)
        row.label(text="From:")
        row.popover("MCMAX_PT_source_filter", text=_source_filter_text(rt), icon="FILTER")
    box.prop(props, "batch_group", text="Group", icon="FILTER")
    box.prop(props, "batch_filter", text="", icon="VIEWZOOM")
    if props.add_mode == "ITEM":
        box.prop(props, "batch_block_items")
    count = len(batch_ids(context, props.add_mode))
    sub = box.row()
    sub.enabled = count > 0
    sub.operator("mcmax.add_many", text=f"Add {count} in a Grid", icon="LIGHTPROBE_VOLUME")


class MCMAX_PT_add(Panel):
    bl_label = "Add to Scene"
    bl_idname = "MCMAX_PT_add"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "McMax"

    def draw(self, context):
        layout = self.layout

        if not is_configured(context):
            _draw_setup_notice(layout)
            return

        props = context.scene.mcmax
        mode = props.add_mode
        is_item = mode == "ITEM"
        is_entity = mode == "ENTITY"

        layout.prop(props, "add_mode", expand=True)

        # Searchable name field (a plain text field until Refresh fills the list) and the list.
        _draw_asset_picker(layout, context, props, mode)

        # Options — only the ones that apply to the current mode, to keep it uncluttered.
        box = layout.box()
        box.label(text="Options", icon="OPTIONS")
        box.prop(props, "use_pbr")
        box.prop(props, "animate_textures")
        box.prop(props, "remove_double_faces")
        box.prop(props, "pack_textures")
        box.prop(props, "mark_asset")
        if is_entity:
            box.prop(props, "use_rig")
            from .properties import entity_has_variants, is_variable_mob
            if is_variable_mob(props):
                _draw_mob_variations(box, props)
            elif entity_has_variants(context):
                box.prop(props, "entity_variant", text="Variant")
            else:
                box.label(text="No variants for this entity", icon="INFO")
            # Vanilla mobs come from the jar itself on 26.1+; older jars need the CEM Template
            # Loader dataset (downloaded once).
            from .properties import cem_templates_ready, jar_models_ready
            if not jar_models_ready(context) and not cem_templates_ready(context):
                from .ops_sources import cem_download_busy
                from .preferences import online_allowed
                col = box.column(align=True)
                if cem_download_busy():
                    col.label(text="Downloading vanilla mob models…", icon="SORTTIME")
                else:
                    sub = col.row()
                    sub.enabled = online_allowed()
                    sub.operator("mcmax.download_cem_templates", icon="IMPORT")
                    col.label(text="for vanilla mobs (CEM Template Loader)", icon="INFO")
                    if not online_allowed():
                        col.label(text="Online access is off in Preferences", icon="ERROR")
        if is_item:
            box.prop(props, "use_cit")
            if props.use_cit:
                from .properties import cit_has_states
                if cit_has_states(context):
                    box.prop(props, "cit_state", text="State")
                else:
                    box.label(text="No CIT states for this item", icon="INFO")
        if not is_item and not is_entity:
            # Flat picker: add one variation from a single list.
            box.prop(props, "use_variation")
            if props.use_variation:
                from .properties import block_has_variations
                if block_has_variations(context):
                    box.prop(props, "block_state", text="Variation")
                else:
                    box.label(text="No variations for this block", icon="INFO")
            # Composite constructor: one dropdown per part/property, auto-built per block.
            box.prop(props, "use_constructor")
            if props.use_constructor:
                box.prop(props, "constructor_group_parts")
                if len(props.part_choices):
                    col = box.column(align=True)
                    for pc in props.part_choices:
                        row = col.row(align=True)
                        row.label(text=pc.axis_label)
                        row.prop(pc, "choice", text="")
                    acts = box.row(align=True)
                    acts.operator("mcmax.constructor_reset", text="Reset", icon="LOOP_BACK")
                    acts.operator("mcmax.constructor_parts", text="All on",
                                  icon="CHECKBOX_HLT").action = "ON"
                    acts.operator("mcmax.constructor_parts", text="All off",
                                  icon="CHECKBOX_DEHLT").action = "OFF"
                    cfg = box.row(align=True)
                    cfg.prop(props, "constructor_preset", text="", icon="PRESET")
                    cfg.operator("mcmax.constructor_copy", text="", icon="COPYDOWN")
                    cfg.operator("mcmax.constructor_apply", text="", icon="PASTEDOWN")
                else:
                    box.label(text="Nothing to configure for this block", icon="INFO")
            else:
                box.prop(props, "include_parts")   # constructor's part axes replace this
            box.prop(props, "use_rig")            # mod machines: joints of their renderer
            _draw_tints(box, props)

        # Applies to every mode — blocks, items and entities alike.
        _draw_pixel_geometry(box, context, props)

        if is_entity:
            layout.operator("mcmax.add_entity", text="Add Entity", icon="EMPTY_AXIS")
        elif is_item:
            layout.operator("mcmax.add_item", text="Add Item", icon="OBJECT_DATA")
        else:
            layout.operator("mcmax.add_block", text="Add Block", icon="MESH_CUBE")
        _draw_batch(layout, context, props)


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


class MCMAX_PT_sources(Panel):
    bl_label = "Sources"
    bl_idname = "MCMAX_PT_sources"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "McMax"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        # Hidden (along with its Mods/Modrinth sub-panels) until the vanilla path is set.
        return is_configured(context)

    def draw_header(self, context):
        if not cache_is_set(context):
            self.layout.label(text="", icon="ERROR")

    def draw(self, context):
        if not cache_is_set(context):
            _draw_cache_required(self.layout, context)


def _draw_cache_required(layout, context):
    """In place of the Sources tools until a cache folder is set: what is missing, the folder
    field itself and the way to the Preferences."""
    prefs = get_prefs(context)
    box = layout.box()
    box.alert = True
    col = box.column(align=True)
    if prefs.cache_path.strip():
        col.label(text="Cache folder not usable", icon="ERROR")
        col.label(text=cache_problem(prefs) or "")
    else:
        col.label(text="Cache folder required", icon="ERROR")
    col.label(text="Resource packs, mods and Modrinth")
    col.label(text="stay off until it is set.")
    box.prop(prefs, "cache_path", text="")
    box.operator("preferences.addon_show", text="Open Preferences",
                 icon="PREFERENCES").module = ADDON_ID


class _SourcesChild:
    """A sub-panel of Sources: shown once a cache folder is set."""

    @classmethod
    def poll(cls, context):
        return cache_is_set(context)


class MCMAX_PT_packs(_SourcesChild, Panel):
    bl_label = "Resource Packs"
    bl_idname = "MCMAX_PT_packs"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "McMax"
    bl_parent_id = "MCMAX_PT_sources"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.mcmax

        # Resource-pack layers: the top one overrides those below (textures/PBR over the base).
        layout.label(text="Top = higher priority:")
        row = layout.row()
        row.template_list("MCMAX_UL_packs", "", props, "pack_paths",
                          props, "pack_index", rows=2)
        col = row.column(align=True)
        col.operator("mcmax.pack_add", text="", icon="ADD")
        col.operator("mcmax.pack_remove", text="", icon="REMOVE")
        col.separator()
        col.operator("mcmax.pack_move", text="", icon="TRIA_UP").direction = "UP"
        col.operator("mcmax.pack_move", text="", icon="TRIA_DOWN").direction = "DOWN"
        col.separator()
        col.operator("mcmax.pack_from_cache", text="", icon="FILE_CACHE")
        layout.label(text="Empty = pure vanilla. Set client.jar in Preferences.", icon="INFO")


class MCMAX_PT_mods(_SourcesChild, Panel):
    bl_label = "Mods"
    bl_idname = "MCMAX_PT_mods"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "McMax"
    bl_parent_id = "MCMAX_PT_sources"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.mcmax

        row = layout.row()
        row.template_list("MCMAX_UL_mods", "", props, "mod_paths",
                          props, "mod_index", rows=3)
        col = row.column(align=True)
        col.operator("mcmax.mod_add", text="", icon="ADD")
        col.operator("mcmax.mod_remove", text="", icon="REMOVE")
        col.separator()
        col.operator("mcmax.mod_from_cache", text="", icon="FILE_CACHE")
        layout.label(text="Mod blocks/items: modid:block/… or modid:name", icon="INFO")


class MCMAX_PT_modrinth(_SourcesChild, Panel):
    bl_label = "Modrinth"
    bl_idname = "MCMAX_PT_modrinth"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "McMax"
    bl_parent_id = "MCMAX_PT_sources"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.mcmax
        from .preferences import online_allowed
        if not online_allowed():
            col = layout.column(align=True)
            col.label(text="Online access is disabled in Blender", icon="ERROR")
            col.label(text="Preferences > System > Network")
            return

        layout.prop(props, "mr_project_type", expand=True)
        rt = context.window_manager.mcmax_rt
        row = layout.row(align=True)
        row.enabled = not rt.mr_busy
        row.prop(props, "mr_query", text="", icon="VIEWZOOM")
        row.operator("mcmax.modrinth_search", text="", icon="ZOOM_ALL")
        row = layout.row(align=True)
        row.enabled = not rt.mr_busy
        row.prop(props, "mr_sort", text="", icon="SORTSIZE")
        from .operators import _detect_mc_version
        version = _detect_mc_version(context)
        layout.prop(props, "mr_use_mc_filter",
                    text=f"Match MC version ({version})" if version else "Match MC version")

        # Direct import by link/slug (without searching)
        row = layout.row(align=True)
        row.enabled = not rt.mr_busy
        row.prop(props, "mr_import", text="", icon="URL")
        row.operator("mcmax.modrinth_import", text="", icon="IMPORT")

        if rt.mr_busy:
            layout.label(text="Online request… (Esc to cancel)", icon="SORTTIME")

        if len(rt.mr_results):
            from . import icons
            layout.template_list("MCMAX_UL_modrinth", "", rt, "mr_results",
                                 rt, "mr_index", rows=8)
            if 0 <= rt.mr_index < len(rt.mr_results):
                chosen = rt.mr_results[rt.mr_index]
                col = layout.column(align=True)
                _label_with_picture(col, chosen.title or chosen.slug,
                                    icons.picture_icon(context, chosen.icon_url), "TEXTURE")
                if chosen.description:
                    col.label(text=chosen.description[:80])
            dl = "Download & Add" if props.mr_project_type == "mod" else "Download & Use"
            row = layout.row()
            row.enabled = not rt.mr_busy
            row.operator("mcmax.modrinth_download", text=dl, icon="IMPORT")


class MCMAX_PT_extras(Panel):
    """The hidden source (extras.py): here once the "Don't touch" checkbox has been clicked
    through. Its pack ships with the add-on, so it does not wait for a cache folder."""
    bl_label = "McMax Extras"
    bl_idname = "MCMAX_PT_extras"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "McMax"
    bl_parent_id = "MCMAX_PT_sources"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        from . import extras
        return extras.is_unlocked()

    def draw_header(self, context):
        self.layout.prop(context.scene.mcmax, "use_extras", text="")

    def draw(self, context):
        from . import extras
        col = self.layout.column(align=True)
        if extras.folder() is None:
            col.label(text="Could not be unpacked (see the system console)", icon="ERROR")
        else:
            col.label(text="Found by the ones who touched it.", icon="FUND")
            col.label(text="Its models are in the Entity and Item lists.")


class MCMAX_MT_add(bpy.types.Menu):
    """Add > Minecraft: the assets chosen in the McMax panel, with its options."""
    bl_idname = "MCMAX_MT_add"
    bl_label = "Minecraft"

    def draw(self, context):
        layout = self.layout
        if not is_configured(context):
            layout.operator("preferences.addon_show", text="Set up McMax…",
                            icon="PREFERENCES").module = ADDON_ID
            return
        props = context.scene.mcmax
        layout.operator("mcmax.add_block", text=f"Block: {props.block_id or '-'}",
                        icon="MESH_CUBE")
        layout.operator("mcmax.add_item", text=f"Item: {props.item_id or '-'}",
                        icon="OBJECT_DATA")
        layout.operator("mcmax.add_entity", text=f"Entity: {props.entity_id or '-'}",
                        icon="EMPTY_AXIS")
        layout.separator()
        layout.label(text="Choose assets in the N panel (McMax tab)", icon="INFO")


def _add_menu(self, context):
    self.layout.menu(MCMAX_MT_add.bl_idname, icon="MESH_CUBE")


classes = (MCMAX_MT_add, MCMAX_UL_batch_sources, MCMAX_UL_assets, MCMAX_UL_modrinth,
           MCMAX_UL_mods, MCMAX_UL_packs, MCMAX_PT_source_filter,
           MCMAX_PT_add, MCMAX_PT_sources, MCMAX_PT_packs,
           MCMAX_PT_mods, MCMAX_PT_modrinth, MCMAX_PT_extras)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.VIEW3D_MT_add.append(_add_menu)


def unregister():
    bpy.types.VIEW3D_MT_add.remove(_add_menu)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
