"""reference_compare: put a reference image beside the closest render of an asset (mask IoU)."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from . import review as review_mod
from .image import ops as img_ops
from .model3d import blender, ops as m3d
from .project import Project
from .util import KilnError, atomic_write_bytes

VIEWS = ["front", "right", "back", "left", "three_quarter", "three_quarter_left", "top"]
N = 64  # mask grid


def load_reference(p: Project, ref: str) -> Image.Image:
    """An image asset id, or a path to an image file (absolute, or relative to the project)."""
    path = Path(ref)
    if not path.is_absolute():
        path = p.root / ref
    if path.is_file():
        try:
            with Image.open(path) as im:
                return im.convert("RGBA")
        except OSError as exc:
            raise KilnError(f"Cannot read reference image {ref!r}: {exc}") from None
    try:
        e = img_ops._image_entry(p, ref)
    except KilnError:
        raise KilnError(f"reference {ref!r} is neither an image file nor an image asset.") from None
    with Image.open(p.abs(e.master)) as im:
        return _first_frame(im.convert("RGBA"), e.dimensions)


def _first_frame(im: Image.Image, dims: dict) -> Image.Image:
    w, h = dims.get("width"), dims.get("height")
    return im.crop((0, 0, w, h)) if w and h and dims.get("frames", 1) > 1 else im


def mask(im: Image.Image) -> Image.Image:
    """Binary 'L' mask (255 = subject): alpha if the image has any transparency, else the pixels
    that differ from the corner background color."""
    im = im.convert("RGBA")
    alpha = im.getchannel("A")
    if alpha.getextrema()[0] < 250:
        return alpha.point(lambda v: 255 if v >= 128 else 0)
    rgb = im.convert("RGB")
    w, h = rgb.size
    corners = [rgb.getpixel(c) for c in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    bg = max(set(corners), key=corners.count)
    d = ImageChops.difference(rgb, Image.new("RGB", rgb.size, bg)).convert("L")
    return d.point(lambda v: 255 if v > 24 else 0)


def normalize(m: Image.Image) -> Image.Image | None:
    """Crop to the bbox, scale to fit an N x N grid keeping aspect, center. None if empty."""
    box = m.getbbox()
    if box is None:
        return None
    c = m.crop(box)
    s = (N - 2) / max(c.size)
    c = c.resize((max(1, round(c.width * s)), max(1, round(c.height * s))), Image.Resampling.BILINEAR)
    out = Image.new("L", (N, N), 0)
    out.paste(c, ((N - c.width) // 2, (N - c.height) // 2))
    return out.point(lambda v: 255 if v >= 128 else 0)


def iou(a: Image.Image, b: Image.Image) -> float:
    """Silhouette IoU of two masks after bbox normalisation (0 when either is empty)."""
    na, nb = normalize(a), normalize(b)
    if na is None or nb is None:
        return 0.0
    inter = ImageChops.multiply(na, nb).point(lambda v: 255 if v else 0).histogram()[255]
    union = ImageChops.lighter(na, nb).histogram()[255]
    return round(inter / union, 4) if union else 0.0


def best_match(ref: Image.Image, candidates: list[tuple[str, Image.Image]]) -> tuple[str, float, list]:
    rm = mask(ref)
    scores = [(name, iou(rm, mask(im))) for name, im in candidates]
    best = max(scores, key=lambda s: s[1])
    return best[0], best[1], scores


def side_by_side(ref: Image.Image, match: Image.Image, tile: int, title: str) -> bytes:
    """Reference left, match right, each fitted into a tile x tile cell on a neutral background."""
    pad, head = 6, 20
    sheet = Image.new("RGB", (tile * 2 + pad * 3, tile + head + pad * 2), (44, 44, 52))
    d = ImageDraw.Draw(sheet)
    for i, (label, im) in enumerate((("reference", ref), (title, match))):
        im = im.convert("RGBA")
        s = tile / max(im.size)
        im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))),
                       Image.Resampling.LANCZOS if s < 1 else Image.Resampling.NEAREST)
        cell = Image.new("RGBA", (tile, tile), (92, 94, 102, 255))
        cell.alpha_composite(im, ((tile - im.width) // 2, (tile - im.height) // 2))
        x = pad + i * (tile + pad)
        sheet.paste(cell.convert("RGB"), (x, head + pad))
        d.text((x, 4), label, fill=(235, 235, 235))
    buf = io.BytesIO()
    sheet.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def reference_compare(p: Project, reference: str, asset_id: str, tile: int = 192,
                      image: bool = True, worker: str = "auto") -> dict:
    if not 48 <= tile <= 512:
        raise KilnError("tile must be 48..512.")
    e = p.get(asset_id)
    ref = load_reference(p, reference)
    out: dict = {"asset_id": e.id, "reference": reference}
    if e.type == "model":
        rv = review_mod.resolve(views=list(VIEWS), render="clay", tile=tile)
        spec = m3d._spec(p, e)
        w = blender.pick_worker(p, worker, "preview") if worker not in ("auto", None) else None
        job_dir = blender.new_job_dir()
        try:
            shutil.copy2(p.abs(e.master), job_dir / "input.blend")
            job = {**m3d._base_job(p, spec["category"], spec["seed"], m3d._tier(spec)), "mode": "open",
                   "blend_in": "input.blend", "check": False,
                   "preview": m3d._preview_cfg("workbench", 256, rv)}
            res = m3d._run(p, job, job_dir, w)
            files = res["preview"]["frames"]["solid"]
            cands = []
            for name, f in zip(VIEWS, files):
                with Image.open(job_dir / f) as im:
                    cands.append((name, im.convert("RGBA")))
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)
    else:
        if e.type not in ("sprite", "ui", "tile", "background"):
            raise KilnError(f"{asset_id!r} is a {e.type}; use a model or image asset.")
        with Image.open(p.abs(e.master)) as im:
            cands = [("preview", _first_frame(im.convert("RGBA"), e.dimensions))]
    view, score, scores = best_match(ref, cands)
    match = dict(cands)[view]
    data = side_by_side(ref, match, tile, f"{e.id} ({view})")
    rel = f"previews/{e.id}.refcompare.png"
    atomic_write_bytes(p.abs(rel), data)
    out.update({"preview": rel, "view": view, "silhouette_iou": score,
                "view_scores": {n: s for n, s in scores},
                "note": "Left: reference. Right: closest render. IoU of bbox-normalised masks, 1 = identical.",
                "est_image_tokens": review_mod.png_tokens(data) if image else 0})
    if image:
        out["_png"] = data
    return out
