# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""The cache folder, made safe to write into and to clear.

Pure Python (no bpy). The folder the user picks in Preferences is never the cache itself: the
add-on works in a subfolder of its own (`<picked>/mcmax_cache`), marked with a `.mcmax_cache`
file when the add-on creates it. Clearing the cache deletes only inside a folder that carries
that mark, never follows links or junctions out of it, and refuses a drive root, a system
folder or a path that does not resolve (a `//` relative path of an unsaved file). So a wrong
path in Preferences — empty, `C:\\`, `/`, the user's home — can at worst create one empty
`mcmax_cache` folder; it can never make "Clear cache" delete anything else.
"""

from __future__ import annotations

import functools
import os
import stat
import time
from typing import Optional

SUBDIR = "mcmax_cache"           # the add-on's own folder inside the picked one
MARKER = ".mcmax_cache"          # file that says "this folder is a McMax cache"
_MARKER_TEXT = ("This folder is the cache of the McMax Blender add-on. Everything in it can be "
                "deleted by the add-on's Clear cache.\n")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _is_fs_root(path: str) -> bool:
    """A drive or filesystem root (`C:\\`, `/`, `\\\\server\\share`)."""
    p = os.path.realpath(path)
    drive, rest = os.path.splitdrive(p)
    return os.path.dirname(p) == p or rest.strip("\\/") == ""


@functools.lru_cache(maxsize=1)
def _protected() -> frozenset:
    """Folders that must never be a cache or hold the add-on's deletions: system and program
    folders, the user profiles folder, the user's home and its well-known children. The cache
    may live BELOW the home, Documents etc. (in its own subfolder), never AT them.

    Computed once: resolving these ~25 paths costs a few milliseconds, and the panels ask on
    every redraw."""
    env = os.environ
    found = []
    for var in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432",
                "ProgramData", "PUBLIC", "ALLUSERSPROFILE", "APPDATA", "LOCALAPPDATA",
                "USERPROFILE", "HOME", "TEMP", "TMP"):
        if env.get(var):
            found.append(env[var])
    home = os.path.expanduser("~")
    found.append(home)
    found.append(os.path.dirname(home))                    # C:\Users, /home, /Users
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos", "OneDrive"):
        found.append(os.path.join(home, name))
    if os.name != "nt":
        found += ["/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/proc", "/root",
                  "/sbin", "/srv", "/sys", "/usr", "/var", "/tmp", "/private", "/System",
                  "/Library", "/Applications", "/Volumes", "/home", "/Users", "/mnt", "/media"]
    return frozenset(_norm(p) for p in found if p)


MISSING = "The cache folder does not exist (or its drive is not connected): pick a folder"


def folder_problem(path: str) -> Optional[str]:
    """Why `path` (already made absolute by the caller) cannot hold the cache, or None.

    The folder must exist: the add-on only ever creates its own `mcmax_cache` inside it, never
    the picked folder or its parents (a mistyped path, a drive that is not connected)."""
    if not path or not path.strip():
        return "No cache folder set"
    if path.startswith("//") or not os.path.isabs(path):
        return "The cache folder must be an absolute path (save the file or pick a folder)"
    if os.path.exists(path) and not os.path.isdir(path):
        return "The cache path is a file, not a folder"
    if _is_fs_root(path):
        return "A drive root cannot be the cache folder: pick or create a folder"
    if _norm(path) in _protected():
        return "A system or user folder cannot be the cache folder: pick a folder of its own"
    if not os.path.isdir(path):
        return MISSING
    return None


def root_for(picked: str) -> str:
    """The add-on's cache folder for a folder picked in Preferences: its `mcmax_cache`
    subfolder (the picked folder itself when it is already one)."""
    picked = os.path.normpath(picked)
    if os.path.basename(picked).lower() == SUBDIR:
        return picked
    return os.path.join(picked, SUBDIR)


def is_marked(root: str) -> bool:
    return os.path.isfile(os.path.join(root, MARKER))


def ensure(root: str, adopt: bool = False) -> str:
    """Create the cache folder and mark it as the add-on's. A folder that already exists
    without the mark is marked only when it is empty, or when `adopt` says it is known to be
    the add-on's own (the default cache under Blender's datafiles) — a foreign folder that
    happens to have the name never becomes clearable."""
    created = not os.path.isdir(root)
    os.makedirs(root, exist_ok=True)
    if not is_marked(root) and (created or adopt or not os.listdir(root)):
        try:
            with open(os.path.join(root, MARKER), "w", encoding="utf-8") as fh:
                fh.write(_MARKER_TEXT)
        except OSError:
            pass
    return root


def clear_problem(root: str) -> Optional[str]:
    """Why `root` must not be cleared, or None when it is a marked mcmax cache folder."""
    if not root or not os.path.isabs(root):
        return "The cache folder is not an absolute path"
    if not os.path.isdir(root):
        return "The cache folder does not exist"
    if _is_fs_root(root) or _norm(root) in _protected():
        return "Refusing to clear a drive root or a system/user folder"
    if os.path.islink(root) or _is_junction(root):
        return "The cache folder is a link; refusing to clear through it"
    if not is_marked(root):
        return f"The folder has no {MARKER} mark, so it is not cleared"
    return None


def _is_junction(path: str) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            return bool(isjunction(path))
        except OSError:
            return False
    try:                                   # Python < 3.12: a reparse point that is no symlink
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _remove_tree(path: str, errors: list) -> int:
    """Delete a folder's contents and the folder, never following links/junctions (those are
    unlinked themselves). Returns the bytes freed."""
    freed = 0
    try:
        entries = list(os.scandir(path))
    except OSError as exc:
        errors.append(f"{path}: {exc}")
        return 0
    for entry in entries:
        freed += _remove_entry(entry.path, errors)
    try:
        os.rmdir(path)
    except OSError as exc:
        errors.append(f"{path}: {exc}")
    return freed


def _remove_entry(path: str, errors: list) -> int:
    try:
        if os.path.islink(path) or _is_junction(path):
            # a link: remove the link, never what it points to (a directory link or junction
            # on Windows goes with rmdir, which does not touch the target)
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)
            return 0
        if os.path.isdir(path):
            return _remove_tree(path, errors)
        size = os.path.getsize(path)
        os.remove(path)
        return size
    except OSError as exc:
        errors.append(f"{path}: {exc}")
        return 0


def clear(root: str, keep=()) -> tuple:
    """Delete everything in the cache folder but its mark and the names in `keep`. Returns
    (bytes freed, [error lines]). Raises ValueError (with the reason) when the folder is not a
    marked mcmax cache — nothing is deleted then."""
    problem = clear_problem(root)
    if problem:
        raise ValueError(problem)
    errors: list = []
    freed = 0
    keep = {k.lower() for k in keep} | {MARKER}
    for entry in list(os.scandir(root)):
        if entry.name.lower() in keep:
            continue
        freed += _remove_entry(entry.path, errors)
    return freed, errors


_SIZES: dict = {}


def folder_size(root: str, max_age: float = 10.0) -> int:
    """Total size of the files under `root`, not following links; memoized for `max_age`
    seconds (the Preferences panel asks on every redraw)."""
    now = time.monotonic()
    hit = _SIZES.get(root)
    if hit is not None and now - hit[0] < max_age:
        return hit[1]
    total = 0
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_symlink() or _is_junction(e.path):
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                else:
                    total += e.stat(follow_symlinks=False).st_size
            except OSError:
                pass
    _SIZES[root] = (now, total)
    return total


def forget_size(root: str) -> None:
    _SIZES.pop(root, None)
