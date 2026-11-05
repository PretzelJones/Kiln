"""Run an untrusted Pillow drawing script in a separate, locked-down Python process.

Isolation layers:
- fresh interpreter in isolated mode (-I: no site-packages from cwd, no PYTHON* env), empty env
- runs in a throwaway temp dir; output is collected from there and validated
- wall-clock timeout (process group killed), CPU-time / file-size / process-count rlimits
- on macOS, sandbox-exec profile: no network, no process fork, writes only to the temp dir,
  no reads under $HOME except the Python install / venv
"""

from __future__ import annotations

import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from PIL import Image

from ..util import KilnError

DEFAULT_TIMEOUT_S = 10.0
CPU_LIMIT_S = 20
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
RUNNER = Path(__file__).with_name("sandbox_runner.py")


def _seatbelt_profile(workdir: Path) -> str:
    home = str(Path.home().resolve())
    allow_read = {
        str(Path(sys.prefix).resolve()),
        str(Path(sys.base_prefix).resolve()),
        str(Path(sysconfig.get_paths()["purelib"]).resolve()),
        str(Path(sysconfig.get_paths()["platlib"]).resolve()),
        str(RUNNER.parent.resolve()),
        str(workdir.resolve()),
    }
    reads = " ".join(f'(subpath "{p}")' for p in sorted(allow_read))
    return f"""(version 1)
(allow default)
(deny network*)
(deny process-fork)
(deny file-write*)
(allow file-write* (subpath "{workdir.resolve()}") (literal "/dev/null"))
(deny file-read* (subpath "{home}"))
(allow file-read-metadata)
(allow file-read* {reads})
"""


def _limits() -> None:  # runs in the child before exec
    os.setsid()
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_S, CPU_LIMIT_S))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    try:
        resource.setrlimit(resource.RLIMIT_NPROC, (0, 0)) if sys.platform != "darwin" else None
    except (ValueError, OSError):
        pass


def run_pillow_script(script: str, *, width: int, height: int, frames: int, seed: int,
                      palette: list[str], timeout: float = DEFAULT_TIMEOUT_S) -> list[Image.Image]:
    with tempfile.TemporaryDirectory(prefix="kiln_sbx_") as td:
        work = Path(td).resolve()
        (work / "script.py").write_text(script, encoding="utf-8")
        (work / "job.json").write_text(json.dumps(
            {"width": width, "height": height, "frames": frames, "seed": seed, "palette": palette}
        ))
        cmd = [sys.executable, "-I", "-S", str(RUNNER), str(work)]
        # -S drops site, so tell the runner where Pillow lives explicitly.
        env = {"KILN_SBX_PATH": os.pathsep.join(
            {sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"]}),
            "PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}
        if sys.platform == "darwin" and shutil.which("sandbox-exec"):
            cmd = ["sandbox-exec", "-p", _seatbelt_profile(work), *cmd]
        try:
            proc = subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    preexec_fn=_limits)
        except OSError as exc:
            raise KilnError(f"Could not start sandbox: {exc}") from exc
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise KilnError(f"Pillow script timed out after {timeout:g}s.")
        if proc.returncode != 0:
            tail = err.decode("utf-8", "replace").strip().splitlines()[-8:]
            raise KilnError("Pillow script failed:\n" + "\n".join(tail))
        try:
            result = json.loads(out.decode().strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise KilnError("Pillow script produced no result.") from exc
        images = []
        for name in result["frames"]:
            p = (work / name).resolve()
            if p.parent != work or not p.is_file():
                raise KilnError("Sandbox returned an invalid frame path.")
            with Image.open(p) as im:
                if im.size != (width, height):
                    raise KilnError(f"Script produced {im.size}, expected {(width, height)}.")
                images.append(im.convert("RGBA").copy())
        if len(images) != frames:
            raise KilnError(f"Script produced {len(images)} frame(s), expected {frames}.")
        return images
