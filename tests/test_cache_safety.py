"""Tests for the cache folder's safety (core.cache_safety, no Blender needed): a picked folder
is never the cache itself, wrong paths are refused, and clearing deletes only inside a marked
cache folder without following links out of it."""

import os
import subprocess
import sys
import tempfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import cache_safety as cs  # noqa: E402


def _touch(path: str, size: int = 10) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x" * size)


def test_bad_folders_refused():
    """Empty, relative (`//` of an unsaved file), drive roots, the home, system folders, a file
    and a folder that does not exist are no cache folder; an existing folder of its own is."""
    home = os.path.expanduser("~")
    root = os.path.abspath(os.sep)
    for bad in ("", "  ", "//", "//cache", "cache", root, home, os.path.dirname(home)):
        assert cs.folder_problem(bad), bad
    if os.name == "nt":
        for bad in ("C:\\", "C:/", os.environ.get("SystemRoot", "C:\\Windows"),
                    os.environ.get("ProgramFiles", "C:\\Program Files")):
            assert cs.folder_problem(bad), bad
    with tempfile.TemporaryDirectory() as tmp:
        f = os.path.join(tmp, "file.txt")
        _touch(f)
        assert cs.folder_problem(f)
        mine = os.path.join(tmp, "my cache")
        # a folder that is not there (a typo, a drive not connected) is never created
        assert cs.folder_problem(mine) == cs.MISSING
        assert cs.folder_problem(os.path.join(tmp, "a", "b")) == cs.MISSING
        os.makedirs(mine)
        assert cs.folder_problem(mine) is None
        # below the home is fine; only "missing" may be said of it, never "system folder"
        assert cs.folder_problem(os.path.join(home, "Documents", "mc")) in (None, cs.MISSING)
    print("[ok] test_bad_folders_refused")


def test_cache_lives_in_its_own_marked_subfolder():
    """The picked folder only holds the add-on's `mcmax_cache` subfolder, marked when the
    add-on creates it; a foreign folder of that name with files in it is not marked."""
    with tempfile.TemporaryDirectory() as tmp:
        picked = os.path.join(tmp, "picked")
        _touch(os.path.join(picked, "precious.txt"))
        root = cs.root_for(picked)
        assert root == os.path.join(picked, cs.SUBDIR)
        assert cs.root_for(root) == root                    # picking the subfolder itself
        cs.ensure(root)
        assert cs.is_marked(root)
        foreign = os.path.join(tmp, "other", cs.SUBDIR)
        _touch(os.path.join(foreign, "keep.txt"))
        cs.ensure(foreign)
        assert not cs.is_marked(foreign)
        assert cs.clear_problem(foreign)
        try:
            cs.clear(foreign)
            raise AssertionError("an unmarked folder must not be cleared")
        except ValueError:
            pass
        assert os.path.isfile(os.path.join(foreign, "keep.txt"))
        cs.ensure(foreign, adopt=True)                     # the add-on's own default cache
        assert cs.is_marked(foreign)
    print("[ok] test_cache_lives_in_its_own_marked_subfolder")


def test_clear_stays_inside_and_keeps():
    """Clear deletes the cache's contents but the mark and the kept names, leaves the picked
    folder's other files alone and never follows a link or junction out of the cache."""
    with tempfile.TemporaryDirectory() as tmp:
        picked = os.path.join(tmp, "picked")
        outside = os.path.join(tmp, "outside")
        _touch(os.path.join(picked, "precious.txt"))
        _touch(os.path.join(outside, "victim.txt"))
        root = cs.ensure(cs.root_for(picked))
        _touch(os.path.join(root, "26.1_abc", "assets", "a.png"), 100)
        _touch(os.path.join(root, "jar_models", "x.json"), 50)
        _touch(os.path.join(root, "packs", "p.zip"), 7)
        link = os.path.join(root, "link_out")
        linked = False
        try:
            os.symlink(outside, link, target_is_directory=True)
            linked = True
        except (OSError, NotImplementedError):
            if os.name == "nt":                            # a junction needs no privileges
                linked = subprocess.call(["cmd", "/c", "mklink", "/J", link, outside],
                                         stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL) == 0
        freed, errors = cs.clear(root, keep={"packs"})
        assert not errors, errors
        assert freed == 150, freed
        assert sorted(os.listdir(root)) == sorted([cs.MARKER, "packs"]), os.listdir(root)
        assert os.path.isfile(os.path.join(outside, "victim.txt"))
        assert os.path.isfile(os.path.join(picked, "precious.txt"))
        if linked:
            print("    (a link out of the cache was removed without touching its target)")
        freed, _errors = cs.clear(root)
        assert os.listdir(root) == [cs.MARKER]
    print("[ok] test_clear_stays_inside_and_keeps")


def test_refuses_roots_even_when_marked():
    """A drive root or the home is never cleared, whatever is in it."""
    for path in (os.path.abspath(os.sep), os.path.expanduser("~")):
        assert cs.clear_problem(path)
        try:
            cs.clear(path)
            raise AssertionError(f"{path} must not be cleared")
        except ValueError:
            pass
    print("[ok] test_refuses_roots_even_when_marked")


def main():
    test_bad_folders_refused()
    test_cache_lives_in_its_own_marked_subfolder()
    test_clear_stays_inside_and_keeps()
    test_refuses_roots_even_when_marked()
    print("\nCache safety tests passed.")


if __name__ == "__main__":
    main()
