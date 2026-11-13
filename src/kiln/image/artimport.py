"""Import non-pixel artwork (illustrations, photos, wallpapers): matte, trim, de-fringe, outline, resize.

Smooth (Lanczos) processing only; pixel styles use sprite_from_image instead. Background removal is
a colour-distance flood fill from the edges with a soft edge, not a learned matte: it works on flat
or gently shaded backgrounds and will miss busy ones or holes enclosed by the subject.
"""

from __future__ import annotations

import hashlib
from typing import Any

import numpy as np
from PIL import Image

from ..util import KilnError

STEPS = ("remove_bg", "trim", "defringe", "outline")
SMART_TYPES = {"sprite", "ui"}  # steps default on for these; off for wallpaper/background/tile/texture


def default_steps(type: str) -> dict[str, bool]:
    on = type in SMART_TYPES
    return {"remove_bg": on, "trim": on, "defringe": on, "outline": False}


def sha256_file(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def remove_background(im: Image.Image, color: tuple[int, int, int] | None = None,
                      tolerance: int = 24, feather: float = 1.0) -> tuple[Image.Image, dict[str, Any]]:
    """Flood fill from the border over pixels within `tolerance` (RGB distance) of the background
    colour (given, else the median of the four corners). Soft edge: alpha ramps over a 1-px band."""
    from scipy import ndimage

    rgba = np.asarray(im.convert("RGBA")).astype(np.float32)
    rgb, a0 = rgba[..., :3], rgba[..., 3]
    if color is None:
        h, w = rgb.shape[:2]
        corners = np.stack([rgb[0, 0], rgb[0, w - 1], rgb[h - 1, 0], rgb[h - 1, w - 1]])
        color = tuple(int(v) for v in np.median(corners, axis=0))
    dist = np.sqrt(((rgb - np.array(color, np.float32)) ** 2).sum(-1))
    near = (dist <= tolerance) | (a0 < 8)
    lab, _ = ndimage.label(near)
    border = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    bg = np.isin(lab, border[border > 0])
    if not bg.any():
        return im.convert("RGBA"), {"bg_color": list(color), "removed_px": 0}
    # soft edge: blur the subject mask; subject interior stays fully opaque
    keep = (~bg).astype(np.float32)
    if feather > 0:
        keep = ndimage.gaussian_filter(keep, feather)
        keep[ndimage.binary_erosion(~bg, iterations=max(1, int(round(feather))))] = 1.0
        keep[bg & (keep < 0.02)] = 0.0
    out = rgba.copy()
    out[..., 3] = np.minimum(out[..., 3], keep * 255)
    return Image.fromarray(out.astype(np.uint8), "RGBA"), {
        "bg_color": list(color), "removed_px": int(bg.sum())}


def trim_to_content(im: Image.Image, padding: int = 0, alpha_min: int = 8) -> tuple[Image.Image, list[int]]:
    a = np.asarray(im.convert("RGBA"))[..., 3]
    ys, xs = np.nonzero(a >= alpha_min)
    if not len(xs):
        raise KilnError("Nothing left after background removal (image is fully transparent); "
                        "raise tolerance less, or pass bg_color.")
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    box = [int(x0), int(y0), int(x1), int(y1)]
    cropped = im.convert("RGBA").crop(box)
    if padding > 0:
        canvas = Image.new("RGBA", (cropped.width + 2 * padding, cropped.height + 2 * padding), (0, 0, 0, 0))
        canvas.paste(cropped, (padding, padding))
        cropped = canvas
    return cropped, box


def defringe(im: Image.Image, feather: float = 0.6) -> Image.Image:
    """Replace colour of semi-transparent edge pixels with the nearest opaque colour (no bg halo),
    then lightly soften alpha. Never quantises or pixelates."""
    from scipy import ndimage

    arr = np.asarray(im.convert("RGBA")).astype(np.float32)
    a = arr[..., 3]
    solid = a >= 250
    if solid.any() and (~solid & (a > 0)).any():
        idx = ndimage.distance_transform_edt(~solid, return_distances=False, return_indices=True)
        arr[..., :3] = arr[idx[0], idx[1], :3]
        arr[..., :3] = np.where((a > 0)[..., None], arr[..., :3], np.asarray(im.convert("RGBA"))[..., :3])
    if feather > 0:
        arr[..., 3] = ndimage.gaussian_filter(a, feather)
        arr[..., 3] = np.where(a == 0, 0, np.maximum(arr[..., 3], 0))
        arr[..., 3] = np.where(a >= 250, np.maximum(arr[..., 3], 250), arr[..., 3])
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGBA")


def add_outline(im: Image.Image, width_px: float, color: str) -> Image.Image:
    """Outer outline of the alpha silhouette, `width_px` wide, in `color` (smooth edge)."""
    from scipy import ndimage

    n = max(1, int(round(width_px)))
    pad = n + 1
    base = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
    base.paste(im.convert("RGBA"), (pad, pad))
    a = np.asarray(base)[..., 3].astype(np.float32) / 255
    d = ndimage.distance_transform_edt(a < 0.5)
    ring = np.clip(width_px + 0.5 - d, 0, 1) * (a < 0.5)
    rgb = tuple(int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    line = np.zeros(a.shape + (4,), np.uint8)
    line[..., :3] = rgb
    line[..., 3] = (ring * 255).astype(np.uint8)
    out = Image.alpha_composite(Image.fromarray(line, "RGBA"), base)
    return out


def fit_size(w: int, h: int, max_size: int | None, multiple_of: int = 1,
             longest: int | None = None) -> tuple[int, int]:
    s = 1.0
    if longest:
        s = longest / max(w, h)
    if max_size and max(w, h) * s > max_size:
        s = max_size / max(w, h)
    m = max(1, multiple_of)
    return max(m, int(round(w * s / m)) * m), max(m, int(round(h * s / m)) * m)


def profile_sizes(profiles: dict[str, dict], w: int, h: int) -> dict[str, Any]:
    """What each export profile needs for a w x h master: per-scale sizes (master = highest scale)."""
    out: dict[str, Any] = {}
    for name, prof in profiles.items():
        img, tex = prof.get("image", {}), prof.get("texture", {})
        scales = img.get("scales") or list((img.get("densities") or {}).values()) or [1]
        top = max(scales)
        out[name] = {"scales": {str(s): [max(1, round(w * s / top)), max(1, round(h * s / top))]
                                for s in sorted(scales)},
                     "max_size": tex.get("max_size"), "multiple_of": tex.get("multiple_of", 1),
                     "power_of_two": bool(tex.get("power_of_two"))}
    return out


def resize_smooth(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    if im.size == size:
        return im
    # premultiply so transparent edges don't bleed dark halos
    rgba = im.convert("RGBA")
    arr = np.asarray(rgba).astype(np.float32)
    arr[..., :3] *= arr[..., 3:4] / 255
    pm = Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGBA").resize(size, Image.LANCZOS)
    o = np.asarray(pm).astype(np.float32)
    al = o[..., 3:4]
    o[..., :3] = np.where(al > 0, o[..., :3] * 255 / np.maximum(al, 1), 0)
    out = Image.fromarray(o.clip(0, 255).astype(np.uint8), "RGBA")
    return out if im.mode == "RGBA" else out.convert(im.mode)
