"""Reusable animation clips and videos, stored as library assets and linked to what they use.

animation: a clip as plain data (curves over frames), independent of any one model or image.
video:     an mp4/webm that shows assets in action. Its `links` name the models, animations,
           sounds and images it uses; the library page shows the video from each of them.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .project import Project
from .util import KilnError, validate_name

LINK_ROLES = {
    "models": {"model"},
    "animations": {"animation"},
    "sounds": {"sfx", "music", "sample"},
    "images": {"sprite", "tile", "ui", "background", "texture"},
}
MAX_VIDEO_BYTES = 128 * 1024 * 1024


def _check_links(p: Project, links: dict[str, list[str]] | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    manifest = p.load_manifest()["assets"]
    for role, ids in (links or {}).items():
        if role not in LINK_ROLES:
            raise KilnError(f"Unknown link role {role!r}; expected one of {sorted(LINK_ROLES)}.")
        if isinstance(ids, str):
            ids = [ids]
        clean: list[str] = []
        for aid in ids:
            e = manifest.get(aid)
            if e is None:
                raise KilnError(f"links.{role}: no asset named {aid!r}.")
            if e["type"] not in LINK_ROLES[role]:
                raise KilnError(f"links.{role}: {aid!r} is a {e['type']}; "
                                f"expected one of {sorted(LINK_ROLES[role])}.")
            if aid not in clean:
                clean.append(aid)
        if clean:
            out[role] = clean
    return out


# ---- animation clips -----------------------------------------------------------------------

def _clip_chart(asset_id: str, clip: dict[str, Any]) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    curves = clip["curves"]
    fig, ax = plt.subplots(figsize=(6, 2.6), dpi=100)
    for name, pts in curves.items():
        ax.plot([a for a, _ in pts], [b for _, b in pts], label=name, linewidth=2)
    ax.set_xlabel(f"frame ({clip['fps']} fps, {clip['frames']} frames)")
    ax.set_title(f"{asset_id}: {', '.join(curves)}", fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def animation_register(p: Project, asset_id: str, clip: dict[str, Any], tags: list[str] | None = None,
                       description: str = "", overwrite: bool = False) -> dict[str, Any]:
    """Store an animation clip as its own asset.

    clip: {"fps": 24, "frames": 49, "loop": true,
           "curves": {"<channel>": [[frame, value], ...]},   # e.g. lift, yaw_turns
           "units": {"<channel>": "..."}, "applies_to": [...], "realized_by": {...}}
    Channels are plain numbers over frames so any renderer (3D rig, sprite, video) can read them.
    """
    validate_name(asset_id, "asset id")
    if not isinstance(clip, dict):
        raise KilnError("clip must be a JSON object.")
    fps, frames, curves = clip.get("fps"), clip.get("frames"), clip.get("curves")
    if not isinstance(fps, (int, float)) or fps <= 0:
        raise KilnError("clip.fps must be a positive number.")
    if not isinstance(frames, int) or frames < 2:
        raise KilnError("clip.frames must be an integer >= 2.")
    if not isinstance(curves, dict) or not curves:
        raise KilnError("clip.curves must be an object of channel -> [[frame, value], ...].")
    for name, pts in curves.items():
        validate_name(name, "curve name")
        if (not isinstance(pts, list) or len(pts) < 2
                or not all(isinstance(q, list) and len(q) == 2
                           and all(isinstance(x, (int, float)) for x in q) for q in pts)):
            raise KilnError(f"clip.curves.{name} must be a list of at least two [frame, value] pairs.")
    spec = {"kind": "animation_clip", **clip}
    master = json.dumps(spec, indent=2, sort_keys=True).encode()
    e = p.commit_generation(
        asset_id=asset_id, type="animation", spec=spec, master=master, master_ext=".json",
        preview=_clip_chart(asset_id, clip), preview_ext=".png", category="clip",
        description=description, tags=tags,
        dimensions={"frames": frames, "fps": fps, "duration_s": round(frames / fps, 3),
                    "loop": bool(clip.get("loop", False)), "channels": sorted(curves)},
        overwrite=overwrite, revision_note="registered")
    return {"asset_id": e.id, "revision": e.current_revision, "master": e.master,
            "preview": e.preview, "duration_s": round(frames / fps, 3)}


# ---- videos --------------------------------------------------------------------------------

def _sniff_video(path: Path) -> str:
    head = path.read_bytes()[:16] if path.is_file() else b""
    if head[4:8] == b"ftyp":
        return ".mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm"
    raise KilnError(f"{path.name!r} isn't an mp4 or webm video (checked the file header).")


def _probe(path: Path) -> dict[str, Any]:
    if not shutil.which("ffprobe"):
        return {}
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                        "-show_streams", str(path)], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise KilnError("ffprobe couldn't read that video: " + r.stderr.strip()[-200:])
    info = json.loads(r.stdout)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if v is None:
        raise KilnError("That file has no video stream.")
    num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
    fps = round(float(num) / float(den or 1), 3) if float(den or 1) else None
    return {"width": v.get("width"), "height": v.get("height"), "fps": fps,
            "duration_s": round(float(info["format"].get("duration", 0)), 3),
            "has_audio": any(s.get("codec_type") == "audio" for s in info.get("streams", []))}


def _poster(path: Path, duration: float | None) -> bytes:
    if not shutil.which("ffmpeg"):
        raise KilnError("ffmpeg isn't available to make a poster frame; pass poster=<png path>.")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "poster.png"
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str((duration or 0) / 2), "-i", str(path),
                            "-frames:v", "1", str(out)], capture_output=True, text=True, timeout=60)
        if r.returncode != 0 or not out.is_file():
            raise KilnError("ffmpeg couldn't extract a poster frame: " + r.stderr.strip()[-200:])
        return out.read_bytes()


def video_register(p: Project, asset_id: str, file_path: str, links: dict[str, list[str]] | None = None,
                   poster: str | None = None, tags: list[str] | None = None, description: str = "",
                   render: dict[str, Any] | None = None, overwrite: bool = False) -> dict[str, Any]:
    """Store an mp4/webm as a video asset, linked to the assets it shows.

    links: {"models": [...], "animations": [...], "sounds": [...], "images": [...]}; every id
    must already exist and have the right type. The library page lists the video on each linked
    asset and lists the linked assets on the video. render: optional notes (engine, machine...).
    """
    validate_name(asset_id, "asset id")
    src = Path(file_path).expanduser()
    if src.suffix.lower() not in (".mp4", ".webm"):
        raise KilnError("file_path must be an .mp4 or .webm video.")
    if not src.is_file():
        raise KilnError(f"No such file: {file_path}")
    if src.stat().st_size > MAX_VIDEO_BYTES:
        raise KilnError(f"Video is larger than {MAX_VIDEO_BYTES // (1024 * 1024)} MB.")
    ext = _sniff_video(src)  # the library serves what we copy, so never copy a non-video
    clean = _check_links(p, links)
    meta = _probe(src)
    if poster:
        from PIL import Image

        pp = Path(poster).expanduser()
        try:
            with Image.open(pp) as im:
                im.load()
                buf = io.BytesIO()
                im.convert("RGBA").save(buf, "PNG")
        except (OSError, ValueError) as exc:
            raise KilnError(f"poster isn't a readable image: {exc}") from exc
        poster_bytes = buf.getvalue()
    else:
        poster_bytes = _poster(src, meta.get("duration_s"))
    spec = {"kind": "video", "links": clean, **({"render": render} if render else {})}
    e = p.commit_generation(
        asset_id=asset_id, type="video", spec=spec, master=src.read_bytes(), master_ext=ext,
        preview=poster_bytes, preview_ext=".png", category="video", description=description,
        tags=tags, dimensions=meta, links=clean, overwrite=overwrite, revision_note="registered")
    return {"asset_id": e.id, "revision": e.current_revision, "master": e.master,
            "preview": e.preview, "links": e.links, **meta}


# ---- plain image registration -----------------------------------------------------------------

IMAGE_TYPES = ("sprite", "tile", "ui", "background", "texture")


def image_register(p: Project, asset_id: str, file_path: str, type: str = "background",
                   tags: list[str] | None = None, description: str = "", source: str = "",
                   category: str = "", license: str = "proprietary", copy_to_library: bool = False,
                   overwrite: bool = False) -> dict[str, Any]:
    """Register an existing png/jpg/webp as an asset, unprocessed (needs_review)."""
    from PIL import Image

    validate_name(asset_id, "asset id")
    if type not in IMAGE_TYPES:
        raise KilnError(f"type must be one of {list(IMAGE_TYPES)}.")
    src = Path(file_path).expanduser()
    if not src.is_file():
        raise KilnError(f"File not found: {src}")
    try:
        with Image.open(src) as im:
            w, h = im.size
            fmt = (im.format or "").lower()
    except Exception as exc:
        raise KilnError(f"{src.name!r} isn't a readable image: {exc}") from exc
    ext = {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}.get(fmt)
    if not ext:
        raise KilnError(f"{src.name!r} is {fmt or 'unknown'}; want png, jpg or webp.")
    data = src.read_bytes()
    spec = {"kind": "registered_image", "source_file": src.name, "source": source}
    e = p.commit_generation(
        asset_id=asset_id, type=type, spec=spec, master=data, master_ext=ext,
        preview=data, preview_ext=ext, category=category or type, description=description,
        tags=tags, dimensions={"width": w, "height": h}, license=license, notes=source,
        source_url=source if source.startswith("http") else "", overwrite=overwrite,
        revision_note=f"registered {src.name}" + (f" ({source})" if source else ""))
    out = {"asset_id": e.id, "revision": e.current_revision, "master": e.master,
           "preview": e.preview, "size": [w, h], "needs_review": e.needs_review}
    if copy_to_library:
        dest = p.root / "library" / "images" / f"{asset_id}{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.resolve() != src.resolve():
            shutil.copyfile(src, dest)
        out["library_copy"] = p.rel(dest)
    return out


# ---- non-pixel art import -----------------------------------------------------------------------

def art_import(p: Project, asset_id: str, file_path: str, type: str = "sprite",
               remove_bg: bool | None = None, bg_color: str | None = None, tolerance: int = 24,
               trim: bool | None = None, padding: int = 0, defringe: bool | None = None,
               outline: bool | None = None, profiles: list[str] | None = None,
               size: int | None = None, tags: list[str] | None = None, description: str = "",
               source: str = "", license: str = "proprietary", overwrite: bool = False) -> dict[str, Any]:
    """Import smooth (non-pixel) artwork with optional cleanup; register with history."""
    from PIL import Image

    from .export.exporter import load_profile
    from .image import artimport as ai
    from .style import is_pixel_style

    validate_name(asset_id, "asset id")
    wallpaper = type == "wallpaper"
    rtype = "background" if wallpaper else type
    if rtype not in IMAGE_TYPES:
        raise KilnError(f"type must be one of {list(IMAGE_TYPES) + ['wallpaper']}.")
    src = Path(file_path).expanduser()
    if not src.is_file():
        raise KilnError(f"File not found: {src}")
    try:
        im = Image.open(src)
        fmt = (im.format or "").lower()
        im.load()
    except Exception as exc:
        raise KilnError(f"{src.name!r} isn't a readable image: {exc}") from exc
    if fmt not in ("png", "jpeg", "webp"):
        raise KilnError(f"{src.name!r} is {fmt or 'unknown'}; want png, jpg or webp.")
    dflt = ai.default_steps("wallpaper" if wallpaper else rtype)
    want = {"remove_bg": remove_bg, "trim": trim, "defringe": defringe, "outline": outline}
    steps = {k: (dflt[k] if v is None else bool(v)) for k, v in want.items()}
    style = p.load_style()
    if is_pixel_style(style) and (any(steps.values()) or size):
        raise KilnError("The active style is pixel art; smooth processing would break it. "
                        "Use sprite_from_image, or import as is with image_register.")
    profs = {n: load_profile(p, n) for n in (profiles or [])}
    src_hash = ai.sha256_file(src)
    applied: list[dict[str, Any]] = []
    out = im.convert("RGBA")
    if steps["remove_bg"]:
        col = None
        if bg_color:
            h = bg_color.lstrip("#")
            if len(h) != 6:
                raise KilnError("bg_color must be #rrggbb.")
            col = tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
        out, info = ai.remove_background(out, col, tolerance)
        applied.append({"step": "remove_bg", "tolerance": tolerance, **info})
    if steps["trim"]:
        out, box = ai.trim_to_content(out, padding)
        applied.append({"step": "trim", "box": box, "padding": padding})
    if steps["defringe"]:
        out = ai.defringe(out)
        applied.append({"step": "defringe"})
    if steps["outline"]:
        line = (style.get("painted_2d") or {}).get("line") or {}
        if line.get("enabled", True) and line.get("width_px", 0) > 0:
            out = ai.add_outline(out, line["width_px"], line.get("color", "#000000"))
            applied.append({"step": "outline", "width_px": line["width_px"], "color": line.get("color")})
    max_size = min([pr["texture"].get("max_size") or 10**9 for pr in profs.values()] or [0]) or None
    mult = max([pr["texture"].get("multiple_of", 1) for pr in profs.values()] or [1])
    if max_size == 10**9:
        max_size = None
    target = ai.fit_size(out.width, out.height, max_size, mult, size) if (size or max_size or mult > 1) \
        else out.size
    if target != out.size:
        out = ai.resize_smooth(out, target)
        applied.append({"step": "resize", "size": list(target), "filter": "lanczos"})
    sizes = ai.profile_sizes(profs, *out.size) if profs else {}
    if not applied:
        data, ext = src.read_bytes(), {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}[fmt]
    else:
        import io
        buf = io.BytesIO()
        out.save(buf, "PNG")
        data, ext = buf.getvalue(), ".png"
    spec = {"kind": "art_import", "source_file": src.name, "source_sha256": src_hash, "source": source,
            "source_size": list(im.size), "steps": applied, "profile_sizes": sizes}
    e = p.commit_generation(
        asset_id=asset_id, type=rtype, spec=spec, master=data, master_ext=ext, preview=data,
        preview_ext=ext, category="wallpaper" if wallpaper else rtype, description=description,
        tags=tags, dimensions={"width": out.width, "height": out.height}, license=license, notes=source,
        source_url=source if source.startswith("http") else "", overwrite=overwrite,
        revision_note=f"art_import {src.name} sha256:{src_hash[:12]} steps: "
                      + (", ".join(s["step"] for s in applied) or "none"))
    return {"asset_id": e.id, "revision": e.current_revision, "master": e.master, "preview": e.preview,
            "size": [out.width, out.height], "steps": [s["step"] for s in applied],
            "source_sha256": src_hash, "profile_sizes": sizes, "needs_review": e.needs_review}
