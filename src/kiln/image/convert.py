"""Turn any picture (a Gemini image, a photo, a rendered frame) into a clean pixel-art sprite.

Pipeline: remove the background, crop to the subject, downscale to the target pixel grid,
snap every pixel to the project palette, draw the style's outline, then commit through the
normal `grid` sprite path so the result is revisable like any hand-built sprite.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from .. import style as style_mod
from ..project import Project
from ..util import KilnError
from . import ops
from .render import parse_color

MAX_SIDE = 2048
MAGIC = (255, 0, 255)
LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def _load(p: Project, image: str) -> Image.Image:
    """`image` is an image asset id, or a path inside the project folder (e.g. library/inbox/x.png)."""
    manifest = p.load_manifest()["assets"]
    if image in manifest:
        e = p.get(image)
        if e.type not in ("sprite", "ui", "tile", "background", "texture"):
            raise KilnError(f"{image!r} is a {e.type}, not an image asset.")
        src = p.abs(e.master)
    else:
        src = Path(image)
        src = (src if src.is_absolute() else p.root / src).resolve()
        if p.root.resolve() not in src.parents:
            raise KilnError("image must be an asset id or a file inside the project folder.")
        if not src.is_file():
            raise KilnError(f"No such file: {image}")
    try:
        with Image.open(src) as im:
            im.load()
            out = im.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise KilnError(f"{image!r} isn't a readable image: {exc}") from exc
    if max(out.size) > MAX_SIDE:
        out.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    return out


def _remove_background(im: Image.Image, mode: str, tolerance: int) -> tuple[Image.Image, bool]:
    """mode: auto | off | #rrggbb. auto keeps an existing alpha channel, else floods in from the
    border over pixels close to the border color."""
    a = np.asarray(im)[:, :, 3]
    if mode == "off":
        return im, False
    if mode == "auto" and (a < 250).any():
        return im, False
    rgb = im.convert("RGB")
    w, h = rgb.size
    if mode == "auto":
        border = np.concatenate([np.asarray(rgb)[0], np.asarray(rgb)[-1],
                                 np.asarray(rgb)[:, 0], np.asarray(rgb)[:, -1]])
        if border.std(axis=0).max() > 40:  # no plain backdrop to remove
            return im, False
        seed_color = tuple(int(x) for x in np.median(border, axis=0))
    else:
        seed_color = parse_color(mode)[:3]
    work = rgb.copy()
    pts = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
    d = np.asarray(work).astype(int)
    for x, y in pts:
        if tuple(work.getpixel((x, y))) != MAGIC and \
                sum(abs(int(c) - s) for c, s in zip(work.getpixel((x, y)), seed_color)) <= tolerance * 3:
            ImageDraw.floodfill(work, (x, y), MAGIC, thresh=tolerance)
    cleared = (np.asarray(work) == np.array(MAGIC)).all(axis=2)
    out = np.asarray(im).copy()
    out[cleared, 3] = 0
    return Image.fromarray(out, "RGBA"), bool(cleared.any())


def _snap(rgb: np.ndarray, pal: np.ndarray) -> np.ndarray:
    """Index of the nearest palette color per pixel (redmean-weighted RGB distance)."""
    px = rgb.astype(np.float64)[:, :, None, :]
    pc = pal.astype(np.float64)[None, None, :, :]
    rm = (px[..., 0] + pc[..., 0]) / 2
    dr, dg, db = (px - pc)[..., 0], (px - pc)[..., 1], (px - pc)[..., 2]
    dist = (2 + rm / 256) * dr ** 2 + 4 * dg ** 2 + (2 + (255 - rm) / 256) * db ** 2
    return dist.argmin(axis=2)


def sprite_from_image(p: Project, *, asset_id: str, image: str, width: int, height: int | None = None,
                      background: str = "auto", tolerance: int = 24, align: str = "bottom",
                      alpha_threshold: int = 128, outline: bool | None = None,
                      tags: list[str] | None = None, type: str = "sprite", category: str = "",
                      description: str = "", overwrite: bool = False) -> dict[str, Any]:
    if not (8 <= width <= 256) or (height is not None and not (8 <= height <= 256)):
        raise KilnError("width and height must be between 8 and 256 pixels.")
    if align not in ("bottom", "center"):
        raise KilnError("align must be 'bottom' or 'center'.")
    style = p.load_style()
    if not style_mod.is_pixel_style(style):
        raise KilnError("sprite_from_image snaps to a pixel palette; not applicable: style is not pixel.")
    colors = style_mod.pixel_palette_colors(style)
    pal = np.array([parse_color(c)[:3] for c in colors], dtype=np.uint8)
    ol = style_mod.outline_rules(style)
    want_outline = (ol.get("enabled", False) if outline is None else outline)
    ol_idx = int(np.argmin(pal.astype(int) @ np.array([299, 587, 114])))  # darkest palette color

    im, removed = _remove_background(_load(p, image), background, tolerance)
    bbox = im.getchannel("A").point(lambda v: 255 if v >= alpha_threshold else 0).getbbox()
    if bbox is None:
        raise KilnError("Nothing left of the picture after background removal; try background='off'.")
    im = im.crop(bbox)

    pad = 2 if want_outline else 1   # outline pixel + a clear border, so nothing touches the frame edge
    height = height or max(8, round(width * im.height / im.width))
    box_w, box_h = width - 2 * pad, height - 2 * pad
    scale = min(box_w / im.width, box_h / im.height)
    new = (max(1, round(im.width * scale)), max(1, round(im.height * scale)))
    small = im.convert("RGBa").resize(new, Image.BOX).convert("RGBA")  # premultiplied: no dark fringes
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    x = (width - new[0]) // 2
    y = height - pad - new[1] if align == "bottom" else (height - new[1]) // 2
    canvas.paste(small, (x, y))

    arr = np.asarray(canvas)
    opaque = arr[:, :, 3] >= alpha_threshold
    idx = _snap(arr[:, :, :3], pal)
    grid = np.where(opaque, idx, -1)
    if want_outline:
        edge = np.zeros_like(opaque)
        edge[1:, :] |= opaque[:-1, :]; edge[:-1, :] |= opaque[1:, :]
        edge[:, 1:] |= opaque[:, :-1]; edge[:, :-1] |= opaque[:, 1:]
        grid = np.where(~opaque & edge, ol_idx, grid)

    used = sorted({int(v) for v in np.unique(grid) if v >= 0})
    letters = {i: LETTERS[n] for n, i in enumerate(used)}
    rows = ["".join("." if v < 0 else letters[int(v)] for v in row) for row in grid]
    source = {"palette": {letters[i]: colors[i] for i in used}, "rows": rows}
    r = ops.sprite_create(p, asset_id=asset_id, format="grid", source=source, tags=tags, type=type,
                          category=category, overwrite=overwrite,
                          description=description or f"Pixel-art conversion of {image}.")
    return {**r, "colors_used": len(used), "background_removed": removed,
            "outline": want_outline, "converted_from": image}
