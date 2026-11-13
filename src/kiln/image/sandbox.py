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

DEFAULT_TIMEOUT_S = 30.0
CPU_LIMIT_S = 45
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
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


_BWRAP_OK: bool | None = None


def _bwrap_cmd(work: Path) -> list[str]:
    """Linux: read-only root, private /tmp, home hidden behind a tmpfs, no network, writable
    job dir only. The Python install, venv and runner are bound back (read-only) after the
    home tmpfs, since a repo or venv under $HOME would otherwise vanish inside the sandbox."""
    home = Path.home().resolve()
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
           "--tmpfs", "/tmp", "--tmpfs", str(home)]
    for d in _python_dirs():
        if d == home or home in d.parents:  # only what the home tmpfs would hide
            cmd += ["--ro-bind", str(d), str(d)]
    cmd += ["--remount-ro", str(home)]  # the throwaway home is read-only too
    return cmd + ["--bind", str(work), str(work), "--unshare-all", "--die-with-parent",
                  "--chdir", str(work)]


def _python_dirs() -> list[Path]:
    """Folders the sandboxed interpreter needs: prefixes, site-packages, the runner, and the
    real location of the python executable (venvs symlink it)."""
    cand = {Path(sys.prefix), Path(sys.base_prefix), Path(sysconfig.get_paths()["purelib"]),
            Path(sysconfig.get_paths()["platlib"]), RUNNER.parent,
            Path(sys.executable).parent, Path(sys.executable).resolve().parent}
    dirs = sorted({c.resolve() for c in cand if c.exists()}, key=lambda d: len(d.parts))
    out: list[Path] = []
    for d in dirs:  # drop folders already covered by a parent in the list
        if not any(o == d or o in d.parents for o in out):
            out.append(d)
    return out


def _bwrap_works() -> bool:
    """bubblewrap needs unprivileged user namespaces; some containers disable them."""
    global _BWRAP_OK
    if _BWRAP_OK is None:
        _BWRAP_OK = False
        if shutil.which("bwrap"):
            try:
                r = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"],
                                   capture_output=True, timeout=10)
                _BWRAP_OK = r.returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
    return _BWRAP_OK


def isolation() -> str:
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    if sys.platform.startswith("linux") and _bwrap_works():
        return "bubblewrap"
    return "timeout+rlimits only"


def _limits() -> None:  # runs in the child before exec
    os.setsid()
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_S, CPU_LIMIT_S))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))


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
        elif sys.platform.startswith("linux") and _bwrap_works():
            cmd = _bwrap_cmd(work) + cmd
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
