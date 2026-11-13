import json
from pathlib import Path

import pytest
from PIL import Image

from kiln.image import ops, sandbox
from kiln.image.render import render, render_grid
from kiln.project import Project
from kiln.util import KilnError

K, R, W = "#000000", "#ff004d", "#fff1e8"  # pico8 black / red / white

# 6x6 box: black outline, red fill
BOX = ["kkkkkk", "krrrrk", "krwrrk", "krrrrk", "krrrrk", "kkkkkk"]
GRID = {"palette": {"k": K, "r": R, "w": W}, "rows": BOX}
SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8" viewBox="0 0 8 8">'
    '<rect x="1" y="1" width="6" height="6" fill="#000000"/>'
    '<rect x="2" y="2" width="4" height="4" fill="#ff004d"/></svg>'
)
SCRIPT = """
def render(i):
    im = new_canvas()
    d = ImageDraw.Draw(im)
    d.rectangle([1, 1, W - 2, H - 2], fill=PALETTE[0])
    d.rectangle([2, 2 + i, W - 3, H - 3], fill=PALETTE[8])
    return im
"""


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("img_test", 1, "pico8")
    return p


def px(p: Project, rel: str, xy):
    with Image.open(p.abs(rel)) as im:
        return im.convert("RGBA").getpixel(xy)


# ---- grid parsing -----------------------------------------------------------------

def test_grid_layers_inherit_and_offset():
    src = {
        "palette": {"a": R, "b": "#00e436"},
        "layers": ["base", "top"],
        "frames": [
            {"duration": 100, "layers": {"base": ["aaa", "aaa", "aaa"], "top": ["b..", "...", "..."]}},
            {"layers": {"top": {"dx": 1, "dy": 1}}},
        ],
    }
    r = render_grid(src)
    assert len(r.frames) == 2 and r.durations == [100, 120]
    assert r.frames[0].getpixel((0, 0)) == (0, 228, 54, 255)
    assert r.frames[1].getpixel((0, 0)) == (255, 0, 77, 255)  # base inherited, top moved
    assert r.frames[1].getpixel((1, 1)) == (0, 228, 54, 255)


def test_grid_alpha_and_transparency():
    r = render_grid({"palette": {"h": "#ff004d80"}, "rows": ["h.", " h"]})
    assert r.frames[0].getpixel((0, 0)) == (255, 0, 77, 128)
    assert r.frames[0].getpixel((1, 0))[3] == 0


@pytest.mark.parametrize("src,msg", [
    ({"palette": {"k": K}, "rows": ["kk", "k"]}, "row 1 has 1 chars"),
    ({"palette": {"k": K}, "rows": ["kx"]}, "not in palette"),
    ({"palette": {"kk": K}, "rows": ["k"]}, "single characters"),
    ({"palette": {"k": "red"}, "rows": ["k"]}, "Bad color"),
    ({"rows": ["k"]}, "palette"),
    ("{not json", "not valid JSON"),
])
def test_grid_errors(src, msg):
    with pytest.raises(KilnError, match=msg):
        render_grid(src)


def test_grid_size_mismatch():
    with pytest.raises(KilnError, match="width/height"):
        render("grid", GRID, width=8, height=8)


# ---- svg ----------------------------------------------------------------------------

def test_svg_render_and_frames():
    r = render("svg", [SVG, SVG], width=8, height=8)
    assert len(r.frames) == 2 and r.frames[0].getpixel((3, 3)) == (255, 0, 77, 255)
    assert r.frames[0].getpixel((0, 0))[3] == 0


def test_svg_external_href_rejected():
    bad = SVG.replace("</svg>", '<image href="file:///etc/passwd" width="8" height="8"/></svg>')
    with pytest.raises(KilnError, match="external href"):
        render("svg", bad, width=8, height=8)


def test_svg_invalid():
    with pytest.raises(KilnError, match="failed to render"):
        render("svg", "<svg", width=8, height=8)


# ---- sandbox --------------------------------------------------------------------------

def test_pillow_script_frames_and_seed():
    r = render("pillow", SCRIPT, width=8, height=8, frames=3, seed=1, palette=["#000000"] * 9)
    assert len(r.frames) == 3


def test_pillow_result_variable():
    imgs = sandbox.run_pillow_script("result = [new_canvas(), new_canvas()]", width=4, height=4,
                                     frames=2, seed=0, palette=[])
    assert len(imgs) == 2


@pytest.mark.parametrize("script,msg", [
    ("while True: pass", "timed out"),
    ("raise ValueError('boom')", "boom"),
    ("result = Image.new('RGBA', (3, 3))", "expected"),
    ("x = 1", "render"),
])
def test_pillow_failures(script, msg):
    with pytest.raises(KilnError, match=msg):
        sandbox.run_pillow_script(script, width=4, height=4, frames=1, seed=0, palette=[],
                                  timeout=3)


@pytest.mark.skipif(sandbox.isolation() == "timeout+rlimits only",
                    reason="needs sandbox-exec (macOS) or working bubblewrap (Linux)")
@pytest.mark.parametrize("script", [
    "open(%r).read()" % str(Path(__file__).resolve()),
    "open(%r, 'w').write('x')" % str(Path.home() / "kiln_sbx_escape.txt"),
    "import socket; socket.create_connection(('1.1.1.1', 80), timeout=2)",
    "import subprocess; subprocess.run(['/bin/echo', 'hi'])",
    "import os\nassert os.system('/usr/bin/true') == 0",
])
def test_sandbox_blocks(script):
    with pytest.raises(KilnError):
        sandbox.run_pillow_script(script + "\nresult = new_canvas()", width=4, height=4,
                                  frames=1, seed=0, palette=[], timeout=5)
    assert not (Path.home() / "kiln_sbx_escape.txt").exists()


# ---- sprite create / revise ------------------------------------------------------------

def test_sprite_create_grid_writes_all(proj: Project):
    res = ops.sprite_create(proj, asset_id="box", format="grid", source=GRID, tags=["test"])
    assert res["revision"] == 1 and res["dimensions"]["width"] == 6
    e = proj.get("box")
    assert e.master == "art/sprites/box.png" and e.tags == ["test"]
    spec = json.loads(proj.abs(e.source_spec).read_text())
    assert spec["kind"] == "sprite" and spec["format"] == "grid" and spec["source"] == GRID
    assert proj.abs(e.preview).is_file()
    assert px(proj, e.master, (2, 2)) == (255, 241, 232, 255)


def test_animated_sprite_strip_gif(proj: Project):
    res = ops.sprite_create(proj, asset_id="blink", format="pillow", source=SCRIPT,
                            width=8, height=8, frames=4, seed=3)
    with Image.open(proj.abs(res["master"])) as im:
        assert im.size == (32, 8)
    with Image.open(proj.abs(res["gif"])) as g:
        assert g.n_frames == 4
    assert proj.abs(res["strip"]).is_file()
    assert proj.get("blink").seed == 3


def test_sprite_create_svg_needs_dims(proj):
    with pytest.raises(KilnError):
        ops.sprite_create(proj, asset_id="s", format="pillow", source=SCRIPT)
    res = ops.sprite_create(proj, asset_id="s", format="svg", source=SVG, width=16, height=16)
    assert res["dimensions"]["width"] == 16


def test_sprite_collision(proj):
    ops.sprite_create(proj, asset_id="box", format="grid", source=GRID)
    with pytest.raises(KilnError, match="already exists"):
        ops.sprite_create(proj, asset_id="box", format="grid", source=GRID)


def test_sprite_revise_and_revert(proj: Project):
    ops.sprite_create(proj, asset_id="box", format="grid", source=GRID)
    src2 = {"palette": {"k": K, "r": "#29adff"}, "rows": [r.replace("w", "r") for r in BOX]}
    res = ops.sprite_revise(proj, "box", src2, note="blue")
    assert res["revision"] == 2
    e = proj.get("box")
    assert e.revisions[-1]["note"] == "blue" and e.needs_review is True
    assert px(proj, e.master, (2, 2)) == (41, 173, 255, 255)
    proj.revert("box", 1)
    assert px(proj, "art/sprites/box.png", (2, 2)) == (255, 241, 232, 255)


def test_revise_rejects_size_change(proj):
    ops.sprite_create(proj, asset_id="box", format="grid", source=GRID)
    with pytest.raises(KilnError, match="width/height"):
        ops.sprite_revise(proj, "box", {"palette": {"k": K}, "rows": ["kk", "kk"]})


def test_sprite_preview_files(proj: Project):
    ops.sprite_create(proj, asset_id="blink", format="pillow", source=SCRIPT, width=8, height=8,
                      frames=2)
    res = ops.sprite_preview(proj, "blink")
    assert res["_png"][:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(proj.abs(res["preview"])) as im:
        assert im.width >= 2 * 8 * 8 and im.height >= 3 * 8 * 8  # 2 frames x 3 backgrounds @8x


# ---- palette check ------------------------------------------------------------------------

def test_palette_check_clean(proj):
    ops.sprite_create(proj, asset_id="box", format="grid",
                      source={"palette": GRID["palette"], "rows": [
                          "........", ".kkkkkk.", ".krrrrk.", ".krwrrk.", ".kkkkkk.", "........"]})
    res = ops.palette_check(proj, "box")
    assert res["ok"], res["issues"]
    assert res["outline"]["coverage"] == 1.0 and res["off_palette"] == []


def test_palette_check_finds_problems(proj):
    src = {"palette": {"k": K, "x": "#123456", "h": "#ff004d80", "r": R},
           "rows": ["rrrr", "rxhk", "rkkk", "...."]}
    ops.sprite_create(proj, asset_id="bad", format="grid", source=src)
    res = ops.palette_check(proj, "bad")
    assert not res["ok"]
    assert res["off_palette"][0]["color"] == "#123456"
    assert res["semi_transparent"]["count"] == 1
    assert res["outline"]["coverage"] < 1
    assert res["border_touching_sample"]


def test_palette_check_selective_outline(proj):
    style = json.loads(proj.style_path.read_text())
    style["pixel"]["outline"]["selective"] = True
    proj.style_path.write_text(json.dumps(style))
    # edge is dark red (#7e2553) around bright red: passes sel-out
    src = {"palette": {"d": "#7e2553", "r": R},
           "rows": ["....", ".dd.", ".dd.", "...."]}
    ops.sprite_create(proj, asset_id="sel", format="grid", source=src)
    assert ops.palette_check(proj, "sel")["outline"]["coverage"] == 1.0


# ---- compare / tileset / spritesheet / background ------------------------------------------

def test_compare(proj):
    ops.sprite_create(proj, asset_id="a", format="grid", source=GRID)
    ops.sprite_create(proj, asset_id="b", format="svg", source=SVG, width=8, height=8)
    res = ops.compare(proj, ["a", "b"])
    assert proj.abs(res["contact_sheet"]).is_file()
    with pytest.raises(KilnError):
        ops.compare(proj, [])


def test_tileset_create(proj: Project):
    tiles = {
        "palette": {"g": "#008751", "d": "#ab5236"},
        "columns": 2,
        "tiles": [
            {"name": "grass", "rows": ["gggg"] * 4},
            {"name": "dirt", "rows": ["dddd"] * 4},
            {"name": "red", "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="4" '
                                   'height="4"><rect width="4" height="4" fill="#ff004d"/></svg>'},
        ],
    }
    res = ops.tileset_create(proj, asset_id="ground", tile_size=4, tiles=tiles)
    e = proj.get("ground")
    assert e.type == "tile" and e.dimensions["columns"] == 2 and e.dimensions["count"] == 3
    assert res["tiles"] == ["grass", "dirt", "red"]
    assert px(proj, e.master, (4, 0)) == (171, 82, 54, 255)  # dirt at column 1
    frames, _, labels = ops.load_frames(proj, e)
    assert labels == ["grass", "dirt", "red"] and frames[2].getpixel((0, 0))[0] == 255
    # revise through the generic path
    tiles["tiles"] = tiles["tiles"][:2]
    assert ops.sprite_revise(proj, "ground", tiles, "drop red")["revision"] == 2


def test_tileset_errors(proj):
    with pytest.raises(KilnError, match="tile_size"):
        ops.tileset_create(proj, asset_id="t", tile_size=8,
                           tiles={"palette": {"g": K}, "tiles": [{"name": "a", "rows": ["g"]}]})
    with pytest.raises(KilnError, match="Duplicate"):
        ops.tileset_create(proj, asset_id="t", tile_size=1, tiles={"palette": {"g": K}, "tiles": [
            {"name": "a", "rows": ["g"]}, {"name": "a", "rows": ["g"]}]})


def test_spritesheet_export(proj: Project):
    ops.sprite_create(proj, asset_id="box", format="grid", source=GRID, tags=["ui_kit"])
    ops.sprite_create(proj, asset_id="blink", format="pillow", source=SCRIPT, width=8, height=8,
                      frames=3, tags=["ui_kit"])
    for layout in ("row", "column", "grid", "pack"):
        res = ops.spritesheet_export(proj, tag="ui_kit", layout=layout, padding=2)
        atlas = json.loads(proj.abs(res["atlas"]).read_text())
        assert set(atlas["frames"]) == {"box", "blink_0", "blink_1", "blink_2"}
        assert atlas["animations"]["blink"] == ["blink_0", "blink_1", "blink_2"]
        with Image.open(proj.abs(res["sheet"])) as sheet:
            assert [sheet.width, sheet.height] == res["size"]
            f = atlas["frames"]["box"]["frame"]
            crop = sheet.convert("RGBA").crop((f["x"], f["y"], f["x"] + f["w"], f["y"] + f["h"]))
            with Image.open(proj.abs("art/sprites/box.png")) as orig:
                assert crop.tobytes() == orig.convert("RGBA").tobytes()
        rects = [v["frame"] for v in atlas["frames"].values()]
        for i, a in enumerate(rects):  # no overlaps, padding respected
            assert a["x"] >= 2 and a["y"] >= 2
            for b in rects[i + 1:]:
                assert (a["x"] + a["w"] + 2 <= b["x"] or b["x"] + b["w"] + 2 <= a["x"]
                        or a["y"] + a["h"] + 2 <= b["y"] or b["y"] + b["h"] + 2 <= a["y"])
    assert res["sheet"] == "exports/sheet_ui_kit.png"


def test_spritesheet_args(proj):
    with pytest.raises(KilnError, match="exactly one"):
        ops.spritesheet_export(proj)
    with pytest.raises(KilnError, match="No sprite"):
        ops.spritesheet_export(proj, tag="nothing")


def test_background_create_and_revert(proj: Project):
    sky = ('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="16">'
           '<rect width="32" height="16" fill="#29adff"/></svg>')
    hills = {"palette": {"g": "#008751"}, "rows": ["." * 32] * 12 + ["g" * 32] * 4}
    layers = [
        {"name": "sky", "format": "svg", "source": sky, "parallax": 0.0},
        {"name": "hills", "format": "grid", "source": hills, "parallax": 0.5},
    ]
    res = ops.background_create(proj, asset_id="meadow", layers=layers, width=32, height=16)
    e = proj.get("meadow")
    assert [Path(f).name for f in e.parts] == ["00_sky.png", "01_hills.png"]
    assert px(proj, e.master, (0, 15)) == (0, 135, 81, 255)  # hills over sky
    assert px(proj, e.parts[0], (0, 15)) == (41, 173, 255, 255)
    assert proj.abs(res["parallax_gif"]).is_file()
    assert ops.palette_check(proj, "meadow")["ok"]
    ops.sprite_revise(proj, "meadow", layers[:1], "sky only")
    assert len(proj.get("meadow").parts) == 1
    proj.revert("meadow", 1)
    assert len(proj.get("meadow").parts) == 2
    assert ops.sprite_preview(proj, "meadow")["preview"] == "previews/meadow.png"


def test_palette_check_tiles_ignore_border(proj):
    full = {"palette": {"g": "#008751", "b": "#ab5236"}, "tiles": [
        {"name": "ground", "rows": ["gggg", "bbbb", "bbbb", "bbbb"]}]}
    ops.tileset_create(proj, asset_id="terrain", tile_size=4, tiles=full)
    res = ops.palette_check(proj, "terrain")
    assert res["ok"], res["issues"]



def test_bwrap_rebinds_venv_under_home(monkeypatch, tmp_path):
    """Regression (CT 113): --tmpfs $HOME hid a venv living under $HOME, so bwrap couldn't exec
    python. Everything the interpreter needs must be re-bound after the home tmpfs."""
    import sys as _sys
    from pathlib import Path as _P
    venv_home = _P(_sys.prefix).resolve().parent  # pretend $HOME contains the venv
    monkeypatch.setattr(sandbox.Path, "home", staticmethod(lambda: venv_home))
    cmd = sandbox._bwrap_cmd(tmp_path)
    tmpfs_at = cmd.index(str(venv_home), cmd.index("--tmpfs", cmd.index("/tmp")))
    binds = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--ro-bind" and i > tmpfs_at]
    for needed in (_P(_sys.prefix).resolve(), sandbox.RUNNER.parent.resolve(),
                   _P(_sys.executable).parent.resolve()):
        assert any(needed == _P(b) or _P(b) in needed.parents for b in binds), needed
    assert cmd[cmd.index("--bind") + 1] == str(tmp_path)  # job dir stays writable



@pytest.mark.parametrize("script", [
    "import subprocess; subprocess.run(['/bin/echo', 'hi'])",
    "import os\nos.system('true')",
    "import os\nos.execv('/bin/echo', ['echo'])",
    "import ctypes; ctypes.CDLL(None)",
    "open('/tmp/kiln_hook_escape.txt', 'w').write('x')",
    "import os\nos.remove('/tmp/anything')",
])
def test_audit_hook_blocks_on_every_platform(script):
    """The runner's audit hook alone must stop these, whatever the OS sandbox does."""
    with pytest.raises(KilnError, match="blocked in the Kiln sandbox|PermissionError"):
        sandbox.run_pillow_script(script + "\nresult = new_canvas()", width=4, height=4,
                                  frames=1, seed=0, palette=[], timeout=5)


def test_bwrap_remounts_home_readonly(tmp_path):
    cmd = sandbox._bwrap_cmd(tmp_path)
    home = str(sandbox.Path.home().resolve())
    assert cmd.index("--remount-ro") > cmd.index("--tmpfs", cmd.index("/tmp") + 1)
    assert cmd[cmd.index("--remount-ro") + 1] == home


# ---- item 20: pixel rules only for pixel styles ------------------------------------------

@pytest.fixture
def painted_proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "painted")
    p.init("painted_test", 1, "pico8", sections="painted_2d,audio")
    return p


def test_palette_check_not_applicable_for_non_pixel(painted_proj):
    ops.sprite_create(painted_proj, asset_id="blob", format="grid",
                      source={"palette": {"x": "#123456"}, "rows": ["xx", "xx"]})
    res = ops.palette_check(painted_proj, "blob")
    assert res["ok"] and res["applicable"] is False and "not pixel" in res["note"]


def test_preview_smooth_for_non_pixel(painted_proj):
    ops.sprite_create(painted_proj, asset_id="blob", format="grid",
                      source={"palette": {"x": "#123456"}, "rows": ["xx", "xx"]})
    with Image.open(painted_proj.abs(ops.sprite_preview(painted_proj, "blob")["preview"])) as im:
        assert im.width > 0


def test_sprite_from_image_rejects_non_pixel(painted_proj):
    from kiln.image import convert
    with pytest.raises(KilnError, match="not pixel"):
        convert.sprite_from_image(painted_proj, asset_id="a", image="x.png", width=16)


# ---- ink helpers (item 23) --------------------------------------------------------------

def test_sandbox_limits_raised():
    assert sandbox.DEFAULT_TIMEOUT_S == 30.0 and sandbox.CPU_LIMIT_S == 45
    assert sandbox.MAX_OUTPUT_BYTES == 256 * 1024 * 1024


def test_ink_svg_helpers_in_sandbox():
    script = (
        "pts = [(4, 28), (16, 6), (28, 28)]\n"
        "body = stroke_poly(pts, [1, 6, 1], wobble_amount=0.5, seed=3, fill='#ff004d')\n"
        "svg = ('<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"32\" height=\"32\">'\n"
        "       + ink_filter('ink') + '<g filter=\"url(#ink)\">' + body + '</g></svg>')\n"
        "result = svg_image(svg)\n"
    )
    img = sandbox.run_pillow_script(script, width=32, height=32, frames=1, seed=0, palette=[])[0]
    assert img.getchannel("A").getbbox() is not None
    a = sandbox.run_pillow_script(script, width=32, height=32, frames=1, seed=0, palette=[])[0]
    assert list(a.getdata()) == list(img.getdata())  # deterministic
