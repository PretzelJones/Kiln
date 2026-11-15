"""Sample import (CC0 / public domain only) and processing chains."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .. import style as style_mod
from ..project import AssetEntry, Project
from ..util import KilnError, atomic_write_bytes, validate_name
from . import analyze, dsp, master, synth

MAX_IMPORT_BYTES = 200 * 1024 * 1024
MAX_SECONDS = 600
MAX_LAYER_DEPTH = 4

# canonical license -> accepted spellings (lowercased, punctuation collapsed)
LICENSES = {
    "CC0-1.0": {"cc0", "cc0 1 0", "cc0 1 0 universal", "cc zero", "creative commons zero",
                "creative commons 0", "cc0 universal", "publicdomain zero"},
    "Public-Domain": {"public domain", "pd", "publicdomain", "public domain mark",
                      "pdm", "pdm 1 0", "public domain mark 1 0"},
}


def normalize_license(text: str) -> str:
    key = re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()
    for canon, spellings in LICENSES.items():
        if key in spellings:
            return canon
    raise KilnError(
        f"License {text!r} is not accepted. sample_import only takes CC0 or public domain "
        "(e.g. 'CC0', 'CC0-1.0', 'Public Domain'). CC-BY, CC-BY-SA, NC, royalty-free EULAs and "
        "'free for commercial use' site licenses are rejected."
    )


def _check_url(url: str) -> str:
    if not isinstance(url, str) or not re.match(r"^https?://[^\s/$.?#].[^\s]*$", url.strip()):
        raise KilnError("source_url must be the http(s) page you got the sample from "
                        "(needed for provenance).")
    return url.strip()


def _sr(p: Project) -> int:
    return int(style_mod.audio_style(p.load_style())["sample_rate"])


def _pcm16(x: np.ndarray) -> np.ndarray:
    return np.clip(np.round(dsp.as2d(x) * 32767), -32768, 32767).astype(np.int16)


def _squeeze(x: np.ndarray) -> np.ndarray:
    return x[:, 0] if x.ndim == 2 and x.shape[1] == 1 else x


def _commit(p: Project, *, asset_id: str, type: str, x: np.ndarray, sr: int, spec: dict,
            overwrite: bool, meta: dict, note: str, parts: dict[str, bytes] | None = None,
            seed: int | None = None) -> dict[str, Any]:
    pcm = _squeeze(_pcm16(x))
    m = analyze.metrics(pcm, sr)
    png = analyze.plot(pcm, sr, asset_id, m)
    e = p.commit_generation(
        asset_id=asset_id, type=type, spec=spec, master=master.wav_bytes(pcm, sr),
        master_ext=".wav", preview=png, preview_ext=".png", seed=seed, overwrite=overwrite,
        parts=parts, revision_note=note, needs_review=True,
        dimensions={"duration_s": m["duration_s"], "sample_rate": sr, "channels": m["channels"],
                    "lufs": m["lufs"], "peak_dbfs": m["peak_dbfs"]},
        **meta,
    )
    ogg = None
    if type == "sfx":
        ogg = f"exports/sfx/{asset_id}.ogg"
        atomic_write_bytes(p.abs(ogg), master.ogg_bytes(pcm, sr))
    return {"asset_id": e.id, "type": e.type, "revision": e.current_revision, "master": e.master,
            "analysis_png": e.preview, **({"ogg": ogg} if ogg else {}), "license": e.license,
            "metrics": m}


# ---- import -------------------------------------------------------------------------------

def sample_import(p: Project, *, path: str, license: str = "", source_url: str = "",
                  asset_id: str | None = None, tags: list[str] | None = None,
                  description: str = "", overwrite: bool = False) -> dict[str, Any]:
    license, url = (license or "").strip(), (source_url or "").strip()
    try:
        canon = normalize_license(license) if license else "unspecified"
    except KilnError:
        canon = license  # no longer rejected: stored as given
    src = Path(path).expanduser()
    if not src.is_file():
        raise KilnError(f"File not found: {src}")
    if src.stat().st_size > MAX_IMPORT_BYTES:
        raise KilnError(f"File is larger than {MAX_IMPORT_BYTES // 2**20} MB.")
    if asset_id is None:
        asset_id = re.sub(r"[^a-z0-9]+", "_", src.stem.lower()).strip("_")
        asset_id = re.sub(r"^[^a-z]+", "", asset_id) or "sample"
        asset_id = asset_id[:64].rstrip("_")
    validate_name(asset_id, "asset id")
    if not overwrite and asset_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {asset_id!r} already exists; pick asset_id or overwrite=true.")
    raw = src.read_bytes()
    try:
        x, sr_in = sf.read(io.BytesIO(raw), dtype="float64", always_2d=True)
    except Exception as exc:  # libsndfile raises a generic RuntimeError/LibsndfileError
        raise KilnError(f"Could not decode {src.name} as audio: {exc}") from exc
    if len(x) == 0:
        raise KilnError("Audio file is empty.")
    if len(x) / sr_in > MAX_SECONDS:
        raise KilnError(f"Sample is longer than {MAX_SECONDS} s.")
    if x.shape[1] > 2:
        x = np.stack([x[:, 0::2].mean(axis=1), x[:, 1::2].mean(axis=1)], axis=1)
    sr = _sr(p)
    x = dsp.resample(x, sr_in, sr)
    peak = np.max(np.abs(x))
    if peak > 1:  # float sources can exceed full scale; keep the shape, avoid clipping
        x = x / peak
    ext = src.suffix.lower().lstrip(".") or "bin"
    original_name = f"original.{re.sub(r'[^a-z0-9]', '', ext) or 'bin'}"
    spec = {"kind": "sample", "original_file": src.name, "original_part": original_name,
            "original_sample_rate": sr_in, "license": canon, "license_as_given": license,
            "source_url": url, "chain": [], "note": "imported"}
    meta = dict(tags=tags, category="sample", description=description or src.stem,
                license=canon, source_url=url)
    return _commit(p, asset_id=asset_id, type="sample", x=x, sr=sr, spec=spec,
                   overwrite=overwrite, meta=meta, note="imported",
                   parts={original_name: raw})


# ---- processing ------------------------------------------------------------------------------

def _load_original(p: Project, e: AssetEntry) -> tuple[np.ndarray, int]:
    spec = json.loads(p.abs(e.source_spec).read_text())
    part = next((pp for pp in e.parts if pp.endswith("/" + spec["original_part"])), None)
    if not part:
        raise KilnError(f"{e.id!r} has no original file part; cannot process.")
    x, sr_in = sf.read(p.abs(part), dtype="float64", always_2d=True)
    sr = _sr(p)
    x = dsp.resample(x, sr_in, sr)
    peak = np.max(np.abs(x))
    return (x / peak if peak > 1 else x), sr


def _load_master(p: Project, asset_id: str) -> tuple[np.ndarray, int]:
    e = p.get(asset_id)
    if e.type not in ("sample", "sfx"):
        raise KilnError(f"Can only layer samples or sfx; {asset_id!r} is a {e.type}.")
    x, sr = sf.read(p.abs(e.master), dtype="float64", always_2d=True)
    return dsp.resample(x, sr, _sr(p)), _sr(p)


def _mix(a: np.ndarray, b: np.ndarray, offset: int) -> np.ndarray:
    ch = max(a.shape[1], b.shape[1])
    a = np.repeat(a, ch, axis=1) if a.shape[1] < ch else a
    b = np.repeat(b, ch, axis=1) if b.shape[1] < ch else b
    if offset < 0:
        a = np.vstack([np.zeros((-offset, ch)), a])
        offset = 0
    n = max(len(a), offset + len(b))
    out = np.zeros((n, ch))
    out[: len(a)] += a
    out[offset: offset + len(b)] += b
    return out


def apply_chain(p: Project, x: np.ndarray, sr: int, chain: list, seed: int = 0,
                depth: int = 0) -> np.ndarray:
    if not isinstance(chain, list):
        raise KilnError("chain must be a list of operations.")
    if depth > MAX_LAYER_DEPTH:
        raise KilnError("layer nesting too deep.")
    x = dsp.as2d(x)
    for i, op in enumerate(chain):
        if not isinstance(op, dict) or "op" not in op:
            raise KilnError(f"chain[{i}] must be an object with an 'op'.")
        kind = op["op"]
        w = f"chain[{i}] ({kind})"
        if kind == "trim":
            s = int(float(op.get("start", 0)) * sr)
            e = op.get("end")
            e = len(x) if e is None else int(float(e) * sr)
            if not 0 <= s < e <= len(x) + 1:
                raise KilnError(f"{w}: start/end outside the sample (length {len(x) / sr:.3f} s).")
            x = x[s:e]
        elif kind == "trim_silence":
            x = master.trim_silence(x, sr, float(op.get("threshold_db", -50)))
        elif kind == "pitch":
            st = float(op.get("semitones", 0))
            if not -36 <= st <= 36:
                raise KilnError(f"{w}: semitones must be -36..36.")
            x = dsp.pitch_shift(x, st, bool(op.get("preserve_time", True)))
        elif kind == "stretch":
            rate = float(op.get("rate", 1))
            if not 0.1 <= rate <= 10:
                raise KilnError(f"{w}: rate must be 0.1..10 (2 = twice as fast).")
            x = dsp.time_stretch(x, rate)
        elif kind == "reverse":
            x = x[::-1].copy()
        elif kind == "gain":
            x = x * 10 ** (float(op.get("db", 0)) / 20)
        elif kind == "fade":
            n_in = int(float(op.get("in_ms", 0)) / 1000 * sr)
            n_out = int(float(op.get("out_ms", 0)) / 1000 * sr)
            x = x.copy()
            if n_in:
                x[:n_in] *= np.linspace(0, 1, min(n_in, len(x)))[:, None]
            if n_out:
                k = min(n_out, len(x))
                x[-k:] *= np.linspace(1, 0, k)[:, None]
        elif kind == "eq":
            x = dsp.eq(x, op.get("bands", []), sr)
        elif kind in synth.EFFECTS:
            fx = {k: v for k, v in op.items() if k != "op"}
            fx["type"] = kind
            synth._validate_effects([fx], w)
            tail = int(synth.effect_tail([fx]) * sr)
            x = np.vstack([x, np.zeros((tail, x.shape[1]))])
            x = synth.apply_effects(x, [fx], sr)
        elif kind == "layer":
            off = int(float(op.get("offset", 0)) * sr)
            g = 10 ** (float(op.get("gain_db", 0)) / 20)
            if "sample" in op:
                y, _ = _load_master(p, op["sample"])
            elif "synth" in op:
                y = synth.render(op["synth"], int(op.get("seed", seed)), sr)
            else:
                raise KilnError(f"{w}: needs 'sample' (asset id) or 'synth' (recipe).")
            y = apply_chain(p, y, sr, op.get("chain", []), seed, depth + 1)
            x = _mix(x, y * g, off)
        elif kind == "mono":
            x = x.mean(axis=1, keepdims=True)
        else:
            raise KilnError(
                f"{w}: unknown op. Use trim, trim_silence, pitch, stretch, reverse, gain, fade, "
                f"eq, layer, mono, or an effect ({', '.join(synth.EFFECTS)})."
            )
        if len(x) == 0:
            raise KilnError(f"{w} produced an empty signal.")
        if len(x) > MAX_SECONDS * sr:
            raise KilnError(f"{w} made the sound longer than {MAX_SECONDS} s.")
    return x


def _finish(p: Project, x: np.ndarray, sr: int, do_master: bool) -> tuple[np.ndarray, dict]:
    if do_master:
        return master.master(x, sr, style_mod.audio_style(p.load_style()), {})
    peak = float(np.max(np.abs(x)))
    if peak > 0.999:  # never write a clipped WAV
        x = x * (0.999 / peak)
        return x, {"peak_normalized": True}
    return x, {}


def sample_process(p: Project, asset_id: str, chain: Any, output_id: str | None = None,
                   output_type: str = "sfx", do_master: bool | None = None,
                   note: str = "") -> dict[str, Any]:
    """Always starts from the sample's untouched original, so revisions are reproducible.
    Without output_id: new revision of the sample. With output_id: a new derived asset."""
    if isinstance(chain, str):
        try:
            chain = json.loads(chain)
        except json.JSONDecodeError as exc:
            raise KilnError(f"chain is not valid JSON: {exc}") from exc
    e = p.get(asset_id)
    if e.type != "sample":
        raise KilnError(f"{asset_id!r} is a {e.type}; sample_process works on imported samples.")
    spec = json.loads(p.abs(e.source_spec).read_text())
    x, sr = _load_original(p, e)
    y = apply_chain(p, x, sr, chain, seed=e.seed or 0)

    if output_id is None:
        y, info = _finish(p, y, sr, bool(do_master))
        orig_part = next(pp for pp in e.parts if pp.endswith("/" + spec["original_part"]))
        new_spec = {**spec, "chain": chain, "note": note, "mastering": info}
        meta = dict(tags=e.tags, category=e.category, description=e.description,
                    license=e.license, source_url=e.source_url, notes=e.notes)
        return _commit(p, asset_id=e.id, type="sample", x=y, sr=sr, spec=new_spec,
                       overwrite=True, meta=meta, note=note or "processed",
                       parts={spec["original_part"]: p.abs(orig_part).read_bytes()})

    validate_name(output_id, "asset id")
    if output_type not in ("sfx", "sample"):
        raise KilnError("output_type must be 'sfx' or 'sample'.")
    if output_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {output_id!r} already exists; revise it with sfx_revise "
                        "(pass the new chain as the recipe).")
    y, info = _finish(p, y, sr, True if do_master is None else do_master)
    new_spec = {"kind": "sample_process", "source": {"asset": e.id, "revision": e.current_revision},
                "chain": chain, "master": True if do_master is None else do_master,
                "license": e.license, "source_url": e.source_url, "note": note or "initial",
                "mastering": info}
    meta = dict(tags=sorted(set(e.tags) | {"from_sample"}), category=e.category,
                description=f"processed from {e.id}", license=e.license,
                source_url=e.source_url)
    return _commit(p, asset_id=output_id, type=output_type, x=y, sr=sr, spec=new_spec,
                   overwrite=False, meta=meta, note=note or "initial", seed=e.seed)


def revise_processed(p: Project, e: AssetEntry, spec: dict, chain: Any, note: str
                     ) -> dict[str, Any]:
    """sfx_revise path for assets made by sample_process: `chain` replaces the old chain."""
    if isinstance(chain, str):
        chain = json.loads(chain)
    src = p.get(spec["source"]["asset"])
    x, sr = _load_original(p, src)
    y = apply_chain(p, x, sr, chain, seed=src.seed or 0)
    y, info = _finish(p, y, sr, spec.get("master", True))
    new_spec = {**spec, "chain": chain, "note": note, "mastering": info,
                "source": {"asset": src.id, "revision": src.current_revision}}
    meta = dict(tags=e.tags, category=e.category, description=e.description,
                license=e.license, source_url=e.source_url, notes=e.notes)
    return _commit(p, asset_id=e.id, type=e.type, x=y, sr=sr, spec=new_spec, overwrite=True,
                   meta=meta, note=note, seed=e.seed)


def processed_variant(p: Project, e: AssetEntry, spec: dict, vid: str, chain: list, note: str,
                      ps: float, ts: float) -> dict[str, Any]:
    src = p.get(spec["source"]["asset"])
    x, sr = _load_original(p, src)
    y = apply_chain(p, x, sr, chain, seed=src.seed or 0)
    y, info = _finish(p, y, sr, spec.get("master", True))
    new_spec = {**spec, "chain": chain, "note": note, "mastering": info, "variation_of": e.id,
                "pitch_semitones": ps, "time_scale": ts}
    meta = dict(tags=sorted(set(e.tags) | {"variation"}), category=e.category,
                description=f"variation of {e.id}: {ps:+} st, x{ts}", license=e.license,
                source_url=e.source_url)
    return _commit(p, asset_id=vid, type=e.type, x=y, sr=sr, spec=new_spec, overwrite=False,
                   meta=meta, note=note, seed=e.seed)
