"""2D cutout rigs: image parts with pivots and parent links, keyframed animations, Pillow rendering.

A rig is stored as an animation asset (spec kind "rig_2d") whose master is the rig JSON; every
revision keeps the full spec in history. Parts reference image assets by id (PNG masters).

rig = {"fps": 12, "parts": [{"name", "asset", "parent"?, "pivot"?: [x, y] px in the part image
(default centre), "offset"?: [x, y] pivot position relative to the parent's pivot (root: canvas
origin), "z"?: int}], "animations": {name: {"duration": s, "loop"?: bool, "tracks": {part:
{"rotation"|"translation"|"scale"|"visible": [{"t": s, "v": value, "ease"?: name}]}}}}}
rotation is degrees (clockwise, y down), translation px, scale [sx, sy] (or a number).
"""

from __future__ import annotations

import io
import math
from typing import Any

from PIL import Image

from .project import AssetEntry, Project
from .util import KilnError, validate_name

CHANNELS = ("rotation", "translation", "scale", "visible")
EASES = {
    "linear": lambda u: u,
    "step": lambda u: 0.0,
    "ease_in": lambda u: u * u,
    "ease_out": lambda u: 1 - (1 - u) ** 2,
    "ease_in_out": lambda u: u * u * (3 - 2 * u),
}
REST = {"rotation": 0.0, "translation": [0.0, 0.0], "scale": [1.0, 1.0], "visible": True}
MAX_FRAMES = 240


def _pair(v: Any, what: str, scalar_ok: bool = False) -> list[float]:
    if scalar_ok and isinstance(v, (int, float)) and not isinstance(v, bool):
        return [float(v), float(v)]
    if (not isinstance(v, (list, tuple)) or len(v) != 2
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)):
        raise KilnError(f"{what} must be [x, y].")
    return [float(v[0]), float(v[1])]


def normalize(rig: dict[str, Any]) -> dict[str, Any]:
    """Validate and fill defaults; returns a new dict (parts without pivot keep pivot None = centre)."""
    if not isinstance(rig, dict):
        raise KilnError("rig must be an object.")
    fps = rig.get("fps", 12)
    if not isinstance(fps, (int, float)) or not 1 <= fps <= 120:
        raise KilnError("fps must be 1..120.")
    parts = rig.get("parts")
    if not isinstance(parts, list) or not parts:
        raise KilnError("parts must be a non-empty list.")
    out_parts, names = [], set()
    for d in parts:
        if not isinstance(d, dict):
            raise KilnError("each part must be an object.")
        n = validate_name(d.get("name", ""), "part name")
        if n in names:
            raise KilnError(f"Duplicate part {n!r}.")
        names.add(n)
        if not d.get("asset"):
            raise KilnError(f"Part {n!r} needs an image asset id.")
        out_parts.append({"name": n, "asset": d["asset"], "parent": d.get("parent"),
                          "pivot": _pair(d["pivot"], f"{n}.pivot") if d.get("pivot") is not None else None,
                          "offset": _pair(d.get("offset", [0, 0]), f"{n}.offset"), "z": int(d.get("z", 0))})
    for d in out_parts:
        if d["parent"] is not None and d["parent"] not in names:
            raise KilnError(f"Part {d['name']!r}: unknown parent {d['parent']!r}.")
    by = {d["name"]: d for d in out_parts}
    for d in out_parts:  # cycle check
        seen, c = set(), d
        while c["parent"] is not None:
            if c["name"] in seen:
                raise KilnError(f"Parent cycle at {c['name']!r}.")
            seen.add(c["name"])
            c = by[c["parent"]]
    anims = rig.get("animations") or {}
    if not isinstance(anims, dict) or not anims:
        raise KilnError("animations must be an object with at least one animation.")
    out_anims = {}
    for an, a in anims.items():
        validate_name(an, "animation name")
        dur = a.get("duration") if isinstance(a, dict) else None
        if not isinstance(dur, (int, float)) or dur <= 0 or dur * fps > MAX_FRAMES:
            raise KilnError(f"Animation {an!r}: duration must be > 0 and at most {MAX_FRAMES} frames.")
        tracks = {}
        for pn, chans in (a.get("tracks") or {}).items():
            if pn not in names:
                raise KilnError(f"Animation {an!r}: unknown part {pn!r}.")
            tracks[pn] = {}
            for ch, keys in chans.items():
                if ch not in CHANNELS:
                    raise KilnError(f"Animation {an!r}: channel must be one of {list(CHANNELS)}.")
                if not isinstance(keys, list) or not keys:
                    raise KilnError(f"{an}.{pn}.{ch} needs at least one keyframe.")
                ks = []
                for k in keys:
                    ease = k.get("ease", "linear")
                    if ease not in EASES:
                        raise KilnError(f"ease must be one of {list(EASES)}.")
                    t = k.get("t")
                    if not isinstance(t, (int, float)) or not 0 <= t <= dur:
                        raise KilnError(f"{an}.{pn}.{ch}: key time must be within 0..{dur}.")
                    v = k.get("v")
                    what = f"{an}.{pn}.{ch}"
                    v = (float(v) if ch == "rotation" else bool(v) if ch == "visible"
                         else _pair(v, what, scalar_ok=ch == "scale"))
                    if ch == "rotation" and not isinstance(k.get("v"), (int, float)):
                        raise KilnError(f"{what} value must be a number (degrees).")
                    ks.append({"t": float(t), "v": v, "ease": ease})
                tracks[pn][ch] = sorted(ks, key=lambda x: x["t"])
        out_anims[an] = {"duration": float(dur), "loop": bool(a.get("loop", True)), "tracks": tracks}
    return {"fps": fps, "parts": out_parts, "animations": out_anims}


def sample(keys: list[dict], t: float, ch: str) -> Any:
    if t <= keys[0]["t"]:
        return keys[0]["v"]
    for a, b in zip(keys, keys[1:]):
        if t < b["t"]:
            if ch == "visible":
                return a["v"]
            u = EASES[a["ease"]]((t - a["t"]) / (b["t"] - a["t"]))
            if ch == "rotation":
                return a["v"] + (b["v"] - a["v"]) * u
            return [x + (y - x) * u for x, y in zip(a["v"], b["v"])]
    return keys[-1]["v"]


def frame_times(anim: dict, fps: float, n: int | None = None) -> list[float]:
    """Export frames (n=None: one per 1/fps). Looping clips exclude the end time (it equals t=0)."""
    dur = anim["duration"]
    if n is None:
        n = max(1, round(dur * fps))
    return [dur * i / (n if anim["loop"] else max(1, n - 1)) for i in range(n)]


def _pose(rig: dict, anim: dict, t: float) -> dict[str, dict]:
    pose = {}
    for d in rig["parts"]:
        ch = anim["tracks"].get(d["name"], {})
        pose[d["name"]] = {c: (sample(ch[c], t, c) if c in ch else REST[c]) for c in CHANNELS}
    return pose


def _matrices(rig: dict, pose: dict, sizes: dict) -> dict[str, tuple]:
    """Part -> (affine from part px to canvas-origin space, visible). Affine as (a,b,c,d,e,f):
    x' = a x + b y + c, y' = d x + e y + f."""
    by = {d["name"]: d for d in rig["parts"]}
    cache: dict[str, tuple] = {}

    def mul(m, n):  # m after n
        return (m[0] * n[0] + m[1] * n[3], m[0] * n[1] + m[1] * n[4], m[0] * n[2] + m[1] * n[5] + m[2],
                m[3] * n[0] + m[4] * n[3], m[3] * n[1] + m[4] * n[4], m[3] * n[2] + m[4] * n[5] + m[5])

    def world(name):  # transform of the part's pivot frame
        if name in cache:
            return cache[name]
        d, ps = by[name], pose[name]
        r = math.radians(ps["rotation"])
        sx, sy = ps["scale"]
        c, s = math.cos(r), math.sin(r)
        tx, ty = d["offset"][0] + ps["translation"][0], d["offset"][1] + ps["translation"][1]
        local = (c * sx, -s * sy, tx, s * sx, c * sy, ty)
        m = local if d["parent"] is None else mul(world(d["parent"]), local)
        cache[name] = m
        return m

    out = {}
    for d in rig["parts"]:
        w, h = sizes[d["name"]]
        px, py = d["pivot"] or [w / 2, h / 2]
        out[d["name"]] = mul(world(d["name"]), (1, 0, -px, 0, 1, -py))
    return out


def _visible(rig: dict, pose: dict, name: str) -> bool:
    by = {d["name"]: d for d in rig["parts"]}
    while name:
        if not pose[name]["visible"]:
            return False
        name = by[name]["parent"]
    return True


class Renderer:
    def __init__(self, rig: dict, images: dict[str, Image.Image], pixel: bool = False,
                 canvas: tuple[int, int] | None = None, origin: tuple[float, float] | None = None):
        self.rig, self.images, self.pixel = rig, images, pixel
        self.sizes = {n: im.size for n, im in images.items()}
        self.canvas, self.origin = canvas, origin
        if canvas is None or origin is None:
            self.canvas, self.origin = self._fit()

    def _boxes(self, anim: dict, t: float):
        pose = _pose(self.rig, anim, t)
        for n, m in _matrices(self.rig, pose, self.sizes).items():
            if not _visible(self.rig, pose, n):
                continue
            w, h = self.sizes[n]
            for x, y in ((0, 0), (w, 0), (0, h), (w, h)):
                yield m[0] * x + m[1] * y + m[2], m[3] * x + m[4] * y + m[5]

    def _fit(self):
        xs, ys = [], []
        for anim in self.rig["animations"].values():
            for t in frame_times(anim, self.rig["fps"], 9):
                for x, y in self._boxes(anim, t):
                    xs.append(x), ys.append(y)
        if not xs:
            raise KilnError("Nothing visible in any animation.")
        x0, y0, x1, y1 = math.floor(min(xs)) - 1, math.floor(min(ys)) - 1, math.ceil(max(xs)) + 1, math.ceil(max(ys)) + 1
        return (x1 - x0, y1 - y0), (-x0, -y0)

    def frame(self, anim: dict, t: float) -> Image.Image:
        pose = _pose(self.rig, anim, t)
        mats = _matrices(self.rig, pose, self.sizes)
        out = Image.new("RGBA", self.canvas, (0, 0, 0, 0))
        res = Image.NEAREST if self.pixel else Image.BICUBIC
        for d in sorted(self.rig["parts"], key=lambda d: d["z"]):  # stable: list order within z
            n = d["name"]
            if not _visible(self.rig, pose, n):
                continue
            a, b, c, dd, e, f = mats[n]
            c, f = c + self.origin[0], f + self.origin[1]
            det = a * e - b * dd
            if abs(det) < 1e-9:
                continue
            ia, ib, idd, ie = e / det, -b / det, -dd / det, a / det
            inv = (ia, ib, -(ia * c + ib * f), idd, ie, -(idd * c + ie * f))
            layer = self.images[n].transform(self.canvas, Image.AFFINE, inv, resample=res)
            out = Image.alpha_composite(out, layer)
        return out


def load_images(p: Project, rig: dict) -> dict[str, Image.Image]:
    imgs = {}
    for d in rig["parts"]:
        try:
            e = p.get(d["asset"])
        except Exception as exc:
            raise KilnError(f"Part {d['name']!r}: no asset {d['asset']!r}.") from exc
        if not e.master.lower().endswith((".png", ".webp", ".jpg")):
            raise KilnError(f"Part {d['name']!r}: asset {d['asset']!r} isn't an image.")
        with Image.open(p.abs(e.master)) as im:
            imgs[d["name"]] = im.convert("RGBA").copy()
    return imgs


def strip(r: Renderer, anim: dict, n: int, tile: int, pixel: bool) -> Image.Image:
    """N evenly spaced frames in one row, each fitted into a tile x tile cell on a light background."""
    pad = 4
    sheet = Image.new("RGBA", (n * (tile + pad) + pad, tile + 2 * pad), (236, 236, 240, 255))
    cw, ch = r.canvas
    k = min(tile / cw, tile / ch)
    size = (max(1, round(cw * k)), max(1, round(ch * k)))
    for i, t in enumerate(frame_times(anim, r.rig["fps"], n)):
        fr = r.frame(anim, t).resize(size, Image.NEAREST if pixel else Image.LANCZOS)
        sheet.alpha_composite(fr, (pad + i * (tile + pad) + (tile - size[0]) // 2,
                                   pad + (tile - size[1]) // 2))
    return sheet


def _png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def rig_2d(p: Project, asset_id: str, rig: dict[str, Any], preview_animation: str | None = None,
           frames: int = 8, tile: int | None = None, tags: list[str] | None = None,
           description: str = "", overwrite: bool = False, note: str = "") -> dict[str, Any]:
    """Create or revise (overwrite=true) a cutout rig; renders the preview strip with Pillow."""
    import json

    from .review import DEFAULT_TILE
    from .style import is_pixel_style

    validate_name(asset_id, "asset id")
    spec_rig = normalize(rig)
    t = DEFAULT_TILE if tile is None else int(tile)
    if not 48 <= t <= 512:
        raise KilnError("tile must be 48..512.")
    if not 2 <= frames <= 24:
        raise KilnError("frames must be 2..24.")
    name = preview_animation or next(iter(spec_rig["animations"]))
    if name not in spec_rig["animations"]:
        raise KilnError(f"No animation {name!r}; have {list(spec_rig['animations'])}.")
    pixel = is_pixel_style(p.load_style())
    r = Renderer(spec_rig, load_images(p, spec_rig), pixel)
    preview = _png(strip(r, spec_rig["animations"][name], frames, t, pixel))
    spec = {"kind": "rig_2d", **spec_rig}
    master = json.dumps(spec, indent=2, sort_keys=True).encode()
    a0 = spec_rig["animations"][name]
    e = p.commit_generation(
        asset_id=asset_id, type="animation", spec=spec, master=master, master_ext=".json",
        preview=preview, preview_ext=".png", category="rig_2d", description=description, tags=tags,
        dimensions={"canvas": list(r.canvas), "parts": len(spec_rig["parts"]), "fps": spec_rig["fps"],
                    "animations": {k: v["duration"] for k, v in spec_rig["animations"].items()},
                    "duration_s": a0["duration"], "frames": max(1, round(a0["duration"] * spec_rig["fps"])),
                    "loop": a0["loop"], "channels": ["rig_2d"]},
        overwrite=overwrite, revision_note=note or ("rig_2d revised" if overwrite else "rig_2d created"))
    return {"asset_id": e.id, "revision": e.current_revision, "master": e.master, "preview": e.preview,
            "canvas": list(r.canvas), "preview_animation": name, "needs_review": e.needs_review}


def is_rig(p: Project, e: AssetEntry) -> bool:
    return e.type == "animation" and e.category == "rig_2d"


def export_files(p: Project, e: AssetEntry, prof: dict, notes: list[str]) -> dict[str, bytes]:
    """Rig JSON (skeleton + animations), part PNGs and one single-row spritesheet per animation,
    with the profile's image sidecars (Godot .import + SpriteFrames, Unity .meta, else atlas JSON)."""
    import json

    from .export import exporter as ex
    from .style import is_pixel_style

    spec = json.loads(p.abs(e.master).read_text())
    rig = normalize({k: v for k, v in spec.items() if k != "kind"})
    imgs = load_images(p, rig)
    pixel = is_pixel_style(p.load_style())
    r = Renderer(rig, imgs, pixel)
    paths = prof["paths"]
    base = paths.get("sprite") or paths.get("data") or f"{paths.get('assets', 'kiln')}/sprites"
    base = f"{base}/{e.id}"
    side = prof["image"].get("sidecar")
    fps = float(rig["fps"])
    files: dict[str, bytes] = {}
    skeleton = {"name": e.id, "fps": fps, "canvas": list(r.canvas), "origin": list(r.origin),
                "rotation_unit": "degrees_clockwise_y_down", "parts": [], "animations": {}}
    for d in rig["parts"]:
        pr = f"{base}/parts/{d['name']}.png"
        files[pr] = ex._png(imgs[d["name"]])
        if side == "godot_import":
            files[pr + ".import"] = ex._godot_texture_import(False).encode()
        w, h = imgs[d["name"]].size
        skeleton["parts"].append({**d, "pivot": d["pivot"] or [w / 2, h / 2], "image": f"parts/{d['name']}.png",
                                  "size": [w, h]})
    for an, a in rig["animations"].items():
        times = frame_times(a, fps)
        fw, fh = r.canvas
        sheet = Image.new("RGBA", (fw * len(times), fh), (0, 0, 0, 0))
        for i, t in enumerate(times):
            sheet.paste(r.frame(a, t), (i * fw, 0))
        if prof["texture"].get("max_size") and sheet.width > prof["texture"]["max_size"]:
            notes.append(f"{e.id}/{an}: sheet is {sheet.width}px wide, over the profile's max texture size")
        rel = f"{base}/{an}.png"
        files[rel] = ex._png(sheet)
        rects = [(i * fw, 0, fw, fh) for i in range(len(times))]
        names = [f"{an}_{i}" for i in range(len(times))]
        durs = [1000.0 / fps] * len(times)
        if side == "godot_import":
            files[rel + ".import"] = ex._godot_texture_import(False).encode()
            files[f"{base}/{an}_frames.tres"] = ex._spriteframes_tres(
                f"res://{rel}", rects, durs, fps, an).encode()
        elif side == "unity_meta":
            files[rel + ".meta"] = ex._unity_meta(
                ex._uid(e.id, rel), sheet.width, sheet.height, [(n, *rc) for n, rc in zip(names, rects)],
                int(prof["image"].get("pixels_per_unit", 32)), int(prof["texture"].get("max_size", 2048)),
                False).encode()
        else:
            files[f"{base}/{an}.atlas.json"] = json.dumps(
                {"image": f"{an}.png", "size": list(sheet.size),
                 "frames": [{"name": n, "x": rc[0], "y": rc[1], "w": rc[2], "h": rc[3],
                             "duration_ms": round(du, 3)} for n, rc, du in zip(names, rects, durs)]},
                indent=2).encode()
        skeleton["animations"][an] = {"duration": a["duration"], "loop": a["loop"], "frames": len(times),
                                      "sheet": f"{an}.png", "tracks": a["tracks"]}
    files[f"{base}/{e.id}.rig.json"] = json.dumps(skeleton, indent=2).encode()
    return files
