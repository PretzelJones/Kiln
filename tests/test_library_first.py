"""Library-first restructure: MIT packs, inbox/packs auto-index, find log + gate, Quaternius."""
import json

import pytest

from kiln import server
from kiln.library import remote, use
from kiln.library.library import Library
from kiln.util import KilnError
from test_library import make_zip, proj  # noqa: F401  (fixture)

MIT_ONLY = "MIT License\n\nCopyright (c) 2025 Some Author\n\nPermission is hereby granted, free of charge..."


def test_mit_pack_verifies_imports_and_credits(proj):  # noqa: F811
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    make_zip(lib.root / "inbox" / "mitkit.zip", license_text=MIT_ONLY,
             extra={"README.md": b"# Kit"})
    lib.fetch("inbox:mitkit.zip")
    v = lib.verify("mitkit")
    assert v["verified"] and v["license"] == "MIT"
    lib.index()
    out = use.library_use(proj, "mitkit/sprites/coin.png", "coin", "import")
    assert out["license"] == "MIT" and out["credits"] == "CREDITS.md"
    credits = proj.abs("CREDITS.md").read_text()
    assert "Copyright (c) 2025 Some Author" in credits and "WITHOUT WARRANTY" in credits


def test_inbox_packs_auto_indexed_on_find(proj):  # noqa: F811
    lib = Library(proj)
    (lib.root / "inbox" / "packs").mkdir(parents=True)
    make_zip(lib.root / "inbox" / "packs" / "drop.zip")
    r = lib.find("coin")
    assert r["matches"] and r["matches"][0]["pack"] == "drop"
    assert not lib.inbox_pending()


def test_find_log_close_match_and_gate(proj, monkeypatch):  # noqa: F811
    lib = Library(proj)
    (lib.root / "inbox" / "packs").mkdir(parents=True)
    make_zip(lib.root / "inbox" / "packs" / "kit.zip")
    monkeypatch.setattr(server, "_project", lambda style=None, project=None: proj)
    with pytest.raises(KilnError, match="library_find"):
        server._library_gate(proj, "coin2", False, None)
    r = lib.find("coin sprite", for_asset="coin2")
    assert r["close_match"] == "kit/sprites/coin.png"
    rec = json.loads((lib.root / "find_log.json").read_text())["coin2"][-1]
    assert rec["query"] == "coin sprite" and rec["matches"][0]["id"] == "kit/sprites/coin.png"
    with pytest.raises(KilnError, match="close match"):
        server._library_gate(proj, "coin2", False, None)
    fields = server._library_gate(proj, "coin2", False, "Sean: build original")
    assert fields["library_skip"] == "Sean: build original" and fields["library_find"]["query"] == "coin sprite"
    lib.find("dragon boss", for_asset="dragon")
    assert server._library_gate(proj, "dragon", False, None)["library_find"]["close_match"] is None
    assert server._library_gate(proj, "nolog", False, "Sean said skip") == {"library_skip": "Sean said skip"}


def test_quaternius_catalog_and_fetch_offline(proj, monkeypatch):  # noqa: F811
    index_html = ('<a href="/packs/furniture.html" ><img/></a><div class="PackText">Furniture Pack '
                  '<!--TITLE --><div class="viewtag tags">Furniture</div>')
    page = ('<a href="https://creativecommons.org/publicdomain/zero/1.0/" target="_blank" >CC0</a>'
            "window.open('https://drive.google.com/drive/folders/TOPID?usp=sharing')")
    top = ('<a href="https://drive.google.com/drive/folders/OBJID"><div class="flip-entry-title">OBJ</div>'
           '<a href="https://drive.google.com/drive/folders/FBXID"><div class="flip-entry-title">FBX</div>')
    objs = ('<a href="https://drive.google.com/file/d/F1/view"><div class="flip-entry-title">Chair.obj</div>'
            '<a href="https://drive.google.com/file/d/F2/view"><div class="flip-entry-title">Chair.mtl</div>')
    calls = []

    def fake(self, url, accept="", to_file=None):
        calls.append(url)
        remote.check_url(url)
        if to_file is not None:
            to_file.write_bytes(b"v 0 0 0\n")
            return {"bytes": 8, "sha256": "x"}
        if url == "https://quaternius.com/":
            return index_html.encode()
        if url.endswith("furniture.html"):
            return page.encode()
        return (top if "TOPID" in url else objs).encode()

    monkeypatch.setattr(remote.Polite, "request", fake)
    cat = remote.quaternius_catalog(remote.Polite(proj.root / "library"))
    assert cat[0]["slug"] == "furniture" and cat[0]["tags"] == ["Furniture"]
    lib = Library(proj)
    f = lib.fetch("https://quaternius.com/packs/furniture.html")
    assert f["pack"] == "quaternius_furniture" and f["files"] == 2 and f["format"] == "FBX"
    v = lib.verify("quaternius_furniture")
    assert v["verified"] and v["license"] == "CC0-1.0"
    assert lib.fetch("https://quaternius.com/packs/furniture.html")["cached"]


def test_blocked_sources():
    for url in ("https://kenney.nl/assets/holiday-kit", "https://poly.pizza/m/abc",
                "https://api.poly.pizza/v1.1/search/tree"):
        with pytest.raises(KilnError, match="inbox/packs"):
            remote.check_url(url)


def test_drive_quota_page_is_rejected(tmp_path, monkeypatch):
    def fake(self, url, accept="", to_file=None):
        to_file.write_bytes(b"<!DOCTYPE html><html><title>Google Drive - Quota exceeded</title>")
        return {"bytes": 70, "sha256": "x"}

    monkeypatch.setattr(remote.Polite, "request", fake)
    dest = tmp_path / "a.fbx"
    with pytest.raises(KilnError, match="quota"):
        remote.drive_download(remote.Polite(tmp_path), "ID", dest)
    assert not dest.exists()


def test_model_formats_collapse_to_glb(proj):  # noqa: F811
    lib = Library(proj)
    (lib.root / "inbox" / "packs").mkdir(parents=True)
    make_zip(lib.root / "inbox" / "packs" / "kit.zip",
             extra={"models/obj/crate.obj": b"v 0 0 0\n", "models/fbx/crate.fbx": b"fbx"})
    lib.index()
    models = [f for f in lib.load_index()["files"] if f["type"] == "model"]
    assert len(models) == 1 and models[0]["file"].endswith("crate.glb")
    assert len(models[0]["alt_formats"]) == 2
    assert all(proj.abs(a).is_file() for a in models[0]["alt_formats"])


def test_rebuild_resets_limit_counts(tmp_path):
    from kiln import limits
    from kiln.project import Project
    p = Project(tmp_path / "p")
    p.init("t", 1, "pico8")
    def gen(i):
        p.commit_generation(asset_id="a", type="sfx", spec={"i": i}, master=b"x", master_ext=".wav",
                            preview=b"x", preview_ext=".png", overwrite=i > 0)
    for i in range(5):
        gen(i)
    p.log_tokens("a", 30000)
    assert limits.status(p, "a")["revisions"] == 4
    gen(5)
    p.mark_revision("a", 6, rebuild=True)
    p.log_tokens("a", 500)
    gen(6)
    s = limits.status(p, "a")
    assert s["revisions"] == 1 and s["tokens"] == 500 and s["counted_from_rebuild"] == 6
