import json
import shutil
import socket
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from kiln import media
from kiln.project import Project
from kiln.util import KilnError
from kiln.web import library_server as ls

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg not installed")

CLIP = {"fps": 24, "frames": 49, "loop": True,
        "curves": {"lift": [[1, 0.0], [13, 0.3], [25, 0.0], [37, 0.3], [49, 0.0]],
                   "yaw_turns": [[1, 0.0], [49, 1.0]]},
        "units": {"lift": "fraction of model size", "yaw_turns": "turns"},
        "realized_by": {"rig_basic_animation": "bounce_spin"}}


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("test_game", 1, "pico8")
    for aid, typ, ext in (("snowman", "model", ".blend"), ("chime", "sfx", ".wav"),
                          ("hero", "sprite", ".png")):
        p.commit_generation(asset_id=aid, type=typ, spec={}, master=b"x", master_ext=ext,
                            preview=b"\x89PNG", preview_ext=".png")
    return p


@pytest.fixture
def mp4(tmp_path: Path) -> Path:
    out = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1:r=10",
                    "-f", "lavfi", "-i", "sine=d=1", "-shortest", "-pix_fmt", "yuv420p", str(out)],
                   check=True, timeout=60)
    return out


def test_animation_clip_is_its_own_asset(proj):
    r = media.animation_register(proj, "bounce_spin", CLIP, tags=["bounce"])
    e = proj.get("bounce_spin")
    assert e.type == "animation" and r["duration_s"] == round(49 / 24, 3)
    assert proj.abs(e.master).suffix == ".json"
    assert json.loads(proj.abs(e.master).read_text())["curves"]["lift"][1] == [13, 0.3]
    assert proj.abs(e.preview).read_bytes()[:4] == b"\x89PNG"  # curve chart
    assert e.dimensions["channels"] == ["lift", "yaw_turns"]


@pytest.mark.parametrize("bad", [{}, {**CLIP, "fps": 0}, {**CLIP, "frames": 1}, {**CLIP, "curves": {}},
                                 {**CLIP, "curves": {"lift": [[1, 0]]}}])
def test_animation_clip_validation(proj, bad):
    with pytest.raises(KilnError):
        media.animation_register(proj, "bad_clip", bad)


@needs_ffmpeg
def test_video_links_both_ways(proj, mp4):
    media.animation_register(proj, "bounce_spin", CLIP)
    r = media.video_register(proj, "snowman_demo", str(mp4), links={
        "models": ["snowman"], "animations": ["bounce_spin"], "sounds": ["chime"]})
    assert r["width"] == 64 and r["has_audio"] is True
    v = proj.get("snowman_demo")
    assert v.type == "video" and proj.abs(v.master).suffix == ".mp4"
    assert proj.abs(v.preview).read_bytes()[:4] == b"\x89PNG"  # poster frame
    assert v.links == {"models": ["snowman"], "animations": ["bounce_spin"], "sounds": ["chime"]}
    for aid in ("snowman", "bounce_spin", "chime"):
        assert [x.id for x in proj.videos_using(aid)] == ["snowman_demo"]
    assert proj.videos_using("hero") == []
    # links survive a revert to an earlier revision
    media.video_register(proj, "snowman_demo", str(mp4), links={"models": ["snowman"]}, overwrite=True)
    assert proj.get("snowman_demo").links == {"models": ["snowman"]}
    assert proj.revert("snowman_demo", 1).links["sounds"] == ["chime"]


@needs_ffmpeg
def test_video_link_validation(proj, mp4):
    with pytest.raises(KilnError, match="no asset named"):
        media.video_register(proj, "v", str(mp4), links={"models": ["ghost"]})
    with pytest.raises(KilnError, match="is a sfx"):
        media.video_register(proj, "v", str(mp4), links={"models": ["chime"]})
    with pytest.raises(KilnError, match="Unknown link role"):
        media.video_register(proj, "v", str(mp4), links={"props": ["snowman"]})
    assert "v" not in proj.load_manifest()["assets"]


def test_video_refuses_non_video_files(proj, tmp_path):
    secret = tmp_path / "secret.mp4"
    secret.write_text("SECRET-TOKEN-VALUE")  # right extension, wrong content
    with pytest.raises(KilnError, match="isn't an mp4 or webm"):
        media.video_register(proj, "v", str(secret))
    txt = tmp_path / "serve_token"
    txt.write_text("SECRET")
    with pytest.raises(KilnError, match="must be an .mp4 or .webm"):
        media.video_register(proj, "v", str(txt))
    assert not (proj.root / "videos").exists() or not list((proj.root / "videos").iterdir())


@needs_ffmpeg
def test_library_page_shows_links(proj, mp4):
    media.animation_register(proj, "bounce_spin", CLIP)
    media.video_register(proj, "snowman_demo", str(mp4), links={
        "models": ["snowman"], "animations": ["bounce_spin"], "sounds": ["chime"]})
    lib = ls.Library(proj.root.parent)
    key = proj.root.name
    cards = {c["id"]: c for c in lib.listing()["assets"]}
    assert cards["snowman_demo"]["section"] == "videos" and cards["bounce_spin"]["section"] == "clips"
    assert cards["snowman_demo"]["video"].endswith("/videos/snowman_demo.mp4")
    d = lib.detail(key, "snowman_demo")
    assert {(u["role"], u["id"]) for u in d["uses"]} == {
        ("models", "snowman"), ("animations", "bounce_spin"), ("sounds", "chime")}
    for aid in ("snowman", "bounce_spin", "chime"):
        assert [v["id"] for v in lib.detail(key, aid)["seen_in"]] == ["snowman_demo"]
    assert lib.detail(key, "hero")["seen_in"] == []
    assert lib.detail(key, "bounce_spin")["clip"]["fps"] == 24
    # served over HTTP with range support (browsers need it for seeking)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = ls.make_server(proj.root.parent, "127.0.0.1", port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{cards['snowman_demo']['video']}",
                                     headers={"Range": "bytes=0-7"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 206 and r.headers["Content-Type"] == "video/mp4"
    finally:
        srv.shutdown()
        srv.server_close()
