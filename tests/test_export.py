import hashlib
import json
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from kiln.audio import ops as sfx_ops
from kiln.export import exporter, serve
from kiln.image import ops as img_ops
from kiln.project import Project
from kiln.util import KilnError

GRID = {"palette": {"k": "#000000", "r": "#ff004d"},
        "frames": [{"duration": 100, "layers": {"a": ["....", ".kk.", ".rr.", "...."]}},
                   {"duration": 200, "layers": {"a": {"dy": 1}}},
                   {"duration": 100, "layers": {"a": {"dy": 0}}}]}


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("exp_test", 1, "pico8")
    img_ops.sprite_create(p, asset_id="blob", format="grid", source=GRID, tags=["ship"])
    img_ops.tileset_create(p, asset_id="ground", tile_size=4, tiles={
        "palette": {"g": "#008751"}, "tiles": [{"name": "a", "rows": ["gggg"] * 4},
                                               {"name": "b", "rows": ["gggg"] * 4},
                                               {"name": "c", "rows": ["gggg"] * 4}]})
    sfx_ops.sfx_create(p, asset_id="beep", preset="ui_select", seed=1, tags=["ship"])
    return p


def test_profiles_load_and_validate(proj):
    names = {x["name"] for x in exporter.list_profiles(proj)}
    assert {"godot", "unity", "ios_native", "generic"} <= names
    with pytest.raises(KilnError, match="Unknown profile"):
        exporter.load_profile(proj, "unreal")
    (proj.root / "export_profiles").mkdir()
    custom = json.loads((exporter.PKG_PROFILES / "generic.json").read_text())
    custom["name"] = "mygame"
    (proj.root / "export_profiles" / "mygame.json").write_text(json.dumps(custom))
    assert exporter.load_profile(proj, "mygame")["name"] == "mygame"
    custom["name"] = "sfx"
    (proj.root / "export_profiles" / "sfx.json").write_text(json.dumps(custom))
    with pytest.raises(KilnError):
        exporter.load_profile(proj, "sfx")


def test_godot_export(proj):
    r = exporter.export(proj, "godot", asset_ids=["blob", "beep", "ground"])
    root = proj.root / "exports/godot"
    tres = (root / "assets/kiln/sprites/blob_frames.tres").read_text()
    assert '[gd_resource type="SpriteFrames"' in tres and tres.count('type="AtlasTexture"') == 3
    assert "region = Rect2(4, 0, 4, 4)" in tres and '"duration": 2.0' in tres
    imp = (root / "assets/kiln/sprites/blob.png.import").read_text()
    assert 'importer="texture"' in imp and "compress/mode=0" in imp and "mipmaps/generate=false" in imp
    assert (root / "assets/kiln/audio/sfx/beep.wav").read_bytes()[:4] == b"RIFF"
    assert 'importer="wav"' in (root / "assets/kiln/audio/sfx/beep.wav.import").read_text()
    assert (root / "assets/kiln/tiles/ground_frames.tres").is_file()
    assert set(r["needs_review"]) == {"blob", "beep", "ground"}
    assert "needs_review" in (root / exporter.REPORT_MD).read_text()


def test_ios_export(proj):
    exporter.export(proj, "ios_native", asset_ids=["blob", "beep"])
    root = proj.root / "exports/ios_native"
    atlas = root / "Assets.xcassets/Kiln/blob.spriteatlas"
    c = json.loads((atlas / "blob_1.imageset/Contents.json").read_text())
    assert [i["scale"] for i in c["images"]] == ["1x", "2x", "3x"]
    with Image.open(atlas / "blob_1.imageset/blob_1@3x.png") as im:
        assert im.size == (12, 12)
    assert json.loads((atlas / "Contents.json").read_text())["properties"]["provides-namespace"] is False
    assert not (root / "Assets.xcassets/Contents.json").exists()  # never touch the project's root
    caf = (root / "Resources/Kiln/Audio/SFX/beep.caf").read_bytes()
    assert caf[:4] == b"caff"
    assert json.loads((root / "Resources/Kiln/Data/blob.animation.json").read_text())["durations_ms"] == [100, 200, 100]


def test_unity_and_generic(proj):
    exporter.export(proj, "unity", asset_ids=["blob"])
    meta = (proj.root / "exports/unity/Assets/Kiln/Sprites/blob.png.meta").read_text()
    assert "spriteMode: 2" in meta and meta.count("- serializedVersion: 2\n      name: blob_") == 3
    assert "filterMode: 0" in meta and "textureCompression: 0" in meta
    r = exporter.export(proj, "generic", asset_ids=["blob", "beep"])
    root = proj.root / "exports/generic"
    with Image.open(root / "kiln/sprites/blob.png") as im:
        assert im.size == (16, 4)  # 12x4 padded to power of two
    atlas = json.loads((root / "kiln/sprites/blob.atlas.json").read_text())
    assert atlas["source_size"] == [12, 4] and atlas["frames"][1]["x"] == 4
    assert any("padded" in n for n in r["notes"])


def test_reexport_removes_stale_files_and_tag(proj):
    exporter.export(proj, "godot", asset_ids=["blob"])
    m = json.loads((proj.root / "exports/godot" / exporter.MANIFEST).read_text())
    assert m["assets"]["blob"]["revision"] == 1
    img_ops.sprite_revise(proj, "blob", {"palette": GRID["palette"],
                                         "rows": ["....", ".kk.", ".rr.", "...."]})  # 1 frame now
    exporter.export(proj, "godot", tag="ship")
    root = proj.root / "exports/godot"
    assert not (root / "assets/kiln/sprites/blob_frames.tres").exists()  # no longer animated
    m = json.loads((root / exporter.MANIFEST).read_text())
    assert m["assets"]["blob"]["revision"] == 2 and "beep" in m["assets"]
    with pytest.raises(KilnError, match="exactly one"):
        exporter.export(proj, "godot")


def test_music_needs_render(proj):
    from kiln.music import ops as mus
    mus.music_compose(proj, "song", {"key": "C major", "sections": [{"bars": 1}],
                                     "instruments": [{"name": "pad"}]})
    r = exporter.export(proj, "godot", asset_ids=["song"])
    assert r["skipped"] and "music_render" in r["skipped"][0]["reason"]


def test_pull_list_since(proj):
    exporter.export(proj, "godot", asset_ids=["blob"])
    files = exporter.pull_list(proj, "godot")
    assert {f["target"] for f in files} >= {"assets/kiln/sprites/blob.png"}
    later = files[0]["exported_at"]
    exporter.export(proj, "godot", asset_ids=["beep"])
    new = exporter.pull_list(proj, "godot", since=later)
    assert {f["asset_id"] for f in new} == {"beep"}


def test_file_server_auth_and_checksums(proj, monkeypatch):
    monkeypatch.setenv("KILN_SERVE_PORT", "47999")
    monkeypatch.setenv("KILN_SERVE_HOST", "127.0.0.1")
    exporter.export(proj, "godot", asset_ids=["blob"])
    base = serve.ensure_server(proj)
    payload = serve.pull_payload(proj, "godot", None, "http://127.0.0.1:47999")
    f = next(x for x in payload["files"] if x["target"].endswith("blob.png"))
    data = urllib.request.urlopen(f["url"], timeout=5).read()
    assert hashlib.sha256(data).hexdigest() == f["sha256"]
    for bad in (f["url"].split("?")[0], f["url"].replace(serve.token(proj), "wrong"),
                "http://127.0.0.1:47999/files/godot/..%2F..%2Fassets.json?token=" + serve.token(proj)):
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad, timeout=5)
        assert exc.value.code in (401, 404)
    assert base.startswith("http://")
