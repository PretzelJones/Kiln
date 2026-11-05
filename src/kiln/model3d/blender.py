"""Find Blender, run jobs one at a time (queued), local or on a remote worker, log render times.

Workers file (<project>/workers.json, or $KILN_WORKERS):
{
  "workers": [
    {"name": "studio-pc", "transport": "ssh", "host": "me@studio-pc.local",
     "blender": "/usr/bin/blender", "workdir": "/tmp/kiln-jobs", "enabled": true,
     "use_for": ["final"]},
    {"name": "loopback", "transport": "local", "blender": "/opt/homebrew/bin/blender",
     "workdir": "/tmp/kiln-loopback", "enabled": false, "use_for": ["final"]}
  ]
}
'ssh' needs key-based login (BatchMode, no password prompts) and Blender on the worker.
'local' runs the job in a separate directory on this machine through the same bundle path
(useful for testing a worker setup).
"""

from __future__ import annotations

import fcntl
import json
import os
import platform
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..project import Project
from ..util import KilnError, read_json, write_json

HERE = Path(__file__).resolve().parent
DEFAULT_TIMEOUT_S = 900  # the first Cycles run on a machine compiles GPU kernels (~2 min)
MAC_APP = "/Applications/Blender.app/Contents/MacOS/Blender"
_inproc = threading.Lock()


def find_blender() -> str:
    env = os.environ.get("KILN_BLENDER")
    if env:
        if not Path(env).is_file():
            raise KilnError(f"KILN_BLENDER points to {env}, which doesn't exist.")
        return env
    exe = shutil.which("blender")
    if exe:
        return exe
    if Path(MAC_APP).is_file():
        return MAC_APP
    raise KilnError("Blender not found. Set KILN_BLENDER, put `blender` on PATH, or install "
                    "Blender.app (macOS: brew install --cask blender).")


def timeout_s() -> float:
    return float(os.environ.get("KILN_BLENDER_TIMEOUT", DEFAULT_TIMEOUT_S))


def new_job_dir() -> Path:
    d = Path(tempfile.mkdtemp(prefix="kiln_bl_"))
    shutil.copy2(HERE / "runner.py", d / "runner.py")
    shutil.copy2(HERE / "kiln3d.py", d / "kiln3d.py")
    return d


class _Queue:
    """One Blender job at a time per machine: in-process lock + lock file across processes."""

    def __init__(self, lock_path: Path):
        self.lock_path = lock_path

    def __enter__(self):
        self.t0 = time.time()
        _inproc.acquire()
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.lock_path, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        self.waited = time.time() - self.t0
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()
        _inproc.release()


def _read_result(job_dir: Path, proc_out: str) -> dict:
    rp = job_dir / "out" / "result.json"
    if not rp.is_file():
        tail = "\n".join(proc_out.strip().splitlines()[-15:])
        raise KilnError(f"Blender produced no result. Output tail:\n{tail}")
    res = read_json(rp)
    if not res.get("ok"):
        raise KilnError(f"Blender job failed: {res.get('error')}\n{res.get('traceback', '')[-1500:]}")
    return res


def run_local(project: Project, job_dir: Path) -> dict:
    exe = find_blender()
    with _Queue(project.root / ".kiln" / "blender.lock") as q:
        t0 = time.time()
        try:
            proc = subprocess.run(
                [exe, "--background", "--factory-startup", "--python", str(job_dir / "runner.py"),
                 "--", str(job_dir / "job.json")],
                capture_output=True, text=True, timeout=timeout_s(), cwd=job_dir)
        except subprocess.TimeoutExpired as exc:
            raise KilnError(f"Blender job timed out after {timeout_s():g} s "
                            "(set KILN_BLENDER_TIMEOUT to raise it).") from exc
        res = _read_result(job_dir, (proc.stdout or "") + (proc.stderr or ""))
        res["wall_s"] = round(time.time() - t0, 3)
        res["queue_wait_s"] = round(q.waited, 3)
        res["machine"] = machine_info()
        res["worker"] = "local"
    return res


# ---- remote workers -----------------------------------------------------------------------------

def workers_path(project: Project) -> Path:
    return Path(os.environ.get("KILN_WORKERS", project.root / "workers.json"))


def load_workers(project: Project) -> list[dict]:
    p = workers_path(project)
    if not p.is_file():
        return []
    data = read_json(p)
    ws = data.get("workers", []) if isinstance(data, dict) else []
    for w in ws:
        if w.get("transport") not in ("ssh", "local", "pipe") or not w.get("name"):
            raise KilnError(f"workers.json: each worker needs a name and transport "
                            f"ssh|local|pipe: {w}")
    return ws


def pick_worker(project: Project, worker: str | None, purpose: str) -> dict | None:
    """worker: None/'local' -> local; 'auto' -> first enabled worker for `purpose`; or a name."""
    if worker in (None, "local"):
        return None
    ws = load_workers(project)
    if worker == "auto":
        return next((w for w in ws if w.get("enabled", True)
                     and purpose in w.get("use_for", ["final"])), None)
    w = next((w for w in ws if w["name"] == worker), None)
    if w is None:
        raise KilnError(f"No worker named {worker!r} in {workers_path(project)}.")
    return w


def _tar_dir(d: Path) -> bytes:
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:") as tf:
        for f in sorted(d.iterdir()):
            if f.name != "out":
                tf.add(f, arcname=f.name)
    return buf.getvalue()


def _untar_out(data: bytes, job_dir: Path) -> str:
    import io
    import tarfile

    if (job_dir / "out").exists():
        shutil.rmtree(job_dir / "out")
    log = ""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        for m in tf.getmembers():
            if m.name == "worker.log":
                log = tf.extractfile(m).read().decode(errors="replace")
                continue
            parts = Path(m.name).parts
            if not parts or parts[0] != "out" or ".." in parts or not (m.isfile() or m.isdir()):
                raise KilnError(f"Worker sent an unexpected file: {m.name!r}")
        tf.extractall(job_dir, members=[m for m in tf.getmembers() if m.name != "worker.log"],
                      filter="data")
    return log


def run_remote(project: Project, job_dir: Path, w: dict) -> dict:
    """transport 'ssh': one SSH session to a worker whose key is forced to run kiln-worker
    (tar in on stdin, tar of out/ back on stdout). 'pipe': the same protocol through a local
    command (testing). 'local': copy to a separate folder and run Blender here (testing)."""
    t0 = time.time()
    with _Queue(project.root / ".kiln" / f"worker_{w['name']}.lock") as q:
        if w["transport"] == "local":
            rd = Path(w.get("workdir", "/tmp/kiln-loopback")) / f"kiln_{uuid.uuid4().hex[:10]}"
            rd.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(job_dir, rd)
            try:
                proc = subprocess.run(
                    [w.get("blender", find_blender()), "--background", "--factory-startup",
                     "--python", str(rd / "runner.py"), "--", str(rd / "job.json")],
                    capture_output=True, text=True, timeout=timeout_s(), cwd=rd)
            except subprocess.TimeoutExpired as exc:
                raise KilnError(f"Worker {w['name']} timed out.") from exc
            if (job_dir / "out").exists():
                shutil.rmtree(job_dir / "out")
            if (rd / "out").exists():
                shutil.copytree(rd / "out", job_dir / "out")
            shutil.rmtree(rd, ignore_errors=True)
            out = (proc.stdout or "") + (proc.stderr or "")
        else:
            if w["transport"] == "ssh":
                host = w.get("host")
                if not host:
                    raise KilnError(f"Worker {w['name']} needs a host.")
                cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                       "-o", "ServerAliveInterval=30"]
                if w.get("identity_file"):
                    cmd += ["-i", os.path.expanduser(w["identity_file"]), "-o", "IdentitiesOnly=yes"]
                if w.get("port"):
                    cmd += ["-p", str(w["port"])]
                cmd += [host, "kiln-worker"]  # the key's forced command decides what runs
            else:  # pipe
                cmd = list(w.get("command") or [])
                if not cmd:
                    raise KilnError(f"Worker {w['name']} (pipe) needs a command.")
            try:
                proc = subprocess.run(cmd, input=_tar_dir(job_dir), capture_output=True,
                                      timeout=timeout_s() + 120)
            except subprocess.TimeoutExpired as exc:
                raise KilnError(f"Worker {w['name']} timed out.") from exc
            if proc.returncode != 0:
                err = proc.stderr.decode(errors="replace").strip()[-400:]
                raise KilnError(f"Worker {w['name']} failed (exit {proc.returncode}): {err}")
            out = _untar_out(proc.stdout, job_dir)
        res = _read_result(job_dir, out)
        res["wall_s"] = round(time.time() - t0, 3)
        res["queue_wait_s"] = round(q.waited, 3)
        res["worker"] = w["name"]
        res["machine"] = {"host": w.get("host") or w["name"], "worker": w["name"]}
    return res


def run_job(project: Project, job_dir: Path, worker: dict | None = None,
            fallback_local: bool = True) -> dict:
    if worker is None:
        return run_local(project, job_dir)
    try:
        return run_remote(project, job_dir, worker)
    except KilnError as exc:
        if not fallback_local:
            raise
        res = run_local(project, job_dir)
        res.setdefault("warnings", []).append(
            f"worker {worker['name']} failed ({str(exc)[:200]}); rendered locally instead")
        return res


# ---- machine info + render log ---------------------------------------------------------------------

def machine_info() -> dict:
    info = {"host": socket.gethostname(), "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine()}
    if platform.system() == "Darwin":
        try:
            info["cpu"] = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                         capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:  # noqa: BLE001
            pass
    return info


def log_renders(project: Project, asset_id: str, res: dict, purpose: str) -> list[dict]:
    """Append each render pass's timing to <project>/renders.json."""
    path = project.root / "renders.json"
    data = read_json(path) if path.is_file() else {"renders": []}
    machine = res.get("machine", {})
    device = res.get("device", {})
    entries = []
    for mode, t in (res.get("preview", {}) or {}).get("times", {}).items():
        eng = t["engine"]
        dev = (device.get("cycles_device", "CPU") if eng == "CYCLES"
               else "GPU (rasterizer)")
        e = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "asset_id": asset_id, "purpose": purpose,
             "pass": mode, "engine": eng, "device": dev, "frames": t["frames"],
             "resolution": t["size"], "seconds": t["seconds"],
             "seconds_per_frame": round(t["seconds"] / max(1, t["frames"]), 3),
             "machine": machine.get("host"), "cpu": machine.get("cpu"),
             "worker": res.get("worker", "local"), "blender": res.get("blender")}
        entries.append(e)
    for op in ("bake",):
        if op in res.get("times", {}):
            entries.append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "asset_id": asset_id,
                            "purpose": op, "pass": op, "engine": "CYCLES",
                            "device": device.get("cycles_device", "CPU"),
                            "seconds": res["times"][op], "machine": machine.get("host"),
                            "worker": res.get("worker", "local"), "blender": res.get("blender")})
    data["renders"] = (data.get("renders", []) + entries)[-2000:]
    write_json(path, data)
    return entries


def render_summary(project: Project) -> dict:
    path = project.root / "renders.json"
    if not path.is_file():
        return {}
    out: dict[str, dict] = {}
    for e in read_json(path).get("renders", []):
        key = f"{e.get('machine')}|{e['engine']}|{e.get('resolution')}"
        s = out.setdefault(key, {"machine": e.get("machine"), "engine": e["engine"],
                                 "device": e.get("device"), "resolution": e.get("resolution"),
                                 "runs": 0, "spf": []})
        s["runs"] += 1
        if "seconds_per_frame" in e:
            s["spf"].append(e["seconds_per_frame"])
    for s in out.values():
        spf = sorted(s.pop("spf"))
        s["median_seconds_per_frame"] = spf[len(spf) // 2] if spf else None
    return {"by_machine_engine": list(out.values())}
