"""Image module operations. Pure Python on top of Project; the MCP server wraps these."""

from __future__ import annotations

import hashlib
import io
import json
import math
import random
from typing import Any

from PIL import Image

from .. import style as style_mod
from ..project import AssetEntry, Project
from ..util import KilnError, NotFoundError, validate_name, write_json, atomic_write_bytes, revise_source
from . import analysis, preview
from .render import (
    FORMATS, Rendered, check_dims, from_strip, png_bytes, render, render_grid, render_svg,
    to_strip,
)
from .sandbox import run_pillow_script

SPRITE_TYPES = ("sprite", "ui")
SHEET_TYPES = ("sprite", "ui", "tile")
LAYOUTS = ("row", "column", "grid", "pack")


# ---- loading frames back from a committed asset ------------------------------------

def _open(p: Project, rel: str) -> Image.Image:
    with Image.open(p.abs(rel)) as im:
        return im.convert("RGBA").copy()


def load_frames(p: Project, e: AssetEntry) -> tuple[list[Image.Image], list[int], list[str]]:
    """(frames, durations_ms, frame_labels) for any image asset."""
    master = _open(p, e.master)
    d = e.dimensions
    if e.type in SPRITE_TYPES:
        n = d.get("frames", 1)
        frames = from_strip(master, d.get("width", master.width // n), n)
        durs = d.get("durations_ms") or [120] * n
        return frames, durs, [str(i) for i in range(n)]
    if e.type == "tile":
        ts = d["tile_size"]
        frames, labels = [], []
        for t in d["tiles"]:
            frames.append(master.crop((t["x"], t["y"], t["x"] + ts, t["y"] + ts)))
            labels.append(t["name"])
        return frames, [120] * len(frames), labels
    if e.type == "background":
        return [master], [120], ["composite"]
    raise KilnError(f"{e.id!r} is a {e.type}, not an image asset.")


def _image_entry(p: Project, asset_id: str) -> AssetEntry:
    e = p.get(asset_id)
    p.adopt_asset_style(e)
    if e.type not in ("sprite", "ui", "tile", "background"):
        raise KilnError(f"{asset_id!r} is a {e.type}, not an image asset.")
    return e


def _seed(seed: int | None) -> int:
    return seed if isinstance(seed, int) and not isinstance(seed, bool) else random.randrange(2**31)


def _palette(p: Project) -> list[str]:
    st = p.load_style()
    return style_mod.pixel_palette_colors(st) if style_mod.is_pixel_style(st) else []


# ---- previews ----------------------------------------------------------------------

def _extra_paths(asset_id: str) -> dict[str, str]:
    return {
        "gif": f"previews/{asset_id}.anim.gif",
        "strip": f"previews/{asset_id}.strip.png",
        "parallax_gif": f"previews/{asset_id}.parallax.gif",
    }


def build_previews(p: Project, asset_id: str, type: str, frames: list[Image.Image],
                   durations: list[int], labels: list[str],
                   bg_layers: list[tuple[str, Image.Image, float]] | None = None,
                   display_px: int = 128) -> tuple[bytes, dict[str, str]]:
    """Main preview PNG bytes (goes through commit) + derived extras written directly."""
    extras: dict[str, str] = {}
    xp = _extra_paths(asset_id)
    for k in xp.values():  # clear stale derived files
        if p.abs(k).exists():
            p.abs(k).unlink()
    if type == "tile":
        sheet = preview.tileset_sheet(list(zip(labels, frames)))
    elif type == "background":
        assert bg_layers is not None
        sheet = preview.background_sheet(frames[0], [(n, im) for n, im, _ in bg_layers])
        atomic_write_bytes(p.abs(xp["parallax_gif"]),
                           preview.parallax_gif([(im, f) for _, im, f in bg_layers]))
        extras["parallax_gif"] = xp["parallax_gif"]
    else:
        if not style_mod.is_pixel_style(p.load_style()):
            sheet = preview.smooth_sheet(frames, asset_id, display_px)
        else:
            sheet = preview.preview_sheet(frames, asset_id)
        if len(frames) > 1:
            atomic_write_bytes(p.abs(xp["gif"]), preview.animated_gif(frames, durations))
            atomic_write_bytes(p.abs(xp["strip"]), png_bytes(preview.frame_strip(frames)))
            extras.update(gif=xp["gif"], strip=xp["strip"])
    return png_bytes(sheet), extras


def _bg_layers_from_entry(p: Project, e: AssetEntry) -> list[tuple[str, Image.Image, float]]:
    out = []
    for meta in e.dimensions.get("layers", []):
        out.append((meta["name"], _open(p, meta["file"]), meta.get("parallax", 1.0)))
    return out


def sprite_preview(p: Project, asset_id: str, display_px: int | None = None,
                   image: bool = True) -> dict[str, Any]:
    if display_px is not None and not 16 <= display_px <= 1024:
        raise KilnError("display_px must be 16..1024.")
    e = _image_entry(p, asset_id)
    frames, durs, labels = load_frames(p, e)
    bg = _bg_layers_from_entry(p, e) if e.type == "background" else None
    data, extras = build_previews(p, e.id, e.type, frames, durs, labels, bg, display_px or 128)
    atomic_write_bytes(p.abs(e.preview), data)
    out = {"asset_id": e.id, "revision": e.current_revision, "preview": e.preview, **extras}
    if image:
        out["_png"] = data
    else:
        out["est_image_tokens"] = 0
    return out


# ---- sprite create / revise ----------------------------------------------------------

def _commit_sprite(p: Project, *, asset_id: str, type: str, r: Rendered, spec: dict,
                   seed: int, overwrite: bool, meta: dict, note: str = "") -> dict[str, Any]:
    labels = [str(i) for i in range(len(r.frames))]
    prev, extras = build_previews(p, asset_id, type, r.frames, r.durations, labels)
    e = p.commit_generation(
        asset_id=asset_id, type=type, spec=spec,
        master=png_bytes(to_strip(r.frames)), master_ext=".png",
        preview=prev, preview_ext=".png", seed=seed, overwrite=overwrite,
        dimensions={"width": r.width, "height": r.height, "frames": len(r.frames),
                    "durations_ms": r.durations, "layout": "horizontal_strip"},
        revision_note=note, **meta,
    )
    return _result(e, extras, frames=len(r.frames))


def _result(e: AssetEntry, extras: dict[str, str], **more) -> dict[str, Any]:
    return {"asset_id": e.id, "type": e.type, "revision": e.current_revision,
            "master": e.master, "preview": e.preview, **extras,
            "dimensions": {k: v for k, v in e.dimensions.items() if k != "tiles"}, **more}


def sprite_create(p: Project, *, asset_id: str, format: str, source: Any,
                  width: int | None = None, height: int | None = None, frames: int = 1,
                  seed: int | None = None, tags: list[str] | None = None, type: str = "sprite",
                  category: str = "", description: str = "", overwrite: bool = False
                  ) -> dict[str, Any]:
    validate_name(asset_id, "asset id")
    if type not in SPRITE_TYPES:
        raise KilnError(f"sprite_create type must be one of {list(SPRITE_TYPES)}.")
    if format not in FORMATS:
        raise KilnError(f"format must be one of {list(FORMATS)}.")
    if not overwrite and asset_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {asset_id!r} already exists; use sprite_revise or overwrite=true.")
    seed = _seed(seed)
    r = render(format, source, width=width, height=height, frames=frames, seed=seed,
               palette=_palette(p))
    spec = {"kind": "sprite", "format": format, "source": source, "width": r.width,
            "height": r.height, "frames": len(r.frames), "seed": seed, "note": "initial"}
    meta = dict(tags=tags, category=category, description=description)
    return _commit_sprite(p, asset_id=asset_id, type=type, r=r, spec=spec, seed=seed,
                          overwrite=overwrite, meta=meta, note="initial")


def sprite_revise(p: Project, asset_id: str, source: Any = None, note: str = "",
                  edits: Any = None) -> dict[str, Any]:
    """New revision of any image asset, same kind/format/size as its current spec."""
    e = _image_entry(p, asset_id)
    spec = json.loads(p.abs(e.source_spec).read_text())
    kind = spec.get("kind")
    stored = {"sprite": "source", "tileset": "tiles", "background": "layers"}.get(kind)
    patch = None
    if stored:
        source, patch = revise_source(spec.get(stored), source, edits)
    out = _revise_image(p, e, spec, kind, source, note)
    if patch:
        p.mark_revision(e.id, out["revision"], **patch)
    return out


def _revise_image(p: Project, e: AssetEntry, spec: dict, kind: str, source: Any, note: str
                  ) -> dict[str, Any]:
    meta = dict(tags=e.tags, category=e.category, description=e.description,
                license=e.license, notes=e.notes)
    if kind == "sprite":
        fmt = spec["format"]
        r = render(fmt, source, width=spec["width"], height=spec["height"],
                   frames=spec["frames"] if fmt == "pillow" else None, seed=spec["seed"],
                   palette=_palette(p))
        new_spec = {**spec, "source": source, "frames": len(r.frames), "note": note}
        return _commit_sprite(p, asset_id=e.id, type=e.type, r=r, spec=new_spec,
                              seed=spec["seed"], overwrite=True, meta=meta, note=note)
    if kind == "tileset":
        return tileset_create(p, asset_id=e.id, tile_size=spec["tile_size"], tiles=source,
                              seed=spec["seed"], overwrite=True, _meta=meta, _note=note)
    if kind == "background":
        return background_create(p, asset_id=e.id, layers=source, width=spec["width"],
                                 height=spec["height"], seed=spec["seed"], overwrite=True,
                                 _meta=meta, _note=note)
    raise KilnError(f"Don't know how to revise spec kind {kind!r}.")


# ---- palette check / compare ----------------------------------------------------------

def palette_check(p: Project, asset_id: str) -> dict[str, Any]:
    e = _image_entry(p, asset_id)
    style = p.load_style()
    if not style_mod.is_pixel_style(style):
        return {"asset_id": e.id, "revision": e.current_revision, "ok": True, "applicable": False,
                "note": "not applicable: style is not pixel"}
    frames, _, _ = load_frames(p, e)
    res = analysis.palette_check(frames, style, tiling=e.type == "tile")
    if e.type == "background":  # full-bleed art: outlines/border contact aren't meaningful
        res["outline"]["note"] = "not applicable to backgrounds"
        res["issues"] = [i for i in res["issues"] if "outline" not in i and "border" not in i]
        res["ok"] = not res["issues"]
    return {"asset_id": e.id, "revision": e.current_revision, **res}


def compare(p: Project, asset_ids: list[str]) -> dict[str, Any]:
    if not asset_ids:
        raise KilnError("compare needs at least one asset id.")
    items = []
    for aid in asset_ids:
        e = _image_entry(p, aid)
        frames, _, _ = load_frames(p, e)
        img = _open(p, e.master) if e.type == "tile" else frames[0]
        items.append((aid, img))
    sheet = preview.contact_sheet(items)
    key = "__".join(asset_ids)
    if len(key) > 80:
        key = key[:60] + "__" + hashlib.sha1(key.encode()).hexdigest()[:8]
    rel = f"previews/compare/{key}.png"
    data = png_bytes(sheet)
    atomic_write_bytes(p.abs(rel), data)
    return {"contact_sheet": rel, "assets": asset_ids, "_png": data}


# ---- tilesets -------------------------------------------------------------------------

def _render_tile(t: dict, ts: int, palette: dict | None, seed: int, style_pal: list[str]
                 ) -> Image.Image:
    if "rows" in t:
        pal = t.get("palette", palette)
        if not pal:
            raise KilnError(f"Tile {t.get('name')!r}: grid rows need a 'palette'.")
        img = render_grid({"palette": pal, "rows": t["rows"]}).frames[0]
    elif "svg" in t:
        img = render_svg(t["svg"], ts, ts).frames[0]
    elif "script" in t:
        img = run_pillow_script(t["script"], width=ts, height=ts, frames=1, seed=seed,
                                palette=style_pal)[0]
    else:
        raise KilnError(f"Tile {t.get('name')!r}: needs 'rows', 'svg' or 'script'.")
    if img.size != (ts, ts):
        raise KilnError(f"Tile {t.get('name')!r} is {img.width}x{img.height}, "
                        f"tile_size is {ts}.")
    return img


def tileset_create(p: Project, *, asset_id: str, tile_size: int, tiles: Any,
                   seed: int | None = None, tags: list[str] | None = None, category: str = "",
                   description: str = "", overwrite: bool = False,
                   _meta: dict | None = None, _note: str = "initial") -> dict[str, Any]:
    """tiles: {"palette": {...}, "columns": 4, "tiles": [{"name": "grass", "rows": [...]},
    {"name": "water", "svg": "<svg ...>"}, {"name": "dirt", "script": "..."}]} (or just the list)."""
    validate_name(asset_id, "asset id")
    check_dims(tile_size, tile_size)
    if isinstance(tiles, str):
        try:
            tiles = json.loads(tiles)
        except json.JSONDecodeError as exc:
            raise KilnError(f"tiles is not valid JSON: {exc}") from exc
    spec_tiles = tiles
    if isinstance(tiles, list):
        tiles = {"tiles": tiles}
    if not isinstance(tiles, dict) or not isinstance(tiles.get("tiles"), list) or not tiles["tiles"]:
        raise KilnError("tiles must be a non-empty list, or an object with a 'tiles' list.")
    if not overwrite and asset_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {asset_id!r} already exists; use sprite_revise or overwrite=true.")
    seed = _seed(seed)
    style_pal = _palette(p)
    names, imgs = [], []
    for i, t in enumerate(tiles["tiles"]):
        if not isinstance(t, dict):
            raise KilnError(f"Tile {i} must be an object.")
        name = validate_name(t.get("name", f"tile_{i}"), "tile name")
        if name in names:
            raise KilnError(f"Duplicate tile name {name!r}.")
        names.append(name)
        imgs.append(_render_tile(t, tile_size, tiles.get("palette"), seed + i, style_pal))
    cols = int(tiles.get("columns") or math.ceil(math.sqrt(len(imgs))))
    rows = math.ceil(len(imgs) / cols)
    sheet = Image.new("RGBA", (cols * tile_size, rows * tile_size), (0, 0, 0, 0))
    tmeta = []
    for i, (n, im) in enumerate(zip(names, imgs)):
        x, y = (i % cols) * tile_size, (i // cols) * tile_size
        sheet.paste(im, (x, y))
        tmeta.append({"name": n, "index": i, "x": x, "y": y})
    prev, extras = build_previews(p, asset_id, "tile", imgs, [120] * len(imgs), names)
    spec = {"kind": "tileset", "tile_size": tile_size, "tiles": spec_tiles, "seed": seed,
            "note": _note}
    meta = _meta or dict(tags=tags, category=category, description=description)
    e = p.commit_generation(
        asset_id=asset_id, type="tile", spec=spec, master=png_bytes(sheet), master_ext=".png",
        preview=prev, preview_ext=".png", seed=seed, overwrite=overwrite,
        dimensions={"width": sheet.width, "height": sheet.height, "tile_size": tile_size,
                    "columns": cols, "rows": rows, "count": len(imgs), "tiles": tmeta},
        revision_note=_note, **meta,
    )
    return _result(e, extras, tiles=names)


# ---- backgrounds ------------------------------------------------------------------------

def background_create(p: Project, *, asset_id: str, layers: Any, width: int | None = None,
                      height: int | None = None, seed: int | None = None,
                      tags: list[str] | None = None, category: str = "", description: str = "",
                      overwrite: bool = False, _meta: dict | None = None,
                      _note: str = "initial") -> dict[str, Any]:
    """layers (back to front): [{"name": "sky", "format": "svg"|"grid"|"pillow",
    "source": ..., "parallax": 0.2}, ...]. Each layer is exported as its own PNG."""
    validate_name(asset_id, "asset id")
    if isinstance(layers, str):
        try:
            layers = json.loads(layers)
        except json.JSONDecodeError as exc:
            raise KilnError(f"layers is not valid JSON: {exc}") from exc
    if not isinstance(layers, list) or not layers:
        raise KilnError("layers must be a non-empty list of layer objects.")
    if not overwrite and asset_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {asset_id!r} already exists; use sprite_revise or overwrite=true.")
    seed = _seed(seed)
    style_pal = _palette(p)
    rendered: list[tuple[str, Image.Image, float]] = []
    for i, L in enumerate(layers):
        if not isinstance(L, dict) or "source" not in L:
            raise KilnError(f"Layer {i} must be an object with 'source' (and 'format', 'name').")
        name = validate_name(L.get("name", f"layer_{i}"), "layer name")
        if any(n == name for n, _, _ in rendered):
            raise KilnError(f"Duplicate layer name {name!r}.")
        fmt = L.get("format", "svg")
        r = render(fmt, L["source"], width=width, height=height, frames=1, seed=seed + i,
                   palette=style_pal)
        width, height = width or r.width, height or r.height
        par = L.get("parallax", 1.0)
        if not isinstance(par, (int, float)) or not 0 <= par <= 4:
            raise KilnError(f"Layer {name!r}: parallax must be a number 0..4.")
        rendered.append((name, r.frames[0], float(par)))
    comp = Image.new("RGBA", rendered[0][1].size, (0, 0, 0, 0))
    for _, im, _ in rendered:
        comp = Image.alpha_composite(comp, im)
    parts = {f"{i:02d}_{n}.png": png_bytes(im) for i, (n, im, _) in enumerate(rendered)}
    prev, extras = build_previews(p, asset_id, "background", [comp], [120], ["composite"],
                                  rendered)
    spec = {"kind": "background", "width": width, "height": height, "layers": layers,
            "seed": seed, "note": _note}
    meta = _meta or dict(tags=tags, category=category, description=description)
    folder = p.parts_dir("background", asset_id)
    layer_meta = [{"name": n, "index": i, "parallax": f,
                   "file": p.rel(folder / f"{i:02d}_{n}.png")}
                  for i, (n, _, f) in enumerate(rendered)]
    e = p.commit_generation(
        asset_id=asset_id, type="background", spec=spec, master=png_bytes(comp),
        master_ext=".png", preview=prev, preview_ext=".png", seed=seed, overwrite=overwrite,
        parts=parts, dimensions={"width": width, "height": height, "layers": layer_meta},
        revision_note=_note, **meta,
    )
    return _result(e, extras, layers=[m["file"] for m in layer_meta])


# ---- spritesheet export ------------------------------------------------------------------

def _pack(sizes: list[tuple[int, int]], layout: str, pad: int) -> tuple[list[tuple[int, int]], int, int]:
    n = len(sizes)
    pos: list[tuple[int, int]] = [(0, 0)] * n
    if layout == "row":
        x = pad
        for i, (w, h) in enumerate(sizes):
            pos[i] = (x, pad)
            x += w + pad
        return pos, x, max(h for _, h in sizes) + 2 * pad
    if layout == "column":
        y = pad
        for i, (w, h) in enumerate(sizes):
            pos[i] = (pad, y)
            y += h + pad
        return pos, max(w for w, _ in sizes) + 2 * pad, y
    if layout == "grid":
        cw, ch = max(w for w, _ in sizes), max(h for _, h in sizes)
        cols = math.ceil(math.sqrt(n))
        for i in range(n):
            pos[i] = (pad + (i % cols) * (cw + pad), pad + (i // cols) * (ch + pad))
        rows = math.ceil(n / cols)
        return pos, pad + cols * (cw + pad), pad + rows * (ch + pad)
    # shelf pack: tallest first, rows up to ~sqrt(total area) wide
    area = sum((w + pad) * (h + pad) for w, h in sizes)
    max_w = max(max(w for w, _ in sizes) + 2 * pad, int(math.sqrt(area) * 1.2))
    order = sorted(range(n), key=lambda i: (-sizes[i][1], -sizes[i][0]))
    x = y = pad
    shelf_h = 0
    W = 0
    for i in order:
        w, h = sizes[i]
        if x + w + pad > max_w and x > pad:
            x, y = pad, y + shelf_h + pad
            shelf_h = 0
        pos[i] = (x, y)
        x += w + pad
        shelf_h = max(shelf_h, h)
        W = max(W, x)
    return pos, W, y + shelf_h + pad


def spritesheet_export(p: Project, *, asset_ids: list[str] | None = None, tag: str | None = None,
                       layout: str = "pack", padding: int = 1, name: str | None = None
                       ) -> dict[str, Any]:
    if layout not in LAYOUTS:
        raise KilnError(f"layout must be one of {list(LAYOUTS)}.")
    if not isinstance(padding, int) or not 0 <= padding <= 64:
        raise KilnError("padding must be an integer 0..64.")
    if bool(asset_ids) == bool(tag):
        raise KilnError("Pass exactly one of asset_ids or tag.")
    if tag:
        entries = [e for e in p.list_assets(f"tag:{tag}") if e.type in SHEET_TYPES]
        if not entries:
            raise NotFoundError(f"No sprite/ui/tile assets tagged {tag!r}.")
    else:
        entries = [p.get(a) for a in asset_ids or []]
        for e in entries:
            if e.type not in SHEET_TYPES:
                raise KilnError(f"{e.id!r} is a {e.type}; spritesheets take {list(SHEET_TYPES)}.")
    name = validate_name(name or (f"sheet_{tag}" if tag else "spritesheet"), "sheet name")

    cells: list[tuple[str, str, Image.Image, int]] = []
    animations: dict[str, list[str]] = {}
    for e in entries:
        frames, durs, labels = load_frames(p, e)
        keys = []
        for fr, d, lab in zip(frames, durs, labels):
            key = e.id if len(frames) == 1 else f"{e.id}_{lab}"
            cells.append((key, e.id, fr, d))
            keys.append(key)
        animations[e.id] = keys
    seen = set()
    for key, *_ in cells:
        if key in seen:
            raise KilnError(f"Frame name collision {key!r} in sheet; rename an asset.")
        seen.add(key)

    pos, W, H = _pack([c[2].size for c in cells], layout, padding)
    sheet = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    frames_json = {}
    for (key, src, img, dur), (x, y) in zip(cells, pos):
        sheet.paste(img, (x, y))
        frames_json[key] = {"frame": {"x": x, "y": y, "w": img.width, "h": img.height},
                            "duration": dur, "source": src}
    img_rel, json_rel = f"exports/{name}.png", f"exports/{name}.json"
    atlas = {
        "frames": frames_json,
        "animations": animations,
        "meta": {"app": "kiln", "image": f"{name}.png", "format": "RGBA8888",
                 "size": {"w": W, "h": H}, "scale": 1, "layout": layout, "padding": padding,
                 "assets": {e.id: e.current_revision for e in entries}},
    }
    atomic_write_bytes(p.abs(img_rel), png_bytes(sheet))
    write_json(p.abs(json_rel), atlas)
    return {"sheet": img_rel, "atlas": json_rel, "size": [W, H], "frames": len(cells),
            "assets": [e.id for e in entries]}
