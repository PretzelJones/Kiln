"""Sample DSP: resampling, phase-vocoder time stretch, pitch shift, EQ."""

from __future__ import annotations

from fractions import Fraction

import numpy as np
from scipy import signal

from ..util import KilnError


def as2d(x: np.ndarray) -> np.ndarray:
    return x[:, None] if x.ndim == 1 else x


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return x
    fr = Fraction(sr_out, sr_in).limit_denominator(1000)
    return signal.resample_poly(as2d(x), fr.numerator, fr.denominator, axis=0)


def varispeed(x: np.ndarray, ratio: float) -> np.ndarray:
    """Play `ratio` times faster (pitch and tempo both change), like tape speed."""
    if ratio == 1:
        return x
    fr = Fraction(ratio).limit_denominator(2000)
    return signal.resample_poly(as2d(x), fr.denominator, fr.numerator, axis=0)


def time_stretch(x: np.ndarray, rate: float, n_fft: int = 2048) -> np.ndarray:
    """Phase vocoder with identity phase locking (Laroche & Dolson).
    rate > 1 = faster/shorter, pitch unchanged."""
    if rate == 1:
        return x
    x = as2d(x)
    hop = n_fft // 4
    win = np.hanning(n_fft)
    bins = np.arange(n_fft // 2 + 1)
    omega = 2 * np.pi * hop * bins / n_fft  # expected phase advance per hop
    target = int(round(x.shape[0] / rate))
    out_ch = []
    for c in range(x.shape[1]):
        y = np.concatenate([np.zeros(n_fft), x[:, c], np.zeros(2 * n_fft)])
        n_frames = 1 + (len(y) - n_fft) // hop
        S = np.stack([np.fft.rfft(win * y[i * hop: i * hop + n_fft]) for i in range(n_frames)])
        steps = np.arange(0, n_frames - 1, rate)
        out = np.zeros(n_fft + hop * len(steps))
        norm = np.zeros_like(out)
        phase = np.angle(S[0])
        for k, t in enumerate(steps):
            i = int(t)
            frac = t - i
            a, b = S[i], S[i + 1]
            mag = (1 - frac) * np.abs(a) + frac * np.abs(b)
            if k:
                dphi = np.angle(b) - np.angle(a) - omega
                dphi -= 2 * np.pi * np.round(dphi / (2 * np.pi))
                adv = omega + dphi
                peaks = np.nonzero((mag[1:-1] > mag[:-2]) & (mag[1:-1] >= mag[2:]))[0] + 1
                if len(peaks):
                    new_phase = phase + adv  # fallback for bins before the first peak
                    new_phase[peaks] = phase[peaks] + adv[peaks]
                    # each bin keeps its phase offset relative to the nearest peak in the input
                    mids = (peaks[:-1] + peaks[1:]) // 2
                    owner = peaks[np.searchsorted(mids, bins, side="right")]
                    in_phase = np.angle(a)
                    new_phase = new_phase[owner] + (in_phase - in_phase[owner])
                    phase = new_phase
                else:
                    phase = phase + adv
            frame = np.fft.irfft(mag * np.exp(1j * phase), n_fft) * win
            out[k * hop: k * hop + n_fft] += frame
            norm[k * hop: k * hop + n_fft] += win ** 2
        out = out / np.maximum(norm, 1e-3)
        out_ch.append(out[n_fft: n_fft + target])
    n = min(len(o) for o in out_ch)
    return np.stack([o[:n] for o in out_ch], axis=1)


def pitch_shift(x: np.ndarray, semitones: float, preserve_time: bool = True) -> np.ndarray:
    ratio = 2 ** (semitones / 12)
    if not preserve_time:
        return varispeed(x, ratio)
    stretched = time_stretch(x, 1 / ratio)  # longer by ratio, same pitch
    return varispeed(stretched, ratio)  # back to original length, pitch * ratio


# ---- EQ (RBJ cookbook) -----------------------------------------------------------------

EQ_TYPES = ("lowpass", "highpass", "bandpass", "lowshelf", "highshelf", "peak", "notch")


def eq_biquad(kind: str, freq: float, gain_db: float, q: float, sr: int):
    w0 = 2 * np.pi * min(freq, sr * 0.49) / sr
    cw, sw = np.cos(w0), np.sin(w0)
    alpha = sw / (2 * q)
    A = 10 ** (gain_db / 40)
    if kind == "lowpass":
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]
        a = [1 + alpha, -2 * cw, 1 - alpha]
    elif kind == "highpass":
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
        a = [1 + alpha, -2 * cw, 1 - alpha]
    elif kind == "bandpass":
        b = [alpha, 0, -alpha]
        a = [1 + alpha, -2 * cw, 1 - alpha]
    elif kind == "notch":
        b = [1, -2 * cw, 1]
        a = [1 + alpha, -2 * cw, 1 - alpha]
    elif kind == "peak":
        b = [1 + alpha * A, -2 * cw, 1 - alpha * A]
        a = [1 + alpha / A, -2 * cw, 1 - alpha / A]
    elif kind in ("lowshelf", "highshelf"):
        sq = 2 * np.sqrt(A) * alpha
        s = 1 if kind == "lowshelf" else -1
        b = [A * ((A + 1) - s * (A - 1) * cw + sq), s * 2 * A * ((A - 1) - s * (A + 1) * cw),
             A * ((A + 1) - s * (A - 1) * cw - sq)]
        a = [(A + 1) + s * (A - 1) * cw + sq, -s * 2 * ((A - 1) + s * (A + 1) * cw),
             (A + 1) + s * (A - 1) * cw - sq]
    else:
        raise KilnError(f"Unknown EQ band type {kind!r}; use one of {list(EQ_TYPES)}.")
    return np.array(b) / a[0], np.array(a) / a[0]


def eq(x: np.ndarray, bands: list[dict], sr: int) -> np.ndarray:
    x = as2d(x)
    for i, bnd in enumerate(bands):
        if not isinstance(bnd, dict):
            raise KilnError(f"eq band {i} must be an object.")
        kind = bnd.get("type", "peak")
        freq = float(bnd.get("freq", 1000))
        if not 10 <= freq <= 22000:
            raise KilnError(f"eq band {i}: freq must be 10..22000 Hz.")
        gain = float(bnd.get("gain_db", 0))
        if not -36 <= gain <= 36:
            raise KilnError(f"eq band {i}: gain_db must be -36..36.")
        q = float(bnd.get("q", 0.707))
        b, a = eq_biquad(kind, freq, gain, q, sr)
        x = signal.lfilter(b, a, x, axis=0)
    return x
