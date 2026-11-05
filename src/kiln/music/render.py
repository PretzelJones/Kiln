"""MIDI -> audio with FluidSynth, seamless loop extraction, loop-safe mastering, stems, plots.

Seamless loop method ("tail wrap"): render the loop region once, starting from silence, and
let it ring out. The part that rings past the loop end (reverb, releases, held notes) is the
exact continuation of the voices that end the loop, so it is added back onto the loop start.
The wrap point is then continuous by construction, the file is exactly loop-length, and
nothing depends on two renders lining up (FluidSynth schedules events in 64-sample blocks,
so two passes of the same bars don't land on identical sample positions).
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import mido
import numpy as np
import soundfile as sf

from ..util import KilnError
from ..audio import master as amaster

TAIL_S = 6.0
DEFAULT_SOUNDFONT = Path(__file__).resolve().parents[3] / "soundfonts" / "MuseScore_General.sf3"


def soundfont_path() -> Path:
    p = Path(os.environ.get("KILN_SOUNDFONT", DEFAULT_SOUNDFONT)).expanduser()
    if not p.is_file():
        raise KilnError(f"SoundFont not found at {p}. See docs/SOUNDFONTS.md, or set "
                        "KILN_SOUNDFONT.")
    return p


def fluidsynth_bin() -> str:
    exe = shutil.which("fluidsynth") or next(
        (c for c in ("/opt/homebrew/bin/fluidsynth", "/usr/local/bin/fluidsynth")
         if Path(c).is_file()), None)
    if not exe:
        raise KilnError("fluidsynth not found. Install it (macOS: brew install fluid-synth).")
    return exe


@dataclass
class Score:
    tpb: int
    tempo: int  # microseconds per beat
    loop_start: int
    loop_end: int
    total: int
    conductor: list  # (abs_tick, MetaMessage)
    tracks: list  # (name, setup msgs, [(abs_tick, msg)] note events)

    def seconds(self, ticks: int) -> float:
        return ticks / self.tpb * self.tempo / 1e6


def read_score(midi_bytes: bytes) -> Score:
    mid = mido.MidiFile(file=io.BytesIO(midi_bytes))
    tempo = None
    conductor, tracks = [], []
    loop_start = loop_end = None
    total = 0
    for tr in mid.tracks:
        t = 0
        name, setup, events = None, [], []
        for msg in tr:
            t += msg.time
            total = max(total, t)
            if msg.is_meta:
                if msg.type == "set_tempo":
                    if tempo is not None and msg.tempo != tempo:
                        raise KilnError("Tempo changes are not supported for loop rendering yet.")
                    tempo = msg.tempo
                    conductor.append((t, msg))
                elif msg.type == "marker" and msg.text in ("loopStart", "loopEnd"):
                    if msg.text == "loopStart":
                        loop_start = t
                    else:
                        loop_end = t
                elif msg.type == "track_name":
                    name = msg.name
                elif msg.type in ("time_signature", "key_signature"):
                    conductor.append((t, msg))
                continue
            if msg.type in ("note_on", "note_off"):
                events.append((t, msg))
            elif t == 0:
                setup.append(msg)
            else:
                events.append((t, msg))
        if events or setup:
            tracks.append((name or f"track{len(tracks)}", setup, events))
    if tempo is None:
        tempo = 500000
    loop_start = loop_start or 0
    loop_end = loop_end or total
    if loop_end <= loop_start:
        raise KilnError("MIDI loop markers are invalid (loopEnd must be after loopStart).")
    return Score(mid.ticks_per_beat, tempo, loop_start, loop_end, total, conductor, tracks)


def build_render_midi(sc: Score, track_names: list[str] | None = None,
                      mode: str = "loop") -> bytes:
    """mode='loop': only the loop region, moved to t=0, then silence for tails.
    mode='intro': everything from 0 through one pass of the loop, then silence."""
    mid = mido.MidiFile(type=1, ticks_per_beat=sc.tpb)
    tail_ticks = int(TAIL_S * 1e6 / sc.tempo * sc.tpb)
    lo = sc.loop_start if mode == "loop" else 0
    body = sc.loop_end - lo
    end = body + tail_ticks
    cond = mido.MidiTrack()
    mid.tracks.append(cond)
    last = 0
    for t, msg in sorted(sc.conductor, key=lambda x: x[0]):
        t = max(0, t - lo) if t < sc.loop_end else None
        if t is None:
            continue
        cond.append(msg.copy(time=t - last))
        last = t
    cond.append(mido.MetaMessage("end_of_track", time=end - last))
    for name, setup, events in sc.tracks:
        if track_names is not None and name not in track_names:
            continue
        tr = mido.MidiTrack()
        mid.tracks.append(tr)
        for m in setup:
            tr.append(m.copy(time=0))
        # note-ons inside [lo, loop_end) plus their note-offs wherever they land
        evs = _pair_filter([(t, m) for t, m in events if t >= lo], sc.loop_end)
        evs = sorted(((t - lo, m) for t, m in evs), key=lambda x: (x[0], 0 if _is_off(x[1]) else 1))
        last = 0
        for t, m in evs:
            tr.append(m.copy(time=t - last))
            last = t
        tr.append(mido.MetaMessage("end_of_track", time=max(0, end - last)))
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def _is_off(m) -> bool:
    return m.type == "note_off" or (m.type == "note_on" and m.velocity == 0)


def _pair_filter(events, cutoff):
    """Keep note-ons before cutoff and their matching note-offs (wherever they land);
    other events only before cutoff."""
    out, open_notes = [], {}
    for t, m in sorted(events, key=lambda x: (x[0], 0 if _is_off(x[1]) else 1)):
        if m.type in ("note_on", "note_off"):
            k = (m.channel, m.note)
            if _is_off(m):
                if open_notes.get(k, 0) > 0:
                    open_notes[k] -= 1
                    out.append((t, m))
            elif t < cutoff:
                open_notes[k] = open_notes.get(k, 0) + 1
                out.append((t, m))
        elif t < cutoff:
            out.append((t, m))
    return out


def fluidsynth_render(midi_bytes: bytes, sr: int) -> np.ndarray:
    sf2 = soundfont_path()
    with tempfile.TemporaryDirectory(prefix="kiln_fs_") as td:
        mp, wp = Path(td) / "in.mid", Path(td) / "out.wav"
        mp.write_bytes(midi_bytes)
        cmd = [fluidsynth_bin(), "-ni", "-q", "-g", "0.5", "-r", str(sr), "-T", "wav",
               "-O", "float", "-o", "synth.reverb.active=1", "-o", "synth.chorus.active=1",
               "-F", str(wp), str(sf2), str(mp)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired as exc:
            raise KilnError("fluidsynth timed out.") from exc
        if r.returncode != 0 or not wp.is_file():
            raise KilnError(f"fluidsynth failed: {(r.stderr or r.stdout).strip()[-400:]}")
        x, got_sr = sf.read(wp, dtype="float64", always_2d=True)
    if got_sr != sr:
        raise KilnError(f"fluidsynth rendered at {got_sr} Hz, expected {sr}.")
    return x


def wrap_tail(audio: np.ndarray, n: int) -> tuple[np.ndarray, dict]:
    """First n samples with everything after them folded back onto the start (mod n)."""
    if len(audio) < n:
        audio = np.vstack([audio, np.zeros((n - len(audio), audio.shape[1]))])
    loop = audio[:n].copy()
    tail = audio[n:]
    folds = 0
    while len(tail):
        k = min(n, len(tail))
        loop[:k] += tail[:k]
        tail = tail[k:]
        folds += 1
    tail_energy = float(np.sum(audio[n:] ** 2))
    total = float(np.sum(audio ** 2)) or 1.0
    return loop, {"tail_folds": folds, "tail_energy_pct": round(100 * tail_energy / total, 2)}


def loop_samples(sc: Score, sr: int) -> int:
    return int(round(sc.seconds(sc.loop_end - sc.loop_start) * sr))


def render_loop(sc: Score, sr: int, track_names: list[str] | None = None
                ) -> tuple[np.ndarray, dict]:
    n = loop_samples(sc, sr)
    audio = fluidsynth_render(build_render_midi(sc, track_names, "loop"), sr)
    loop, info = wrap_tail(audio, n)
    info.update(loop_samples=n, loop_seconds=round(n / sr, 4))
    return loop, info


def render_intro(sc: Score, sr: int) -> np.ndarray | None:
    """Intro + one pass of the loop, to play once before the loop file starts."""
    if sc.loop_start <= 0:
        return None
    audio = fluidsynth_render(build_render_midi(sc, None, "intro"), sr)
    return audio[: int(round(sc.seconds(sc.loop_end) * sr))]


def master_loop(x: np.ndarray, sr: int, target_lufs: float, ceiling_db: float,
                gain_db: float | None = None) -> tuple[np.ndarray, dict]:
    """Constant gain to the LUFS target + a limiter run circularly, so the seam stays continuous.
    No trimming, no fades (they would break the loop)."""
    info = {}
    if gain_db is None:
        tiled = np.vstack([x, x])  # loudness of the loop as it actually plays
        cur = amaster.lufs(tiled, sr)
        gain_db = 0.0 if not np.isfinite(cur) else target_lufs - cur
    y = x * 10 ** (gain_db / 20)
    pad = min(len(y), int(0.05 * sr))
    circ = np.vstack([y[-pad:], y, y[:pad]])
    lim, gr = amaster.limit(circ, sr, 10 ** ((ceiling_db - 0.3) / 20))
    y = lim[pad: pad + len(y)]
    tp = amaster.true_peak_db(np.vstack([y[-64:], y, y[:64]]))
    if tp > ceiling_db:
        trim = ceiling_db - tp
        y = y * 10 ** (trim / 20)
        gain_db += trim
    info.update(gain_db=round(gain_db, 2), limiter_gr_db=round(gr, 2), target_lufs=target_lufs)
    return y, info


def seam_metrics(x: np.ndarray, sr: int) -> dict:
    mono = x.mean(axis=1) if x.ndim == 2 else x
    d = np.abs(np.diff(mono))
    typical = float(np.percentile(d, 99)) or 1e-9
    jump = float(abs(mono[0] - mono[-1]))
    w = int(0.05 * sr)
    rms_end = float(np.sqrt(np.mean(mono[-w:] ** 2)))
    rms_start = float(np.sqrt(np.mean(mono[:w] ** 2)))
    ratio_db = 20 * np.log10(max(rms_start, 1e-9) / max(rms_end, 1e-9))
    ok = jump <= 2 * typical  # level change across the seam is musical (downbeat), info only
    return {"seam_jump": round(jump, 5), "seam_jump_vs_p99_step": round(jump / typical, 3),
            "seam_rms_change_db": round(float(ratio_db), 2), "seam_ok": bool(ok)}


def plot_music(pcm: np.ndarray, sr: int, title: str, m: dict) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from scipy import signal

    x = pcm.astype(np.float64) / 32768
    x = x[:, None] if x.ndim == 1 else x
    mono = x.mean(axis=1)
    t = np.arange(len(x)) / sr
    fig = plt.figure(figsize=(11, 6.4), dpi=100)
    fig.patch.set_facecolor("#1c1c24")
    gs = fig.add_gridspec(3, 2, height_ratios=[1, 1.5, 1], width_ratios=[3, 1])
    ax1 = fig.add_subplot(gs[0, :])
    ax2 = fig.add_subplot(gs[1, :], sharex=ax1)
    ax3 = fig.add_subplot(gs[2, 0])
    ax4 = fig.add_subplot(gs[2, 1])
    for ax in (ax1, ax2, ax3, ax4):
        ax.set_facecolor("#14141a")
        ax.tick_params(colors="#c8c8d0", labelsize=7)
        for s in ax.spines.values():
            s.set_color("#44444f")
    cols = ["#29adff", "#ff77a8"]
    step = max(1, len(x) // 20000)
    for c in range(x.shape[1]):
        ax1.plot(t[::step], x[::step, c], lw=0.5, color=cols[c % 2], alpha=0.85)
    ax1.set_ylim(-1.05, 1.05)
    ax1.axhline(1, color="#ff004d", lw=0.5, ls="--")
    ax1.axhline(-1, color="#ff004d", lw=0.5, ls="--")
    ax1.set_title(f"{title}   loop {m['duration_s']:.2f}s   {m['lufs']} LUFS   "
                  f"TP {m['true_peak_dbtp']} dBTP   centroid {m['spectral_centroid_hz']:.0f} Hz   "
                  f"seam {'OK' if m.get('seam_ok') else 'CHECK'}",
                  color="#ededf0", fontsize=9, loc="left")
    f, tt, S = signal.spectrogram(mono, sr, nperseg=4096, noverlap=3072, scaling="spectrum")
    S_db = 10 * np.log10(S + 1e-12)
    ax2.pcolormesh(tt, f, S_db, shading="auto", cmap="magma", vmin=S_db.max() - 90,
                   vmax=S_db.max())
    ax2.set_yscale("symlog", linthresh=500)
    ax2.set_ylim(20, sr / 2)
    ax2.set_yticks([50, 100, 200, 500, 1000, 2000, 5000, 10000])
    ax2.set_yticklabels(["50", "100", "200", "500", "1k", "2k", "5k", "10k"])
    ax2.set_ylabel("Hz", color="#c8c8d0", fontsize=8)
    # seam zoom: last 60 ms -> first 60 ms, as the player hears the wrap
    w = int(0.06 * sr)
    seam = np.concatenate([mono[-w:], mono[:w]])
    ts = (np.arange(len(seam)) - w) / sr * 1000
    ax3.plot(ts, seam, lw=0.7, color="#29adff")
    ax3.axvline(0, color="#ffec27", lw=0.8)
    ax3.set_title("loop seam (end | start), ms", color="#c8c8d0", fontsize=8, loc="left")
    # level over time across two passes: steps at the seam show up here
    win = int(0.1 * sr)
    two = np.concatenate([mono, mono])
    rms = [20 * np.log10(np.sqrt(np.mean(two[i:i + win] ** 2)) + 1e-9)
           for i in range(0, len(two) - win, win)]
    ax4.plot(np.arange(len(rms)) * 0.1, rms, lw=0.8, color="#00e436")
    ax4.axvline(len(mono) / sr, color="#ffec27", lw=0.8)
    ax4.set_title("RMS dB, 2 passes", color="#c8c8d0", fontsize=8, loc="left")
    if m.get("warnings"):
        ax2.text(0.01, 0.97, "\n".join(m["warnings"]), transform=ax2.transAxes, va="top",
                 fontsize=7.5, color="#ffec27",
                 bbox=dict(facecolor="#14141a", alpha=0.8, edgecolor="none"))
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()
