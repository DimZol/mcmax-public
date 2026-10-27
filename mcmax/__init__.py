# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""McMax — Blender add-on (extension) for adding Minecraft assets to a scene.

Metadata comes from blender_manifest.toml (an extension for Blender 5.2+).
This module only registers/unregisters the submodules.
"""

from . import preferences, properties, operators, ops_sources, icons, scan, ui

_modules = (preferences, properties, operators, ops_sources, icons, scan, ui)


def register():
    for m in _modules:
        m.register()


def unregister():
    operators.release_sources()          # the archives the UI kept open
    for m in reversed(_modules):
        m.unregister()
