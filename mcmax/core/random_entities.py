# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
OptiFine / ETF random entity rules and the pack path conventions they rely on.

Resource packs vary entities with two kinds of rule files, both Java `.properties`:

  * random textures — `optifine/random/entity/<path>.properties` (also `etf/random/` and the
    legacy `optifine/mob/`) next to numbered alternatives `<path>2.png`, `<path>3.png`...;
    rules `textures.N` / `skins.N` list texture indices, optional `weights.N`, and conditions
    (`biomes.N`, `heights.N`, `name.N`, `baby.N`, `professions.N`, `nbt.N.<tag>`...);
  * alternative models — `optifine/cem/<entity>.properties` with `models.N` naming
    `<entity>K.jem` (or a `.jem` path) under the same kind of conditions.

The game picks one option per entity from its world state. We have no world, so rules are
parsed into data the variation constructor can offer as choices: every option stays
selectable, conditions become readable labels, weights drive seeded random picks.

Also here: OptiFine's resource path resolution (`./`, `~/`, bare file names, `ns:path`) and
texture ids for files outside `textures/` (a `../` id, which the resource packs normalize).
Pure Python, no bpy.
"""

from __future__ import annotations

import logging
import posixpath
import re
from dataclasses import dataclass, field
from typing import Optional

from .cit import parse_properties
from .mc_model import ResourcePack

log = logging.getLogger("mcmax")

_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
_RANGE = re.compile(r"^(-?\d+)-(-?\d+)$")
_CHOICE_KEYS = ("textures", "skins", "models")


# ---------------------------------------------------------------------------
# .properties rules
# ---------------------------------------------------------------------------

def decode_escapes(text: str) -> str:
    """Java `\\uXXXX` escapes -> characters (rule names are often written that way)."""
    return _UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)


def parse_int_list(value: str) -> list:
    """`"1-3 7, 9"` -> [1, 2, 3, 7, 9]. Tokens split on whitespace or commas; a descending
    range counts down; unreadable tokens are skipped."""
    out = []
    for tok in re.split(r"[\s,]+", value or ""):
        if not tok:
            continue
        m = _RANGE.match(tok)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            step = 1 if b >= a else -1
            out.extend(range(a, b + step, step))
            continue
        try:
            out.append(int(tok))
        except ValueError:
            continue
    return out


@dataclass
class Rule:
    """One numbered rule of a random-entity or CEM `.properties` file."""
    index: int
    choices: list                  # texture indices (int) or model references (int or path)
    weights: list = field(default_factory=list)
    conditions: dict = field(default_factory=dict)   # "biomes" / "nbt.Tame" / ... -> raw value
    title: str = ""                # the comment written above the rule ("#Lush Caves")

    def weight_of(self, position: int) -> float:
        """Weight of the choice at `position`; OptiFine treats missing weights as 1."""
        if position < len(self.weights):
            return float(max(self.weights[position], 0))
        return 1.0 if not self.weights else 0.0


def _choice_tokens(value: str) -> list:
    out = []
    for tok in re.split(r"[\s,]+", value or ""):
        if not tok:
            continue
        if _RANGE.match(tok) or tok.lstrip("-").isdigit():
            out.extend(parse_int_list(tok))
        else:
            out.append(tok)                          # a model path such as ./creeper2.jem
    return out


_PROPERTY_LINE = re.compile(r"^[A-Za-z_][\w.]*\s*[=:]")


def _rule_titles(text: str) -> dict:
    """Rule number -> its title comment. Most packs write the title above the rule's first
    property (`#Swamp`, `#Copper Helmets`); some write it below the rule's properties instead.
    The first rule decides: a comment right above it means titles above, otherwise a comment
    right after it means titles below. Commented-out properties (`#models.14=...`) are not
    titles."""
    above: dict = {}
    below: dict = {}
    order: list = []
    comment = ""
    last = None                  # rule number of the last property line
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line[0] in "#!":
            body = line.lstrip("#!").strip()
            if body and not _PROPERTY_LINE.match(body):
                comment = body
                if last is not None and last not in below:
                    below[last] = body
            continue
        _head, _, rest = line.partition(".")
        num = re.match(r"(\d+)", rest)
        n = int(num.group(1)) if num else None
        if n is not None and n not in above:
            above[n] = comment
            order.append(n)
        last = n
        comment = ""
    if order and not above.get(order[0]) and below.get(order[0]):
        return {n: below.get(n, "") for n in order}
    return above


_SAMPLE_RANGE = re.compile(r"^\(?(-?\d+(?:\.\d+)?)\)?(?:-\(?(-?\d+(?:\.\d+)?)\)?)?$")


def rule_context(rule: "Rule") -> dict:
    """A context (biome, height) in which `rule` matches — its first biome and the middle of
    its first height range — for linking axes: a choice made explicitly from this rule lets
    the Auto axes pick what the game would pick in the same place."""
    out: dict = {}
    biomes = (rule.conditions.get("biomes") or "").split()
    if biomes:
        out["biome"] = biomes[0].split(":")[-1].lower()
    for tok in re.split(r"[\s,]+", rule.conditions.get("heights") or ""):
        m = _SAMPLE_RANGE.match(tok)
        if m:
            lo = float(m.group(1))
            hi = float(m.group(2)) if m.group(2) is not None else lo
            out["height"] = (lo + hi) / 2.0
            break
    return out


def parse_rules(text: str) -> list:
    """All rules of a `.properties` text, ordered by rule number. Keys look like
    `<prop>.<N>` or `nbt.<N>.<tag path>`; keys without a rule number are ignored."""
    text = decode_escapes(text or "")
    props = parse_properties(text)
    titles = _rule_titles(text)
    rules: dict = {}
    for key, value in props.items():
        head, _, rest = key.partition(".")
        num, _, tail = rest.partition(".")
        if not num.isdigit():
            continue
        rule = rules.setdefault(int(num), Rule(int(num), [], title=titles.get(int(num), "")))
        prop = head if not tail else f"{head}.{tail}"
        if head in _CHOICE_KEYS and not tail:
            rule.choices = _choice_tokens(value)
        elif head == "weights" and not tail:
            rule.weights = parse_int_list(value)
        else:
            rule.conditions[prop] = value.strip()
    return [rules[i] for i in sorted(rules) if rules[i].choices]


def _name_label(value: str) -> str:
    """A readable name out of an OptiFine name match: the first regex alternative, the
    pattern without wildcards, or the plain value."""
    v = value.strip()
    for pre in ("iregex:", "regex:"):
        if v.startswith(pre):
            body = v[len(pre):].strip().lstrip("^").rstrip("$")
            if body.startswith("(") and body.endswith(")"):
                body = body[1:-1]
            first = body.split("|", 1)[0]
            return re.sub(r"[\\^$.*+?()\[\]{}]", "", first).strip() or body
    for pre in ("ipattern:", "pattern:"):
        if v.startswith(pre):
            return v[len(pre):].replace("*", "").replace("?", "").strip()
    return v


def describe_conditions(rule: Rule) -> str:
    """Short label of a rule's conditions, e.g. `name Ryzhik · biomes jungle, bamboo_jungle`."""
    parts = []
    for key, value in rule.conditions.items():
        if not value:
            continue
        if key == "name":
            parts.append(f"name {_name_label(value)}")
        elif key == "biomes":
            names = value.split()
            parts.append("biomes " + ", ".join(names[:3]) + ("…" if len(names) > 3 else ""))
        elif key == "baby":
            parts.append("baby" if value.lower().startswith("t") else "adult")
        else:
            parts.append(f"{key} {value}")
    return " · ".join(parts)


_RANGE_TOKEN = re.compile(r"^\(?(-?\d+(?:\.\d+)?)\)?(?:-\(?(-?\d+(?:\.\d+)?)\)?)?$")


def in_ranges(value: float, spec: str) -> bool:
    """`value` within any range of an OptiFine range list: `50-255`, `(-64)-49`, `-20`, a
    reversed `49-32` (packs write those too)."""
    for tok in re.split(r"[\s,]+", spec or ""):
        m = _RANGE_TOKEN.match(tok)
        if not m:
            continue
        lo = float(m.group(1))
        hi = float(m.group(2)) if m.group(2) is not None else lo
        if min(lo, hi) <= value <= max(lo, hi):
            return True
    return False


def name_matches(spec: str, name: str) -> bool:
    """OptiFine name matching: `pattern:`/`ipattern:` wildcards, `regex:`/`iregex:`, else an
    exact name."""
    v = spec.strip()
    for pre, flags in (("iregex:", re.IGNORECASE), ("regex:", 0)):
        if v.startswith(pre):
            try:
                return re.fullmatch(v[len(pre):], name, flags) is not None
            except re.error:
                return False
    for pre, flags in (("ipattern:", re.IGNORECASE), ("pattern:", 0)):
        if v.startswith(pre):
            rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c)
                         for c in v[len(pre):])
            return re.fullmatch(rx, name, flags) is not None
    return v == name


def rule_matches(rule: Rule, biome: Optional[str] = None, height: Optional[float] = None,
                 baby: Optional[bool] = None, name: Optional[str] = None) -> bool:
    """Whether a rule applies to an entity in this context. Conditions on world state we do
    not model (nbt, professions, health, weather...) never match, so such rules are only
    reachable by choosing their options explicitly."""
    for key, raw in rule.conditions.items():
        if key == "biomes":
            wanted = {b.split(":")[-1].lower() for b in raw.split()}
            if biome is None or biome.split(":")[-1].lower() not in wanted:
                return False
        elif key == "heights":
            if height is None or not in_ranges(height, raw):
                return False
        elif key in ("minHeight", "maxHeight"):
            try:
                limit = float(raw)
            except ValueError:
                return False
            if height is None or (height < limit if key == "minHeight" else height > limit):
                return False
        elif key == "baby":
            if baby is None or raw.strip().lower().startswith("t") != baby:
                return False
        elif key in ("name", "names"):
            if not name or not name_matches(raw, name):
                return False
        else:
            return False
    return True


def pick_choice(rules: list, available, r: float, **context):
    """The choice the game would make: the first rule that matches the context, then a
    weighted pick among its available choices with the entity's random value r in [0, 1).
    None when no rule applies."""
    for rule in rules:
        if not rule_matches(rule, **context):
            continue
        items = [(c, rule.weight_of(i)) for i, c in enumerate(rule.choices) if c in available]
        total = sum(w for _c, w in items)
        if total <= 0:
            continue
        x = r * total
        for c, w in items:
            x -= w
            if x < 0:
                return c
        return items[-1][0]
    return None


# ---------------------------------------------------------------------------
# OptiFine resource paths
# ---------------------------------------------------------------------------

def resolve_path(value: str, base_dir: str, ext: str, ns: str = "minecraft") -> tuple:
    """OptiFine resource path -> (namespace, rel) with rel relative to `assets/<ns>/`.

    `./x` and a bare file name are relative to `base_dir` (the folder of the file that
    references it), `~/x` to `optifine/`, `ns:path` names another namespace, anything else is
    relative to the namespace root (`textures/entity/cow/cow.png`). `ext` is added when the
    value has none."""
    v = (value or "").strip().replace("\\", "/")
    if ":" in v and not v.startswith(("./", "~/")):
        ns, v = v.split(":", 1)
    if v.startswith(f"assets/{ns}/"):
        v = v[len(f"assets/{ns}/"):]
    if v.startswith("./"):
        rel = posixpath.join(base_dir, v[2:])
    elif v.startswith("~/"):
        rel = "optifine/" + v[2:]
    elif "/" not in v:
        rel = posixpath.join(base_dir, v)
    else:
        rel = v.lstrip("/")
    rel = posixpath.normpath(rel)
    if ext and not rel.lower().endswith(ext):
        rel += ext
    return ns, rel


def texture_id(ns: str, rel: str) -> str:
    """A texture id for the PNG at `assets/<ns>/<rel>`: `entity/cow/cow` for files under
    `textures/`, a `../optifine/cem/ryzhik` id for files elsewhere (resolved by the packs)."""
    path = rel[:-4] if rel.lower().endswith(".png") else rel
    path = path[len("textures/"):] if path.startswith("textures/") else "../" + path
    return path if ns == "minecraft" else f"{ns}:{path}"


def texture_rel(tex_id: str) -> tuple:
    """Inverse of texture_id: (namespace, rel of the PNG under `assets/<ns>/`)."""
    ns, path = tex_id.split(":", 1) if ":" in tex_id else ("minecraft", tex_id)
    return ns, posixpath.normpath("textures/" + path) + ".png"


# ---------------------------------------------------------------------------
# emissive textures
# ---------------------------------------------------------------------------

def emissive_suffixes(pack: ResourcePack) -> tuple:
    """Suffixes of emissive textures (`<texture><suffix>.png` glows over the texture), as the
    packs declare them in `optifine/emissive.properties` `suffix.emissive`; `_e` (the
    OptiFine/ETF default) when none does."""
    out = []
    for source in getattr(pack, "packs", None) or [pack]:
        try:
            raw = source.open_asset("minecraft", "optifine/emissive.properties")
        except Exception:  # noqa: BLE001 — a broken source must not break materials
            raw = None
        if raw:
            value = parse_properties(raw.decode("utf-8", "replace")).get("suffix.emissive", "")
            if value.strip() and value.strip() not in out:
                out.append(value.strip())
    return tuple(out) or ("_e",)


# ---------------------------------------------------------------------------
# random textures
# ---------------------------------------------------------------------------

# Where alternatives of `textures/<path>.png` live, in ETF's lookup order. `optifine/mob/` is the
# legacy layout, which drops the leading `entity/`.
_RANDOM_ROOTS = ("etf/random/", "optifine/random/", "optifine/mob/")


@dataclass
class TextureVariants:
    """The alternatives of one texture: options[0] is the texture itself (index 1)."""
    base: str
    options: list = field(default_factory=list)     # texture ids, index i -> options[i - 1]
    rules: list = field(default_factory=list)       # list[Rule] from the .properties, if any
    root: str = ""                                  # where the alternatives were found

    def option(self, index: int) -> Optional[str]:
        return self.options[index - 1] if 1 <= index <= len(self.options) else None


def _variant_file(stem: str, k: int) -> str:
    # a texture whose name already ends with a digit numbers its alternatives as `name.2`
    return f"{stem}.{k}" if stem[-1:].isdigit() else f"{stem}{k}"


def find_texture_variants(pack: ResourcePack, tex_id: str) -> TextureVariants:
    """Random alternatives of a texture, from the first location that has any: a rule file
    and/or numbered PNGs. Without a rule file the numbered PNGs run from 2 until the first gap
    (ETF); with one, every index the rules mention is kept when its PNG exists."""
    out = TextureVariants(base=tex_id, options=[tex_id])
    ns, rel = texture_rel(tex_id)
    if not rel.startswith("textures/"):
        return out
    path = rel[len("textures/"):-len(".png")]              # entity/zombie/zombie
    candidates = [root + path for root in _RANDOM_ROOTS[:2]]
    if path.startswith("entity/"):
        candidates.append(_RANDOM_ROOTS[2] + path[len("entity/"):])
    candidates.append("textures/" + path)                  # ETF: numbered next to the texture

    for cand in candidates:
        folder, stem = posixpath.split(cand)
        try:
            present = {r for n, r in pack.list_assets(".png", (folder + "/",)) if n == ns}
            raw = pack.open_asset(ns, cand + ".properties")
        except Exception:  # noqa: BLE001 — a broken source must not break texturing
            log.exception("McMax: random texture lookup failed for %s", cand)
            continue
        rules = parse_rules(raw.decode("utf-8", "replace")) if raw else []
        indices = sorted({c for r in rules for c in r.choices if isinstance(c, int) and c > 1})
        numbered = []
        k = 2
        while f"{folder}/{_variant_file(stem, k)}.png" in present:
            numbered.append(k)
            k += 1
        wanted = sorted(set(indices) | set(numbered)) if rules else numbered
        found = {k: f"{folder}/{_variant_file(stem, k)}.png" for k in wanted
                 if f"{folder}/{_variant_file(stem, k)}.png" in present}
        if not found and not rules:
            continue
        top = max(found, default=1)
        out.options = [tex_id] + [texture_id(ns, found[k]) if k in found else None
                                  for k in range(2, top + 1)]
        out.rules = rules
        out.root = folder
        return out
    return out
