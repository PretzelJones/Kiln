import pytest
from PIL import Image, ImageDraw

from kiln.image import convert, ops
from kiln.project import Project
from kiln.util import KilnError


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("t", 1, "db16")
    (p.root / "library/inbox").mkdir(parents=True, exist_ok=True)
    return p


def _disc(path, bg, size=120):
    im = Image.new("RGBA", (size, size), bg)
    d = ImageDraw.Draw(im)
    d.ellipse((30, 30, 90, 90), fill=(200, 60, 60, 255))
    d.rectangle((50, 50, 70, 70), fill=(240, 240, 220, 255))
    im.save(path)


def test_plain_background_is_removed_snapped_and_outlined(proj):
    _disc(proj.root / "library/inbox/disc.png", (250, 250, 250, 255))
    r = convert.sprite_from_image(proj, asset_id="disc", image="library/inbox/disc.png", width=16, height=16)
    assert r["background_removed"] is True and r["outline"] is True
    chk = ops.palette_check(proj, "disc")
    assert chk["ok"], chk["issues"]
    assert chk["off_palette_colors"] == 0
    im = Image.open(proj.abs(proj.get("disc").master)).convert("RGBA")
    assert im.size == (16, 16) and im.getpixel((0, 0))[3] == 0   # corner is transparent
    assert im.getpixel((8, 8))[3] == 255                           # subject is opaque


def test_existing_alpha_is_kept_and_bottom_aligned(proj):
    _disc(proj.root / "library/inbox/a.png", (0, 0, 0, 0))
    r = convert.sprite_from_image(proj, asset_id="a", image="library/inbox/a.png", width=16, height=24,
                                  align="bottom", outline=False)
    assert r["background_removed"] is False and r["outline"] is False
    im = Image.open(proj.abs(proj.get("a").master)).convert("RGBA")
    assert im.getpixel((8, 22))[3] == 255 and im.getpixel((8, 1))[3] == 0   # sits on the floor, 1px clear border


def test_from_asset_id_and_revisable(proj):
    _disc(proj.root / "library/inbox/disc.png", (250, 250, 250, 255))
    convert.sprite_from_image(proj, asset_id="disc", image="library/inbox/disc.png", width=16, height=16)
    convert.sprite_from_image(proj, asset_id="disc_small", image="disc", width=8, height=8)
    spec_src = {"palette": {"k": "#140c1c"}, "rows": ["k" * 16] * 16}
    assert ops.sprite_revise(proj, "disc", spec_src, "solid")["revision"] == 2   # a normal grid sprite


def test_rejects_paths_outside_project_and_bad_sizes(proj, tmp_path):
    _disc(tmp_path / "outside.png", (250, 250, 250, 255))
    with pytest.raises(KilnError, match="inside the project"):
        convert.sprite_from_image(proj, asset_id="x", image=str(tmp_path / "outside.png"), width=16)
    with pytest.raises(KilnError, match="inside the project"):
        convert.sprite_from_image(proj, asset_id="x", image="../outside.png", width=16)
    with pytest.raises(KilnError, match="between 8 and 256"):
        convert.sprite_from_image(proj, asset_id="x", image="library/inbox/none.png", width=4)
    with pytest.raises(KilnError, match="No such file"):
        convert.sprite_from_image(proj, asset_id="x", image="library/inbox/none.png", width=16)
