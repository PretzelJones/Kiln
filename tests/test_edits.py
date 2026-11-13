import pytest

from kiln.image import ops as img
from kiln.model3d import ops as m3d
from kiln.project import Project
from kiln.util import KilnError, apply_edits, revise_source

K, R, W = "#000000", "#ff004d", "#fff1e8"
BOX = ["kkkkkk", "krrrrk", "krwrrk", "krrrrk", "krrrrk", "kkkkkk"]
GRID = {"palette": {"k": K, "r": R, "w": W}, "rows": BOX}


def test_apply_edits_basic_and_sequential():
    assert apply_edits("a b c", [{"find": "a", "replace": "x"}, {"find": "x b", "replace": "y"}]) == "y c"


def test_apply_edits_count():
    assert apply_edits("a a a", [{"find": "a", "replace": "b", "count": 3}]) == "b b b"
    with pytest.raises(KilnError, match=r"edits\[0\].*matches 3 times, expected 2"):
        apply_edits("a a a", [{"find": "a", "replace": "b", "count": 2}])


def test_apply_edits_errors_name_index():
    with pytest.raises(KilnError, match=r"edits\[1\]: find text not found"):
        apply_edits("abc", [{"find": "a", "replace": "x"}, {"find": "zzz", "replace": "y"}])
    with pytest.raises(KilnError, match=r"edits\[0\].*matches 2 times, expected 1"):
        apply_edits("aa", [{"find": "a", "replace": "b"}])
    for bad in ([], "x", [{"find": "", "replace": "x"}], [{"find": "a"}],
                [{"find": "a", "replace": "b", "count": 0}]):
        with pytest.raises(KilnError):
            apply_edits("a", bad)


def test_revise_source_exactly_one():
    with pytest.raises(KilnError, match="exactly one"):
        revise_source("a", None, None)
    with pytest.raises(KilnError, match="exactly one"):
        revise_source("a", "b", [{"find": "a", "replace": "b"}])
    assert revise_source("a", "b", None) == ("b", None)
    assert revise_source("a", None, [{"find": "a", "replace": "b"}]) == ("b", {"patch": True, "edits": 1})
    with pytest.raises(KilnError, match="no stored source"):
        revise_source(None, None, [{"find": "a", "replace": "b"}])


def test_revise_source_structured():
    out, info = revise_source({"rows": ["ab"]}, None, [{"find": '"ab"', "replace": '"cd"'}])
    assert out == {"rows": ["cd"]} and info["edits"] == 1
    with pytest.raises(KilnError, match="no longer valid JSON"):
        revise_source({"rows": ["ab"]}, None, [{"find": "{", "replace": ""}])


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("edits_test", 1, "pico8")
    return p


def test_sprite_revise_patch(proj):
    img.sprite_create(proj, asset_id="box", format="grid", source=GRID)
    res = img.sprite_revise(proj, "box", edits=[{"find": "krwrrk", "replace": "krrrrk"}], note="no glint")
    assert res["revision"] == 2
    e = proj.get("box")
    assert e.revisions[-1]["patch"] is True and e.revisions[-1]["edits"] == 1
    assert "patch" not in e.revisions[0]
    import json
    spec = json.loads(proj.abs(e.source_spec).read_text())
    assert "w" not in "".join(spec["source"]["rows"])
    # full replacement still works and carries no patch marker
    img.sprite_revise(proj, "box", GRID, "restore")
    assert "patch" not in proj.get("box").revisions[-1]
    with pytest.raises(KilnError, match=r"edits\[0\]: find text not found"):
        img.sprite_revise(proj, "box", edits=[{"find": "nope", "replace": "x"}])
    with pytest.raises(KilnError, match="exactly one"):
        img.sprite_revise(proj, "box")


def test_sprite_revise_patch_string_source(proj):
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8" viewBox="0 0 8 8">'
           '<rect x="1" y="1" width="6" height="6" fill="#000000"/></svg>')
    img.sprite_create(proj, asset_id="sq", format="svg", source=svg)
    img.sprite_revise(proj, "sq", edits=[{"find": 'width="6"', "replace": 'width="5"'}])
    assert proj.get("sq").revisions[-1]["edits"] == 1


def test_model_revise_patch(proj, monkeypatch):
    img.sprite_create(proj, asset_id="stub", format="grid", source=GRID)
    e = proj.get("stub")
    spec = {"kind": "model", "script": "a = 1\nb = 2\n", "seed": 1, "category": "prop", "ops": []}
    p_spec = proj.abs(e.source_spec)
    import json
    p_spec.write_text(json.dumps(spec))
    seen = {}
    monkeypatch.setattr(m3d, "_run", lambda *a, **k: {})
    monkeypatch.setattr(m3d, "_base_job", lambda *a, **k: {})
    monkeypatch.setattr(m3d, "_preview_cfg", lambda *a, **k: {})
    monkeypatch.setattr(m3d, "_commit", lambda p, **k: seen.update(k) or {"revision": 2})
    monkeypatch.setattr(m3d, "_entry", lambda p, aid: e)
    marks = []
    monkeypatch.setattr(Project, "mark_revision", lambda self, *a, **k: marks.append((a, k)))
    m3d.model_revise(proj, "stub", edits=[{"find": "b = 2", "replace": "b = 3"}], note="n")
    assert seen["spec"]["script"] == "a = 1\nb = 3\n"
    assert marks == [(("stub", 2), {"patch": True, "edits": 1})]
    with pytest.raises(KilnError, match=r"edits\[0\]: find text not found"):
        m3d.model_revise(proj, "stub", edits=[{"find": "zz", "replace": "y"}])
    with pytest.raises(KilnError, match="exactly one"):
        m3d.model_revise(proj, "stub", "x", edits=[{"find": "a", "replace": "y"}])
