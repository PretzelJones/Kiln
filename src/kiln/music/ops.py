"""Music operations: compose (spec -> MIDI), render (seamless loop WAV/OGG), stems."""

from __future__ import annotations

import json
from typing import Any

import numpy as np

from .. import style as style_mod
from ..audio import analyze
from ..audio import master as amaster
from ..project import AssetEntry, Project
from ..util import KilnError, atomic_write_bytes, validate_name, write_json
from . import compose, render
from .theory import GM_PROGRAMS

DEFAULT_MUSIC_LUFS = -20.0


def _sr(p: Project) -> int:
    return int(style_mod.audio_style(p.load_style())["sample_rate"])


def _music_entry(p: Project, asset_id: str) -> AssetEntry:
    e = p.get(asset_id)
    p.adopt_asset_style(e)
    if e.type != "music":
        raise KilnError(f"{asset_id!r} is a {e.type}, not music.")
    return e


def paths(asset_id: str) -> dict[str, str]:
    return {"wav": f"exports/music/{asset_id}.wav", "ogg": f"exports/music/{asset_id}.ogg",
            "intro_wav": f"exports/music/{asset_id}.intro.wav",
            "intro_ogg": f"exports/music/{asset_id}.intro.ogg",
            "analysis": f"previews/{asset_id}.render.png",
            "stems_dir": f"exports/music/{asset_id}.stems"}


# ---- compose -------------------------------------------------------------------------------

def music_compose(p: Project, asset_id: str, spec: Any, tags: list[str] | None = None,
                  description: str = "", overwrite: bool = False) -> dict[str, Any]:
    validate_name(asset_id, "asset id")
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except json.JSONDecodeError as exc:
            raise KilnError(f"spec is not valid JSON: {exc}") from exc
    existing = p.load_manifest()["assets"].get(asset_id)
    if existing and not overwrite:
        raise KilnError(f"Asset {asset_id!r} already exists; pass overwrite=true to add a new "
                        "revision (history is kept).")
    s = compose.normalize(spec)
    notes, info = compose.generate(s)
    midi = compose.to_midi(s, notes, info)
    roll = compose.piano_roll(s, notes, info, asset_id)
    secs = info["total_ticks"] / compose.TPB * 60 / s["tempo"]
    loop_secs = (info["loop_end"] - info["loop_start"]) / compose.TPB * 60 / s["tempo"]
    meta = dict(tags=tags if tags is not None else (existing or {}).get("tags"),
                description=description or (existing or {}).get("description")
                or f"{s.get('mood', '')} {info['key'].name} {s['tempo']} bpm".strip(),
                category=str(s.get("mood", "")))
    e = p.commit_generation(
        asset_id=asset_id, type="music", spec={"kind": "music", "spec": spec, "resolved": s},
        master=midi, master_ext=".mid", preview=roll, preview_ext=".png", seed=s["seed"],
        overwrite=overwrite, revision_note="composed", needs_review=True,
        dimensions={"key": info["key"].name, "tempo": s["tempo"],
                    "time_signature": s["time_signature"],
                    "bars": info["total_ticks"] // info["bar_ticks"],
                    "duration_s": round(secs, 3), "loop_start_bar": s["loop"]["start_bar"],
                    "loop_end_bar": s["loop"]["end_bar"], "loop_seconds": round(loop_secs, 3),
                    "instruments": [{"name": i["name"], "role": i["role"],
                                     "program": "drums" if i["role"] == "drums"
                                     else GM_PROGRAMS[i["program"]]}
                                    for i in s["instruments"]],
                    "rendered_revision": None},
        **{k: v for k, v in meta.items() if v is not None},
    )
    for k in ("wav", "ogg", "intro_wav", "intro_ogg", "analysis"):  # renders are now stale
        f = p.abs(paths(asset_id)[k])
        if f.exists():
            f.unlink()
    counts = {name: len(v) for name, v in notes.items()}
    warn = [f"instrument {n!r} has no notes" for n, c in counts.items() if c == 0]
    if s["loop"]["end_bar"] < info["total_ticks"] // info["bar_ticks"]:
        warn.append("bars after loop.end_bar are in the MIDI but not in the loop render")
    return {"asset_id": e.id, "revision": e.current_revision, "midi": e.master,
            "piano_roll": e.preview, "key": info["key"].name, "tempo": s["tempo"],
            "duration_s": round(secs, 3), "loop_seconds": round(loop_secs, 3),
            "notes_per_instrument": counts, "warnings": warn,
            "next": "music_render to hear it"}


# ---- render ----------------------------------------------------------------------------------

def _target(p: Project, e: AssetEntry) -> tuple[float, float]:
    audio = style_mod.audio_style(p.load_style())
    spec = json.loads(p.abs(e.source_spec).read_text())
    t = spec.get("spec", {}).get("loudness_lufs")
    target = float(t if t is not None else audio.get("music_loudness_target_lufs",
                                                       DEFAULT_MUSIC_LUFS))
    return target, float(audio.get("true_peak_dbtp", -1.0))


def music_render(p: Project, asset_id: str) -> dict[str, Any]:
    e = _music_entry(p, asset_id)
    if not e.master.endswith(".mid"):
        raise KilnError(f"{asset_id!r} is imported audio, not a MIDI score; nothing to render.")
    sr = _sr(p)
    sc = render.read_score(p.abs(e.master).read_bytes())
    loop, linfo = render.render_loop(sc, sr)
    intro = render.render_intro(sc, sr)
    target, ceiling = _target(p, e)
    y, minfo = render.master_loop(loop, sr, target, ceiling)
    pcm = amaster.to_pcm16(y, e.seed or 0)
    m = analyze.metrics(np.vstack([pcm, pcm]), sr)  # measured as it plays: looped
    m["duration_s"] = round(len(pcm) / sr, 4)
    m.update(render.seam_metrics(pcm.astype(np.float64) / 32768, sr))
    m["warnings"] = [w for w in m["warnings"] if not w.startswith("endpoint")]  # loops don't fade
    if not m["seam_ok"]:
        m["warnings"].append("loop seam discontinuity - check the seam panel")
    pth = paths(e.id)
    atomic_write_bytes(p.abs(pth["wav"]), amaster.wav_bytes(pcm, sr))
    atomic_write_bytes(p.abs(pth["ogg"]), amaster.ogg_bytes(pcm, sr))
    png = render.plot_music(pcm, sr, e.id, m)
    atomic_write_bytes(p.abs(pth["analysis"]), png)
    out = {"asset_id": e.id, "revision": e.current_revision, "wav": pth["wav"], "ogg": pth["ogg"],
           "analysis_png": pth["analysis"], "piano_roll": e.preview, **linfo,
           "mastering": minfo, "soundfont": render.soundfont_path().name, "metrics": m}
    if intro is not None and len(intro):
        ipcm = amaster.to_pcm16(intro * 10 ** (minfo["gain_db"] / 20), (e.seed or 0) + 1)
        atomic_write_bytes(p.abs(pth["intro_wav"]), amaster.wav_bytes(ipcm, sr))
        atomic_write_bytes(p.abs(pth["intro_ogg"]), amaster.ogg_bytes(ipcm, sr))
        out.update(intro_wav=pth["intro_wav"], intro_ogg=pth["intro_ogg"])
    p.update_dimensions(e.id, {
        "rendered_revision": e.current_revision, "loop_samples": linfo["loop_samples"],
        "sample_rate": sr, "lufs": m["lufs"], "peak_dbfs": m["peak_dbfs"],
        "render_gain_db": minfo["gain_db"], "soundfont": out["soundfont"]})
    out["_png"] = png
    return out


# ---- stems -------------------------------------------------------------------------------------

def music_stems(p: Project, asset_id: str) -> dict[str, Any]:
    """Each instrument rendered alone with the same loop method and the same gain as the full
    mix, so stems line up sample-for-sample and sum back to (almost) the mix."""
    e = _music_entry(p, asset_id)
    if e.dimensions.get("rendered_revision") != e.current_revision:
        music_render(p, asset_id).pop("_png", None)
        e = p.get(asset_id)
    sr = _sr(p)
    sc = render.read_score(p.abs(e.master).read_bytes())
    gain = float(e.dimensions["render_gain_db"])
    pth = paths(e.id)
    sdir = p.abs(pth["stems_dir"])
    if sdir.exists():
        import shutil

        shutil.rmtree(sdir)
    stems, total = [], None
    for name, _setup, events in sc.tracks:
        if not any(m.type == "note_on" and m.velocity > 0 for _, m in events):
            continue
        loop, _ = render.render_loop(sc, sr, [name])
        y = loop * 10 ** (gain / 20)
        peak = float(np.max(np.abs(y)))
        total = y if total is None else total + y
        pcm = amaster.to_pcm16(np.clip(y, -1, 1), (e.seed or 0) + len(stems) + 7)
        import re

        safe = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        safe = safe if safe and safe[0].isalpha() else f"track{len(stems)}"
        rel_wav = f"{pth['stems_dir']}/{safe}.wav"
        rel_ogg = f"{pth['stems_dir']}/{safe}.ogg"
        atomic_write_bytes(p.abs(rel_wav), amaster.wav_bytes(pcm, sr))
        atomic_write_bytes(p.abs(rel_ogg), amaster.ogg_bytes(pcm, sr))
        stems.append({"name": safe, "wav": rel_wav, "ogg": rel_ogg,
                      "peak_dbfs": round(20 * np.log10(peak), 2) if peak > 0 else None,
                      "lufs": round(amaster.lufs(np.vstack([y, y]), sr), 2),
                      "clipped": peak > 1.0})
    import soundfile as sf

    mix, _ = sf.read(p.abs(pth["wav"]), dtype="float64", always_2d=True)
    n = min(len(mix), len(total)) if total is not None else 0
    err_db = None
    if n:
        resid = mix[:n] - total[:n]
        err_db = round(10 * np.log10((np.mean(resid ** 2) + 1e-20) / (np.mean(mix[:n] ** 2) + 1e-20)), 1)
    manifest = {"asset_id": e.id, "revision": e.current_revision, "sample_rate": sr,
                "loop_samples": e.dimensions.get("loop_samples"), "gain_db": gain,
                "stems": stems, "sum_vs_mix_error_db": err_db,
                "note": "Play all stems from the same sample position; they share the mix gain "
                        "and loop length. Residual vs the mix comes from the mix's limiter."}
    write_json(p.abs(f"{pth['stems_dir']}/stems.json"), manifest)
    return {**manifest, "stems_json": f"{pth['stems_dir']}/stems.json"}
