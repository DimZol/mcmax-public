# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Background scan of the asset sources into the Add panel lists.

The lists (blocks, items, entities) are collected by core.asset_lists on a worker thread; a
timer on the main thread puts the result into the window manager's runtime lists, the only
place bpy data is touched. A scan starts whenever the sources differ from those of the lists on
screen — after adding or removing a pack or mod, on a new or reopened file, after enabling the
add-on — and a newer request makes an older result stale, so it is dropped unseen.

The lists live on the window manager, not in the scene: they are derived from the sources,
never saved into the .blend, and rebuilt from the files when it is opened again.
"""

import logging
import threading
import time

import bpy

from .core.asset_lists import AssetLists, SourceSet, collect

log = logging.getLogger("mcmax")

_POLL = 0.2

_state = {
    "generation": 0,
    "applied": None,        # signature of the sources the lists on screen came from
    "running": None,        # signature being scanned
    "started": 0.0,
    "result": None,         # (generation, signature, AssetLists) handed over by the worker
    "problems": [],
    "owners": {},           # kind -> {asset id: (source keys)} of the lists on screen
    "counts": {},           # kind -> {source key: number of its assets}, filled on demand
}
_lock = threading.Lock()


def runtime(context):
    """The window manager's runtime lists (MCMAX_Runtime)."""
    return context.window_manager.mcmax_rt


def sources_of(context):
    """The SourceSet of the current scene and preferences, or None before the add-on is set
    up (no preferences yet). Without a cache folder the scene's packs and mods are left out:
    vanilla alone is read (see preferences.cache_is_set)."""
    from .preferences import cache_is_set, get_prefs, resolve_cache_dir
    try:
        prefs = get_prefs(context)
    except (KeyError, AttributeError):
        return None
    props = context.scene.mcmax
    vanilla = bpy.path.abspath(prefs.vanilla_path) if prefs.vanilla_path else ""
    extra = cache_is_set(context)
    packs = tuple(bpy.path.abspath(p.path) for p in props.pack_paths if p.path) if extra else ()
    from . import extras
    if props.use_extras and extras.is_unlocked() and extras.folder():
        packs += (extras.folder(),)        # shipped with the add-on: needs no cache
    return SourceSet(
        vanilla=vanilla,
        packs=packs,
        mods=tuple(bpy.path.abspath(m.path) for m in props.mod_paths if m.path)
        if extra else (),
        cache_dir=resolve_cache_dir(prefs),
        mod_mobs=bool(getattr(prefs, "scan_mod_mobs", True)),
    )


def is_scanning() -> bool:
    return _state["running"] is not None


def scan_seconds() -> float:
    return time.monotonic() - _state["started"] if is_scanning() else 0.0


def problems() -> list:
    """What the last scan could not read, one line each."""
    return list(_state["problems"])


def owners(kind: str) -> dict:
    """{asset id: (source keys that define it)} for "BLOCK", "ITEM" or "ENTITY"."""
    return _state["owners"].get(kind, {})


def source_counts(kind: str) -> dict:
    """{source key: how many assets of the kind it defines} for the lists on screen."""
    found = _state["counts"].get(kind)
    if found is None:
        found = {}
        for keys in owners(kind).values():
            for key in keys:
                found[key] = found.get(key, 0) + 1
        _state["counts"][kind] = found
    return found


def source_filter(context):
    """The keys of the sources whose assets the lists show (and Add Many adds), or None when
    every source is on and nothing is filtered."""
    rows = runtime(context).batch_sources
    keys = {s.key for s in rows if s.enabled}
    return None if len(keys) == len(rows) else keys


def _fill_sources(rt, sources) -> None:
    """Mirror the scanned sources into the source filter's switches, keeping a source's switch
    when it was there before."""
    was = {s.key: s.enabled for s in rt.batch_sources}
    rt.batch_sources.clear()
    for info in sources:
        row = rt.batch_sources.add()
        row.key, row.label, row.kind = info.key, info.label, info.kind
        row.enabled = was.get(info.key, True)


def request(context, force: bool = False, wait: bool = False) -> None:
    """Rescan the sources unless the lists already match them (or a scan of exactly these
    sources is running). force: rescan anyway. wait: scan on this thread and apply at once
    (scripts and background mode, where no timer would ever fire)."""
    sources = sources_of(context)
    if sources is None:
        return
    sig = sources.signature()
    if not force and sig in (_state["applied"], _state["running"]):
        return
    _state["generation"] += 1
    generation = _state["generation"]
    if wait or bpy.app.background:
        _state["running"] = None
        _apply(context, sig, collect(sources))
        return
    _state["running"] = sig
    _state["started"] = time.monotonic()
    threading.Thread(target=_work, args=(generation, sources, sig), daemon=True,
                     name="mcmax-scan").start()
    if not bpy.app.timers.is_registered(_poll):
        bpy.app.timers.register(_poll, first_interval=_POLL)


def ensure_current(context) -> None:
    """Start a scan when the sources changed since the lists were made. Cheap (a stat per
    source), so the panel calls it on every draw; that is what catches an opened file, a
    switched scene or a pack file replaced on disk."""
    try:
        request(context)
    except Exception:  # noqa: BLE001 — drawing must never fail
        log.exception("McMax: could not start the source scan")


def _work(generation, sources, sig):
    try:
        lists = collect(sources)
    except Exception as exc:  # noqa: BLE001 — collect does not raise, but never lose the scan
        log.exception("McMax: source scan failed")
        lists = AssetLists(problems=[f"Scan failed: {exc}"])
    with _lock:
        # Scans are not cancelled, so an older one may finish after a newer one: it must never
        # take the newer result's place (that result would be lost and the panel would wait
        # for it forever).
        held = _state["result"]
        if held is None or held[0] < generation:
            _state["result"] = (generation, sig, lists)


def _poll():
    with _lock:
        result, _state["result"] = _state["result"], None
    if result is None:
        return _POLL if is_scanning() else None
    generation, sig, lists = result
    if generation != _state["generation"]:
        return _POLL if is_scanning() else None    # stale: a newer scan is on its way
    _state["running"] = None
    try:
        _apply(bpy.context, sig, lists)
    except Exception:  # noqa: BLE001 — a timer that raises is unregistered for good
        log.exception("McMax: could not apply the scanned lists")
    return None


def _fill(rt, scene_props, list_prop, index_prop, id_prop, entries):
    from .properties import sync_list_index
    items = getattr(rt, list_prop)
    items.clear()
    for asset_id, label in entries:
        item = items.add()
        item.name = asset_id
        item.label = label
    sync_list_index(rt, list_prop, index_prop, getattr(scene_props, id_prop))


def _apply(context, sig, lists: AssetLists) -> None:
    rt = runtime(context)
    props = context.scene.mcmax
    _fill(rt, props, "block_list", "block_index", "block_id", lists.blocks)
    _fill(rt, props, "item_list", "item_index", "item_id", lists.items)
    _fill(rt, props, "entity_list", "entity_index", "entity_id", lists.entities)
    _state["applied"] = sig
    _state["problems"] = list(lists.problems)
    _state["owners"] = dict(lists.owners)
    _state["counts"] = {}
    _fill_sources(rt, lists.sources)
    for line in lists.problems:
        log.warning("McMax: %s", line)
    from .properties import rebuild_mob_choices, rebuild_part_choices
    rebuild_part_choices(context, force=True)
    rebuild_mob_choices(context, force=True)
    redraw(context)


def redraw(context):
    """Redraw the 3D views (where the panel and its lists are)."""
    wm = getattr(context, "window_manager", None)
    for window in (wm.windows if wm else ()):
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def counts(context) -> dict:
    rt = runtime(context)
    return {"BLOCK": len(rt.block_list), "ITEM": len(rt.item_list),
            "ENTITY": len(rt.entity_list)}


def reset() -> None:
    """Forget the lists' sources (the add-on was reloaded or a file opened): the next draw
    rescans."""
    _state["applied"] = None
    _state["running"] = None
    _state["generation"] += 1
    _state["problems"] = []
    _state["owners"] = {}
    _state["counts"] = {}


@bpy.app.handlers.persistent
def _on_load(_dummy):
    reset()


def register():
    reset()
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)


def unregister():
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    if bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)
    reset()
