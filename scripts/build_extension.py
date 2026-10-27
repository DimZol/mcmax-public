#!/usr/bin/env python3
"""Build the extension zip into dist/.

With Blender available (PATH, the BLENDER environment variable or a usual install folder) it
runs the official `blender --command extension build`, which validates the manifest and honours
its `[build] paths_exclude_pattern`. Otherwise it zips the contents of mcmax/ itself, skipping
the same paths (a valid extension archive: the manifest at the archive root). The McMax Extras
pack (mcmax/extras.bin) is rebuilt from extras/ first (scripts/build_extras.py).

    python scripts/build_extension.py            # Blender if found, else the zip fallback
    python scripts/build_extension.py --zip      # always the zip fallback
"""

import fnmatch
import glob
import os
import shutil
import subprocess
import sys
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(REPO, "mcmax")
DIST = os.path.join(REPO, "dist")

# Mirrors [build] paths_exclude_pattern of blender_manifest.toml.
_EXCLUDE_DIRS = {"__pycache__", ".git", "cache"}
_EXCLUDE_FILES = ("*.zip", "*.pyc")

_BLENDER_GLOBS = (
    r"C:\Program Files\Blender Foundation\Blender*\blender.exe",
    r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
    "/Applications/Blender.app/Contents/MacOS/Blender",
    "/usr/bin/blender",
    "/snap/bin/blender",
)


def find_blender():
    env = os.environ.get("BLENDER")
    if env and os.path.isfile(env):
        return env
    found = shutil.which("blender")
    if found:
        return found
    for pattern in _BLENDER_GLOBS:
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


def manifest_version() -> str:
    with open(os.path.join(PKG, "blender_manifest.toml"), encoding="utf-8") as f:
        for line in f:
            if line.strip().startswith("version"):
                return line.split("=", 1)[1].strip().strip('"')
    return "0"


def build_with_blender(blender: str) -> bool:
    os.makedirs(DIST, exist_ok=True)
    rc = subprocess.call([blender, "--factory-startup", "--command", "extension", "build",
                          "--source-dir", PKG, "--output-dir", DIST])
    return rc == 0


def build_with_zip() -> bool:
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, f"mcmax-{manifest_version()}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(PKG):
            dirs[:] = sorted(d for d in dirs if d not in _EXCLUDE_DIRS)
            for f in sorted(files):
                if any(fnmatch.fnmatch(f, p) for p in _EXCLUDE_FILES):
                    continue
                full = os.path.join(root, f)
                z.write(full, os.path.relpath(full, PKG))   # manifest at the archive root
    print(f"Built (zip fallback): {out}")
    return True


def main() -> int:
    # the hidden McMax Extras pack, from extras/ (kept as it is without that folder)
    rc = subprocess.call([sys.executable, os.path.join(REPO, "scripts", "build_extras.py")])
    if rc != 0:
        return rc
    if "--zip" not in sys.argv:
        blender = find_blender()
        if blender:
            print(f"Blender: {blender}")
            return 0 if build_with_blender(blender) else 1
        print("Blender not found - using the zip fallback.")
    return 0 if build_with_zip() else 1


if __name__ == "__main__":
    raise SystemExit(main())
