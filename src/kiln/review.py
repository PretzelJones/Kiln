"""Review-image control for the 3D tools: view names, render modes, presets, size and token math.

Image tokens are estimated as ceil(width * height / 750) per returned image (reported as
`est_image_tokens` in tool results). Pure Python: no Blender, no Pillow except png_tokens."""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass
from typing import Any

from .util import KilnError

TOKEN_DIV = 750
DEFAULT_TILE = 104          # inline tile of the legacy review sheet
SAVED_TILE = 160            # tile of the stored full sheet
DEFAULT_DISPLAY_PX = 128
PAD, LABEL_W, HEAD = 6, 90, 74  # contact-sheet layout (shared with ops.contact_sheet)

# today's turntable: 8 azimuths + top, in this order
DEFAULT_VIEWS: tuple[tuple[float, float, str], ...] = (
    (0, 25, "front"), (45, 25, "front-right"), (90, 25, "right"), (135, 25, "back-right"),
    (180, 25, "back"), (225, 25, "back-left"), (270, 25, "left"), (315, 25, "front-left"),
    (0, 90, "top"))
# azimuth 0 = camera at the front (-Y), 90 = camera on the +X side
NAMED_VIEWS = {"front": (0, 25), "right": (90, 25), "back": (180, 25), "left": (270, 25),
               "three_quarter": (45, 25), "three_quarters": (45, 25),
               "three_quarter_left": (315, 25), "top": (0, 90)}
MODE_NAMES = {"clay": "solid", "untextured": "solid", "solid": "solid", "textured": "textured",
              "texture": "textured", "wire": "wireframe", "wireframe": "wireframe"}
PRESETS: dict[str, dict[str, Any]] = {
    "rough": {"views": ["front", "three_quarter", "right"], "modes": ["solid"], "tile": 96},
    "detail": {"views": ["front", "three_quarter", "right"], "modes": ["textured"], "tile": 192},
    "closeup": {"views": ["front", "three_quarter"], "modes": ["textured"], "tile": 256},
    "in_app": {"views": ["three_quarter"], "modes": ["textured"], "tile": None},
}


def tokens(w: int, h: int) -> int:
    return math.ceil(w * h / TOKEN_DIV)


def png_tokens(data: bytes) -> int:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        return tokens(*im.size)


def sheet_dims(cols: int, rows: int, tile: int) -> tuple[int, int]:
    """Size of the contact sheet: `rows` rows (modes + animation strips) of `cols` tiles."""
    return LABEL_W + cols * (tile + PAD) + PAD, HEAD + rows * (tile + PAD + 14) + PAD


@dataclass(frozen=True)
class Review:
    custom: bool = False       # False = today's fixed sheet
    preset: str | None = None
    views: tuple = ()          # ((az, el, label), ...)
    modes: tuple = ("textured",)
    tile: int = DEFAULT_TILE
    display_px: int | None = None  # in_app only
    image: bool = True
    part: str | None = None    # closeup only
    glass: str = "ghost"       # clay/wire views: transparent materials ghost | hide | show

    @property
    def in_app(self) -> bool:
        return self.preset == "in_app"

    @property
    def render_px(self) -> int:
        return self.display_px if self.in_app else min(1024, max(96, self.tile * 2))

    def est_tokens(self) -> int:
        """Estimated image tokens of the returned image (0 when image=false)."""
        if not self.image:
            return 0
        if self.in_app:
            return tokens(self.display_px, self.display_px)
        if not self.custom:
            return tokens(*sheet_dims(len(DEFAULT_VIEWS), 1, DEFAULT_TILE))
        return tokens(*sheet_dims(len(self.views), len(self.modes), self.tile))


def _parse_view(v: Any) -> tuple[float, float, str]:
    if isinstance(v, str):
        key = v.strip().lower().replace("-", "_").replace(" ", "_")
        if key in NAMED_VIEWS:
            return (*NAMED_VIEWS[key], key)
        m = re.fullmatch(r"az\s*[=:]?\s*(-?[\d.]+)\s*[, ]?\s*el\s*[=:]?\s*(-?[\d.]+)", v.strip().lower())
        if m:
            return _angles(float(m[1]), float(m[2]))
        raise KilnError(f"Unknown view {v!r}; use {sorted(NAMED_VIEWS)}, 'az=45,el=30' or "
                        "{'az': 45, 'el': 30}.")
    if isinstance(v, dict) and "az" in v:
        return _angles(float(v["az"]), float(v.get("el", 25)))
    raise KilnError(f"Bad view {v!r}; use a name, 'az=45,el=30' or {{'az': 45, 'el': 30}}.")


def _angles(az: float, el: float) -> tuple[float, float, str]:
    if not -80 <= el <= 90:
        raise KilnError("view el must be -80..90 degrees.")
    return az % 360, el, f"az{az:g} el{el:g}"


def _parse_modes(render: Any) -> tuple:
    items = render.split(",") if isinstance(render, str) else list(render)
    out: list[str] = []
    for m in items:
        key = MODE_NAMES.get(str(m).strip().lower())
        if key is None:
            raise KilnError(f"Unknown render mode {m!r}; use clay (untextured), textured or wire.")
        if key not in out:
            out.append(key)
    if not out:
        raise KilnError("render must name at least one mode.")
    return tuple(out)


def resolve(review: str | None = None, views: list | None = None, render: Any = None,
            tile: int | None = None, image: bool = True, display_px: int | None = None,
            closeup_part: str | None = None, glass: str | None = None) -> Review:
    """Turn the tool params into a Review. Nothing custom passed = today's behavior exactly.
    Explicit views / render / tile override the preset's values."""
    if review is not None and review not in PRESETS:
        raise KilnError(f"review must be one of {sorted(PRESETS)}.")
    glass = "ghost" if glass is None else str(glass).lower()
    if glass not in ("ghost", "hide", "show"):
        raise KilnError("glass must be ghost, hide or show.")
    if review is None and display_px is not None:
        review = "in_app"
    if review is None and closeup_part is not None:
        review = "closeup"
    if review is None and views is None and render is None and tile is None:
        return Review(image=bool(image), glass=glass)
    base = PRESETS.get(review) or {"views": list(DEFAULT_VIEWS), "modes": ["textured"],
                                   "tile": DEFAULT_TILE}
    vs = views if views is not None else base["views"]
    if not isinstance(vs, list) or not 1 <= len(vs) <= 12:
        raise KilnError("views must be a list of 1..12 views.")
    parsed = tuple(v if isinstance(v, tuple) else _parse_view(v) for v in vs)
    modes = _parse_modes(render if render is not None else base["modes"])
    part = display = None
    if review == "in_app":
        display = DEFAULT_DISPLAY_PX if display_px is None else int(display_px)
        if not 32 <= display <= 1024:
            raise KilnError("display_px must be 32..1024.")
        if len(parsed) != 1:
            raise KilnError("review=in_app renders one view.")
        modes = modes[:1]
        t = display
    else:
        if display_px is not None:
            raise KilnError("display_px only applies to review=in_app.")
        t = int(tile if tile is not None else base["tile"])
        if not 48 <= t <= 512:
            raise KilnError("tile must be 48..512.")
    if review == "closeup":
        if not closeup_part:
            raise KilnError("review=closeup needs closeup_part=<part name> (see model_parts).")
        part = closeup_part
    elif closeup_part is not None:
        raise KilnError("closeup_part only applies to review=closeup.")
    return Review(custom=True, preset=review, views=parsed, modes=modes, tile=t,
                  display_px=display, image=bool(image), part=part, glass=glass)
