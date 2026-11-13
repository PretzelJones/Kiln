"""Pure-Python helpers for an inked, hand-drawn SVG look (no kiln imports; used in sandbox scripts)."""

import math
import random


def wobble(points, amount=1.0, seed=0, step=4.0):
    """Resample a polyline every `step` px and jitter each point by up to `amount` px (seeded)."""
    r = random.Random(seed)
    pts = [(float(x), float(y)) for x, y in points]
    out = [pts[0]]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        n = max(1, int(math.hypot(x1 - x0, y1 - y0) / step))
        for k in range(1, n + 1):
            t = k / n
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    return [out[0]] + [(x + r.uniform(-amount, amount), y + r.uniform(-amount, amount))
                       for x, y in out[1:-1]] + ([out[-1]] if len(out) > 1 else [])


def stroke_poly(points, widths=2.0, wobble_amount=0.0, seed=0, fill="#000", step=4.0):
    """Variable-width stroke as a filled <path>. widths: number, list (spread along the path)
    or f(t in 0..1) -> width. wobble_amount > 0 jitters the centerline first."""
    pts = wobble(points, wobble_amount, seed, step) if wobble_amount else [
        (float(x), float(y)) for x, y in points]
    if len(pts) < 2:
        raise ValueError("stroke_poly needs at least 2 points")
    cum = [0.0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(x1 - x0, y1 - y0))
    total = cum[-1] or 1.0

    def width_at(t):
        if callable(widths):
            return float(widths(t))
        if isinstance(widths, (int, float)):
            return float(widths)
        f = t * (len(widths) - 1)
        i = min(int(f), len(widths) - 2)
        return widths[i] + (widths[i + 1] - widths[i]) * (f - i)

    left, right = [], []
    for i, (x, y) in enumerate(pts):
        a, b = pts[max(i - 1, 0)], pts[min(i + 1, len(pts) - 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        d = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / d, dx / d
        h = max(width_at(cum[i] / total), 0.0) / 2
        left.append((x + nx * h, y + ny * h))
        right.append((x - nx * h, y - ny * h))
    ring = left + right[::-1]
    d = "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in ring) + " Z"
    return f'<path d="{d}" fill="{fill}"/>'


def ink_filter(id="ink", freq=0.04, scale=2.0, seed=1, grain=0.8):
    """<defs> snippet: displacement wobble + paper grain. Use filter="url(#ink)" on a <g>."""
    return (f'<defs><filter id="{id}" x="-5%" y="-5%" width="110%" height="110%">'
            f'<feTurbulence type="fractalNoise" baseFrequency="{freq}" numOctaves="2" '
            f'seed="{seed}" result="n"/>'
            f'<feDisplacementMap in="SourceGraphic" in2="n" scale="{scale}" result="d"/>'
            f'<feTurbulence type="fractalNoise" baseFrequency="{grain}" numOctaves="1" '
            f'seed="{seed + 1}" result="g"/>'
            f'<feColorMatrix in="g" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  '
            f'0 0 0 3 -0.5" result="m"/>'
            f'<feComposite in="d" in2="m" operator="in"/></filter></defs>')
