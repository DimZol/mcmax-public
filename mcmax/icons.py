# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""Preview icons for the N-panel lists.

Two kinds, both made lazily and outside the draw code (drawing asks for an icon; a missing one
comes back as 0 and the row keeps its plain icon meanwhile):

  * asset textures (blocks, items, entities): a timer decodes queued textures a few at a time.
    Assets sharing a texture share one preview; everything is dropped when the sources change;
  * pictures of packs and mods: a project logo from an http(s) URL (Modrinth search results)
    or the picture inside a pack/mod on disk (pack.png, the mod's logo). A background
    thread downloads or extracts it into `<cache>/icons/` — the network never blocks the UI —
    and the timer turns the file into a preview with Blender's image library (PNG, JPEG, WebP).
"""

import hashlib
import logging
import os
import queue
import threading
import time
import urllib.parse

import bpy
import bpy.utils.previews

log = logging.getLogger("mcmax")

ICON_SIZE = 32
_TIME_BUDGET = 0.02        # seconds of icon work per timer tick, so the UI stays responsive
_MAX_QUEUE = 256           # rows scrolled past long ago are dropped first
_LARGE = 128               # textures bigger than this are shrunk by imbuf before decoding
_DOWNLOAD_TIMEOUT = 15

_state = {"previews": None, "key": None, "textures": None, "icons": {}, "by_texture": {},
          "failed": set(), "queue": [], "released": False}
# Pictures are keyed by URL or absolute path and survive source changes.
_pictures = {"icons": {}, "failed": set(), "pending": set(),
             "jobs": queue.Queue(), "done": queue.Queue(), "worker": None}


def _source_key(context):
    from .scan import sources_of
    key = sources_of(context)
    if key is None:
        raise KeyError("no preferences")
    return key


def _ensure_timer():
    if not bpy.app.timers.is_registered(_work):
        bpy.app.timers.register(_work, first_interval=0.02)


# ---------------------------------------------------------------------------
# asset textures
# ---------------------------------------------------------------------------

def _reset(context, key):
    _state.update(key=key, textures=None, icons={}, by_texture={}, failed=set(), queue=[])
    for name in [n for n in _state["previews"] if not n.startswith("picture:")]:
        del _state["previews"][name]
    _load_textures(context)


def _load_textures(context) -> None:
    _state["released"] = False
    try:
        from . import operators
        from .core.asset_icons import IconTextures
        from .preferences import get_prefs, resolve_cache_dir
        pack = operators.build_pack(context)
        if pack is not None:
            _state["textures"] = IconTextures(pack, resolve_cache_dir(get_prefs(context)))
    except Exception:  # noqa: BLE001 — broken sources just give no icons
        log.exception("McMax: icon sources failed")


def _current(context) -> bool:
    """Bring the lookups up to date with the sources; False without preferences."""
    try:
        key = _source_key(context)
    except (KeyError, AttributeError):
        return False
    if key != _state["key"]:
        _reset(context, key)
    elif _state["released"]:
        _load_textures(context)
    return True


def asset_textures(context):
    """The shared texture lookups for the current source stack, or None without one.

    Its jar / entity-texture indexes are built once per source stack, so anything that needs
    "which texture stands for this asset" — the icons here, the panel's animated-texture
    probe — should go through this instead of making its own IconTextures.
    """
    if _state["previews"] is None or not _current(context):
        return None
    return _state["textures"]


def icon(context, kind: str, asset_id: str) -> int:
    """Preview icon id of an asset's texture ("BLOCK", "ITEM", "ENTITY"); 0 while the icon is
    being made or when the asset has no texture."""
    asset_id = (asset_id or "").strip()
    if _state["previews"] is None or not asset_id or not _current(context):
        return 0
    item = (kind, asset_id)
    found = _state["icons"].get(item)
    if found is not None:
        return found
    if item in _state["failed"] or _state["textures"] is None:
        return 0
    todo = _state["queue"]
    if item not in todo:
        todo.append(item)
        if len(todo) > _MAX_QUEUE:
            del todo[0]
        _ensure_timer()
    return 0


def _shrunk_png(ib, width: int, height: int) -> bytes:
    """PNG bytes of an imbuf image scaled to fit ICON_SIZE (never enlarged)."""
    import tempfile
    side = max(width, height, 1)
    if side > ICON_SIZE:
        ib.resize((max(1, width * ICON_SIZE // side), max(1, height * ICON_SIZE // side)),
                  method="BILINEAR")
    ib.file_type = "PNG"
    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        import imbuf
        imbuf.write(ib, filepath=tmp)
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        os.remove(tmp)


def _shrunk_frame_png(path: str, width: int, height: int, frame) -> bytes:
    """PNG bytes of a large texture's icon frame shrunk to at most ICON_SIZE. Blender's image
    library decodes in C and makes no image data-block (the .blend stays unmodified); the
    pure-Python decoder would stall the UI on an HD texture."""
    import imbuf
    x, y, fw, fh = frame
    ib = imbuf.load(path)
    try:
        if (fw, fh) != (width, height):      # imbuf rows run from the bottom
            ib.crop(min=(x, height - y - fh), max=(x + fw - 1, height - y - 1))
        side = max(fw, fh)
        ib.resize((max(1, fw * ICON_SIZE // side), max(1, fh * ICON_SIZE // side)),
                  method="FAST")                 # nearest: pixel art stays sharp
        ib.file_type = "PNG"
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            imbuf.write(ib, filepath=tmp)
            with open(tmp, "rb") as f:
                return f.read()
        finally:
            os.remove(tmp)
    finally:
        ib.free()


def _store(name: str, pixels) -> int:
    previews = _state["previews"]
    preview = previews[name] if name in previews else previews.new(name)
    preview.icon_size = (ICON_SIZE, ICON_SIZE)
    preview.icon_pixels_float.foreach_set(pixels)
    preview.image_size = (ICON_SIZE, ICON_SIZE)
    preview.image_pixels_float.foreach_set(pixels)
    return preview.icon_id


def _make(kind: str, asset_id: str) -> int:
    from .core.asset_icons import icon_frame, icon_pixels, read_png_rgba
    textures = _state["textures"]
    tex = textures.texture(kind, asset_id) if textures is not None else None
    if not tex:
        return 0
    if tex in _state["by_texture"]:
        return _state["by_texture"][tex]
    pack = textures.pack
    path = pack.texture_path(tex)
    with open(path, "rb") as f:
        data = f.read()
    meta = pack.load_texture_meta(tex)
    pixels = None
    head = read_png_rgba(data, max_rows=0)
    if head is not None and max(head[0], head[1]) > _LARGE:
        try:
            small = _shrunk_frame_png(path, head[0], head[1], icon_frame(head[0], head[1], meta))
            pixels = icon_pixels(small, None, ICON_SIZE) if small else None
        except Exception:  # noqa: BLE001 — fall back to decoding the whole texture
            log.debug("McMax: imbuf icon for %s failed", tex, exc_info=True)
    if pixels is None:
        pixels = icon_pixels(data, meta, ICON_SIZE)
    if pixels is None:
        return 0
    icon_id = _store(tex, pixels)
    _state["by_texture"][tex] = icon_id
    return icon_id


# ---------------------------------------------------------------------------
# pack and mod pictures
# ---------------------------------------------------------------------------

def _is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def picture_icon(context, source: str) -> int:
    """Preview icon of a pack/mod picture: an http(s) logo URL, or a resource pack / mod on disk
    (its pack.png or logo). 0 while it loads or when there is none."""
    source = (source or "").strip()
    if _state["previews"] is None or not source:
        return 0
    if not _is_url(source):
        source = os.path.abspath(bpy.path.abspath(source))
    elif not getattr(bpy.app, "online_access", True):
        return 0                    # a logo URL is fetched only with online access allowed
    found = _pictures["icons"].get(source)
    if found is not None:
        return found
    if source in _pictures["failed"] or source in _pictures["pending"]:
        return 0
    try:
        from .preferences import get_prefs, resolve_cache_dir
        cache_dir = resolve_cache_dir(get_prefs(context))
    except (KeyError, AttributeError, OSError):
        return 0
    _pictures["pending"].add(source)
    _pictures["jobs"].put((source, cache_dir))
    worker = _pictures["worker"]
    if worker is None or not worker.is_alive():
        _pictures["worker"] = threading.Thread(target=_fetch_loop, args=(_pictures,), daemon=True)
        _pictures["worker"].start()
    _ensure_timer()
    return 0


def _fetch(source: str, cache_dir: str):
    """Worker thread: the picture of a source as a local image file, or None. Plain Python only
    (no bpy)."""
    folder = os.path.join(cache_dir, "icons")
    os.makedirs(folder, exist_ok=True)
    if _is_url(source):
        ext = os.path.splitext(urllib.parse.urlparse(source).path)[1].lower() or ".img"
        dest = os.path.join(folder, hashlib.sha1(source.encode("utf-8")).hexdigest() + ext)
        if not os.path.isfile(dest):
            from .core.modrinth import download_file
            download_file(source, dest, timeout=_DOWNLOAD_TIMEOUT)
        return dest
    from .core.source_icons import RULES_VERSION, source_icon
    st = os.stat(source)
    key = f"{source}|{st.st_mtime_ns}|{st.st_size}|{RULES_VERSION}".encode("utf-8")
    base = os.path.join(folder, hashlib.sha1(key).hexdigest())
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".none"):
        if os.path.isfile(base + ext):
            return None if ext == ".none" else base + ext
    found = source_icon(source)
    if found is None:
        open(base + ".none", "wb").close()      # remember: this source has no picture
        return None
    data, name = found
    dest = base + (os.path.splitext(name)[1].lower() or ".png")
    with open(dest + ".part", "wb") as f:
        f.write(data)
    os.replace(dest + ".part", dest)
    return dest


def _fetch_loop(pictures):
    while True:
        source, cache_dir = pictures["jobs"].get()
        try:
            path = _fetch(source, cache_dir)
        except Exception:  # noqa: BLE001 — offline or unreadable: no picture
            log.debug("McMax: picture for %s failed", source, exc_info=True)
            path = None
        pictures["done"].put((source, path))


def _make_picture(source: str, path: str) -> int:
    import imbuf
    from .core.asset_icons import icon_pixels
    ib = imbuf.load(path)
    try:
        width, height = ib.size
        data = _shrunk_png(ib, width, height)
    finally:
        ib.free()
    pixels = icon_pixels(data, None, ICON_SIZE, frames=False)
    return _store("picture:" + source, pixels) if pixels else 0


# ---------------------------------------------------------------------------
# timer
# ---------------------------------------------------------------------------

def _redraw():
    wm = bpy.context.window_manager
    for window in wm.windows if wm else ():
        for area in window.screen.areas:
            if area.type in ("VIEW_3D", "PREFERENCES"):
                area.tag_redraw()


def _work():
    """Timer: make pictures the worker fetched and queued texture icons for a short time slice,
    then redraw the panels."""
    if _state["previews"] is None:
        return None
    start = time.perf_counter()
    made = False
    while time.perf_counter() - start < _TIME_BUDGET:
        try:
            source, path = _pictures["done"].get_nowait()
        except queue.Empty:
            break
        _pictures["pending"].discard(source)
        icon_id = 0
        if path:
            try:
                icon_id = _make_picture(source, path)
            except Exception:  # noqa: BLE001 — an unreadable picture just has no icon
                log.debug("McMax: picture icon for %s failed", source, exc_info=True)
        if icon_id:
            _pictures["icons"][source] = icon_id
        else:
            _pictures["failed"].add(source)
        made = True
    todo = _state["queue"]
    while todo and time.perf_counter() - start < _TIME_BUDGET:
        item = todo.pop(0)
        try:
            icon_id = _make(*item)
        except Exception:  # noqa: BLE001 — an unreadable texture just has no icon
            log.debug("McMax: icon for %s failed", item, exc_info=True)
            icon_id = 0
        if icon_id:
            _state["icons"][item] = icon_id
        else:
            _state["failed"].add(item)
        made = True
    if made:
        _redraw()
    if todo or not _pictures["done"].empty():
        return 0.01
    return 0.1 if _pictures["pending"] else None


def release() -> None:
    """Drop the texture lookups (and with them the source stack they hold) so its archives can
    be closed; made again on the next icon asked for. The icons already made stay."""
    _state.update(textures=None, released=True, queue=[])


def register():
    _state["previews"] = bpy.utils.previews.new()


def unregister():
    if bpy.app.timers.is_registered(_work):
        bpy.app.timers.unregister(_work)
    if _state["previews"] is not None:
        bpy.utils.previews.remove(_state["previews"])
    _state.update(previews=None, key=None, textures=None, icons={}, by_texture={},
                  failed=set(), queue=[], released=False)
    _pictures["icons"].clear()
    _pictures["failed"].clear()
    _pictures["pending"].clear()
