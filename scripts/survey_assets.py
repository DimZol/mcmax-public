#!/usr/bin/env python3
"""Offline asset survey: bake every block / item / entity a mod or resource pack ships and
report what fails, so support gaps can be measured on real content without Blender.

Usage:
    python scripts/survey_assets.py --vanilla-dir <dir with MC client jars> --out <dir> \
        [--cache <texture cache dir>] [--limit N] mod1.jar mod2.jar ...

Each source is layered over the vanilla client jar matching its Minecraft version (guessed from
the file name: 1.20.x / 1.21.x / 26.x). Results go to `<out>/<source>.json`; a text summary is
printed at the end. Pure core code only (no bpy), so it runs with a plain Python interpreter.
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import multiprocessing
import os
import re
import sys
import time
import traceback

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _import_core_without_bpy() -> None:
    """Register a bare `mcmax` package so `mcmax.core.*` imports without running the add-on's
    `__init__` (which needs bpy)."""
    import types
    if "mcmax" not in sys.modules:
        pkg = types.ModuleType("mcmax")
        pkg.__path__ = [os.path.join(REPO, "mcmax")]
        sys.modules["mcmax"] = pkg


_import_core_without_bpy()


class _Collector(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        try:
            self.records.append(record.getMessage())
        except Exception:  # noqa: BLE001
            self.records.append(str(record.msg))


def _guess_mc(name: str) -> str:
    n = name.lower()
    m = re.search(r"(?<![\d.])(26\.\d+)", n)
    if m:
        return "26.1"
    if re.search(r"1\.20", n):
        return "1.20.1"
    if re.search(r"1\.19", n):
        return "1.19.2"
    return "1.21.1"


def _find_vanilla(vanilla_jars: dict, mc: str):
    if mc in vanilla_jars:
        return vanilla_jars[mc]
    # closest release with the same major.minor
    pref = ".".join(mc.split(".")[:2])
    for k in sorted(vanilla_jars, reverse=True):
        if k.startswith(pref):
            return vanilla_jars[k]
    return None


def _classify(geo, pack, tex_cache: dict) -> dict:
    """Face stats of a bake: count, untextured faces, faces whose texture file is missing."""
    faces = len(geo.faces)
    untextured = 0
    missing = set()
    for f in geo.faces:
        t = f.texture
        if not t:
            untextured += 1
            continue
        ok = tex_cache.get(t)
        if ok is None:
            try:
                p = pack.texture_path(t)
                ok = bool(p and os.path.isfile(p))
            except Exception:  # noqa: BLE001
                ok = False
            tex_cache[t] = ok
        if not ok:
            missing.add(t)
    return {"faces": faces, "untextured": untextured, "missing_tex": sorted(missing)[:5]}


def survey_source(args) -> str:
    src, vanilla, cache, out_dir, limit = args
    from mcmax.core.mc_model import LayeredResourcePack, open_resource_pack
    from mcmax.core.blockstates import bake_block_full
    from mcmax.core.item_model import bake_item
    from mcmax.core import entity_import

    log = logging.getLogger("mcmax")
    log.propagate = False
    coll = _Collector()
    log.addHandler(coll)
    log.setLevel(logging.WARNING)

    own = open_resource_pack(src, cache_dir=cache)
    layers = [own] + ([open_resource_pack(vanilla, cache_dir=cache)] if vanilla else [])
    pack = LayeredResourcePack(layers)
    tex_cache: dict = {}
    result = {"source": os.path.basename(src), "vanilla": os.path.basename(vanilla or ""),
              "blocks": {}, "items": {}, "entities": {}}

    def run(kind, key, fn):
        coll.records.clear()
        t0 = time.time()
        try:
            geo = fn()
            rec = _classify(geo, pack, tex_cache)
            rec["status"] = "ok" if rec["faces"] else "empty"
            if rec["faces"] and (rec["untextured"] or rec["missing_tex"]):
                rec["status"] = "tex"
        except Exception as e:  # noqa: BLE001
            rec = {"status": "error", "error": f"{type(e).__name__}: {e}"[:300],
                   "where": traceback.extract_tb(e.__traceback__)[-1].name}
        if coll.records:
            rec["warnings"] = list(dict.fromkeys(coll.records))[:5]
            if rec["status"] == "ok":
                rec["status"] = "warn"
        rec["ms"] = int((time.time() - t0) * 1000)
        result[kind][key] = rec

    blocks = sorted(set(own.list_blockstates()))
    items = sorted(set(own.list_items()))
    if limit:
        blocks, items = blocks[:limit], items[:limit]
    for b in blocks:
        run("blocks", b, lambda b=b: bake_block_full(b, pack))
    for it in items:
        run("items", it, lambda it=it: bake_item(it, pack))
    for spec in entity_import.discover_specs(own):
        def build(spec=spec):
            geo, _rot = spec.build(pack, None)
            return geo
        run("entities", spec.id, build)

    name = os.path.splitext(os.path.basename(src))[0]
    with open(os.path.join(out_dir, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    return name


def summarize(out_dir: str) -> None:
    for fn in sorted(os.listdir(out_dir)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(out_dir, fn), encoding="utf-8") as f:
            r = json.load(f)
        print("=" * 100)
        print(f"{r['source']}  (vanilla {r['vanilla']})")
        for kind in ("blocks", "items", "entities"):
            recs = r[kind]
            if not recs:
                continue
            st = collections.Counter(v["status"] for v in recs.values())
            print(f"  {kind:9} total={len(recs):5} " + " ".join(f"{k}={v}" for k, v in st.most_common()))
            reasons = collections.Counter()
            examples = {}
            for k, v in recs.items():
                if v["status"] == "ok":
                    continue
                if v["status"] == "error":
                    reason = "error " + re.sub(r"[\w:/.\-]+\.json|'[^']*'", "<x>", v["error"])[:90]
                elif v["status"] == "empty":
                    reason = "empty " + (v.get("warnings", ["(no warning)"])[0][:90])
                elif v["status"] == "tex":
                    reason = "tex " + ("untextured faces" if v["untextured"] else "missing file")
                else:
                    reason = "warn " + v["warnings"][0][:90]
                reason = re.sub(r"\b[a-z0-9_]+:[a-z0-9_/.\-]+", "<id>", reason)
                reasons[reason] += 1
                examples.setdefault(reason, k)
            for reason, n in reasons.most_common(12):
                print(f"      {n:5}  {reason}   e.g. {examples[reason]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("sources", nargs="*")
    ap.add_argument("--vanilla-dir", action="append", default=[],
                    help="folder(s) searched recursively for Minecraft client jars")
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--summary-only", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if not a.summary_only:
        from mcmax.core import vanilla as vmod
        jars = vmod.find_minecraft_jars(a.vanilla_dir or None)
        cache = a.cache or os.path.join(a.out, "_cache")
        work = []
        for s in a.sources:
            mc = _guess_mc(os.path.basename(s))
            work.append((s, _find_vanilla(jars, mc), cache, a.out, a.limit))
            print(f"{os.path.basename(s)} -> vanilla {mc}: {work[-1][1]}")
        with multiprocessing.Pool(a.jobs) as pool:
            for name in pool.imap_unordered(survey_source, work):
                print("done", name, flush=True)
    summarize(a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
