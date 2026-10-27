# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Add-on preferences: path to vanilla assets and the cache folder."""

import os
import time

import bpy
from bpy.props import BoolProperty, IntProperty, StringProperty
from bpy.types import AddonPreferences


from .core import cache_safety


def user_dir() -> str:
    """The add-on's own user folder: the extension's (what Blender gives extensions to write
    into), else Blender's user datafiles (the add-on installed the legacy way), else ""."""
    for get in (lambda: bpy.utils.extension_path_user(__package__, create=True),
                lambda: bpy.utils.user_resource("DATAFILES", path="mcmax", create=True)):
        try:
            base = get() or ""
        except Exception:  # noqa: BLE001 - not an extension / no user folder in this build
            base = ""
        if base and os.path.isabs(base):
            return base
    return ""


def _default_cache() -> str:
    """The cache of vanilla alone (no folder picked): `cache` in the add-on's user folder,
    else in the system temp folder — always an absolute path."""
    base = user_dir()
    if base:
        return os.path.join(base, "cache")
    import tempfile
    return os.path.join(tempfile.gettempdir(), cache_safety.SUBDIR)


OFFLINE_MESSAGE = ("Online access is disabled in Blender "
                   "(Preferences > System > Network > Allow Online Access)")


def online_allowed() -> bool:
    """Blender's "Allow Online Access" setting (4.2+). Every network request of the add-on
    (Modrinth, the mob model dataset, project pictures) is made only when it is on."""
    return bool(getattr(bpy.app, "online_access", True))


CACHE_REQUIRED = "Set a cache folder to use resource packs, mods and Modrinth"


def _picked_cache(prefs) -> str:
    """The folder picked in Preferences, made absolute ("" when none)."""
    raw = (prefs.cache_path or "").strip()
    return bpy.path.abspath(raw) if raw else ""


# picked folder -> (time, problem): the panels ask several times per redraw, and a folder that
# appears or a drive that is plugged in is noticed within the TTL.
_PROBLEMS: dict = {}
_PROBLEM_TTL = 2.0


def cache_problem(prefs) -> "str | None":
    """Why the picked cache folder cannot be used (None when it can): none picked, a relative
    path that does not resolve, a drive root, a system or user folder, a folder that does not
    exist (core.cache_safety), or one the add-on cannot create its `mcmax_cache` in."""
    picked = _picked_cache(prefs)
    now = time.monotonic()
    hit = _PROBLEMS.get(picked)
    if hit is not None and now - hit[0] < _PROBLEM_TTL:
        return hit[1]
    problem = cache_safety.folder_problem(picked)
    if problem is None:
        try:
            cache_safety.ensure(cache_safety.root_for(picked))
        except OSError as exc:
            problem = f"The cache folder cannot be written ({exc.strerror or exc})"
    _PROBLEMS.clear()
    _PROBLEMS[picked] = (now, problem)
    return problem


def cache_is_set(context=None) -> bool:
    """True once a usable cache folder is picked. Resource packs, mods and Modrinth need it:
    downloads, extracted textures and the per-jar model caches of every pack and mod land
    there, so they stay off (and the Sources panel asks for the folder) until it is set."""
    try:
        return cache_problem(get_prefs(context)) is None
    except (KeyError, AttributeError):
        return False


def resolve_cache_dir(prefs) -> str:
    """The add-on's cache folder: the `mcmax_cache` subfolder of the picked folder, or — with
    none picked, or one that cannot be used — the default in the extension's user folder
    (enough for vanilla alone). Never the picked folder itself, so clearing the cache can only
    ever touch what the add-on put there (core.cache_safety). ZipResourcePack extracts textures
    here. Never raises: a folder that cannot be created leaves the path for the caller to
    report."""
    if cache_problem(prefs) is None:
        try:
            return cache_safety.ensure(cache_safety.root_for(_picked_cache(prefs)))
        except OSError:
            _PROBLEMS.clear()          # changed since the check: look again next time
    default = _default_cache()
    try:
        return cache_safety.ensure(default, adopt=True)
    except OSError:
        return default


def _dont_touch_get(_self) -> bool:
    return False                        # never stays ticked: each click only says more


def _dont_touch_set(self, _value) -> None:
    from . import extras
    if extras.is_unlocked():
        return
    self.dont_touch_clicks += 1
    if self.dont_touch_clicks >= len(extras.LABELS):
        extras.unlock()


class MCMAX_Preferences(AddonPreferences):
    # Extension add-on id: bl_ext.<repo>.mcmax - use the actual package name.
    bl_idname = __package__

    vanilla_path: StringProperty(
        name="Vanilla Assets",
        description="Minecraft client.jar (or a folder with unpacked assets/minecraft/...). "
                    "The button next to it auto-detects an installation",
        subtype="FILE_PATH",
        default="",
    )
    cache_path: StringProperty(
        name="Cache",
        description="An existing folder for the cache (the add-on works in an mcmax_cache folder "
                    "inside it): textures extracted from the sources, mob models read from the jars, "
                    "packs and mods downloaded from Modrinth. Required for resource packs, mods "
                    "and Modrinth",
        subtype="DIR_PATH",
        default="",
    )
    scan_mod_mobs: BoolProperty(
        name="Mobs of mods",
        description="Read the mobs of loaded mods out of their jars (their Java model classes "
                    "are interpreted). The first look at a big mod takes a while, in the "
                    "background; the result is cached per jar",
        default=True,
    )
    dont_touch: BoolProperty(
        name="Don't touch",
        description="Don't",
        get=_dont_touch_get,
        set=_dont_touch_set,
    )
    dont_touch_clicks: IntProperty(default=0, min=0, options={"HIDDEN"})

    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)
        row.prop(self, "vanilla_path")
        row.operator("mcmax.detect_vanilla", text="", icon="VIEWZOOM")
        problem = cache_problem(self)
        row = layout.row()
        row.alert = problem is not None
        row.prop(self, "cache_path")
        if problem is not None:
            col = layout.column(align=True)
            col.label(text=problem + ".", icon="ERROR")
            if self.cache_path.strip():
                col.label(text="Resource packs, mods and Modrinth stay off until it is fixed.")
            else:
                col.label(text=CACHE_REQUIRED + ".")
        layout.prop(self, "scan_mod_mobs")

        # Cache management: where it is, its size, open/clear
        box = layout.box()
        cache = resolve_cache_dir(self)
        try:
            from .ops_sources import human_size
            size = human_size(cache_safety.folder_size(cache))
        except Exception:  # noqa: BLE001
            size = "?"
        box.label(text=f"Cache: {size}", icon="FILE_CACHE")
        box.label(text=cache)
        row = box.row(align=True)
        row.operator("mcmax.open_cache", icon="FILE_FOLDER")
        row.operator("mcmax.clear_cache", icon="TRASH")
        box.operator("mcmax.pack_cache_textures", icon="PACKAGE")
        if not self.vanilla_path:
            layout.label(
                text="Set client.jar (or an assets folder) — vanilla is the base under resource packs.",
                icon="INFO",
            )

        from . import extras
        layout.separator()
        if extras.is_unlocked():
            layout.label(text=f"You touched it. {extras.TITLE} is in Sources.", icon="CHECKMARK")
        else:
            step = min(self.dont_touch_clicks, len(extras.LABELS) - 1)
            layout.prop(self, "dont_touch", text=extras.LABELS[step])


def get_prefs(context=None):
    context = context or bpy.context
    return context.preferences.addons[__package__].preferences


# The add-on's module id, used to open Preferences straight at this add-on.
ADDON_ID = __package__


def is_configured(context=None) -> bool:
    """True once the user has pointed the add-on at vanilla assets.

    Until then there is nothing to build against, so the N-panel shows setup
    instructions instead of its tools. The cache has a working default, so only
    the vanilla path is required."""
    try:
        prefs = get_prefs(context)
    except (KeyError, AttributeError):
        return False
    return bool(prefs.vanilla_path)


def register():
    bpy.utils.register_class(MCMAX_Preferences)


def unregister():
    bpy.utils.unregister_class(MCMAX_Preferences)
