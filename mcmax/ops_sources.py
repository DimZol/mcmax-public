# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Operators of the asset sources: finding the vanilla jar, the vanilla mob model dataset,
Modrinth search/download/import, resource pack and mod lists, and the cache."""

import os

import bpy
from bpy.types import Operator

from .core import blender_mesh, modrinth, vanilla
from .operators import (
    _detect_mc_version, _Job, _ModalJobMixin, refresh_asset_lists, release_sources,
)
from .preferences import CACHE_REQUIRED, cache_is_set, get_prefs, resolve_cache_dir


class _NeedsCache:
    """Operators of resource packs, mods and Modrinth: off until a cache folder is set."""

    @classmethod
    def poll(cls, context):
        if cache_is_set(context):
            return True
        cls.poll_message_set(CACHE_REQUIRED + " (McMax Preferences)")
        return False


class MCMAX_OT_detect_vanilla(Operator):
    bl_idname = "mcmax.detect_vanilla"
    bl_label = "Detect Minecraft"
    bl_description = "Find an installed Minecraft client.jar and set it as the vanilla source"
    bl_options = {"REGISTER"}

    def execute(self, context):
        found = vanilla.latest_minecraft_jar()
        if not found:
            self.report({"WARNING"}, "No Minecraft installation found — set client.jar manually")
            return {"CANCELLED"}
        version, jar_path = found
        get_prefs(context).vanilla_path = jar_path
        self.report({"INFO"}, f"Found Minecraft {version}: {os.path.basename(jar_path)}")
        return {"FINISHED"}


_cem_download = {"busy": False}


def cem_download_busy() -> bool:
    return _cem_download["busy"]


class MCMAX_OT_download_cem_templates(_ModalJobMixin, Operator):
    bl_idname = "mcmax.download_cem_templates"
    bl_label = "Download vanilla mob models"
    bl_description = ("Download the CEM Template Loader dataset (vanilla entity models by Ewan "
                      "Howell / wynem) so vanilla mobs of older game versions can be added and "
                      "rigged. Runs in the background; cached, so only once")
    bl_options = {"REGISTER"}
    _verb = "download"
    _site = "Mob models"

    @staticmethod
    def _busy_set(context, value):
        _cem_download["busy"] = value
        for area in context.screen.areas if context.screen else ():
            area.tag_redraw()

    def _make_job(self, context):
        if _cem_download["busy"]:
            self.report({"WARNING"}, "The download is already running")
            return None
        from .core import cem_templates
        cache_dir = resolve_cache_dir(get_prefs(context))

        def work(cancel):
            path = cem_templates.download_templates(cache_dir, cancel=cancel)
            if cancel.is_set():
                raise RuntimeError("cancelled")
            if path is None:
                raise RuntimeError("no network, or every mirror is down")
            data = cem_templates.load_raw(cache_dir)
            return sum(1 for _ in cem_templates.iter_entities(data)) if data else 0
        return _Job(work)

    def _apply(self, context, count):
        refresh_asset_lists(context)
        self.report({"INFO"}, f"Downloaded {count} vanilla entity models")

    def execute(self, context):
        """Synchronous path (scripts/headless; the UI uses invoke -> background)."""
        if self._offline():
            return {"CANCELLED"}
        job = self._make_job(context)
        if job is None:
            return {"CANCELLED"}
        try:
            count = job.run()
        except Exception as e:  # noqa: BLE001
            self.report({"ERROR"}, f"Mob models: download failed: {e}")
            return {"CANCELLED"}
        self._apply(context, count)
        return {"FINISHED"}


class MCMAX_OT_modrinth_search(_NeedsCache, _ModalJobMixin, Operator):
    bl_idname = "mcmax.modrinth_search"
    bl_label = "Search"
    bl_description = "Search Modrinth for resource packs/mods (runs in the background)"
    bl_options = {"REGISTER"}
    _verb = "search"
    _site = "Modrinth"

    @staticmethod
    def _busy_set(context, value):
        context.window_manager.mcmax_rt.mr_busy = value

    def _make_job(self, context):
        props = context.scene.mcmax
        if context.window_manager.mcmax_rt.mr_busy:
            self.report({"WARNING"}, f"{self._site}: a request is already running")
            return None
        mc = _mc_filter(self, context)
        query, ptype, sort = props.mr_query, props.mr_project_type, props.mr_sort
        self._mc = mc
        # Modrinth /search allows a limit up to 100 — take the max for a long list.
        return _Job(lambda _cancel: modrinth.search_packs(query, mc_version=mc, limit=100,
                                                          project_type=ptype, sort=sort))

    def _apply(self, context, results):
        props = context.scene.mcmax
        rt = context.window_manager.mcmax_rt
        rt.mr_results.clear()
        for p in results:
            item = rt.mr_results.add()
            item.slug = p.slug
            item.title = p.title or p.slug
            item.description = getattr(p, "description", "") or getattr(p, "summary", "")
            item.downloads = min(p.downloads, 2_147_483_647)
            item.icon_url = getattr(p, "icon_url", None) or ""
            item.follows = min(getattr(p, "follows", 0), 2_147_483_647)
            item.date_created = getattr(p, "date_created", "") or ""
            item.date_modified = getattr(p, "date_modified", "") or ""
        rt.mr_index = 0
        kind = "mods" if props.mr_project_type == "mod" else "packs"
        self.report({"INFO"}, f"Found {len(results)} {kind}"
                    + (f" (MC {self._mc})" if self._mc else ""))

    def execute(self, context):
        """Synchronous path (scripts/headless; the UI uses invoke -> background)."""
        if self._offline():
            return {"CANCELLED"}
        job = self._make_job(context)
        if job is None:
            return {"CANCELLED"}
        try:
            results = job.run()
        except Exception as e:  # noqa: BLE001
            self.report({"ERROR"}, f"Modrinth: search: {e}")
            return {"CANCELLED"}
        self._apply(context, results)
        return {"FINISHED"}


class MCMAX_OT_modrinth_download(_NeedsCache, _ModalJobMixin, Operator):
    bl_idname = "mcmax.modrinth_download"
    bl_label = "Download & Use"
    bl_description = "Download the selected pack/mod (in the background) and add it as a source"
    bl_options = {"REGISTER", "UNDO"}
    _verb = "download"
    _site = "Modrinth"

    @staticmethod
    def _busy_set(context, value):
        context.window_manager.mcmax_rt.mr_busy = value

    def _make_job(self, context):
        props = context.scene.mcmax
        rt = context.window_manager.mcmax_rt
        if rt.mr_busy:
            self.report({"WARNING"}, "A download request is already running")
            return None
        if not (0 <= rt.mr_index < len(rt.mr_results)):
            self.report({"ERROR"}, "No pack selected in the search results")
            return None
        item = rt.mr_results[rt.mr_index]
        self._is_mod = props.mr_project_type == "mod"
        mc = _mc_filter(self, context)
        sub = "mods" if self._is_mod else "packs"
        prefs = get_prefs(context)
        dest_dir = os.path.join(resolve_cache_dir(prefs), sub)
        slug = item.slug
        return _Job(lambda cancel: modrinth.download_pack(slug, dest_dir, mc_version=mc,
                                                          cancel=cancel))

    def _apply(self, context, path):
        props = context.scene.mcmax
        if self._is_mod:
            entry = props.mod_paths.add()
            entry.path = path
            props.mod_index = len(props.mod_paths) - 1
            self.report({"INFO"}, f"Downloaded mod: {os.path.basename(path)} — added to sources")
        else:
            entry = props.pack_paths.add()   # open_resource_pack picks up .zip by extension
            entry.path = path
            props.pack_index = len(props.pack_paths) - 1
            self.report({"INFO"}, f"Downloaded pack: {os.path.basename(path)} — added to sources")
        refresh_asset_lists(context)

    def execute(self, context):
        """Synchronous path (scripts/headless; the UI uses invoke -> background)."""
        if self._offline():
            return {"CANCELLED"}
        job = self._make_job(context)
        if job is None:
            return {"CANCELLED"}
        try:
            path = job.run()
        except Exception as e:  # noqa: BLE001
            self.report({"ERROR"}, f"Modrinth: download failed: {e}")
            return {"CANCELLED"}
        self._apply(context, path)
        return {"FINISHED"}


class MCMAX_OT_modrinth_import(_NeedsCache, _ModalJobMixin, Operator):
    bl_idname = "mcmax.modrinth_import"
    bl_label = "Import from link"
    bl_description = ("Download a pack/mod from a Modrinth link or project slug "
                      "(https://modrinth.com/resourcepack/faithful-32x, faithful-32x)")
    bl_options = {"REGISTER", "UNDO"}
    _verb = "import"
    _site = "Modrinth"

    @staticmethod
    def _busy_set(context, value):
        context.window_manager.mcmax_rt.mr_busy = value

    def _make_job(self, context):
        props = context.scene.mcmax
        if context.window_manager.mcmax_rt.mr_busy:
            self.report({"WARNING"}, "An import request is already running")
            return None
        slug, ptype = modrinth.parse_modrinth_ref(props.mr_import)
        if not slug:
            self.report({"ERROR"}, "Enter a Modrinth link or project slug")
            return None
        if ptype is not None and ptype not in modrinth.SUPPORTED_TYPES:
            self.report({"ERROR"}, modrinth.unsupported_message(ptype))
            return None
        mc = _mc_filter(self, context)
        cache = resolve_cache_dir(get_prefs(context))

        def work(cancel):
            # Type from the URL is known immediately; for a bare slug we ask the project.
            kind = ptype or modrinth.project_type_of(slug)
            if kind not in modrinth.SUPPORTED_TYPES:
                raise LookupError(modrinth.unsupported_message(kind))
            is_mod = kind == "mod"
            sub = "mods" if is_mod else "packs"
            path = modrinth.download_pack(slug, os.path.join(cache, sub), mc_version=mc,
                                          cancel=cancel)
            return path, is_mod

        return _Job(work)

    def _apply(self, context, result):
        path, is_mod = result
        props = context.scene.mcmax
        if is_mod:
            entry = props.mod_paths.add()
            entry.path = path
            props.mod_index = len(props.mod_paths) - 1
            self.report({"INFO"}, f"Imported mod: {os.path.basename(path)}")
        else:
            entry = props.pack_paths.add()
            entry.path = path
            props.pack_index = len(props.pack_paths) - 1
            self.report({"INFO"}, f"Imported pack: {os.path.basename(path)}")
        refresh_asset_lists(context)

    def execute(self, context):
        """Synchronous path (scripts/headless; the UI uses invoke -> background)."""
        if self._offline():
            return {"CANCELLED"}
        job = self._make_job(context)
        if job is None:
            return {"CANCELLED"}
        try:
            result = job.run()
        except Exception as e:  # noqa: BLE001
            self.report({"ERROR"}, f"Modrinth: import: {e}")
            return {"CANCELLED"}
        self._apply(context, result)
        return {"FINISHED"}


def _mc_filter(op, context):
    """The game version Modrinth results are filtered by ("Match MC version"), or None. A
    filter that cannot apply (the version of the vanilla jar is unknown) is said, not hidden."""
    if not context.scene.mcmax.mr_use_mc_filter:
        return None
    mc = _detect_mc_version(context)
    if mc is None:
        op.report({"WARNING"}, "The Minecraft version of the vanilla jar is unknown: "
                               "Match MC version is ignored")
    return mc


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class MCMAX_OT_mod_add(_NeedsCache, Operator):
    bl_idname = "mcmax.mod_add"
    bl_label = "Add Mod .jar"
    bl_description = "Add a mod .jar as an asset source (from disk)"
    bl_options = {"REGISTER", "UNDO"}

    filepath: bpy.props.StringProperty(subtype="FILE_PATH")
    filter_glob: bpy.props.StringProperty(default="*.jar;*.zip", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.filepath:
            return {"CANCELLED"}
        props = context.scene.mcmax
        entry = props.mod_paths.add()
        entry.path = self.filepath
        props.mod_index = len(props.mod_paths) - 1
        refresh_asset_lists(context)
        self.report({"INFO"}, f"Added mod: {os.path.basename(self.filepath)}")
        return {"FINISHED"}


class MCMAX_OT_mod_remove(Operator):
    bl_idname = "mcmax.mod_remove"
    bl_label = "Remove Mod"
    bl_description = "Remove the selected mod from the sources"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = context.scene.mcmax
        i = props.mod_index
        if 0 <= i < len(props.mod_paths):
            props.mod_paths.remove(i)
            props.mod_index = max(0, i - 1)
            refresh_asset_lists(context)
        return {"FINISHED"}


# Cache of dynamic enum items: Blender requires keeping a reference to the items list,
# otherwise the strings are garbage-collected and the UI crashes.
_cache_enum = {"packs": [], "mods": []}


def _cache_dir_files(context, sub):
    d = os.path.join(resolve_cache_dir(get_prefs(context)), sub)
    if not os.path.isdir(d):
        return []
    return sorted(f for f in os.listdir(d) if f.lower().endswith((".zip", ".jar")))


def _cache_items(context, sub):
    """Enum items for the files in a cache subfolder, each with its pack/mod picture (0 while
    the picture is still loading)."""
    from . import icons
    folder = os.path.join(resolve_cache_dir(get_prefs(context)), sub)
    files = _cache_dir_files(context, sub)
    _cache_enum[sub] = ([(f, f, "", icons.picture_icon(context, os.path.join(folder, f)), i)
                         for i, f in enumerate(files)]
                        or [("__none__", "(cache empty)", "", 0, 0)])
    return _cache_enum[sub]


def _pack_cache_items(self, context):
    return _cache_items(context, "packs")


def _mod_cache_items(self, context):
    return _cache_items(context, "mods")


class MCMAX_OT_pack_from_cache(_NeedsCache, Operator):
    bl_idname = "mcmax.pack_from_cache"
    bl_label = "Resource pack from cache"
    bl_description = "Pick a previously downloaded resource pack from the cache folder"
    bl_property = "item"
    bl_options = {"REGISTER", "UNDO"}

    item: bpy.props.EnumProperty(items=_pack_cache_items)

    def execute(self, context):
        if not self.item or self.item == "__none__":
            return {"CANCELLED"}
        props = context.scene.mcmax
        path = os.path.join(resolve_cache_dir(get_prefs(context)), "packs", self.item)
        if any(p.path and _same_path(bpy.path.abspath(p.path), path) for p in props.pack_paths):
            self.report({"INFO"}, "This pack is already in the list")
            return {"CANCELLED"}
        entry = props.pack_paths.add()
        entry.path = path
        props.pack_index = len(props.pack_paths) - 1
        refresh_asset_lists(context)
        self.report({"INFO"}, f"Pack from cache: {self.item}")
        return {"FINISHED"}

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {"FINISHED"}


class MCMAX_OT_pack_add(_NeedsCache, Operator):
    bl_idname = "mcmax.pack_add"
    bl_label = "Add Resource Pack"
    bl_description = "Add a resource pack folder/.zip as a layer (from disk)"
    bl_options = {"REGISTER", "UNDO"}

    filepath: bpy.props.StringProperty(subtype="FILE_PATH")
    filter_glob: bpy.props.StringProperty(default="*.zip;*.jar", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self.filepath:
            return {"CANCELLED"}
        props = context.scene.mcmax
        entry = props.pack_paths.add()
        entry.path = self.filepath
        props.pack_index = len(props.pack_paths) - 1
        refresh_asset_lists(context)
        self.report({"INFO"}, f"Added resource pack: {os.path.basename(self.filepath)}")
        return {"FINISHED"}


class MCMAX_OT_pack_remove(Operator):
    bl_idname = "mcmax.pack_remove"
    bl_label = "Remove Resource Pack"
    bl_description = "Remove the selected resource pack from the layers"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        props = context.scene.mcmax
        i = props.pack_index
        if 0 <= i < len(props.pack_paths):
            props.pack_paths.remove(i)
            props.pack_index = max(0, i - 1)
            refresh_asset_lists(context)
        return {"FINISHED"}


class MCMAX_OT_pack_move(Operator):
    bl_idname = "mcmax.pack_move"
    bl_label = "Move Resource Pack"
    bl_description = "Move a pack in the layer list (higher = higher priority)"
    bl_options = {"REGISTER", "UNDO"}

    direction: bpy.props.EnumProperty(items=[("UP", "Up", ""), ("DOWN", "Down", "")])

    def execute(self, context):
        props = context.scene.mcmax
        i = props.pack_index
        n = len(props.pack_paths)
        j = i - 1 if self.direction == "UP" else i + 1
        if 0 <= i < n and 0 <= j < n:
            props.pack_paths.move(i, j)
            props.pack_index = j
        return {"FINISHED"}


class MCMAX_OT_mod_from_cache(_NeedsCache, Operator):
    bl_idname = "mcmax.mod_from_cache"
    bl_label = "Mod from cache"
    bl_description = "Add a previously downloaded mod from the cache folder"
    bl_property = "item"
    bl_options = {"REGISTER", "UNDO"}

    item: bpy.props.EnumProperty(items=_mod_cache_items)

    def execute(self, context):
        if not self.item or self.item == "__none__":
            return {"CANCELLED"}
        props = context.scene.mcmax
        path = os.path.join(resolve_cache_dir(get_prefs(context)), "mods", self.item)
        if any(m.path and _same_path(bpy.path.abspath(m.path), path) for m in props.mod_paths):
            self.report({"INFO"}, "This mod is already in the list")
            return {"CANCELLED"}
        entry = props.mod_paths.add()
        entry.path = path
        props.mod_index = len(props.mod_paths) - 1
        refresh_asset_lists(context)
        self.report({"INFO"}, f"Mod from cache: {self.item}")
        return {"FINISHED"}

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {"FINISHED"}


def human_size(nbytes: int) -> str:
    """Bytes -> human-readable (for the cache panel)."""
    val = float(nbytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


class MCMAX_OT_open_cache(Operator):
    bl_idname = "mcmax.open_cache"
    bl_label = "Open cache folder"
    bl_description = "Open the cache folder (downloaded packs/mods and extracted textures)"
    bl_options = {"REGISTER"}

    def execute(self, context):
        path = resolve_cache_dir(get_prefs(context))
        bpy.ops.wm.path_open(filepath=path)
        return {"FINISHED"}


class MCMAX_OT_pack_cache_textures(Operator):
    bl_idname = "mcmax.pack_cache_textures"
    bl_label = "Pack textures into .blend"
    bl_description = ("Pack every texture this file links from the add-on's cache into the "
                      ".blend, so it keeps them when the cache is cleared or the file moves to "
                      "another computer")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .core.mc_model import inside
        root = resolve_cache_dir(get_prefs(context))
        images = [img for img in bpy.data.images
                  if img.filepath and inside(root, bpy.path.abspath(img.filepath))]
        n = blender_mesh.pack_images(images)
        self.report({"INFO"}, f"Packed {n} texture(s) into the .blend")
        return {"FINISHED"}


# What each choice of Clear cache keeps (cache subfolders). Downloads: packs, mods and the
# vanilla mob model dataset; model caches: what the jars' Java code gave (slow to read again).
_DOWNLOADS = {"packs", "mods", "cem_templates"}
_MODEL_CACHES = {"jar_models", "mod_models", "mod_mobs"}
_CLEAR_KEEP = {"textures": _DOWNLOADS | _MODEL_CACHES, "derived": _DOWNLOADS, "all": set()}


def _busy_reason(context):
    """Why the cache must not be cleared right now (something is writing into it), or None."""
    from . import scan
    if scan.is_scanning():
        return "the sources are being read, try again when the lists are filled"
    if cem_download_busy() or context.window_manager.mcmax_rt.mr_busy:
        return "a download is running"
    return None


class MCMAX_OT_clear_cache(Operator):
    bl_idname = "mcmax.clear_cache"
    bl_label = "Clear cache"
    bl_description = ("Delete cache contents: extracted textures, the model caches or everything "
                      "with the downloads (chosen in the dialog). Only the add-on's own marked "
                      "cache folder is touched. Open scenes whose textures are not packed lose "
                      "them until re-added")
    bl_options = {"REGISTER"}

    what: bpy.props.EnumProperty(
        name="What to clear",
        items=[
            ("textures", "Extracted textures",
             "Textures extracted from jars and packs, and pack pictures (extracted again when "
             "needed). Keeps the model caches and the downloads"),
            ("derived", "All but downloads",
             "Plus the mob and model caches read from the jars (read again when needed: a big "
             "mod takes a while). Keeps downloaded packs, mods and vanilla mob models"),
            ("all", "Whole cache",
             "Everything, downloaded packs, mods and vanilla mob models included (download "
             "them again)"),
        ],
        default="textures",
    )

    def execute(self, context):
        from .core import cache_safety
        busy = _busy_reason(context)
        if busy:
            self.report({"WARNING"}, f"Cache not cleared: {busy}")
            return {"CANCELLED"}
        root = resolve_cache_dir(get_prefs(context))
        keep = _CLEAR_KEEP[self.what]
        release_sources()                 # on Windows an open archive cannot be deleted
        try:
            removed, errors = cache_safety.clear(root, keep)
        except ValueError as exc:
            self.report({"ERROR"}, f"Cache not cleared: {exc} ({root})")
            return {"CANCELLED"}
        finally:
            cache_safety.forget_size(root)
        for line in errors[:5]:
            self.report({"WARNING"}, f"Could not delete {line}")
        self.report({"INFO"}, f"Cache cleared: freed {human_size(removed)}")
        return {"FINISHED"}

    def draw(self, context):
        layout = self.layout
        layout.label(text="Delete from the cache folder:", icon="TRASH")
        layout.label(text=resolve_cache_dir(get_prefs(context)))
        layout.column().prop(self, "what", expand=True)

    def invoke(self, context, event):
        from .core import cache_safety
        root = resolve_cache_dir(get_prefs(context))
        problem = cache_safety.clear_problem(root) or _busy_reason(context)
        if problem:
            self.report({"ERROR"}, f"Cache not cleared: {problem} ({root})")
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, confirm_text="Delete")


classes = (MCMAX_OT_detect_vanilla, MCMAX_OT_download_cem_templates,
           MCMAX_OT_modrinth_search, MCMAX_OT_modrinth_download, MCMAX_OT_modrinth_import,
           MCMAX_OT_mod_add, MCMAX_OT_mod_remove,
           MCMAX_OT_pack_from_cache, MCMAX_OT_mod_from_cache,
           MCMAX_OT_pack_add, MCMAX_OT_pack_remove, MCMAX_OT_pack_move,
           MCMAX_OT_open_cache, MCMAX_OT_pack_cache_textures, MCMAX_OT_clear_cache)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
