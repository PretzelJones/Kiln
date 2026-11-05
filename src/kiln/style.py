"""style.json: the project-wide art/audio/3D rules every tool reads."""

from __future__ import annotations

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


def default_style(name: str, pixel_scale: int, palette: str | list[str]) -> dict[str, Any]:
    if not isinstance(pixel_scale, int) or isinstance(pixel_scale, bool) or not 1 <= pixel_scale <= 64:
        raise KilnError(f"pixel_scale must be an integer 1..64, got {pixel_scale!r}.")
    return {
        "version": 1,
        "project": name,
        "palette": resolve_palette(palette),
        "pixel_scale": pixel_scale,
        "outline": {
            "enabled": True,
            "thickness_px": 1,
            "placement": "outside",
            "color": "darkest_palette",
            "selective": False,
        },
        "light_direction": "top_left",
        "audio": {
            "loudness_target_lufs": -16.0,
            "music_loudness_target_lufs": -20.0,
            "true_peak_dbtp": -1.0,
            "sample_rate": 44100,
        },
        "3d": {
            "units": "meters",
            "up_axis": "Y",
            "poly_budgets": {
                "prop_small": 500,
                "prop": 2000,
                "character": 8000,
                "vehicle": 10000,
                "environment": 20000,
            },
            "texel_density_px_per_m": 512,
        },
    }


def validate_style(style: dict[str, Any]) -> None:
    """Light structural check so later tools can trust the keys exist."""
    for key in ("palette", "pixel_scale", "outline", "light_direction", "audio", "3d"):
        if key not in style:
            raise KilnError(f"style.json missing required key {key!r}.")
    resolve_palette(style["palette"]["colors"])
    if style["light_direction"] not in LIGHT_DIRECTIONS:
        raise KilnError(f"style.json light_direction must be one of {sorted(LIGHT_DIRECTIONS)}.")
    three_d = style["3d"]
    if three_d.get("units") != "meters":
        raise KilnError("style.json 3d.units must be 'meters'.")
    if three_d.get("up_axis") not in {"Y", "Z"}:
        raise KilnError("style.json 3d.up_axis must be 'Y' or 'Z'.")
