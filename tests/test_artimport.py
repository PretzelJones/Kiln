import numpy as np
import pytest
from PIL import Image

from kiln import media
from kiln.project import Project
from kiln.util import KilnError


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path / "proj")
    p.init("painted", 1, "pico8", sections="painted_2d")
    return p


def disc(tmp_path, bg=(240, 240, 240), name="d.png"):
    im = Image.new("RGB", (100, 80), bg)
    a = np.asarray(im).copy()
    yy, xx = np.mgrid[:80, :100]
    a[(yy - 40) ** 2 + (xx - 50) ** 2 < 20 ** 2] = (200, 30, 30)
    f = tmp_path / name
    Image.fromarray(a).save(f)
    return f


def test_sprite_defaults_matte_trim(proj, tmp_path):
    r = media.art_import(proj, "disc", str(disc(tmp_path)), padding=2)
    assert r["steps"][:2] == ["remove_bg", "trim"] and "defringe" in r["steps"]
    w, h = r["size"]
    assert 40 < w <= 50 and 40 < h <= 50
    im = Image.open(proj.root / r["master"]).convert("RGBA")
    assert im.getpixel((0, 0))[3] == 0 and im.getpixel((w // 2, h // 2)) == (200, 30, 30, 255)
    spec = proj.get("disc").revisions[-1]
    assert r["source_sha256"][:12] in spec["note"]


def test_wallpaper_as_is(proj, tmp_path):
    f = disc(tmp_path)
    r = media.art_import(proj, "wall", str(f), type="wallpaper")
    assert r["steps"] == [] and (proj.root / r["master"]).read_bytes() == f.read_bytes()
    assert proj.get("wall").type == "background"


def test_outline_and_profile_resize(proj, tmp_path):
    r = media.art_import(proj, "o", str(disc(tmp_path)), outline=True, size=128, profiles=["ios_native"])
    assert {"outline", "resize"} <= set(r["steps"])
    assert max(r["size"]) == 128
    assert r["profile_sizes"]["ios_native"]["scales"]["3"] == r["size"]
    im = Image.open(proj.root / r["master"]).convert("RGBA")
    assert im.getpixel((2, im.height // 2))[3] > 0  # outline ring present near the edge


def test_refuses_pixel_style_and_bad_input(tmp_path):
    p = Project(tmp_path / "px")
    p.init("px", 1, "pico8")
    f = disc(tmp_path)
    with pytest.raises(KilnError):
        media.art_import(p, "x", str(f))
    media.art_import(p, "w", str(f), type="wallpaper")  # as is is fine
    with pytest.raises(KilnError):
        media.art_import(p, "y", str(tmp_path / "nope.png"), type="wallpaper")
    with pytest.raises(KilnError):
        media.art_import(p, "z", str(f), type="sfx")
