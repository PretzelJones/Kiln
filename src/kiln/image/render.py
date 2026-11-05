"""Turn image sources (pixel grid JSON, SVG, sandboxed Pillow script) into RGBA frames."""

from __future__ import annotations

import io
import json
import re
from typing import Any

from PIL import Image

from ..util import KilnError
from . import sandbox

FORMATS = ("grid", "svg", "pillow")
MAX_DIM = 4096
MAX_FRAMES = 64
TRANSPARENT_CHARS = {".", " "}
HEXA_RE = re.compile(r"^#([0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
EXTERNAL_HREF_RE = re.compile(
    r"""(?:xlink:)?href\s*=\s*["'](?!\s*(?:data:|#))""", re.IGNORECASE
)


class Rendered:
    """Frames (all the same size) plus per-frame durations in ms."""

    def __init__(self, frames: list[Image.Image], durations: list[int] | None = None,
                 extra: dict[str, Any] | None = None):
        if not frames:
            raise KilnError("Source produced no frames.")
        size = frames[0].size
        for i, f in enumerate(frames):
            if f.size != size:
                raise KilnError(f"Frame {i} is {f.size}, expected {size}; all frames must match.")
        self.frames = [f.convert("RGBA") for f in frames]
        self.durations = durations or [120] * len(frames)
        self.extra = extra or {}

    @property
    def width(self) -> int:
        return self.frames[0].width

    @property
    def height(self) -> int:
        return self.frames[0].height


def check_dims(width: int | None, height: int | None) -> None:
    for name, v in (("width", width), ("height", height)):
        if v is not None and (not isinstance(v, int) or not 1 <= v <= MAX_DIM):
            raise KilnError(f"{name} must be an integer 1..{MAX_DIM}, got {v!r}.")


def _expect_size(r: Rendered, width: int | None, height: int | None) -> None:
    if (width and r.width != width) or (height and r.height != height):
        raise KilnError(
            f"Source is {r.width}x{r.height} but width/height asked for {width}x{height}."
        )


# ---- color parsing ------------------------------------------------------------

def parse_color(value: str) -> tuple[int, int, int, int]:
    if isinstance(value, str) and value.strip().lower() in {"transparent", "none"}:
        return (0, 0, 0, 0)
    if not isinstance(value, str) or not HEXA_RE.match(value.strip()):
        raise KilnError(f"Bad color {value!r}: use #rrggbb, #rrggbbaa or 'transparent'.")
    h = value.strip()[1:]
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    a = int(h[6:8], 16) if len(h) == 8 else 255
    return (r, g, b, a)


# ---- pixel grid -----------------------------------------------------------------

def _as_json(source: Any, what: str) -> Any:
    if isinstance(source, str):
        try:
            return json.loads(source)
        except json.JSONDecodeError as exc:
            raise KilnError(f"{what} source is not valid JSON: {exc}") from exc
    return source


def render_grid(source: Any) -> Rendered:
    """Pixel grid JSON.

    {
      "palette": {"k": "#000000", "s": "#ffccaa", "h": "#ff004d80"},   # '.' and ' ' = transparent
      "layers": ["body", "armor"],                 # draw order, bottom first (optional)
      "frames": [
        {"duration": 150, "layers": {"body": ["..kk..", ...], "armor": [...]}},
        {"layers": {"armor": {"dy": 1}}}           # omitted layers / rows inherit from previous frame
      ]
    }
    Shorthands: top-level "rows" (one frame, one layer); a frame given as a plain list of rows;
    a layer given as {"rows": [...], "dx": 0, "dy": 1} to offset it.
    """
    data = _as_json(source, "grid")
    if not isinstance(data, dict):
        raise KilnError("grid source must be a JSON object with 'palette' and 'frames' or 'rows'.")
    raw_pal = data.get("palette")
    if not isinstance(raw_pal, dict) or not raw_pal:
        raise KilnError("grid source needs a non-empty 'palette' map of single characters to colors.")
    palette: dict[str, tuple[int, int, int, int]] = {c: (0, 0, 0, 0) for c in TRANSPARENT_CHARS}
    for ch, col in raw_pal.items():
        if not isinstance(ch, str) or len(ch) != 1:
            raise KilnError(f"Palette keys must be single characters, got {ch!r}.")
        palette[ch] = parse_color(col)

    if "rows" in data:
        frames_raw: list[Any] = [{"layers": {"main": data["rows"]}}]
    else:
        frames_raw = data.get("frames")
        if not isinstance(frames_raw, list) or not frames_raw:
            raise KilnError("grid source needs 'frames' (list) or 'rows'.")
    if len(frames_raw) > MAX_FRAMES:
        raise KilnError(f"Too many frames ({len(frames_raw)}); max {MAX_FRAMES}.")

    layer_order: list[str] = list(data.get("layers") or [])
    state: dict[str, dict[str, Any]] = {}  # layer -> {"rows", "dx", "dy"}
    size: tuple[int, int] | None = None
    images, durations = [], []
    default_ms = int(data.get("duration", 120))

    for fi, fr in enumerate(frames_raw):
        if isinstance(fr, list):
            fr = {"layers": {"main": fr}}
        if not isinstance(fr, dict) or not isinstance(fr.get("layers", {}), dict):
            raise KilnError(f"Frame {fi}: expected an object with 'layers' or a list of rows.")
        for lname, lval in fr.get("layers", {}).items():
            if lname not in layer_order:
                layer_order.append(lname)
            prev = state.get(lname, {"rows": None, "dx": 0, "dy": 0})
            if isinstance(lval, list):
                cur = {"rows": lval, "dx": 0, "dy": 0}
            elif isinstance(lval, dict):
                cur = {
                    "rows": lval.get("rows", prev["rows"]),
                    "dx": int(lval.get("dx", 0)),
                    "dy": int(lval.get("dy", 0)),
                }
            else:
                raise KilnError(f"Frame {fi} layer {lname!r}: expected rows list or object.")
            if cur["rows"] is None:
                raise KilnError(f"Frame {fi} layer {lname!r}: no rows (and nothing to inherit).")
            state[lname] = cur

        frame_size = None
        for lname, st in state.items():
            rows = st["rows"]
            if not isinstance(rows, list) or not rows or not all(isinstance(r, str) for r in rows):
                raise KilnError(f"Layer {lname!r}: rows must be a non-empty list of strings.")
            w = len(rows[0])
            for ri, r in enumerate(rows):
                if len(r) != w:
                    raise KilnError(
                        f"Frame {fi} layer {lname!r} row {ri} has {len(r)} chars, expected {w}."
                    )
                bad = set(r) - set(palette)
                if bad:
                    raise KilnError(
                        f"Frame {fi} layer {lname!r} row {ri}: characters {sorted(bad)} not in palette."
                    )
            lsize = (w, len(rows))
            if frame_size and lsize != frame_size:
                raise KilnError(f"Layer {lname!r} is {lsize[0]}x{lsize[1]}, others are "
                                f"{frame_size[0]}x{frame_size[1]}.")
            frame_size = lsize
        assert frame_size
        if size and frame_size != size:
            raise KilnError(f"Frame {fi} is {frame_size}, frame 0 is {size}.")
        size = frame_size
        check_dims(*size)

        img = Image.new("RGBA", size, (0, 0, 0, 0))
        for lname in layer_order:
            st = state.get(lname)
            if not st:
                continue
            layer = Image.new("RGBA", size, (0, 0, 0, 0))
            px = layer.load()
            for y, row in enumerate(st["rows"]):
                ty = y + st["dy"]
                if not 0 <= ty < size[1]:
                    continue
                for x, ch in enumerate(row):
                    tx = x + st["dx"]
                    c = palette[ch]
                    if c[3] and 0 <= tx < size[0]:
                        px[tx, ty] = c
            img = Image.alpha_composite(img, layer)
        images.append(img)
        durations.append(int(fr.get("duration", default_ms)))
    return Rendered(images, durations, {"layers": layer_order})


# ---- SVG ------------------------------------------------------------------------

def render_svg(source: Any, width: int | None, height: int | None,
               durations: list[int] | None = None) -> Rendered:
    """One SVG string (1 frame) or a list of SVG strings (one per frame), rendered with resvg."""
    import resvg_py

    svgs = source if isinstance(source, list) else [source]
    if not svgs or not all(isinstance(s, str) and s.strip() for s in svgs):
        raise KilnError("svg source must be an SVG string or a list of SVG strings.")
    if len(svgs) > MAX_FRAMES:
        raise KilnError(f"Too many frames; max {MAX_FRAMES}.")
    images = []
    for i, svg in enumerate(svgs):
        if EXTERNAL_HREF_RE.search(svg):
            raise KilnError(f"SVG frame {i}: external href references are not allowed "
                            "(use inline shapes or data: URIs).")
        try:
            png = resvg_py.svg_to_bytes(
                svg_string=svg, width=width, height=height,
                shape_rendering="crisp_edges", skip_system_fonts=False,
            )
        except ValueError as exc:
            raise KilnError(f"SVG frame {i} failed to render: {exc}") from exc
        img = Image.open(io.BytesIO(bytes(png)))
        img.load()
        images.append(img.convert("RGBA"))
    return Rendered(images, durations)


# ---- dispatcher ------------------------------------------------------------------

def render(format: str, source: Any, *, width: int | None = None, height: int | None = None,
           frames: int = 1, seed: int = 0, palette: list[str] | None = None) -> Rendered:
    check_dims(width, height)
    if format == "grid":
        r = render_grid(source)
    elif format == "svg":
        r = render_svg(source, width, height)
    elif format == "pillow":
        if not width or not height:
            raise KilnError("pillow format needs width and height.")
        if not isinstance(frames, int) or not 1 <= frames <= MAX_FRAMES:
            raise KilnError(f"frames must be 1..{MAX_FRAMES}.")
        if not isinstance(source, str):
            raise KilnError("pillow source must be a Python script string.")
        imgs = sandbox.run_pillow_script(source, width=width, height=height, frames=frames,
                                         seed=seed, palette=palette or [])
        r = Rendered(imgs)
    else:
        raise KilnError(f"Unknown format {format!r}; expected one of {list(FORMATS)}.")
    _expect_size(r, width, height)
    if format != "pillow" and frames not in (None, 1) and len(r.frames) != frames:
        raise KilnError(f"frames={frames} but the {format} source has {len(r.frames)} frame(s).")
    return r


# ---- frame strip helpers ------------------------------------------------------------

def to_strip(frames: list[Image.Image]) -> Image.Image:
    w, h = frames[0].size
    strip = Image.new("RGBA", (w * len(frames), h), (0, 0, 0, 0))
    for i, f in enumerate(frames):
        strip.paste(f, (i * w, 0))
    return strip


def from_strip(strip: Image.Image, frame_width: int, frames: int) -> list[Image.Image]:
    strip = strip.convert("RGBA")
    h = strip.height
    return [strip.crop((i * frame_width, 0, (i + 1) * frame_width, h)) for i in range(frames)]


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
