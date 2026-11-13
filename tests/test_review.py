import io
import math
from pathlib import Path

import pytest
from PIL import Image

from kiln import review as R
from kiln import style as style_mod
from kiln.image import ops as img_ops
from kiln.image import preview
from kiln.model3d import blender, ops
from kiln.project import Project
from kiln.util import KilnError

try:
    BLENDER = blender.find_blender()
except KilnError:
    BLENDER = None
needs_blender = pytest.mark.skipif(BLENDER is None, reason="Blender not installed")


# ---- preset resolution and size math (no Blender) -------------------------------------------------

def test_default_is_legacy():
    rv = R.resolve()
    assert not rv.custom and rv.image
    assert R.sheet_dims(9, 1, 104) == (1086, 204)  # today's inline textured row
    assert rv.est_tokens() == math.ceil(1086 * 204 / 750)
    assert not R.resolve(image=False).image and R.resolve(image=False).est_tokens() == 0


def test_presets():
    rough = R.resolve("rough")
    assert rough.custom and rough.modes == ("solid",) and rough.tile == 96
    assert [v[2] for v in rough.views] == ["front", "three_quarter", "right"]
    assert rough.render_px == 192
    detail = R.resolve("detail")
    assert detail.modes == ("textured",) and detail.tile == 192 and detail.render_px == 384
    assert rough.est_tokens() < detail.est_tokens() < R.resolve().est_tokens() * 3
    # explicit params override the preset
    rv = R.resolve("rough", views=["back", "az=30,el=10"], render="clay,wire", tile=64)
    assert rv.modes == ("solid", "wireframe") and rv.tile == 64
    assert rv.views[0][:2] == (180, 25) and rv.views[1][:2] == (30, 10)
    assert R.resolve(views=[{"az": 400, "el": 40}]).views[0][:2] == (40, 40)


def test_in_app_and_closeup():
    a = R.resolve("in_app")
    assert a.in_app and a.display_px == 128 and a.render_px == 128
    assert a.est_tokens() == math.ceil(128 * 128 / 750)
    assert R.resolve(display_px=256).in_app and R.resolve(display_px=256).est_tokens() == 88
    with pytest.raises(KilnError, match="closeup_part"):
        R.resolve("closeup")
    c = R.resolve(closeup_part="lid")
    assert c.preset == "closeup" and c.part == "lid" and c.tile == 256


@pytest.mark.parametrize("kw", [
    {"review": "nope"}, {"views": ["sideways"]}, {"views": []}, {"render": "shiny"}, {"tile": 10},
    {"review": "rough", "display_px": 64}, {"review": "in_app", "views": ["front", "top"]},
    {"review": "in_app", "display_px": 8}, {"review": "rough", "closeup_part": "x"},
    {"views": [{"az": 0, "el": 120}]},
])
def test_bad_args(kw):
    with pytest.raises(KilnError):
        R.resolve(**kw)


def test_png_tokens():
    buf = io.BytesIO()
    Image.new("RGB", (300, 250)).save(buf, format="PNG")
    assert R.png_tokens(buf.getvalue()) == math.ceil(300 * 250 / 750) == 100


def test_preview_cfg_custom_and_legacy():
    legacy = ops._preview_cfg("eevee", 256, R.Review())
    assert legacy == {"modes": ["solid", "wireframe", "textured"], "textured_engine": "eevee", "size": 256}
    cfg = ops._preview_cfg("eevee", 256, R.resolve("closeup", closeup_part="lid"))
    assert cfg["modes"] == ["textured"] and cfg["only_parts"] == ["lid"] and cfg["size"] == 512
    assert cfg["views"] == [[0, 25], [45, 25]] and cfg["max_actions"] == 0
    with pytest.raises(KilnError, match="closeup_part"):
        ops._check_closeup(R.resolve(closeup_part="x"), {"a": 1})


def _fake_res(tmp_path: Path, modes: list[str], n: int, size: int = 64) -> dict:
    files = {}
    for m in modes:
        files[m] = []
        for i in range(n):
            f = tmp_path / f"{m}_{i}.png"
            Image.new("RGBA", (size, size), (200, 100, 50, 255)).save(f)
            files[m].append(f.name)
    return {"preview": {"frames": files, "animation": {}, "times": {
        m: {"engine": "BLENDER_WORKBENCH", "seconds": 0.1, "frames": n} for m in modes}}}


def test_review_images_sizes(tmp_path):
    for rv, size in ((R.resolve("rough"), None), (R.resolve("detail"), None)):
        res = _fake_res(tmp_path, list(rv.modes), 3)
        saved, inline = ops.review_images(tmp_path, res, "t", rv)
        assert saved == inline
        assert Image.open(io.BytesIO(inline)).size == R.sheet_dims(3, 1, rv.tile)
        assert R.png_tokens(inline) == rv.est_tokens()
    rv = R.resolve("in_app", display_px=96)
    saved, inline = ops.review_images(tmp_path, _fake_res(tmp_path, ["textured"], 1), "t", rv)
    assert Image.open(io.BytesIO(inline)).size == (96, 96) and R.png_tokens(inline) == rv.est_tokens()
    res = _fake_res(tmp_path, ["solid", "wireframe", "textured"], 9)
    saved, inline = ops.review_images(tmp_path, res, "t", R.Review())  # legacy: full + small textured
    assert Image.open(io.BytesIO(inline)).size == R.sheet_dims(9, 1, 104)
    assert Image.open(io.BytesIO(saved)).size == R.sheet_dims(9, 3, 160)
    assert ops.review_images(tmp_path, res, "t", R.resolve(image=False))[1] is None


# ---- 2D: smooth preview for non-pixel styles --------------------------------------------------------

def test_smooth_sheet_and_style_flag():
    big = Image.new("RGBA", (512, 512), (10, 200, 30, 255))
    sheet = preview.smooth_sheet([big], "pic", 128)
    assert sheet.width < 600 and sheet.height < 720  # 1 big frame + a 128px in-app row
    assert style_mod.is_smooth_style(style_mod.default_style("a", sections="painted_2d,audio"))
    assert not style_mod.is_smooth_style(style_mod.default_style("a"))


def test_build_previews_painted_style_is_smooth(tmp_path):
    p = Project(tmp_path / "pj")
    p.init("pj", 1, "pico8", sections="painted_2d,audio")
    assert style_mod.is_smooth_style(p.load_style())
    data, _ = img_ops.build_previews(p, "pic", "sprite", [Image.new("RGBA", (256, 256), (9, 9, 9, 255))],
                                     [120], ["0"], None, 64)
    assert Image.open(io.BytesIO(data)).height < 2 * 256  # one full-size frame + a small row, not three rows


# ---- Blender: rough and detail with image=false -----------------------------------------------------

@needs_blender
def test_rough_and_detail_no_image(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("rv", 1, "pico8")
    crate = 'k.box("crate", (0.8, 0.8, 0.8), bevel=0.02, material=k.mat("wood", "#ab5236"))'
    r = ops.model_create(p, asset_id="crate", script=crate, seed=1, rv=R.resolve("rough", image=False))
    assert "_png" not in r and r["est_image_tokens"] == 0 and r["check"]["ok"] is not None
    assert Image.open(p.abs(p.get("crate").preview)).size == R.sheet_dims(3, 1, 96)
    r2 = ops.model_preview(p, "crate", rv=R.resolve("detail", image=False))
    assert "_png" not in r2 and r2["preview"] == "previews/crate.review.png"
    assert Image.open(p.abs(r2["preview"])).size == R.sheet_dims(3, 1, 192)
    assert Image.open(p.abs(p.get("crate").preview)).size == R.sheet_dims(3, 1, 96)  # stored kept
    r3 = ops.model_preview(p, "crate", rv=R.resolve("rough"))
    assert r3["est_image_tokens"] == R.resolve("rough").est_tokens() == R.png_tokens(r3["_png"])
