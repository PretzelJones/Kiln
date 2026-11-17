import json
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from kiln.project import Project
from kiln.web import library_server as ls


def _commit(p: Project, aid: str, typ: str, master: bytes, ext: str, **kw):
    return p.commit_generation(asset_id=aid, type=typ, spec=kw.pop("spec", {}), master=master,
                               master_ext=ext, preview=b"\x89PNG-preview", preview_ext=".png", **kw)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A library root holding two projects (fixtures only, nothing generated)."""
    a = Project(tmp_path / "lib" / "game_a"); a.init("game_a", 1, "pico8")
    b = Project(tmp_path / "lib" / "game_b"); b.init("game_b", 1, "pico8")
    _commit(a, "hero", "sprite", b"PNG", ".png", tags=["player"],
            dimensions={"width": 8, "height": 8, "frames": 1})
    _commit(a, "hero_run", "sprite", b"PNG", ".png", tags=["player", "run"],
            dimensions={"width": 8, "height": 8, "frames": 4, "durations_ms": [100] * 4})
    _commit(a, "ground", "tile", b"PNG", ".png", dimensions={"tile_size": 16, "count": 6})
    _commit(a, "sky", "background", b"PNG", ".png", parts={"00_far.png": b"PNG"})
    _commit(a, "coin", "sfx", b"RIFF" + b"\0" * 2000, ".wav", tags=["pickup"],
            dimensions={"duration_s": 0.3})
    (a.root / "exports/sfx").mkdir(parents=True, exist_ok=True)
    (a.root / "exports/sfx/coin.ogg").write_bytes(b"OggS")
    _commit(a, "cave", "music", b"MThd", ".mid", dimensions={"duration_s": 30.0, "soundfont": "x"})
    (a.root / "exports/music").mkdir(parents=True, exist_ok=True)
    (a.root / "exports/music/cave.wav").write_bytes(b"RIFF" + b"\0" * 100)
    _commit(a, "chest", "model", b"BLENDER", ".blend", parts={"chest.glb": b"glTF"},
            dimensions={"tris": 588})
    _commit(a, "kenney_coin", "sfx", b"RIFF", ".wav", license="CC0-1.0",
            source_url="https://github.com/KenneyNL/x/blob/abc/sounds/coin.ogg",
            spec={"kind": "library_import", "pack": "starter_kit", "author": "Kenney",
                  "file": "sounds/coin.ogg", "commit": "abc"})
    _commit(a, "coin_v01", "sfx", b"RIFF", ".wav", spec={"variation_of": "coin"})
    _commit(b, "boss", "sprite", b"PNG", ".png", tags=["enemy"],
            dimensions={"width": 32, "height": 32, "frames": 1})
    # secrets and internals that must never be served
    for proj in (a, b):
        (proj.root / ".kiln").mkdir(exist_ok=True)
        (proj.root / ".kiln/serve_token").write_text("SECRET-SERVE")
        (proj.root / ".kiln/mcp_token").write_text("SECRET-MCP")
    (a.root / "workers.json").write_text('{"workers": []}')
    (a.root / "exports/godot").mkdir(parents=True, exist_ok=True)
    (a.root / "exports/godot/kiln_export_manifest.json").write_text("{}")
    (a.root / "exports/serve_token").write_text("SECRET-EXPORT")
    return tmp_path / "lib"


@pytest.fixture
def server(root):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = ls.make_server(root, "127.0.0.1", port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def test_discovery_multi_and_single(root):
    assert set(ls.Library(root).projects()) == {"game_a", "game_b"}
    assert list(ls.Library(root / "game_a").projects()) == ["game_a"]
    assert ls.Library(root.parent / "nowhere").projects() == {}


def test_listing_sections_counts_and_cards(server):
    s, body, _ = get(server + "/api/assets")
    data = json.loads(body)
    assert s == 200 and set(data["projects"]) == {"game_a", "game_b"}
    counts = {x["key"]: x["count"] for x in data["sections"]}
    assert counts == {"sprites": 2, "animations": 1, "ui": 0, "tilesets": 1, "backgrounds": 1,
                      "textures": 0, "sfx": 3, "music": 1, "samples": 0, "models": 1,
                      "clips": 0, "videos": 0}
    by = {(a["project"], a["id"]): a for a in data["assets"]}
    assert by[("game_a", "hero_run")]["section"] == "animations"
    assert by[("game_a", "hero_run")]["image"].startswith("/f/game_a/art/sprites/")
    assert by[("game_a", "coin")]["audio_ogg"].endswith("coin.ogg")
    assert by[("game_a", "cave")]["audio"].endswith("exports/music/cave.wav")
    assert by[("game_a", "chest")]["glb"].endswith("chest.glb")
    assert {"player", "run", "enemy", "pickup"} <= set(data["tags"])


def test_detail_files_variations_and_credits(server):
    d = json.loads(get(server + "/api/asset/game_a/coin")[1])
    assert [v["id"] for v in d["variations"]] == ["coin_v01"]
    roles = {f["role"] for f in d["files"]}
    assert {"master", "preview", "source spec", "export"} <= roles
    assert d["pull"]["say"] == "pull kiln asset coin into the app"
    k = json.loads(get(server + "/api/asset/game_a/kenney_coin")[1])
    assert k["credits"]["license"] == "CC0-1.0" and k["credits"]["author"] == "Kenney"
    assert k["credits"]["pack"] == "starter_kit"
    assert get(server + "/api/asset/game_a/ghost")[0] == 404
    assert get(server + "/api/asset/nope/coin")[0] == 404


def test_files_served_and_secrets_never(server):
    data = json.loads(get(server + "/api/assets")[1])
    img = next(a for a in data["assets"] if a["id"] == "hero")["image"]
    s, body, h = get(server + img)
    assert s == 200 and body == b"PNG" and h["Content-Type"] == "image/png"
    assert get(server + "/f/game_a/models/chest.parts/chest.glb")[2]["Content-Type"] == "model/gltf-binary"
    blocked = ["/f/game_a/.kiln/serve_token", "/f/game_a/.kiln/mcp_token", "/f/game_a/%2Ekiln/mcp_token",
               "/f/game_a/workers.json", "/f/game_a/assets.json", "/f/game_a/../game_b/assets.json",
               "/f/game_a/art/../.kiln/mcp_token", "/f/game_a/art/..%2F.kiln%2Fmcp_token",
               "/f/game_a/exports/serve_token", "/f/game_a/exports/godot/kiln_export_manifest.json",
               "/f/..%2F/etc/passwd", "/f/game_a/%2e%2e/%2e%2e/etc/passwd", "/f/game_a/library/x",
               "/f/missing/art/x.png"]
    for url in blocked:
        s, body, _ = get(server + url)
        assert s in (400, 404) and b"SECRET" not in body, url
    # nothing in any API response may mention a token's value or path
    blob = get(server + "/api/assets")[1] + get(server + "/api/asset/game_a/coin")[1]
    assert b"SECRET" not in blob and b"mcp_token" not in blob and b"serve_token" not in blob


def test_range_and_etag(server):
    url = server + "/f/game_a/audio/sfx/coin.wav"
    s, body, h = get(url, {"Range": "bytes=0-3"})
    assert s == 206 and body == b"RIFF" and h["Content-Range"].startswith("bytes 0-3/") and h["Accept-Ranges"] == "bytes"
    s, body, _ = get(url, {"Range": "bytes=-4"})
    assert s == 206 and len(body) == 4
    assert get(url, {"Range": "bytes=999999-"})[0] == 416
    etag = get(url)[2]["ETag"]
    assert get(url, {"If-None-Match": etag})[0] == 304


def test_page_health_and_local_script(server):
    s, body, h = get(server + "/")
    html = body.decode()
    assert s == 200 and "text/html" in h["Content-Type"] and "Kiln Library" in html
    assert "http://" not in html.replace("http://<", "") and "https://cdn" not in html and "//unpkg" not in html
    assert "image-rendering:pixelated" in html and "prefers-color-scheme:dark" in html
    s, js, _ = get(server + "/static/model-viewer.min.js")
    assert s == 200 and len(js) > 100_000
    assert json.loads(get(server + "/health")[1])["ok"] is True
    assert get(server + "/static/index.html")[0] == 404 and get(server + "/static/../library_server.py")[0] == 404


def test_read_only(server):
    req = urllib.request.Request(server + "/api/assets", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code in (501, 405, 404)


def test_model_thumb_crops_textured_view(root, server):
    from PIL import Image
    a = Project(root / "game_a")
    sheet = Image.new("RGB", (1590, 440 + 180), (10, 10, 10))
    sheet.paste((255, 0, 0), (256, 74 + 2 * 180, 256 + 160, 74 + 2 * 180 + 160))  # front-right, textured
    sheet.save(a.root / "previews/chest.png")
    s, body, h = get(server + "/thumb/game_a/chest")
    assert s == 200 and h["Content-Type"] == "image/png"
    import io
    im = Image.open(io.BytesIO(body)).convert("RGB")
    assert im.size == (320, 320) and im.getpixel((160, 160)) == (255, 0, 0)
    assert get(server + "/thumb/game_a/hero")[0] == 404          # not a model
    assert get(server + "/thumb/game_a/ghost")[0] == 404
    Image.new("RGB", (100, 100)).save(a.root / "previews/chest.png")  # unexpected layout
    ls_lib = ls.Library(root)
    assert ls_lib.model_thumb("game_a", "chest") is None


def test_project_filter_and_extra_root(root, server, tmp_path):
    s, body, _ = get(server + "/api/assets?project=game_b")
    data = json.loads(body)
    assert s == 200 and data["project"] == "game_b" and {a["id"] for a in data["assets"]} == {"boss"}
    assert set(data["projects"]) == {"game_a", "game_b"}  # selector still lists all
    s, body, _ = get(server + "/api/assets?project=nope")
    assert s == 404 and "game_a" in json.loads(body)["projects"]
    s, body, _ = get(server + "/api/assets")  # default = all, as before
    assert json.loads(body)["project"] == "" and len(json.loads(body)["assets"]) > 1
    c = Project(tmp_path / "more" / "game_c"); c.init("game_c", 1, "pico8")
    lib = ls.Library(root / "game_a", extra=tmp_path / "more")
    assert list(lib.projects()) == ["game_a", "game_c"]
    assert [a["project"] for a in lib.listing("game_c")["assets"]] == []


def _post(url, body, token=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    if token:
        h["X-Kiln-CSRF"] = token
    req = urllib.request.Request(url, json.dumps(body).encode(), h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_approve_reject_flow(server, root):
    import re

    from kiln.project import Project, is_approved, last_reject_note
    page = get(server + "/")[1].decode()
    token = re.search(r'name="kiln-csrf" content="([^"]+)"', page).group(1)
    assert token != "__KILN_CSRF__"
    u = server + "/api/asset/game_a/hero/"
    assert json.loads(get(server + "/api/asset/game_a/hero")[1])["status"] == "needs_review"
    # no / wrong token, foreign origin: refused, nothing changes
    assert _post(u + "reject", {"note": "x"})[0] == 403
    assert _post(u + "reject", {"note": "x"}, "wrong")[0] == 403
    assert _post(u + "reject", {"note": "x"}, token, {"Origin": "http://evil.example"})[0] == 403
    p = Project(root / "game_a")
    assert not p.get("hero").reviews
    s, r = _post(u + "reject", {"note": "legs too short"}, token)
    assert s == 200 and r["status"] == "rejected" and r["last_reject_note"] == "legs too short"
    d = json.loads(get(server + "/api/asset/game_a/hero")[1])
    assert d["status"] == "rejected" and d["reviews"][-1]["note"] == "legs too short"
    assert d["reviews"][-1]["at"] and not is_approved(p, "hero")
    s, r = _post(u + "approve", {"note": "ok"}, token)
    assert r["status"] == "approved" and is_approved(p, "hero") and last_reject_note(p.get("hero")) == ""
    assert not is_approved(p, "nope")
    assert _post(server + "/api/asset/game_a/nope/approve", {}, token)[0] == 404
    assert _post(u + "approve", {"note": 5}, token)[0] == 400


def test_delete_asset(server, root):
    import re

    from kiln.project import Project
    page = get(server + "/")[1].decode()
    token = re.search(r'name="kiln-csrf" content="([^"]+)"', page).group(1)
    u = server + "/api/asset/game_a/hero/delete"
    p = Project(root / "game_a")
    assert _post(u, {"confirm": True})[0] == 403
    assert _post(u, {"confirm": True}, token, {"Origin": "http://evil.example"})[0] == 403
    assert _post(u, {}, token)[0] == 400 and p.get("hero")
    assert _post(server + "/api/asset/game_a/nope/delete", {"confirm": True}, token)[0] == 404
    s, r = _post(u, {"confirm": True}, token)
    assert s == 200 and r["deleted"] == "hero"
    assert "hero" not in p.load_manifest()["assets"]
    assert get(server + "/api/asset/game_a/hero")[0] == 404


def test_styles_tab(server, root):
    from PIL import Image

    from kiln import style_lib
    sd = root / "game_a" / "styles"
    style_lib.ensure_seed(sd)
    img = root / "x.png"
    Image.new("RGBA", (40, 80), (200, 50, 50, 255)).save(img)
    r = style_lib.set_example(sd, "pixel_db16", [img, img])
    assert r["size"][1] > 80 and (sd / "pixel_db16" / "example.png").is_file()
    s, body, _ = get(server + "/api/styles")
    st = json.loads(body)["styles"]
    assert s == 200 and st[0]["name"] == "pixel_db16" and st[0]["example"] and st[0]["guide"]
    assert st[0]["say"] == "use the pixel_db16 style"
    s, png, h = get(server + st[0]["example"])
    assert s == 200 and png[:4] == b"\x89PNG"
    assert get(server + "/style/nope/example.png")[0] == 404
    assert get(server + "/style/..%2F..%2Fx/example.png")[0] == 404
