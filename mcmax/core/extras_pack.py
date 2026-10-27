# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
The McMax Extras pack as one opaque file of the add-on (`extras.bin`).

The hidden source (see the add-on's extras.py) is an ordinary resource pack, but it ships
scrambled so that opening the extension zip does not show its models: the pack is zipped,
compressed and XOR-ed with a fixed key stream behind a magic header. That keeps out a curious
look into the archive, nothing more: the key is in this file.

`scripts/build_extras.py` writes the file from the sources in `extras/`; the add-on extracts it
into a folder of its own once the source has been found, and reads that folder as a pack.

Pure Python (no bpy).
"""

from __future__ import annotations

import hashlib
import io
import os
import posixpath
import zipfile
import zlib

NAMESPACE = "mcmax_extras"
_MAGIC = b"MCMXEX1\0"
_SEED = b"You touched it."


def _keystream(n: int) -> bytes:
    blocks = []
    for i in range((n + 31) // 32):
        blocks.append(hashlib.sha256(_SEED + i.to_bytes(4, "little")).digest())
    return b"".join(blocks)[:n]


def _xor(data: bytes) -> bytes:
    key = _keystream(len(data))
    return (int.from_bytes(data, "little") ^ int.from_bytes(key, "little")).to_bytes(
        len(data), "little")


def encode(files: dict) -> bytes:
    """{"assets/...": bytes} -> the scrambled file. Deterministic: the same files give the
    same bytes (sorted names, fixed timestamps), so a rebuild changes nothing in git."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name in sorted(files):
            z.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)), files[name])
    return _MAGIC + _xor(zlib.compress(buf.getvalue(), 9))


def decode(blob: bytes) -> dict:
    """The scrambled file -> {"assets/...": bytes}. ValueError when it is not one."""
    if not blob.startswith(_MAGIC):
        raise ValueError("not a McMax Extras pack")
    try:
        raw = zlib.decompress(_xor(blob[len(_MAGIC):]))
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            return {name: z.read(name) for name in z.namelist() if not name.endswith("/")}
    except (zlib.error, zipfile.BadZipFile) as exc:
        raise ValueError(f"damaged McMax Extras pack ({exc})") from exc


def stamp(blob: bytes) -> str:
    """What an extracted folder records to know it holds this very pack."""
    return hashlib.sha256(blob).hexdigest()[:16]


def extract(blob: bytes, folder: str) -> None:
    """Write the pack's files into `folder` (created; files of the pack only, never outside
    it)."""
    for name, data in decode(blob).items():
        rel = posixpath.normpath(name)
        if rel.startswith(("../", "/")) or rel == ".." or ":" in rel:
            continue
        path = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
