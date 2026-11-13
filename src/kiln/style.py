"""style.json: the project-wide art/audio/3D rules every tool reads."""

from __future__ import annotations

import copy
import re
from typing import Any

from .util import KilnError

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

BUILTIN_PALETTES: dict[str, list[str]] = {
    "pico8": [
        "#000000", "#1d2b53", "#7e2553", "#008751", "#ab5236", "#5f574f", "#c2c3c7", "#fff1e8",
        "#ff004d", "#ffa300", "#ffec27", "#00e436", "#29adff", "#83769c", "#ff77a8", "#ffccaa",
    ],
    "db16": [
        "#140c1c", "#442434", "#30346d", "#4e4a4e", "#854c30", "#346524", "#d04648", "#757161",
        "#597dce", "#d27d2c", "#8595a1", "#6daa2c", "#d2aa99", "#6dc2ca", "#dad45e", "#deeed6",
    ],
    "gameboy": ["#0f380f", "#306230", "#8bac0f", "#9bbc0f"],
}

LIGHT_DIRECTIONS = {"top_left", "top", "top_right", "left", "right", "front"}


def resolve_palette(palette: str | list[str]) -> dict[str, Any]:
    """Accept a built-in palette name, a comma-separated hex string, or a list of hex colors."""
    if isinstance(palette, str):
        key = palette.strip().lower()
        if key in BUILTIN_PALETTES:
            return {"name": key, "colors": list(BUILTIN_PALETTES[key])}
        colors = [c.strip() for c in palette.split(",") if c.strip()]
        name = "custom"
    else:
        colors = [str(c).strip() for c in palette]
        name = "custom"
    if not colors:
        raise KilnError(
            f"Empty palette. Use a built-in ({', '.join(sorted(BUILTIN_PALETTES))}) or hex colors."
        )
    bad = [c for c in colors if not HEX_RE.match(c)]
    if bad:
        raise KilnError(
            f"Unknown palette or invalid hex colors: {bad}. "
            f"Built-ins: {', '.join(sorted(BUILTIN_PALETTES))}; custom colors must be #rrggbb."
        )
    return {"name": name, "colors": [c.lower() for c in colors]}


SECTIONS = ("pixel", "painted_2d", "3d", "audio")
KINDS = {"pixel", "painted_2d", "3d", "mixed"}
STYLE_VERSION = 2

DEFAULT_AUDIO: dict[str, Any] = {
    "loudness_target_lufs": -16.0,
    "music_loudness_target_lufs": -20.0,
    "true_peak_dbtp": -1.0,
    "sample_rate": 44100,
}
DEFAULT_OUTLINE: dict[str, Any] = {
    "enabled": True, "thickness_px": 1, "placement": "outside",
    "color": "darkest_palette", "selective": False,
}
DEFAULT_PAINTED_2D: dict[str, Any] = {
    "canvas": {"sizes": [256, 512, 1024], "default": 512},
    "line": {"enabled": True, "width_px": 2, "color": "#000000"},
    "edge": {"style": "soft", "width_px": 1},
    "filtering": {"scaling": "smooth"},
}
DEFAULT_3D: dict[str, Any] = {
    "units": "meters",
    "up_axis": "Y",
    "shading": {"mode": "flat", "angle_limit_deg": 30},
    "segments": {"cylinder": 12, "sphere": 12, "cone": 12},
    "bevel": {"width": 0.02, "segments": 1},
    "texture": {"approach": "palette"},
    "poly_budgets": {"prop_small": 500, "prop": 2000, "character": 8000, "vehicle": 10000,
                     "environment": 20000},
    "texel_density_px_per_m": 512,
}


def _default_section(name: str, pixel_scale: int, palette: Any) -> dict[str, Any]:
    if name == "pixel":
        if not isinstance(pixel_scale, int) or isinstance(pixel_scale, bool) or not 1 <= pixel_scale <= 64:
            raise KilnError(f"pixel_scale must be an integer 1..64, got {pixel_scale!r}.")
        return {"palette": resolve_palette(palette), "pixel_scale": pixel_scale,
                "outline": dict(DEFAULT_OUTLINE), "light_direction": "top_left"}
    if name == "painted_2d":
        return copy.deepcopy(DEFAULT_PAINTED_2D)
    if name == "3d":
        return copy.deepcopy(DEFAULT_3D)
    return dict(DEFAULT_AUDIO)


def derive_kind(style: dict[str, Any]) -> str:
    """Single visual section -> its name, several -> 'mixed'. A legacy '3d' next to 'pixel' is
    only the unused-by-default block, so pixel wins."""
    visual = [s for s in ("pixel", "painted_2d", "3d") if s in style]
    if "pixel" in visual and visual == ["pixel", "3d"]:
        return "pixel"
    return visual[0] if len(visual) == 1 else "mixed"


def default_style(name: str, pixel_scale: int = 1, palette: str | list[str] = "pico8",
                  sections: Any = ("pixel", "3d", "audio"), kind: str | None = None) -> dict[str, Any]:
    """New v2 style. sections: any of pixel, painted_2d, 3d, audio (default = the classic pixel set)."""
    if isinstance(sections, str):
        sections = [s.strip() for s in sections.split(",") if s.strip()]
    bad = [s for s in sections if s not in SECTIONS]
    if bad or not sections:
        raise KilnError(f"style sections must be from {list(SECTIONS)}, got {list(sections)}.")
    style: dict[str, Any] = {"version": STYLE_VERSION, "name": name, "project": name}
    for sec in SECTIONS:
        if sec in sections:
            style[sec] = _default_section(sec, pixel_scale, palette)
    style["kind"] = kind or derive_kind(style)
    validate_style(style)
    return style


def is_pixel_style(style: dict[str, Any]) -> bool:
    """True if the style has a pixel section (v1 files always do)."""
    return isinstance(style.get("pixel"), dict) or (
        style.get("version", 1) == 1 and "palette" in style)


def is_smooth_style(style: dict[str, Any]) -> bool:
    """Non-pixel 2D style (painted_2d without a pixel section, smooth scaling): previews scale smoothly."""
    if is_pixel_style(style):
        return False
    return (style.get("painted_2d") or {}).get("filtering", {}).get("scaling", "smooth") == "smooth" \
        and "painted_2d" in style


def migrate_style_v1_to_v2(style: dict[str, Any]) -> dict[str, Any]:
    """Flat v1 style -> v2 sections. Pure (input untouched); a v2 style comes back as a copy."""
    style = copy.deepcopy(style)
    if style.get("version", 1) >= 2:
        return style
    pixel = {k: style[k] for k in ("palette", "pixel_scale", "outline", "light_direction") if k in style}
    out: dict[str, Any] = {"version": STYLE_VERSION,
                           "name": style.get("project", "project"),
                           "project": style.get("project", "project")}
    if pixel:
        out["pixel"] = pixel
    for k in ("3d", "audio"):
        if k in style:
            out[k] = style[k]
    for k, v in style.items():  # keep unknown extras
        if k not in out and k not in pixel and k not in ("version",):
            out[k] = v
    out["kind"] = "pixel" if pixel else derive_kind(out)
    return out


def normalize_style(style: dict[str, Any]) -> dict[str, Any]:
    """Return the v2 shape of any style (v1 migrated in memory, v2 as is, no copy)."""
    if style.get("version", 1) >= 2:
        return style
    return migrate_style_v1_to_v2(style)


# ---- accessors (work on v1 and v2) -------------------------------------------------------

def pixel_section(style: dict[str, Any]) -> dict[str, Any]:
    pix = normalize_style(style).get("pixel")
    if not pix:
        raise KilnError("This project's style has no pixel section; pixel-art tools need one "
                        "(sprites, tiles, backgrounds, palette_check).")
    return pix


def pixel_palette(style: dict[str, Any]) -> dict[str, Any]:
    """{"name", "colors"} of the pixel palette."""
    return pixel_section(style)["palette"]


def pixel_palette_colors(style: dict[str, Any]) -> list[str]:
    return pixel_palette(style)["colors"]


def pixel_scale(style: dict[str, Any]) -> int:
    return pixel_section(style)["pixel_scale"]


def light_direction(style: dict[str, Any]) -> str:
    return pixel_section(style)["light_direction"]


def outline_rules(style: dict[str, Any]) -> dict[str, Any]:
    return pixel_section(style).get("outline", {})


def audio_style(style: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULT_AUDIO, **(normalize_style(style).get("audio") or {})}


def style_3d(style: dict[str, Any]) -> dict[str, Any]:
    """3d section with defaults filled in (palette only when the style defines one)."""
    t = {**copy.deepcopy(DEFAULT_3D), **(normalize_style(style).get("3d") or {})}
    for key in ("segments", "bevel", "shading"):  # a partial section keeps the other default keys
        t[key] = {**DEFAULT_3D[key], **((normalize_style(style).get("3d") or {}).get(key) or {})}
    return t


def palette_3d(style: dict[str, Any]) -> list[str]:
    """Hex colors for 3D models: the 3d palette if defined, else the pixel palette, else none."""
    st = normalize_style(style)
    pal3 = (st.get("3d") or {}).get("palette")
    if pal3:
        return [str(c).lower() for c in (pal3.values() if isinstance(pal3, dict) else pal3)]
    pix = st.get("pixel")
    return list(pix["palette"]["colors"]) if pix else []


def palette_3d_names(style: dict[str, Any]) -> dict[str, str]:
    """{name: '#rrggbb'} of the style's named 3d palette (empty if it has none)."""
    pal3 = (normalize_style(style).get("3d") or {}).get("palette")
    return {str(n): str(c).lower() for n, c in pal3.items()} if isinstance(pal3, dict) else {}


def poly_budgets(style: dict[str, Any]) -> dict[str, Any]:
    return style_3d(style).get("poly_budgets", {})


TIERS = ("simple", "hero")
# Desktop hero budgets (~4x simple; built models use 63-95% of the simple budget). Mobile
# profiles set their own, lower, numbers in the export profile (model.hero_budgets).
DEFAULT_HERO_BUDGETS = {"prop_small": 2000, "prop": 8000, "character": 32000, "vehicle": 40000,
                        "environment": 80000}


def check_tier(tier: Any) -> str:
    if tier not in TIERS:
        raise KilnError(f"tier must be one of {list(TIERS)}, got {tier!r}.")
    return tier


def poly_budget(style: dict[str, Any], category: str, tier: str = "simple") -> int | None:
    """Triangle budget for a category and tier. A style budget may be an int (simple) or
    {"simple": n, "hero": n}; hero falls back to DEFAULT_HERO_BUDGETS, then 4x simple."""
    b = poly_budgets(style)
    v = b.get(category, b.get("prop"))
    simple = v.get("simple") if isinstance(v, dict) else v
    if tier != "hero":
        return simple
    if isinstance(v, dict) and v.get("hero"):
        return v["hero"]
    cat = category if category in b else "prop"
    return DEFAULT_HERO_BUDGETS.get(cat) or (simple * 4 if simple else None)


def _check_num(v: Any, label: str, lo: float, hi: float) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise KilnError(f"style.json {label} must be a number {lo}..{hi}, got {v!r}.")


def _validate_pixel(pix: dict[str, Any]) -> None:
    for key in ("palette", "pixel_scale", "outline", "light_direction"):
        if key not in pix:
            raise KilnError(f"style.json pixel section missing required key {key!r}.")
    resolve_palette(pix["palette"]["colors"])
    _check_num(pix["pixel_scale"], "pixel.pixel_scale", 1, 64)
    if pix["light_direction"] not in LIGHT_DIRECTIONS:
        raise KilnError(f"style.json light_direction must be one of {sorted(LIGHT_DIRECTIONS)}.")


def _validate_painted(pt: dict[str, Any]) -> None:
    canvas = pt.get("canvas", {})
    sizes = canvas.get("sizes", [])
    if not isinstance(sizes, list) or any(not isinstance(n, int) or n < 1 for n in sizes):
        raise KilnError("style.json painted_2d.canvas.sizes must be a list of positive integers.")
    if "default" in canvas and sizes and canvas["default"] not in sizes:
        raise KilnError("style.json painted_2d.canvas.default must be one of canvas.sizes.")
    if pt.get("filtering", {}).get("scaling", "smooth") not in {"smooth", "nearest"}:
        raise KilnError("style.json painted_2d.filtering.scaling must be 'smooth' or 'nearest'.")
    if pt.get("edge", {}).get("style", "soft") not in {"soft", "hard", "none"}:
        raise KilnError("style.json painted_2d.edge.style must be soft, hard or none.")
    if "width_px" in pt.get("line", {}):
        _check_num(pt["line"]["width_px"], "painted_2d.line.width_px", 0, 64)


def _validate_3d(t: dict[str, Any]) -> None:
    if t.get("units", "meters") != "meters":
        raise KilnError("style.json 3d.units must be 'meters'.")
    if t.get("up_axis", "Y") not in {"Y", "Z"}:
        raise KilnError("style.json 3d.up_axis must be 'Y' or 'Z'.")
    pal = t.get("palette")
    if pal is not None:
        vals = pal.values() if isinstance(pal, dict) else None
        if vals is None or not pal or any(not HEX_RE.match(str(c)) for c in vals):
            raise KilnError("style.json 3d.palette must be a non-empty {name: '#rrggbb'} mapping.")
    sh = t.get("shading", {})
    if sh.get("mode", "flat") not in {"smooth", "flat", "auto"}:
        raise KilnError("style.json 3d.shading.mode must be smooth, flat or auto.")
    if "angle_limit_deg" in sh:
        _check_num(sh["angle_limit_deg"], "3d.shading.angle_limit_deg", 0, 180)
    for k, v in t.get("segments", {}).items():
        _check_num(v, f"3d.segments.{k}", 3, 512)
    bev = t.get("bevel", {})
    if "width" in bev:
        _check_num(bev["width"], "3d.bevel.width", 0, 10)
    if "segments" in bev:
        _check_num(bev["segments"], "3d.bevel.segments", 0, 16)
    if t.get("texture", {}).get("approach", "palette") not in {"palette", "atlas", "per_material"}:
        raise KilnError("style.json 3d.texture.approach must be palette, atlas or per_material.")
    for k, v in t.get("poly_budgets", {}).items():
        if not isinstance(v, (int, dict)) or isinstance(v, bool):
            raise KilnError(f"style.json 3d.poly_budgets.{k} must be an integer (or a tier dict).")
        if isinstance(v, dict) and (set(v) - set(TIERS) or any(
                isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in v.values())):
            raise KilnError(f"style.json 3d.poly_budgets.{k} tier dict takes positive integers "
                            f"for {list(TIERS)}.")


def _validate_meta(st: dict[str, Any]) -> None:
    if "description" in st and not isinstance(st["description"], str):
        raise KilnError("style.json description must be a string.")
    if "review" in st:
        rv = st["review"]
        if (not isinstance(rv, list) or not rv or len(rv) > 20
                or any(not isinstance(x, str) or not x.strip() or len(x) > 200 for x in rv)):
            raise KilnError("style.json review must be a list of 1..20 short strings (max 200 chars).")


def validate_style(style: dict[str, Any]) -> None:
    """Structural check of the sections present (v1 is validated in its migrated v2 shape)."""
    if not isinstance(style, dict):
        raise KilnError("style.json must be an object.")
    st = normalize_style(style)
    if not any(s in st for s in SECTIONS):
        raise KilnError(f"style.json needs at least one section of {list(SECTIONS)}.")
    if st.get("kind", derive_kind(st)) not in KINDS:
        raise KilnError(f"style.json kind must be one of {sorted(KINDS)}.")
    if "name" in st and not isinstance(st["name"], str):
        raise KilnError("style.json name must be a string.")
    _validate_meta(st)
    if "pixel" in st:
        _validate_pixel(st["pixel"])
    if "painted_2d" in st:
        _validate_painted(st["painted_2d"])
    if "3d" in st:
        _validate_3d(st["3d"])
