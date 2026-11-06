"""Render a rigged model's animation (with optional particles and sound) into a video asset.

The Blender work (frames) goes to a render worker when one is enabled; encoding and registering
happen in the container, so the worker needs nothing installed beyond Blender.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image

from .. import media
from ..project import Project
from ..util import KilnError, validate_name
from . import blender, ops


def _sprite_inputs(p: Project, clip: dict, job_dir: Path) -> dict[str, list[str]]:
    """Cut one or two sprite images per emitter out of the particle sprite sheet asset."""
    sheet_asset = (clip.get("sprite_sheet") or {}).get("asset")
    if not sheet_asset:
        raise KilnError("The particle clip has no sprite_sheet.asset to take sprites from.")
    e = p.get(sheet_asset)
    fw, fh = clip["sprite_sheet"].get("frame_size", [e.dimensions.get("width", 64)] * 2)
    (job_dir / "inputs").mkdir(exist_ok=True)
    out: dict[str, list[str]] = {}
    with Image.open(p.abs(e.master)) as strip:
        strip = strip.convert("RGBA")
        for kind, em in clip["emitters"].items():
            a, b = em["frames"]
            picks = [(a + b) // 2] + ([min(b, (a + b) // 2 + 1)] if not em.get("play_over_life", True) else [])
            rels = []
            for n, fr in enumerate(dict.fromkeys(picks)):
                rel = f"inputs/{kind}_{n}.png"
                strip.crop((fr * fw, 0, (fr + 1) * fw, fh)).resize((128, 128), Image.LANCZOS).save(job_dir / rel)
                rels.append(rel)
            out[kind] = rels
    return out


def video_render(p: Project, asset_id: str, video_id: str, action: str, particles: str | None = None,
                 sound: str | None = None, clips: list[str] | None = None, frame_end: int | None = None,
                 resolution: int = 540, samples: int = 14, tags: list[str] | None = None,
                 description: str = "", overwrite: bool = False, worker: str = "auto") -> dict[str, Any]:
    validate_name(video_id, "video id")
    if not 128 <= resolution <= 1080:
        raise KilnError("resolution must be between 128 and 1080.")
    if not shutil.which("ffmpeg"):
        raise KilnError("ffmpeg isn't available to encode the video.")
    e = ops._entry(p, asset_id)
    spec = ops._spec(p, e)
    clip = None
    if particles:
        pe = p.get(particles)
        if pe.type != "animation":
            raise KilnError(f"{particles!r} is a {pe.type}; expected the animation asset holding the emitter spec.")
        clip = json.loads(p.abs(pe.master).read_text())
        if not clip.get("emitters"):
            raise KilnError(f"{particles!r} has no emitters.")
    if frame_end is None:
        frame_end = int((clip or {}).get("frames") or (p.get(clips[0]).dimensions.get("frames") if clips else 49))
    sound_wav = None
    if sound:
        se = p.get(sound)
        if se.type not in ("sfx", "music", "sample"):
            raise KilnError(f"{sound!r} is a {se.type}, not a sound.")
        sound_wav = p.abs(se.master)
    links = {"models": [asset_id], "animations": list(clips or []) + ([particles] if particles else []),
             "sounds": [sound] if sound else []}
    if clip and (clip.get("sprite_sheet") or {}).get("asset"):
        links["images"] = [clip["sprite_sheet"]["asset"]]
    media._check_links(p, links)          # fail before the render, not after
    if not overwrite and video_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {video_id!r} already exists; pass overwrite=true.")

    w = blender.pick_worker(p, worker, "final")
    job_dir = blender.new_job_dir()
    try:
        shutil.copy2(p.abs(e.master), job_dir / "input.blend")
        video = {"action": action, "frame_start": 1, "frame_end": frame_end, "resolution": resolution,
                 "samples": samples, "fps": 24}
        if clip:
            video["emitters"] = {"emitters": clip["emitters"], "curves": clip["curves"], "seed": clip.get("seed", 1)}
            video["sprites"] = _sprite_inputs(p, clip, job_dir)
        job = {**ops._base_job(p, spec["category"], spec["seed"]), "mode": "open",
               "blend_in": "input.blend", "video": video}
        res = ops._run(p, job, job_dir, w)
        frames_dir = job_dir / "out" / "frames"
        if not any(frames_dir.glob("f_*.png")):
            raise KilnError("The render produced no frames.")
        mp4 = job_dir / "out" / "video.mp4"
        cmd = ["ffmpeg", "-v", "error", "-y", "-framerate", "24", "-i", str(frames_dir / "f_%04d.png")]
        if sound_wav:
            cmd += ["-i", str(sound_wav)]
        cmd += ["-vf", "tpad=stop_mode=clone:stop_duration=1.2,format=yuv420p", "-c:v", "libx264",
                "-crf", "20", "-preset", "medium"]
        cmd += ["-c:a", "aac", "-b:a", "160k", "-shortest"] if sound_wav else ["-t", f"{frame_end / 24 + 0.5:.2f}"]
        r = subprocess.run(cmd + ["-movflags", "+faststart", str(mp4)], capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise KilnError("ffmpeg failed: " + r.stderr.strip()[-200:])
        poster = frames_dir / f"f_{(frame_end // 2):04d}.png"
        vr = res.get("video", {})
        out = media.video_register(
            p, video_id, str(mp4), links=links, poster=str(poster), tags=tags,
            description=description or f"{asset_id} playing {action}.",
            render={"engine": vr.get("engine"), "machine": (res.get("machine") or {}).get("host"),
                    "device": vr.get("device"), "resolution": resolution, "samples": samples,
                    "frames": vr.get("frames"), "particles": vr.get("particles"),
                    "render_s": vr.get("seconds"), "worker": res.get("worker")},
            overwrite=overwrite)
        return {"asset_id": out["asset_id"], "revision": out["revision"], "links": out["links"],
                "duration_s": out.get("duration_s"), "worker": res.get("worker"),
                "render_s": vr.get("seconds"), "particles": vr.get("particles")}
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)
