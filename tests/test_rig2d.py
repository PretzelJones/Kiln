import json

import pytest
from PIL import Image

from kiln import rig2d
from kiln.export.exporter import export
from kiln.project import Project
from kiln.util import KilnError


def solid(w, h, c):
    return Image.new("RGBA", (w, h), c)


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("painted", 1, "pico8", sections="painted_2d")
    for name, size, col in (("body_img", (20, 30), (200, 30, 30, 255)), ("arm_img", (6, 20), (30, 30, 200, 255))):
        import io
        b = io.BytesIO()
        solid(*size, col).save(b, "PNG")
        p.commit_generation(asset_id=name, type="sprite", spec={}, master=b.getvalue(), master_ext=".png",
                            preview=b.getvalue(), preview_ext=".png", dimensions={"width": size[0], "height": size[1]})
    return p


RIG = {"fps": 10, "parts": [
    {"name": "body", "asset": "body_img"},
    {"name": "arm", "asset": "arm_img", "parent": "body", "pivot": [3, 2], "offset": [10, -10], "z": 1}],
    "animations": {"wave": {"duration": 1.0, "tracks": {
        "arm": {"rotation": [{"t": 0, "v": 0}, {"t": 0.5, "v": 90, "ease": "ease_in_out"}, {"t": 1, "v": 0}]},
        "body": {"visible": [{"t": 0, "v": True}]}}}}}


def test_sampling_and_easing():
    k = [{"t": 0, "v": 0.0, "ease": "linear"}, {"t": 1, "v": 10.0, "ease": "step"}, {"t": 2, "v": 20.0, "ease": "linear"}]
    assert rig2d.sample(k, 0.5, "rotation") == 5.0
    assert rig2d.sample(k, 1.5, "rotation") == 10.0  # step holds the left value
    assert rig2d.sample(k, 9, "rotation") == 20.0


def test_parent_rotation_moves_child():
    rig = rig2d.normalize(RIG)
    imgs = {"body": solid(20, 30, (255, 0, 0, 255)), "arm": solid(6, 20, (0, 0, 255, 255))}
    r = rig2d.Renderer(rig, imgs)
    a = rig["animations"]["wave"]
    f0, f1 = r.frame(a, 0.0), r.frame(a, 0.5)
    assert f0.tobytes() != f1.tobytes()
    assert f0.getbbox() is not None and f0.size == f1.size


def test_validation():
    bad = json.loads(json.dumps(RIG))
    bad["parts"][1]["parent"] = "nope"
    with pytest.raises(KilnError):
        rig2d.normalize(bad)
    bad = json.loads(json.dumps(RIG))
    bad["animations"]["wave"]["tracks"]["arm"]["rotation"][0]["ease"] = "bounce"
    with pytest.raises(KilnError):
        rig2d.normalize(bad)
    bad = json.loads(json.dumps(RIG))
    bad["parts"][0]["parent"] = "arm"
    with pytest.raises(KilnError):
        rig2d.normalize(bad)


def test_rig_asset_history_and_strip(proj):
    r = rig2d.rig_2d(proj, "hero_rig", RIG, frames=5, tile=64)
    im = Image.open(proj.root / r["preview"])
    assert im.height == 64 + 8 and im.width == 5 * 68 + 4
    with pytest.raises(KilnError):
        rig2d.rig_2d(proj, "hero_rig", RIG)
    rev = json.loads(json.dumps(RIG))
    rev["animations"]["wave"]["duration"] = 2.0
    r2 = rig2d.rig_2d(proj, "hero_rig", rev, overwrite=True, note="slower")
    assert r2["revision"] == 2
    hist = list((proj.history_dir("hero_rig")).glob("*/*"))
    assert len(hist) >= 2
    with pytest.raises(KilnError):
        rig2d.rig_2d(proj, "x", RIG, tile=10)


@pytest.mark.parametrize("prof,marker", [("godot", "wave_frames.tres"), ("unity", "wave.png.meta"),
                                         ("generic", "wave.atlas.json")])
def test_export(proj, prof, marker):
    rig2d.rig_2d(proj, "hero_rig", RIG)
    res = export(proj, prof, ["hero_rig"])
    assert not res["skipped"], res
    targets = res["exported"][0]["files"]
    assert any(t.endswith(marker) for t in targets)
    assert any(t.endswith("hero_rig.rig.json") for t in targets)
    assert any(t.endswith("parts/arm.png") for t in targets)
