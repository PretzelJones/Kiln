"""SFX operations on top of Project. The MCP server wraps these."""

from __future__ import annotations

import copy
import html
import io
import json
import random
from typing import Any

import numpy as np
import soundfile as sf

from .. import style as style_mod
from ..project import AssetEntry, Project
from ..util import KilnError, atomic_write_bytes, now_iso, validate_name
from . import analyze, master, synth
from .presets import PRESETS, get_preset

DEFAULT_SR = 44100
TIME_KEYS_LAYER = ("start", "length")
TIME_KEYS_ADSR = ("attack", "decay", "release")


def _sr(p: Project) -> int:
    return int(style_mod.audio_style(p.load_style()).get("sample_rate", DEFAULT_SR))


def _seed(seed: int | None) -> int:
    return seed if isinstance(seed, int) and not isinstance(seed, bool) else random.randrange(2**31)


def _parse_recipe(recipe: Any) -> dict:
    if isinstance(recipe, str):
        try:
            recipe = json.loads(recipe)
        except json.JSONDecodeError as exc:
            raise KilnError(f"recipe is not valid JSON: {exc}") from exc
    if not isinstance(recipe, dict):
        raise KilnError("recipe must be a JSON object.")
    return recipe


def ogg_path(asset_id: str) -> str:
    return f"exports/sfx/{asset_id}.ogg"


def _build(p: Project, recipe: dict, seed: int) -> tuple[np.ndarray, int, dict, dict]:
    """recipe -> (pcm16, sr, mastering info, metrics)."""
    sr = _sr(p)
    norm = synth.validate(recipe)
    raw = synth.render(norm, seed, sr)
    mastered, info = master.master(raw, sr, style_mod.audio_style(p.load_style()), norm.get("master", {}))
    pcm = master.to_pcm16(mastered, seed)
    if pcm.shape[1] == 1:
        pcm = pcm[:, 0]
    m = analyze.metrics(pcm, sr, expected=synth.expected_length(norm))
    return pcm, sr, info, m


def _commit(p: Project, *, asset_id: str, recipe: dict, preset: str | None, seed: int,
            overwrite: bool, meta: dict, note: str, extra_spec: dict | None = None
            ) -> dict[str, Any]:
    pcm, sr, info, m = _build(p, recipe, seed)
    png = analyze.plot(pcm, sr, asset_id, m)
    spec = {"kind": "sfx", "preset": preset, "recipe": recipe, "seed": seed, "sample_rate": sr,
            "mastering": info, "note": note, **(extra_spec or {})}
    e = p.commit_generation(
        asset_id=asset_id, type="sfx", spec=spec, master=master.wav_bytes(pcm, sr),
        master_ext=".wav", preview=png, preview_ext=".png", seed=seed, overwrite=overwrite,
        needs_review=True, revision_note=note,
        dimensions={"duration_s": m["duration_s"], "sample_rate": sr, "channels": m["channels"],
                    "lufs": m["lufs"], "peak_dbfs": m["peak_dbfs"]},
        **meta,
    )
    atomic_write_bytes(p.abs(ogg_path(asset_id)), master.ogg_bytes(pcm, sr))
    return {"asset_id": e.id, "revision": e.current_revision, "master": e.master,
            "ogg": ogg_path(asset_id), "analysis_png": e.preview, "mastering": info,
            "metrics": m, "needs_review": e.needs_review}


def _sfx_entry(p: Project, asset_id: str) -> AssetEntry:
    e = p.get(asset_id)
    p.adopt_asset_style(e)
    if e.type != "sfx":
        raise KilnError(f"{asset_id!r} is a {e.type}, not an sfx.")
    return e


# ---- tools ----------------------------------------------------------------------------------

def sfx_create(p: Project, *, asset_id: str, recipe: Any = None, preset: str | None = None,
               seed: int | None = None, tags: list[str] | None = None, category: str = "",
               description: str = "", overwrite: bool = False) -> dict[str, Any]:
    validate_name(asset_id, "asset id")
    if (recipe is None) == (preset is None):
        raise KilnError(f"Pass exactly one of recipe or preset. Presets: {', '.join(sorted(PRESETS))}.")
    if not overwrite and asset_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {asset_id!r} already exists; use sfx_revise or overwrite=true.")
    rec = get_preset(preset) if preset else _parse_recipe(recipe)
    synth.validate(rec)
    meta = dict(tags=tags, category=category or (preset or ""),
                description=description or (f"{preset} (preset)" if preset else ""))
    return _commit(p, asset_id=asset_id, recipe=rec, preset=preset, seed=_seed(seed),
                   overwrite=overwrite, meta=meta, note="initial")


def sfx_revise(p: Project, asset_id: str, recipe: Any, note: str = "") -> dict[str, Any]:
    e = _sfx_entry(p, asset_id)
    spec = json.loads(p.abs(e.source_spec).read_text())
    if spec.get("kind") == "sample_process":  # made from a sample: `recipe` is the new chain
        from .samples import revise_processed

        return revise_processed(p, e, spec, recipe, note)
    rec = _parse_recipe(recipe)
    synth.validate(rec)
    meta = dict(tags=e.tags, category=e.category, description=e.description,
                license=e.license, notes=e.notes)
    extra = {k: spec[k] for k in ("variation_of", "pitch_semitones", "time_scale") if k in spec}
    return _commit(p, asset_id=e.id, recipe=rec, preset=spec.get("preset"), seed=spec["seed"],
                   overwrite=True, meta=meta, note=note, extra_spec=extra)


def jitter_recipe(recipe: dict, pitch_semitones: float, time_scale: float) -> dict:
    r = copy.deepcopy(recipe)
    pf = 2 ** (pitch_semitones / 12)
    r["duration"] = r.get("duration", 0.5) * time_scale
    for L in r.get("layers", []):
        if "freq" in L:
            L["freq"] = min(20000, L["freq"] * pf)
        if "pitch" in L:
            for k in ("start", "end"):
                if k in L["pitch"]:
                    L["pitch"][k] = min(20000, L["pitch"][k] * pf)
            if "time" in L["pitch"]:
                L["pitch"]["time"] *= time_scale
        for k in TIME_KEYS_LAYER:
            if k in L:
                L[k] *= time_scale
        for k in TIME_KEYS_ADSR:
            if k in L.get("adsr", {}):
                L["adsr"][k] *= time_scale
        for fx in L.get("effects", []):
            if "sweep_time" in fx:
                fx["sweep_time"] *= time_scale
    return r


def sfx_variations(p: Project, asset_id: str, count: int = 4, pitch_semitones: float = 1.0,
                   time_jitter: float = 0.08) -> dict[str, Any]:
    if not isinstance(count, int) or not 1 <= count <= 16:
        raise KilnError("count must be 1..16.")
    if not 0 <= pitch_semitones <= 12 or not 0 <= time_jitter <= 0.5:
        raise KilnError("pitch_semitones must be 0..12 and time_jitter 0..0.5.")
    e = _sfx_entry(p, asset_id)
    spec = json.loads(p.abs(e.source_spec).read_text())
    processed = spec.get("kind") == "sample_process"
    base = spec.get("chain") if processed else spec["recipe"]
    seed0 = (e.seed or 0) if processed else spec["seed"]
    rng = random.Random(seed0 * 31 + e.current_revision)
    existing = set(p.load_manifest()["assets"])
    made, n = [], 1
    while len(made) < count:
        vid = f"{asset_id}_v{n:02d}"
        n += 1
        if vid in existing:
            continue
        validate_name(vid, "asset id")
        ps = round(rng.uniform(-pitch_semitones, pitch_semitones), 2)
        ts = round(rng.uniform(1 - time_jitter, 1 + time_jitter), 3)
        if processed:
            from .samples import processed_variant

            res = processed_variant(p, e, spec, vid, base + [
                {"op": "pitch", "semitones": ps}, {"op": "stretch", "rate": round(1 / ts, 4)}],
                f"variation of {asset_id} r{e.current_revision:03d}", ps, ts)
            made.append({"asset_id": vid, "pitch_semitones": ps, "time_scale": ts,
                         "duration_s": res["metrics"]["duration_s"],
                         "lufs": res["metrics"]["lufs"], "warnings": res["metrics"]["warnings"]})
            continue
        res = _commit(
            p, asset_id=vid, recipe=jitter_recipe(base, ps, ts), preset=spec.get("preset"),
            seed=spec["seed"] + n * 7919, overwrite=False,
            meta=dict(tags=sorted(set(e.tags) | {"variation"}), category=e.category,
                      description=f"variation of {asset_id}: {ps:+} st, x{ts}"),
            note=f"variation of {asset_id} r{e.current_revision:03d}",
            extra_spec={"variation_of": asset_id, "pitch_semitones": ps, "time_scale": ts},
        )
        made.append({"asset_id": vid, "pitch_semitones": ps, "time_scale": ts,
                     "duration_s": res["metrics"]["duration_s"], "lufs": res["metrics"]["lufs"],
                     "warnings": res["metrics"]["warnings"]})
    return {"base": asset_id, "variations": made}


def _read_master(p: Project, e: AssetEntry) -> tuple[np.ndarray, int]:
    pcm, sr = sf.read(p.abs(e.master), dtype="int16", always_2d=False)
    return pcm, sr


def sfx_analyze(p: Project, asset_id: str) -> dict[str, Any]:
    """Re-measure the current master, redraw the analysis PNG and refresh the OGG export."""
    e = _sfx_entry(p, asset_id)
    spec = json.loads(p.abs(e.source_spec).read_text())
    pcm, sr = _read_master(p, e)
    exp = synth.expected_length(synth.validate(spec["recipe"])) if "recipe" in spec else None
    m = analyze.metrics(pcm, sr, expected=exp)
    png = analyze.plot(pcm, sr, e.id, m)
    atomic_write_bytes(p.abs(e.preview), png)
    atomic_write_bytes(p.abs(ogg_path(e.id)), master.ogg_bytes(np.asarray(pcm), sr))
    return {"asset_id": e.id, "revision": e.current_revision, "analysis_png": e.preview,
            "ogg": ogg_path(e.id), "target_lufs": spec.get("mastering", {}).get("target_lufs"),
            **m, "_png": png}


# ---- audition page -----------------------------------------------------------------------------

AUDITION_FILE = "audition.html"


def sfx_audition_page(p: Project) -> dict[str, Any]:
    entries = [e for e in p.list_assets("") if e.type in ("sfx", "music", "sample")]
    cards = []
    for e in entries:
        d = e.dimensions
        spec_path = p.abs(e.source_spec)
        warnings: list[str] = []
        wav, png, roll, loop = e.master, e.preview, None, False
        if e.type == "music" and e.master.endswith(".wav"):
            loop = True  # imported music: the master is the audio
        elif e.type == "music":
            mp = {"wav": f"exports/music/{e.id}.wav", "png": f"previews/{e.id}.render.png"}
            roll, loop = e.preview, True
            wav = mp["wav"] if p.abs(mp["wav"]).is_file() else None
            png = mp["png"] if p.abs(mp["png"]).is_file() else e.preview
            if wav and d.get("rendered_revision") != e.current_revision:
                warnings.append("render is older than the score; run music_render")
            if not wav:
                warnings.append("not rendered yet; run music_render")
        if wav:
            try:
                pcm, sr = sf.read(p.abs(wav), dtype="int16", always_2d=False)
                if loop:
                    pcm = np.concatenate([pcm, pcm])
                warnings += [w for w in analyze.metrics(pcm, sr)["warnings"]
                             if not (loop and w.startswith("endpoint"))]
            except Exception as exc:  # missing/corrupt file still gets a card
                warnings.append(f"could not read audio: {exc}")
        note = ""
        if spec_path.is_file():
            note = json.loads(spec_path.read_text()).get("note", "")
        cards.append({
            "id": e.id, "rev": e.current_revision, "type": e.type, "tags": e.tags,
            "desc": e.description, "wav": wav, "png": png, "roll": roll, "loop": loop,
            "license": e.license if e.type == "sample" else None,
            "dur": d.get("duration_s"), "lufs": d.get("lufs"), "peak": d.get("peak_dbfs"),
            "needs_review": e.needs_review, "warnings": warnings, "note": note,
        })
    page = _AUDITION_TEMPLATE.replace("__PROJECT__", html.escape(str(p.load_manifest().get("project"))))
    page = page.replace("__GENERATED__", now_iso())
    page = page.replace("__DATA__", json.dumps(cards).replace("</", "<\\/"))
    atomic_write_bytes(p.abs(AUDITION_FILE), page.encode("utf-8"))
    return {"page": AUDITION_FILE, "path": str(p.abs(AUDITION_FILE)), "sounds": len(cards)}


_AUDITION_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kiln Audition</title>
<style>
:root{--bg:#f4f3ef;--panel:#fff;--ink:#1d1d24;--muted:#6b6b76;--line:#e2e0da;--accent:#e0003f;
--ok:#0a7d46;--warn:#a15c00;--chip:#efede7}
@media (prefers-color-scheme:dark){:root{--bg:#15151b;--panel:#1e1e26;--ink:#ececf1;--muted:#9a9aa6;
--line:#2e2e38;--accent:#ff4d79;--ok:#3ccf8e;--warn:#ffb547;--chip:#2a2a33}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
header{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line);
padding:14px 20px;display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center}
h1{font-size:17px;margin:0;font-weight:650}.sub{color:var(--muted);font-size:12px}
.grow{flex:1}input[type=search]{padding:7px 10px;border:1px solid var(--line);border-radius:8px;
background:var(--panel);color:var(--ink);min-width:200px}
button{font:inherit;border:1px solid var(--line);background:var(--panel);color:var(--ink);
border-radius:8px;padding:6px 11px;cursor:pointer}button:hover{border-color:var(--muted)}
main{padding:18px 20px;display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(min(100%,460px),1fr))}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;display:flex;
flex-direction:column;gap:10px}
.top{display:flex;gap:12px;align-items:center}
.play{width:44px;height:44px;border-radius:50%;background:var(--accent);border:none;color:#fff;
font-size:16px;flex:none}.play.on{filter:brightness(.8)}.play:disabled{opacity:.35;cursor:not-allowed}
details img{margin-top:6px}
.name{font-weight:650;font-size:15px}.meta{color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
.chips{display:flex;flex-wrap:wrap;gap:4px}.chip{background:var(--chip);border-radius:99px;padding:1px 8px;font-size:11px}
.badge{font-size:11px;padding:1px 8px;border-radius:99px;border:1px solid currentColor}
.review{color:var(--warn)}.approved{color:var(--ok)}
img{width:100%;border-radius:8px;display:block;background:#14141a}
.warn{color:var(--warn);font-size:12px;margin:0;padding-left:18px}
textarea{width:100%;min-height:54px;resize:vertical;border:1px solid var(--line);border-radius:8px;
padding:8px;background:var(--bg);color:var(--ink);font:inherit}
.row{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.status button[aria-pressed=true]{border-color:var(--ink);font-weight:600}
.note{color:var(--muted);font-size:12px}
.toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:var(--ink);color:var(--bg);
padding:8px 14px;border-radius:8px;opacity:0;transition:opacity .2s}.toast.show{opacity:1}
@media (max-width:520px){header,main{padding-left:16px;padding-right:16px}input[type=search]{min-width:0;width:100%}}
</style></head><body>
<header>
  <div><h1>Audition: __PROJECT__</h1><div class="sub">Generated __GENERATED__. Notes save in this browser.</div></div>
  <div class="grow"></div>
  <input type="search" id="q" placeholder="Filter by name or tag" aria-label="Filter">
  <button id="copy">Copy notes</button><button id="dl">Download notes.json</button>
</header>
<main id="grid"></main>
<div class="toast" id="toast"></div>
<script>
const DATA = __DATA__;
const KEY = "kiln-audition-notes";
let notes = {};
try { notes = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) {}
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(notes)); } catch (e) {} };
const k = s => s.id + "@r" + s.rev;
let current = null;
const esc = t => String(t ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function card(s) {
  const n = notes[k(s)] || {};
  const el = document.createElement("article");
  el.className = "card"; el.dataset.search = (s.id + " " + s.tags.join(" ") + " " + s.desc).toLowerCase();
  el.innerHTML = `
    <div class="top">
      <button class="play" aria-label="Play ${esc(s.id)}" ${s.wav ? "" : "disabled"}>&#9654;</button>
      <div style="flex:1;min-width:0">
        <div class="row"><span class="name">${esc(s.id)}</span><span class="meta">r${String(s.rev).padStart(3,"0")}</span>
        ${s.needs_review ? '<span class="badge review">needs review</span>' : '<span class="badge approved">reviewed</span>'}</div>
        <div class="meta">${esc(s.type)} &middot; ${s.dur ?? "?"} s &middot; ${s.lufs ?? "?"} LUFS &middot; peak ${s.peak ?? "?"} dBFS${s.license ? " &middot; " + esc(s.license) : ""}</div>
      </div>
    </div>
    <div class="chips">${s.tags.map(t => `<span class="chip">${esc(t)}</span>`).join("")}</div>
    ${s.desc ? `<div class="note">${esc(s.desc)}</div>` : ""}
    ${s.note && s.note !== "initial" ? `<div class="note">Last change: ${esc(s.note)}</div>` : ""}
    ${s.loop ? `<label class="meta"><input type="checkbox" class="loopbox" checked> Loop playback (listen for the seam)</label>` : ""}
    <img loading="lazy" src="${esc(s.png)}?r=${s.rev}" alt="Waveform and spectrogram of ${esc(s.id)}">
    ${s.roll && s.roll !== s.png ? `<details><summary class="meta">Piano roll</summary><img loading="lazy" src="${esc(s.roll)}?r=${s.rev}" alt="Piano roll of ${esc(s.id)}"></details>` : ""}
    ${s.warnings.length ? `<ul class="warn">${s.warnings.map(w => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
    <div class="row status" role="group" aria-label="Verdict">
      <button data-v="approve">Approve</button><button data-v="redo">Needs work</button>
    </div>
    <textarea placeholder="Notes for Claude (what to change)">${esc(n.text || "")}</textarea>`;
  const audio = s.wav ? new Audio(s.wav + "?r=" + s.rev) : null;
  const btn = el.querySelector(".play");
  const loopbox = el.querySelector(".loopbox");
  if (audio) {
    audio.loop = !!s.loop;
    if (loopbox) loopbox.onchange = () => { audio.loop = loopbox.checked; };
    btn.onclick = () => {
      const wasPlaying = current === audio && !audio.paused;
      if (current) { current.pause(); current.currentTime = 0; }
      document.querySelectorAll(".play.on").forEach(b => { b.classList.remove("on"); b.innerHTML = "&#9654;"; });
      if (wasPlaying) { current = null; return; }
      audio.currentTime = 0; audio.play(); current = audio; btn.classList.add("on"); btn.innerHTML = "&#9632;";
    };
    audio.onended = () => { btn.classList.remove("on"); btn.innerHTML = "&#9654;"; };
  }
  const vbtns = el.querySelectorAll(".status button");
  const paint = () => vbtns.forEach(b => b.setAttribute("aria-pressed", String((notes[k(s)]||{}).verdict === b.dataset.v)));
  vbtns.forEach(b => b.onclick = () => {
    const cur = notes[k(s)] || {}; cur.verdict = cur.verdict === b.dataset.v ? undefined : b.dataset.v;
    notes[k(s)] = cur; save(); paint();
  });
  paint();
  el.querySelector("textarea").oninput = e => { notes[k(s)] = {...(notes[k(s)]||{}), text: e.target.value}; save(); };
  return el;
}
const grid = document.getElementById("grid");
DATA.forEach(s => grid.appendChild(card(s)));
if (!DATA.length) grid.innerHTML = '<p class="sub">No sounds yet. Create one with sfx_create.</p>';
document.getElementById("q").oninput = e => {
  const q = e.target.value.toLowerCase().trim();
  grid.querySelectorAll(".card").forEach(c => c.hidden = q && !c.dataset.search.includes(q));
};
function exportNotes() {
  const out = {};
  DATA.forEach(s => { const n = notes[k(s)]; if (n && (n.text || n.verdict)) out[s.id] = {revision: s.rev, ...n}; });
  return JSON.stringify(out, null, 2);
}
const toast = m => { const t = document.getElementById("toast"); t.textContent = m; t.classList.add("show"); setTimeout(() => t.classList.remove("show"), 1600); };
document.getElementById("copy").onclick = async () => {
  try { await navigator.clipboard.writeText(exportNotes()); toast("Notes copied. Paste them to Claude."); }
  catch (e) { toast("Copy blocked; use Download."); }
};
document.getElementById("dl").onclick = () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([exportNotes()], {type: "application/json"}));
  a.download = "notes.json"; a.click();
};
</script></body></html>
"""
