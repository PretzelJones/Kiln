"""Style schema v2: sections, v1 migration, accessors, init options."""
import copy
import json
from pathlib import Path

import pytest

from kiln import style as S
from kiln.project import Project
from kiln.util import KilnError

V1 = {
    "version": 1, "project": "christmas_countdown_deluxe",
    "palette": {"name": "db16", "colors": S.BUILTIN_PALETTES["db16"]},
    "pixel_scale": 1,
    "outline": {"enabled": True, "thickness_px": 1, "placement": "outside",
                "color": "darkest_palette", "selective": False},
    "light_direction": "top_left",
    "audio": {"loudness_target_lufs": -16.0, "music_loudness_target_lufs": -20.0,
              "true_peak_dbtp": -1.0, "sample_rate": 44100},
    "3d": {"units": "meters", "up_axis": "Y",
           "poly_budgets": {"prop_small": 500, "prop": 2000, "character": 8000,
                            "vehicle": 10000, "environment": 20000},
           "texel_density_px_per_m": 512},
}


def test_v1_migrates_with_identical_pixel_behavior():
    orig = copy.deepcopy(V1)
    v2 = S.migrate_style_v1_to_v2(V1)
    assert V1 == orig  # pure
    assert v2["version"] == 2 and v2["kind"] == "pixel" and v2["name"] == orig["project"]
    assert v2["pixel"] == {k: orig[k] for k in ("palette", "pixel_scale", "outline", "light_direction")}
    assert v2["audio"] == orig["audio"] and v2["3d"] == orig["3d"]
    for k in ("palette", "pixel_scale", "outline", "light_direction"):
        assert k not in v2
    assert S.migrate_style_v1_to_v2(v2) == v2  # idempotent
    S.validate_style(v2)


def test_accessors_agree_on_v1_and_v2():
    v2 = S.migrate_style_v1_to_v2(V1)
    for st in (V1, v2):
        assert S.pixel_palette(st)["name"] == "db16"
        assert S.pixel_palette_colors(st) == V1["palette"]["colors"]
        assert S.pixel_scale(st) == 1 and S.light_direction(st) == "top_left"
        assert S.outline_rules(st) == V1["outline"]
        assert S.audio_style(st) == V1["audio"]
        assert S.palette_3d(st) == V1["palette"]["colors"]  # no 3d palette: falls back to pixel
        assert S.poly_budgets(st) == V1["3d"]["poly_budgets"]
        assert S.style_3d(st)["up_axis"] == "Y"
        assert S.is_pixel_style(st)


def test_v1_file_loads_via_project(tmp_path):
    p = Project(tmp_path)
    p.init("t", 1, "pico8")
    (tmp_path / "style.json").write_text(json.dumps(V1))
    st = p.load_style()
    assert st["version"] == 2 and S.pixel_palette(st)["name"] == "db16"
    assert p.status()["style"]["pixel_scale"] == 1


def test_default_sections():
    st = S.default_style("g", 2, "db16")
    assert set(st) >= {"pixel", "3d", "audio"} and "painted_2d" not in st and st["kind"] == "pixel"
    assert st["3d"]["poly_budgets"]["prop"] == 2000
    only3d = S.default_style("m", sections=["3d"])
    assert "pixel" not in only3d and only3d["kind"] == "3d" and not S.is_pixel_style(only3d)
    assert S.palette_3d(only3d) == []
    painted = S.default_style("a", sections="painted_2d,audio")
    assert painted["kind"] == "painted_2d" and painted["painted_2d"]["filtering"]["scaling"] == "smooth"
    mixed = S.default_style("x", sections=["pixel", "painted_2d"])
    assert mixed["kind"] == "mixed"
    with pytest.raises(KilnError):
        S.default_style("x", sections=["bogus"])
    with pytest.raises(KilnError):
        S.default_style("x", 99, sections=["pixel"])


def test_pixel_accessor_errors_without_pixel_section():
    with pytest.raises(KilnError, match="no pixel section"):
        S.pixel_palette(S.default_style("m", sections=["3d"]))


def test_3d_palette_and_validation():
    st = S.default_style("m", sections=["3d"])
    st["3d"]["palette"] = {"wood": "#8B5A2B", "metal": "#999999"}
    S.validate_style(st)
    assert S.palette_3d(st) == ["#8b5a2b", "#999999"]
    for bad in ({"palette": {"x": "red"}}, {"shading": {"mode": "weird"}},
                {"shading": {"angle_limit_deg": 999}}, {"texture": {"approach": "x"}},
                {"bevel": {"width": -1}}, {"up_axis": "X"}, {"segments": {"cylinder": 1}}):
        s2 = copy.deepcopy(st)
        s2["3d"].update(bad)
        with pytest.raises(KilnError):
            S.validate_style(s2)


def test_validate_only_present_sections():
    S.validate_style({"version": 2, "name": "a", "audio": {"sample_rate": 44100}})
    with pytest.raises(KilnError):
        S.validate_style({"version": 2, "name": "a"})
    bad = S.default_style("a", sections=["pixel"])
    bad["pixel"]["light_direction"] = "up"
    with pytest.raises(KilnError):
        S.validate_style(bad)
    bad = S.default_style("a", sections=["painted_2d"])
    bad["painted_2d"]["canvas"]["default"] = 7
    with pytest.raises(KilnError):
        S.validate_style(bad)


def test_init_sections_param(tmp_path):
    p = Project(tmp_path)
    p.init("m", sections=("3d", "audio"))
    st = p.load_style()
    assert "pixel" not in st and p.status()["style"]["kind"] == "3d"


# ---- shared style library (style_lib) ---------------------------------------------------

from kiln import style_lib as L  # noqa: E402


def test_seed_and_load(tmp_path):
    root = tmp_path / "styles"
    assert L.names(root) == ["pixel_db16"]
    st = L.load(root, "pixel_db16")
    assert st["name"] == "pixel_db16" and S.pixel_palette_colors(st) == S.BUILTIN_PALETTES["db16"]
    assert st["review"] and len(L.guide_text(root, "pixel_db16").split()) < 250
    row = L.list_styles(root)[0]
    assert row["description"] and row["kinds"] == ["pixel", "3d", "audio"]


def test_seed_only_when_missing(tmp_path):
    root = tmp_path / "styles"
    L.names(root)
    import shutil
    shutil.rmtree(root / "pixel_db16")
    assert L.names(root) == []  # folder exists: a deliberately removed seed stays removed


def test_create_validation(tmp_path):
    root = tmp_path / "styles"
    pix = {"pixel": S.default_style("x", 2, "gameboy", ("pixel",))["pixel"]}
    L.create(root, "gb", "Green.", pix, ["one"])
    assert L.load(root, "gb")["pixel"]["pixel_scale"] == 2
    with pytest.raises(KilnError, match="overwrite"):
        L.create(root, "gb", "Green.", pix, ["one"])
    L.create(root, "gb", "Green2.", json.dumps(pix), ["one"], overwrite=True)
    for kw in ({"name": "Bad Name"}, {"guide": ""}, {"guide": "w " * 251}, {"review": []},
               {"review": ["x" * 201]}, {"review": "text"}, {"settings": {}}, {"settings": []},
               {"settings": {"pixel": {"pixel_scale": 1}}}):
        args = {"name": "ok", "guide": "g", "settings": pix, "review": ["r"], **kw}
        with pytest.raises(KilnError):
            L.create(root, **args)
    assert "ok" not in L.names(root)


def test_load_unknown_lists_available(tmp_path):
    with pytest.raises(KilnError, match="pixel_db16"):
        L.load(tmp_path / "styles", "nope")


def test_old_style_files_without_review_still_validate():
    S.validate_style(copy.deepcopy(V1))
    with pytest.raises(KilnError, match="review"):
        S.validate_style({**S.migrate_style_v1_to_v2(V1), "review": ["ok", 3]})


def test_tier_budgets():
    st = S.normalize_style(V1)
    assert S.poly_budget(st, "prop") == 2000 and S.poly_budget(st, "prop", "hero") == 8000
    assert S.poly_budget(st, "environment", "hero") == 80000
    st["3d"]["poly_budgets"]["prop"] = {"simple": 1500, "hero": 5000}
    S.validate_style(st)
    assert S.poly_budget(st, "prop") == 1500 and S.poly_budget(st, "prop", "hero") == 5000
    st["3d"]["poly_budgets"]["prop"] = {"epic": 1}
    with pytest.raises(KilnError):
        S.validate_style(st)
    with pytest.raises(KilnError):
        S.check_tier("epic")
