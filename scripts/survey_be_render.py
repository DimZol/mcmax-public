#!/usr/bin/env python3
"""Offline survey of block-entity renderers (core.be_render): for every block of a mod that
has a renderer, run it in the block's default state and report what it drew — without Blender.

Usage:
    python scripts/survey_be_render.py --vanilla <client.jar> [--cache <dir>] [--out out.json]
        [--block create:mechanical_arm ...] mod.jar [more mods it needs...]

The first jar is surveyed; the others join the class path and the source stack (an add-on
needs Create). JOML, Guava and commons-lang3 are taken from the launchers' libraries.
`--out` writes every recording (parts with their matrices), for a contact sheet.
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import sys
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _import_core_without_bpy() -> None:
    if "mcmax" not in sys.modules:
        pkg = types.ModuleType("mcmax")
        pkg.__path__ = [os.path.join(REPO, "mcmax")]
        sys.modules["mcmax"] = pkg


_import_core_without_bpy()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mods", nargs="+")
    ap.add_argument("--vanilla", required=True, help="the Minecraft client jar")
    ap.add_argument("--cache", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--block", action="append", default=[], help="survey only these blocks")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(message)s")
    from mcmax.core import be_render
    from mcmax.core.blockstates import _renderer_props, _resolve_blockstate
    from mcmax.core.mc_model import LayeredResourcePack, open_resource_pack
    from mcmax.core.mod_models import mod_info

    mods = [open_resource_pack(m, cache_dir=args.cache) for m in args.mods]
    pack = LayeredResourcePack(mods + [open_resource_pack(args.vanilla, cache_dir=args.cache)])
    info = mod_info(args.mods[0])
    if info is None:
        print("not a mod jar:", args.mods[0])
        return 2
    t0 = time.time()
    ctx = be_render._context(pack)
    if ctx is None:
        print("no recorder (JOML missing from the launchers' libraries?)")
        return 2
    blocks = args.block or sorted(b for b in mods[0].list_blockstates() if ":" in b)
    results = []
    stats = collections.Counter()
    reasons = collections.Counter()
    for bid in blocks:
        ns, path = bid.split(":", 1)
        jar = ctx.jar_for(ns, path)
        if jar is None:
            continue
        b = ctx.index(jar, ns).binding(path)
        if b is None:
            continue
        stats["with renderer"] += 1
        bs = _resolve_blockstate(bid, pack) or {}
        props = _renderer_props(bs, {})
        t1 = time.time()
        rec = be_render.record(bid, props, pack)
        dt = time.time() - t1
        if rec is None:
            stats["failed"] += 1
            continue
        if rec.parts:
            stats["drew parts"] += 1
            if rec.complete:
                stats["drew parts, no error"] += 1
        elif rec.complete:
            stats["drew no model, no error"] += 1
        else:
            stats["drew nothing, errors"] += 1
        for e in rec.errors[:3]:
            reasons[e.split(": ", 1)[-1][:100]] += 1
        print(f"{bid:48s} {b.renderer.rsplit('/', 1)[-1]:36s} parts={len(rec.parts):2d} "
              f"errors={len(rec.errors):2d}{' covers' if rec.covers_block else ''} {dt:.2f}s")
        results.append({"block": bid, "props": props, "renderer": b.renderer,
                        "covers_block": rec.covers_block, "errors": rec.errors,
                        "parts": [{"kind": p.kind, "ref": p.ref, "matrix": p.matrix}
                                  for p in rec.parts]})
    print(f"\n{info.label}: {len(blocks)} blocks in {time.time() - t0:.1f} s")
    for k, v in stats.items():
        print(f"  {k:28s} {v}")
    if reasons:
        print("  most frequent errors:")
        for k, v in reasons.most_common(15):
            print(f"    {v:4d}  {k}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
