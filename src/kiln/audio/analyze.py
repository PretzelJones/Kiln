"""SFX analysis: numbers + waveform/spectrogram PNG."""

from __future__ import annotations

import io
from typing import Any

import numpy as np
from scipy import signal
from scipy.ndimage import maximum_filter1d

from .master import lufs, true_peak_db

LOW_HZ = 150.0


def _db(v: float) -> float:
    return round(20 * np.log10(v), 2) if v > 0 else -np.inf


def find_clicks(mono: np.ndarray, sr: int, window_ms: float = 10.0) -> list[float]:
    """Isolated discontinuities: a sample jump > 3x every other jump within +-window_ms.
    Periodic edges (square/pulse waves) and noise don't qualify; envelope steps, truncations
    and DC jumps do."""
    d = np.abs(np.diff(mono))
    if len(d) < 8:
        return []
    w = max(2, int(window_ms / 1000 * sr))
    g = 3  # ignore the 2 jumps right next to this one (a 1-sample spike is an up+down pair)
    prev_max = maximum_filter1d(np.concatenate([np.zeros(g), d[:-g]]), size=w, origin=(w - 1) // 2)
    next_max = maximum_filter1d(np.concatenate([d[g:], np.zeros(g)]), size=w, origin=-(w // 2))
    spikes = np.nonzero((d > 0.05) & (d > 3 * np.maximum(prev_max, next_max)))[0]
    out: list[float] = []
    last = -sr
    for s in spikes:
        if s - last > sr * 0.01:
            out.append(round(float(s) / sr, 4))
            last = s
    return out


def metrics(pcm: np.ndarray, sr: int,
            expected: tuple[float, float] | None = None) -> dict[str, Any]:
    """pcm: int16 array (n,) or (n, ch). expected: (min_s, max_s) plausible length."""
    x = pcm.astype(np.float64) / 32768
    if x.ndim == 1:
        x = x[:, None]
    mono = x.mean(axis=1)
    n = len(x)
    dur = n / sr
    peak = float(np.max(np.abs(x))) if n else 0.0
    rms = float(np.sqrt(np.mean(x ** 2))) if n else 0.0
    clip_samples = int(np.sum(np.abs(pcm.astype(np.int32)) >= 32767))

    # spectrum
    if n:
        spec = np.abs(np.fft.rfft(mono)) ** 2  # mastered sounds start/end at 0 (fades)
        freqs = np.fft.rfftfreq(n, 1 / sr)
        total = float(spec.sum()) or 1.0
        centroid = float((freqs * spec).sum() / total)
        low_ratio = float(spec[freqs < LOW_HZ].sum() / total)
        cum = np.cumsum(spec) / total
        rolloff = float(freqs[min(np.searchsorted(cum, 0.85), len(freqs) - 1)])
    else:
        centroid = low_ratio = rolloff = 0.0

    # clicks: endpoints far from zero, or sample jumps much larger than the local signal slope
    start_amp, end_amp = (float(np.max(np.abs(x[0]))), float(np.max(np.abs(x[-1])))) if n else (0, 0)
    clicks = find_clicks(mono, sr)
    dc = float(np.mean(mono)) if n else 0.0

    warnings = []
    if clip_samples:
        warnings.append(f"clipping: {clip_samples} samples at full scale")
    if start_amp > 0.01 or end_amp > 0.01:
        warnings.append(f"endpoint not near zero (start {start_amp:.3f}, end {end_amp:.3f}) - click risk")
    if clicks:
        warnings.append(f"possible clicks at {clicks[:5]} s")
    if low_ratio > 0.5 and centroid < 300:
        warnings.append(f"muddy low end: {low_ratio:.0%} of energy below {LOW_HZ:g} Hz, "
                        f"centroid {centroid:.0f} Hz")
    if abs(dc) > 0.01:
        warnings.append(f"DC offset {dc:.3f}")
    if expected and not expected[0] <= dur <= expected[1]:
        warnings.append(f"length {dur:.2f}s outside expected {expected[0]:.2f}-{expected[1]:.2f}s "
                        "(trimmed too much, or a tail runs long)")
    if dur < 0.02:
        warnings.append("very short (<20 ms)")

    return {
        "duration_s": round(dur, 4),
        "sample_rate": sr,
        "channels": x.shape[1],
        "peak_dbfs": _db(peak),
        "true_peak_dbtp": round(true_peak_db(x), 2),
        "rms_dbfs": _db(rms),
        "lufs": round(lufs(x, sr), 2),
        "spectral_centroid_hz": round(centroid, 1),
        "spectral_rolloff85_hz": round(rolloff, 1),
        "low_end_ratio": round(low_ratio, 3),
        "clipping_samples": clip_samples,
        "clicks_s": clicks[:10],
        "start_amp": round(start_amp, 4),
        "end_amp": round(end_amp, 4),
        "dc_offset": round(dc, 5),
        "warnings": warnings,
    }


def plot(pcm: np.ndarray, sr: int, title: str, m: dict[str, Any]) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    x = pcm.astype(np.float64) / 32768
    if x.ndim == 1:
        x = x[:, None]
    mono = x.mean(axis=1)
    t = np.arange(len(x)) / sr

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(9, 5.4), dpi=100,
                                   gridspec_kw={"height_ratios": [1, 1.6]}, sharex=True)
    fig.patch.set_facecolor("#1c1c24")
    for ax in (ax1, ax2):
        ax.set_facecolor("#14141a")
        ax.tick_params(colors="#c8c8d0", labelsize=8)
        for s in ax.spines.values():
            s.set_color("#44444f")
    colors = ["#29adff", "#ff77a8"]
    for c in range(x.shape[1]):
        ax1.plot(t, x[:, c], lw=0.6, color=colors[c % 2], alpha=0.9 if c == 0 else 0.6)
    ax1.axhline(1.0, color="#ff004d", lw=0.6, ls="--")
    ax1.axhline(-1.0, color="#ff004d", lw=0.6, ls="--")
    ax1.set_ylim(-1.05, 1.05)
    ax1.set_ylabel("amplitude", color="#c8c8d0", fontsize=8)
    for ct in m.get("clicks_s", []):
        ax1.axvline(ct, color="#ffec27", lw=0.8)
    ax1.set_title(
        f"{title}   {m['duration_s']:.3f}s   {m['lufs']} LUFS   peak {m['peak_dbfs']} dBFS   "
        f"TP {m['true_peak_dbtp']} dBTP   centroid {m['spectral_centroid_hz']:.0f} Hz",
        color="#ededf0", fontsize=9, loc="left")

    nper = 1024 if len(mono) >= 1024 else max(64, 2 ** int(np.log2(max(len(mono), 64))))
    f, tt, S = signal.spectrogram(mono, sr, nperseg=nper, noverlap=nper * 7 // 8,
                                  window="hann", scaling="spectrum")
    S_db = 10 * np.log10(S + 1e-12)
    vmax = S_db.max()
    ax2.pcolormesh(tt, f, S_db, shading="auto", cmap="magma", vmin=vmax - 90, vmax=vmax)
    ax2.set_yscale("symlog", linthresh=500)
    ax2.set_ylim(20, sr / 2)
    ax2.set_yticks([50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000])
    ax2.set_yticklabels(["50", "100", "200", "500", "1k", "2k", "5k", "10k", "20k"])
    ax2.axhline(LOW_HZ, color="#00e436", lw=0.5, ls=":")
    ax2.set_ylabel("Hz", color="#c8c8d0", fontsize=8)
    ax2.set_xlabel("seconds", color="#c8c8d0", fontsize=8)
    if m["warnings"]:
        ax2.text(0.01, 0.97, "\n".join(m["warnings"]), transform=ax2.transAxes, va="top",
                 fontsize=7.5, color="#ffec27",
                 bbox=dict(facecolor="#14141a", alpha=0.8, edgecolor="none"))
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()
