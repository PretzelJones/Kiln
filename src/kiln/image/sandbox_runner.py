"""Executed inside the sandbox. Not imported by Kiln itself.

The user script runs with these globals:
    W, H, FRAMES, SEED, PALETTE (list of '#rrggbb'), rng (random.Random(SEED)),
    Image, ImageDraw, ImageFilter, ImageChops, math, new_canvas() -> blank RGBA WxH
and must either
    define render(i) -> PIL.Image   (called once per frame), or
    set result = PIL.Image | list[PIL.Image]
"""

import json
import os
import sys

for p in os.environ.get("KILN_SBX_PATH", "").split(os.pathsep):
    if p and p not in sys.path:
        sys.path.append(p)

import math  # noqa: E402
import random  # noqa: E402

from PIL import Image, ImageChops, ImageDraw, ImageFilter  # noqa: E402


def main(work: str) -> None:
    os.chdir(work)
    job = json.load(open("job.json"))
    W, H, N = job["width"], job["height"], job["frames"]
    g = {
        "__name__": "__kiln_script__",
        "W": W, "H": H, "FRAMES": N, "SEED": job["seed"], "PALETTE": job["palette"],
        "rng": random.Random(job["seed"]),
        "Image": Image, "ImageDraw": ImageDraw, "ImageFilter": ImageFilter,
        "ImageChops": ImageChops, "math": math,
        "new_canvas": lambda: Image.new("RGBA", (W, H), (0, 0, 0, 0)),
    }
    random.seed(job["seed"])
    code = compile(open("script.py", encoding="utf-8").read(), "script.py", "exec")
    exec(code, g)
    if callable(g.get("render")):
        frames = [g["render"](i) for i in range(N)]
    elif "result" in g:
        res = g["result"]
        frames = list(res) if isinstance(res, (list, tuple)) else [res]
    else:
        raise SystemExit("Script must define render(i) or set `result`.")
    names = []
    for i, f in enumerate(frames):
        if not isinstance(f, Image.Image):
            raise SystemExit(f"Frame {i} is {type(f).__name__}, not a PIL Image.")
        name = f"frame_{i:03d}.png"
        f.convert("RGBA").save(name)
        names.append(name)
    print(json.dumps({"frames": names}))


if __name__ == "__main__":
    main(sys.argv[1])
