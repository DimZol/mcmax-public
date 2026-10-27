# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""McMax Extras: an optional source that shows up once the "Don't touch" checkbox in the
Preferences has been clicked through all of its warnings.

The unlock is a marker file in the add-on's user folder (not in Blender's preferences, which
are lost when they are not saved), so it survives restarts and updates of the add-on; deleting
the file hides the source again.

The source is a resource pack shipped scrambled as `extras.bin` (core/extras_pack.py), so the
extension zip does not show its models. Once found it is extracted into "McMax Extras" in the
add-on's user folder and read from there under the user's packs; a newer add-on brings a new
pack, which replaces the folder.
"""

import logging
import os
import shutil

import bpy

from .core import extras_pack
from .preferences import user_dir

log = logging.getLogger("mcmax")

# What the checkbox says after each click; one click past the last one unlocks the source.
LABELS = (
    "Don't touch",
    "Don't touch. Really",
    "I said don't touch",
    "There is nothing here",
    "Nothing. At all",
    "You will break something",
    "This voids your warranty",
    "Creepers hate this checkbox",
    "Stop. Please",
    "Fine. One more and it's on you",
    "Last chance",
)

TITLE = "McMax Extras"
_MARKER = "extras_unlocked"
_STAMP = ".stamp"
_unlocked = None          # cached once the marker has been looked for
_folder = None            # (path or None,) once the pack has been looked at this session


def is_unlocked() -> bool:
    global _unlocked
    if _unlocked is None:
        base = user_dir()
        _unlocked = bool(base) and os.path.isfile(os.path.join(base, _MARKER))
    return _unlocked


def unlock() -> None:
    """Mark the source as found (kept for this session even when the marker cannot be
    written) and tell the user where it is."""
    global _unlocked
    _unlocked = True
    base = user_dir()
    if base:
        try:
            with open(os.path.join(base, _MARKER), "w", encoding="utf-8") as fh:
                fh.write("You touched it.\n")
        except OSError:
            pass
    bpy.app.timers.register(_announce, first_interval=0.1)


def folder() -> "str | None":
    """The extracted pack (extracted on the first call of a session when it is missing or
    older than the add-on's), or None when it cannot be had."""
    global _folder
    if _folder is None:
        _folder = (_extract(),)
    return _folder[0]


def _extract() -> "str | None":
    blob_path = os.path.join(os.path.dirname(__file__), "extras.bin")
    base = user_dir()
    if not base or not os.path.isfile(blob_path):
        return None
    dest = os.path.join(base, TITLE)
    try:
        with open(blob_path, "rb") as fh:
            blob = fh.read()
        want = extras_pack.stamp(blob)
        try:
            with open(os.path.join(dest, _STAMP), encoding="utf-8") as fh:
                if fh.read().strip() == want:
                    return dest
        except OSError:
            pass
        shutil.rmtree(dest, ignore_errors=True)
        extras_pack.extract(blob, dest)
        with open(os.path.join(dest, _STAMP), "w", encoding="utf-8") as fh:
            fh.write(want)
        return dest
    except (OSError, ValueError):
        log.exception("McMax: %s could not be extracted", TITLE)
        return None


def _announce():
    """A popup in the window the click came from (the Preferences one when it is open)."""
    wm = bpy.context.window_manager
    windows = list(wm.windows)
    if not windows:
        return None
    window = next((w for w in windows
                   if any(a.type == "PREFERENCES" for a in w.screen.areas)), windows[0])

    def draw(menu, _context):
        col = menu.layout.column()
        col.label(text=f"A new source is available: {TITLE}")
        col.label(text="3D Viewport > N panel > McMax > Sources")

    with bpy.context.temp_override(window=window):   # the Preferences' screen is temporary
        wm.popup_menu(draw, title="You touched it", icon="INFO")
    for w in windows:                       # the Sources panel gets its new sub-panel
        for area in w.screen.areas:
            area.tag_redraw()
    return None
