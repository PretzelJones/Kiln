import pytest

from kiln import prompts
from kiln.project import Project, status_of
from kiln.util import KilnError


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("painted", 1, "pico8", sections="painted_2d")
    return p


def test_batch_order_background_and_storage(proj):
    r = prompts.image_prompts(proj, "forest game", ["character: Fox Hero", "mossy green rock"])
    assert r["assets"] == ["fox_hero_sheet", "fox_hero", "mossy_green_rock"]
    assert "Character sheet" in r["text"].splitlines()[1]
    assert "magenta" in r["text"] and "green (#00FF00)" not in r["text"]
    assert "outline" in r["text"] and r["text"].count("Consistent design") == 3
    e = proj.get("fox_hero")
    assert e.prompts[0]["kind"] == "character" and status_of(e) == "prompted"
    assert status_of(proj.get("fox_hero_sheet")) == "prompted"


def test_existing_asset_keeps_status(proj):
    m = proj.load_manifest()
    m["assets"]["old"] = {
        "id": "old", "type": "sprite", "category": "", "description": "", "seed": None, "source_spec": "",
        "master": "m", "preview": "p", "current_revision": 1}
    proj.save_manifest(m)
    prompts.image_prompts(proj, "x", [{"name": "Old thing", "id": "old"}])
    e = proj.get("old")
    assert len(e.prompts) == 1 and status_of(e) == "needs_review"


def test_errors(proj):
    with pytest.raises(KilnError):
        prompts.image_prompts(proj, "x", [])
    with pytest.raises(KilnError):
        prompts.image_prompts(proj, "", ["a"])
    with pytest.raises(KilnError):
        prompts.image_prompts(proj, "x", ["a", "A"])
