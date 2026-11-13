"""Executed inside the sandbox. Not imported by Kiln itself.

The user script runs with these globals:
    W, H, FRAMES, SEED, PALETTE (list of '#rrggbb'), rng (random.Random(SEED)),
    Image, ImageDraw, ImageFilter, ImageChops, math, new_canvas() -> blank RGBA WxH,
    svg_image(svg_str) -> RGBA Image (WxH), wobble, stroke_poly, ink_filter (see svg_ink.py)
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import io  # noqa: E402

import resvg_py  # noqa: E402,F401  (load the native module before the audit hook)
import svg_ink  # noqa: E402


_BLOCKED_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
                   "os.fork", "os.forkpty", "pty.spawn", "ctypes.dlopen", "ctypes.dlsym",
                   "ctypes.cdata", "_ctypes", "socket.", "os.kill", "os.putenv")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _lock_down(work: str) -> None:
    """Audit hook installed right before the user script runs (defense in depth on top of
    sandbox-exec / bubblewrap): no new processes, no native code, no sockets, and no writes
    outside the job folder. Hooks can't be removed once added."""
    def hook(event, args):
        if event.startswith(_BLOCKED_EVENTS):
            raise PermissionError(f"blocked in the Kiln sandbox: {event}")
        if event == "open" and args:
            path, mode, flags = (list(args) + [None, None])[:3]
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & _WRITE_FLAGS)
            if writing and isinstance(path, (str, bytes, os.PathLike)):
                real = os.path.realpath(os.fsdecode(path))
                if real != work and not real.startswith(work + os.sep):
                    raise PermissionError(f"blocked in the Kiln sandbox: write to {real}")
        if event in ("os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.symlink",
                     "os.link", "shutil.rmtree") and args:
            real = os.path.realpath(os.fsdecode(args[0]))
            if real != work and not real.startswith(work + os.sep):
                raise PermissionError(f"blocked in the Kiln sandbox: {event} {real}")
    sys.addaudithook(hook)


def main(work: str) -> None:
    os.chdir(work)
    job = json.load(open("job.json"))
    W, H, N = job["width"], job["height"], job["frames"]
    def svg_image(svg):
        png = resvg_py.svg_to_bytes(svg_string=svg, width=W, height=H, skip_system_fonts=False)
        return Image.open(io.BytesIO(bytes(png))).convert("RGBA")

    g = {
        "__name__": "__kiln_script__",
        "W": W, "H": H, "FRAMES": N, "SEED": job["seed"], "PALETTE": job["palette"],
        "rng": random.Random(job["seed"]),
        "Image": Image, "ImageDraw": ImageDraw, "ImageFilter": ImageFilter,
        "ImageChops": ImageChops, "math": math,
        "svg_image": svg_image, "wobble": svg_ink.wobble, "stroke_poly": svg_ink.stroke_poly,
        "ink_filter": svg_ink.ink_filter,
        "new_canvas": lambda: Image.new("RGBA", (W, H), (0, 0, 0, 0)),
    }
    random.seed(job["seed"])
    code = compile(open("script.py", encoding="utf-8").read(), "script.py", "exec")
    _lock_down(os.path.realpath(work))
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
