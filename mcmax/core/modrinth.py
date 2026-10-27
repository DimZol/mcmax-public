# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 DimZol
"""
Modrinth API (v2) client: search and download resource packs and mods.

Pure Python (stdlib urllib), no bpy, so it is tested standalone. The network layer
(`_get_json`, `download_file`) is kept apart from parsing the replies (`parse_search`,
`parse_versions`, `pick_version`, `primary_file`), which offline fixture tests cover
without touching the network.

Modrinth asks for a meaningful User-Agent and a gentle rate. The network must not freeze
the UI: the operators call this on a separate thread (modal job); here are only the
requests themselves, with a timeout.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

API_ROOT = "https://api.modrinth.com/v2"
# Modrinth asks for a contact User-Agent of the form "author/project (contact)".
USER_AGENT = "DimZol/mcmax (Blender addon; https://github.com/DimZol/mcmax-public)"
DEFAULT_TIMEOUT = 20


@dataclass
class ModrinthProject:
    """A search result: a project (resource pack or mod)."""
    project_id: str
    slug: str
    title: str
    description: str = ""
    downloads: int = 0
    icon_url: Optional[str] = None
    versions: list[str] = field(default_factory=list)  # version ids (not numbers)
    latest_mc: Optional[str] = None
    # fields the result list is sorted by (see SORT_MODES)
    follows: int = 0
    date_created: str = ""
    date_modified: str = ""


@dataclass
class ModrinthFile:
    url: str
    filename: str
    primary: bool = False
    size: int = 0
    hashes: dict = field(default_factory=dict)   # {"sha512": hex, "sha1": hex}


@dataclass
class ModrinthVersion:
    id: str
    name: str
    version_number: str
    game_versions: list[str] = field(default_factory=list)
    loaders: list[str] = field(default_factory=list)
    date_published: str = ""
    files: list[ModrinthFile] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Network layer (not covered by unit tests)
# ---------------------------------------------------------------------------


def _get_json(path: str, params: Optional[dict] = None, timeout: int = DEFAULT_TIMEOUT):
    """GET {API_ROOT}{path}?params -> parsed JSON. Raises on a network/HTTP error."""
    url = API_ROOT + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — https API
        return json.loads(resp.read().decode("utf-8"))


class Cancelled(Exception):
    """The user stopped the download (Esc); nothing was kept."""


_CHUNK = 1 << 16


def download_file(url: str, dest_path: str, timeout: int = DEFAULT_TIMEOUT,
                  cancel: Optional[threading.Event] = None,
                  hashes: Optional[dict] = None) -> str:
    """Download url into dest_path (creating folders). Returns dest_path.

    The file is streamed into a temporary file of its own (two downloads of the same file
    never write into one) and renamed into place only when it is whole. `cancel` (an Event)
    stops it between chunks with Cancelled; `hashes` ({"sha512"|"sha1": hex}, as Modrinth
    lists them) are checked before the rename: a damaged download raises ValueError. Either
    way nothing is left behind."""
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    algo = next((a for a in ("sha512", "sha1") if (hashes or {}).get(a)), None)
    digest = hashlib.new(algo) if algo else None
    tmp = f"{dest_path}.{os.getpid()}.{threading.get_ident()}.part"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, \
                open(tmp, "wb") as out:  # noqa: S310
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("download cancelled")
                chunk = resp.read(_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                if digest is not None:
                    digest.update(chunk)
        if digest is not None and digest.hexdigest().lower() != str(hashes[algo]).lower():
            raise ValueError(f"the downloaded file is damaged ({algo} does not match)")
        os.replace(tmp, dest_path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return dest_path


_UNSAFE_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')


def safe_filename(name: str, default: str) -> str:
    """A file name from a server made safe to join to a folder: its last path component only
    (no `..`, no absolute path, no folders), without characters Windows refuses. `default`
    (cleaned the same way) when nothing usable is left."""
    for candidate in (name, default):
        leaf = (candidate or "").replace("\\", "/").rsplit("/", 1)[-1]
        leaf = _UNSAFE_NAME.sub("_", leaf).strip().rstrip(".")
        if leaf and leaf not in (".", ".."):
            return leaf
    return "download.zip"


# ---------------------------------------------------------------------------
# Parsing the replies (pure functions, tested offline)
# ---------------------------------------------------------------------------


def parse_search(payload: dict) -> list[ModrinthProject]:
    """Parse a /search reply into a list of projects."""
    out = []
    for hit in payload.get("hits", []):
        out.append(ModrinthProject(
            project_id=hit.get("project_id", ""),
            slug=hit.get("slug", ""),
            title=hit.get("title", ""),
            description=hit.get("description", ""),
            downloads=int(hit.get("downloads", 0) or 0),
            icon_url=hit.get("icon_url") or None,
            versions=list(hit.get("versions", []) or []),
            latest_mc=(hit.get("latest_version") or None),
            follows=int(hit.get("follows", 0) or 0),
            date_created=hit.get("date_created", "") or "",
            date_modified=hit.get("date_modified", "") or "",
        ))
    return out


def parse_versions(payload: list) -> list[ModrinthVersion]:
    """Parse a /project/{id}/version reply (a list of versions)."""
    out = []
    for v in payload or []:
        files = [ModrinthFile(
            url=f.get("url", ""),
            filename=f.get("filename", ""),
            primary=bool(f.get("primary", False)),
            size=int(f.get("size", 0) or 0),
            hashes=dict(f.get("hashes") or {}),
        ) for f in v.get("files", [])]
        out.append(ModrinthVersion(
            id=v.get("id", ""),
            name=v.get("name", ""),
            version_number=v.get("version_number", ""),
            game_versions=list(v.get("game_versions", []) or []),
            loaders=list(v.get("loaders", []) or []),
            date_published=v.get("date_published", ""),
            files=files,
        ))
    return out


def primary_file(version: ModrinthVersion) -> Optional[ModrinthFile]:
    """The version's primary file (primary=True), else its first one."""
    if not version.files:
        return None
    for f in version.files:
        if f.primary:
            return f
    return version.files[0]


def pick_version(versions: list[ModrinthVersion],
                 mc_version: Optional[str] = None) -> Optional[ModrinthVersion]:
    """Pick a version: one matching mc_version (when given), else the newest by
    date_published. Among matching ones the newest as well."""
    if not versions:
        return None
    pool = versions
    if mc_version:
        matched = [v for v in versions if mc_version in v.game_versions]
        if matched:
            pool = matched
    return max(pool, key=lambda v: v.date_published)


# ---------------------------------------------------------------------------
# Result order
# ---------------------------------------------------------------------------

# The orders the add-on offers, as (id, Modrinth /search index). Modrinth is asked for the
# order, so it decides which projects the result page holds; the page is then sorted again
# locally, which is also what covers an order Modrinth cannot do itself (it has no name index).
SORT_MODES = (
    ("downloads", "downloads"),
    ("relevance", "relevance"),
    ("follows", "follows"),
    ("updated", "updated"),
    ("newest", "newest"),
    ("name", "relevance"),
)
_SORT_INDEX = dict(SORT_MODES)
DEFAULT_SORT = "downloads"

# id -> (key of one project, descending?). 'relevance' is missing on purpose: it is the
# site's own order, which nothing local can reproduce.
_SORT_KEYS = {
    "downloads": (lambda p: p.downloads, True),
    "follows": (lambda p: getattr(p, "follows", 0), True),
    "updated": (lambda p: getattr(p, "date_modified", ""), True),
    "newest": (lambda p: getattr(p, "date_created", ""), True),
    "name": (lambda p: (p.title or p.slug).lower(), False),
}


def sort_projects(projects: list, sort: str) -> list:
    """Order search results the way `sort` asks.

    Stable, so within equal keys — and for 'relevance', which has no local key — the order
    the site replied in is kept."""
    spec = _SORT_KEYS.get(sort)
    if spec is None:
        return list(projects)
    key, reverse = spec
    return sorted(projects, key=key, reverse=reverse)


def _facets(project_type: str, mc_version: Optional[str]) -> str:
    """Build Modrinth's facets parameter (a JSON array of arrays)."""
    facets = [[f"project_type:{project_type}"]]
    if mc_version:
        facets.append([f"versions:{mc_version}"])
    return json.dumps(facets)


# Type in a modrinth.com/<type>/<slug> URL -> our project_type. Only resource packs and mods
# hold assets the add-on reads; the other kinds are named so the import can refuse them.
_URL_TYPE = {
    "resourcepack": "resourcepack", "texture-pack": "resourcepack",
    "mod": "mod", "plugin": "mod",
    "datapack": "datapack", "shader": "shader", "modpack": "modpack",
}
SUPPORTED_TYPES = ("resourcepack", "mod")
_TYPE_NAMES = {"datapack": "data packs", "shader": "shader packs", "modpack": "modpacks"}


def unsupported_message(project_type: str) -> str:
    """Why a project of this type cannot be added as a source."""
    kind = _TYPE_NAMES.get(project_type, f"'{project_type}' projects")
    return (f"Modrinth {kind} hold no models or textures the add-on reads: pick a resource "
            "pack or a mod")


def parse_modrinth_ref(text: str) -> tuple[str, Optional[str]]:
    """Modrinth URL or slug -> (slug, project_type | None).

    Understands `https://modrinth.com/resourcepack/faithful` (the type from the path),
    `modrinth.com/mod/create/versions`, and a bare slug/id (`faithful-32x`, `AABBCC`) - then
    the type is unknown (None) and asked for separately. Empty input -> ("", None).
    The type is "resourcepack", "mod", or a kind the add-on cannot use ("datapack", "shader",
    "modpack"; see SUPPORTED_TYPES)."""
    s = (text or "").strip()
    if not s:
        return "", None
    if "modrinth.com/" in s:
        tail = s.split("modrinth.com/", 1)[1]
        tail = tail.split("?", 1)[0].split("#", 1)[0].strip("/")
        parts = [p for p in tail.split("/") if p]
        if len(parts) >= 2 and parts[0] in _URL_TYPE:
            return parts[1], _URL_TYPE[parts[0]]
        return (parts[-1] if parts else ""), None
    # a bare slug/id (maybe with a trailing path or parameters)
    return s.split("/")[-1].split("?", 1)[0].strip(), None


def _project_path(project: str) -> str:
    """A project slug/id as one URL path segment (anything else in it is quoted)."""
    return urllib.parse.quote(project.strip().lower().replace(" ", "-"), safe="")


def get_project(project: str) -> dict:
    """Metadata of a Modrinth project (/project/{slug|id})."""
    return _get_json(f"/project/{_project_path(project)}")


def project_kind(info: dict) -> str:
    """The project type of a /project reply as parse_modrinth_ref names them: "mod",
    "resourcepack", or a kind the add-on cannot use. Modrinth files data packs under the
    "mod" type with only the "datapack" loader."""
    ptype = info.get("project_type") or ""
    if ptype in ("mod", "plugin"):
        loaders = set(info.get("loaders") or ())
        return "datapack" if loaders and loaders <= {"datapack"} else "mod"
    return ptype


def project_type_of(project: str) -> str:
    """Ask the site for a project's type (project_kind of its /project reply)."""
    return project_kind(get_project(project))


# ---------------------------------------------------------------------------
# High-level operations (network + parsing)
# ---------------------------------------------------------------------------


def search_packs(query: str, mc_version: Optional[str] = None, limit: int = 20,
                 project_type: str = "resourcepack",
                 sort: str = DEFAULT_SORT) -> list[ModrinthProject]:
    """Search Modrinth for resource packs (or mods with project_type='mod')."""
    params = {
        "query": query or "",
        "facets": _facets(project_type, mc_version),
        "limit": max(1, min(int(limit), 100)),
        "index": _SORT_INDEX.get(sort, "relevance"),
    }
    return sort_projects(parse_search(_get_json("/search", params)), sort)


def get_versions(project: str, mc_version: Optional[str] = None,
                 loaders: Optional[list[str]] = None) -> list[ModrinthVersion]:
    """Versions of a project by slug/id. Modrinth filters are query parameters."""
    params = {}
    if mc_version:
        params["game_versions"] = json.dumps([mc_version])
    if loaders:
        params["loaders"] = json.dumps(list(loaders))
    return parse_versions(_get_json(f"/project/{_project_path(project)}/version",
                                    params or None))


def download_pack(project: str, dest_dir: str, mc_version: Optional[str] = None,
                  cancel: Optional[threading.Event] = None) -> str:
    """Download the primary file of the best version of a project into dest_dir. Returns
    the file's path. The file name the site gives is reduced to a plain name (safe_filename)
    and the file is checked against the hash the site lists.

    Raises LookupError when the project has no suitable version or file, Cancelled when
    `cancel` is set during the download.
    """
    versions = get_versions(project, mc_version=mc_version)
    version = pick_version(versions, mc_version=mc_version)
    if version is None:
        if mc_version:
            raise LookupError(f"Project '{project}' has no version for Minecraft {mc_version} "
                              "(turn off Match MC version to take its newest)")
        raise LookupError(f"Project '{project}' has no versions on Modrinth")
    f = primary_file(version)
    if f is None or not f.url:
        raise LookupError(f"Version '{version.version_number}' has no downloadable file")
    dest = os.path.join(dest_dir, safe_filename(f.filename, f"{project}.zip"))
    return download_file(f.url, dest, cancel=cancel, hashes=f.hashes)
