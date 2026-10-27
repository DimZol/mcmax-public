# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Materials of the bpy adapter: texture images, transparency, biome/dye tint, animated texture
strips (.mcmeta), overlays, emissive and LabPBR maps. Used by blender_mesh, which builds the
objects; not importable outside Blender.
"""

from __future__ import annotations

import hashlib
import os
from typing import Optional

import bpy  # available inside Blender only

from .mc_model import ResourcePack, animation_frame_count, animation_keys, parse_animation
from . import tints


def _image_key(path: str) -> str:
    """A unique image name that accounts for the source FOLDER (pack / vanilla).

    Different packs cache a texture in different folders but under the same basename
    (`oak_planks.png`). Keying by a hash of the source folder keeps them from merging into
    one image - otherwise switching packs would reuse the old texture.
    """
    d = hashlib.sha1(os.path.dirname(os.path.abspath(path)).encode("utf-8")).hexdigest()[:8]
    return f"{d}_{os.path.basename(path)}"


def _get_or_load_image(tex_id: str, pack: ResourcePack, non_color: bool = False):
    """Load a texture PNG by its id through the pack. Cached per source folder.

    non_color: for data maps (normals/specular) - a linear color space, otherwise
    Blender would apply the sRGB transfer to values that are not colors."""
    if not tex_id:
        return None
    path = pack.texture_path(tex_id)
    if not path or not os.path.isfile(path):
        return None
    name = _image_key(path)
    img = bpy.data.images.get(name)
    if img is None:
        img = bpy.data.images.load(path, check_existing=True)
        img.name = name
    if non_color:
        try:
            img.colorspace_settings.name = "Non-Color"
        except Exception:  # noqa: BLE001 - unusual builds without this color space
            pass
    return img


def object_images(obj) -> list:
    """The images the materials of an object (and of the meshes under an armature) use."""
    found, seen = [], set()
    stack = [obj]
    while stack:
        o = stack.pop()
        stack.extend(o.children)
        for slot in getattr(o, "material_slots", ()):
            mat = slot.material
            trees = [mat.node_tree] if mat is not None and mat.node_tree else []
            while trees:
                tree = trees.pop()
                for node in tree.nodes:
                    img = getattr(node, "image", None)
                    if img is not None and img.name not in seen:
                        seen.add(img.name)
                        found.append(img)
                    sub_tree = getattr(node, "node_tree", None)
                    if sub_tree is not None:
                        trees.append(sub_tree)
    return found


def pack_images(images) -> int:
    """Pack image files into the .blend, so the scene keeps its textures when the add-on's
    cache is cleared or the file is opened on another computer. Returns how many were packed."""
    count = 0
    for img in images:
        if img.packed_file is None and img.source == "FILE" and img.filepath:
            try:
                img.pack()
                count += 1
            except RuntimeError:
                pass                      # missing file: nothing to pack
    return count


def _alpha_mode(img) -> str:
    """The transparency mode of a texture, from its alpha channel.

    Returns:
      * 'opaque' - alpha ~1 everywhere (stone, planks): no transparency;
      * 'clip'   - binary alpha (only ~0 and ~1): pixel-art cut-outs (leaves,
                   bars, grass) - sharp edges, DITHERED mode;
      * 'blend'  - semi-transparent pixels (glass, water, ice): soft
                   alpha blending, BLENDED mode.

    This is why glass used to look like a rough cut-out: a hard clip was applied to every
    texture. Leaves are binary -> clip suits them; glass has graded alpha -> it needs
    blending.

    Remembered per image: every material variant of a texture (tints, overlays) asks again.
    """
    if img is None or img.channels < 4:
        return "opaque"
    key = (img.name_full, img.filepath, tuple(img.size))
    mode = _ALPHA_MODES.get(key)
    if mode is None:
        mode = _ALPHA_MODES[key] = _measure_alpha_mode(img)
    return mode


_ALPHA_MODES: dict = {}


def _alpha_samples(img):
    """The alpha values _alpha_mode looks at: every one of a small texture, an even sample of
    at most ~4096 of a large one. numpy reads the pixels in one call (a Python list of an HD
    texture's floats took a noticeable moment per material); the list is the fallback."""
    w, h = img.size[0], img.size[1]
    n_alpha = w * h
    if n_alpha <= 0:
        return []
    step = max(1, n_alpha // 4096)
    try:
        import numpy as np
        buf = np.empty(n_alpha * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        return buf[3::4 * step].tolist()
    except Exception:  # noqa: BLE001 - no numpy, or foreach_get cannot read these pixels
        return img.pixels[:][3::4 * step]


def _measure_alpha_mode(img) -> str:
    try:
        alphas = _alpha_samples(img)
    except Exception:  # noqa: BLE001 - unreadable pixels count as opaque
        return "opaque"
    has_transparent = False
    partial = visible = 0
    for a in alphas:
        if a > 0.06:
            visible += 1
        if a < 0.996:
            has_transparent = True
            if a > 0.06:  # noticeably translucent, but not fully transparent
                partial += 1
    # A few stray semi-transparent pixels (a creeper or llama skin with one or nine of them) do
    # not make a texture translucent: blending would only break the draw order of its faces.
    if partial and partial >= max(4, 0.02 * visible):
        return "blend"
    if has_transparent:
        return "clip"
    return "opaque"


def _apply_transparency(mat, mode: str):
    """Set the material's transparency mode: `surface_render_method` 'DITHERED' for opaque and
    cut-out textures, 'BLENDED' for blending (Blender 5 has no `blend_method` any more)."""
    mat.surface_render_method = "BLENDED" if mode == "blend" else "DITHERED"
    mat.use_transparent_shadow = mode != "opaque"


def _bsdf_input(bsdf, *names):
    """The first existing Principled BSDF input of the names given (None when it has none)."""
    for n in names:
        if n in bsdf.inputs:
            return bsdf.inputs[n]
    return None


_PBR_GROUP_NAME = "McMax PBR"


def _pbr_control_group():
    """The "McMax PBR" node group (created on first use): a LabPBR map decoder with
    multiplier sliders for tuning the material by hand (like MiBlend's control node).
    One definition per .blend, shared by every PBR material.

    Inputs: the raw map channels (_s color/alpha, _n color) + Roughness/Metallic/
    Emission multipliers and Normal Strength. Outputs: values ready for Principled BSDF.
    """
    ng = bpy.data.node_groups.get(_PBR_GROUP_NAME)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(_PBR_GROUP_NAME, "ShaderNodeTree")
    itf = ng.interface

    def _in(name, stype, default=None, mn=None, mx=None):
        s = itf.new_socket(name, in_out="INPUT", socket_type=stype)
        if default is not None:
            s.default_value = default
        if mn is not None:
            s.min_value = mn
        if mx is not None:
            s.max_value = mx
        return s

    _in("Specular Color", "NodeSocketColor", (0.0, 0.0, 0.0, 1.0))
    _in("Specular Alpha", "NodeSocketFloat", 1.0)
    _in("Normal Map", "NodeSocketColor", (0.5, 0.5, 1.0, 1.0))
    _in("Roughness Mult", "NodeSocketFloat", 1.0, 0.0, 4.0)
    _in("Metallic Mult", "NodeSocketFloat", 1.0, 0.0, 4.0)
    _in("Emission Mult", "NodeSocketFloat", 1.0, 0.0, 64.0)
    _in("Normal Strength", "NodeSocketFloat", 1.0, 0.0, 4.0)
    itf.new_socket("Roughness", in_out="OUTPUT", socket_type="NodeSocketFloat")
    itf.new_socket("Metallic", in_out="OUTPUT", socket_type="NodeSocketFloat")
    itf.new_socket("Emission Strength", in_out="OUTPUT", socket_type="NodeSocketFloat")
    itf.new_socket("Normal", in_out="OUTPUT", socket_type="NodeSocketVector")

    nodes, links = ng.nodes, ng.links
    gin = nodes.new("NodeGroupInput"); gin.location = (-820, 0)
    gout = nodes.new("NodeGroupOutput"); gout.location = (360, 0)

    def _math(op, x=None, clamp=False, loc=(0, 0)):
        m = nodes.new("ShaderNodeMath")
        m.operation = op
        m.use_clamp = clamp
        m.location = loc
        if x is not None:
            m.inputs[1].default_value = x
        return m

    sep = nodes.new("ShaderNodeSeparateColor"); sep.location = (-600, 180)
    links.new(gin.outputs["Specular Color"], sep.inputs["Color"])

    # Roughness = (1 - smoothness R) * multiplier, clamped to [0, 1]
    inv = _math("SUBTRACT", loc=(-380, 260)); inv.inputs[0].default_value = 1.0
    links.new(sep.outputs["Red"], inv.inputs[1])
    rmul = _math("MULTIPLY", clamp=True, loc=(-180, 260))
    links.new(inv.outputs["Value"], rmul.inputs[0])
    links.new(gin.outputs["Roughness Mult"], rmul.inputs[1])
    links.new(rmul.outputs["Value"], gout.inputs["Roughness"])

    # Metallic = (G >= ~230/255) * multiplier, clamped to [0, 1]
    gt = _math("GREATER_THAN", x=0.898, loc=(-380, 80))
    links.new(sep.outputs["Green"], gt.inputs[0])
    mmul = _math("MULTIPLY", clamp=True, loc=(-180, 80))
    links.new(gt.outputs["Value"], mmul.inputs[0])
    links.new(gin.outputs["Metallic Mult"], mmul.inputs[1])
    links.new(mmul.outputs["Value"], gout.inputs["Metallic"])

    # Emission Strength = alpha * (alpha < 0.999 ? 1 : 0) * multiplier  (255 = no emission)
    lt = _math("LESS_THAN", x=0.999, loc=(-380, -120))
    links.new(gin.outputs["Specular Alpha"], lt.inputs[0])
    e1 = _math("MULTIPLY", loc=(-180, -120))
    links.new(gin.outputs["Specular Alpha"], e1.inputs[0])
    links.new(lt.outputs["Value"], e1.inputs[1])
    e2 = _math("MULTIPLY", loc=(20, -120))
    links.new(e1.outputs["Value"], e2.inputs[0])
    links.new(gin.outputs["Emission Mult"], e2.inputs[1])
    links.new(e2.outputs["Value"], gout.inputs["Emission Strength"])

    # Normal: the normal map through a Normal Map node with an adjustable strength
    nm = nodes.new("ShaderNodeNormalMap"); nm.location = (-180, -320)
    links.new(gin.outputs["Normal Map"], nm.inputs["Color"])
    links.new(gin.outputs["Normal Strength"], nm.inputs["Strength"])
    links.new(nm.outputs["Normal"], gout.inputs["Normal"])
    return ng


def _wire_pbr(nt, bsdf, tex_id: str, pack: ResourcePack, base_color_out,
              strip=(1, None), animate: bool = True) -> bool:
    """Wire a pack's PBR maps, found by suffix, into the Principled BSDF through the
    "McMax PBR" control node (multipliers for every parameter). True when a map was found.

    Convention (as in MiBlend / the Minecraft PBR standard):
      * `<tex>_n` - normal map (RGB) -> Normal.
      * `<tex>_s` - LabPBR specular: R = perceptual smoothness, G = metal, A = emission.
    Only the group outputs that have a matching map are connected to the BSDF.
    strip — (frame count, animation) of the base texture: a map that is a strip of as many
    frames plays with it (its own `.mcmeta`, if any, wins)."""
    n_strip = _texture_strip(tex_id + "_n", pack, non_color=True, fallback=strip)
    s_strip = _texture_strip(tex_id + "_s", pack, non_color=True, fallback=strip)
    if n_strip is None and s_strip is None:
        return False

    grp = nt.nodes.new("ShaderNodeGroup")
    grp.node_tree = _pbr_control_group()
    grp.location = (-320, -340)

    if n_strip is not None:
        ncol, _na = _strip_sampler(nt, n_strip[0], n_strip[1], n_strip[2], animate,
                                   (-700, -420), blend_frames=False)
        nt.links.new(ncol, grp.inputs["Normal Map"])
        nt.links.new(grp.outputs["Normal"], bsdf.inputs["Normal"])

    if s_strip is not None:
        scol, salpha = _strip_sampler(nt, s_strip[0], s_strip[1], s_strip[2], animate,
                                      (-700, -180), blend_frames=False)
        nt.links.new(scol, grp.inputs["Specular Color"])
        nt.links.new(salpha, grp.inputs["Specular Alpha"])
        nt.links.new(grp.outputs["Roughness"], bsdf.inputs["Roughness"])
        nt.links.new(grp.outputs["Metallic"], bsdf.inputs["Metallic"])
        em_in = _bsdf_input(bsdf, "Emission Color")
        em_str = _bsdf_input(bsdf, "Emission Strength")
        if em_str is not None:
            nt.links.new(grp.outputs["Emission Strength"], em_str)
        if em_in is not None and base_color_out is not None:
            nt.links.new(base_color_out, em_in)

    return True


# Tint of a tinted face when the caller passes no resolver (plains grass, sRGB). The real
# colors come from core.tints: per block and tintindex, as the game computes them.
_DEFAULT_TINT = (tints.rgb_floats(tints.PLAINS.grass), "Biome Tint")


def _srgb_to_scene_linear(color) -> tuple:
    """sRGB floats -> the scene-linear space of the current color management (ACES configs
    included)."""
    from mathutils import Color
    c = Color(color[:3]).from_srgb_to_scene_linear()
    return (c.r, c.g, c.b)


def _action_fcurves(action):
    """Action F-curves: those of the layered (slotted) action's channelbags; a flat `fcurves`
    list where one is still offered."""
    fcs = list(getattr(action, "fcurves", []) or [])
    if fcs:
        return fcs
    for layer in getattr(action, "layers", []):            # Blender 4.4+ (slotted actions)
        for strip in getattr(layer, "strips", []):
            for cb in getattr(strip, "channelbags", []) or []:
                fcs.extend(getattr(cb, "fcurves", []))
    return fcs


def _key_socket(nt, socket, index, keys, value_of, interpolation: str) -> None:
    """Keyframe one channel of a node socket's default_value at (frame, value) keys, with the
    given interpolation, looping forever (Cycles modifier)."""
    for frame, value in keys:
        v = value_of(value)
        if index is None:
            socket.default_value = v
            socket.keyframe_insert("default_value", frame=frame)
        else:
            vec = list(socket.default_value)
            vec[index] = v
            socket.default_value = vec
            socket.keyframe_insert("default_value", index=index, frame=frame)
    ad = nt.animation_data
    if ad is None or ad.action is None:
        return
    dp = socket.path_from_id("default_value")
    for fc in _action_fcurves(ad.action):
        if fc.data_path == dp and (index is None or fc.array_index == index):
            for kp in fc.keyframe_points:
                kp.interpolation = interpolation
            try:
                fc.modifiers.new("CYCLES")
            except Exception:  # noqa: BLE001 — looping is optional, animation still plays
                pass


def _strip_vector(nt, n_frames: int, location):
    """UVMap -> Mapping that squashes V to one frame of an N-frame strip; returns the Mapping
    node (its Location V selects the frame)."""
    uv = nt.nodes.new("ShaderNodeUVMap")
    uv.uv_map = "UVMap"
    uv.location = (location[0] - 220, location[1])
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.location = location
    mp.inputs["Scale"].default_value = (1.0, 1.0 / n_frames, 1.0)
    nt.links.new(uv.outputs["UV"], mp.inputs["Vector"])
    return mp


def _strip_sampler(nt, img, n_frames: int, anim, animate: bool, location=(-700, 0),
                   blend_frames: bool = True):
    """Sample an image that may be an animation strip -> (color, alpha) sockets.

    The single primitive every texture of a material goes through (base, overlays, emissive,
    PBR maps), so each one plays its own `.mcmeta`: a still image is sampled as is; a strip
    shows one frame (the first when not animating) and, animated, changes frames on schedule
    (core.mc_model.animation_keys) — held for each frame's time, or, for an `interpolate`
    animation, blended into the next frame by a ramping factor, two samples of the strip mixed,
    as the game does. blend_frames=False samples just the current frame (PBR data maps)."""
    x, y = location
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.interpolation = "Closest"  # no blur — pixel art
    tex.location = (x, y)
    if n_frames <= 1:
        return tex.outputs["Color"], tex.outputs["Alpha"]

    def offset(k):
        # Frame 0 is the top of the strip (MC), and V is flipped by the baker -> (N-1-k)/N.
        return (n_frames - 1 - k) / n_frames

    mp = _strip_vector(nt, n_frames, (x - 300, y - 40))
    nt.links.new(mp.outputs["Vector"], tex.inputs["Vector"])
    loc = mp.inputs["Location"]
    if anim is None or not animate:
        first = anim.frames[0][0] if anim is not None else 0
        loc.default_value = (0.0, offset(first), 0.0)
        return tex.outputs["Color"], tex.outputs["Alpha"]

    scene = bpy.context.scene
    fps = scene.render.fps / max(1, scene.render.fps_base)
    keys = animation_keys(anim, fps)
    _key_socket(nt, loc, 1, keys.frame, offset, "CONSTANT")
    if not (anim.interpolate and blend_frames):
        return tex.outputs["Color"], tex.outputs["Alpha"]

    # interpolate: the next frame sampled too, mixed in by the ramping factor
    tex2 = nt.nodes.new("ShaderNodeTexImage")
    tex2.image = img
    tex2.interpolation = "Closest"
    tex2.location = (x, y - 300)
    mp2 = _strip_vector(nt, n_frames, (x - 300, y - 340))
    nt.links.new(mp2.outputs["Vector"], tex2.inputs["Vector"])
    _key_socket(nt, mp2.inputs["Location"], 1, keys.next, offset, "CONSTANT")
    fac = nt.nodes.new("ShaderNodeValue")
    fac.label = "Frame blend"
    fac.location = (x, y + 160)
    _key_socket(nt, fac.outputs[0], None, keys.blend, float, "LINEAR")
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    mix.location = (x + 220, y)
    factor = next(sk for sk in mix.inputs if sk.name == "Factor" and sk.type == "VALUE")
    a_in, b_in = [sk for sk in mix.inputs if sk.type == "RGBA"][:2]
    nt.links.new(fac.outputs[0], factor)
    nt.links.new(tex.outputs["Color"], a_in)
    nt.links.new(tex2.outputs["Color"], b_in)
    amix = nt.nodes.new("ShaderNodeMix")
    amix.data_type = "FLOAT"
    amix.location = (x + 220, y - 220)
    afac = next(sk for sk in amix.inputs if sk.name == "Factor" and sk.type == "VALUE")
    fa, fb = [sk for sk in amix.inputs if sk.type == "VALUE" and sk.name != "Factor"][:2]
    nt.links.new(fac.outputs[0], afac)
    nt.links.new(tex.outputs["Alpha"], fa)
    nt.links.new(tex2.outputs["Alpha"], fb)
    return (next(sk for sk in mix.outputs if sk.type == "RGBA"),
            next(sk for sk in amix.outputs if sk.type == "VALUE"))


def _texture_strip(tex_id: str, pack: ResourcePack, non_color: bool = False, fallback=None):
    """(image, frame count, TextureAnimation or None) of a texture, from its own `.mcmeta`.

    fallback — (n_frames, anim) of the texture it belongs to (a PBR map or `_e` emissive of an
    animated texture usually has no `.mcmeta` of its own): used when this image is a strip of
    the same number of frames. None when the image is missing."""
    img = _get_or_load_image(tex_id, pack, non_color=non_color)
    if img is None:
        return None
    meta = pack.load_texture_meta(tex_id)
    if meta is not None and meta.get("animation") is not None:
        n = animation_frame_count(meta, img.size[0], img.size[1])
        return img, n, parse_animation(meta, n)
    if fallback is not None and fallback[0] > 1 and img.size[0] > 0 \
            and img.size[1] == img.size[0] * fallback[0]:
        return img, fallback[0], fallback[1]
    return img, 1, None


def _tag_material(mat, mode: str, n_frames: int, images: list, animated: bool = False) -> None:
    """Record on the material what the geometry post-process needs to know about its texture:
    the transparency mode, the number of animation frames stacked in the strip (so one visible
    pixel is texture height / frames) and the textures that decide whether a pixel is visible
    at all — the base texture plus the overlays, whose alphas are combined with MAXIMUM."""
    names = [i.name for i in images if i is not None]
    mat["mcmax_alpha_mode"] = mode
    mat["mcmax_frames"] = max(1, int(n_frames))
    mat["mcmax_textures"] = "\n".join(names)
    # any of its textures animated (an overlay or emissive layer may be while the base is not)
    mat["mcmax_animated"] = bool(animated or n_frames > 1)


def _material_texture_info(mat):
    """(images that carry the alpha, visible frame count, transparency mode) of a material.

    Reads what _tag_material stored; materials built by an older version of the add-on (a
    re-opened .blend) fall back to their colour image nodes — PBR maps are Non-Color and are
    skipped, since they say nothing about visibility."""
    if mat is None or mat.node_tree is None:
        return [], 1, "opaque"
    frames = max(1, int(mat.get("mcmax_frames", 1) or 1))
    stored = mat.get("mcmax_textures")
    if stored is None:
        imgs = [n.image for n in mat.node_tree.nodes
                if n.type == "TEX_IMAGE" and n.image is not None
                and n.image.colorspace_settings.name != "Non-Color"]
        return imgs, frames, mat.get("mcmax_alpha_mode", "clip")
    imgs = [bpy.data.images.get(n) for n in str(stored).split("\n") if n]
    return [i for i in imgs if i is not None], frames, mat.get("mcmax_alpha_mode", "clip")


# Bumped whenever the node setup a material gets changes: materials of the same name from an
# older version are rebuilt instead of reused (_get_or_create_material).
_MATERIAL_VERSION = 2


def _get_or_create_material(tex_id: str, pack: ResourcePack, use_pbr: bool = True,
                            tint: Optional[tuple] = None,
                            force_translucent: bool = False, animate: bool = True,
                            overlays: tuple = (), entity: bool = False):
    """Material with Principled BSDF + Image Texture (Closest/pixel-art).

    The transparency mode is chosen from the texture alpha: opaque / clip (cutout) /
    blend (glass, water); force_translucent (MC 1.21.4 object texture) forces the material
    to be blended. With use_pbr the pack's PBR maps (_n/_s) are wired. tint — (sRGB, label)
    of a tinted face (core.tints: the grass / foliage / water... color): the base color is
    multiplied by it; None = untinted.
    Animated textures (.mcmeta: water/lava/fire) are squashed to a single frame and, with
    animate, played back. The material name encodes the source texture and all these flags,
    so the cache does not mix variants nor reuse an old material after a pack change.

    entity — a closed-box mob or entity mesh: a blended material then draws only the nearest
    surface and culls back faces, so its far side never shows through."""
    base = _texture_strip(tex_id, pack) if tex_id else None
    img = base[0] if base is not None else None
    # Frame-strip animation (.mcmeta). Frame count N is derived from the loaded texture size.
    n_frames, anim = (base[1], base[2]) if base is not None else (1, None)
    # Determine up front whether PBR maps exist — the material name (cache) depends on it.
    has_pbr = bool(use_pbr and img is not None and (
        _get_or_load_image(tex_id + "_n", pack, non_color=True) is not None
        or _get_or_load_image(tex_id + "_s", pack, non_color=True) is not None))
    # Emissive overlay (OptiFine/ETF `<texture>_e.png`, suffix set by the packs): its colour
    # glows with its alpha as the strength — eyes, lanterns, sculk.
    em_strip = None
    if img is not None:
        from .random_entities import emissive_suffixes
        for em_suffix in emissive_suffixes(pack):
            em_strip = _texture_strip(tex_id + em_suffix, pack, fallback=(n_frames, anim))
            if em_strip is not None:
                break
    em_img = em_strip[0] if em_strip is not None else None
    # Overlay textures stacked on the same faces (BakedFace.overlays as (texture, glows, tint);
    # tint as for the base), loaded up front: they are part of the material's identity. Each
    # carries its own frame strip (the firefly bush's glowing layer is animated, its bush not).
    overlay_imgs = []
    if img is not None:
        for ov_id, glows, ov_tint in overlays:
            ov = _texture_strip(ov_id, pack)
            if ov is not None:
                overlay_imgs.append((ov[0], bool(glows), ov_tint, ov[1], ov[2]))
    animated = any(a is not None for a in
                   [anim] + [o[4] for o in overlay_imgs] + [em_strip[2] if em_strip else None])
    suffix = "_pbr" if has_pbr else ""
    if em_img is not None:
        suffix += "_em"
    if overlay_imgs:
        import hashlib
        sig = "|".join(f"{i.name}:{int(g)}" + (f":{tints.rgb_int(t[0]):06x}" if t else "")
                       for i, g, t, _n, _a in overlay_imgs)
        suffix += "_ov" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:8]
    if force_translucent:
        suffix += "_tl"
    if animated:
        suffix += "_anim" if animate else "_anims"   # animated vs static frame
    if tint is not None:
        suffix += f"_tint{tints.rgb_int(tint[0]):06x}"
    if entity:
        suffix += "_ent"
    if img is not None:
        mat_name = "mc_" + img.name + suffix   # img.name is already unique per source folder
    else:
        mat_name = (f"mc_{tex_id}" if tex_id else "mc_untextured") + suffix
    mat = bpy.data.materials.get(mat_name)
    if mat is not None and mat.get("mcmax_mat_version") == _MATERIAL_VERSION:
        return mat
    if mat is None:
        mat = bpy.data.materials.new(mat_name)
    nt = mat.node_tree                # Blender 5: a material always has its node tree
    # A material of this name built by an older add-on version is rebuilt in place, so the
    # objects already using it get the fix too (a cached stale material would hide it forever).
    nt.nodes.clear()
    nt.animation_data_clear()
    mat.use_backface_culling = False
    mat["mcmax_mat_version"] = _MATERIAL_VERSION

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (-300, 0)
    out.location = (100, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    mode = "opaque"
    base_color_out = None
    if img is not None:
        img.alpha_mode = "CHANNEL_PACKED"
        mode = _alpha_mode(img)
        if force_translucent:
            mode = "blend"     # honored: render as blended (glass) even with a dense alpha
        # one frame of a strip (played back with animate); a still image as is
        tex_color, tex_alpha = _strip_sampler(nt, img, n_frames, anim, animate, (-700, 0))
        color_out = tex_color

        if tint is not None:
            # Tint: base color × tint color (RGB node is visible and editable in material).
            color, label = tint
            color = _srgb_to_scene_linear(color)
            rgb = nt.nodes.new("ShaderNodeRGB")
            rgb.location = (-700, 300)
            rgb.label = label
            rgb.outputs[0].default_value = (color[0], color[1], color[2], 1.0)
            tmul = nt.nodes.new("ShaderNodeVectorMath")
            tmul.operation = "MULTIPLY"
            tmul.location = (-430, 200)
            nt.links.new(tex_color, tmul.inputs[0])
            nt.links.new(rgb.outputs[0], tmul.inputs[1])
            color_out = tmul.outputs[0]

        alpha_out = tex_alpha
        if overlay_imgs:
            color_out, alpha_out = _mix_overlays(nt, bsdf, color_out, alpha_out, overlay_imgs,
                                                 glow_free=em_img is None, animate=animate)
        base_color_out = color_out
        nt.links.new(color_out, bsdf.inputs["Base Color"])

        if mode == "clip":
            # A hard alpha threshold, like the old Alpha Clip: a sharp cut-out (leaves).
            thr = nt.nodes.new("ShaderNodeMath")
            thr.operation = "GREATER_THAN"
            thr.inputs[1].default_value = 0.5
            thr.location = (-400, -250)
            nt.links.new(alpha_out, thr.inputs[0])
            nt.links.new(thr.outputs["Value"], bsdf.inputs["Alpha"])
        elif mode == "blend":
            # Soft blending: alpha straight through -> clear glass, not a rough cut-out.
            nt.links.new(alpha_out, bsdf.inputs["Alpha"])

    if has_pbr:
        _wire_pbr(nt, bsdf, tex_id, pack, base_color_out, (n_frames, anim), animate)

    if em_strip is not None:
        _wire_emissive(nt, bsdf, em_strip, animate)

    _apply_transparency(mat, mode)
    _tag_material(mat, mode, n_frames, [img] + [o[0] for o in overlay_imgs], animated)
    if entity and mode == "blend":
        mat.use_transparency_overlap = False
        mat.use_backface_culling = True
    return mat


def _mix_overlays(nt, bsdf, color_out, alpha_out, overlay_imgs, glow_free: bool = True,
                  animate: bool = True):
    """Stack overlay textures over a base colour by their alpha (Mix nodes, in order) and
    return (colour output, alpha output). The alpha is the maximum of the base and overlay
    alphas, so an overlay can cover what the skin leaves transparent (a villager's farmer
    hat). The first glowing overlay (eyes) also drives the emission when the material has no
    emissive texture of its own. Each overlay is (image, glows, tint, frame count, animation) and
    plays its own frame strip (_strip_sampler)."""
    y = 350
    glowed = not glow_free
    for ov_img, glows, ov_tint, ov_frames, ov_anim in overlay_imgs:
        ov_img.alpha_mode = "CHANNEL_PACKED"
        ov_color, ov_alpha = _strip_sampler(nt, ov_img, ov_frames, ov_anim, animate, (-1000, y))
        ov_raw = ov_color
        if ov_tint is not None:
            # The overlay's own tint (grass block side overlay: the grass color).
            color, label = ov_tint
            color = _srgb_to_scene_linear(color)
            rgb = nt.nodes.new("ShaderNodeRGB")
            rgb.location = (-1000, y + 180)
            rgb.label = label
            rgb.outputs[0].default_value = (color[0], color[1], color[2], 1.0)
            tmul = nt.nodes.new("ShaderNodeVectorMath")
            tmul.operation = "MULTIPLY"
            tmul.location = (-760, y + 100)
            nt.links.new(ov_raw, tmul.inputs[0])
            nt.links.new(rgb.outputs[0], tmul.inputs[1])
            ov_color = tmul.outputs[0]
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MIX"
        mix.location = (-520, y)
        factor = next(s for s in mix.inputs if s.name == "Factor" and s.type == "VALUE")
        a_in, b_in = [s for s in mix.inputs if s.type == "RGBA"][:2]
        result = next(s for s in mix.outputs if s.type == "RGBA")
        nt.links.new(ov_alpha, factor)
        nt.links.new(color_out, a_in)
        nt.links.new(ov_color, b_in)
        color_out = result
        amax = nt.nodes.new("ShaderNodeMath")
        amax.operation = "MAXIMUM"
        amax.location = (-520, y - 140)
        nt.links.new(alpha_out, amax.inputs[0])
        nt.links.new(ov_alpha, amax.inputs[1])
        alpha_out = amax.outputs["Value"]
        if glows and not glowed:
            em_in = _bsdf_input(bsdf, "Emission Color")
            em_str = _bsdf_input(bsdf, "Emission Strength")
            if em_in is not None:
                nt.links.new(ov_color, em_in)
            if em_str is not None:
                nt.links.new(ov_alpha, em_str)
            glowed = True
        y += 600 if ov_anim is not None and ov_anim.interpolate else 280
    return color_out, alpha_out


def _wire_emissive(nt, bsdf, em_strip, animate: bool = True) -> None:
    """Emissive texture -> Principled emission: colour from the texture, strength = its alpha
    times an editable "Emission" value (replaces a LabPBR emission link, if any). em_strip is
    (image, frame count, animation): an animated emissive layer plays like any texture."""
    em_img, n_frames, anim = em_strip
    em_img.alpha_mode = "CHANNEL_PACKED"
    em_color, em_alpha = _strip_sampler(nt, em_img, n_frames, anim, animate, (-700, -700))
    em_in = _bsdf_input(bsdf, "Emission Color")
    em_str = _bsdf_input(bsdf, "Emission Strength")
    if em_in is not None:
        nt.links.new(em_color, em_in)
    if em_str is not None:
        level = nt.nodes.new("ShaderNodeValue")
        level.label = "Emission"
        level.outputs[0].default_value = 1.0
        level.location = (-700, -950)
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.location = (-450, -800)
        nt.links.new(em_alpha, mul.inputs[0])
        nt.links.new(level.outputs[0], mul.inputs[1])
        nt.links.new(mul.outputs["Value"], em_str)
