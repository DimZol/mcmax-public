"""Survey the mob variation constructor over resource packs (no Blender needed).

For every mob of a Minecraft 26.1+ client jar, and for each resource pack stacked alone over
that jar, runs core.mob_variants.configure with default choices and reports: errors, mobs
without geometry, axis and option counts, mobs whose model a pack replaces, and textures the
baked mobs reference that no source has.

    python scripts/survey_mob_packs.py --jar <client.jar> --cache <cache dir> [pack.zip ...]

--cache is the addon cache (jar model extraction and the CEM template dataset live there).
Without packs only vanilla is surveyed.
"""

import argparse
import collections
import logging
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax"))

from core import jar_models, mob_variants  # noqa: E402
from core.mc_model import LayeredResourcePack, ZipResourcePack, open_resource_pack  # noqa: E402
from core.vanilla import resource_pack_format  # noqa: E402


def survey(pack, mobs, layers, cache_dir):
    stats = collections.Counter()
    errors, empty, missing = [], [], collections.Counter()
    slowest = (0.0, "")
    for mob in mobs:
        t = time.time()
        try:
            cfg = mob_variants.configure(pack, mob, layers, {}, cache_dir)
        except Exception as exc:  # noqa: BLE001 — report and go on
            errors.append((mob, repr(exc)[:100]))
            continue
        slowest = max(slowest, (time.time() - t, mob))
        if cfg.geo is None or not cfg.geo.faces:
            empty.append(mob)
            continue
        stats["axes"] += len(cfg.axes)
        stats["options"] += sum(len(a.options) for a in cfg.axes)
        stats["model axes"] += any(a.id == "model" for a in cfg.axes)
        textures = {f.texture for f in cfg.geo.faces}
        textures |= {o for f in cfg.geo.faces for o, _glow in f.overlays}
        for tex in textures:
            path = pack.texture_path(tex)
            if not (path and os.path.isfile(path)):
                missing[tex] += 1
    return stats, errors, empty, missing, slowest


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--jar", required=True, help="Minecraft 26.1+ client jar")
    ap.add_argument("--cache", required=True, help="addon cache folder")
    ap.add_argument("packs", nargs="*", help="resource packs (.zip or folders)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    layers = jar_models.load_layers(args.jar, args.cache)
    if not layers:
        sys.exit("the jar has no readable entity models (Minecraft 26.1+ is required)")
    mobs = jar_models.mob_ids(layers)
    fmt = resource_pack_format(args.jar)
    extract = tempfile.mkdtemp(prefix="mcmax_survey_")
    for pack_path in [None] + args.packs:
        sources = [open_resource_pack(pack_path, cache_dir=extract, pack_format=fmt)] if pack_path else []
        pack = LayeredResourcePack(sources + [ZipResourcePack(args.jar, cache_dir=extract)])
        t = time.time()
        stats, errors, empty, missing, slowest = survey(pack, mobs, layers, args.cache)
        name = os.path.basename(pack_path) if pack_path else "vanilla"
        print(f"{name}: {len(mobs)} mobs in {time.time() - t:.1f}s (slowest {slowest[1]} "
              f"{slowest[0]:.2f}s), errors {len(errors)}, empty {len(empty)}, "
              f"axes {stats['axes']}, options {stats['options']}, "
              f"pack models {stats['model axes']}, missing textures {len(missing)}")
        for mob, err in errors[:10]:
            print(f"   error {mob}: {err}")
        if empty:
            print(f"   empty: {', '.join(empty[:20])}")
        for tex, n in missing.most_common(10):
            print(f"   missing texture {tex} ({n})")


if __name__ == "__main__":
    main()
