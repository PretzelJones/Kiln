"""Loudness (ITU-R BS.1770-4), true peak, trimming, fades, 16-bit conversion."""

from __future__ import annotations

import io
from typing import Any

import numpy as np
import soundfile as sf
from scipy import signal

SILENCE_DB = -60.0


def k_weight(x: np.ndarray, sr: int) -> np.ndarray:
    """BS.1770 K-weighting (high shelf + RLB high-pass), coefficients derived for any rate."""
    # Stage 1: high shelf
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = np.tan(np.pi * f0 / sr)
    Vh = 10 ** (G / 20)
    Vb = Vh ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    b1 = [(Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0]
    a1 = [1, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0]
    # Stage 2: high-pass
    f0, Q = 38.13547087602444, 0.5003270373238773
    K = np.tan(np.pi * f0 / sr)
    a2 = [1, 2 * (K * K - 1) / (1 + K / Q + K * K), (1 - K / Q + K * K) / (1 + K / Q + K * K)]
    b2 = [1, -2, 1]
    return signal.lfilter(b2, a2, signal.lfilter(b1, a1, x, axis=0), axis=0)


def lufs(x: np.ndarray, sr: int) -> float:
    """Integrated loudness. Gated per BS.1770 when >= 400 ms; ungated K-weighted mean otherwise
    (SFX are often shorter than one gating block)."""
    if x.ndim == 1:
        x = x[:, None]
    y = k_weight(x, sr)
    block, hop = int(0.4 * sr), int(0.1 * sr)
    if len(y) < block:
        ms = np.mean(np.sum(y ** 2, axis=1)) if len(y) else 0
        return float(-0.691 + 10 * np.log10(ms)) if ms > 0 else -np.inf
    starts = range(0, len(y) - block + 1, hop)
    z = np.array([np.sum(np.mean(y[s:s + block] ** 2, axis=0)) for s in starts])
    with np.errstate(divide="ignore"):
        l_blocks = -0.691 + 10 * np.log10(z)
    g = z[l_blocks > -70]
    if not len(g):
        return -np.inf
    rel = -0.691 + 10 * np.log10(np.mean(g)) - 10
    g2 = z[(l_blocks > -70) & (l_blocks > rel)]
    return float(-0.691 + 10 * np.log10(np.mean(g2))) if len(g2) else -np.inf


def true_peak_db(x: np.ndarray) -> float:
    if x.ndim == 1:
        x = x[:, None]
    up = signal.resample_poly(x, 4, 1, axis=0)
    p = float(np.max(np.abs(up))) if len(up) else 0.0
    return 20 * np.log10(p) if p > 0 else -np.inf


def trim_silence(x: np.ndarray, sr: int, thresh_db: float = SILENCE_DB,
                 pre_ms: float = 1.0, post_ms: float = 10.0) -> np.ndarray:
    level = np.max(np.abs(x), axis=1)
    thresh = 10 ** (thresh_db / 20) * max(np.max(level), 1e-12) if np.max(level) > 0 else 0
    idx = np.nonzero(level > max(thresh, 10 ** (-80 / 20)))[0]
    if not len(idx):
        return x[: int(0.01 * sr)]
    s = max(0, idx[0] - int(pre_ms / 1000 * sr))
    e = min(len(x), idx[-1] + int(post_ms / 1000 * sr) + 1)
    return x[s:e]


def fades(x: np.ndarray, sr: int, ms: float) -> np.ndarray:
    n = min(int(ms / 1000 * sr), len(x) // 2)
    if n <= 0:
        return x
    x = x.copy()
    ramp = np.sin(np.linspace(0, np.pi / 2, n)) ** 2
    x[:n] *= ramp[:, None]
    x[-n:] *= ramp[::-1, None]
    return x


def limit(x: np.ndarray, sr: int, ceiling_lin: float, lookahead_ms: float = 1.5,
          release_ms: float = 40.0) -> tuple[np.ndarray, float]:
    """Lookahead peak limiter. Returns (signal, max gain reduction dB). The min-filter window
    (2L) followed by a moving average (L) guarantees gain <= ceiling/|x| at every peak."""
    from scipy.ndimage import minimum_filter1d, uniform_filter1d

    level = np.max(np.abs(x), axis=1)
    g = np.minimum(1.0, ceiling_lin / np.maximum(level, 1e-12))
    if g.min() >= 1.0:
        return x, 0.0
    L = max(1, int(lookahead_ms / 1000 * sr))
    gmin = minimum_filter1d(g, size=2 * L + 1)
    # slower release: a one-pole that only rises slowly, never above gmin's envelope minimum
    rel = np.exp(-1 / (release_ms / 1000 * sr))
    gr = signal.lfilter([1 - rel], [1, -rel], gmin - 1.0, zi=[0.0])[0] + 1.0
    gs = uniform_filter1d(np.minimum(gmin, gr), size=L + 1)
    return x * gs[:, None], float(-20 * np.log10(gs.min()))


def master(x: np.ndarray, sr: int, style_audio: dict, opts: dict) -> tuple[np.ndarray, dict]:
    """trim -> remove DC -> gain to LUFS target -> lookahead limiter to the true-peak ceiling
    (at most max_limit_db of reduction; beyond that the target is given up) -> fades."""
    info: dict[str, Any] = {}
    x = x - np.mean(x, axis=0)
    if opts.get("trim", True):
        x = trim_silence(x, sr)
    target = opts.get("loudness_lufs")
    target = float(style_audio.get("loudness_target_lufs", -16.0) if target is None else target)
    ceiling = float(style_audio.get("true_peak_dbtp", -1.0))
    max_lim = float(opts.get("max_limit_db", 6.0))
    x = fades(x, sr, float(opts.get("fade_ms", 5)))
    if opts.get("normalize", True) and np.isfinite(lufs(x, sr)):
        ceil_lin = 10 ** ((ceiling - 0.3) / 20)  # margin for inter-sample peaks
        total_gain = 0.0
        gr_db = 0.0
        y = x
        for _ in range(3):  # limiting lowers loudness; re-aim a couple of times
            gain_db = target - lufs(y, sr)
            total_gain += gain_db
            pre = x * 10 ** (total_gain / 20)
            peak_over = 20 * np.log10(max(np.max(np.abs(pre)), 1e-12)) - (ceiling - 0.3)
            if peak_over > max_lim:  # don't squash more than max_lim: back the gain off
                total_gain -= peak_over - max_lim
                pre = x * 10 ** (total_gain / 20)
                info["loudness_capped_by_peak"] = True
            y, gr_db = limit(pre, sr, ceil_lin) if opts.get("limit", True) else (pre, 0.0)
            if abs(target - lufs(y, sr)) < 0.1 or info.get("loudness_capped_by_peak"):
                break
        tp = true_peak_db(y)
        if tp > ceiling:  # final safety
            y = y * 10 ** ((ceiling - tp) / 20)
        x = y
        info["gain_db"] = round(total_gain, 2)
        info["limiter_gr_db"] = round(gr_db, 2)
    info["target_lufs"] = target
    info["true_peak_ceiling_dbtp"] = ceiling
    return x, info


def to_pcm16(x: np.ndarray, seed: int) -> np.ndarray:
    """TPDF-dithered 16-bit integers."""
    rng = np.random.default_rng(seed ^ 0x5EED)
    d = (rng.random(x.shape) - rng.random(x.shape)) / 32768
    return np.clip(np.round((x + d) * 32767), -32768, 32767).astype(np.int16)


def wav_bytes(pcm: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, pcm, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def ogg_bytes(pcm: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, pcm.astype(np.float32) / 32768, sr, format="OGG", subtype="VORBIS")
    return buf.getvalue()
