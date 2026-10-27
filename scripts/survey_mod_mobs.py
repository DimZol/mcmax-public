"""Survey the mobs and entity models mod jars carry (no Blender needed).

For every mod jar, runs core.mod_models over it with the given client jar and reports: the
mod's metadata, how many layers each geometry source produced (vanilla builder code,
constructor-built box models, Tabula files), extraction failures, and models whose result
looks degenerate (no cubes at all, or every part sitting at the origin — the sign of a
misread pose).

With --mobs it also runs core.mod_mobs and reports the mobs it links out of the mod: how many
of the mod's entities became mobs, on which signal their model and skin were chosen, the ones
that had to fall back to the texture size (where a Model axis is the answer, not a guess), and
how many poses the GeckoLib animation files add. Pass --list to print every mob.

    python scripts/survey_mod_mobs.py --jar <client.jar> [--cache <cache dir>]
                                      [--mobs] [--list] [mod.jar ... | --mods <dir>]

--cache is the addon cache; with it the extraction is cached like the addon does it.
"""

import argparse
import collections
import logging
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "mcmax"))

from core import mod_mobs, mod_models  # noqa: E402
from core.mc_model import LayeredResourcePack, ZipResourcePack, open_resource_pack  # noqa: E402


def totals(part, depth=0):
    """(cubes, parts, deepest level, non-zero pivots) of a part tree."""
    cubes, parts = len(part["cubes"]), 1
    deepest = depth
    moved = 1 if any(abs(v) > 1e-6 for v in part["pose"][:6]) else 0
    for _name, child in part["children"]:
        c, p, d, m = totals(child, depth + 1)
        cubes, parts, deepest, moved = cubes + c, parts + p, max(deepest, d), moved + m
    return cubes, parts, deepest, moved


def survey_mobs(jar_path, client_jar, cache_dir, extract_dir, show_list):
    """Run the linker over one mod jar and report what it made of the mod's entities."""
    sources = [open_resource_pack(jar_path, cache_dir=extract_dir)]
    if client_jar:
        sources.append(ZipResourcePack(client_jar, cache_dir=extract_dir))
    pack = LayeredResourcePack(sources)
    started = time.time()
    found = mod_mobs.jar_mobs(jar_path, pack, client_jar, cache_dir)
    took = time.time() - started
    index = mod_mobs.load_index(jar_path, None, cache_dir)
    why = collections.Counter(m.models[0].why.split("+")[0] for m in found)
    stats = collections.Counter(mobs=len(found), entities=len(index.entities))
    stats.update({f"model by {k}": v for k, v in why.items()})
    stats["skins"] = sum(len(m.skins) for m in found)
    stats["with layers"] = sum(1 for m in found if m.extra_layers)
    poses = {m.entity_id: mod_mobs.model_poses(pack, m.model or "") for m in found}
    stats["poses"] = sum(len(p) for p in poses.values())
    stats["with poses"] = sum(1 for p in poses.values() if p)
    stats["emissive"] = len(mod_mobs.emissive_textures(index))
    print(f"   mobs {len(found)} of {len(index.entities)} entities in {took:.1f}s, "
          f"models by {dict(why)}, "
          f"{stats['skins']} skins, {stats['with layers']} with extra layers, "
          f"{stats['poses']} animation poses on {stats['with poses']} mobs, "
          f"{stats['emissive']} emissive textures")
    if show_list:
        for m in found:
            extra = f" +{len(poses[m.entity_id])} poses" if poses[m.entity_id] else ""
            print(f"      {m.entity_id:28s} {m.models[0].ref:44s} "
                  f"{m.models[0].why:22s} {m.skin} ({len(m.skins)} skins){extra}")
    return stats


def survey(jar_path, client_jar, cache_dir):
    info = mod_models.mod_info(jar_path)
    name = os.path.basename(jar_path)
    if info is None:
        print(f"{name}: not a mod jar")
        return collections.Counter()
    started = time.time()
    if cache_dir:
        layers = mod_models.load_layers(jar_path, client_jar, cache_dir)
        failures = []
    else:
        layers, failures = mod_models.extract_layers(jar_path, client_jar)
    took = time.time() - started

    stats = collections.Counter()
    degenerate = []
    for key, layer in layers.items():
        cubes, parts, deepest, moved = totals(layer["root"])
        stats[layer["source"]] += 1
        stats["cubes"] += cubes
        stats["parts"] += parts
        stats["deepest"] = max(stats["deepest"], deepest)
        if not cubes:
            degenerate.append((key, "no cubes"))
        elif parts > 3 and moved <= 1:
            degenerate.append((key, f"{parts} parts, none posed"))
        if layer.get("texture_size") is None:
            stats["no texture size"] += 1
    by_source = {s: stats[s] for s in ("java", "citadel", "tabula") if stats[s]}
    print(f"{name}: {info.loader} {info.mod_id or '?'} "
          f"mc={info.mc_version or '?'}: {len(layers)} layers {by_source} in {took:.1f}s, "
          f"{stats['cubes']} cubes, {stats['parts']} parts, deepest {stats['deepest']}, "
          f"failures {len(failures)}, no texture size {stats['no texture size']}")
    for key, why in degenerate[:8]:
        print(f"   degenerate {key}: {why}")
    for where, msg in failures[:8]:
        print(f"   failed {where}: {msg[:110]}")
    stats["layers"] = len(layers)
    stats["failures"] = len(failures)
    stats["degenerate"] = len(degenerate)
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--jar", help="Minecraft client jar (needed for the interpreted sources)")
    ap.add_argument("--cache", help="addon cache folder (caches the extraction)")
    ap.add_argument("--mods", help="folder of mod jars to survey")
    ap.add_argument("--mobs", action="store_true", help="also link the models to the mod's mobs")
    ap.add_argument("--list", action="store_true", dest="show_list",
                    help="print every mob (with --mobs)")
    ap.add_argument("jars", nargs="*", help="mod jars")
    args = ap.parse_args()
    logging.basicConfig(level=logging.ERROR)

    paths = list(args.jars)
    if args.mods:
        paths += [os.path.join(args.mods, f) for f in sorted(os.listdir(args.mods))
                  if f.endswith(".jar")]
    if not paths:
        sys.exit("no mod jars given (pass them as arguments or use --mods)")
    if not args.jar:
        print("no --jar: only Tabula models will be read\n")

    total = collections.Counter()
    started = time.time()
    extract_dir = tempfile.mkdtemp(prefix="mcmax_mod_survey_")
    for path in paths:
        stats = survey(path, args.jar, args.cache)
        if args.mobs and stats.get("layers") is not None:
            stats.update(survey_mobs(path, args.jar, args.cache, extract_dir, args.show_list))
        total.update(stats)
    print(f"\ntotal: {total['layers']} layers "
          f"({total['java']} java, {total['citadel']} citadel, {total['tabula']} tabula), "
          f"{total['cubes']} cubes, {total['failures']} failures, "
          f"{total['degenerate']} degenerate, {time.time() - started:.0f}s")
    if args.mobs:
        by = {k[len("model by "):]: v for k, v in sorted(total.items())
              if k.startswith("model by ")}
        print(f"mobs: {total['mobs']} of {total['entities']} entities, models by {by}, "
              f"{total['skins']} skins, {total['with layers']} with extra layers, "
              f"{total['poses']} animation poses on {total['with poses']} mobs, "
              f"{total['emissive']} emissive textures")


if __name__ == "__main__":
    main()
