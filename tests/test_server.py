"""MCP-level tests via the SDK's in-memory client."""

import json
from pathlib import Path

import anyio
import pytest
from mcp import Client

from kiln.project import Project, asset_tokens_total
from kiln.server import mcp


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "proj"
    monkeypatch.setenv("KILN_ROOT", str(r))
    return r


def call(name, args=None):
    if name in ("sprite_create", "model_create") and "library_skip" not in (args or {}):
        args = {**(args or {}), "library_skip": "test"}  # library-first gate tested separately

    async def go():
        async with Client(mcp) as c:
            return await c.call_tool(name, args or {})

    return anyio.run(go)


def payload(result):
    return json.loads(result.content[0].text)


def test_tools_registered():
    async def go():
        async with Client(mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}

    assert anyio.run(go) == {
        "part_save", "part_list", "part_use", "project_init", "asset_list", "asset_info", "asset_revert", "project_status",
        "animation_register", "video_register", "video_render", "sprite_from_image", "kiln_help", "config_get", "config_set",
        "sprite_create", "sprite_revise", "sprite_preview", "palette_check", "compare",
        "tileset_create", "spritesheet_export", "background_create",
        "sfx_create", "sfx_revise", "sfx_variations", "sfx_analyze", "sfx_audition_page",
        "review_apply", "asset_delete", "sample_import", "sample_process", "music_compose",
        "music_render", "music_stems", "library_search", "library_fetch", "library_verify",
        "library_index", "library_find", "library_use", "credits_export", "model_create",
        "model_revise", "model_preview", "model_check", "texture_bake", "lod_generate",
        "rig_basic", "render_times", "export", "asset_pull", "export_profiles",
        "style_list", "style_create", "style_set_example", "gemini_image", "gemini_tts", "project_list", "project_set_style", "reference_compare",
        "tokens_log", "image_register", "art_import", "rig_2d", "image_prompts",
    }


def test_init_list_info_revert_flow(root):
    r = call("project_init", {"name": "demo", "pixel_scale": 3, "default_palette": "gameboy"})
    assert not r.is_error
    assert payload(r)["style"]["pixel"]["pixel_scale"] == 3

    p = Project(root)
    for i in (1, 2):
        p.commit_generation(asset_id="coin", type="sprite", spec={"i": i}, master=b"m%d" % i,
                            master_ext=".png", preview=b"p", preview_ext=".png", overwrite=True)

    listed = payload(call("asset_list", {"filter": "type:sprite"}))
    assert listed["count"] == 1 and listed["assets"][0]["revision"] == 2

    info = payload(call("asset_info", {"asset_id": "coin"}))
    assert info["files_present"] == {"master": True, "source_spec": True, "preview": True}

    rev = payload(call("asset_revert", {"asset_id": "coin", "revision": "r001"}))
    assert rev["revision"] == 1

    st = payload(call("project_status"))
    assert st["asset_count"] == 1 and st["total_revisions"] == 2


def test_errors_surface_as_tool_errors(root):
    r = call("asset_list")
    assert r.is_error and "project_init" in r.content[0].text
    call("project_init", {"name": "demo"})
    r = call("project_init", {"name": "demo"})
    assert r.is_error and "already exists" in r.content[0].text
    r = call("asset_info", {"asset_id": "nope"})
    assert r.is_error and "No asset" in r.content[0].text


def test_review_apply(root):
    call("project_init", {"name": "demo"})
    p = Project(root)
    for aid in ("a", "b", "c", "e"):
        p.commit_generation(asset_id=aid, type="sfx", spec={}, master=b"w", master_ext=".wav",
                            preview=b"p", preview_ext=".png")
    notes = {"a": {"revision": 1, "verdict": "approve", "text": "good"},
             "b": {"revision": 1, "verdict": "redo", "text": "too dull"},
             "c": {"revision": 2, "verdict": "approve"},
             "d": {"verdict": "approve"},
             "e": {"text": "just a comment"}, "f": {}}
    res = payload(call("review_apply", {"notes": json.dumps(notes)}))["results"]
    assert res["a"]["status"] == "approved" and res["b"]["status"] == "needs_work"
    assert res["c"]["status"] == "skipped" and "r002" in res["c"]["reason"]
    assert res["d"]["status"] == "skipped" and res["f"]["status"] == "skipped"
    assert res["e"]["status"] == "comment" and res["e"]["needs_review"] is True
    assert p.get("a").needs_review is False and p.get("b").needs_review is True
    assert p.get("b").reviews[-1] == {**p.get("b").reviews[-1], "verdict": "redo", "note": "too dull"}

    again = payload(call("review_apply", {"notes": notes}))["results"]  # idempotent
    assert again["a"]["status"] == "approved" and len(p.get("a").reviews) == 1



def test_http_transport_auth_and_health(tmp_path):
    import os
    import socket
    import subprocess
    import sys
    import time
    import urllib.error
    import urllib.request

    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    root = tmp_path / "proj"
    Project(root).init("http_test", 1, "pico8")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    exe = str(Path(sys.executable).with_name("kiln-mcp"))
    proc = subprocess.Popen([exe, "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
                            env={**os.environ, "KILN_ROOT": str(root)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                health = json.loads(urllib.request.urlopen(base + "/health", timeout=1).read())
                break
            except OSError:
                time.sleep(0.2)
        assert health["kiln"] == "mcp" and health["project"] == "http_test"
        tok = (root / ".kiln" / "mcp_token").read_text().strip()
        assert len(tok) >= 24 and oct((root / ".kiln" / "mcp_token").stat().st_mode)[-3:] == "600"
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            req = urllib.request.Request(base + "/mcp", data=b"{}", headers=headers, method="POST")
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req, timeout=5)
            assert exc.value.code == 401

        async def go():
            async with create_mcp_http_client(headers={"Authorization": f"Bearer {tok}"}) as http:
                async with streamable_http_client(base + "/mcp", http_client=http) as st:
                    async with ClientSession(st[0], st[1]) as sess:
                        await sess.initialize()
                        tools = {t.name for t in (await sess.list_tools()).tools}
                        status = await sess.call_tool("project_status", {})
                        return tools, status
        tools, status = anyio.run(go)
        assert {"model_create", "export", "asset_pull"} <= tools
        assert json.loads(status.content[0].text)["project"] == "http_test"
        assert tok not in proc.stderr.read1().decode() if proc.stderr else True
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_kiln_help_topics_are_short_and_known():
    from kiln import help as h
    for t in ("overview", "requests", "tiers", "tools", "limits"):
        assert 20 < len(h.get(t).split()) < 200, t
    assert "Unknown topic" in h.get("nope") and h.get("") == h.get("overview")


# ---- shared styles ----------------------------------------------------------------------

GRID = {"palette": {"k": "#140c1c", "w": "#deeed6"}, "rows": ["kw", "wk"]}
OTHER = {"pixel": {"palette": {"name": "custom", "colors": ["#000000", "#ffffff"]}, "pixel_scale": 2,
                   "outline": {"enabled": False}, "light_direction": "top"}}


def test_style_list_seed_create_and_overwrite(root, monkeypatch):
    monkeypatch.setenv("KILN_STYLES_ROOT", str(root.parent / "styles"))
    rows = payload(call("style_list"))["styles"]
    assert [r["name"] for r in rows] == ["pixel_db16"] and rows[0]["description"]
    assert rows[0]["kinds"] == ["pixel", "3d", "audio"]
    r = call("style_create", {"name": "mono", "guide": "Two colors.", "settings": OTHER,
                              "review": ["Only black and white."]})
    assert not r.is_error and payload(r)["kind"] == "pixel"
    one = payload(call("style_list", {"name": "mono"}))["styles"][0]
    assert one["guide"].startswith("Two colors") and one["review"] == ["Only black and white."]
    again = call("style_create", {"name": "mono", "guide": "x", "settings": OTHER, "review": ["r"]})
    assert again.is_error and "overwrite" in again.content[0].text
    ok = call("style_create", {"name": "mono", "guide": "x", "settings": OTHER, "review": ["r"],
                               "overwrite": True})
    assert payload(ok)["overwritten"] is True
    bad = call("style_create", {"name": "bad", "guide": "w " * 300, "settings": OTHER, "review": ["r"]})
    assert bad.is_error and "words" in bad.content[0].text
    bad = call("style_create", {"name": "bad", "guide": "x", "settings": {"pixel": {}}, "review": ["r"]})
    assert bad.is_error
    bad = call("style_create", {"name": "bad", "guide": "x", "settings": OTHER, "review": []})
    assert bad.is_error


def test_style_resolution_request_over_default_over_own(root, monkeypatch):
    monkeypatch.setenv("KILN_STYLES_ROOT", str(root.parent / "styles"))
    call("style_create", {"name": "mono", "guide": "Two colors.", "settings": OTHER, "review": ["r"]})
    # project with its own style.json and no named style: behaves as before, records its own name
    call("project_init", {"name": "legacy", "default_palette": "gameboy"})
    r = call("sprite_create", {"asset_id": "a", "format": "grid", "source": GRID})
    assert not r.is_error
    assert Project(root).get("a").style == "legacy"
    assert Project(root).get("a").revisions[-1]["style"] == "legacy"
    # request override
    bw = {"palette": {"k": "#000000", "w": "#ffffff"}, "rows": ["kw", "wk"]}
    assert not call("sprite_create", {"asset_id": "b", "format": "grid", "source": bw,
                                      "style": "mono"}).is_error
    assert Project(root).get("b").style == "mono"
    assert Project(root).get("a").style == "legacy"  # untouched
    r = call("sprite_create", {"asset_id": "b", "format": "grid", "source": GRID, "style": "nope"})
    assert r.is_error and "Available" in r.content[0].text and "pixel_db16" in r.content[0].text


def test_style_named_project_default_and_asset_style_sticks(root, monkeypatch):
    monkeypatch.setenv("KILN_STYLES_ROOT", str(root.parent / "styles"))
    call("style_create", {"name": "mono", "guide": "Two colors.", "settings": OTHER, "review": ["r"]})
    bw = {"palette": {"k": "#000000", "w": "#ffffff"}, "rows": ["kw", "wk"]}
    r = call("project_init", {"name": "named", "style": "mono"})
    assert not r.is_error and not (root / "style.json").exists()
    assert payload(call("project_status"))["default_style"] == "mono"
    assert call("sprite_create", {"asset_id": "a", "format": "grid", "source": bw}).is_error is False
    assert Project(root).get("a").style == "mono"
    # request style beats the project default and is recorded
    call("sprite_create", {"asset_id": "b", "format": "grid", "source": GRID, "style": "pixel_db16"})
    assert Project(root).get("b").style == "pixel_db16"
    # revising and checking use the asset's own style, not the project default
    assert not call("sprite_revise", {"asset_id": "b", "source": GRID, "note": "same"}).is_error
    assert Project(root).get("b").style == "pixel_db16"
    chk = payload(call("palette_check", {"asset_id": "b"}))
    assert not [i for i in chk["issues"] if "palette" in i.lower()], chk  # db16 colors, not mono


def test_style_unresolved_asks(root, monkeypatch):
    monkeypatch.setenv("KILN_STYLES_ROOT", str(root.parent / "styles"))
    call("style_create", {"name": "mono", "guide": "Two colors.", "settings": OTHER, "review": ["r"]})
    call("project_init", {"name": "named", "style": "mono"})
    import shutil
    shutil.rmtree(root.parent / "styles" / "mono")  # the project default disappears
    r = call("sprite_create", {"asset_id": "a", "format": "grid", "source": GRID})
    assert r.is_error and "name one" in r.content[0].text.lower() and "pixel_db16" in r.content[0].text
    assert not call("sprite_create", {"asset_id": "a", "format": "grid", "source": GRID,
                                      "style": "pixel_db16"}).is_error
    assert Project(root).get("a").style == "pixel_db16"


def test_project_param_list_init_set_style(root, monkeypatch):
    monkeypatch.setenv("KILN_STYLES_ROOT", str(root.parent / "styles"))
    monkeypatch.delenv("KILN_PROJECTS", raising=False)
    assert not call("project_init", {"name": "main_game"}).is_error  # default KILN_ROOT as before
    assert (root / "assets.json").is_file()
    assert call("project_init", {"name": "main_game"}).is_error  # still refuses to overwrite
    r = call("project_init", {"name": "side_game", "style": "pixel_db16"})  # new folder beside it
    assert not r.is_error and (root.parent / "side_game" / "assets.json").is_file()
    assert not call("project_init", {"name": "x", "project": "third"}).is_error
    rows = {x["name"]: x for x in payload(call("project_list"))["projects"]}
    assert set(rows) == {"proj", "side_game", "third"}
    assert rows["proj"]["default"] and rows["proj"]["project"] == "main_game"
    assert rows["side_game"]["default_style"] == "pixel_db16" and not rows["side_game"]["default"]
    # omitted project = default; named project is isolated
    Project(root).commit_generation(asset_id="coin", type="sprite", spec={}, master=b"m", master_ext=".png",
                                    preview=b"p", preview_ext=".png")
    assert payload(call("asset_list"))["count"] == 1
    assert payload(call("asset_list", {"project": "proj"}))["count"] == 1
    assert payload(call("asset_list", {"project": "side_game"}))["count"] == 0
    assert payload(call("project_status", {"project": "main_game"}))["project"] == "main_game"  # manifest name
    bad = call("asset_list", {"project": "nope"})
    assert bad.is_error and "side_game" in bad.content[0].text and "proj" in bad.content[0].text
    # styles are shared; set_style validates against the library
    assert payload(call("style_list", {"project": "third"}))["styles"]
    assert not call("project_set_style", {"project": "third", "style": "pixel_db16"}).is_error
    assert Project(root.parent / "third")._default_style() == "pixel_db16"
    bad = call("project_set_style", {"project": "third", "style": "no_such"})
    assert bad.is_error and "pixel_db16" in bad.content[0].text
    assert Project(root.parent / "third")._default_style() == "pixel_db16"
    assert call("project_set_style", {"project": "nope", "style": "pixel_db16"}).is_error


def test_tokens_on_create_result(root):
    call("project_init", {"name": "demo", "default_palette": "pico8"})
    r = call("sprite_create", {"asset_id": "a", "format": "grid", "source": GRID, "tokens": 40})
    assert payload(r[0] if isinstance(r, list) else r)["tokens_total"] == 40


def test_tokens_logged_and_totalled(root):
    call("project_init", {"name": "demo"})
    Project(root).commit_generation(asset_id="coin", type="sprite", spec={}, master=b"m",
                                    master_ext=".png", preview=b"p", preview_ext=".png")
    assert payload(call("asset_info", {"asset_id": "coin"}))["tokens_total"] == 0
    r = payload(call("tokens_log", {"asset_id": "coin", "tokens": 500, "role": "build"}))
    assert r["tokens_total"] == 500
    r = payload(call("asset_info", {"asset_id": "coin", "tokens": 250, "role": "review"}))
    assert r["tokens_total"] == 750
    p = Project(root)
    assert asset_tokens_total(p, "coin") == 750
    assert p.get("coin").revisions[-1]["tokens"] == 750
    assert call("tokens_log", {"asset_id": "coin", "tokens": -1}).is_error
    assert call("tokens_log", {"asset_id": "nope", "tokens": 1}).is_error


def test_image_register(root, tmp_path):
    from PIL import Image
    call("project_init", {"name": "demo"})
    f = tmp_path / "wall.png"
    Image.new("RGB", (8, 4), (10, 20, 30)).save(f)
    r = payload(call("image_register", {"asset_id": "wall", "file_path": str(f), "tags": ["bg"],
                                        "source": "gemini", "copy_to_library": True, "tokens": 5}))
    assert r["size"] == [8, 4] and r["needs_review"] and r["tokens_total"] == 5
    assert (root / "library" / "images" / "wall.png").is_file()
    info = payload(call("asset_info", {"asset_id": "wall"}))
    assert info["type"] == "background" and info["tags"] == ["bg"]
    assert call("image_register", {"asset_id": "wall", "file_path": str(f)}).is_error
    assert call("image_register", {"asset_id": "x", "file_path": str(f), "type": "sfx"}).is_error
    bad = tmp_path / "t.txt"; bad.write_text("no")
    assert call("image_register", {"asset_id": "y", "file_path": str(bad)}).is_error


def test_scripts_require_root(tmp_path):
    import os, subprocess, sys
    env = {k: v for k, v in os.environ.items() if k != "KILN_ROOT"}
    for s in ("call.py", "verify_stdio.py"):
        r = subprocess.run([sys.executable, str(Path(__file__).parent.parent / "scripts" / s)],
                           env=env, capture_output=True, text=True)
        assert r.returncode != 0 and "KILN_ROOT" in r.stderr


# ---- F1: failures carry the real text; list-with-image goes through the MCP conversion ------------

def test_unexpected_exception_text_is_returned(root, monkeypatch):
    from kiln import style_lib

    def boom(*a, **k):
        raise KeyError("palette")

    monkeypatch.setattr(style_lib, "create", boom)
    r = call("style_create", {"name": "x", "guide": "g", "settings": {}, "review": ["a"]})
    assert r.is_error
    assert "KeyError" in r.content[0].text and "palette" in r.content[0].text


def test_style_create_error_has_schema_hint_and_list_palette(root):
    r = call("style_create", {"name": "x", "guide": "g", "review": ["a"],
                              "settings": {"3d": {"palette": 5}}})
    assert r.is_error and "palette" in r.content[0].text and "{name:" in r.content[0].text
    ok = call("style_create", {"name": "y", "guide": "g", "review": ["a"],
                               "settings": {"3d": {"palette": ["#112233", ["red", "#ff0000"]]}}})
    assert not ok.is_error, ok.content[0].text
    from kiln.project import Project
    st = json.loads(next((Project.named(None).styles_dir / "y").glob("style.json")).read_text())
    assert st["3d"]["palette"] == {"color_1": "#112233", "red": "#ff0000"}


def test_image_result_survives_mcp_conversion(root, monkeypatch):
    from kiln import server
    from mcp.server.mcpserver import Image

    @server.mcp.tool()
    @server._tracked
    def _f1_probe(project: str | None = None) -> server.ImgOut:
        """probe"""
        import io
        from PIL import Image as PI
        buf = io.BytesIO()
        PI.new("RGBA", (4, 4)).save(buf, "PNG")
        return server._with_image({"asset_id": "zz", "_png": buf.getvalue()})

    try:
        r = call("_f1_probe")
        assert not r.is_error, r.content[0].text
        assert [c.type for c in r.content] == ["text", "image"]
    finally:
        server.mcp.remove_tool("_f1_probe")


import os
import shutil

_blender = pytest.mark.skipif(not (os.environ.get("KILN_BLENDER") or shutil.which("blender")),
                              reason="needs Blender")


@_blender
def test_model_preview_rough_image_via_mcp(root):
    assert not call("project_init", {"name": "pj"}).is_error
    r = call("model_create", {"asset_id": "crate", "seed": 1, "review": "rough", "image": False,
                              "script": 'k.box("crate", (0.8, 0.8, 0.8), bevel=0.02, material=k.mat("wood", "#ab5236"))'})
    assert not r.is_error, r.content[0].text
    r = call("model_preview", {"asset_id": "crate", "review": "rough"})
    assert not r.is_error, r.content[0].text
    assert [c.type for c in r.content] == ["text", "image"]
