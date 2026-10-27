# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Poses read from a GeckoLib `.animation.json` (Bedrock animation format).

A mod animates its GeckoLib mobs in these files, and every animation is a set of per-bone
channels — `rotation`, `position`, `scale` — as keyframes over time. Playing them back is out
of scope (the add-on bakes one still model), but a single frame of an animation is exactly what
a "pose" is: the mob sitting, flying, biting, dead. So each animation is read *at one keyframe*
and offered as a pose beside the model's own rest pose.

Which keyframe: the one furthest from rest, measured over every bone the animation touches. A
pose-style animation (one keyframe that holds a stance) then gives that stance, and a cyclic
one (a wingbeat, a walk) gives the extreme of the cycle, which is what reads as a pose in a
still. An animation that never leaves the rest pose is not offered at all.

Conventions match `entity_import.parse_geo`, which puts a Bedrock model into GeckoLib's runtime
space: X is negated, and a rotation becomes (-x, -y, z). An animation's values are added to the
bone's own pose exactly as GeckoLib adds them to its initial snapshot, so a posed model looks
the way Blockbench's animation preview does.

MoLang expressions (`"math.sin(query.anim_time * 100)"`) are a runtime value, not a keyframe;
they read as 0, which leaves that channel at rest.

Pure data, no bpy.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("mcmax")

# Model space vs the Bedrock file (see entity_import.parse_geo): the X axis is mirrored, and a
# rotation about the mirrored X or Y axis turns the other way.
_ROTATE_SIGNS = (-1.0, -1.0, 1.0)
_POSITION_SIGNS = (-1.0, 1.0, 1.0)

# What counts as "far from rest": degrees, model units (a sixteenth of a block) and a scale
# factor are not comparable, so each is weighted into the same rough scale.
_W_ROTATE = 1.0
_W_POSITION = 2.0
_W_SCALE = 45.0

_CHANNELS = ("rotation", "position", "scale")
_REST = {"rotation": (0.0, 0.0, 0.0), "position": (0.0, 0.0, 0.0), "scale": (1.0, 1.0, 1.0)}


@dataclass
class GeoPose:
    """One animation, read at the keyframe furthest from the rest pose."""
    id: str                                    # the animation's name, as the file writes it
    label: str = ""
    time: float = 0.0                          # the keyframe time the pose was read at
    bones: dict = field(default_factory=dict)  # bone -> {channel: (x, y, z)}, model space

    def deviation(self) -> float:
        return sum(_deviation(ch, v) for chans in self.bones.values()
                   for ch, v in chans.items())


# ---------------------------------------------------------------------------
# reading the file
# ---------------------------------------------------------------------------

def _num(v, default: float = 0.0) -> float:
    """A keyframe component. A MoLang expression is a runtime value — it reads as the default."""
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return default
    return default


def _vector(value, default) -> Optional[tuple]:
    """A keyframe value -> (x, y, z). Bedrock writes it as `[x, y, z]`, as `{"vector": [...]}`,
    or as `{"pre": <value>, "post": <value>}` for a step (the post value is the one that holds
    from this time on). A single number means all three axes."""
    if isinstance(value, (int, float, str)):
        n = _num(value, default[0])
        return (n, n, n)
    if isinstance(value, list):
        if len(value) < 3:
            return None
        return tuple(_num(value[i], default[i]) for i in range(3))
    if isinstance(value, dict):
        for key in ("post", "vector", "pre"):
            if key in value:
                return _vector(value[key], default)
    return None


def _channel(raw, default) -> Optional[list]:
    """One bone channel -> [(time, (x, y, z))], sorted. A channel given as a bare value holds
    that value for the whole animation."""
    fixed = _vector(raw, default)
    if fixed is not None:
        return [(0.0, fixed)]
    if not isinstance(raw, dict):
        return None
    keys = []
    for time, value in raw.items():
        vec = _vector(value, default)
        if vec is None:
            continue
        try:
            keys.append((float(time), vec))
        except (TypeError, ValueError):
            continue
    return sorted(keys) or None


def _at(keys: list, time: float, default) -> tuple:
    """A channel's value at `time`: the surrounding keyframes, interpolated linearly. Easing is
    ignored on purpose — a keyframe is read as it was authored, and the interpolation only
    matters for a time another channel put on the table."""
    if not keys:
        return tuple(default)
    if time <= keys[0][0]:
        return keys[0][1]
    if time >= keys[-1][0]:
        return keys[-1][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if t0 <= time <= t1:
            span = t1 - t0
            f = (time - t0) / span if span > 1e-9 else 0.0
            return tuple(v0[i] + (v1[i] - v0[i]) * f for i in range(3))
    return keys[-1][1]


def _deviation(channel: str, value) -> float:
    rest = _REST[channel]
    weight = {"rotation": _W_ROTATE, "position": _W_POSITION}.get(channel, _W_SCALE)
    return weight * sum(abs(value[i] - rest[i]) for i in range(3))


def _label(name: str) -> str:
    """`animation.wisp.flying` -> "Flying"; `scapegoat_run_accent` -> "Scapegoat Run Accent".

    GeckoLib names an animation `animation.<mob>.<what>`; what is left after dropping the
    prefix and the mob is the pose. A plain name is taken as it stands."""
    parts = [p for p in name.split(".") if p]
    if parts and parts[0] == "animation":
        parts = parts[1:]
    if len(parts) > 1:
        parts = parts[1:]
    return " ".join(parts).replace("_", " ").replace("-", " ").title() or name


def parse_animations(data: dict) -> list:
    """A parsed `.animation.json` -> [GeoPose], in file order, skipping the animations that
    never leave the rest pose."""
    animations = (data or {}).get("animations")
    if not isinstance(animations, dict):
        return []
    out = []
    for name, anim in animations.items():
        pose = _pose_of(str(name), anim)
        if pose is not None:
            out.append(pose)
    return out


def _pose_of(name: str, anim) -> Optional[GeoPose]:
    """One animation -> the pose at its most extreme keyframe, or None when it has none."""
    bones = (anim or {}).get("bones") if isinstance(anim, dict) else None
    if not isinstance(bones, dict):
        return None
    channels: dict = {}          # bone -> {channel: [(time, vec)]}
    times = {0.0}
    for bone, raw in bones.items():
        if not isinstance(raw, dict):
            continue
        for channel in _CHANNELS:
            if channel not in raw:
                continue
            keys = _channel(raw[channel], _REST[channel])
            if not keys:
                continue
            channels.setdefault(str(bone), {})[channel] = keys
            times.update(t for t, _v in keys)
    if not channels:
        return None

    best, best_dev = None, 0.0
    for time in sorted(times):
        dev = sum(_deviation(channel, _at(keys, time, _REST[channel]))
                  for chans in channels.values() for channel, keys in chans.items())
        if dev > best_dev + 1e-9:
            best, best_dev = time, dev
    if best is None:
        return None                              # the animation holds the rest pose
    posed = {}
    for bone, chans in channels.items():
        values = {}
        for channel, keys in chans.items():
            value = _at(keys, best, _REST[channel])
            if _deviation(channel, value) > 1e-9:
                values[channel] = _signed(channel, value)
        if values:
            posed[bone] = values
    if not posed:
        return None
    return GeoPose(id=name, label=_label(name), time=best, bones=posed)


def _signed(channel: str, value) -> tuple:
    """A Bedrock value -> model space (see _ROTATE_SIGNS)."""
    if channel == "rotation":
        return tuple(value[i] * _ROTATE_SIGNS[i] for i in range(3))
    if channel == "position":
        return tuple(value[i] * _POSITION_SIGNS[i] for i in range(3))
    return tuple(value)


def load_poses(raw: Optional[bytes]) -> list:
    """The poses of an animation file's bytes ([] when it cannot be read)."""
    if not raw:
        return []
    try:
        return parse_animations(json.loads(raw.decode("utf-8-sig", "replace")))
    except (ValueError, AttributeError, TypeError):
        log.debug("McMax: unreadable GeckoLib animation file", exc_info=True)
        return []


# ---------------------------------------------------------------------------
# posing a model
# ---------------------------------------------------------------------------

def apply_pose(bones: list, pose: GeoPose) -> int:
    """Pose an `entity_import` bone tree in place; returns how many bones the pose moved.

    A pose adds to what the bone already is, the way GeckoLib adds an animation to the model's
    initial snapshot: rotations and positions add, scales multiply."""
    moved = 0
    for bone in _walk(bones):
        values = pose.bones.get(bone.name)
        if not values:
            continue
        rotate = values.get("rotation")
        if rotate:
            bone.rotate = tuple(bone.rotate[i] + rotate[i] for i in range(3))
        position = values.get("position")
        if position:
            bone.translate = tuple(bone.translate[i] + position[i] for i in range(3))
        scale = values.get("scale")
        if scale:
            bone.scale = tuple(bone.scale[i] * scale[i] for i in range(3))
        moved += 1
    return moved


def bone_names(bones: list) -> set:
    return {b.name for b in _walk(bones) if b.name}


def _walk(bones: list):
    for bone in bones:
        yield bone
        yield from _walk(bone.children or ())
