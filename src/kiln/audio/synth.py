"""JSON-recipe synth: oscillator/noise layers -> per-layer + master effects -> float stereo buffer.

Recipe:
{
  "duration": 0.5,                    # seconds of note time (effect tails are added automatically)
  "channels": "auto",                 # 1, 2 or "auto" (stereo only if any layer is panned)
  "layers": [{
      "source": "osc" | "noise",
      "wave": "sine|square|saw|triangle|pulse", "pulse_width": 0.25,     # osc
      "color": "white|pink|brown",                                       # noise
      "freq": 440,                                                       # Hz, or use "pitch":
      "pitch": {"start": 300, "end": 900, "time": 0.15, "curve": "exp"}, # linear|exp|log
      "vibrato": {"rate": 6, "depth": 0.3, "delay": 0.05},               # depth in semitones
      "adsr": {"attack": 0.005, "decay": 0.1, "sustain": 0.4, "release": 0.1},
      "length": 0.2,                  # note-on time before release (default: duration - start)
      "start": 0.0, "gain": 0.8 (or "gain_db": -2), "pan": 0.0,
      "effects": [ ... ]              # optional, same types as master effects
  }],
  "effects": [                        # master chain, in order
      {"type": "lowpass|highpass|bandpass", "cutoff": 2000, "cutoff_end": 400, "sweep_time": 0.3,
       "q": 0.707},
      {"type": "bitcrush", "bits": 6, "downsample": 4},
      {"type": "distortion", "drive": 4, "mix": 1.0},
      {"type": "reverb", "room": 0.5, "damping": 0.4, "mix": 0.2},
      {"type": "delay", "time": 0.12, "feedback": 0.35, "mix": 0.3},
      {"type": "compressor", "threshold_db": -18, "ratio": 4, "attack": 0.003, "release": 0.08,
       "makeup_db": 0}
  ],
  "master": {"normalize": true, "trim": true, "fade_ms": 5, "loudness_lufs": null,
             "max_limit_db": 6}          # most limiter gain reduction allowed to reach the target
}
"""

from __future__ import annotations

import copy
from typing import Any

import numpy as np
from scipy import signal

from ..util import KilnError

WAVES = ("sine", "square", "saw", "triangle", "pulse")
NOISES = ("white", "pink", "brown")
FILTERS = ("lowpass", "highpass", "bandpass")
EFFECTS = FILTERS + ("bitcrush", "distortion", "reverb", "delay", "compressor")
CURVES = ("linear", "exp", "log")
MAX_DURATION = 10.0
MAX_LAYERS = 16
BLOCK = 64  # samples per coefficient update for swept filters


# ---- validation ---------------------------------------------------------------------

def _num(d: dict, key: str, default: float, lo: float, hi: float, where: str) -> float:
    v = d.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise KilnError(f"{where}.{key} must be a number, got {v!r}.")
    if not lo <= v <= hi:
        raise KilnError(f"{where}.{key} must be in [{lo}, {hi}], got {v}.")
    d[key] = float(v)  # fill defaults into the (copied) recipe
    return float(v)


def validate(recipe: Any) -> dict[str, Any]:
    """Normalize a recipe (fill defaults) or raise KilnError with a precise path."""
    if not isinstance(recipe, dict):
        raise KilnError("recipe must be a JSON object.")
    r = copy.deepcopy(recipe)
    r["duration"] = _num(r, "duration", 0.5, 0.01, MAX_DURATION, "recipe")
    ch = r.get("channels", "auto")
    if ch not in ("auto", 1, 2):
        raise KilnError("recipe.channels must be 1, 2 or 'auto'.")
    layers = r.get("layers")
    if not isinstance(layers, list) or not 1 <= len(layers) <= MAX_LAYERS:
        raise KilnError(f"recipe.layers must be a list of 1..{MAX_LAYERS} layers.")
    for i, L in enumerate(layers):
        w = f"layers[{i}]"
        if not isinstance(L, dict):
            raise KilnError(f"{w} must be an object.")
        src = L.setdefault("source", "noise" if "color" in L else "osc")
        if src == "osc":
            L.setdefault("wave", "sine")
            if L["wave"] not in WAVES:
                raise KilnError(f"{w}.wave must be one of {list(WAVES)}.")
            _num(L, "pulse_width", 0.25, 0.01, 0.99, w)
            if "pitch" in L:
                p = L["pitch"]
                if not isinstance(p, dict):
                    raise KilnError(f"{w}.pitch must be an object.")
                _num(p, "start", 440, 1, 20000, f"{w}.pitch")
                _num(p, "end", p.get("start", 440), 1, 20000, f"{w}.pitch")
                _num(p, "time", r["duration"], 0.001, MAX_DURATION, f"{w}.pitch")
                if p.get("curve", "exp") not in CURVES:
                    raise KilnError(f"{w}.pitch.curve must be one of {list(CURVES)}.")
            else:
                _num(L, "freq", 440, 1, 20000, w)
        elif src == "noise":
            L.setdefault("color", "white")
            if L["color"] not in NOISES:
                raise KilnError(f"{w}.color must be one of {list(NOISES)}.")
        else:
            raise KilnError(f"{w}.source must be 'osc' or 'noise'.")
        if "vibrato" in L:
            v = L["vibrato"]
            _num(v, "rate", 6, 0, 100, f"{w}.vibrato")
            _num(v, "depth", 0.5, 0, 24, f"{w}.vibrato")
            _num(v, "delay", 0, 0, MAX_DURATION, f"{w}.vibrato")
        env = L.setdefault("adsr", {})
        for k, dflt, hi in (("attack", 0.005, 10), ("decay", 0.1, 10), ("sustain", 0.7, 1),
                            ("release", 0.1, 10)):
            _num(env, k, dflt, 0, hi, f"{w}.adsr")
        _num(L, "start", 0, 0, MAX_DURATION, w)
        _num(L, "length", max(0.001, r["duration"] - L.get("start", 0)), 0.001, MAX_DURATION, w)
        _num(L, "gain", 0.8, 0, 4, w)
        _num(L, "gain_db", 0, -96, 24, w)
        _num(L, "pan", 0, -1, 1, w)
        _validate_effects(L.get("effects", []), f"{w}.effects")
    _validate_effects(r.get("effects", []), "recipe.effects")
    m = r.setdefault("master", {})
    if not isinstance(m, dict):
        raise KilnError("recipe.master must be an object.")
    _num(m, "fade_ms", 5, 0, 500, "master")
    _num(m, "max_limit_db", 6, 0, 24, "master")
    if m.get("loudness_lufs") is not None:
        _num(m, "loudness_lufs", -16, -60, 0, "master")
    return r


def _validate_effects(effects: Any, where: str) -> None:
    if not isinstance(effects, list):
        raise KilnError(f"{where} must be a list.")
    for i, fx in enumerate(effects):
        w = f"{where}[{i}]"
        if not isinstance(fx, dict) or fx.get("type") not in EFFECTS:
            raise KilnError(f"{w}.type must be one of {list(EFFECTS)}.")
        t = fx["type"]
        if t in FILTERS:
            _num(fx, "cutoff", 1000, 10, 22000, w)
            _num(fx, "cutoff_end", fx.get("cutoff", 1000), 10, 22000, w)
            _num(fx, "sweep_time", 0, 0, MAX_DURATION, w)
            _num(fx, "q", 0.707, 0.1, 30, w)
        elif t == "bitcrush":
            _num(fx, "bits", 8, 1, 16, w)
            _num(fx, "downsample", 1, 1, 64, w)
        elif t == "distortion":
            _num(fx, "drive", 3, 0.1, 100, w)
            _num(fx, "mix", 1, 0, 1, w)
        elif t == "reverb":
            _num(fx, "room", 0.5, 0, 1, w)
            _num(fx, "damping", 0.4, 0, 1, w)
            _num(fx, "mix", 0.25, 0, 1, w)
        elif t == "delay":
            _num(fx, "time", 0.15, 0.001, 2, w)
            _num(fx, "feedback", 0.3, 0, 0.95, w)
            _num(fx, "mix", 0.3, 0, 1, w)
        elif t == "compressor":
            _num(fx, "threshold_db", -18, -60, 0, w)
            _num(fx, "ratio", 4, 1, 50, w)
            _num(fx, "attack", 0.003, 0.0001, 1, w)
            _num(fx, "release", 0.08, 0.001, 3, w)
            _num(fx, "makeup_db", 0, -24, 24, w)


def effect_tail(effects: list[dict]) -> float:
    tail = 0.0
    for fx in effects:
        if fx["type"] == "reverb":
            tail += 0.3 + 2.0 * fx.get("room", 0.5)
        elif fx["type"] == "delay":
            fb = fx.get("feedback", 0.3)
            repeats = np.log(0.001) / np.log(max(fb, 1e-3)) if fb > 0 else 1
            tail += fx.get("time", 0.15) * min(repeats, 40)
    return tail


def expected_length(r: dict) -> tuple[float, float]:
    """(min, max) plausible mastered length for a validated recipe."""
    note_end = max(L["start"] + L["length"] + L["adsr"]["release"] for L in r["layers"])
    tails = max(effect_tail(L.get("effects", [])) for L in r["layers"]) + effect_tail(
        r.get("effects", []))
    return round(0.4 * note_end, 3), round(max(r["duration"], note_end) + tails + 0.05, 3)


# ---- sources ---------------------------------------------------------------------------

def _freq_curve(L: dict, n: int, sr: int) -> np.ndarray:
    t = np.arange(n) / sr
    if "pitch" in L:
        p = L["pitch"]
        f0, f1 = float(p["start"]), float(p.get("end", p["start"]))
        prog = np.clip(t / float(p.get("time", n / sr)), 0, 1)
        curve = p.get("curve", "exp")
        if curve == "linear":
            f = f0 + (f1 - f0) * prog
        elif curve == "exp":
            f = f0 * (f1 / f0) ** prog
        else:  # log: fast change that settles (ease-out in log-frequency)
            f = f0 * (f1 / f0) ** (1 - (1 - prog) ** 3)
    else:
        f = np.full(n, float(L.get("freq", 440)))
    if "vibrato" in L:
        v = L["vibrato"]
        depth = float(v.get("depth", 0.5)) * (t >= float(v.get("delay", 0)))
        f = f * 2 ** (depth / 12 * np.sin(2 * np.pi * float(v.get("rate", 6)) * t))
    return np.clip(f, 1, sr / 2 - 1)


def _polyblep(t: np.ndarray, dt: np.ndarray) -> np.ndarray:
    out = np.zeros_like(t)
    m = t < dt
    x = t[m] / dt[m]
    out[m] = 2 * x - x * x - 1
    m = t > 1 - dt
    x = (t[m] - 1) / dt[m]
    out[m] = x * x + 2 * x + 1
    return out


def oscillator(wave: str, freq: np.ndarray, sr: int, pulse_width: float = 0.25) -> np.ndarray:
    dt = freq / sr
    phase = np.cumsum(dt) - dt[0]  # cycles, starts at 0
    t = phase % 1.0
    if wave == "sine":
        return np.sin(2 * np.pi * phase)
    if wave == "triangle":
        return 1 - 4 * np.abs(t - 0.5)  # starts at -1 -> fine; mild aliasing is acceptable
    if wave == "saw":
        return (2 * t - 1) - _polyblep(t, dt)
    pw = 0.5 if wave == "square" else pulse_width
    y = np.where(t < pw, 1.0, -1.0)
    y += _polyblep(t, dt) - _polyblep((t - pw) % 1.0, dt)
    return y - (2 * pw - 1)  # remove DC of asymmetric pulses


def noise(color: str, n: int, rng: np.random.Generator, sr: int) -> np.ndarray:
    w = rng.standard_normal(n)
    if color == "white":
        y = w
    elif color == "pink":
        spec = np.fft.rfft(w)
        f = np.fft.rfftfreq(n, 1 / sr)
        f[0] = f[1] if n > 1 else 1
        y = np.fft.irfft(spec / np.sqrt(f), n)
    else:  # brown: leaky integrator + DC block
        y = signal.lfilter([1], [1, -0.995], w)
        y = signal.lfilter([1, -1], [1, -0.995], y)
    y = y - y.mean()
    peak = np.max(np.abs(y)) or 1
    return y / peak


def adsr(env: dict, length: float, sr: int) -> np.ndarray:
    a, d, s, r = (float(env.get(k, dv)) for k, dv in
                  (("attack", 0.005), ("decay", 0.1), ("sustain", 0.7), ("release", 0.1)))
    n_on = max(1, int(round(length * sr)))
    n_rel = int(round(r * sr))
    e = np.empty(n_on + n_rel)
    na = min(int(round(a * sr)), n_on)
    nd = min(int(round(d * sr)), n_on - na)
    e[:na] = np.linspace(0, 1, na, endpoint=False) if na else []
    if nd:
        k = np.linspace(0, 1, nd, endpoint=False)
        e[na:na + nd] = s + (1 - s) * (1 - k) ** 2
    e[na + nd:n_on] = s if nd or na < n_on else 1
    if na and not nd and na == n_on:
        e[:n_on] = np.linspace(0, 1, n_on)
    level = e[n_on - 1]
    if n_rel:
        k = np.linspace(0, 1, n_rel)
        e[n_on:] = level * (1 - k) ** 2
    return e


# ---- filters & effects --------------------------------------------------------------------

def _biquad(kind: str, fc: float, q: float, sr: int) -> tuple[np.ndarray, np.ndarray]:
    w0 = 2 * np.pi * min(fc, sr * 0.49) / sr
    cw, sw = np.cos(w0), np.sin(w0)
    alpha = sw / (2 * q)
    if kind == "lowpass":
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]
    elif kind == "highpass":
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
    else:  # bandpass, 0 dB peak
        b = [alpha, 0, -alpha]
    a = [1 + alpha, -2 * cw, 1 - alpha]
    return np.array(b) / a[0], np.array(a) / a[0]


def swept_filter(x: np.ndarray, fx: dict, sr: int) -> np.ndarray:
    kind, q = fx["type"], float(fx.get("q", 0.707))
    f0 = float(fx.get("cutoff", 1000))
    f1 = float(fx.get("cutoff_end", f0))
    if f0 == f1:
        b, a = _biquad(kind, f0, q, sr)
        return signal.lfilter(b, a, x, axis=0)
    sweep = float(fx.get("sweep_time") or len(x) / sr)
    y = np.empty_like(x)
    zi = np.zeros((2,) + x.shape[1:])
    for s in range(0, len(x), BLOCK):
        prog = min(1.0, (s / sr) / sweep)
        fc = f0 * (f1 / f0) ** prog  # exponential sweep
        b, a = _biquad(kind, fc, q, sr)
        y[s:s + BLOCK], zi = signal.lfilter(b, a, x[s:s + BLOCK], axis=0, zi=zi)
    return y


def bitcrush(x: np.ndarray, bits: float, downsample: float) -> np.ndarray:
    ds = int(downsample)
    if ds > 1:
        idx = (np.arange(len(x)) // ds) * ds
        x = x[idx]
    levels = 2 ** (float(bits) - 1)
    return np.round(x * levels) / levels


def distortion(x: np.ndarray, drive: float, mix: float) -> np.ndarray:
    wet = np.tanh(drive * x) / np.tanh(drive)
    return (1 - mix) * x + mix * wet


def reverb(x: np.ndarray, room: float, damping: float, mix: float, sr: int) -> np.ndarray:
    """Schroeder/Freeverb-style: 4 parallel damped combs + 2 allpasses, decorrelated per channel."""
    combs = [1116, 1188, 1277, 1356]
    allp = [556, 441]
    scale = sr / 44100
    fb = 0.7 + 0.28 * room
    out = np.zeros_like(x)
    for ch in range(x.shape[1]):
        spread = 23 * ch
        dry = x[:, ch]
        acc = np.zeros(len(dry))
        lp = signal.lfilter([1 - damping], [1, -damping], dry)  # pre-damp highs
        for c in combs:
            d = int((c + spread) * scale)
            a = np.zeros(d + 1)
            a[0], a[d] = 1, -fb
            acc += signal.lfilter([1], a, lp)
        acc /= len(combs)
        for ap in allp:
            d = int((ap + spread) * scale)
            g = 0.5
            b = np.zeros(d + 1)
            a = np.zeros(d + 1)
            b[0], b[d] = -g, 1
            a[0], a[d] = 1, -g
            acc = signal.lfilter(b, a, acc)
        out[:, ch] = acc
    return (1 - mix) * x + mix * out


def delay(x: np.ndarray, time: float, feedback: float, mix: float, sr: int) -> np.ndarray:
    d = max(1, int(time * sr))
    a = np.zeros(d + 1)
    a[0], a[d] = 1, -feedback
    b = np.zeros(d + 1)
    b[d] = 1  # first echo after `time`
    wet = signal.lfilter(b, a, x, axis=0)
    return (1 - mix) * x + mix * wet


def compressor(x: np.ndarray, threshold_db: float, ratio: float, attack: float, release: float,
               makeup_db: float, sr: int) -> np.ndarray:
    level = np.max(np.abs(x), axis=1)
    ga = np.exp(-1 / (attack * sr))
    gr = np.exp(-1 / (release * sr))
    env = np.empty_like(level)
    e = 0.0
    for i, v in enumerate(level):  # peak follower; ~44k iterations/s of audio, fine for SFX
        g = ga if v > e else gr
        e = g * e + (1 - g) * v
        env[i] = e
    env_db = 20 * np.log10(np.maximum(env, 1e-9))
    over = np.maximum(env_db - threshold_db, 0)
    gain_db = -over * (1 - 1 / ratio) + makeup_db
    return x * (10 ** (gain_db / 20))[:, None]


def apply_effects(x: np.ndarray, effects: list[dict], sr: int) -> np.ndarray:
    for fx in effects:
        t = fx["type"]
        if t in FILTERS:
            x = swept_filter(x, fx, sr)
        elif t == "bitcrush":
            x = bitcrush(x, fx.get("bits", 8), fx.get("downsample", 1))
        elif t == "distortion":
            x = distortion(x, float(fx.get("drive", 3)), float(fx.get("mix", 1)))
        elif t == "reverb":
            x = reverb(x, float(fx.get("room", 0.5)), float(fx.get("damping", 0.4)),
                       float(fx.get("mix", 0.25)), sr)
        elif t == "delay":
            x = delay(x, float(fx.get("time", 0.15)), float(fx.get("feedback", 0.3)),
                      float(fx.get("mix", 0.3)), sr)
        elif t == "compressor":
            x = compressor(x, float(fx.get("threshold_db", -18)), float(fx.get("ratio", 4)),
                           float(fx.get("attack", 0.003)), float(fx.get("release", 0.08)),
                           float(fx.get("makeup_db", 0)), sr)
    return x


# ---- render ----------------------------------------------------------------------------------

def render(recipe: dict, seed: int, sr: int = 44100) -> np.ndarray:
    """Validated recipe -> float64 array (n, channels), pre-mastering."""
    r = validate(recipe)
    rng = np.random.default_rng(seed)
    ch = r.get("channels", "auto")
    if ch == "auto":
        ch = 2 if any(L.get("pan", 0) != 0 for L in r["layers"]) else 1
    layer_ends = [L["start"] + L["length"] + L["adsr"]["release"] +
                  effect_tail(L.get("effects", [])) for L in r["layers"]]
    total = max(r["duration"], *layer_ends) + effect_tail(r.get("effects", []))
    n_total = int(np.ceil(total * sr)) + 1
    mix = np.zeros((n_total, ch))
    for L in r["layers"]:
        env = adsr(L["adsr"], L["length"], sr)
        n = len(env)
        if L["source"] == "osc":
            y = oscillator(L["wave"], _freq_curve(L, n, sr), sr, L.get("pulse_width", 0.25))
        else:
            y = noise(L["color"], n, rng, sr)
        y = y * env * L.get("gain", 0.8) * 10 ** (L.get("gain_db", 0) / 20)
        tail = int(effect_tail(L.get("effects", [])) * sr)
        y = np.concatenate([y, np.zeros(tail)])[:, None]
        if L.get("effects"):
            y = apply_effects(y, L["effects"], sr)
        if ch == 2:
            ang = (L.get("pan", 0) + 1) * np.pi / 4
            y = np.hstack([y * np.cos(ang), y * np.sin(ang)]) * np.sqrt(2)
        s = int(round(L["start"] * sr))
        end = min(n_total, s + len(y))
        mix[s:end] += y[: end - s]
    if r.get("effects"):
        mix = apply_effects(mix, r["effects"], sr)
    return mix
