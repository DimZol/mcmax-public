# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Add-on operators: adding assets, the lists and the constructors. The source operators
(packs, mods, Modrinth, cache) are in ops_sources."""

import math
import os
import threading

import bpy
from bpy.types import Operator

from .core import blender_mesh, vanilla
from .preferences import OFFLINE_MESSAGE, get_prefs, online_allowed, resolve_cache_dir
from .properties import mesh_cleanup, tint_colors


class _Job:
    """A background task on a separate thread (Modrinth network must not freeze the UI).

    The thread only downloads/parses (pure data); the modal handler on the main thread
    picks up the result — bpy data is mutated only there. `done=True` when finished.
    `fn` is called with the job's `cancel` Event, which Esc sets: a download checks it between
    chunks and stops, keeping nothing.
    """

    def __init__(self, fn):
        self._fn = fn
        self.result = None
        self.error = None
        self.done = False
        self.cancel = threading.Event()
        self._thread = None

    def run(self):
        """Synchronous run (for the execute path in scripts/headless)."""
        return self._fn(self.cancel)

    def start(self):
        def run():
            try:
                self.result = self._fn(self.cancel)
            except Exception as e:  # noqa: BLE001 — carry the error to the main thread
                self.error = e
            finally:
                self.done = True
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return self


class _ModalJobMixin:
    """Shared skeleton for "start a _Job and wait for it in modal".

    A subclass implements: `_make_job(context)` -> _Job; `_apply(context, result)` on
    success; `_busy_set(context, bool)` for the indicator; `_verb`/`_site` for messages."""
    _verb = "operation"
    _site = "Online"

    _job = None
    _timer = None

    _needs_network = True

    def _offline(self) -> bool:
        """True (and an error reported) when the job needs the network and Blender's online
        access is off."""
        if self._needs_network and not online_allowed():
            self.report({"ERROR"}, OFFLINE_MESSAGE)
            return True
        return False

    def invoke(self, context, event):
        if self._offline():
            return {"CANCELLED"}
        job = self._make_job(context)
        if job is None:
            return {"CANCELLED"}
        self._job = job.start()
        self._busy_set(context, True)
        self._timer = context.window_manager.event_timer_add(0.15, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type == "ESC":
            self._job.cancel.set()
            self._end(context)
            self.report({"INFO"}, f"{self._site}: {self._verb} cancelled")
            return {"CANCELLED"}
        if event.type == "TIMER":
            if not self._job.done:
                return {"RUNNING_MODAL"}
            self._end(context)
            if self._job.error is not None:
                self.report({"ERROR"}, f"{self._site}: {self._verb}: {self._job.error}")
                return {"CANCELLED"}
            self._apply(context, self._job.result)
            return {"FINISHED"}
        return {"PASS_THROUGH"}

    def cancel(self, context):
        """Blender ends the operator without an event (a file is opened, the window closes):
        stop the job and take the busy indicator and the timer down with it."""
        if self._job is not None:
            self._job.cancel.set()
        self._end(context)

    def _end(self, context):
        if self._timer is not None:
            try:
                context.window_manager.event_timer_remove(self._timer)
            except (ReferenceError, RuntimeError, AttributeError):
                pass                          # the window manager went away with the file
            self._timer = None
        try:
            self._busy_set(context, False)
        except (ReferenceError, RuntimeError, AttributeError):
            pass


def _detect_mc_version(context):
    """Minecraft version of the vanilla jar (its version.json, else a file name that is a
    version, `1.20.1.jar`), or None — never a name like `client` that no file is made for."""
    prefs = get_prefs(context)
    path = bpy.path.abspath(prefs.vanilla_path) if prefs.vanilla_path else ""
    if path:
        found = vanilla.jar_version(path)
        if found:
            return found
        base = os.path.splitext(os.path.basename(path.rstrip("/\\")))[0]
        return base if vanilla.version_key(base)[0] == 1 else None
    found = vanilla.latest_minecraft_jar()
    return found[0] if found else None


def build_pack(context):
    """The source stack [*resource packs, *mods, vanilla] of the current scene.

    Priority top to bottom: resource packs override textures (top of the list = top
    layer: a PBR pack over a texture pack, etc.); mods provide their namespaces' assets;
    vanilla provides base models/parents/minecraft textures. A source is a folder or a
    .jar/.zip; one that cannot be opened is left out (the source scan reports it).
    The stack stays open while the sources are the same (core.asset_lists.shared_stack).
    """
    from .core.asset_lists import shared_stack
    from .scan import sources_of
    sources = sources_of(context)
    return shared_stack(sources) if sources is not None else None


def release_sources() -> None:
    """Close every archive the UI holds open — the shared source stack, the older game jars,
    the icons' lookups — so the files can be deleted (Clear cache) or replaced on Windows.
    Whatever needs them opens them again."""
    from . import icons
    from .core import asset_lists, legacy
    icons.release()
    asset_lists.release_shared()
    legacy.close_all()


def _object_mode(context) -> bool:
    """Leave Edit, Pose, Sculpt... mode before adding, as Blender's own Add menu does: the
    new object becomes the active one, and a rig is built in its own Edit Mode. False when
    the mode cannot be left."""
    if context.mode == "OBJECT" or context.view_layer.objects.active is None:
        return True
    try:
        bpy.ops.object.mode_set(mode="OBJECT")
    except RuntimeError:
        return False
    return context.mode == "OBJECT"


def _target_collection(context):
    """Where an added object goes: the active collection, like Blender's own Add menu."""
    return context.collection or context.scene.collection


_MODE_MESSAGE = "Could not switch to Object Mode to add the asset"

# Above this many faces a pixel-subdivided asset gets a warning: subdivision is uncapped by
# design (one face per texture pixel), which a high-resolution pack makes heavy.
_HEAVY_FACES = 250_000


def _finish(context, obj) -> None:
    """What every added object gets whatever its placement: packed textures and the asset mark
    when the panel asks for them."""
    props = context.scene.mcmax
    if props.pack_textures:
        blender_mesh.pack_images(blender_mesh.object_images(obj))
    if props.mark_asset:
        try:
            obj.asset_mark()
            obj.asset_generate_preview()
        except (AttributeError, RuntimeError):
            pass                      # no asset system (background mode without a preview)


def _face_count(obj) -> int:
    """Faces of an added object and its children (a rigged mob keeps its mesh in a child)."""
    return sum(len(o.data.polygons) for o in [obj, *obj.children_recursive] if o.type == "MESH")


def _remove_object(obj) -> None:
    """Delete an added object with its children, their now unused data and the rig's own
    collection (blender_mesh.build_rigged_object) once it is empty."""
    rig_collections = {c for o in [obj, *obj.children_recursive] for c in o.users_collection
                       if c.get(blender_mesh.RIG_COLLECTION_TAG)}
    blender_mesh.remove_objects([*obj.children_recursive, obj])
    for coll in rig_collections:
        if not coll.objects and not coll.children:
            bpy.data.collections.remove(coll)


def _place(context, obj, op=None) -> None:
    """Finish an added object the way Blender's own Add menu does: at the 3D cursor, selected
    and active. With "Pack textures" on, its images go into the .blend. `op` gets a warning
    when pixel subdivision made the mesh very heavy."""
    obj.location = context.scene.cursor.location
    for o in context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    _finish(context, obj)
    if op is not None and context.scene.mcmax.pixel_subdivide:
        faces = _face_count(obj)
        if faces > _HEAVY_FACES:
            op.report({"WARNING"}, f"{faces:,} faces: subdividing by pixels on a high-resolution "
                                   "texture gives one face per pixel of it")


class MCMAX_OT_add_block(Operator):
    bl_idname = "mcmax.add_block"
    bl_label = "Add Minecraft Block"
    bl_description = "Bake the block model and add the object to the scene"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        block_id = context.scene.mcmax.block_id.strip()
        if not block_id:
            self.report({"ERROR"}, "Enter a block model name")
            return {"CANCELLED"}

        if not _object_mode(context):
            self.report({"ERROR"}, _MODE_MESSAGE)
            return {"CANCELLED"}
        pack = build_pack(context)
        if pack is None:
            self.report({"ERROR"}, "No resource pack or vanilla assets path set (Preferences)")
            return {"CANCELLED"}

        mcmax = context.scene.mcmax

        # Composite constructor takes priority: a per-part selection {axis_id: choice}.
        # Otherwise the flat picker: a single chosen variation. Else the whole block.
        config = None
        variation = None
        if mcmax.use_constructor and len(mcmax.part_choices):
            config = {pc.axis_id: pc.choice for pc in mcmax.part_choices}
        elif mcmax.use_variation and mcmax.block_state and mcmax.block_state != "__default__":
            from .core import blockstates as bs_mod
            variation = next((v for v in bs_mod.list_block_variations(block_id, pack)
                              if v.key == mcmax.block_state), None)

        # Non-blocking heads-up when a configured combination has no exact variant.
        if config is not None:
            from .core import composite
            for w in composite.composite_warnings(block_id, config, pack,
                                                  group=mcmax.constructor_group_parts):
                self.report({"WARNING"}, w)

        try:
            obj = blender_mesh.add_block(block_id, pack,
                                         collection=_target_collection(context),
                                         include_parts=mcmax.include_parts,
                                         use_pbr=mcmax.use_pbr,
                                         animate=mcmax.animate_textures,
                                         tint_colors=tint_colors(mcmax),
                                         variation=variation, config=config,
                                         config_group=mcmax.constructor_group_parts,
                                         cleanup=mesh_cleanup(context), rig=mcmax.use_rig)
        except FileNotFoundError as e:
            self.report({"ERROR"}, f"Model not found: {e}")
            return {"CANCELLED"}
        except Exception as e:  # noqa: BLE001 — surface any baking error to the user
            self.report({"ERROR"}, f"Baking error: {e}")
            return {"CANCELLED"}

        if not _face_count(obj):
            from .core.diagnose import why_empty
            self.report({"WARNING"}, f"Block '{block_id}' has no geometry: "
                        f"{why_empty('BLOCK', block_id, pack)}")
        _place(context, obj, self)
        if config is not None:
            label = " [composite]"
        elif variation is not None:
            label = f" [{variation.label}]"
        else:
            label = ""
        self.report({"INFO"}, f"Added block: {block_id}{label}")
        return {"FINISHED"}


class MCMAX_OT_add_item(Operator):
    bl_idname = "mcmax.add_item"
    bl_label = "Add Minecraft Item"
    bl_description = ("Bake the item and add the object to the scene. A 2D item is extruded "
                      "pixel-by-pixel from its texture; an item with a model uses that model")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mcmax = context.scene.mcmax
        item_id = mcmax.item_id.strip()
        if not item_id:
            self.report({"ERROR"}, "Enter an item name")
            return {"CANCELLED"}

        if not _object_mode(context):
            self.report({"ERROR"}, _MODE_MESSAGE)
            return {"CANCELLED"}
        pack = build_pack(context)
        if pack is None:
            self.report({"ERROR"}, "No resource pack or vanilla assets path set (Preferences)")
            return {"CANCELLED"}

        # CIT: the chosen alternate "state" (texture/model) for the item, if any.
        state = None
        cache_dir = None
        if mcmax.use_cit and mcmax.cit_state and mcmax.cit_state != "__default__":
            from .core import cit as cit_mod
            cache_dir = resolve_cache_dir(get_prefs(context))
            state = next((s for s in cit_mod.list_item_states(pack, item_id)
                          if s.key == mcmax.cit_state), None)

        try:
            obj = blender_mesh.add_item(item_id, pack,
                                        collection=_target_collection(context),
                                        include_parts=mcmax.include_parts,
                                        use_pbr=mcmax.use_pbr,
                                        animate=mcmax.animate_textures,
                                        state=state, cache_dir=cache_dir,
                                        cleanup=mesh_cleanup(context))
        except FileNotFoundError as e:
            self.report({"ERROR"}, f"Item model not found: {e}")
            return {"CANCELLED"}
        except Exception as e:  # noqa: BLE001 — surface any baking error to the user
            self.report({"ERROR"}, f"Baking error: {e}")
            return {"CANCELLED"}

        if not obj.data.polygons:
            from .core.diagnose import why_empty
            self.report({"WARNING"}, f"Item '{item_id}' has no geometry: "
                        f"{why_empty('ITEM', item_id, pack)}")

        _place(context, obj, self)
        label = f" [{state.label}]" if state is not None else ""
        self.report({"INFO"}, f"Added item: {item_id}{label}")
        return {"FINISHED"}


class MCMAX_OT_add_entity(Operator):
    bl_idname = "mcmax.add_entity"
    bl_label = "Add Minecraft Entity"
    bl_description = ("Bake the entity and add it to the scene: a mob with its rig, or an "
                      "object (item frame, painting, boat...). A frame is added empty")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mcmax = context.scene.mcmax
        entity_id = mcmax.entity_id.strip()
        if not entity_id:
            self.report({"ERROR"}, "Enter an entity name")
            return {"CANCELLED"}

        from .core import entity as entity_mod
        # Built-in vanilla entities live in the registry; entities discovered from packs/mods
        # (mobs and other imports) carry an `import:` id; vanilla mobs read from the client
        # jar carry a `jarmodel:` id, those from the CEM Template Loader dataset a `cemtpl:`
        # id and the mobs of a loaded mod a `modmob:` id — all resolved from the sources/cache.
        if (entity_id not in entity_mod.ENTITY_REGISTRY
                and not entity_id.startswith(("import:", "cemtpl:", "jarmodel:", "modmob:"))):
            self.report({"ERROR"}, f"Unknown entity: {entity_id}")
            return {"CANCELLED"}

        if not _object_mode(context):
            self.report({"ERROR"}, _MODE_MESSAGE)
            return {"CANCELLED"}
        pack = build_pack(context)
        if pack is None:
            self.report({"ERROR"}, "No resource pack or vanilla assets path set (Preferences)")
            return {"CANCELLED"}

        # The chosen variant (facing / motive), if the entity has any and one is selected.
        variant = None
        if mcmax.entity_variant and mcmax.entity_variant != "__none__":
            variant = mcmax.entity_variant

        cache_dir = resolve_cache_dir(get_prefs(context))
        # A vanilla jar mob is baked with the choices of the variation constructor.
        selection = None
        from .properties import is_variable_mob, mob_selection
        if is_variable_mob(mcmax):
            selection = mob_selection(mcmax)
        if entity_id.startswith("cemtpl:"):
            from .core import cem_templates
            if not cem_templates.is_downloaded(cache_dir):
                self.report({"ERROR"}, "Vanilla mob models not downloaded yet — click "
                            "'Download vanilla mob models' first")
                return {"CANCELLED"}

        try:
            obj = blender_mesh.add_entity(entity_id, pack, variant=variant,
                                          collection=_target_collection(context),
                                          use_pbr=mcmax.use_pbr,
                                          animate=mcmax.animate_textures,
                                          tint_colors=tint_colors(mcmax),
                                          rig=mcmax.use_rig, cache_dir=cache_dir,
                                          cleanup=mesh_cleanup(context),
                                          mob_selection=selection)
        except Exception as e:  # noqa: BLE001 — surface any baking error to the user
            self.report({"ERROR"}, f"Baking error: {e}")
            return {"CANCELLED"}

        # An auto-rigged entity returns its armature; the skinned mesh is a child. Check
        # whichever holds the geometry so the "no geometry" warning still works.
        mesh_obj = obj if obj.type == "MESH" else next(
            (c for c in obj.children if c.type == "MESH"), None)
        if mesh_obj is None or not mesh_obj.data.polygons:
            self.report({"WARNING"}, f"Entity '{entity_id}' produced no geometry "
                        "(missing texture?)")

        _place(context, obj, self)
        label = f" [{variant}]" if variant else ""
        self.report({"INFO"}, f"Added entity: {entity_id}{label}")
        return {"FINISHED"}


_BATCH_LISTS = {"BLOCK": "block_list", "ITEM": "item_list", "ENTITY": "entity_list"}
_BATCH_SPACING = {"BLOCK": 1.5, "ITEM": 1.25, "ENTITY": 3.0}


def add_asset(context, kind: str, asset_id: str, pack, collection):
    """Add one asset of a kind with the panel's options but its default state (no variation,
    constructor or CIT choice). Returns the object."""
    props = context.scene.mcmax
    cleanup = mesh_cleanup(context, per_asset=True)
    if kind == "BLOCK":
        return blender_mesh.add_block(asset_id, pack, collection=collection,
                                      include_parts=props.include_parts, use_pbr=props.use_pbr,
                                      animate=props.animate_textures,
                                      tint_colors=tint_colors(props), cleanup=cleanup,
                                      rig=props.use_rig)
    if kind == "ITEM":
        return blender_mesh.add_item(asset_id, pack, collection=collection,
                                     include_parts=props.include_parts, use_pbr=props.use_pbr,
                                     animate=props.animate_textures, cleanup=cleanup)
    variable = asset_id.startswith(("jarmodel:", "modmob:"))
    return blender_mesh.add_entity(asset_id, pack, collection=collection,
                                   use_pbr=props.use_pbr, animate=props.animate_textures,
                                   tint_colors=tint_colors(props), rig=props.use_rig,
                                   cache_dir=resolve_cache_dir(get_prefs(context)),
                                   cleanup=cleanup, mob_selection={} if variable else None)


def batch_candidates(context, kind: str) -> list:
    """The assets of the current list that Add Many may add: those an enabled source defines
    and, in the Item tab, without the items of blocks unless they are asked for."""
    from . import scan
    props = context.scene.mcmax
    rt = context.window_manager.mcmax_rt
    rows = getattr(rt, _BATCH_LISTS[kind])
    enabled = {s.key for s in rt.batch_sources if s.enabled}
    owned = scan.owners(kind)
    blocks = set(scan.owners("BLOCK")) if kind == "ITEM" and not props.batch_block_items \
        else ()
    return [r.name for r in rows
            if enabled.intersection(owned.get(r.name, ())) and r.name not in blocks]


def batch_ids(context, kind: str) -> list:
    """The ids Add Many adds: the candidates in the chosen group, matching the search."""
    from .properties import batch_tokens
    props = context.scene.mcmax
    ids = batch_candidates(context, kind)
    try:
        group = props.batch_group
    except (TypeError, ValueError):
        group = "__all__"
    if group and group != "__all__":
        ids = [i for i in ids if group in batch_tokens(i)]
    needle = props.batch_filter.strip().lower().replace("_", " ")
    if needle:
        labels = {r.name: r.label for r in getattr(context.window_manager.mcmax_rt,
                                                   _BATCH_LISTS[kind])}
        ids = [i for i in ids if needle in f"{labels.get(i, '')} {i}".lower().replace("_", " ")]
    return ids


class MCMAX_OT_add_many(Operator):
    bl_idname = "mcmax.add_many"
    bl_label = "Add Many"
    bl_description = ("Add every asset of the current list that matches the filter, in a grid "
                      "at the 3D cursor, into a collection of their own (Esc stops)")
    bl_options = {"REGISTER", "UNDO"}

    _timer = None

    def _start(self, context):
        self._kind = context.scene.mcmax.add_mode
        self._ids = batch_ids(context, self._kind)
        if not self._ids:
            self.report({"WARNING"}, "No assets match (enable a source, or the lists are "
                                     "still being read)")
            return False
        self._pack = build_pack(context)
        if self._pack is None:
            self.report({"ERROR"}, "No sources set (set vanilla in Preferences)")
            return False
        if not _object_mode(context):
            self.report({"ERROR"}, _MODE_MESSAGE)
            return False
        name = "McMax " + {"BLOCK": "blocks", "ITEM": "items", "ENTITY": "entities"}[self._kind]
        group = context.scene.mcmax.batch_group
        if group and group != "__all__":
            name += f" {group}"
        if context.scene.mcmax.batch_filter.strip():
            name += f" {context.scene.mcmax.batch_filter.strip()}"
        self._coll = bpy.data.collections.new(name)
        _target_collection(context).children.link(self._coll)
        self._origin = tuple(context.scene.cursor.location)
        self._cols = max(1, math.ceil(math.sqrt(len(self._ids))))
        self._done, self._failed = 0, []
        return True

    def _step(self, context) -> None:
        asset_id = self._ids[self._done]
        i = self._done
        self._done += 1
        try:
            obj = add_asset(context, self._kind, asset_id, self._pack, self._coll)
        except Exception as exc:  # noqa: BLE001 — one broken asset must not stop the batch
            self._failed.append(f"{asset_id}: {exc}")
            return
        if not _face_count(obj):
            # an empty object is no use in the grid: say why instead
            _remove_object(obj)
            reason = "no geometry"
            if self._kind in ("BLOCK", "ITEM"):
                from .core.diagnose import why_empty
                reason = why_empty(self._kind, asset_id, self._pack)
            self._failed.append(f"{asset_id}: {reason}")
            return
        step = _BATCH_SPACING[self._kind]
        ox, oy, oz = self._origin
        obj.location = (ox + (i % self._cols) * step, oy - (i // self._cols) * step, oz)
        _finish(context, obj)

    def _drop_empty_collection(self) -> None:
        """Nothing was added (all failed, or stopped at once): no empty collection is left."""
        coll = self._coll
        self._coll = None
        try:
            if coll is not None and not coll.objects and not coll.children:
                bpy.data.collections.remove(coll)
        except ReferenceError:
            pass                              # already gone with an undo or a new file

    def _report_end(self, stopped: bool = False):
        self._drop_empty_collection()
        msg = f"Added {self._done - len(self._failed)} of {len(self._ids)} assets"
        if stopped:
            msg += " (stopped)"
        if self._failed:
            for line in self._failed:
                print(f"McMax: add many: {line}")
            msg += f"; {len(self._failed)} failed (see the system console)"
        self.report({"WARNING"} if self._failed else {"INFO"}, msg)

    def invoke(self, context, event):
        if not self._start(context):
            return {"CANCELLED"}
        wm = context.window_manager
        wm.progress_begin(0, len(self._ids))
        self._timer = wm.event_timer_add(0.01, window=context.window)
        wm.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        wm = context.window_manager
        if event.type == "ESC":
            self._end(context)
            self._report_end(stopped=True)
            return {"FINISHED"}
        if event.type == "TIMER":
            self._step(context)
            wm.progress_update(self._done)
            context.workspace.status_text_set(
                f"McMax: adding {self._done}/{len(self._ids)} (Esc stops)")
            if self._done >= len(self._ids):
                self._end(context)
                self._report_end()
                return {"FINISHED"}
            return {"RUNNING_MODAL"}
        return {"PASS_THROUGH"}

    def cancel(self, context):
        """Blender ends the batch without an event (a file is opened, the window closes): the
        timer, the progress bar and the status text go with it."""
        self._end(context)

    def _end(self, context):
        wm = context.window_manager
        try:
            if self._timer is not None:
                wm.event_timer_remove(self._timer)
            wm.progress_end()
            if context.workspace is not None:
                context.workspace.status_text_set(None)
        except (ReferenceError, RuntimeError, AttributeError):
            pass                              # the window manager went away with the file
        self._timer = None

    def execute(self, context):
        """Synchronous path (scripts and background mode)."""
        if not self._start(context):
            return {"CANCELLED"}
        while self._done < len(self._ids):
            self._step(context)
        self._report_end()
        return {"FINISHED"}


def refresh_asset_lists(context, force: bool = True):
    """Rescan the sources into the block/item/entity lists (and the constructor rows) in the
    background. Called after any change to the pack/mod lists; the panel also notices changes
    by itself (scan.ensure_current)."""
    from . import scan
    scan.request(context, force=force)


class MCMAX_OT_refresh_lists(Operator):
    bl_idname = "mcmax.refresh_lists"
    bl_label = "Refresh lists"
    bl_description = ("Read the block, item and entity lists from the sources again (runs in "
                      "the background; the lists also update by themselves when a source "
                      "changes)")
    bl_options = {"REGISTER"}

    def execute(self, context):
        from . import scan
        sources = scan.sources_of(context)
        if sources is None or not (sources.vanilla or sources.packs or sources.mods):
            self.report({"WARNING"}, "No sources set (set vanilla in Preferences)")
            return {"CANCELLED"}
        scan.request(context, force=True)
        if bpy.app.background:
            n = scan.counts(context)
            self.report({"INFO"}, f"Blocks {n['BLOCK']}, items {n['ITEM']}, "
                                  f"entities {n['ENTITY']}")
        return {"FINISHED"}


_SOURCE_FILTER_ACTIONS = (
    ("ALL", "All", "Show the assets of every source"),
    ("SOLO", "Only This", "Show the assets of this source alone"),
    ("MODS", "Mods", "Show the assets of the mods alone"),
    ("INVERT", "Invert", "Switch every source the other way"),
)


class MCMAX_OT_source_filter(Operator):
    bl_idname = "mcmax.source_filter"
    bl_label = "Filter by Source"
    bl_description = "Choose whose assets the list shows (and Add Many adds)"
    bl_options = {"REGISTER"}

    action: bpy.props.EnumProperty(items=_SOURCE_FILTER_ACTIONS, default="ALL",
                                   options={"SKIP_SAVE"})
    key: bpy.props.StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, context, properties):
        return next((d for a, _l, d in _SOURCE_FILTER_ACTIONS if a == properties.action),
                    cls.bl_description)

    def execute(self, context):
        from . import scan
        rows = context.window_manager.mcmax_rt.batch_sources
        if self.action == "MODS" and not any(s.kind == "mod" for s in rows):
            self.report({"INFO"}, "No mods among the sources")
            return {"CANCELLED"}
        for s in rows:
            if self.action == "ALL":
                s.enabled = True
            elif self.action == "SOLO":
                s.enabled = s.key == self.key
            elif self.action == "MODS":
                s.enabled = s.kind == "mod"
            else:
                s.enabled = not s.enabled
        scan.redraw(context)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Composite constructor helpers (reset / all parts on-off / copy-apply config)
# ---------------------------------------------------------------------------


class MCMAX_OT_constructor_reset(Operator):
    bl_idname = "mcmax.constructor_reset"
    bl_label = "Reset constructor"
    bl_description = "Reset every axis of the composite constructor to its default"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        for pc in context.scene.mcmax.part_choices:
            if pc.default:
                try:
                    pc.choice = pc.default
                except TypeError:
                    pass
        return {"FINISHED"}


class MCMAX_OT_constructor_parts(Operator):
    bl_idname = "mcmax.constructor_parts"
    bl_label = "All parts on/off"
    bl_description = "Turn every block-entity part on (its default model) or off at once"
    bl_options = {"REGISTER", "UNDO"}

    action: bpy.props.EnumProperty(items=[("ON", "On", ""), ("OFF", "Off", "")])

    def execute(self, context):
        from .properties import _axis_options
        for pc in context.scene.mcmax.part_choices:
            if pc.kind != "part":
                continue
            if self.action == "OFF":
                target = "__off__"
            else:
                opts = _axis_options.get(pc.axis_id) or []
                target = next((i for i, _l, _d in opts if i != "__off__"), None)
            if target:
                try:
                    pc.choice = target
                except TypeError:
                    pass
        return {"FINISHED"}


_MOB_AUTO = "__auto__"


class MCMAX_OT_mob_randomize(Operator):
    bl_idname = "mcmax.mob_randomize"
    bl_label = "Randomize mob"
    bl_description = ("Without an axis: a new seed with every axis on Auto — a mob the game "
                      "could spawn in the chosen context. With an axis: a random option of it")
    bl_options = {"REGISTER", "UNDO"}

    axis_id: bpy.props.StringProperty(default="")

    def execute(self, context):
        import random
        from .properties import _mob_axis_options, apply_mob_choices
        props = context.scene.mcmax
        if self.axis_id:
            options = [o for o, _l, _d in _mob_axis_options.get(self.axis_id, [])
                       if o != _MOB_AUTO]
            if not options:
                return {"CANCELLED"}
            apply_mob_choices(context, {self.axis_id: random.choice(options)})
            return {"FINISHED"}
        autos = {row.axis_id: _MOB_AUTO for row in props.mob_choices
                 if any(o == _MOB_AUTO for o, _l, _d in _mob_axis_options.get(row.axis_id, []))}
        apply_mob_choices(context, autos, seed=random.randrange(1_000_000))
        return {"FINISHED"}


class MCMAX_OT_mob_step(Operator):
    bl_idname = "mcmax.mob_step"
    bl_label = "Previous/next option"
    bl_description = "Switch the axis to the previous or next option"
    bl_options = {"REGISTER", "UNDO"}

    axis_id: bpy.props.StringProperty(default="")
    delta: bpy.props.IntProperty(default=1)

    def execute(self, context):
        from .properties import _mob_axis_options, apply_mob_choices
        props = context.scene.mcmax
        row = next((r for r in props.mob_choices if r.axis_id == self.axis_id), None)
        options = [o for o, _l, _d in _mob_axis_options.get(self.axis_id, [])]
        if row is None or not options:
            return {"CANCELLED"}
        i = options.index(row.choice) if row.choice in options else 0
        apply_mob_choices(context, {self.axis_id: options[(i + self.delta) % len(options)]})
        return {"FINISHED"}


class MCMAX_OT_mob_reset(Operator):
    bl_idname = "mcmax.mob_reset"
    bl_label = "Reset variations"
    bl_description = "Reload the mob's variations from the sources and reset every axis"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .properties import apply_mob_choices
        props = context.scene.mcmax
        apply_mob_choices(context, {row.axis_id: row.default for row in props.mob_choices},
                          seed=0)
        return {"FINISHED"}


class MCMAX_OT_constructor_copy(Operator):
    bl_idname = "mcmax.constructor_copy"
    bl_label = "Copy config"
    bl_description = "Serialize the current constructor selection into the Config field"
    bl_options = {"REGISTER"}

    def execute(self, context):
        mcmax = context.scene.mcmax
        mcmax.constructor_preset = ";".join(f"{pc.axis_id}={pc.choice}"
                                            for pc in mcmax.part_choices)
        self.report({"INFO"}, "Config copied")
        return {"FINISHED"}


class MCMAX_OT_constructor_apply(Operator):
    bl_idname = "mcmax.constructor_apply"
    bl_label = "Apply config"
    bl_description = "Apply the selection stored in the Config field to the constructor rows"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        mcmax = context.scene.mcmax
        wanted = {}
        for pair in mcmax.constructor_preset.split(";"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                wanted[k.strip()] = v.strip()
        applied = 0
        for pc in mcmax.part_choices:
            if pc.axis_id in wanted:
                try:
                    pc.choice = wanted[pc.axis_id]
                    applied += 1
                except TypeError:
                    pass   # option no longer valid for this block
        self.report({"INFO"}, f"Config applied to {applied} axes")
        return {"FINISHED"}


classes = (MCMAX_OT_add_block, MCMAX_OT_add_item, MCMAX_OT_add_entity, MCMAX_OT_add_many,
           MCMAX_OT_refresh_lists, MCMAX_OT_source_filter,
           MCMAX_OT_constructor_reset, MCMAX_OT_constructor_parts,
           MCMAX_OT_constructor_copy, MCMAX_OT_constructor_apply,
           MCMAX_OT_mob_randomize, MCMAX_OT_mob_step, MCMAX_OT_mob_reset)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
