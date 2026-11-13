"""palette_check: off-palette colors, stray semi-transparency, outline gaps, edge clipping."""

from __future__ import annotations

from collections import Counter
from typing import Any

from PIL import Image

from .. import style as style_mod
from .render import parse_color

SAMPLE = 12  # max coordinates reported per issue


def _hex(c: tuple[int, ...]) -> str:
    return "#%02x%02x%02x" % c[:3]


def _lum(c: tuple[int, ...]) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _nearest(c: tuple[int, ...], pal: list[tuple[int, int, int]]) -> tuple[str, float]:
    best = min(pal, key=lambda p: sum((a - b) ** 2 for a, b in zip(c[:3], p)))
    dist = sum((a - b) ** 2 for a, b in zip(c[:3], best)) ** 0.5
    return _hex(best), round(dist, 1)


def palette_check(frames: list[Image.Image], style: dict[str, Any], tiling: bool = False
                  ) -> dict[str, Any]:
    """tiling=True (tilesets): the image border is a seam, not a silhouette edge, and opaque
    pixels touching it are expected."""
    pal = [parse_color(c)[:3] for c in style_mod.pixel_palette_colors(style)]
    pal_set = set(pal)
    outline = style_mod.outline_rules(style)
    darkest = min(pal, key=_lum)
    oc = outline.get("color", "darkest_palette")
    outline_rgb = darkest if oc == "darkest_palette" else parse_color(oc)[:3]

    off: Counter = Counter()
    off_where: dict[tuple, tuple[int, int, int]] = {}
    semi: list[dict] = []
    semi_count = 0
    edge_total = edge_ok = 0
    gaps: list[dict] = []
    clipped: list[dict] = []
    colors_used: Counter = Counter()

    for fi, fr in enumerate(frames):
        fr = fr.convert("RGBA")
        w, h = fr.size
        px = fr.load()
        for y in range(h):
            for x in range(w):
                c = px[x, y]
                a = c[3]
                if a == 0:
                    continue
                if a < 255:
                    semi_count += 1
                    if len(semi) < SAMPLE:
                        semi.append({"frame": fi, "x": x, "y": y, "alpha": a})
                rgb = c[:3]
                colors_used[rgb] += 1
                if rgb not in pal_set:
                    off[rgb] += 1
                    off_where.setdefault(rgb, (fi, x, y))
                if (x in (0, w - 1) or y in (0, h - 1)) and not tiling:
                    if len(clipped) < SAMPLE:
                        clipped.append({"frame": fi, "x": x, "y": y})
                # silhouette edge: opaque pixel with a transparent 4-neighbour (or the border)
                nbrs = [(x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)]
                is_edge = any((not (0 <= nx < w and 0 <= ny < h) and not tiling)
                              or (0 <= nx < w and 0 <= ny < h and px[nx, ny][3] == 0)
                              for nx, ny in nbrs)
                if not is_edge or not outline.get("enabled", True):
                    continue
                edge_total += 1
                if outline.get("selective"):
                    inner = [px[nx, ny] for nx, ny in nbrs
                             if 0 <= nx < w and 0 <= ny < h and px[nx, ny][3] > 0]
                    ok = not inner or _lum(rgb) <= min(_lum(i) for i in inner) + 1
                else:
                    ok = rgb == outline_rgb
                if ok:
                    edge_ok += 1
                elif len(gaps) < SAMPLE:
                    gaps.append({"frame": fi, "x": x, "y": y, "color": _hex(rgb)})

    off_list = [
        {"color": _hex(c), "pixels": n, "nearest_palette": _nearest(c, pal)[0],
         "distance": _nearest(c, pal)[1],
         "first_at": {"frame": off_where[c][0], "x": off_where[c][1], "y": off_where[c][2]}}
        for c, n in off.most_common(16)
    ]
    coverage = round(edge_ok / edge_total, 3) if edge_total else 1.0
    issues = []
    if off:
        issues.append(f"{len(off)} off-palette color(s), {sum(off.values())} px")
    if semi_count:
        issues.append(f"{semi_count} semi-transparent px")
    if outline.get("enabled", True) and coverage < 0.95:
        issues.append(f"outline coverage {coverage:.0%} (< 95%)")
    if clipped:
        issues.append("opaque pixels touch the frame border (possible clipping)")
    return {
        "ok": not issues,
        "issues": issues,
        "palette": style_mod.pixel_palette(style)["name"],
        "colors_used": len(colors_used),
        "off_palette": off_list,
        "off_palette_colors": len(off),
        "semi_transparent": {"count": semi_count, "samples": semi},
        "outline": {
            "rule": "selective (edge darker than interior)" if outline.get("selective")
            else f"solid {_hex(outline_rgb)}",
            "enabled": outline.get("enabled", True),
            "edge_pixels": edge_total,
            "coverage": coverage,
            "gaps_sample": gaps,
        },
        "border_touching_sample": clipped,
    }
