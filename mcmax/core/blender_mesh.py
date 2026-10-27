# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Thin bpy adapter: BakedGeometry -> a Blender object with UVs and materials, and the add_block /
add_item / add_entity entry points the operators call.

Not importable outside Blender (bpy exists only inside it). The geometry comes from the
mc_model core (no bpy); here the mesh is built and UVs assigned. Materials are made in
blender_materials, the geometry post-process runs in blender_cleanup.

Coordinates: the core works Y up (as MC does). Here the object is turned -90 degrees about X
to get Blender's Z up (Y up -> Z up).
"""

from __future__ import annotations

import math
from typing import Optional

import bpy  # available inside Blender only

from .mc_model import BakedGeometry, ResourcePack
from .blockstates import bake_block_full
from . import tints
# Materials and the geometry post-process live in their own modules; the names the add-on uses
# are re-exported here, so callers keep importing them from blender_mesh.
from .blender_materials import (  # noqa: F401
    _DEFAULT_TINT, _get_or_create_material, object_images, pack_images,
)
from .blender_cleanup import MeshCleanup, _cleanup_mesh  # noqa: F401


def _build_mesh_object(geo: BakedGeometry, name: str, pack: ResourcePack,
                       use_pbr: bool = True, tint=None, animate: bool = True,
                       cleanup: Optional[MeshCleanup] = None, entity: bool = False):
    """Core mesh construction shared by build_object and build_rigged_object.

    Returns (obj, (cx, cz), vert_bone): an UNLINKED, UNROTATED mesh object, the horizontal
    shift applied to center it, and a per-vertex bone-name list (from BakedFace.bone; None
    where unset) used to skin a rig. The caller decides linking / rotation / parenting.

    A face's material is determined by its texture + flags (tintindex → the color the `tint`
    resolver gives it, core.tints; force_translucent → blending): faces with the same set share
    one slot.
    cleanup is the geometry post-process (double faces, pixel subdivision, UV inset, alpha
    faces); see MeshCleanup.
    """
    if cleanup is not None and cleanup.remove_double_faces and not entity:
        from .mc_model import separate_two_sided_faces
        separate_two_sided_faces(geo)
    verts, quads, uv_per_loop, tex_per_face = geo.to_mesh_arrays()

    # Center the object on the horizontal plane so its origin sits at the model's XY
    # center rather than a corner. Verts are MC coords (Y-up): the horizontal plane is
    # X–Z (indices 0 and 2), which becomes Blender's ground XY after the Z-up rotation.
    # Height (Y, index 1) is left untouched so the model keeps resting where it did.
    cx = cz = 0.0
    if verts:
        xs = [v[0] for v in verts]
        zs = [v[2] for v in verts]
        cx = (min(xs) + max(xs)) / 2.0
        cz = (min(zs) + max(zs)) / 2.0
        verts = [(v[0] - cx, v[1], v[2] - cz) for v in verts]

    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], [list(q) for q in quads])
    mesh.update()

    # UV
    uv_layer = mesh.uv_layers.new(name="UVMap")
    for loop in mesh.loops:
        uv_layer.data[loop.index].uv = uv_per_loop[loop.index]

    # to_mesh_arrays walks geo.faces in order -> the i-th polygon matches geo.faces[i].
    # Slot key is (texture, tint, force_translucent, overlays); an overlay's tintindex (model
    # faces folded into overlays) is resolved like the face's own.
    tint_of: dict = {}

    def face_tint(tintindex: int):
        if tintindex < 0:
            return None
        if tintindex not in tint_of:
            t = tint(tintindex) if tint is not None else _DEFAULT_TINT
            tint_of[tintindex] = (tuple(t[0][:3]), t[1]) if t is not None else None
        return tint_of[tintindex]

    slot_index: dict[tuple, int] = {}
    keys = []
    for i, tex in enumerate(tex_per_face):
        face = geo.faces[i]
        overlays = tuple((ov[0], ov[1], face_tint(ov[2]) if len(ov) > 2 else None)
                         for ov in face.overlays)
        key = (tex, face_tint(face.tintindex), face.force_translucent, overlays)
        keys.append(key)
        if key not in slot_index:
            slot_index[key] = len(slot_index)
            mesh.materials.append(_get_or_create_material(
                tex or "", pack, use_pbr, tint=key[1],
                force_translucent=key[2], animate=animate, overlays=key[3], entity=entity))
    for poly, key in zip(mesh.polygons, keys):
        poly.material_index = slot_index[key]

    # Per-vertex bone tag for rigid skinning: a welded vertex belongs to exactly one bone,
    # because to_mesh_arrays welds only within a face.group and each bone is its own group
    # (entity_import.bake_rigged_model). Faces of static (non-rigged) models leave bone=None.
    if cleanup is not None and cleanup.active and geo.faces:
        bone_names = sorted({f.bone for f in geo.faces if f.bone is not None})
        bone_index = {n: i for i, n in enumerate(bone_names)}
        polys = _cleanup_mesh(mesh, [f.group for f in geo.faces],
                              [bone_index.get(f.bone, -1) for f in geo.faces], cleanup)
        vert_bone: list = [None] * len(mesh.vertices)
        for vids, bi in polys:
            if bi >= 0:
                for vidx in vids:
                    vert_bone[vidx] = bone_names[bi]
    else:
        for poly in mesh.polygons:
            poly.use_smooth = False
        vert_bone = [None] * len(verts)
        for i, face in enumerate(geo.faces):
            if face.bone is not None:
                for vidx in quads[i]:
                    vert_bone[vidx] = face.bone

    obj = bpy.data.objects.new(name, mesh)
    return obj, (cx, cz), vert_bone


def build_object(geo: BakedGeometry, name: str, pack: ResourcePack,
                 collection: Optional["bpy.types.Collection"] = None,
                 convert_to_zup: bool = True, use_pbr: bool = True, tint=None,
                 animate: bool = True, cleanup: Optional[MeshCleanup] = None,
                 entity: bool = False):
    """Creates a mesh object from the baked geometry and returns it (entity: see
    _get_or_create_material)."""
    obj, _offset, _vert_bone = _build_mesh_object(geo, name, pack, use_pbr, tint, animate,
                                                  cleanup, entity)
    if convert_to_zup:
        obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    target = collection or bpy.context.scene.collection
    target.objects.link(obj)
    return obj


def _verts_extent(geo: BakedGeometry) -> float:
    """Largest bounding-box side of the baked geometry (meters)."""
    pts = [v for f in geo.faces for v in f.verts]
    if not pts:
        return 1.0
    return max(max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3))


def _bone_length(extent: float) -> float:
    """Display length of a rig bone: a small fraction of the model, kept readable on both a
    silverfish and the ender dragon."""
    return min(max(extent * 0.08, 0.04), 0.4)


def build_rigged_object(geo: BakedGeometry, bones: list, name: str, pack: ResourcePack,
                        collection: Optional["bpy.types.Collection"] = None,
                        convert_to_zup: bool = True, use_pbr: bool = True, tint=None,
                        animate: bool = True, cleanup: Optional[MeshCleanup] = None,
                        entity: bool = True):
    """Builds a mesh + armature from a rigged bake (entity_import.bake_rigged_model).

    Each RiggedBone becomes an armature bone at its head; the mesh is skinned RIGIDLY (one
    vertex group per bone, weight 1.0) via an Armature modifier, so posing a bone moves exactly
    its part — the natural rig for boxy Minecraft mobs. Mesh + armature live in their own
    collection; the armature carries the Z-up rotation and the mesh is parented to it, so the
    whole rig converts together. Returns the armature object. With no bones it falls back to a
    plain build_object (a static mesh).

    `bones` positions (head) are in the SAME Y-up, grounded space as geo's verts; they get the
    same horizontal centering as the mesh so bones stay aligned with their geometry.
    """
    if not bones:
        return build_object(geo, name, pack, collection, convert_to_zup, use_pbr,
                            tint, animate, cleanup, entity)

    obj, (cx, cz), vert_bone = _build_mesh_object(geo, name, pack, use_pbr, tint, animate,
                                                  cleanup, entity)

    # dedicated collection holding the rig (armature + skinned mesh)
    grp = bpy.data.collections.new(name)
    grp[RIG_COLLECTION_TAG] = True
    arm_data = bpy.data.armatures.new(name)
    arm = bpy.data.objects.new(f"{name}_rig", arm_data)
    try:
        (collection or bpy.context.scene.collection).children.link(grp)
        grp.objects.link(obj)
        grp.objects.link(arm)
        _build_rig(geo, bones, obj, arm, arm_data, cx, cz, vert_bone, convert_to_zup)
    except Exception:
        # Nothing half-built stays in the scene (a hidden collection refuses Edit Mode, say).
        if arm.mode == "EDIT":
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except RuntimeError:
                pass
        remove_objects([obj, arm])
        bpy.data.collections.remove(grp)
        raise
    return arm


# Custom property marking the collection build_rigged_object makes for one rig, so removing the
# rig (an empty result of Add Many) takes its collection along.
RIG_COLLECTION_TAG = "mcmax_rig"


def remove_objects(objs) -> None:
    """Delete objects and their data once nothing else uses it."""
    for o in objs:
        data = o.data
        bpy.data.objects.remove(o, do_unlink=True)
        if data is not None and data.users == 0:
            if isinstance(data, bpy.types.Mesh):
                bpy.data.meshes.remove(data)
            elif isinstance(data, bpy.types.Armature):
                bpy.data.armatures.remove(data)


def _build_rig(geo, bones, obj, arm, arm_data, cx: float, cz: float, vert_bone: list,
               convert_to_zup: bool) -> None:
    """Bones of the armature (in its Edit Mode), the rigid skin and the parenting."""
    # Compact, readable rig display: small octahedral bones drawn over the mesh with their names
    # (like Blockbench's group pivots), instead of long bones stretched between pivots that
    # cross the whole model.
    arm.show_in_front = True
    arm_data.display_type = 'OCTAHEDRAL'
    arm_data.show_names = True
    arm_data.show_axes = False
    if convert_to_zup:
        arm.rotation_euler = (math.radians(90.0), 0.0, 0.0)

    # Heads share the mesh's horizontal centering. Every bone has the same short length, scaled
    # to the model, and points backwards (-Z: the model faces south, +Z): uniform local axes make
    # posing predictable and the stubs stay clear of the face and of each other's labels.
    head_of = {b.name: (b.head[0] - cx, b.head[1], b.head[2] - cz) for b in bones}
    length = _bone_length(_verts_extent(geo))

    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode='EDIT')
    ebones = {}
    for b in bones:
        eb = arm_data.edit_bones.new(b.name)
        h = head_of[b.name]
        eb.head = h
        # a machine's joint points along its axis: turning it is turning the bone about itself
        d = b.axis if b.axis is not None else (0.0, 0.0, -1.0)
        eb.tail = (h[0] + d[0] * length, h[1] + d[1] * length, h[2] + d[2] * length)
        eb.roll = 0.0
        ebones[b.name] = eb
    for b in bones:
        if b.parent and b.parent in ebones:
            ebones[b.name].parent = ebones[b.parent]
    bpy.ops.object.mode_set(mode='OBJECT')

    # a joint moves only the way the game moves it: about its bone (Y) or along it
    for b in bones:
        pb = arm.pose.bones.get(b.name)
        if pb is None:
            continue
        if b.joint:
            pb.rotation_mode = 'XYZ'
            turn = b.joint == "rotate"
            pb.lock_rotation = (True, not turn, True)
            pb.lock_location = (True, turn, True)
            pb.lock_scale = (True, True, True)
        for key, value in b.info.items():
            pb[key] = value

    # rigid skin: one vertex group per bone, weight 1.0
    groups = {b.name: obj.vertex_groups.new(name=b.name) for b in bones}
    for vidx, bname in enumerate(vert_bone):
        if bname is not None and bname in groups:
            groups[bname].add([vidx], 1.0, 'REPLACE')

    obj.parent = arm
    mod = obj.modifiers.new(name="Armature", type='ARMATURE')
    mod.object = arm


def add_block(block_model: str, pack: ResourcePack, name: Optional[str] = None,
              collection: Optional["bpy.types.Collection"] = None,
              include_parts: bool = True, use_pbr: bool = True, tint_colors=None,
              animate: bool = True, variation=None, config=None, config_group=True,
              cleanup: Optional[MeshCleanup] = None, rig: bool = False):
    """High-level entry point for operators: block id or model path -> object.

    Accepts a state id (`glass`, `oak_stairs[facing=east]`), a simple double-block name
    (`bed`, `sunflower` — assembled whole) or a direct model path (`block/glass`) —
    bake_block_full picks the right mode itself. include_parts adds block-entity
    sub-models (Create, etc.). use_pbr wires PBR maps, tint_colors maps the biome tint kinds
    (core.tints: grass/foliage/dry_foliage/water) to sRGB colors — each tinted face takes the
    one the game uses for this block and tintindex. animate plays back animated textures.
    variation: an optional chosen BlockVariation (one blockstate variant / one block-entity
    part) — bakes just that instead of the whole assembly. config: an optional composite
    constructor selection {axis_id: option_id} — bakes the configured per-part combination.
    rig: a mod machine whose renderer moves its parts (be_render) becomes an armature with
    the mesh skinned to its joints (composite.bake_block_rigged); other blocks stay meshes.
    """
    geo, bones = None, []
    if rig and variation is None and (include_parts or config is not None):
        from .composite import bake_block_rigged
        res = bake_block_rigged(block_model, pack, selection=config, group=config_group)
        if res is not None:
            geo, bones = res
    if geo is None and config is not None:
        from .composite import bake_composite_config
        geo = bake_composite_config(block_model, config, pack, group=config_group)
    elif geo is None:
        geo = bake_block_full(block_model, pack, include_parts=include_parts,
                              variation=variation)
    obj_name = name or (variation.label if variation is not None
                        else block_model.split("[")[0].split("/")[-1])
    tint = tints.block_resolver(block_model, _state_props(variation, config), tint_colors or {},
                                pack)
    if bones:
        return build_rigged_object(geo, bones, obj_name, pack, collection, use_pbr=use_pbr,
                                   tint=tint, animate=animate, cleanup=cleanup, entity=False)
    return build_object(geo, obj_name, pack, collection, use_pbr=use_pbr,
                        tint=tint, animate=animate, cleanup=cleanup)


def _state_props(variation, config) -> dict:
    """Block-state properties of a chosen variation / constructor selection (the tint of
    redstone wire and stems depends on them)."""
    props: dict = {}
    key = getattr(variation, "variant", None) if variation is not None else None
    for kv in (key or "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            props[k.strip()] = v.strip()
    for axis, value in (config or {}).items():
        if axis.startswith("prop:") and not str(value).startswith("__"):
            props[axis[5:]] = value
    return props


def add_item(item_id: str, pack: ResourcePack, name: Optional[str] = None,
             collection: Optional["bpy.types.Collection"] = None,
             include_parts: bool = True, use_pbr: bool = True,
             animate: bool = True, state=None, cache_dir: Optional[str] = None,
             cleanup: Optional[MeshCleanup] = None):
    """High-level entry point for the Items tab: item id -> object.

    A 2D item (only textures) becomes a pixel-subdivided extruded model; an item with a
    real model (own elements / block parent / custom loader) is baked through the same
    block engine (composite parts + welding). Materials/PBR/animation are shared with
    blocks — the same build_object path. Tinted faces take the item's own tint (its item
    definition's `tints`, core.tints.item_resolver), not the biome colors.

    state: an optional chosen alternate appearance (a cit.ItemState). It either bakes a
    different model (vanilla 1.21.4+ item definition: `custom_name`/CMD state) or redirects
    the item's texture(s)/model through an OptiFine CIT overlay used for both baking and
    materials so they stay in sync. cache_dir is where CIT pngs kept under optifine/cit are
    extracted so Blender can load them.
    """
    from .item_model import bake_item
    model_override = None
    if state is not None:
        if state.cit is not None:
            from .cit import apply_cit
            pack, model_override = apply_cit(pack, state.cit, item_id, cache_dir)
        elif state.model:
            model_override = state.model
    geo = bake_item(item_id, pack, include_parts=include_parts, model_override=model_override)
    obj_name = name or (state.label if state is not None else item_id.split(":")[-1].split("/")[-1])
    return build_object(geo, obj_name, pack, collection, use_pbr=use_pbr,
                        tint=tints.item_resolver(item_id, pack), animate=animate,
                        cleanup=cleanup)


def add_entity(entity_id: str, pack: ResourcePack, name: Optional[str] = None,
               collection: Optional["bpy.types.Collection"] = None,
               variant: Optional[str] = None, use_pbr: bool = True, tint_colors=None,
               animate: bool = True, rig: bool = True, cache_dir: Optional[str] = None,
               cleanup: Optional[MeshCleanup] = None, mob_selection: Optional[dict] = None):
    """High-level entry point for the Entity tab: entity id -> object.

    Bakes an entity's geometry with an optional chosen variant (facing / motive). Mobs and other
    entities that ship a bone hierarchy (OptiFine CEM / GeckoLib / the vanilla CEM-template set)
    are AUTO-RIGGED when rig=True: the group hierarchy becomes a Blender armature and the mesh is
    skinned to it. Entities without bones (built-in vanilla frame/painting, vanilla-format model
    imports) fall back to a plain static mesh. Materials/PBR/animation share the same path as
    blocks and items. variant=None uses the entity's default form.

    A `jarmodel:<id>` id is a vanilla mob read from the client jar in `pack` (Minecraft 26.1+),
    with its vanilla part hierarchy as the rig; the extraction is cached under cache_dir.
    A `cemtpl:<id>` id is a vanilla entity from the downloaded CEM Template Loader dataset; its
    geometry comes from the cache (cache_dir) and its texture from the vanilla jar in `pack`.
    A `modmob:<ns>:<id>` id is a mob of a loaded mod (core.mod_mobs), with the model and skin
    that mod links to it.
    mob_selection, for a jar mob, is a core.mob_variants selection (model, skin, textures...);
    for a mod mob it may name the model and the skin to use.
    """
    from .entity import bake_entity, bake_entity_rigged

    bones = []
    if entity_id.startswith("jarmodel:") and mob_selection is not None:
        from .mob_variants import configure_entity
        cfg = configure_entity(pack, entity_id, mob_selection, cache_dir)
        if cfg is not None and cfg.geo is not None:
            geo, bones = cfg.geo, cfg.bones
        else:
            geo = BakedGeometry()
    elif entity_id.startswith("jarmodel:"):
        from .jar_models import bake_jar_model
        res = bake_jar_model(entity_id, pack, cache_dir)
        geo, bones = res if res is not None else (BakedGeometry(), [])
    elif entity_id.startswith("cemtpl:"):
        from .cem_templates import bake_template
        res = bake_template(entity_id, pack, cache_dir) if cache_dir else None
        geo, bones = res if res is not None else (BakedGeometry(), [])
    elif entity_id.startswith("modmob:"):
        from .mod_variants import configure_entity as configure_mod_mob
        cfg = configure_mod_mob(pack, entity_id, mob_selection, cache_dir)
        if cfg is not None and cfg.geo is not None:
            geo, bones = cfg.geo, cfg.bones
        else:
            geo = BakedGeometry()
    elif rig:
        geo, bones = bake_entity_rigged(entity_id, pack, variant=variant)
    else:
        geo = bake_entity(entity_id, pack, variant=variant)

    if entity_id.endswith("minecart"):
        from .entity import minecart_cargo
        cargo = minecart_cargo(entity_id, pack)
        if cargo is not None:
            root = next((b.name for b in bones if b.parent is None), None)
            for f in cargo.faces:
                f.bone = root
            geo.add_part(cargo)
    _settle_entity(geo, bones)
    obj_name = name or _entity_name(entity_id, variant, pack)
    # An entity model has no block to ask: its tinted faces (rare) take the grass color, its
    # dyed parts (wool, collars, tropical fish) the color the mob constructor chose.
    tint = tints.entity_resolver(tint_colors)
    if rig and bones:
        return build_rigged_object(geo, bones, obj_name, pack, collection,
                                   use_pbr=use_pbr, tint=tint, animate=animate,
                                   cleanup=cleanup, entity=True)
    return build_object(geo, obj_name, pack, collection, use_pbr=use_pbr,
                        tint=tint, animate=animate, cleanup=cleanup, entity=True)


def _settle_entity(geo: BakedGeometry, bones: list) -> None:
    """Final touches on an entity bake, whatever its source: faces repeated on the same quad
    (a part drawn twice, two overlay layers) are moved apart instead of z-fighting, and the
    model stands on the ground with its lowest point — a layer larger than the body it was
    grounded on (the slime's outer cube, the breeze's wind) no longer sinks below it."""
    from .mc_model import separate_coincident_faces
    separate_coincident_faces(geo)
    if not geo.faces:
        return
    low = min(v[1] for f in geo.faces for v in f.verts)
    if low < -1e-6:
        for f in geo.faces:
            f.verts = [(v[0], v[1] - low, v[2]) for v in f.verts]
        for b in bones:
            b.head = (b.head[0], b.head[1] - low, b.head[2])


def _entity_name(entity_id: str, variant: Optional[str], pack: ResourcePack) -> str:
    """A readable object name for an entity: its label (a built-in spec's, a jar model's, a
    discovered import's, else the last path segment of the id), followed by the chosen variant
    (`Item Frame south`, `Painting kebab`)."""
    base = _entity_label(entity_id, pack)
    return f"{base} {variant}" if variant else base


def _entity_label(entity_id: str, pack: ResourcePack) -> str:
    if entity_id.startswith("jarmodel:"):
        from .jar_models import label_for
        return label_for(entity_id)
    if entity_id.startswith("cemtpl:"):
        return entity_id[len("cemtpl:"):].replace("_", " ").title()
    if entity_id.startswith("modmob:"):
        from .mod_mobs import label_for
        return label_for(entity_id)
    from .entity import ENTITY_REGISTRY
    spec = ENTITY_REGISTRY.get(entity_id)
    if spec is not None:
        return spec.label
    if entity_id.startswith("import:"):
        from . import entity_import
        found = entity_import.find_spec(entity_id, pack)
        if found is not None:
            return found.label
        return entity_id.rsplit(":", 1)[-1].rsplit("/", 1)[-1]
    return entity_id
