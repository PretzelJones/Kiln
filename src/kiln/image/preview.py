"""Preview sheets: upscaled frames on light/dark/checker, GIFs, strips, contact sheets."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw, ImageFont

LIGHT = (236, 236, 228, 255)
DARK = (28, 28, 36, 255)
CHECK_A, CHECK_B = (200, 200, 200, 255), (150, 150, 150, 255)
SHEET_BG = (60, 60, 70, 255)
LABEL = (235, 235, 235, 255)
PREVIEW_SCALE = 8
MAX_CELL = 512  # big images (backgrounds) get a smaller scale so sheets stay viewable


def scale_for(w: int, h: int, want: int = PREVIEW_SCALE, max_cell: int = MAX_CELL) -> int:
    return max(1, min(want, max_cell // max(w, h)))


def upscale(img: Image.Image, s: int) -> Image.Image:
    return img.resize((img.width * s, img.height * s), Image.Resampling.NEAREST) if s != 1 else img


def checker(size: tuple[int, int], cell: int = 8) -> Image.Image:
    img = Image.new("RGBA", size, CHECK_A)
    d = ImageDraw.Draw(img)
    for y in range(0, size[1], cell):
        for x in range(0, size[0], cell):
            if (x // cell + y // cell) % 2:
                d.rectangle([x, y, x + cell - 1, y + cell - 1], fill=CHECK_B)
    return img


def on_bg(img: Image.Image, bg: str, cell: int = 8) -> Image.Image:
    base = checker(img.size, cell) if bg == "checker" else Image.new(
        "RGBA", img.size, LIGHT if bg == "light" else DARK)
    return Image.alpha_composite(base, img)


def _font(size: int = 12):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def preview_sheet(frames: list[Image.Image], title: str = "") -> Image.Image:
    """Rows: light / dark / checker at 8x, then a 1x + 2x row for readability.
    Columns: frames."""
    w, h = frames[0].size
    s = scale_for(w, h)
    cw, ch = w * s, h * s
    pad, label_w, head = 8, 64, 22
    n = len(frames)
    small_h = max(h * 2, 16)
    W = label_w + n * (cw + pad) + pad
    H = head + 3 * (ch + pad) + small_h + 2 * pad
    sheet = Image.new("RGBA", (W, H), SHEET_BG)
    d = ImageDraw.Draw(sheet)
    f = _font(12)
    d.text((pad, 4), f"{title}  {w}x{h}  x{s}  {n} frame(s)", fill=LABEL, font=f)
    for ri, bg in enumerate(("light", "dark", "checker")):
        y = head + ri * (ch + pad)
        d.text((pad, y + ch // 2 - 6), bg, fill=LABEL, font=f)
        for fi, fr in enumerate(frames):
            x = label_w + fi * (cw + pad)
            sheet.paste(on_bg(upscale(fr, s), bg, max(4, s)), (x, y))
    y = head + 3 * (ch + pad)
    d.text((pad, y + 2), "1x / 2x", fill=LABEL, font=f)
    x = label_w
    for fr in frames:
        for k in (1, 2):
            t = on_bg(upscale(fr, k), "light", 4)
            sheet.paste(t, (x, y))
            x += t.width + 4
        x += 8
    return sheet


def smooth_sheet(frames: list[Image.Image], title: str = "", display_px: int = 128,
                 max_side: int = 1024) -> Image.Image:
    """Non-pixel art: each frame at full size (smooth downscale only above max_side) on a
    checkerboard, and a row at in-app size (long side display_px) on light."""
    def fit(im: Image.Image, side: int) -> Image.Image:
        k = side / max(im.size)
        if k >= 1:
            return im
        return im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))),
                         Image.Resampling.LANCZOS)
    big = [fit(f, max_side) for f in frames]
    small = [fit(f, display_px) if max(f.size) > display_px else f for f in frames]
    pad, head = 8, 22
    W = pad + sum(b.width + pad for b in big)
    row2 = max(s.height for s in small)
    H = head + max(b.height for b in big) + pad + row2 + 2 * pad + 14
    sheet = Image.new("RGBA", (max(W, pad + sum(s.width + pad for s in small)), H), SHEET_BG)
    d = ImageDraw.Draw(sheet)
    w, h = frames[0].size
    d.text((pad, 4), f"{title}  {w}x{h}  smooth  {len(frames)} frame(s)", fill=LABEL, font=_font(12))
    x = pad
    for b in big:
        sheet.paste(on_bg(b, "checker", 12), (x, head))
        x += b.width + pad
    y = head + max(b.height for b in big) + pad
    d.text((pad, y), f"in-app {display_px}px", fill=LABEL, font=_font(11))
    x = pad
    for s in small:
        sheet.paste(on_bg(s, "light", 4), (x, y + 14))
        x += s.width + pad
    return sheet


def frame_strip(frames: list[Image.Image]) -> Image.Image:
    w, h = frames[0].size
    s = scale_for(w, h)
    pad = 4
    strip = Image.new("RGBA", (len(frames) * (w * s + pad) + pad, h * s + 2 * pad + 14), SHEET_BG)
    d = ImageDraw.Draw(strip)
    for i, fr in enumerate(frames):
        x = pad + i * (w * s + pad)
        strip.paste(on_bg(upscale(fr, s), "checker", max(4, s)), (x, pad))
        d.text((x + 2, h * s + pad + 1), str(i), fill=LABEL, font=_font(11))
    return strip


def animated_gif(frames: list[Image.Image], durations: list[int], bg: str = "checker") -> bytes:
    w, h = frames[0].size
    s = scale_for(w, h)
    rendered = [on_bg(upscale(f, s), bg, max(4, s)).convert("RGB") for f in frames]
    buf = io.BytesIO()
    rendered[0].save(buf, format="GIF", save_all=True, append_images=rendered[1:],
                     duration=durations, loop=0, disposal=2, optimize=False)
    return buf.getvalue()


def contact_sheet(items: list[tuple[str, Image.Image]], cell: int = 192) -> Image.Image:
    """Side-by-side at a shared integer scale (so relative pixel sizes stay honest),
    on dark and light, with a 1x row."""
    max_side = max(max(im.size) for _, im in items)
    s = max(1, cell // max_side)
    pad, head = 10, 18
    cols = [(name, im, upscale(im, s)) for name, im in items]
    W = pad + sum(max(big.width, 80) + pad for _, _, big in cols)
    big_h = max(big.height for _, _, big in cols)
    small_h = max(im.height for _, im, _ in cols)
    H = head + 2 * (big_h + pad) + small_h + 2 * pad + 4
    sheet = Image.new("RGBA", (W, H), SHEET_BG)
    d = ImageDraw.Draw(sheet)
    x = pad
    for name, im, big in cols:
        colw = max(big.width, 80)
        d.text((x, 2), f"{name} {im.width}x{im.height}", fill=LABEL, font=_font(11))
        for ri, bg in enumerate(("dark", "light")):
            y = head + ri * (big_h + pad) + (big_h - big.height)  # bottom-align (shared ground line)
            sheet.paste(on_bg(big, bg), (x, y))
        sheet.paste(on_bg(im, "light", 2), (x, head + 2 * (big_h + pad) + (small_h - im.height)))
        x += colw + pad
    return sheet


def repeat_preview(tile: Image.Image, n: int = 3) -> Image.Image:
    w, h = tile.size
    out = Image.new("RGBA", (w * n, h * n), (0, 0, 0, 0))
    for y in range(n):
        for x in range(n):
            out.paste(tile, (x * w, y * h))
    return out


def tileset_sheet(tiles: list[tuple[str, Image.Image]]) -> Image.Image:
    """Each tile as a 3x3 repeat (seams visible), upscaled, labelled; plus the raw tiles at 1x."""
    w, h = tiles[0][1].size
    s = scale_for(w * 3, h * 3, want=PREVIEW_SCALE, max_cell=384)
    pad, head = 10, 16
    cell_w, cell_h = w * 3 * s, h * 3 * s
    cols = min(4, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    W = pad + cols * (cell_w + pad)
    H = rows * (cell_h + head + pad) + pad + h * 2 + pad
    sheet = Image.new("RGBA", (W, H), SHEET_BG)
    d = ImageDraw.Draw(sheet)
    for i, (name, t) in enumerate(tiles):
        cx, cy = pad + (i % cols) * (cell_w + pad), pad + (i // cols) * (cell_h + head + pad)
        d.text((cx, cy), f"{i}: {name}", fill=LABEL, font=_font(11))
        sheet.paste(on_bg(upscale(repeat_preview(t), s), "checker", max(4, s)), (cx, cy + head))
    x, y = pad, rows * (cell_h + head + pad) + pad
    for _, t in tiles:
        sheet.paste(on_bg(upscale(t, 2), "light", 4), (x, y))
        x += w * 2 + 4
    return sheet


def background_sheet(composite: Image.Image, layers: list[tuple[str, Image.Image]]) -> Image.Image:
    w, h = composite.size
    s = scale_for(w, h, want=4, max_cell=640)
    pad, head = 10, 16
    big = upscale(composite, s)
    thumb_s = max(1, s // 2)
    thumbs = [(n, upscale(im, thumb_s)) for n, im in layers]
    tw = max(t.width for _, t in thumbs)
    th = max(t.height for _, t in thumbs)
    cols = max(1, (big.width + pad) // (tw + pad))
    rows = (len(thumbs) + cols - 1) // cols
    W = max(big.width, cols * (tw + pad)) + 2 * pad
    H = head + big.height + pad + rows * (th + head + pad) + pad
    sheet = Image.new("RGBA", (W, H), SHEET_BG)
    d = ImageDraw.Draw(sheet)
    d.text((pad, 2), f"composite {w}x{h} x{s}", fill=LABEL, font=_font(11))
    sheet.paste(on_bg(big, "checker", 8), (pad, head))
    for i, (n, t) in enumerate(thumbs):
        x = pad + (i % cols) * (tw + pad)
        y = head + big.height + pad + (i // cols) * (th + head + pad)
        d.text((x, y), f"{i}: {n}", fill=LABEL, font=_font(11))
        sheet.paste(on_bg(t, "checker", 8), (x, y + head))
    return sheet


def parallax_gif(layers: list[tuple[Image.Image, float]], steps: int = 24, speed: int = 4) -> bytes:
    w, h = layers[0][0].size
    s = scale_for(w, h, want=2, max_cell=480)
    out = []
    for k in range(steps):
        frame = Image.new("RGBA", (w, h), DARK)
        for img, factor in layers:
            dx = int(round(k * speed * factor)) % w
            shifted = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            shifted.paste(img, (-dx, 0))
            shifted.paste(img, (w - dx, 0))
            frame = Image.alpha_composite(frame, shifted)
        out.append(upscale(frame, s).convert("RGB"))
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:], duration=80, loop=0)
    return buf.getvalue()
