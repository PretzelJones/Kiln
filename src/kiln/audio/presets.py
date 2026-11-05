"""Starter SFX recipes. Copied into the asset's spec on create, so revising edits the copy."""

from __future__ import annotations

import copy

from ..util import KilnError


def _env(a=0.002, d=0.1, s=0.0, r=0.05):
    return {"attack": a, "decay": d, "sustain": s, "release": r}


def _footstep(cut: float, pitch: float, click_gain: float, length: float) -> dict:
    return {
        "duration": 0.18,
        "layers": [
            {"source": "noise", "color": "pink", "adsr": _env(0.001, length, 0.0, 0.03),
             "length": length, "gain": 0.9,
             "effects": [{"type": "lowpass", "cutoff": cut, "cutoff_end": cut * 0.5, "q": 0.9}]},
            {"source": "noise", "color": "white", "adsr": _env(0.0005, 0.012, 0, 0.005),
             "length": 0.015, "gain": click_gain,
             "effects": [{"type": "bandpass", "cutoff": 2500, "q": 1.2}]},
            {"source": "osc", "wave": "sine", "pitch": {"start": pitch, "end": pitch * 0.6,
             "time": 0.05, "curve": "exp"}, "adsr": _env(0.001, 0.04, 0, 0.02), "length": 0.05,
             "gain": 0.3},
        ],
        "effects": [{"type": "highpass", "cutoff": 140}],
    }


PRESETS: dict[str, dict] = {
    "jump": {
        "duration": 0.22,
        "layers": [
            {"wave": "square", "pitch": {"start": 280, "end": 720, "time": 0.16, "curve": "exp"},
             "adsr": _env(0.003, 0.12, 0.35, 0.06), "length": 0.14, "gain": 0.6},
            {"wave": "sine", "pitch": {"start": 140, "end": 360, "time": 0.16, "curve": "exp"},
             "adsr": _env(0.003, 0.1, 0.2, 0.05), "length": 0.12, "gain": 0.4},
        ],
        "effects": [{"type": "lowpass", "cutoff": 5000}, {"type": "highpass", "cutoff": 90}],
    },
    "double_jump": {
        "duration": 0.3,
        "layers": [
            {"wave": "square", "pitch": {"start": 360, "end": 900, "time": 0.1, "curve": "exp"},
             "adsr": _env(0.002, 0.08, 0.3, 0.04), "length": 0.09, "gain": 0.5},
            {"wave": "square", "pitch": {"start": 540, "end": 1300, "time": 0.12, "curve": "exp"},
             "adsr": _env(0.002, 0.1, 0.3, 0.06), "length": 0.11, "gain": 0.5, "start": 0.08},
            {"source": "noise", "color": "white", "adsr": _env(0.01, 0.12, 0, 0.04),
             "length": 0.12, "gain": 0.12, "start": 0.08,
             "effects": [{"type": "highpass", "cutoff": 3000, "cutoff_end": 8000}]},
        ],
        "effects": [{"type": "lowpass", "cutoff": 7000}],
    },
    "land": {
        "duration": 0.2,
        "layers": [
            {"source": "noise", "color": "pink", "adsr": _env(0.001, 0.09, 0, 0.04),
             "length": 0.09, "gain": 1.0,
             "effects": [{"type": "lowpass", "cutoff": 1800, "cutoff_end": 500}]},
            {"wave": "sine", "pitch": {"start": 180, "end": 80, "time": 0.08, "curve": "exp"},
             "adsr": _env(0.001, 0.07, 0, 0.03), "length": 0.08, "gain": 0.45},
        ],
        "effects": [{"type": "highpass", "cutoff": 80}, {"type": "compressor",
                    "threshold_db": -14, "ratio": 3}],
    },
    "dash": {
        "duration": 0.3,
        "layers": [
            {"source": "noise", "color": "pink", "adsr": _env(0.02, 0.2, 0, 0.06),
             "length": 0.22, "gain": 0.9,
             "effects": [{"type": "bandpass", "cutoff": 600, "cutoff_end": 4000, "q": 1.4,
                          "sweep_time": 0.2}]},
            {"wave": "saw", "pitch": {"start": 200, "end": 90, "time": 0.2, "curve": "exp"},
             "adsr": _env(0.01, 0.15, 0, 0.05), "length": 0.18, "gain": 0.15,
             "effects": [{"type": "lowpass", "cutoff": 1500}]},
        ],
        "effects": [{"type": "highpass", "cutoff": 120}],
    },
    "sword_swing": {
        "duration": 0.28,
        "layers": [
            {"source": "noise", "color": "white", "adsr": _env(0.04, 0.16, 0, 0.05),
             "length": 0.2, "gain": 0.9,
             "effects": [{"type": "bandpass", "cutoff": 900, "cutoff_end": 3500, "q": 2.5,
                          "sweep_time": 0.12},
                         {"type": "lowpass", "cutoff": 6000}]},
        ],
        "effects": [{"type": "highpass", "cutoff": 200}],
    },
    "hit": {
        "duration": 0.2,
        "layers": [
            {"source": "noise", "color": "white", "adsr": _env(0.0005, 0.06, 0, 0.03),
             "length": 0.06, "gain": 1.0,
             "effects": [{"type": "lowpass", "cutoff": 7000, "cutoff_end": 1800}]},
            {"wave": "square", "pitch": {"start": 330, "end": 110, "time": 0.09, "curve": "exp"},
             "adsr": _env(0.0005, 0.08, 0, 0.03), "length": 0.09, "gain": 0.55},
            {"wave": "sine", "pitch": {"start": 160, "end": 70, "time": 0.1, "curve": "exp"},
             "adsr": _env(0.001, 0.08, 0, 0.03), "length": 0.08, "gain": 0.35},
        ],
        "effects": [{"type": "distortion", "drive": 2.5, "mix": 0.6},
                    {"type": "highpass", "cutoff": 90},
                    {"type": "compressor", "threshold_db": -12, "ratio": 4, "attack": 0.001}],
    },
    "enemy_hurt": {
        "duration": 0.25,
        "layers": [
            {"wave": "saw", "pitch": {"start": 520, "end": 180, "time": 0.18, "curve": "linear"},
             "vibrato": {"rate": 28, "depth": 1.5}, "adsr": _env(0.002, 0.15, 0.2, 0.05),
             "length": 0.17, "gain": 0.5},
            {"source": "noise", "color": "white", "adsr": _env(0.001, 0.05, 0, 0.02),
             "length": 0.05, "gain": 0.3},
        ],
        "effects": [{"type": "bitcrush", "bits": 7, "downsample": 2},
                    {"type": "lowpass", "cutoff": 5000}, {"type": "highpass", "cutoff": 120}],
    },
    "death": {
        "duration": 1.1,
        "layers": [
            {"wave": "square", "pitch": {"start": 440, "end": 55, "time": 0.95, "curve": "exp"},
             "vibrato": {"rate": 9, "depth": 0.8}, "adsr": _env(0.005, 0.3, 0.6, 0.2),
             "length": 0.9, "gain": 0.5},
            {"wave": "triangle", "pitch": {"start": 220, "end": 40, "time": 1.0, "curve": "exp"},
             "adsr": _env(0.005, 0.3, 0.5, 0.2), "length": 0.9, "gain": 0.4},
        ],
        "effects": [{"type": "lowpass", "cutoff": 4000, "cutoff_end": 600},
                    {"type": "highpass", "cutoff": 110},
                    {"type": "reverb", "room": 0.4, "mix": 0.15}],
    },
    "pickup": {
        "duration": 0.2,
        "layers": [
            {"wave": "pulse", "pulse_width": 0.25, "pitch": {"start": 660, "end": 1320,
             "time": 0.08, "curve": "log"}, "adsr": _env(0.002, 0.1, 0.4, 0.06),
             "length": 0.12, "gain": 0.5},
        ],
        "effects": [{"type": "lowpass", "cutoff": 8000}, {"type": "highpass", "cutoff": 200}],
    },
    "coin": {
        "duration": 0.35,
        "layers": [
            {"wave": "square", "freq": 988, "adsr": _env(0.001, 0.05, 0.6, 0.02),
             "length": 0.07, "gain": 0.45},
            {"wave": "square", "freq": 1319, "adsr": _env(0.001, 0.2, 0.0, 0.08),
             "length": 0.22, "gain": 0.45, "start": 0.07},
        ],
        "effects": [{"type": "lowpass", "cutoff": 9000}, {"type": "highpass", "cutoff": 250},
                    {"type": "delay", "time": 0.09, "feedback": 0.2, "mix": 0.12}],
    },
    "heal": {
        "duration": 0.9,
        "layers": [
            {"wave": "triangle", "freq": f, "adsr": _env(0.02, 0.2, 0.5, 0.3), "length": 0.35,
             "gain": 0.4, "start": i * 0.09, "vibrato": {"rate": 5, "depth": 0.15, "delay": 0.1},
             "pan": (-0.3, 0.0, 0.3, 0.0)[i]}
            for i, f in enumerate((523.25, 659.25, 783.99, 1046.5))
        ] + [
            {"source": "noise", "color": "white", "adsr": _env(0.2, 0.4, 0, 0.2),
             "length": 0.5, "gain": 0.05,
             "effects": [{"type": "highpass", "cutoff": 6000}]},
        ],
        "effects": [{"type": "reverb", "room": 0.6, "mix": 0.3},
                    {"type": "highpass", "cutoff": 150}],
    },
    "door": {
        "duration": 0.7,
        "layers": [
            {"wave": "saw", "pitch": {"start": 95, "end": 130, "time": 0.4, "curve": "linear"},
             "vibrato": {"rate": 13, "depth": 2.0}, "adsr": _env(0.05, 0.3, 0.4, 0.1),
             "length": 0.42, "gain": 0.35,
             "effects": [{"type": "bandpass", "cutoff": 900, "q": 3}]},
            {"source": "noise", "color": "pink", "adsr": _env(0.001, 0.12, 0, 0.06),
             "length": 0.12, "gain": 1.0, "start": 0.45,
             "effects": [{"type": "lowpass", "cutoff": 1400}]},
            {"wave": "sine", "pitch": {"start": 150, "end": 80, "time": 0.1, "curve": "exp"},
             "adsr": _env(0.001, 0.1, 0, 0.05), "length": 0.1, "gain": 0.35, "start": 0.45},
        ],
        "effects": [{"type": "highpass", "cutoff": 90},
                    {"type": "reverb", "room": 0.3, "mix": 0.12}],
    },
    "ui_select": {
        "duration": 0.06,
        "layers": [
            {"wave": "square", "freq": 1200, "adsr": _env(0.001, 0.03, 0, 0.01),
             "length": 0.035, "gain": 0.4},
        ],
        "effects": [{"type": "lowpass", "cutoff": 6000}, {"type": "highpass", "cutoff": 300}],
    },
    "ui_confirm": {
        "duration": 0.18,
        "layers": [
            {"wave": "pulse", "pulse_width": 0.3, "freq": 880, "adsr": _env(0.001, 0.05, 0.3, 0.02),
             "length": 0.06, "gain": 0.4},
            {"wave": "pulse", "pulse_width": 0.3, "freq": 1318.5,
             "adsr": _env(0.001, 0.08, 0.2, 0.05), "length": 0.09, "gain": 0.4, "start": 0.06},
        ],
        "effects": [{"type": "lowpass", "cutoff": 7000}, {"type": "highpass", "cutoff": 300}],
    },
    "ui_back": {
        "duration": 0.15,
        "layers": [
            {"wave": "pulse", "pulse_width": 0.3, "pitch": {"start": 900, "end": 450,
             "time": 0.1, "curve": "exp"}, "adsr": _env(0.001, 0.08, 0.2, 0.04),
             "length": 0.1, "gain": 0.4},
        ],
        "effects": [{"type": "lowpass", "cutoff": 6000}, {"type": "highpass", "cutoff": 250}],
    },
    "explosion": {
        "duration": 1.4,
        "layers": [
            {"source": "noise", "color": "brown", "adsr": _env(0.002, 1.0, 0, 0.3),
             "length": 1.0, "gain": 1.0,
             "effects": [{"type": "lowpass", "cutoff": 3000, "cutoff_end": 200,
                          "sweep_time": 1.0}]},
            {"source": "noise", "color": "white", "adsr": _env(0.001, 0.15, 0, 0.05),
             "length": 0.15, "gain": 0.5,
             "effects": [{"type": "lowpass", "cutoff": 8000, "cutoff_end": 1500}]},
            {"wave": "sine", "pitch": {"start": 110, "end": 50, "time": 0.6, "curve": "exp"},
             "adsr": _env(0.002, 0.4, 0, 0.2), "length": 0.4, "gain": 0.45},
        ],
        "effects": [{"type": "distortion", "drive": 3, "mix": 0.5},
                    {"type": "highpass", "cutoff": 60},
                    {"type": "compressor", "threshold_db": -16, "ratio": 4, "attack": 0.002,
                     "release": 0.2},
                    {"type": "reverb", "room": 0.5, "mix": 0.18}],
    },
    "magic_cast": {
        "duration": 0.8,
        "layers": [
            {"wave": "saw", "pitch": {"start": 300, "end": 1200, "time": 0.5, "curve": "exp"},
             "vibrato": {"rate": 7, "depth": 0.4}, "adsr": _env(0.05, 0.3, 0.5, 0.2),
             "length": 0.5, "gain": 0.3,
             "effects": [{"type": "lowpass", "cutoff": 800, "cutoff_end": 5000, "q": 4,
                          "sweep_time": 0.5}]},
            {"wave": "sine", "pitch": {"start": 600, "end": 2400, "time": 0.5, "curve": "exp"},
             "adsr": _env(0.05, 0.3, 0.4, 0.2), "length": 0.5, "gain": 0.25, "pan": 0.4},
            {"source": "noise", "color": "pink", "adsr": _env(0.1, 0.3, 0, 0.2),
             "length": 0.4, "gain": 0.15, "pan": -0.4,
             "effects": [{"type": "highpass", "cutoff": 4000}]},
        ],
        "effects": [{"type": "delay", "time": 0.11, "feedback": 0.35, "mix": 0.25},
                    {"type": "reverb", "room": 0.6, "mix": 0.25},
                    {"type": "highpass", "cutoff": 150}],
    },
    "footstep_1": _footstep(2000, 170, 0.3, 0.06),
    "footstep_2": _footstep(1700, 155, 0.25, 0.065),
    "footstep_3": _footstep(2300, 185, 0.35, 0.055),
    "footstep_4": _footstep(1900, 160, 0.28, 0.07),
}
PRESETS["footstep"] = PRESETS["footstep_1"]


def get_preset(name: str) -> dict:
    if name not in PRESETS:
        raise KilnError(f"Unknown preset {name!r}. Available: {', '.join(sorted(PRESETS))}.")
    return copy.deepcopy(PRESETS[name])
