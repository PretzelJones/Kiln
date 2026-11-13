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


@pytest.mark.skipif(not (__import__("shutil").which("afconvert") or __import__("shutil").which("ffmpeg")),
                    reason="CAF/M4A need afconvert (macOS) or ffmpeg")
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


def test_caf_via_ffmpeg_when_no_afconvert(proj, monkeypatch, tmp_path):
    import shutil as sh
    import subprocess
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("no runnable ffmpeg")
    real = sh.which
    monkeypatch.setattr(exporter.shutil, "which", lambda n: None if n == "afconvert" else real(n))
    wav = proj.abs(proj.get("beep").master)
    assert exporter._wav_to("caf", wav, [], "beep")[:4] == b"caff"
    assert exporter._wav_to("m4a", wav, [], "beep")[4:8] == b"ftyp"


def test_audio_conversion_error_is_clear(proj, monkeypatch):
    monkeypatch.setattr(exporter.shutil, "which", lambda n: None)
    with pytest.raises(KilnError, match="afconvert .*or ffmpeg"):
        exporter._wav_to("caf", proj.abs(proj.get("beep").master), [], "beep")


def test_ktx_missing_degrades(proj, monkeypatch):
    monkeypatch.setattr(exporter, "find_ktx", lambda: None)
    r = exporter.export(proj, "generic", asset_ids=["blob"])
    assert any("KTX2 skipped" in n for n in r["notes"])
    assert not (proj.root / "exports/generic/kiln/sprites/blob.ktx2").exists()


# Key structure observed in a Unity-written sprite-sheet .meta
# (Unity-Technologies/2d-extras Samples~/WaterfallAnimatedTile/Sprites/Waterfall.png.meta).
UNITY_REQUIRED = [
    "fileFormatVersion: 2", "guid: ", "TextureImporter:", "  internalIDToNameTable:",
    "  externalObjects: {}", "  serializedVersion: ", "  mipmaps:", "    enableMipMap: ",
    "  textureSettings:", "    filterMode: ", "  nPOTScale: ", "  spriteMode: 2",
    "  spritePixelsToUnits: ", "  alphaIsTransparency: 1", "  textureType: 8",
    "  platformSettings:", "    buildTarget: DefaultTexturePlatform", "    textureCompression: ",
    "  spriteSheet:", "    sprites:", "    - serializedVersion: 2", "      rect:",
    "        width: ", "      spriteID: ", "      internalID: ", "    secondaryTextures: []",
    "  userData: ", "  assetBundleName: ",
]


def test_unity_meta_matches_reference_structure(proj):
    exporter.export(proj, "unity", asset_ids=["blob"])
    meta = (proj.root / "exports/unity/Assets/Kiln/Sprites/blob.png.meta").read_text()
    for key in UNITY_REQUIRED:
        assert key in meta, key
    import re
    guid = re.search(r"^guid: ([0-9a-f]{32})$", meta, re.M)
    assert guid, "guid must be 32 lowercase hex chars"
    ids = re.findall(r"^      internalID: (-?\d+)$", meta, re.M)
    table = re.findall(r"^      213: (-?\d+)$", meta, re.M)
    assert len(ids) == 3 and ids == table and all(-(1 << 63) <= int(i) < (1 << 63) for i in ids)
    assert len(set(re.findall(r"spriteID: ([0-9a-f]{32})", meta))) == 4  # 3 sprites + sheet
    # rects are bottom-origin: a 4px-tall sheet with full-height frames has y = 0
    assert re.findall(r"^        y: (\d+)$", meta, re.M) == ["0", "0", "0"]



def test_android_export(proj):
    r = exporter.export(proj, "android", asset_ids=["blob", "beep"])
    root = proj.root / "exports/android"
    with Image.open(root / "app/src/main/res/drawable-xxxhdpi/blob_1.png") as im:
        assert im.size == (16, 16)  # 4x of 4x4, nearest
    xml = (root / "app/src/main/res/drawable/blob_anim.xml").read_text()
    assert "<animation-list" in xml and 'android:duration="200"' in xml
    assert (root / "app/src/main/res/raw/beep.ogg").read_bytes()[:4] == b"OggS"
    for f in root.rglob("*"):  # Android resource names: lowercase letters, digits, underscore
        if "res/" in f.as_posix() and f.is_file():
            import re
            assert re.fullmatch(r"[a-z][a-z0-9_]*", f.stem), f.name
    assert not r["skipped"]


def test_server_instructions_carry_the_rules():
    from kiln.server import KILN_INSTRUCTIONS
    for phrase in ("library_find", "asset_pull", "shasum", "Never delete", "ios_native", "android", "Keep token use low", "model opus", "model_check"):
        assert phrase in KILN_INSTRUCTIONS


def test_pull_server_tools_are_read_only_text():
    import inspect
    src = inspect.getsource(serve.run_pull_server)
    for tool in ("asset_pull", "export_report", "export_profiles", "asset_find", "kiln_help"):
        assert f"def {tool}(" in src
    for writer in ("sprite_create", "model_create", "sfx_create", "asset_delete"):
        assert writer not in src


def test_hero_budgets_in_profiles_and_note(proj):
    hb = {n: exporter.load_profile(proj, n)["model"]["hero_budgets"]
          for n in ("godot", "unity", "generic", "android", "ios_native")}
    assert hb["godot"]["prop"] == 8000 and hb["android"]["prop"] < hb["godot"]["prop"]
    assert all(set(v) == {"prop_small", "prop", "character", "vehicle", "environment"} for v in hb.values())
    spec = proj.root / "spec.json"
    spec.write_text(json.dumps({"tier": "hero"}))

    class E:
        id, category, source_spec, dimensions = "m", "prop", "spec.json", {"tris": 5000}
    notes = []
    exporter._hero_budget_note(proj, E, exporter.load_profile(proj, "android"), notes)
    assert len(notes) == 1 and "4000" in notes[0]
    notes.clear()
    exporter._hero_budget_note(proj, E, exporter.load_profile(proj, "godot"), notes)
    assert not notes
