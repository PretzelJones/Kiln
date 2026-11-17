"""Shared style library: <root>/styles/<name>/{guide.md, style.json (v2 + "review")}.

Root: $KILN_STYLES_ROOT, else <KILN_ROOT>/styles (next to library/). Seeded once with pixel_db16.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import style as style_mod
from .util import CollisionError, KilnError, NotFoundError, atomic_write_bytes, read_json, \
    validate_name, write_json

MAX_GUIDE_WORDS = 250
SEED_NAME = "pixel_db16"
SEED_GUIDE = """# pixel_db16

Clean 1x pixel art in the 16-color DB16 palette. Chunky, readable shapes that hold up at 1x and 2x.

- Every pixel is a palette color. No gradients, blur, dithering noise or semi-transparent pixels.
- A 1 px outline around each sprite, outside the silhouette, in the darkest palette color.
- Light comes from the top left: highlights on top and left edges, shadows on the bottom and right.
- Shade with two or three palette steps per material. Prefer flat color areas over texture noise.
- Keep proportions simple and slightly exaggerated; props and characters share one scale and one
  outline weight so they sit together in a scene.
- Tiles repeat without visible seams. Backgrounds are full-bleed and skip the outline.
- Sound: bright, short, retro-leaning blips and synth tones, mastered to the style loudness target.
- 3D (when needed): low-poly flat-shaded boxes and cylinders colored from the same palette.
"""
SEED_REVIEW = [
    "Silhouette reads as a solid shape on light, dark and checker backgrounds.",
    "The 1x/2x row still communicates the subject.",
    "Only palette colors, no stray semi-transparent pixels, 1 px outside outline in the darkest color.",
    "Highlights and shadows match the top-left light direction.",
    "Scale, outline weight and shading match existing assets.",
]


def styles_root(project_root: Path) -> Path:
    env = os.environ.get("KILN_STYLES_ROOT")
    return Path(env).expanduser().resolve() if env else Path(project_root) / "styles"


def _guide_check(guide: Any) -> str:
    if not isinstance(guide, str) or not guide.strip():
        raise KilnError("guide must be a non-empty string.")
    n = len(guide.split())
    if n > MAX_GUIDE_WORDS:
        raise KilnError(f"guide is {n} words; keep it under {MAX_GUIDE_WORDS}.")
    return guide.strip() + "\n"


def _write(root: Path, name: str, guide: str, style: dict[str, Any]) -> None:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(d / "guide.md", guide.encode())
    write_json(d / "style.json", style)


def ensure_seed(root: Path) -> None:
    """Create the library with pixel_db16 the first time (only when the folder does not exist)."""
    if root.exists():
        return
    st = style_mod.default_style(SEED_NAME, 1, "db16", ("pixel", "3d", "audio"))
    st["description"] = "Clean 1x pixel art, DB16 palette, 1 px outline, top-left light."
    st["review"] = list(SEED_REVIEW)
    style_mod.validate_style(st)
    _write(root, SEED_NAME, SEED_GUIDE, st)


def names(root: Path) -> list[str]:
    ensure_seed(root)
    return sorted(d.name for d in root.iterdir() if (d / "style.json").is_file())


def load(root: Path, name: str) -> dict[str, Any]:
    """The named style in v2 shape (name forced to the folder name)."""
    ensure_seed(root)
    validate_name(name, "style name")
    f = root / name / "style.json"
    if not f.is_file():
        raise NotFoundError(f"No style named {name!r}. Available: {', '.join(names(root)) or 'none'}.")
    st = read_json(f)
    style_mod.validate_style(st)
    st = style_mod.normalize_style(st)
    st["name"] = name
    return st


EXAMPLE = "example.png"
EXAMPLE_MAX_H = 768


def set_example(root: Path, name: str, images: list[Path]) -> dict[str, Any]:
    """Save styles/<name>/example.png: the given PNGs side by side (transparent, max 768 px tall)."""
    from PIL import Image
    load(root, name)  # must exist
    if not images:
        raise KilnError("Give at least one image.")
    ims = []
    for f in images[:4]:
        im = Image.open(f).convert("RGBA")
        box = im.getbbox()
        if box:
            im = im.crop(box)
        ims.append(im)
    h = min(EXAMPLE_MAX_H, max(i.height for i in ims))
    ims = [i.resize((max(1, round(i.width * h / i.height)), h), Image.LANCZOS) for i in ims]
    pad = h // 12
    out = Image.new("RGBA", (sum(i.width for i in ims) + pad * (len(ims) + 1), h + 2 * pad), (0, 0, 0, 0))
    x = pad
    for i in ims:
        out.paste(i, (x, pad), i)
        x += i.width + pad
    dest = root / name / EXAMPLE
    out.save(dest)
    return {"style": name, "example": str(dest), "size": list(out.size)}


def guide_text(root: Path, name: str) -> str:
    g = root / name / "guide.md"
    return g.read_text() if g.is_file() else ""


def _one_line(st: dict[str, Any], guide: str) -> str:
    if st.get("description"):
        return str(st["description"])[:140]
    for ln in guide.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            return ln[:140]
    return ""


def list_styles(root: Path, name: str = "") -> list[dict[str, Any]]:
    out = []
    for n in ([name] if name else names(root)):
        st = load(root, n)
        guide = guide_text(root, n)
        row = {"name": n, "description": _one_line(st, guide), "kind": st.get("kind"),
               "kinds": [s for s in style_mod.SECTIONS if s in st]}
        row["has_example"] = (root / n / EXAMPLE).is_file()
        if name:
            row.update(guide=guide, review=st.get("review", []))
        out.append(row)
    return out


SCHEMA_HINT = ("Expected 3d section: {\"palette\": {name: \"#rrggbb\"}, \"units\": \"meters\", \"up_axis\": \"Y\"|\"Z\", "
               "\"shading\": {\"mode\": \"flat\"|\"smooth\"|\"auto\"}, \"segments\": {..}, \"bevel\": {\"width\", \"segments\"}, "
               "\"texture\": {\"approach\": \"palette\"|\"atlas\"|\"per_material\"}, \"poly_budgets\": {category: int}}. "
               "A palette list of '#hex' or [name, '#hex'] is accepted.")


def _norm_palette_3d(settings: dict[str, Any]) -> dict[str, Any]:
    """3d.palette given as a list of '#hex' / [name, '#hex'] -> {name: '#hex'} (bare hex = color_N)."""
    t = settings.get("3d")
    pal = t.get("palette") if isinstance(t, dict) else None
    if not isinstance(pal, (list, tuple)):
        return settings
    out: dict[str, str] = {}
    for i, c in enumerate(pal, 1):
        if isinstance(c, (list, tuple)) and len(c) == 2:
            out[str(c[0])] = str(c[1]).strip()
        elif isinstance(c, str):
            out[f"color_{i}"] = c.strip()
        else:
            raise KilnError(f"3d.palette item {i} must be '#hex' or [name, '#hex'], got {c!r}. {SCHEMA_HINT}")
    return {**settings, "3d": {**t, "palette": out}}


def create(root: Path, name: str, guide: str, settings: Any, review: Any,
           overwrite: bool = False) -> dict[str, Any]:
    validate_name(name, "style name")
    ensure_seed(root)
    guide = _guide_check(guide)
    if isinstance(settings, str):
        import json
        try:
            settings = json.loads(settings)
        except json.JSONDecodeError as exc:
            raise KilnError(f"settings is not valid JSON: {exc}") from exc
    if not isinstance(settings, dict):
        raise KilnError("settings must be an object of style sections (pixel, painted_2d, 3d, audio).")
    existed = (root / name / "style.json").exists()
    if existed and not overwrite:
        raise CollisionError(f"Style {name!r} already exists; pass overwrite=true to replace it.")
    try:
        settings = _norm_palette_3d(settings)
        st = style_mod.normalize_style({"version": 2, **settings})
        st = {**st, "name": name, "project": name, "review": review}
        if "kind" not in settings:
            st["kind"] = style_mod.derive_kind(st)
        style_mod.validate_style(st)  # also checks review
    except KilnError as exc:
        if "Expected 3d section" in str(exc):
            raise
        raise KilnError(f"{exc} {SCHEMA_HINT}") from exc
    except (TypeError, AttributeError, KeyError, ValueError) as exc:
        raise KilnError(f"Invalid settings ({type(exc).__name__}: {exc}). {SCHEMA_HINT}") from exc
    _write(root, name, guide, st)
    return {"name": name, "path": str(root / name), "kind": st["kind"],
            "guide_words": len(guide.split()), "overwritten": existed}
