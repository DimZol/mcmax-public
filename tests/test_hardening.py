"""Tests for what keeps untrusted sources and the UI's shared state in line (no Blender needed):
names from archives, packs and servers never lead a write out of the cache, downloads are
checked and can be stopped, the interpreter refuses huge arrays, archives are closed again,
and memos die with the source they describe. Run: python tests/test_hardening.py (or pytest)."""

import hashlib
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time
import zipfile

_PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcmax")
sys.path.insert(0, _PKG)

from core import asset_lists, cit, jvm_interp, legacy, modrinth, vanilla  # noqa: E402
from core.mc_model import (  # noqa: E402
    DirResourcePack, ZipResourcePack, inside, pack_memo,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def _zip(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def _listing(root):
    return sorted(os.path.relpath(os.path.join(d, f), root)
                  for d, _dirs, files in os.walk(root) for f in files)


def test_inside():
    root = os.path.join(tempfile.gettempdir(), "mcmax_root")
    assert inside(root, root)
    assert inside(root, os.path.join(root, "a", "b.png"))
    assert inside(root, os.path.join(root, "a", "..", "b.png"))
    assert not inside(root, os.path.join(root, "..", "b.png"))
    assert not inside(root, root + "2")                      # a prefix is not a parent
    if os.name == "nt":
        assert not inside(root, os.path.join(root, "a\\..\\..\\b.png"))
    print("[ok] test_inside")


def test_zip_entry_never_extracted_out_of_the_cache():
    """A pack with an entry named `../x.png` and a model naming it by `..` gets nothing
    written outside its cache folder; its own textures still extract."""
    tmp = tempfile.mkdtemp()
    try:
        pack_path = _zip(os.path.join(tmp, "evil.zip"), {
            "assets/minecraft/textures/block/ok.png": _PNG,
            "../escape.png": _PNG,
            "assets/../../escape2.png": _PNG,
        })
        cache = os.path.join(tmp, "cache")
        os.makedirs(cache)
        pack = ZipResourcePack(pack_path, cache_dir=cache)
        ok = pack.texture_path("block/ok")
        assert ok and os.path.isfile(ok) and inside(cache, ok)
        assert pack.texture_path("minecraft:../../../../escape") is None
        assert pack.texture_path("minecraft:../../../../../escape2") is None
        assert all(not f.endswith(("escape.png", "escape2.png")) for f in _listing(tmp)), \
            _listing(tmp)
        pack.close()
        pack.texture_path("block/ok")                       # a closed source opens again
        pack.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_zip_entry_never_extracted_out_of_the_cache")


def test_folder_pack_reads_only_its_own_files():
    tmp = tempfile.mkdtemp()
    try:
        root = os.path.join(tmp, "pack")
        os.makedirs(os.path.join(root, "assets", "minecraft", "models", "block"))
        with open(os.path.join(root, "assets", "minecraft", "models", "block", "a.json"),
                  "w", encoding="utf-8") as fh:
            fh.write('{"textures": {}}')
        with open(os.path.join(tmp, "secret.json"), "w", encoding="utf-8") as fh:
            fh.write('{"secret": 1}')
        pack = DirResourcePack(root)
        assert pack.load_model("block/a") == {"textures": {}}
        assert pack.load_model("minecraft:../../../../secret") is None
        assert pack.open_asset("minecraft", "../../../secret.json") is None
        assert pack.texture_path("minecraft:../../../../secret") is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_folder_pack_reads_only_its_own_files")


def test_cit_extract_stays_in_the_cache():
    tmp = tempfile.mkdtemp()
    try:
        cache = os.path.join(tmp, "cache")
        good = cit._extract(cache, "minecraft", "optifine/cit/a/b.png", _PNG)
        assert good and inside(os.path.join(cache, "cit"), good) and os.path.isfile(good)
        assert cit._extract(cache, "minecraft", "../../../evil.png", _PNG) is None
        assert cit._extract(cache, "..", "../evil.png", _PNG) is None
        assert not os.path.exists(os.path.join(tmp, "evil.png"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_cit_extract_stays_in_the_cache")


def test_modrinth_file_names_and_hashes():
    sf = modrinth.safe_filename
    assert sf("pack.zip", "x.zip") == "pack.zip"
    assert sf("../../evil.jar", "x.zip") == "evil.jar"
    assert sf("C:\\Windows\\evil.jar", "x.zip") == "evil.jar"
    assert sf("/etc/evil", "x.zip") == "evil"
    assert sf("a<b>:c?.zip", "x.zip") == "a_b__c_.zip"
    assert sf("..", "slug.zip") == "slug.zip"
    assert sf("", "") == "download.zip"
    versions = modrinth.parse_versions([{
        "id": "v", "date_published": "2025", "files": [{
            "url": "u", "filename": "p.zip", "primary": True,
            "hashes": {"sha512": "ab", "sha1": "cd"}}]}])
    assert versions[0].files[0].hashes == {"sha512": "ab", "sha1": "cd"}
    print("[ok] test_modrinth_file_names_and_hashes")


def test_download_checks_the_hash_and_can_be_stopped():
    """download_file streams into a temporary file of its own and keeps the file only when
    it is whole and matches the listed hash; a set cancel Event stops it, keeping nothing."""
    tmp = tempfile.mkdtemp()
    try:
        data = os.urandom(300_000)
        src = os.path.join(tmp, "src.bin")
        with open(src, "wb") as fh:
            fh.write(data)
        url = pathlib.Path(src).as_uri()
        dest = os.path.join(tmp, "out", "pack.zip")
        good = {"sha512": hashlib.sha512(data).hexdigest()}
        assert modrinth.download_file(url, dest, hashes=good) == dest
        with open(dest, "rb") as fh:
            assert fh.read() == data
        os.remove(dest)
        try:
            modrinth.download_file(url, dest, hashes={"sha1": "0" * 40})
            raise AssertionError("a damaged download must not be kept")
        except ValueError:
            pass
        cancel = threading.Event()
        cancel.set()
        try:
            modrinth.download_file(url, dest, cancel=cancel)
            raise AssertionError("a cancelled download must stop")
        except modrinth.Cancelled:
            pass
        assert os.listdir(os.path.join(tmp, "out")) == [], os.listdir(os.path.join(tmp, "out"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_download_checks_the_hash_and_can_be_stopped")


def test_interpreter_refuses_huge_arrays():
    assert jvm_interp._array_size(16) == 16
    for bad in (-1, jvm_interp.MAX_ARRAY + 1, None, 1.5):
        try:
            jvm_interp._array_size(bad)
            raise AssertionError(f"array size {bad!r} accepted")
        except jvm_interp.JavaError:
            pass
    it = jvm_interp.Interpreter(lambda _name: None)
    try:
        it._multi_array("[[I", [jvm_interp.MAX_ARRAY, 4])
        raise AssertionError("a huge multi-array accepted")
    except jvm_interp.JavaError:
        pass
    assert len(it._multi_array("[[I", [2, 3])) == 2
    print("[ok] test_interpreter_refuses_huge_arrays")


def test_launcher_folders_that_cannot_be_read():
    """A versions folder holding a file, or one that is missing, is skipped, not an error."""
    tmp = tempfile.mkdtemp()
    try:
        versions = os.path.join(tmp, "versions")
        os.makedirs(os.path.join(versions, "1.20.1"))
        _zip(os.path.join(versions, "1.20.1", "1.20.1.jar"), {"version.json": "{}"})
        with open(os.path.join(versions, "launcher_profiles.json"), "w") as fh:
            fh.write("{}")
        found = vanilla.find_minecraft_jars([versions, os.path.join(tmp, "missing")])
        assert found.get("1.20.1", "").endswith("1.20.1.jar"), found
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_launcher_folders_that_cannot_be_read")


def test_pack_format_is_memoized_per_file_state():
    tmp = tempfile.mkdtemp()
    try:
        jar = _zip(os.path.join(tmp, "client.jar"),
                   {"version.json": '{"pack_version": {"resource_major": 63}}'})
        assert vanilla.resource_pack_format(jar) == 63
        time.sleep(0.05)
        _zip(jar, {"version.json": '{"pack_version": 34}'})
        os.utime(jar, ns=(time.time_ns(), time.time_ns() + 10**9))
        assert vanilla.resource_pack_format(jar) == 34       # a replaced jar is read again
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_pack_format_is_memoized_per_file_state")


def test_shared_stack_reused_then_closed():
    """The UI's stack stays open while the sources are the same, is replaced (and the old one
    closed) when a file changes, and release_shared closes it."""
    tmp = tempfile.mkdtemp()
    try:
        pack_zip = _zip(os.path.join(tmp, "pack.zip"),
                        {"assets/minecraft/blockstates/x.json": "{}"})
        src = asset_lists.SourceSet(packs=(pack_zip,), cache_dir=tmp, mod_mobs=False)
        a = asset_lists.shared_stack(src)
        assert a is asset_lists.shared_stack(src)
        zpack = next(p for p in a.packs if isinstance(p, ZipResourcePack))
        assert a.load_blockstate("x") == {} and zpack._zip is not None
        st = os.stat(pack_zip)
        os.utime(pack_zip, ns=(st.st_atime_ns, st.st_mtime_ns + 5 * 10**9))
        b = asset_lists.shared_stack(src)
        assert b is not a and zpack._zip is None             # the old one was closed
        asset_lists.release_shared()
        assert all(getattr(p, "_zip", None) is None for p in b.packs)
        os.remove(pack_zip)                                  # nothing holds it open
    finally:
        asset_lists.release_shared()
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_shared_stack_reused_then_closed")


def test_collect_closes_what_it_opened():
    tmp = tempfile.mkdtemp()
    try:
        pack_zip = _zip(os.path.join(tmp, "pack.zip"), {
            "assets/minecraft/blockstates/x.json": '{"variants": {"": {"model": "block/x"}}}'})
        lists = asset_lists.collect(asset_lists.SourceSet(packs=(pack_zip,), cache_dir=tmp,
                                                          mod_mobs=False))
        assert ("x", "x") in lists.blocks, lists.blocks
        os.remove(pack_zip)                                  # fails on Windows if left open
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_collect_closes_what_it_opened")


def test_legacy_jars_close():
    tmp = tempfile.mkdtemp()
    try:
        jar = _zip(os.path.join(tmp, "old.jar"), {"assets/minecraft/models/block/a.json": "{}"})
        pack = legacy._open_jar(jar, tmp)
        assert pack is not None and pack.load_model("block/a") == {}
        legacy.close_all()
        os.remove(jar)
    finally:
        legacy.close_all()
        shutil.rmtree(tmp, ignore_errors=True)
    print("[ok] test_legacy_jars_close")


def test_pack_memo_lives_on_the_source():
    class Source:
        pass
    a, b = Source(), Source()
    pack_memo(a, "x")["k"] = 1
    assert pack_memo(a, "x") == {"k": 1}
    assert pack_memo(b, "x") == {} and pack_memo(a, "y") == {}
    assert pack_memo(object(), "x") == {}                    # no __dict__: just no memo
    print("[ok] test_pack_memo_lives_on_the_source")


if __name__ == "__main__":
    for _name, _fn in list(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
    print("\nAll hardening tests passed.")
