"""kiln-worker: the only thing a render client's SSH key may run on a worker machine.

Protocol (one SSH session, no shell): the client writes a tar of the job folder (runner.py,
kiln3d.py, job.json, input .blend, ...) to stdin; the worker extracts it into a fresh temp
folder, runs `blender --background --factory-startup --python runner.py -- job.json` with a
timeout, writes a tar of out/ to stdout, and deletes the temp folder.

Install on the worker by adding ONE line to ~/.ssh/authorized_keys (see docs/RENDER_WORKERS.md):
    restrict,command="/path/to/.venv/bin/kiln-worker" ssh-ed25519 AAAA... kiln-client
`restrict` turns off port/agent/X11 forwarding and PTYs; `command=` ignores whatever the
client asked to run. Logs go to ~/.kiln-worker.log.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

MAX_IN_BYTES = 512 * 1024 * 1024
ALLOWED_TOP = {"runner.py", "kiln3d.py", "job.json", "input.blend", "model_script.py", "inputs"}


def _log(msg: str) -> None:
    try:
        with open(Path.home() / ".kiln-worker.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    except OSError:
        pass


def _safe_extract(data: bytes, dest: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        for m in tf.getmembers():
            parts = Path(m.name).parts
            if (not parts or parts[0] not in ALLOWED_TOP or m.name.startswith("/")
                    or ".." in parts or not (m.isfile() or m.isdir())):
                raise ValueError(f"refusing tar member {m.name!r}")
        tf.extractall(dest, filter="data")


def authorize(pubkey: str, blender: str | None = None) -> str:
    """Add a client's public key to ~/.ssh/authorized_keys, locked to kiln-worker."""
    import re

    key = pubkey.strip()
    if not re.fullmatch(r"(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]+( [^\n]*)?", key):
        raise SystemExit("kiln-worker --authorize: not a single OpenSSH public key line")
    exe = Path(sys.argv[0]).resolve()
    env = f"KILN_BLENDER={blender} " if blender else ""
    line = f'restrict,command="{env}{exe}" {key}'
    ssh = Path.home() / ".ssh"
    ssh.mkdir(mode=0o700, exist_ok=True)
    ak = ssh / "authorized_keys"
    existing = ak.read_text().splitlines() if ak.is_file() else []
    body = key.split()[1]
    kept = [ln for ln in existing if body not in ln]  # replace any older entry for this key
    ak.write_text("\n".join(kept + [line]) + "\n")
    ak.chmod(0o600)
    return line


def main() -> None:
    from .blender import find_blender, timeout_s

    if len(sys.argv) >= 3 and sys.argv[1] == "--authorize":
        blender = sys.argv[3] if len(sys.argv) > 3 else None
        print(authorize(sys.argv[2], blender))
        return

    data = sys.stdin.buffer.read(MAX_IN_BYTES + 1)
    if len(data) > MAX_IN_BYTES:
        sys.stderr.write("kiln-worker: job too large\n")
        sys.exit(2)
    work = Path(tempfile.mkdtemp(prefix="kiln_worker_"))
    t0 = time.time()
    try:
        _safe_extract(data, work)
        for need in ("runner.py", "kiln3d.py", "job.json"):
            if not (work / need).is_file():
                raise ValueError(f"job is missing {need}")
        exe = find_blender()
        try:
            proc = subprocess.run([exe, "--background", "--factory-startup", "--python",
                                   str(work / "runner.py"), "--", str(work / "job.json")],
                                  capture_output=True, text=True, timeout=timeout_s(), cwd=work)
            tail = (proc.stdout + proc.stderr)[-2000:]
        except subprocess.TimeoutExpired:
            tail = "blender timed out"
        out = work / "out"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:") as tf:
            if out.is_dir():
                tf.add(out, arcname="out")
            info = tarfile.TarInfo("worker.log")
            payload = tail.encode()
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
        sys.stdout.buffer.write(buf.getvalue())
        sys.stdout.buffer.flush()
        _log(f"job ok in {time.time() - t0:.1f}s from {os.environ.get('SSH_CLIENT', 'local')}")
    except Exception as exc:  # noqa: BLE001
        _log(f"job failed: {exc}")
        sys.stderr.write(f"kiln-worker: {exc}\n")
        sys.exit(1)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
