#!/usr/bin/env python3
"""Smoke test of the built extension inside a real Blender, on a clean profile.

Run it with plain Python; it starts Blender itself in background mode with a temporary user
profile (no user add-ons, no saved preferences), installs the extension zip there and drives
the add-on through its operators:

    python scripts/blender_smoke.py --zip dist/mcmax-<version>.zip --jar path/to/client.jar
        [--blender path/to/blender] [--mod some_mod.jar ...]
        [--mod-block create:mechanical_arm@1.5+rig ...] [--keep]

Checks: the extension installs and enables; the source scan fills the lists; a block, an item,
an entity and a rigged vanilla mob are added with geometry, materials and textures; objects
land in the active collection at the 3D cursor; "Pack textures" packs; online requests are
refused while Blender's online access is off. Exit code 0 when everything passed.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


# ---------------------------------------------------------------------------
# inside Blender
# ---------------------------------------------------------------------------

def _inside(cfg):
    import bpy

    results = []

    def check(name, ok, detail=""):
        results.append({"check": name, "ok": bool(ok), "detail": str(detail)})
        print(("PASS " if ok else "FAIL ") + name + (f" - {detail}" if detail else ""))

    # install + enable
    repo = next((r for r in bpy.context.preferences.extensions.repos
                 if r.module == "user_default"), None)
    if repo is None:
        repo = bpy.context.preferences.extensions.repos.new(name="user_default",
                                                            module="user_default")
    ret = bpy.ops.extensions.package_install_files(filepath=cfg["zip"], repo=repo.module,
                                                   enable_on_install=True)
    addon = "bl_ext.user_default.mcmax"
    check("install + enable", "FINISHED" in ret and addon in bpy.context.preferences.addons,
          ret)
    if addon not in bpy.context.preferences.addons:
        return results
    prefs = bpy.context.preferences.addons[addon].preferences
    prefs.vanilla_path = cfg["jar"]
    prefs.cache_path = cfg["cache"]
    props = bpy.context.scene.mcmax
    for mod in cfg["mods"]:
        props.mod_paths.add().path = mod

    # scan (synchronous in background mode)
    ret = bpy.ops.mcmax.refresh_lists()
    rt = bpy.context.window_manager.mcmax_rt
    check("source scan fills the lists",
          len(rt.block_list) > 100 and len(rt.item_list) > 100 and len(rt.entity_list) > 10,
          f"blocks {len(rt.block_list)}, items {len(rt.item_list)}, "
          f"entities {len(rt.entity_list)}")

    # placement target: a sub-collection, the cursor moved
    coll = bpy.data.collections.new("smoke")
    bpy.context.scene.collection.children.link(coll)
    layer = bpy.context.view_layer.layer_collection.children[coll.name]
    bpy.context.view_layer.active_layer_collection = layer
    bpy.context.scene.cursor.location = (2.0, 3.0, 0.0)
    props.pack_textures = True

    def mesh_of(obj):
        if obj.type == "MESH":
            return obj
        return next((c for c in obj.children if c.type == "MESH"), None)

    def added(label, op, **assign):
        for k, v in assign.items():
            setattr(props, k, v)
        try:
            ret = op()
        except RuntimeError as exc:
            check(label, False, exc)
            return None
        obj = bpy.context.view_layer.objects.active
        mesh = mesh_of(obj) if obj else None
        polys = len(mesh.data.polygons) if mesh else 0
        mats = [s.material for s in mesh.material_slots if s.material] if mesh else []
        images = []
        for m in mats:
            images += [n.image for n in m.node_tree.nodes
                       if getattr(n, "image", None) is not None]
        check(label, "FINISHED" in ret and polys > 0 and mats and images,
              f"{obj.name if obj else None}: {polys} faces, {len(mats)} materials, "
              f"{len(images)} images")
        return obj

    block = added("add block", bpy.ops.mcmax.add_block,
                  add_mode="BLOCK", block_id="oak_stairs[facing=east]")
    if block is not None:
        loc = tuple(round(v, 3) for v in block.location)
        check("block at the 3D cursor in the active collection",
              loc == (2.0, 3.0, 0.0) and coll in block.users_collection, (loc,))
        from bl_ext.user_default.mcmax.core import blender_mesh
        imgs = blender_mesh.object_images(block)
        check("pack textures", imgs and all(i.packed_file is not None for i in imgs),
              [i.name for i in imgs])
    # blocks of the given mods (`create:mechanical_arm@1.5`: at least 1.5 blocks tall, which
    # the arm is only once its renderer has raised it over the base)
    # `create:mechanical_arm@1.5+rig`: at least 1.5 blocks tall and rigged by its renderer's
    # joints (the Auto-rig option is on by default)
    def height_of(obj):
        bpy.context.view_layer.update()
        mesh = mesh_of(obj)
        ev = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get())
        zs = [(ev.matrix_world @ v.co).z for v in ev.data.vertices]          # world up
        return round(max(zs) - min(zs), 3) if zs else 0.0

    for spec in cfg.get("mod_blocks", []):
        spec, rigged = (spec[:-4], True) if spec.endswith("+rig") else (spec, False)
        bid, _, min_h = spec.partition("@")
        obj = added(f"add mod block {bid}", bpy.ops.mcmax.add_block, add_mode="BLOCK",
                    block_id=bid)
        if obj is None:
            continue
        if rigged:
            bones = len(obj.data.bones) if obj.type == "ARMATURE" else 0
            check(f"{bid} is rigged", bones > 1, f"{obj.type}, {bones} bones")
        if min_h:
            height = height_of(obj)
            check(f"{bid} is assembled", height >= float(min_h), f"{height} blocks tall")
        # the composite constructor builds the same block by default
        props.use_constructor = True
        parts = sum(1 for pc in props.part_choices if pc.kind == "part")
        built = added(f"{bid} through the constructor", bpy.ops.mcmax.add_block,
                      add_mode="BLOCK", block_id=bid)
        props.use_constructor = False
        if built is not None:
            a, b = len(mesh_of(built).data.polygons), len(mesh_of(obj).data.polygons)
            check(f"{bid}: constructor matches the block",
                  a == b and parts > 0 and built.type == obj.type,
                  f"{a} vs {b} faces, {parts} part rows, {built.type}")
    added("add item (extruded)", bpy.ops.mcmax.add_item, add_mode="ITEM", item_id="apple")
    added("add item (model)", bpy.ops.mcmax.add_item, add_mode="ITEM", item_id="lantern")
    # geometry post-process: one face per texture pixel, transparent ones removed
    props.pixel_subdivide, props.remove_alpha_faces = True, True
    sub = added("pixel geometry (subdivide + alpha)", bpy.ops.mcmax.add_block,
                add_mode="BLOCK", block_id="glass")
    if sub is not None:
        n = len(sub.data.polygons)
        check("glass cut to pixels, clear pixels gone", 6 < n < 6 * 256, f"{n} faces")
    props.pixel_subdivide, props.remove_alpha_faces = False, False
    # an animated texture plays (keyframed frame selection on its material)
    magma = added("animated texture", bpy.ops.mcmax.add_block, add_mode="BLOCK",
                  block_id="magma_block")
    if magma is not None:
        mat = magma.material_slots[0].material
        anim = mat.node_tree.animation_data
        check("animated texture is keyframed", anim is not None and anim.action is not None,
              mat.name)

    # Add Many: one group (a word of the names) of the enabled sources, in a grid, in a
    # collection of its own; the Item tab leaves block items out by default
    from bl_ext.user_default.mcmax.operators import batch_ids
    props.add_mode = "BLOCK"
    props.batch_group, props.batch_filter = "stairs", "copper"
    props.mark_asset = True
    expected = batch_ids(bpy.context, "BLOCK")
    try:
        ret = bpy.ops.mcmax.add_many()
    except RuntimeError as exc:
        ret = {str(exc)}
    batch = bpy.data.collections.get("McMax blocks stairs copper")
    objs = list(batch.objects) if batch else []
    check("add many: copper stairs in a grid", "FINISHED" in ret and 1 < len(expected)
          and len(objs) == len(expected)
          and len({tuple(round(c, 2) for c in o.location) for o in objs}) == len(objs),
          f"{len(objs)} of {len(expected)}")
    check("mark as asset", objs and all(o.asset_data is not None for o in objs),
          sum(1 for o in objs if o.asset_data is not None))
    props.add_mode, props.batch_filter = "ITEM", ""
    props.batch_group = "__all__"
    items = batch_ids(bpy.context, "ITEM")
    blocks = {r.name for r in rt.block_list}
    check("add many items: no block items by default",
          items and not any(i in blocks for i in items), f"{len(items)} items")
    props.mark_asset = False

    listed = {e.name for e in rt.entity_list}
    added("add entity", bpy.ops.mcmax.add_entity, add_mode="ENTITY",
          entity_id="decorated_pot" if "decorated_pot" in listed else "item_frame")
    mob_id = next((e.name for e in rt.entity_list if e.name in ("jarmodel:cow", "cemtpl:cow")),
                  None)
    if mob_id:
        mob = added("add rigged mob", bpy.ops.mcmax.add_entity, add_mode="ENTITY",
                    entity_id=mob_id)
        if mob is not None:
            check("mob has an armature", mob.type == "ARMATURE" and len(mob.data.bones) > 3,
                  f"{mob.type}, {len(mob.data.bones) if mob.type == 'ARMATURE' else 0} bones")
    else:
        check("add rigged mob", False, "no cow in the entity list (old jar without dataset?)")

    # Add from Edit Mode leaves it first, as Blender's own Add menu does
    bpy.ops.mesh.primitive_cube_add()
    bpy.ops.object.mode_set(mode="EDIT")
    edited = added("add from edit mode", bpy.ops.mcmax.add_block, add_mode="BLOCK",
                   block_id="stone")
    check("edit mode left before adding", bpy.context.mode == "OBJECT" and edited is not None,
          bpy.context.mode)

    # a rig in a hidden collection: added, or refused with nothing half-built left behind
    if mob_id:
        hidden = bpy.data.collections.new("smoke hidden")
        bpy.context.scene.collection.children.link(hidden)
        hlayer = bpy.context.view_layer.layer_collection.children[hidden.name]
        hlayer.hide_viewport = True
        bpy.context.view_layer.active_layer_collection = hlayer
        before = len(bpy.data.objects)
        try:
            ret = bpy.ops.mcmax.add_entity()
        except RuntimeError as exc:
            ret = {"CANCELLED", str(exc)}
        made = len(bpy.data.objects) - before
        check("rig in a hidden collection: whole or nothing",
              ("FINISHED" in ret and made == 2) or ("CANCELLED" in ret and made == 0
                                                     and not hidden.children),
              f"{ret}, {made} new objects")
        bpy.context.view_layer.active_layer_collection = layer

    # the constructor keeps its choices when the lists are read again
    props.add_mode, props.block_id = "BLOCK", "furnace"
    props.use_constructor = True
    row = next((pc for pc in props.part_choices if pc.axis_id.endswith("facing")), None)
    if row is not None:
        options = [o for o in ("east", "west", "south") if o != row.choice]
        row.choice = options[0]
        bpy.ops.mcmax.refresh_lists()
        again = next((pc for pc in props.part_choices if pc.axis_id == row.axis_id), None)
        check("constructor choice kept by a rescan",
              again is not None and again.choice == options[0],
              again.choice if again else None)
    else:
        check("constructor choice kept by a rescan", False,
              [pc.axis_id for pc in props.part_choices])
    props.use_constructor = False

    # "Extracted textures" clears the textures and keeps the model caches and downloads
    from bl_ext.user_default.mcmax.preferences import resolve_cache_dir
    cache = resolve_cache_dir(prefs)
    kept_before = sorted(d for d in os.listdir(cache)
                         if d in ("jar_models", "mod_models", "mod_mobs", "cem_templates"))
    ret = bpy.ops.mcmax.clear_cache(what="textures")
    left = sorted(os.listdir(cache))
    check("clear textures keeps the model caches",
          "FINISHED" in ret and all(d in left for d in kept_before)
          and set(left) <= {".mcmax_cache", "packs", "mods", "cem_templates", "jar_models",
                            "mod_models", "mod_mobs"},
          left)

    # "Whole cache" deletes a downloaded pack even while it is a source in use (Windows refuses
    # to delete a file the add-on still holds open)
    import zipfile
    packs_dir = os.path.join(cache, "packs")
    os.makedirs(packs_dir, exist_ok=True)
    pack_zip = os.path.join(packs_dir, "smoke_pack.zip")
    with zipfile.ZipFile(pack_zip, "w") as z:
        z.writestr("pack.mcmeta", '{"pack": {"pack_format": 34, "description": "smoke"}}')
        z.writestr("assets/minecraft/models/block/smoke.json", '{"parent": "block/cube_all"}')
    props.pack_paths.add().path = pack_zip
    added("add block over a cached pack", bpy.ops.mcmax.add_block, add_mode="BLOCK",
          block_id="stone")
    ret = bpy.ops.mcmax.clear_cache(what="all")
    check("whole cache clears a pack in use", "FINISHED" in ret and not os.path.exists(pack_zip),
          sorted(os.listdir(cache)))
    props.pack_paths.clear()

    # online access off (background default) -> refused, nothing fetched
    if not getattr(bpy.app, "online_access", True):
        props.mr_query = "faithful"
        try:
            ret = bpy.ops.mcmax.modrinth_search()
        except RuntimeError as exc:
            ret = {"CANCELLED", str(exc)}
        check("offline: Modrinth search refused", "CANCELLED" in ret, ret)

    # "Don't touch" never stays ticked; the click after its last warning unlocks McMax Extras
    from bl_ext.user_default.mcmax import extras
    locked = not extras.is_unlocked() and not bpy.types.MCMAX_PT_extras.poll(bpy.context)
    for _ in range(len(extras.LABELS) - 1):
        prefs.dont_touch = True
    still_locked = not extras.is_unlocked() and not prefs.dont_touch
    prefs.dont_touch = True
    check("don't touch unlocks McMax Extras",
          locked and still_locked and extras.is_unlocked()
          and bpy.types.MCMAX_PT_extras.poll(bpy.context),
          f"clicks {prefs.dont_touch_clicks}")

    # its pack: entities and an item listed once the source is on, and added like any other
    props.use_extras = True
    bpy.ops.mcmax.refresh_lists()
    extra_mobs = [e.name for e in rt.entity_list if ":mcmax_extras:" in e.name]
    extra_items = [i.name for i in rt.item_list if i.name.startswith("mcmax_extras:")]
    check("McMax Extras listed", extra_mobs and extra_items,
          f"{len(extra_mobs)} entities, {len(extra_items)} items")
    if extra_mobs and extra_items:
        props.use_rig = False
        added("add an Extras entity", bpy.ops.mcmax.add_entity, add_mode="ENTITY",
              entity_id=extra_mobs[0])
        added("add an Extras item", bpy.ops.mcmax.add_item, add_mode="ITEM",
              item_id=extra_items[0])
    props.use_extras = False

    path = os.path.join(cfg["out"], "smoke.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    check("scene saves", os.path.isfile(path), path)
    return results


# ---------------------------------------------------------------------------
# outside: start Blender on a clean profile
# ---------------------------------------------------------------------------

def _outside():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--zip", required=True, help="built extension zip")
    ap.add_argument("--jar", help="Minecraft client.jar (default: the newest installed)")
    ap.add_argument("--blender", help="Blender executable (default: found like the build)")
    ap.add_argument("--cache", help="cache folder (default: a temporary one)")
    ap.add_argument("--mod", action="append", default=[], help="a mod jar to load")
    ap.add_argument("--mod-block", action="append", default=[],
                    help="a block of the loaded mods to add: `id`, `id@min_height`, "
                         "and `+rig` to expect a rig")
    ap.add_argument("--keep", action="store_true", help="keep the temporary profile")
    args = ap.parse_args()

    from build_extension import find_blender
    blender = args.blender or find_blender()
    if not blender:
        print("Blender not found (pass --blender)")
        return 2
    jar = args.jar
    if not jar:
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcmax"))
        from core import vanilla
        found = vanilla.latest_minecraft_jar()
        jar = found[1] if found else None
    if not jar:
        print("No client.jar found (pass --jar)")
        return 2

    work = tempfile.mkdtemp(prefix="mcmax_smoke_")
    env = dict(os.environ)
    for var in ("BLENDER_USER_CONFIG", "BLENDER_USER_SCRIPTS", "BLENDER_USER_DATAFILES",
                "BLENDER_USER_EXTENSIONS"):
        env[var] = os.path.join(work, var.lower())
    cfg = {"zip": os.path.abspath(args.zip), "jar": os.path.abspath(jar),
           "cache": os.path.abspath(args.cache) if args.cache else os.path.join(work, "cache"),
           "mods": [os.path.abspath(m) for m in args.mod], "mod_blocks": args.mod_block,
           "out": work}
    os.makedirs(cfg["cache"], exist_ok=True)       # the picked cache folder must exist
    cfg_path = os.path.join(work, "cfg.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    print(f"Blender: {blender}\nProfile: {work}")
    rc = subprocess.call([blender, "-b", "--factory-startup", "--python", __file__, "--",
                          "--inside", cfg_path], env=env)
    report = os.path.join(work, "report.json")
    results = json.load(open(report, encoding="utf-8")) if os.path.isfile(report) else []
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed"
          + (f"; Blender exit code {rc}" if rc else ""))
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if results and not failed and rc == 0 else 1


if __name__ == "__main__":
    if "--inside" in sys.argv:
        cfg_file = sys.argv[sys.argv.index("--inside") + 1]
        with open(cfg_file, encoding="utf-8") as fh:
            config = json.load(fh)
        try:
            out = _inside(config)
        except Exception as exc:  # noqa: BLE001 - report instead of a silent crash
            import traceback
            traceback.print_exc()
            out = [{"check": "smoke script", "ok": False, "detail": repr(exc)}]
        with open(os.path.join(config["out"], "report.json"), "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)
    else:
        raise SystemExit(_outside())
