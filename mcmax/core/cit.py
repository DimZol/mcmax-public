# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""OptiFine / MCPatcher CIT (Custom Item Textures) support.

A CIT properties file (``assets/<ns>/optifine/cit/**/*.properties``, plus the legacy
``mcpatcher/cit/``) describes an alternate texture or model for an item, chosen in-game by
extra item properties: a custom name, NBT tags, damage, enchantment, and so on. For the
add-on those match conditions are just *labels*: we enumerate the overrides that target an
item and let the user pick one "state" to bake into the scene.

Two override kinds are supported:

  * ``texture=`` / ``texture.<var>=`` — replace the item's texture(s). The replacement png
    usually sits next to the .properties file (under ``optifine/cit/``), so it is resolved
    relative to that folder (and falls back to a normal ``textures/`` id).
  * ``model=`` — bake a different model entirely. Its textures are resolved the same way.

Pure Python (only stdlib) — no bpy — so it is tested offline like the rest of ``core``.
The bpy side (blender_mesh.add_item) only asks for an overlay pack + a model id to bake.
"""

from __future__ import annotations

import json
import os
import posixpath
from dataclasses import dataclass
from typing import Optional

from .mc_model import (
    ResourcePack, inside, resolve_model, resolve_texture_var, split_id, write_atomic,
)

# Where CIT lives inside a pack, relative to ``assets/<ns>/`` (new OptiFine + legacy).
CIT_DIRS = ("optifine/cit/", "mcpatcher/cit/")


# ---------------------------------------------------------------------------
# .properties parsing
# ---------------------------------------------------------------------------


def parse_properties(text: str) -> dict:
    """Parses a Java ``.properties`` file into a flat dict.

    Keys are separated from values by the first ``=`` or ``:`` (whichever comes first, so
    ``items=minecraft:diamond_sword`` keeps the namespaced value intact). Blank lines and
    ``#`` / ``!`` comments are ignored. Good enough for CIT — no escape/continuation logic.
    """
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#!":
            continue
        cut = [i for i in (line.find("="), line.find(":")) if i >= 0]
        if not cut:
            continue
        sep = min(cut)
        key = line[:sep].strip()
        if key:
            out[key] = line[sep + 1:].strip()
    return out


def _clean_match(value: str) -> str:
    """Strips an OptiFine match modifier prefix (``ipattern:``/``regex:``…) for display."""
    v = value.strip()
    for pre in ("ipattern:", "iregex:", "pattern:", "regex:"):
        if v.startswith(pre):
            return v[len(pre):].strip()
    return v


def _name_text(value: str) -> str:
    """Human text from an item-name match: a plain string, or the ``text`` of a JSON
    text-component (``{"text":"King's Sword"}``). Trailing/leading ``*`` wildcards dropped."""
    v = _clean_match(value).strip()
    if v.startswith("{"):
        try:
            data = json.loads(v)
            if isinstance(data, dict) and isinstance(data.get("text"), str):
                v = data["text"]
        except ValueError:
            pass
    return v.strip().strip('"').strip("*").strip()


def _norm_item(name: str) -> str:
    """Item id to a comparable form: drop the ``minecraft:`` and ``item/`` decorations."""
    s = name.strip()
    if s.startswith("minecraft:"):
        s = s[len("minecraft:"):]
    if s.startswith("item/"):
        s = s[len("item/"):]
    return s


@dataclass
class CITOverride:
    """One parsed CIT override targeting one or more items."""

    ns: str
    rel: str                       # e.g. "optifine/cit/swords/king.properties"
    props: dict
    items: frozenset               # normalized base item ids this override applies to

    @property
    def key(self) -> str:
        """Stable identifier (unique per source file) — used as the enum value."""
        return f"{self.ns}:{self.rel}"

    @property
    def dir(self) -> str:
        return posixpath.dirname(self.rel)

    @property
    def type(self) -> str:
        return self.props.get("type", "item").strip().lower()

    @property
    def weight(self) -> int:
        try:
            return int(self.props.get("weight", "0"))
        except ValueError:
            return 0

    @property
    def label(self) -> str:
        """Short, readable state name for the dropdown."""
        name = self.props.get("nbt.display.Name") or self.props.get("nbt.display.name")
        if name:
            txt = _name_text(name)
            if txt:
                return txt[:48]
        base = posixpath.basename(self.rel)
        if base.endswith(".properties"):
            base = base[:-len(".properties")]
        return base.replace("_", " ")[:48]

    @property
    def detail(self) -> str:
        """Longer description (enum tooltip): what distinguishes this state + its source."""
        bits = []
        name = self.props.get("nbt.display.Name") or self.props.get("nbt.display.name")
        if name:
            bits.append(f"named “{_name_text(name)}”")
        if self.props.get("damage"):
            bits.append(f"damage {self.props['damage']}")
        ench = self.props.get("enchantmentIDs") or self.props.get("enchantments")
        if ench:
            bits.append(f"enchant {ench}")
        kind = "model" if self.props.get("model") else "texture"
        src = posixpath.basename(self.rel)
        cond = (", ".join(bits) + " · ") if bits else ""
        return f"CIT {kind} — {cond}{src}"


def load_cit_overrides(pack: ResourcePack) -> list[CITOverride]:
    """Reads and parses every CIT properties file the pack stack exposes (top pack wins on
    a same-path collision — see LayeredResourcePack.list_cit / open_asset)."""
    out: list[CITOverride] = []
    seen: set[tuple] = set()
    for ns, rel in pack.list_cit():
        if (ns, rel) in seen:
            continue
        seen.add((ns, rel))
        data = pack.open_asset(ns, rel)
        if not data:
            continue
        props = parse_properties(data.decode("utf-8", "replace"))
        raw = props.get("items") or props.get("matchItems") or ""
        items = frozenset(_norm_item(x) for x in raw.replace(",", " ").split() if x.strip())
        out.append(CITOverride(ns, rel, props, items))
    return out


def cit_states_for_item(pack: ResourcePack, item_id: str) -> list[CITOverride]:
    """CIT overrides (type=item) whose item list contains ``item_id``, best match first.

    Sorted by descending ``weight`` then label, matching OptiFine's priority intent while
    staying stable for the UI."""
    target = _norm_item(item_id)
    res = [o for o in load_cit_overrides(pack)
           if o.type in ("item", "") and target in o.items]
    res.sort(key=lambda o: (-o.weight, o.label.lower()))
    return res


# ---------------------------------------------------------------------------
# Vanilla item model definitions (MC 1.21.4+: assets/<ns>/items/<id>.json)
#
# The modern successor to CIT: an item's client model is a tree of selectors that pick a
# model from the item's live properties — most usefully a `select` on the `custom_name`
# component (a renamed item -> a different model). We walk that tree and expose each such
# choice as a state, following rendering-context selectors (display_context, conditions...)
# down a representative branch so context fan-out doesn't multiply the states.
# ---------------------------------------------------------------------------

_STATE_COMPONENTS = ("custom_name", "item_name")


def _short(v) -> str:
    """`minecraft:custom_name` -> `custom_name` (namespace/id tail)."""
    return (v or "").split(":")[-1]


def _case_label(when) -> str:
    """First human string of a select case's ``when`` (a string, or a list of localized
    names like ``["Banana", "Банан"]`` — the first entry is used)."""
    if isinstance(when, list):
        for w in when:
            if isinstance(w, str) and w.strip():
                return w.strip()
        return ""
    return when.strip() if isinstance(when, str) else str(when)


def _pick_model(node) -> Optional[str]:
    """Collapse a model node to one concrete model id, following context branches
    (display_context, conditions, composites) to a representative leaf (the gui look)."""
    if not isinstance(node, dict):
        return node if isinstance(node, str) else None
    t = _short(node.get("type"))
    if t == "model":
        return node.get("model")
    if t == "select":
        cases = node.get("cases") or []
        if _short(node.get("property")) == "display_context":
            for c in cases:
                w = c.get("when")
                if "gui" in (w if isinstance(w, list) else [w]):
                    return _pick_model(c.get("model"))
        if cases:
            return _pick_model(cases[0].get("model"))
        return _pick_model(node.get("fallback"))
    if t == "range_dispatch":
        entries = node.get("entries") or []
        return _pick_model(entries[0].get("model") if entries else node.get("fallback"))
    if t == "condition":
        return _pick_model(node.get("on_false") or node.get("on_true"))
    if t == "composite":
        for m in node.get("models") or []:
            r = _pick_model(m)
            if r:
                return r
        return None
    for k in ("model", "fallback", "on_false", "base"):     # dye/potion/special/trident/...
        v = node.get(k)
        if isinstance(v, dict):
            r = _pick_model(v)
            if r:
                return r
        elif isinstance(v, str) and k == "model":
            return v
    return None


def _representative_child(node):
    """The one branch of a rendering-context selector that best represents the item in a
    scene (its gui appearance) — used to descend toward the user-facing state selector."""
    t = _short(node.get("type"))
    cases = node.get("cases") or []
    if t == "select":
        if _short(node.get("property")) == "display_context":
            for c in cases:
                w = c.get("when")
                if "gui" in (w if isinstance(w, list) else [w]):
                    return c.get("model")
        return node.get("fallback") or (cases[0].get("model") if cases else None)
    if t == "range_dispatch":
        entries = node.get("entries") or []
        return node.get("fallback") or (entries[0].get("model") if entries else None)
    if t == "condition":
        return node.get("on_false") or node.get("on_true")
    if t == "composite":
        models = node.get("models") or []
        return models[0] if models else None
    for k in ("model", "fallback", "base"):
        v = node.get(k)
        if isinstance(v, dict):
            return v
    return None


def _collect_def_states(node, out: list, seen: set) -> None:
    """Emits ``(label, model_id)`` for each user-selectable state in an item definition
    tree: a ``custom_name`` case or a ``custom_model_data`` threshold."""
    if not isinstance(node, dict):
        return
    t = _short(node.get("type"))
    comp = _short(node.get("component"))
    prop = _short(node.get("property"))

    def add(label, model):
        if model and (label, model) not in seen:
            seen.add((label, model))
            out.append((label, model))

    if t == "select" and comp in _STATE_COMPONENTS:
        for c in node.get("cases") or []:
            add(_case_label(c.get("when")), _pick_model(c.get("model")))
        return
    if t == "select" and comp == "custom_model_data":
        for c in node.get("cases") or []:
            add(f"CMD {_case_label(c.get('when'))}", _pick_model(c.get("model")))
        return
    if t == "range_dispatch" and prop == "custom_model_data":
        for e in node.get("entries") or []:
            add(f"CMD {e.get('threshold')}", _pick_model(e.get("model")))
        return
    _collect_def_states(_representative_child(node), out, seen)


def _item_def_ns_name(item_id: str) -> tuple[str, str]:
    ns, path = split_id(item_id.strip(), "items")
    if path.startswith("item/"):
        path = path[len("item/"):]
    return ns, path


def item_definition_states(pack: ResourcePack, item_id: str) -> list["ItemState"]:
    """States from a vanilla item model definition (``assets/<ns>/items/<id>.json``)."""
    ns, name = _item_def_ns_name(item_id)
    data = pack.open_asset(ns, f"items/{name}.json")
    if not data:
        return []
    try:
        defn = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return []
    out: list = []
    _collect_def_states(defn.get("model"), out, set())
    return [ItemState(key="model:" + model, label=label[:48],
                      detail=f"Item model — {model}", model=model)
            for label, model in out]


@dataclass
class ItemState:
    """One selectable alternate appearance of an item, for the UI/operator. Either a vanilla
    item-definition ``model`` swap, or an OptiFine ``cit`` override (needs the overlay pack)."""

    key: str                          # unique enum identifier
    label: str                        # short readable name
    detail: str                       # enum tooltip
    model: Optional[str] = None       # model id to bake (item-definition state)
    cit: Optional[CITOverride] = None  # OptiFine override (built via apply_cit)


def list_item_states(pack: ResourcePack, item_id: str) -> list[ItemState]:
    """Every alternate state for an item, from both OptiFine CIT (``optifine/cit/*.properties``)
    and the vanilla 1.21.4+ item model definitions (``assets/<ns>/items/<id>.json``)."""
    states = [ItemState(key="cit:" + o.key, label=o.label, detail=o.detail, cit=o)
              for o in cit_states_for_item(pack, item_id)]
    states.extend(item_definition_states(pack, item_id))
    return states


# ---------------------------------------------------------------------------
# Applying an override: an overlay pack + the model id to bake
# ---------------------------------------------------------------------------


class _CITOverlay(ResourcePack):
    """Base pack with a few texture ids / one model id redirected to the CIT replacements.

    Everything else delegates to the base so parents, PBR maps, animation meta, mod parts —
    all still resolve normally. ``tex_map`` maps a resolved texture id to a real file path;
    ``model_map`` maps a model id to its (already loaded) dict."""

    def __init__(self, base: ResourcePack, tex_map: dict, model_map: dict):
        self.base = base
        self.tex_map = tex_map
        self.model_map = model_map

    def load_model(self, name):
        _, path = split_id(name, "models")
        for k in (name, path):
            if k in self.model_map:
                return self.model_map[k]
        return self.base.load_model(name)

    def texture_path(self, name):
        _, path = split_id(name, "textures")
        for k in (name, path):
            if k in self.tex_map:
                return self.tex_map[k]
        return self.base.texture_path(name)

    def load_blockstate(self, name):
        return self.base.load_blockstate(name)

    def load_texture_meta(self, name):
        return self.base.load_texture_meta(name)

    def list_models(self, folder_id):
        return self.base.list_models(folder_id)

    def open_asset(self, ns, rel):
        return self.base.open_asset(ns, rel)

    def list_blockstates(self):
        return self.base.list_blockstates()

    def list_items(self):
        return self.base.list_items()

    def list_cit(self):
        return self.base.list_cit()


def _extract(cache_dir: str, ns: str, rel: str, data: bytes) -> Optional[str]:
    """Writes asset bytes to a stable per-source cache path and returns it (Blender needs a
    real file on disk to load an image; CIT pngs live under optifine/cit, not textures/).
    None for a path that would climb out of the cache (`texture=a/../../../../x` in a
    .properties file): nothing is written outside it."""
    root = os.path.join(cache_dir, "cit")
    out = os.path.join(root, ns, *rel.split("/"))
    if not inside(root, out):
        return None
    if not (os.path.isfile(out) and os.path.getsize(out) == len(data)):
        write_atomic(out, data)
    return out


def _cit_rel(cit_dir: str, value: str, ext: str) -> str:
    """CIT-relative asset path for a value (``king`` under ``optifine/cit/swords`` ->
    ``optifine/cit/swords/king.png``). Handles ``./`` and ``../`` segments."""
    return posixpath.normpath(f"{cit_dir}/{value}") + ext


def _clean_value(value: str, ext: str) -> str:
    v = value.strip().replace("\\", "/")
    if v.lower().endswith(ext):
        v = v[:-len(ext)]
    return v.lstrip("./")


def resolve_cit_texture(base: ResourcePack, ns: str, cit_dir: str, value: str,
                        cache_dir: Optional[str]) -> Optional[str]:
    """A CIT ``texture`` value -> a real .png path on disk, or None.

    Tries the file next to the .properties first (the common case), then a normal
    ``textures/<id>.png`` lookup (namespaced or absolute paths)."""
    v = _clean_value(value, ".png")
    if not v:
        return None
    if ":" not in v:
        rel = _cit_rel(cit_dir, v, ".png")
        data = base.open_asset(ns, rel)
        path = _extract(cache_dir, ns, rel, data) if data is not None and cache_dir else None
        if path:
            return path
    p = base.texture_path(v)
    return p if p and os.path.isfile(p) else None


def _load_cit_model(base: ResourcePack, o: CITOverride,
                    cache_dir: Optional[str]) -> tuple[Optional[str], Optional[dict]]:
    """Loads a CIT ``model=`` override -> (synthetic model id, dict), or (None, None).

    Resolved relative to the .properties folder first, then as a normal model id."""
    v = _clean_value(o.props.get("model", ""), ".json")
    if not v:
        return None, None
    if ":" not in v:
        rel = _cit_rel(o.dir, v, ".json")
        data = base.open_asset(o.ns, rel)
        if data is not None:
            try:
                return f"mcmax_cit:{o.ns}/{rel[:-len('.json')]}", json.loads(data.decode("utf-8"))
            except ValueError:
                return None, None
    m = base.load_model(v)
    return (v, m) if m is not None else (None, None)


def apply_cit(base: ResourcePack, o: CITOverride, item_id: str,
              cache_dir: Optional[str]) -> tuple[ResourcePack, Optional[str]]:
    """Builds the overlay pack for a chosen CIT state and the model id to bake with it.

    Returns ``(pack, model_override)``: pass both to the item baker so geometry and
    materials share the same redirected textures/model. ``model_override`` is None when the
    override only swaps textures (the item keeps its own model)."""
    from .item_model import _item_model_path, _layer_keys

    tex_map: dict[str, str] = {}
    model_map: dict[str, dict] = {}
    model_override = None

    if o.props.get("model"):
        mid, mdict = _load_cit_model(base, o, cache_dir)
        if mdict is not None:
            model_map[mid] = mdict
            model_override = mid

    overlay = _CITOverlay(base, tex_map, model_map)

    inspect = model_override or _item_model_path(item_id)
    try:
        resolved = resolve_model(inspect, overlay)
    except (FileNotFoundError, RecursionError):
        resolved = None

    def map_texture_var(var: str, value: str):
        real = resolve_cit_texture(base, o.ns, o.dir, value, cache_dir)
        if not real or resolved is None:
            return
        tid = resolve_texture_var(resolved.textures.get(var), resolved.textures)
        if tid:
            tex_map[tid] = real

    # texture.<var>= — replace a named texture variable of the model.
    for k, v in o.props.items():
        if k.startswith("texture.") and len(k) > len("texture."):
            map_texture_var(k[len("texture."):], v)
    # texture= — replace the item's base texture (its first layer).
    if "texture" in o.props and resolved is not None:
        layers = _layer_keys(resolved.textures)
        map_texture_var(layers[0] if layers else "layer0", o.props["texture"])

    # A model override may reference its own textures kept next to the .properties file.
    if model_override and resolved is not None:
        for var, val in resolved.textures.items():
            tid = resolve_texture_var(val, resolved.textures)
            if not tid or tid in tex_map:
                continue
            rel = _cit_rel(o.dir, tid.split(":")[-1], ".png")
            data = base.open_asset(o.ns, rel)
            path = _extract(cache_dir, o.ns, rel, data) if data is not None and cache_dir \
                else None
            if path:
                tex_map[tid] = path

    return overlay, model_override
