"""MCP-level tests via the SDK's in-memory client."""

import json

import anyio
import pytest
from mcp import Client

from kiln.project import Project
from kiln.server import mcp


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "proj"
    monkeypatch.setenv("KILN_ROOT", str(r))
    return r


def call(name, args=None):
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
        "project_init", "asset_list", "asset_info", "asset_revert", "project_status",
        "sprite_create", "sprite_revise", "sprite_preview", "palette_check", "compare",
        "tileset_create", "spritesheet_export", "background_create",
        "sfx_create", "sfx_revise", "sfx_variations", "sfx_analyze", "sfx_audition_page",
        "review_apply", "asset_delete", "sample_import", "sample_process", "music_compose",
        "music_render", "music_stems", "library_search", "library_fetch", "library_verify",
        "library_index", "library_find", "library_use", "credits_export", "model_create",
        "model_revise", "model_preview", "model_check", "texture_bake", "lod_generate",
        "rig_basic", "render_times", "export", "asset_pull", "export_profiles",
    }


def test_init_list_info_revert_flow(root):
    r = call("project_init", {"name": "demo", "pixel_scale": 3, "default_palette": "gameboy"})
    assert not r.is_error
    assert payload(r)["style"]["pixel_scale"] == 3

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
