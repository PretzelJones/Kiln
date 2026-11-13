import json
from pathlib import Path

import pytest

from kiln import parts_lib
from kiln.project import AssetEntry, Project
from kiln.model3d import ops
from kiln.util import CollisionError, KilnError, NotFoundError


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("t")
    spec = {"kind": "model", "seed": 1, "category": "prop", "tier": "simple",
            "parts": {"wheel": "k.box('w', (1, 1, 1))", "body": "k.box('b', (2, 1, 1))"}}
    spec["script"] = ops.build_script(spec["parts"])
    (p.root / "cart.json").write_text(json.dumps(spec))
    e = AssetEntry(id="cart", type="model", category="prop", description="", seed=1,
                   source_spec="cart.json", master="cart.blend", preview="", current_revision=3,
                   tags=["vehicle"], dimensions={"dimensions_m": [2, 1, 1]})
    m = p.load_manifest()
    m["assets"]["cart"] = e.to_dict()
    p.save_manifest(m)
    return p


def approve(p):
    p.set_review("cart", "approve")


def test_requires_approval(proj):
    with pytest.raises(KilnError, match="not approved"):
        parts_lib.part_save(proj, "cart", "wheel", "cart_wheel")
    r = parts_lib.part_save(proj, "cart", "wheel", "cart_wheel", allow_unapproved=True)
    assert r["approved"] is False


def test_save_list_use(proj):
    approve(proj)
    r = parts_lib.part_save(proj, "cart", "wheel", "cart_wheel", tags=["round"])
    assert r["source"] == {"asset_id": "cart", "revision": 3, "part": "wheel"}
    assert r["bbox_m"] == [2, 1, 1]
    path = proj.styles_dir / r["style"] / "parts" / "cart_wheel.json"
    assert path.is_file()
    assert [x["name"] for x in parts_lib.part_list(proj)] == ["cart_wheel"]
    assert parts_lib.part_list(proj, query="round vehicle")
    assert parts_lib.part_list(proj, query="nothing") == []
    u = parts_lib.part_use(proj, "cart_wheel")
    assert "k.box('w'" in u["script"]
    assert ops._check_parts({"cart_wheel": u["script"]})
    with pytest.raises(CollisionError):
        parts_lib.part_save(proj, "cart", "wheel", "cart_wheel")
    parts_lib.part_save(proj, "cart", "body", "cart_wheel", overwrite=True)


def test_errors(proj):
    approve(proj)
    with pytest.raises(KilnError, match="No part"):
        parts_lib.part_save(proj, "cart", "nope", "x")
    with pytest.raises(NotFoundError):
        parts_lib.part_use(proj, "missing")
