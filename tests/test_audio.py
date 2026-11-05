import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kiln.audio import analyze, master, ops, synth
from kiln.audio.presets import PRESETS
from kiln.project import Project
from kiln.util import KilnError

SR = 44100
TONE = {"duration": 0.3, "layers": [{"wave": "sine", "freq": 440,
                                     "adsr": {"attack": 0.01, "decay": 0.05, "sustain": 0.6,
                                              "release": 0.05}}]}


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("audio_test", 1, "pico8")
    return p


# ---- loudness / mastering --------------------------------------------------------------

@pytest.mark.parametrize("sr", [44100, 48000])
def test_lufs_reference_sine(sr):
    t = np.arange(sr * 3) / sr
    assert master.lufs(np.sin(2 * np.pi * 997 * t)[:, None], sr) == pytest.approx(-3.01, abs=0.02)
    assert master.lufs(0.1 * np.sin(2 * np.pi * 997 * t)[:, None], sr) == pytest.approx(-23.01, abs=0.02)


def test_lufs_gating_ignores_silence():
    t = np.arange(SR * 10) / SR  # long enough that boundary blocks barely matter
    tone = 0.1 * np.sin(2 * np.pi * 997 * t)
    padded = np.concatenate([tone, np.zeros(SR * 20)])
    assert master.lufs(padded[:, None], SR) == pytest.approx(master.lufs(tone[:, None], SR), abs=0.1)


def test_limiter_respects_ceiling():
    x = np.zeros((SR // 2, 1))
    x[1000:1100, 0] = 2.0  # +6 dB burst
    y, gr = master.limit(x, SR, 0.8)
    assert np.max(np.abs(y)) <= 0.8 + 1e-9 and gr > 0


def test_master_hits_target_and_ceiling():
    x = synth.render(TONE, 1, SR)
    y, info = master.master(x, SR, {"loudness_target_lufs": -16, "true_peak_dbtp": -1}, {})
    assert master.lufs(y, SR) == pytest.approx(-16, abs=0.15)
    assert master.true_peak_db(y) <= -1 + 1e-6
    assert abs(y[0, 0]) < 1e-3 and abs(y[-1, 0]) < 1e-3  # fades


def test_trim_silence():
    x = np.zeros((SR, 1))
    x[SR // 2: SR // 2 + 4410, 0] = 0.5
    y = master.trim_silence(x, SR)
    assert 4410 <= len(y) <= 4410 + int(0.012 * SR)


# ---- synth ----------------------------------------------------------------------------------

@pytest.mark.parametrize("wave", synth.WAVES)
def test_oscillators_bounded_and_pitched(wave):
    f = np.full(SR, 441.0)
    y = synth.oscillator(wave, f, SR, 0.3)
    assert np.max(np.abs(y)) < 1.6 and abs(np.mean(y)) < 0.05
    spec = np.abs(np.fft.rfft(y))
    assert abs(np.argmax(spec) - 441) <= 1  # fundamental


@pytest.mark.parametrize("color", synth.NOISES)
def test_noise_colors_tilt(color):
    y = synth.noise(color, SR, np.random.default_rng(0), SR)
    spec = np.abs(np.fft.rfft(y)) ** 2
    f = np.fft.rfftfreq(SR, 1 / SR)
    lo, hi = spec[(f > 100) & (f < 400)].mean(), spec[(f > 6400) & (f < 12800)].mean()
    expect = {"white": (0.5, 2), "pink": (8, 80), "brown": (300, 1e6)}[color]
    assert expect[0] < lo / hi < expect[1]


def test_pitch_envelope_moves():
    r = {"duration": 0.5, "channels": 1, "layers": [{"wave": "sine", "pitch": {
        "start": 200, "end": 2000, "time": 0.5, "curve": "exp"}, "adsr": {"sustain": 1}}],
         "master": {}}
    y = synth.render(r, 0, SR)[:, 0]
    first, last = y[: SR // 10], y[int(SR * 0.35): int(SR * 0.45)]
    peak_hz = lambda s: np.fft.rfftfreq(len(s), 1 / SR)[np.argmax(np.abs(np.fft.rfft(s * np.hanning(len(s)))))]
    assert peak_hz(last) > 3 * peak_hz(first)


def test_adsr_shape():
    e = synth.adsr({"attack": 0.01, "decay": 0.02, "sustain": 0.5, "release": 0.03}, 0.1, 1000)
    assert len(e) == 130 and e[0] == 0 and e[9] < 1
    assert e[50] == pytest.approx(0.5) and e[-1] == pytest.approx(0, abs=1e-9)


def test_pan_and_auto_channels():
    r = {"duration": 0.2, "layers": [{"wave": "sine", "freq": 300, "pan": -1}]}
    y = synth.render(r, 0, SR)
    assert y.shape[1] == 2 and np.max(np.abs(y[:, 1])) < 1e-9
    assert synth.render(TONE, 0, SR).shape[1] == 1


def test_start_offset():
    r = {"duration": 0.3, "layers": [{"wave": "sine", "freq": 300, "start": 0.1, "length": 0.1,
                                      "adsr": {"attack": 0, "release": 0}}]}
    y = synth.render(r, 0, SR)[:, 0]
    assert np.max(np.abs(y[: int(0.099 * SR)])) == 0 and np.max(np.abs(y[int(0.12 * SR):int(0.18 * SR)])) > 0.5


def test_filters_and_sweep():
    x = synth.noise("white", SR, np.random.default_rng(1), SR)[:, None]
    lp = synth.swept_filter(x, {"type": "lowpass", "cutoff": 500}, SR)
    hp = synth.swept_filter(x, {"type": "highpass", "cutoff": 5000}, SR)
    f = np.fft.rfftfreq(SR, 1 / SR)
    band = lambda y, a, b: (np.abs(np.fft.rfft(y[:, 0])) ** 2)[(f > a) & (f < b)].mean()
    assert band(lp, 100, 300) > 100 * band(lp, 8000, 12000)
    assert band(hp, 8000, 12000) > 100 * band(hp, 100, 300)
    sw = synth.swept_filter(x, {"type": "lowpass", "cutoff": 8000, "cutoff_end": 300,
                                "sweep_time": 1.0}, SR)
    early, late = sw[: SR // 5], sw[-SR // 5:]
    assert np.std(np.diff(early[:, 0])) > 3 * np.std(np.diff(late[:, 0]))


def test_effects_run_and_change_signal():
    x = synth.render(TONE, 0, SR)
    for fx in ({"type": "bitcrush", "bits": 4, "downsample": 4},
               {"type": "distortion", "drive": 8, "mix": 1},
               {"type": "reverb", "room": 0.7, "mix": 0.5},
               {"type": "delay", "time": 0.05, "feedback": 0.5, "mix": 0.5},
               {"type": "compressor", "threshold_db": -30, "ratio": 8},
               {"type": "bandpass", "cutoff": 1000, "q": 2}):
        synth.validate({"duration": 0.3, "layers": TONE["layers"], "effects": [fx]})
        y = synth.apply_effects(x.copy(), [fx], SR)
        assert y.shape == x.shape and np.all(np.isfinite(y)) and not np.allclose(x, y), fx["type"]
    assert len(np.unique(synth.bitcrush(x, 3, 1))) <= 9


def test_delay_tail_extends_render():
    r = dict(TONE, effects=[{"type": "delay", "time": 0.2, "feedback": 0.5, "mix": 0.5}])
    assert len(synth.render(r, 0, SR)) > len(synth.render(TONE, 0, SR)) + 0.5 * SR


def test_deterministic_with_seed():
    r = {"duration": 0.2, "layers": [{"source": "noise", "color": "pink"}]}
    assert np.array_equal(synth.render(r, 5, SR), synth.render(r, 5, SR))
    assert not np.array_equal(synth.render(r, 5, SR), synth.render(r, 6, SR))


@pytest.mark.parametrize("bad,msg", [
    ({"layers": []}, "layers"),
    ({"layers": [{"wave": "kazoo"}]}, "wave"),
    ({"layers": [{"source": "noise", "color": "blue"}]}, "color"),
    ({"layers": [{"wave": "sine", "pan": 3}]}, "pan"),
    ({"layers": [{"wave": "sine"}], "effects": [{"type": "flanger"}]}, "type"),
    ({"layers": [{"wave": "sine", "pitch": {"start": 100, "curve": "wobbly"}}]}, "curve"),
    ({"duration": 60, "layers": [{"wave": "sine"}]}, "duration"),
    ("nope", "object"),
])
def test_validation_errors(bad, msg):
    with pytest.raises(KilnError, match=msg):
        synth.validate(bad)


def test_validate_does_not_mutate():
    r = json.loads(json.dumps(TONE))
    synth.validate(r)
    assert r == TONE


# ---- analysis -----------------------------------------------------------------------------------

def test_click_detector():
    t = np.arange(SR // 4) / SR
    assert analyze.find_clicks(0.5 * synth.oscillator("square", np.full(len(t), 280.0), SR), SR) == []
    s = 0.5 * np.sin(2 * np.pi * 440 * t)
    s[5000:] *= 0.2
    clicks = analyze.find_clicks(s, SR)
    assert len(clicks) == 1 and abs(clicks[0] - 5000 / SR) < 0.001


def test_metrics_flags():
    t = np.arange(SR // 2) / SR
    clipped = np.clip(1.5 * np.sin(2 * np.pi * 60 * t), -1, 1)
    m = analyze.metrics((clipped * 32767).astype(np.int16), SR, expected=(1.0, 2.0))
    joined = " ".join(m["warnings"])
    assert m["clipping_samples"] > 0 and "clipping" in joined
    assert "muddy" in joined and "length" in joined


# ---- ops ------------------------------------------------------------------------------------------

def test_sfx_create_preset_writes_everything(proj: Project):
    res = ops.sfx_create(proj, asset_id="jump", preset="jump", seed=3, tags=["player"])
    e = proj.get("jump")
    assert e.type == "sfx" and e.master == "audio/sfx/jump.wav" and e.needs_review
    info = sf.info(proj.abs(e.master))
    assert info.samplerate == 44100 and info.subtype == "PCM_16"
    assert sf.info(proj.abs(res["ogg"])).format == "OGG"
    spec = json.loads(proj.abs(e.source_spec).read_text())
    assert spec["preset"] == "jump" and spec["recipe"] == PRESETS["jump"] and spec["seed"] == 3
    assert proj.abs(e.preview).read_bytes()[:4] == b"\x89PNG"
    assert res["metrics"]["lufs"] == pytest.approx(-16, abs=0.3)
    assert res["metrics"]["clipping_samples"] == 0
    assert e.dimensions["sample_rate"] == 44100


@pytest.mark.parametrize("name", sorted(PRESETS))
def test_every_preset_renders_clean(proj, name):
    res = ops.sfx_create(proj, asset_id=name, preset=name, seed=1)
    m = res["metrics"]
    assert m["clipping_samples"] == 0 and not m["clicks_s"]
    assert m["true_peak_dbtp"] <= -1.0 + 1e-6
    assert m["start_amp"] < 0.01 and m["end_amp"] < 0.01
    assert -18.5 <= m["lufs"] <= -15.5


def test_sfx_create_args(proj):
    with pytest.raises(KilnError, match="exactly one"):
        ops.sfx_create(proj, asset_id="x")
    with pytest.raises(KilnError, match="Unknown preset"):
        ops.sfx_create(proj, asset_id="x", preset="moo")
    ops.sfx_create(proj, asset_id="x", recipe=json.dumps(TONE))
    with pytest.raises(KilnError, match="already exists"):
        ops.sfx_create(proj, asset_id="x", recipe=TONE)


def test_sfx_revise_and_revert(proj: Project):
    ops.sfx_create(proj, asset_id="tone", recipe=TONE, seed=9)
    r2 = dict(TONE, duration=0.6, layers=[dict(TONE["layers"][0], freq=880)])
    res = ops.sfx_revise(proj, "tone", r2, note="octave up")
    e = proj.get("tone")
    assert res["revision"] == 2 and e.revisions[-1]["note"] == "octave up"
    assert json.loads(proj.abs(e.source_spec).read_text())["seed"] == 9
    proj.revert("tone", 1)
    assert json.loads(proj.abs(proj.get("tone").source_spec).read_text())["recipe"] == TONE


def test_sfx_variations(proj: Project):
    ops.sfx_create(proj, asset_id="coin", preset="coin", seed=2, tags=["pickup"])
    res = ops.sfx_variations(proj, "coin", count=3, pitch_semitones=1.0, time_jitter=0.08)
    ids = [v["asset_id"] for v in res["variations"]]
    assert ids == ["coin_v01", "coin_v02", "coin_v03"]
    for v in res["variations"]:
        assert abs(v["pitch_semitones"]) <= 1 and 0.92 <= v["time_scale"] <= 1.08
        e = proj.get(v["asset_id"])
        assert "variation" in e.tags and "pickup" in e.tags
    wavs = {sf.read(proj.abs(f"audio/sfx/{i}.wav"))[0].tobytes() for i in ids}
    assert len(wavs) == 3
    more = ops.sfx_variations(proj, "coin", count=1)
    assert more["variations"][0]["asset_id"] == "coin_v04"


def test_jitter_recipe_scales():
    r = ops.jitter_recipe(PRESETS["jump"], 12, 2.0)
    assert r["layers"][0]["pitch"]["start"] == pytest.approx(560)
    assert r["duration"] == pytest.approx(0.44)
    assert r["layers"][0]["adsr"]["decay"] == pytest.approx(0.24)


def test_sfx_analyze(proj):
    ops.sfx_create(proj, asset_id="hit", preset="hit", seed=1)
    res = ops.sfx_analyze(proj, "hit")
    for k in ("duration_s", "peak_dbfs", "rms_dbfs", "lufs", "spectral_centroid_hz",
              "clipping_samples", "true_peak_dbtp", "warnings"):
        assert k in res
    assert res["_png"][:4] == b"\x89PNG"


def test_audition_page(proj):
    ops.sfx_create(proj, asset_id="coin", preset="coin", seed=1, tags=["pickup"])
    ops.sfx_create(proj, asset_id="jump", preset="jump", seed=1)
    res = ops.sfx_audition_page(proj)
    html = proj.abs(res["page"]).read_text()
    assert res["sounds"] == 2
    assert "audio/sfx/coin.wav" in html and "previews/jump.png" in html
    assert "localStorage" in html and "</script>" in html
    data = json.loads(html.split("const DATA = ", 1)[1].split(";\n", 1)[0])
    assert {d["id"] for d in data} == {"coin", "jump"}
