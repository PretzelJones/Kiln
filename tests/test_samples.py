import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kiln.audio import dsp, ops as sfx_ops, samples
from kiln.project import Project
from kiln.util import KilnError

SR = 44100
URL = "https://example.org/sound/123"


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("smp_test", 1, "pico8")
    return p


def tone(path: Path, freq=440.0, secs=1.0, sr=48000, ch=1, lead=0.2) -> Path:
    t = np.arange(int(secs * sr)) / sr
    x = 0.5 * np.sin(2 * np.pi * freq * t) * np.minimum(1, (secs - t) * 20)
    x = np.concatenate([np.zeros(int(lead * sr)), x])
    sf.write(path, np.stack([x] * ch, axis=1) if ch > 1 else x, sr)
    return path


def peak_hz(x, sr=SR):
    x = x[:, 0] if x.ndim == 2 else x
    return np.fft.rfftfreq(len(x), 1 / sr)[np.argmax(np.abs(np.fft.rfft(x * np.hanning(len(x)))))]


# ---- licenses -----------------------------------------------------------------------------

@pytest.mark.parametrize("lic,canon", [("CC0", "CC0-1.0"), ("cc0-1.0", "CC0-1.0"),
    ("CC0 1.0 Universal", "CC0-1.0"), ("Creative Commons 0", "CC0-1.0"),
    ("Public Domain", "Public-Domain"), ("public-domain", "Public-Domain"), ("PD", "Public-Domain")])
def test_license_accepts(lic, canon):
    assert samples.normalize_license(lic) == canon


@pytest.mark.parametrize("lic", ["CC-BY 4.0", "CC BY-SA", "CC-BY-NC", "royalty free",
                                 "Pixabay Content License", "MIT", "", "CC0 but credit me"])
def test_license_rejects(lic):
    with pytest.raises(KilnError, match="not accepted"):
        samples.normalize_license(lic)


# ---- import ---------------------------------------------------------------------------------

def test_import_stores_license_and_original(proj: Project, tmp_path):
    src = tone(tmp_path / "Rock Hit 01.wav", ch=2)
    res = samples.sample_import(proj, path=str(src), license="CC0", source_url=URL)
    e = proj.get("rock_hit_01")
    assert e.type == "sample" and e.license == "CC0-1.0" and e.source_url == URL
    assert e.master == "audio/samples/rock_hit_01.wav"
    info = sf.info(proj.abs(e.master))
    assert info.samplerate == SR and info.channels == 2  # resampled 48k -> 44.1k
    assert proj.abs(e.parts[0]).read_bytes() == src.read_bytes()  # untouched original kept
    spec = json.loads(proj.abs(e.source_spec).read_text())
    assert spec["license_as_given"] == "CC0" and spec["original_sample_rate"] == 48000
    assert res["license"] == "CC0-1.0"


def test_import_license_and_source_optional(proj, tmp_path):
    src = tone(tmp_path / "a.wav")
    r = samples.sample_import(proj, path=str(src), asset_id="no_meta")
    assert r["license"] == "unspecified" and proj.get("no_meta").source_url == ""
    samples.sample_import(proj, path=str(src), asset_id="by_lic", license="CC-BY")
    assert proj.get("by_lic").license == "CC-BY"


def test_import_rejections(proj, tmp_path):
    src = tone(tmp_path / "a.wav")
    with pytest.raises(KilnError, match="not found"):
        samples.sample_import(proj, path=str(tmp_path / "nope.wav"), license="CC0", source_url=URL)
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"not audio at all")
    with pytest.raises(KilnError, match="decode"):
        samples.sample_import(proj, path=str(junk), license="CC0", source_url=URL)
    assert proj.load_manifest()["assets"] == {}
    samples.sample_import(proj, path=str(src), license="CC0", source_url=URL)
    with pytest.raises(KilnError, match="already exists"):
        samples.sample_import(proj, path=str(src), license="CC0", source_url=URL)


# ---- dsp --------------------------------------------------------------------------------------

def test_time_stretch_keeps_pitch():
    t = np.arange(SR) / SR
    x = 0.5 * np.sin(2 * np.pi * 440 * t)
    for rate in (0.5, 2.0):
        y = dsp.time_stretch(x, rate)
        assert abs(len(y) - SR / rate) <= 1 and abs(peak_hz(y) - 440) < 3


@pytest.mark.parametrize("st", [7, -12])
def test_pitch_shift(st):
    t = np.arange(SR) / SR
    x = 0.5 * np.sin(2 * np.pi * 440 * t)
    y = dsp.pitch_shift(x, st)
    assert abs(len(y) - SR) < 10 and abs(peak_hz(y) - 440 * 2 ** (st / 12)) < 4
    v = dsp.pitch_shift(x, st, preserve_time=False)
    assert abs(len(v) - SR / 2 ** (st / 12)) < 10


def test_eq_shelf_and_peak():
    rng = np.random.default_rng(0)
    x = rng.standard_normal((SR, 1))
    f = np.fft.rfftfreq(SR, 1 / SR)
    band = lambda y, a, b: (np.abs(np.fft.rfft(y[:, 0])) ** 2)[(f > a) & (f < b)].mean()
    y = dsp.eq(x, [{"type": "lowshelf", "freq": 200, "gain_db": 12}], SR)
    assert 10 < 10 * np.log10(band(y, 30, 80) / band(x, 30, 80)) < 13
    assert abs(10 * np.log10(band(y, 5000, 8000) / band(x, 5000, 8000))) < 1
    y = dsp.eq(x, [{"type": "peak", "freq": 1000, "gain_db": -12, "q": 2}], SR)
    assert 10 * np.log10(band(y, 950, 1050) / band(x, 950, 1050)) < -9
    with pytest.raises(KilnError):
        dsp.eq(x, [{"type": "wobble"}], SR)


# ---- process ------------------------------------------------------------------------------------

def test_process_chain_new_revision_from_original(proj: Project, tmp_path):
    samples.sample_import(proj, path=str(tone(tmp_path / "t.wav")), license="CC0", source_url=URL)
    res = samples.sample_process(proj, "t", [{"op": "trim_silence"}, {"op": "reverse"},
                                             {"op": "gain", "db": -6}], note="rev")
    assert res["revision"] == 2
    x, _ = sf.read(proj.abs("audio/samples/t.wav"))
    assert np.max(np.abs(x[-200:])) > 0.05  # reversed: loud end, the fade-out is now at the start
    # second process starts from the original again, not from r2
    samples.sample_process(proj, "t", [{"op": "trim", "start": 0.2, "end": 0.7}])
    y, _ = sf.read(proj.abs("audio/samples/t.wav"))
    assert abs(len(y) / SR - 0.5) < 0.002
    e = proj.get("t")
    assert len(e.parts) == 1 and e.license == "CC0-1.0"  # original + license carried forward


def test_process_to_new_sfx_with_layers(proj: Project, tmp_path):
    samples.sample_import(proj, path=str(tone(tmp_path / "base.wav")), license="CC0", source_url=URL)
    samples.sample_import(proj, path=str(tone(tmp_path / "top.wav", 1320)), license="Public Domain",
                          source_url=URL)
    chain = [
        {"op": "trim_silence"},
        {"op": "pitch", "semitones": 12},
        {"op": "layer", "sample": "top", "offset": 0.05, "gain_db": -6,
         "chain": [{"op": "highpass", "cutoff": 800}]},
        {"op": "layer", "synth": {"duration": 0.2, "layers": [{"source": "noise"}]}, "gain_db": -12},
        {"op": "eq", "bands": [{"type": "highshelf", "freq": 4000, "gain_db": 3}]},
        {"op": "reverb", "room": 0.3, "mix": 0.2},
    ]
    res = samples.sample_process(proj, "base", chain, output_id="zap")
    e = proj.get("zap")
    assert e.type == "sfx" and e.license == "CC0-1.0" and "from_sample" in e.tags
    assert res["metrics"]["lufs"] == pytest.approx(-16, abs=0.5)
    assert proj.abs("exports/sfx/zap.ogg").is_file()
    # revise through sfx_revise with a new chain, and make variations
    r2 = sfx_ops.sfx_revise(proj, "zap", [{"op": "trim_silence"}, {"op": "stretch", "rate": 2}], "shorter")
    assert r2["revision"] == 2
    v = sfx_ops.sfx_variations(proj, "zap", count=2)
    assert [x["asset_id"] for x in v["variations"]] == ["zap_v01", "zap_v02"]


@pytest.mark.parametrize("chain,msg", [
    ([{"op": "warp"}], "unknown op"),
    ([{"op": "trim", "start": 5, "end": 6}], "outside"),
    ([{"op": "pitch", "semitones": 99}], "semitones"),
    ([{"op": "stretch", "rate": 0}], "rate"),
    ([{"op": "layer"}], "needs 'sample'"),
    ([{"op": "layer", "sample": "ghost"}], "No asset"),
    ("not json", "valid JSON"),
])
def test_process_errors(proj, tmp_path, chain, msg):
    samples.sample_import(proj, path=str(tone(tmp_path / "t.wav")), license="CC0", source_url=URL)
    with pytest.raises(KilnError, match=msg):
        samples.sample_process(proj, "t", chain)


def test_process_only_samples(proj):
    sfx_ops.sfx_create(proj, asset_id="beep", preset="ui_select", seed=1)
    with pytest.raises(KilnError, match="imported samples"):
        samples.sample_process(proj, "beep", [])
