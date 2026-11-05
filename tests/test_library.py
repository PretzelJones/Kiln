import io
import json
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from kiln.library import remote, use
from kiln.library.library import Library, classify
from kiln.project import Project
from kiln.util import KilnError

KENNEY_LICENSE = """MIT License

Copyright (c) 2026 Kenney

Permission is hereby granted, free of charge...

Assets included in this package (2D sprites, 3D models and sound effects) are [CC0 licensed](https://creativecommons.org/publicdomain/zero/1.0/)
Small Godot logo made by Kay Lousberg (http://kaylousberg.com/)
"""


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("lib_test", 1, "pico8")
    return p


def _png(w, h, color=(255, 0, 77, 255)) -> bytes:
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    im.paste(color, (1, 1, w - 1, h - 1))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _ogg(secs=0.3, freq=880) -> bytes:
    t = np.arange(int(44100 * secs)) / 44100
    x = 0.5 * np.sin(2 * np.pi * freq * t) * np.exp(-t * 8)
    buf = io.BytesIO()
    sf.write(buf, x, 44100, format="OGG", subtype="VORBIS")
    return buf.getvalue()


def make_zip(path: Path, license_text: str = KENNEY_LICENSE, top="Starter-Kit-Test-abc123",
             extra: dict | None = None) -> Path:
    files = {
        "LICENSE": license_text.encode(),
        "README.md": b"# Starter Kit\n- 2D Sprites _(CC0 licensed)_\n",
        "project.godot": b"[application]",
        "scripts/player.gd": b"extends Node",
        "sprites/coin.png": _png(16, 16, (255, 236, 39, 255)),
        "sprites/tiles/grass.png": _png(16, 16, (0, 135, 81, 255)),
        "sprites/tiles/dirt.png": _png(16, 16, (171, 82, 54, 255)),
        "sprites/ui/button.png": _png(48, 16),
        "sounds/coin.ogg": _ogg(),
        "sounds/jump.ogg": _ogg(0.2, 440),
        "splash-screen.png": _png(64, 32),
        "icon.png": _png(32, 32),
        "screenshots/shot.png": _png(64, 64),
        "fonts/Lilita.ttf": b"\0font",
        "models/crate.glb": b"glTF\x02\0\0\0fake",
        **(extra or {}),
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(f"{top}/{name}" if top else name, data)
    return path


def ready_pack(proj, name="kit.zip", **kw) -> Library:
    lib = Library(proj)
    make_zip(lib.root / "inbox" / name, **kw) if (lib.root / "inbox").mkdir(exist_ok=True) is None else None
    return lib


# ---- classification / url policy ----------------------------------------------------------------

@pytest.mark.parametrize("path,t", [
    ("sprites/coin.png", "sprite"), ("sprites/tiles/grass.png", "tile"),
    ("ui/button_blue.png", "ui"), ("backgrounds/sky.png", "background"),
    ("sounds/coin.ogg", "sfx"), ("audio/music/theme_loop.ogg", "music"),
    ("models/crate.glb", "model"), ("screenshots/a.png", "meta"), ("splash-screen.png", "meta"),
    ("icon.png", "meta"), ("scripts/x.gd", "code"), ("fonts/a.ttf", "font"), ("vector/a.svg", "vector"),
])
def test_classify(path, t):
    assert classify(path) == t


def test_kenney_site_is_blocked():
    for url in ("https://kenney.nl/assets/pixel-platformer", "https://www.kenney.nl/media/x.zip"):
        with pytest.raises(KilnError, match="robots.txt"):
            remote.check_url(url)
    with pytest.raises(KilnError, match="robots.txt"):
        remote.parse_repo("https://kenney.nl/assets/pixel-platformer")
    with pytest.raises(KilnError, match="not an allowed source"):
        remote.parse_repo("https://github.com/someone/assets")
    with pytest.raises(KilnError, match="not an allowed library source"):
        remote.check_url("https://example.com/x.zip")
    assert remote.parse_repo("https://github.com/KenneyNL/Starter-Kit-Racing") == (
        "KenneyNL", "Starter-Kit-Racing")


def test_polite_spacing_and_user_agent(tmp_path, monkeypatch):
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        calls.append((time.time(), req.get_header("User-agent")))
        return Resp(b"{}")

    monkeypatch.setattr(remote.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(remote, "MIN_INTERVAL_S", 0.3)
    pol = remote.Polite(tmp_path)
    pol.json("https://api.github.com/a")
    pol.json("https://api.github.com/b")
    assert calls[1][0] - calls[0][0] >= 0.29
    assert calls[0][1].startswith("Kiln-asset-library/")


# ---- fetch / verify -------------------------------------------------------------------------------

def test_inbox_fetch_strips_top_dir_and_caches(proj):
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    make_zip(lib.root / "inbox" / "starter-kit-test.zip")
    r = lib.fetch("inbox:starter-kit-test.zip")
    d = proj.abs(r["path"])
    assert r["pack"] == "starter_kit_test" and not r["cached"]
    assert d == proj.root / "library/kenney/starter_kit_test"  # LICENSE mentions Kenney
    assert (d / "sprites/coin.png").is_file() and not (d / "Starter-Kit-Test-abc123").exists()
    assert lib.fetch("inbox:starter-kit-test.zip")["cached"]


def test_zip_slip_rejected(proj):
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    z = lib.root / "inbox" / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../../escape.txt", b"x")
        zf.writestr("LICENSE", b"CC0")
    with pytest.raises(KilnError, match="Unsafe path"):
        lib.fetch("inbox:evil.zip")
    assert not (proj.root.parent / "escape.txt").exists()


def test_verify_accepts_cc0_and_excludes_meta(proj):
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    make_zip(lib.root / "inbox" / "kit.zip")
    lib.fetch("inbox:kit.zip")
    v = lib.verify("kit")
    assert v["verified"] and v["license"] == "CC0-1.0"
    assert "CC0 licensed" in v["evidence"]["quote"] and v["evidence"]["file"] == "LICENSE"
    assert any("Kay Lousberg" in e["line"] for e in v["exceptions"])
    excluded = {e["file"] for e in lib.meta(lib.pack_dir("kit"))["verification"]["excluded"]}
    assert {"splash-screen.png", "icon.png", "screenshots/shot.png", "fonts/Lilita.ttf"} <= excluded


@pytest.mark.parametrize("text,readme,why", [
    ("Licensed under CC BY 4.0. Credit the author.", b"# Pack", "no CC0"),
    ("Assets: CC0. Music: CC BY-SA 3.0", b"# Pack", "non-CC0"),
    ("All rights reserved.", b"# Pack", "no CC0"),
    ("Free for any use, just enjoy!", b"# Pack", "no CC0"),
    ("All rights reserved.", b"Sprites are CC0 licensed", "non-CC0"),  # README can't override
])
def test_verify_refuses_non_cc0(proj, text, readme, why):
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    make_zip(lib.root / "inbox" / "bad.zip", license_text=text, extra={"README.md": readme})
    lib.fetch("inbox:bad.zip")
    v = lib.verify("bad")
    assert not v["verified"] and why in v["reason"]
    assert lib.index()["files"] == 0  # unverified packs never get indexed


def test_github_fetch_uses_api_and_never_twice(proj, monkeypatch):
    lib = Library(proj)
    zbytes = make_zip(proj.root / "gh.zip").read_bytes()
    calls = []

    def fake_json(url):
        calls.append(url)
        if url.endswith("/repos/KenneyNL/Starter-Kit-Test"):
            return {"default_branch": "main", "html_url": "https://github.com/KenneyNL/Starter-Kit-Test",
                    "full_name": "KenneyNL/Starter-Kit-Test"}
        if "/commits/main" in url:
            return {"sha": "a" * 40}
        raise AssertionError(url)

    def fake_dl(polite, url):
        calls.append(url)
        assert url.startswith("https://api.github.com/") and "/zipball/" + "a" * 40 in url
        t = proj.root / "dl.zip"
        t.write_bytes(zbytes)
        return t, {"bytes": len(zbytes), "sha256": "f" * 64}

    monkeypatch.setattr(lib.polite, "json", fake_json)
    monkeypatch.setattr(remote, "download_to_temp", fake_dl)
    r = lib.fetch("https://github.com/KenneyNL/Starter-Kit-Test")
    assert r["pack"] == "starter_kit_test" and not r["cached"]
    n = len(calls)
    assert lib.fetch("https://github.com/KenneyNL/Starter-Kit-Test")["cached"]
    assert len(calls) == n  # cached: no network at all
    m = lib.meta(lib.pack_dir("starter_kit_test"))
    assert m["commit"] == "a" * 40 and m["author"].startswith("Kenney")


# ---- index / find / use / credits ---------------------------------------------------------------

@pytest.fixture
def indexed(proj):
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    make_zip(lib.root / "inbox" / "kit.zip")
    lib.fetch("inbox:kit.zip")
    lib.verify("kit")
    return lib, lib.index()


def test_index_records_files_and_sheets(proj, indexed):
    lib, res = indexed
    idx = lib.load_index()
    by_id = {f["id"]: f for f in idx["files"]}
    assert set(by_id) == {"kit/sprites/coin.png", "kit/sprites/tiles/grass.png",
                          "kit/sprites/tiles/dirt.png", "kit/sprites/ui/button.png",
                          "kit/sounds/coin.ogg", "kit/sounds/jump.ogg", "kit/models/crate.glb"}
    coin = by_id["kit/sprites/coin.png"]
    assert coin["width"] == 16 and coin["palette"] == ["#ffec27"] and coin["fits_style_palette"]
    assert by_id["kit/sounds/coin.ogg"]["duration_s"] == pytest.approx(0.3, abs=0.01)
    assert all(f["license"] == "CC0-1.0" for f in idx["files"])
    assert idx["packs"]["kit"]["tile_size"] == 16
    for paths in res["sheets"].values():
        assert all(proj.abs(x).read_bytes()[:4] == b"\x89PNG" for x in paths)


def test_find_ranks_and_filters(proj, indexed):
    lib, _ = indexed
    r = lib.find("coin pickup sound")
    assert r["matches"][0]["id"] == "kit/sounds/coin.ogg" and r["_png"][:4] == b"\x89PNG"
    r = lib.find("16x16 grass tile")
    assert r["matches"][0]["id"] == "kit/sprites/tiles/grass.png"
    assert all(m["type"] == "tile" for m in r["matches"])
    assert lib.find("dragon boss music")["matches"] == []


def test_use_import_sfx_and_tiles(proj, indexed):
    lib, _ = indexed
    r = use.library_use(proj, "kit/sounds/coin.ogg", "coin_pickup", "import")
    e = proj.get("coin_pickup")
    assert e.type == "sfx" and e.license == "CC0-1.0" and e.master.endswith(".wav")
    assert "kit" in e.tags and e.needs_review
    spec = json.loads(proj.abs(e.source_spec).read_text())
    assert spec["kind"] == "library_import" and spec["file"] == "sounds/coin.ogg"
    assert r["metrics"]["lufs"] == pytest.approx(-16, abs=0.5)
    assert proj.abs(e.parts[0]).read_bytes()[:4] == b"OggS"  # untouched original kept
    t = use.library_use(proj, "kit/sprites/tiles/grass.png", "grass", "import")
    assert proj.get("grass").type == "tile" and t["dimensions"]["tile_size"] == 16
    from kiln.image import ops as img_ops
    assert img_ops.palette_check(proj, "grass")["off_palette"] == []
    m = use.library_use(proj, "kit/models/crate.glb", "crate", "import")
    assert proj.get("crate").master.endswith(".glb")


def test_use_reference_adds_nothing(proj, indexed):
    lib, _ = indexed
    r = use.library_use(proj, "kit/sprites/coin.png", "my_coin", "reference")
    assert r["mode"] == "reference" and r["_png"][:4] == b"\x89PNG"
    assert "my_coin" not in proj.load_manifest()["assets"]
    assert lib.load_index()["references"][-1]["file"] == "kit/sprites/coin.png"
    with pytest.raises(KilnError, match="mode"):
        use.library_use(proj, "kit/sprites/coin.png", "x", "steal")
    with pytest.raises(KilnError, match="not in the library index"):
        use.library_use(proj, "kit/splash-screen.png", "x", "import")


def test_credits_export(proj, indexed):
    use.library_use(proj, "kit/sounds/coin.ogg", "coin_pickup", "import")
    use.library_use(proj, "kit/sprites/coin.png", "my_coin", "reference")
    r = use.credits_export(proj)
    text = proj.abs("CREDITS.md").read_text()
    assert r["packs"] == ["kit"]
    assert "### kit" in text and "`coin_pickup` (sounds/coin.ogg)" in text and "CC0-1.0" in text
    assert "Style references" in text


def test_logo_named_in_license_is_excluded(proj):
    lib = Library(proj)
    (lib.root / "inbox").mkdir(exist_ok=True)
    make_zip(lib.root / "inbox" / "kit.zip", extra={"sprites/tiles/tile-godot.png": _png(16, 16)})
    lib.fetch("inbox:kit.zip")
    lib.verify("kit")
    lib.index()
    assert "kit/sprites/tiles/tile-godot.png" not in {f["id"] for f in lib.load_index()["files"]}
