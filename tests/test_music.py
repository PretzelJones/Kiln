import json
from pathlib import Path

import mido
import numpy as np
import pytest
import soundfile as sf

from kiln.music import compose, ops, render
from kiln.music.theory import Key, parse_chord, parse_note, program_number
from kiln.project import Project
from kiln.util import KilnError

needs_fs = pytest.mark.skipif(
    not (Path(render.DEFAULT_SOUNDFONT).is_file() and render.shutil.which("fluidsynth")),
    reason="fluidsynth + soundfont required")

SPEC = {"key": "D minor", "tempo": 120, "seed": 3, "humanize": 0.2,
        "sections": [{"name": "a", "bars": 2, "chords": ["i", "VI"]},
                     {"name": "b", "bars": 2, "chords": ["iv:2", "v:2", "i"]}],
        "instruments": [
            {"name": "pad", "program": "Pad 2 (warm)", "role": "pad", "octave": 4},
            {"name": "bass", "program": "Acoustic Bass", "role": "bass", "pattern": "root_fifth"},
            {"name": "arp", "program": "Celesta", "role": "arp", "rate": 0.5, "sections": ["b"]},
            {"name": "lead", "program": 73, "role": "notes",
             "notes": {"a": [[0, "D5", 2, 80], [2, "F5", 2]]}},
            {"name": "drums", "role": "drums", "pattern": "sparse"}]}


@pytest.fixture
def proj(tmp_path: Path) -> Project:
    p = Project(tmp_path / "proj")
    p.init("mus_test", 1, "pico8")
    return p


# ---- theory ----------------------------------------------------------------------------------

def test_notes_keys_chords():
    assert parse_note("C4") == 60 and parse_note("F#2") == 42 and parse_note("Bb5") == 82
    k = Key("D minor")
    assert k.scale == [2, 4, 5, 7, 9, 10, 0] and k.midi_key_signature() == "Dm"
    assert Key("A dorian").midi_key_signature() == "G"
    assert parse_chord("i", k).pcs == [2, 5, 9]          # D F A
    assert parse_chord("VI", k).pcs == [10, 2, 5]        # Bb D F
    assert parse_chord("v7", k).pcs == [9, 0, 4, 7]      # A C E G
    assert parse_chord("bVII", Key("C major")).pcs == [10, 2, 5]
    assert parse_chord("ii°", Key("C minor")).pcs == [2, 5, 8]
    assert parse_chord("Cmaj7", k).pcs == [0, 4, 7, 11]
    assert parse_chord("Dm7", k).pcs == [2, 5, 9, 0]
    assert parse_chord("-", k) is None
    with pytest.raises(KilnError):
        parse_chord("H7", k)
    assert program_number("cello") == 42 and program_number("Pad 2 (warm)") == 89
    with pytest.raises(KilnError, match="ambiguous"):
        program_number("piano")


# ---- compose -----------------------------------------------------------------------------------

def test_compose_writes_midi_and_roll(proj: Project):
    res = ops.music_compose(proj, "theme", SPEC, tags=["test"])
    e = proj.get("theme")
    assert e.type == "music" and e.master == "audio/music/theme.mid"
    assert proj.abs(e.preview).read_bytes()[:4] == b"\x89PNG"
    assert res["duration_s"] == pytest.approx(8.0) and res["warnings"] == []
    mid = mido.MidiFile(proj.abs(e.master))
    names = [t.name for t in mid.tracks]
    assert names == ["conductor", "pad", "bass", "arp", "lead", "drums"]
    markers = {m.text for m in mid.tracks[0] if m.type == "marker"}
    assert {"loopStart", "loopEnd", "section:a", "section:b"} <= markers
    drum_ch = {m.channel for m in mid.tracks[5] if m.type == "note_on"}
    assert drum_ch == {9}
    lead = [m.note for m in mid.tracks[4] if m.type == "note_on" and m.velocity]
    assert lead == [74, 77]
    arp_on = [m for m in mid.tracks[3] if m.type == "note_on"]
    assert arp_on  # only in section b


def test_compose_deterministic_and_revision(proj: Project):
    ops.music_compose(proj, "t", SPEC)
    a = proj.abs("audio/music/t.mid").read_bytes()
    with pytest.raises(KilnError, match="overwrite"):
        ops.music_compose(proj, "t", SPEC)
    ops.music_compose(proj, "t", SPEC, overwrite=True)
    assert proj.abs("audio/music/t.mid").read_bytes() == a
    assert proj.get("t").current_revision == 2


def test_pad_voice_leading_moves_little():
    s = compose.normalize({"key": "C major", "sections": [{"bars": 4,
                           "chords": ["I", "vi", "IV", "V"]}],
                           "instruments": [{"name": "pad", "role": "pad"}], "humanize": 0})
    notes, info = compose.generate(s)
    by_bar = {}
    for n in notes["pad"]:
        by_bar.setdefault(n.start // info["bar_ticks"], []).append(n.pitch)
    for b in range(1, 4):
        moved = sum(abs(x - y) for x, y in zip(sorted(by_bar[b]), sorted(by_bar[b - 1])))
        assert moved <= 6


def test_mood_defaults():
    s = compose.normalize({"mood": "dark quiet", "sections": [{"bars": 2}]})
    assert s["key"] == "D minor" and [i["role"] for i in s["instruments"]] == ["pad", "drone", "sparse"]
    assert s["velocity_scale"] < 0.75


@pytest.mark.parametrize("bad,msg", [
    ({"sections": []}, "sections"),
    ({"sections": [{"bars": 2}], "instruments": [{"name": "Bad Name"}]}, "lowercase"),
    ({"sections": [{"bars": 2}], "instruments": [{"name": "x", "role": "solo"}]}, "role"),
    ({"sections": [{"bars": 2}], "instruments": [{"name": "x", "program": "kazoo"}]}, "program"),
    ({"key": "H minor", "sections": [{"bars": 2}], "instruments": [{"name": "x"}]}, "key"),
    ({"sections": [{"bars": 2}], "loop": {"start_bar": 2}, "instruments": [{"name": "x"}]}, "start_bar"),
    ({"sections": [{"name": "a", "bars": 2}], "instruments": [
        {"name": "x", "role": "notes", "notes": {"zz": []}}]}, "unknown section"),
])
def test_compose_validation(bad, msg):
    with pytest.raises(KilnError, match=msg):
        compose.normalize(bad)


# ---- render ---------------------------------------------------------------------------------------

def test_render_midi_loop_region_and_note_offs():
    s = compose.normalize({**SPEC, "loop": {"start_bar": 1, "end_bar": 4}})
    notes, info = compose.generate(s)
    sc = render.read_score(compose.to_midi(s, notes, info))
    assert (sc.loop_start, sc.loop_end) == (info["loop_start"], info["loop_end"])
    for mode in ("loop", "intro"):
        mid = mido.MidiFile(file=__import__("io").BytesIO(render.build_render_midi(sc, mode=mode)))
        for tr in mid.tracks[1:]:
            on = sum(1 for m in tr if m.type == "note_on" and m.velocity)
            off = sum(1 for m in tr if m.type == "note_off" or (m.type == "note_on" and not m.velocity))
            assert on == off  # every note is closed
    loop_mid = mido.MidiFile(file=__import__("io").BytesIO(render.build_render_midi(sc)))
    lead = [m for m in loop_mid.tracks[4] if m.type == "note_on" and m.velocity]
    assert lead == []  # both lead notes are in bar 0, before the loop
    pad_in_loop = sum(1 for n in notes["pad"] if n.start >= info["loop_start"])
    assert sum(1 for m in loop_mid.tracks[1] if m.type == "note_on" and m.velocity) == pad_in_loop


def test_wrap_tail_folds_continuation():
    sr = 1000
    a = np.zeros((1500, 1))
    a[:1000, 0] = 1.0
    a[1000:1500, 0] = 0.5  # ring-out after the loop end
    loop, info = render.wrap_tail(a, 1000)
    assert len(loop) == 1000 and loop[0, 0] == 1.5 and loop[499, 0] == 1.5 and loop[500, 0] == 1.0
    assert info["tail_folds"] == 1


def test_master_loop_is_circular():
    sr = 8000
    x = np.random.default_rng(0).standard_normal((sr, 1)) * 0.3
    x[10] = 3.0  # peak right after the seam
    y, info = render.master_loop(x, sr, -20, -1)
    assert np.max(np.abs(y)) <= 10 ** (-1 / 20) + 1e-6


def test_seam_metric_catches_bad_cut():
    sr = 44100
    t = np.arange(sr) / sr
    good = 0.5 * np.sin(2 * np.pi * 441 * t)          # whole number of cycles: seamless
    bad = 0.5 * np.sin(2 * np.pi * 441 * t[: sr - 25])   # cut mid-cycle: jump at the wrap
    assert render.seam_metrics(good[:, None], sr)["seam_ok"]
    assert not render.seam_metrics(bad[:, None], sr)["seam_ok"]


@needs_fs
def test_render_and_stems(proj: Project):
    ops.music_compose(proj, "theme", SPEC)
    res = ops.music_render(proj, "theme")
    sr = 44100
    x, got = sf.read(proj.abs(res["wav"]), dtype="int16")
    assert got == sr and len(x) == int(round(8.0 * sr)) == res["loop_samples"]
    assert sf.info(proj.abs(res["ogg"])).format == "OGG"
    m = res["metrics"]
    assert m["seam_ok"] and m["clipping_samples"] == 0
    assert m["lufs"] == pytest.approx(-20, abs=0.5)
    assert res["_png"][:4] == b"\x89PNG"
    e = proj.get("theme")
    assert e.dimensions["rendered_revision"] == 1 and e.dimensions["loop_samples"] == len(x)

    st = ops.music_stems(proj, "theme")
    names = [s["name"] for s in st["stems"]]
    assert names == ["pad", "bass", "arp", "lead", "drums"]
    lens = {sf.info(proj.abs(s["wav"])).frames for s in st["stems"]}
    assert lens == {len(x)}
    assert st["sum_vs_mix_error_db"] < -30
    assert json.loads(proj.abs(st["stems_json"]).read_text())["gain_db"] == e.dimensions["render_gain_db"]


@needs_fs
def test_intro_render_and_stale_on_recompose(proj: Project):
    ops.music_compose(proj, "theme", {**SPEC, "loop": {"start_bar": 2, "end_bar": 4}})
    res = ops.music_render(proj, "theme")
    assert proj.abs(res["intro_wav"]).is_file()
    assert sf.info(proj.abs(res["wav"])).frames == int(round(4.0 * 44100))
    ops.music_compose(proj, "theme", SPEC, overwrite=True)
    assert not proj.abs(res["wav"]).exists()  # stale render removed
