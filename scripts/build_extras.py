#!/usr/bin/env python3
"""Build mcmax/extras.bin, the hidden McMax Extras source, from the models in extras/.

    python scripts/build_extras.py

Every file of extras/ becomes an asset of the `mcmax_extras` namespace, named after the file:
  * `<id>.bbmodel` (Blockbench, cubes) -> an entity: a GeckoLib `geo/<id>.geo.json` exported the
    way Blockbench's own Bedrock export writes it, its first texture as
    `textures/entity/<id>.png` and its animations as `animations/<id>.animation.json`;
  * `<id>.obj` + `<id>.png` (a mesh, Y up, one block per unit) -> an item:
    `models/item/<id>.json` with the OBJ loader.

The pack is stored scrambled (core/extras_pack.py), so the extension zip does not show it.
build_extension.py runs this first; without an extras/ folder the existing file is kept.
"""

import base64
import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "extras")
OUT = os.path.join(REPO, "mcmax", "extras.bin")
sys.path.insert(0, os.path.join(REPO, "mcmax", "core"))

import extras_pack  # noqa: E402

NS = extras_pack.NAMESPACE
_DIRS = ("north", "east", "south", "west", "up", "down")


def _num(v):
    """A keyframe value: a number, or the MoLang text as it is."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def _round(v: float):
    v = round(float(v), 5)
    return int(v) if v == int(v) else v


def _vec(values):
    return [_round(v) for v in values]


# ---------------------------------------------------------------------------
# Blockbench -> GeckoLib geometry
# ---------------------------------------------------------------------------

def _texture(data: dict):
    """(png bytes, uv width, uv height) of the model's first texture."""
    textures = data.get("textures") or []
    if not textures:
        raise ValueError("no texture")
    tex = textures[0]
    source = tex.get("source", "")
    if not source.startswith("data:image/png;base64,"):
        raise ValueError(f"texture {tex.get('name')} is not embedded")
    res = data.get("resolution") or {}
    tw = tex.get("uv_width") or res.get("width") or 16
    th = tex.get("uv_height") or res.get("height") or 16
    return base64.b64decode(source.split(",", 1)[1]), tw, th


def _cube(el: dict) -> dict:
    """One Blockbench cube as Blockbench's Bedrock export writes it: X mirrored, rotations
    (-x, -y, z), box UV when every face is drawn, else per-face UV (up/down flipped)."""
    fr, to = el["from"], el["to"]
    size = [to[i] - fr[i] for i in range(3)]
    cube = {"origin": _vec([-to[0], fr[1], fr[2]]), "size": _vec(size)}
    faces = el.get("faces") or {}
    drawn = {d: f for d, f in faces.items() if d in _DIRS and f.get("texture") is not None}
    box = (el.get("box_uv") and len(drawn) == 6
           and all(float(s) == int(s) for s in size))
    if box:
        cube["uv"] = _vec(el.get("uv_offset") or [0, 0])
        if el.get("mirror_uv"):
            cube["mirror"] = True
    else:
        uv = {}
        for d in _DIRS:
            f = drawn.get(d)
            if f is None:
                continue
            u1, v1, u2, v2 = f["uv"]
            u, v, us, vs = u1, v1, u2 - u1, v2 - v1
            if d in ("up", "down"):
                u, v, us, vs = u + us, v + vs, -us, -vs
            entry = {"uv": _vec([u, v]), "uv_size": _vec([us, vs])}
            if f.get("rotation"):
                entry["uv_rotation"] = int(f["rotation"])
            uv[d] = entry
        cube["uv"] = uv
    if el.get("inflate"):
        cube["inflate"] = _round(el["inflate"])
    rot = el.get("rotation") or [0, 0, 0]
    if any(rot):
        o = el.get("origin") or [0, 0, 0]
        cube["pivot"] = _vec([-o[0], o[1], o[2]])
        cube["rotation"] = _vec([-rot[0], -rot[1], rot[2]])
    return cube


def _shown(node: dict) -> bool:
    return node.get("export", True) is not False and node.get("visibility", True) is not False


def bbmodel_to_geo(data: dict, ident: str):
    """(geo.json dict, {group uuid: bone name}) of a Blockbench model made of cubes."""
    _png, tw, th = _texture(data)
    elements = {e["uuid"]: e for e in data.get("elements", [])}
    groups = {g["uuid"]: g for g in data.get("groups", []) if isinstance(g, dict)}
    bones, names, used = [], {}, set()

    def bone_name(group: dict) -> str:
        name = str(group.get("name") or "bone")
        if "�" in name or not name.strip():         # names lost to a broken encoding
            name = "bone"
        base, n = name, 1
        while name in used:
            n += 1
            name = f"{base}{n}"
        used.add(name)
        return name

    def add_bone(group: dict, children: list, parent) -> None:
        if not _shown(group):
            return
        name = bone_name(group)
        if group.get("uuid"):
            names[group["uuid"]] = name
        o = group.get("origin") or [0, 0, 0]
        bone = {"name": name, "pivot": _vec([-o[0], o[1], o[2]])}
        if parent:
            bone["parent"] = parent
        rot = group.get("rotation") or [0, 0, 0]
        if any(rot):
            bone["rotation"] = _vec([-rot[0], -rot[1], rot[2]])
        cubes = []
        bones.append(bone)
        for child in children:
            if isinstance(child, str):
                el = elements.get(child)
                if el is not None and el.get("type", "cube") == "cube" and _shown(el):
                    cubes.append(_cube(el))
            elif isinstance(child, dict):
                info = groups.get(child.get("uuid")) or child
                add_bone(info, child.get("children") or [], name)
        if cubes:
            bone["cubes"] = cubes

    loose = [c for c in data.get("outliner", []) if isinstance(c, str)]
    if loose:                       # cubes outside any group: Blockbench's `bb_main` bone
        add_bone({"name": "bb_main"}, loose, None)
    for node in data.get("outliner", []):
        if isinstance(node, dict):
            info = groups.get(node.get("uuid")) or node
            add_bone(info, node.get("children") or [], None)

    geo = {"format_version": "1.12.0", "minecraft:geometry": [{
        "description": {"identifier": f"geometry.{ident}",
                        "texture_width": tw, "texture_height": th},
        "bones": bones}]}
    return geo, names


def bbmodel_animations(data: dict, ident: str, names: dict):
    """The model's animations in GeckoLib's `.animation.json` form, or None without any."""
    out = {}
    for anim in data.get("animations", []) or []:
        bones = {}
        for key, animator in (anim.get("animators") or {}).items():
            if animator.get("type", "bone") != "bone" or key not in names:
                continue
            channels = {}
            for kf in sorted(animator.get("keyframes", []), key=lambda k: k.get("time", 0)):
                channel = kf.get("channel")
                points = kf.get("data_points") or []
                if channel not in ("rotation", "position", "scale") or not points:
                    continue
                vecs = [[_num(p.get(a, 0)) for a in "xyz"] for p in points]
                mode = kf.get("interpolation", "linear")
                if mode == "catmullrom":
                    value = {"post": vecs[-1], "lerp_mode": "catmullrom"}
                elif mode == "step" or len(vecs) > 1:
                    value = {"pre": vecs[0], "post": vecs[-1]}
                else:
                    value = vecs[0]
                channels.setdefault(channel, {})[str(_round(kf.get("time", 0)))] = value
            if channels:
                bones[names[key]] = channels
        if not bones:
            continue
        entry = {}
        loop = anim.get("loop")
        if loop == "loop":
            entry["loop"] = True
        elif loop == "hold":
            entry["loop"] = "hold_on_last_frame"
        if anim.get("length"):
            entry["animation_length"] = _round(anim["length"])
        entry["bones"] = bones
        out[f"animation.{ident}.{anim.get('name', 'animation')}"] = entry
    if not out:
        return None
    return {"format_version": "1.8.0", "animations": out}


# ---------------------------------------------------------------------------
# OBJ -> item
# ---------------------------------------------------------------------------

def obj_item(text: str, ident: str) -> dict:
    """The pack files of a mesh item: the OBJ with one material, its .mtl and the model."""
    lines = [f"mtllib {ident}.mtl"]
    for line in text.splitlines():
        if line.startswith(("mtllib ", "usemtl ")):
            continue
        if line.startswith("f ") and "usemtl texture" not in lines:
            lines.append("usemtl texture")
        lines.append(line)
    model = {"loader": "neoforge:obj", "model": f"{NS}:models/item/{ident}.obj",
             "textures": {"texture": f"{NS}:item/{ident}", "particle": f"{NS}:item/{ident}"}}
    base = f"assets/{NS}/models/item/{ident}"
    return {f"{base}.obj": ("\n".join(lines) + "\n").encode("utf-8"),
            f"{base}.mtl": b"newmtl texture\nmap_Kd #texture\n",
            f"{base}.json": json.dumps(model, indent=2).encode("utf-8")}


# ---------------------------------------------------------------------------

_ID = re.compile(r"^[a-z0-9_]+$")


def build_files(src: str = SRC) -> dict:
    files = {"pack.mcmeta": json.dumps(
        {"pack": {"pack_format": 34, "description": "McMax Extras"}}, indent=2).encode("utf-8")}
    for fn in sorted(os.listdir(src)):
        ident, ext = os.path.splitext(fn)
        if ext not in (".bbmodel", ".obj"):
            continue
        if not _ID.match(ident):
            raise ValueError(f"{fn}: the name must be lowercase letters, digits and _")
        path = os.path.join(src, fn)
        if ext == ".bbmodel":
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            geo, names = bbmodel_to_geo(data, ident)
            png, _tw, _th = _texture(data)
            files[f"assets/{NS}/geo/{ident}.geo.json"] = json.dumps(geo, indent=1).encode("utf-8")
            files[f"assets/{NS}/textures/entity/{ident}.png"] = png
            anims = bbmodel_animations(data, ident, names)
            if anims:
                files[f"assets/{NS}/animations/{ident}.animation.json"] = json.dumps(
                    anims, indent=1).encode("utf-8")
        else:
            png = os.path.join(src, ident + ".png")
            if not os.path.isfile(png):
                raise ValueError(f"{fn}: {ident}.png (its texture) is missing")
            with open(path, encoding="utf-8") as fh:
                files.update(obj_item(fh.read(), ident))
            with open(png, "rb") as fh:
                files[f"assets/{NS}/textures/item/{ident}.png"] = fh.read()
    return files


def main() -> int:
    if not os.path.isdir(SRC):
        print(f"no {os.path.relpath(SRC, REPO)}/: {os.path.relpath(OUT, REPO)} kept as it is")
        return 0
    files = build_files()
    blob = extras_pack.encode(files)
    old = None
    if os.path.isfile(OUT):
        with open(OUT, "rb") as fh:
            old = fh.read()
    if blob != old:
        with open(OUT, "wb") as fh:
            fh.write(blob)
    models = [n for n in files if n.endswith(".geo.json") or n.endswith(".obj")]
    print(f"{os.path.relpath(OUT, REPO)}: {len(blob)} bytes, "
          f"{'updated' if blob != old else 'unchanged'} ({len(models)} models)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
