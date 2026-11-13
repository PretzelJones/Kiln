import pytest
from PIL import Image, ImageDraw

from kiln import refcompare as rc
from kiln.util import KilnError


def shape(kind, size=(80, 80), bg=None, scale=1.0):
    im = Image.new("RGBA", size, bg or (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w, h = size
    if kind == "wide":
        d.rectangle((5, 25, w - 6, 55), fill=(200, 50, 50, 255))
    else:
        d.rectangle((30, 5, 50, h - 6), fill=(50, 50, 200, 255))
    return im.resize((int(w * scale), int(h * scale)))


def test_mask_alpha_and_background():
    assert rc.mask(shape("wide")).getbbox() == (5, 25, 75, 56)
    opaque = shape("wide", bg=(10, 10, 10, 255))
    assert rc.mask(opaque).getbbox() == (5, 25, 75, 56)


def test_iou_scale_and_position_invariant():
    a = rc.mask(shape("wide"))
    assert rc.iou(a, rc.mask(shape("wide").resize((160, 160)))) > 0.9
    shifted = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    shifted.paste(shape("wide"), (30, 20))
    assert rc.iou(a, rc.mask(shifted)) > 0.9
    assert rc.iou(a, rc.mask(shape("tall"))) < 0.4
    assert rc.iou(a, Image.new("L", (80, 80), 0)) == 0.0


def test_best_match_picks_closest():
    ref = shape("tall").resize((40, 40))
    name, score, scores = rc.best_match(ref, [("front", shape("wide")), ("side", shape("tall"))])
    assert name == "side" and score > 0.9 and len(scores) == 2


def test_side_by_side_size():
    import io
    data = rc.side_by_side(shape("wide"), shape("tall"), 96, "x (front)")
    with Image.open(io.BytesIO(data)) as im:
        assert im.size == (96 * 2 + 18, 96 + 32)


def test_2d_asset_and_bad_inputs(tmp_path):
    from kiln.project import Project
    p = Project(tmp_path)
    with pytest.raises(KilnError):
        rc.load_reference(p, "nope")
    shape("wide").save(tmp_path / "ref.png")
    assert rc.load_reference(p, "ref.png").size == (80, 80)
    with pytest.raises(KilnError):
        rc.reference_compare(p, "ref.png", "x", tile=10)


def test_model_picks_matching_view(tmp_path):
    from kiln.model3d import blender, ops
    from kiln.project import Project
    from kiln import review as R
    try:
        blender.find_blender()
    except KilnError:
        pytest.skip("Blender not installed")
    p = Project(tmp_path / "proj")
    p.init("rc", 1, "pico8")
    ops.model_create(p, asset_id="slab", seed=1, rv=R.resolve("rough", image=False),
                     script='k.box("slab", (1.6, 0.3, 0.5), material=k.mat("wood", "#ab5236"))')
    ref = Image.new("RGBA", (200, 80), (0, 0, 0, 0))
    ImageDraw.Draw(ref).rectangle((10, 20, 190, 60), fill=(1, 1, 1, 255))
    ref.save(tmp_path / "ref.png")
    r = rc.reference_compare(p, str(tmp_path / "ref.png"), "slab", tile=96)
    assert r["view"] in ("front", "back", "top") and r["silhouette_iou"] > 0.6
    assert (p.root / r["preview"]).is_file() and r["_png"]
