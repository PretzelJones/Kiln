"""Composition spec -> notes -> MIDI (mido), plus a piano-roll preview.

Spec:
{
  "key": "D minor", "tempo": 64, "time_signature": [4, 4], "mood": "dark", "seed": 1,
  "humanize": 0.3,                                   # 0..1 velocity/timing looseness
  "sections": [{"name": "a", "bars": 4, "chords": ["i", "VI", "iv:2", "v:2"], "intensity": 0.6}],
  "loop": {"start_bar": 0, "end_bar": 8},           # default: the whole piece
  "instruments": [{
      "name": "pad", "program": "Pad 2 (warm)", "role": "pad",
      # roles: pad | drone | bass | arp | melody | sparse | drums | notes
      "octave": 4, "velocity": 50, "volume": 100, "pan": 0, "reverb": 60, "chorus": 0,
      "sections": ["a", "b"],                       # default: all
      "pattern": "...", "rate": 0.5, "density": 0.3, # role options (see ROLE_DOCS)
      "notes": {"a": [[0, "D5", 2, 70], [2, "F5", 1]]}   # explicit [beat, note, beats, vel]
  }]
}
Chord tokens: roman numerals relative to the key or chord names; 'X:beats' sets length
(default one bar); '-' is a bar without chord.
"""

from __future__ import annotations

import copy
import io
import random
from dataclasses import dataclass
from typing import Any

import mido

from ..util import KilnError, validate_name
from .theory import GM_DRUMS, GM_PROGRAMS, Chord, Key, note_name, parse_chord, parse_note, program_number

TPB = 480
ROLES = ("pad", "drone", "bass", "arp", "melody", "sparse", "drums", "notes")
ROLE_DOCS = {
    "pad": "held chord voicings, voice-led. options: octave (4)",
    "drone": "tonic (+fifth) held through each section. options: octave (2), fifth (true)",
    "bass": "chord roots. pattern: sustain | pulse | eighths | root_fifth (sustain)",
    "arp": "arpeggiated chord tones. rate in beats (0.5), pattern up|down|updown|random, "
           "octaves (1)",
    "melody": "generated line from the scale, chord tones on strong beats. density 0..1 (0.5)",
    "sparse": "occasional soft notes (drips, twinkles). density = notes per beat (0.15), "
              "chord_tones (true)",
    "drums": "pattern: basic | half_time | sparse | heartbeat | none, or hits per bar "
             "[[beat, 'kick', vel], ...]",
    "notes": "only the explicit `notes` given per section",
}
MOODS = {
    "dark": {"key": "D minor", "tempo": 64, "vel": 0.75, "instruments": [
        {"name": "pad", "program": "Pad 2 (warm)", "role": "pad", "octave": 3, "velocity": 55},
        {"name": "drone", "program": "Contrabass", "role": "drone", "octave": 2, "velocity": 45},
        {"name": "bells", "program": "Celesta", "role": "sparse", "octave": 5, "density": 0.12}]},
    "calm": {"key": "F major", "tempo": 76, "vel": 0.8, "instruments": [
        {"name": "pad", "program": "Pad 1 (new age)", "role": "pad"},
        {"name": "harp", "program": "Orchestral Harp", "role": "arp", "rate": 0.5},
        {"name": "bass", "program": "Acoustic Bass", "role": "bass"}]},
    "tense": {"key": "E phrygian", "tempo": 96, "vel": 0.9, "instruments": [
        {"name": "strings", "program": "Tremolo Strings", "role": "pad", "octave": 3},
        {"name": "bass", "program": "Synth Bass 2", "role": "bass", "pattern": "eighths"},
        {"name": "drums", "program": 0, "role": "drums", "pattern": "heartbeat"}]},
    "heroic": {"key": "C major", "tempo": 112, "vel": 1.0, "instruments": [
        {"name": "brass", "program": "Brass Section", "role": "pad"},
        {"name": "lead", "program": "French Horn", "role": "melody", "octave": 4},
        {"name": "bass", "program": "Contrabass", "role": "bass", "pattern": "root_fifth"},
        {"name": "drums", "program": 0, "role": "drums", "pattern": "basic"}]},
    "happy": {"key": "G major", "tempo": 120, "vel": 0.95, "instruments": [
        {"name": "lead", "program": "Lead 1 (square)", "role": "melody", "octave": 5},
        {"name": "arp", "program": "Marimba", "role": "arp", "rate": 0.25},
        {"name": "bass", "program": "Synth Bass 1", "role": "bass", "pattern": "pulse"},
        {"name": "drums", "program": 0, "role": "drums", "pattern": "basic"}]},
}


@dataclass
class Note:
    start: int  # ticks
    dur: int
    pitch: int
    vel: int


# ---- validation ---------------------------------------------------------------------------

def _int(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise KilnError(f"{what} must be a number in [{lo}, {hi}], got {v!r}.")
    return v


def normalize(spec: Any) -> dict:
    if not isinstance(spec, dict):
        raise KilnError("spec must be a JSON object.")
    s = copy.deepcopy(spec)
    mood = str(s.get("mood", "")).lower()
    md = next((v for k, v in MOODS.items() if k in mood), None)
    s.setdefault("key", md["key"] if md else "C major")
    Key(s["key"])
    s["tempo"] = _int(s.get("tempo", md["tempo"] if md else 100), 20, 300, "tempo")
    ts = s.setdefault("time_signature", [4, 4])
    if (not isinstance(ts, list) or len(ts) != 2 or ts[1] not in (2, 4, 8)
            or not 1 <= ts[0] <= 16):
        raise KilnError("time_signature must be [beats, 2|4|8], e.g. [4, 4] or [6, 8].")
    s["seed"] = int(s.get("seed", 1))
    s["humanize"] = _int(s.get("humanize", 0.3), 0, 1, "humanize")
    s["velocity_scale"] = _int(s.get("velocity_scale", (md["vel"] if md else 1.0)
                                     * (0.75 if "quiet" in mood or "soft" in mood else 1.0)),
                               0.1, 1.5, "velocity_scale")
    secs = s.get("sections")
    if not isinstance(secs, list) or not secs:
        raise KilnError("spec.sections must be a non-empty list.")
    names = set()
    for i, sec in enumerate(secs):
        if not isinstance(sec, dict):
            raise KilnError(f"sections[{i}] must be an object.")
        sec.setdefault("name", f"s{i}")
        if sec["name"] in names:
            raise KilnError(f"Duplicate section name {sec['name']!r}.")
        names.add(sec["name"])
        sec["bars"] = int(_int(sec.get("bars", 4), 1, 128, f"sections[{i}].bars"))
        if not isinstance(sec.get("chords", ["i"]), list) or not sec.get("chords", ["i"]):
            raise KilnError(f"sections[{i}].chords must be a non-empty list.")
        sec.setdefault("chords", ["I" if Key(s["key"]).mode in ("major", "lydian", "mixolydian")
                                  else "i"])
        sec["intensity"] = _int(sec.get("intensity", 0.7), 0, 1, f"sections[{i}].intensity")
    total_bars = sum(sec["bars"] for sec in secs)
    beats_per_bar = ts[0] * 4 / ts[1]
    if total_bars * beats_per_bar * 60 / s["tempo"] > 600:
        raise KilnError("Piece is longer than 10 minutes.")
    loop = s.setdefault("loop", {})
    loop["start_bar"] = int(_int(loop.get("start_bar", 0), 0, total_bars - 1, "loop.start_bar"))
    loop["end_bar"] = int(_int(loop.get("end_bar", total_bars), loop["start_bar"] + 1, total_bars,
                               "loop.end_bar"))
    inst = s.get("instruments")
    if inst is None:
        if not md:
            raise KilnError(f"spec.instruments is required (or a mood with defaults: "
                            f"{sorted(MOODS)}).")
        inst = s["instruments"] = copy.deepcopy(md["instruments"])
    if not isinstance(inst, list) or not inst or len(inst) > 15:
        raise KilnError("spec.instruments must be a list of 1..15 instruments.")
    seen = set()
    for i, ins in enumerate(inst):
        w = f"instruments[{i}]"
        if not isinstance(ins, dict):
            raise KilnError(f"{w} must be an object.")
        ins.setdefault("name", f"inst{i}")
        validate_name(ins["name"], f"{w}.name")
        if ins["name"] in seen:
            raise KilnError(f"Duplicate instrument name {ins['name']!r}.")
        seen.add(ins["name"])
        role = ins.setdefault("role", "notes" if "notes" in ins else "pad")
        if role not in ROLES:
            raise KilnError(f"{w}.role must be one of {list(ROLES)}.")
        ins["program"] = 0 if role == "drums" else program_number(ins.get("program", 0))
        for k, lo, hi, d in (("velocity", 1, 127, 64), ("volume", 0, 127, 100),
                             ("reverb", 0, 127, 50), ("chorus", 0, 127, 0)):
            ins[k] = int(_int(ins.get(k, d), lo, hi, f"{w}.{k}"))
        ins["pan"] = _int(ins.get("pan", 0), -1, 1, f"{w}.pan")
        ins["octave"] = int(_int(ins.get("octave", {"bass": 2, "drone": 2, "melody": 5,
                                                     "sparse": 5}.get(role, 4)), 0, 8,
                                 f"{w}.octave"))
        for sec_name in ins.get("sections", []):
            if sec_name not in names:
                raise KilnError(f"{w}.sections refers to unknown section {sec_name!r}.")
        if "notes" in ins:
            if not isinstance(ins["notes"], dict):
                raise KilnError(f"{w}.notes must map section name -> list of "
                                "[beat, note, beats, velocity].")
            for sec_name in ins["notes"]:
                if sec_name not in names:
                    raise KilnError(f"{w}.notes refers to unknown section {sec_name!r}.")
    if sum(1 for ins in inst if ins["role"] != "drums") > 15:
        raise KilnError("At most 15 melodic instruments (channel 10 is reserved for drums).")
    return s


# ---- note generation ---------------------------------------------------------------------------

def _chord_spans(sec: dict, key: Key, bar_ticks: int, beat_ticks: int) -> list[tuple[int, int, Chord | None]]:
    """(start, length, chord) within the section, cycling the chord list to fill all bars."""
    total = sec["bars"] * bar_ticks
    tokens = sec["chords"]
    spans, t, i = [], 0, 0
    while t < total:
        tok = str(tokens[i % len(tokens)])
        name, _, beats = tok.partition(":")
        length = int(float(beats) * beat_ticks) if beats else bar_ticks
        if length <= 0:
            raise KilnError(f"Chord {tok!r}: length must be positive.")
        length = min(length, total - t)
        spans.append((t, length, parse_chord(name, key)))
        t += length
        i += 1
    return spans


def _voicing(chord: Chord, center: int, prev: list[int] | None) -> list[int]:
    pcs = chord.pcs[:4]
    best, best_cost = None, None
    for inv in range(len(pcs)):
        order = pcs[inv:] + pcs[:inv]
        for base in range(center - 12, center + 1):
            if base % 12 != order[0]:
                continue
            v = [base]
            for pc in order[1:]:
                n = v[-1] + 1
                while n % 12 != pc:
                    n += 1
                v.append(n)
            cost = (sum(abs(a - b) for a, b in zip(sorted(v), sorted(prev)))
                    if prev and len(prev) == len(v) else abs(sum(v) / len(v) - center))
            if best_cost is None or cost < best_cost:
                best, best_cost = v, cost
    return best or [center]


def _vel(base: int, s: dict, sec: dict, rng: random.Random, accent: float = 1.0) -> int:
    v = base * s["velocity_scale"] * (0.6 + 0.6 * sec["intensity"]) * accent
    v += rng.uniform(-1, 1) * 12 * s["humanize"]
    return int(max(1, min(127, round(v))))


DRUM_PATTERNS = {  # beat positions within a 4/4 bar
    "basic": [(0, "kick", 100), (1, "snare", 90), (2, "kick", 95), (3, "snare", 90)]
             + [(b / 2, "hat", 60) for b in range(8)],
    "half_time": [(0, "kick", 100), (2, "snare", 90)] + [(b / 2, "hat", 55) for b in range(8)],
    "sparse": [(0, "kick", 80), (2.5, "rim", 50)],
    "heartbeat": [(0, "kick", 85), (0.4, "kick", 65)],
    "none": [],
}


def generate(s: dict) -> tuple[dict[str, list[Note]], dict[str, Any]]:
    """Normalized spec -> {instrument name: notes}, timing info."""
    key = Key(s["key"])
    ts = s["time_signature"]
    beat_ticks = int(TPB * 4 / ts[1])
    bar_ticks = beat_ticks * ts[0]
    rng = random.Random(s["seed"])
    out: dict[str, list[Note]] = {ins["name"]: [] for ins in s["instruments"]}
    sec_starts = []
    t0 = 0
    for sec in s["sections"]:
        sec_starts.append((sec["name"], t0))
        spans = _chord_spans(sec, key, bar_ticks, beat_ticks)
        sec_len = sec["bars"] * bar_ticks
        for ins in s["instruments"]:
            if ins.get("sections") and sec["name"] not in ins["sections"]:
                continue
            notes = out[ins["name"]]
            role = ins["role"]
            base_v = ins["velocity"]
            center = 12 * (ins["octave"] + 1)
            explicit = (ins.get("notes") or {}).get(sec["name"])
            if explicit is not None:
                for j, n in enumerate(explicit):
                    if not isinstance(n, list) or not 2 <= len(n) <= 4:
                        raise KilnError(f"{ins['name']}.notes[{sec['name']}][{j}] must be "
                                        "[beat, note, beats?, velocity?].")
                    st = int(float(n[0]) * beat_ticks)
                    du = int(float(n[2] if len(n) > 2 else 1) * beat_ticks)
                    if not 0 <= st < sec_len or du <= 0:
                        raise KilnError(f"{ins['name']}.notes[{sec['name']}][{j}] is outside "
                                        "the section.")
                    pitch = (GM_DRUMS.get(str(n[1]), None) if role == "drums" else None)
                    pitch = pitch if pitch is not None else parse_note(n[1])
                    vel = int(n[3]) if len(n) > 3 else _vel(base_v, s, sec, rng)
                    notes.append(Note(t0 + st, min(du, sec_len - st + bar_ticks), pitch, vel))
                continue
            if role == "notes":
                continue
            if role == "drone":
                root = key.tonic + center - center % 12
                root = root if root >= center - 6 else root + 12
                pitches = [root] + ([root + 7] if ins.get("fifth", True) else [])
                for pch in pitches:
                    notes.append(Note(t0, sec_len, pch, _vel(base_v, s, sec, rng)))
                continue
            if role == "drums":
                pat = ins.get("pattern", "basic")
                hits = pat if isinstance(pat, list) else DRUM_PATTERNS.get(pat)
                if hits is None:
                    raise KilnError(f"Unknown drum pattern {pat!r}; use {sorted(DRUM_PATTERNS)} "
                                    "or a list of [beat, drum, velocity].")
                for bar in range(sec["bars"]):
                    for h in hits:
                        beat, drum, vel = (list(h) + [80])[:3]
                        pitch = GM_DRUMS.get(str(drum)) if not isinstance(drum, int) else drum
                        if pitch is None:
                            raise KilnError(f"Unknown drum {drum!r}; use {sorted(GM_DRUMS)}.")
                        st = bar * bar_ticks + int(float(beat) * beat_ticks)
                        if st < sec_len:
                            notes.append(Note(t0 + st, beat_ticks // 4, pitch,
                                              _vel(vel, s, sec, rng)))
                continue
            prev_voicing = None
            for (st, ln, ch) in spans:
                if ch is None:
                    continue
                if role == "pad":
                    v = _voicing(ch, center, prev_voicing)
                    prev_voicing = v
                    for pch in v:
                        notes.append(Note(t0 + st, ln, pch, _vel(base_v, s, sec, rng)))
                elif role == "bass":
                    root = ch.root + center - center % 12
                    root = root if root >= center - 5 else root + 12
                    pat = ins.get("pattern", "sustain")
                    if pat == "sustain":
                        hits = [(0, ln, root)]
                    elif pat in ("pulse", "eighths"):
                        step = beat_ticks if pat == "pulse" else beat_ticks // 2
                        hits = [(k, int(step * 0.9), root) for k in range(0, ln, step)]
                    elif pat == "root_fifth":
                        half = ln // 2
                        hits = [(0, half, root), (half, ln - half, root + 7)]
                    else:
                        raise KilnError(f"Unknown bass pattern {pat!r}.")
                    for k, du, pch in hits:
                        notes.append(Note(t0 + st + k, du, pch,
                                          _vel(base_v, s, sec, rng, 1.1 if k == 0 else 0.9)))
                elif role == "arp":
                    step = int(float(ins.get("rate", 0.5)) * beat_ticks)
                    if step <= 0:
                        raise KilnError("arp rate must be > 0 beats.")
                    tones = sorted(_voicing(ch, center, None))
                    tones = tones + [t + 12 for t in tones] * (int(ins.get("octaves", 1)) > 1)
                    pat = ins.get("pattern", "up")
                    seq = {"up": tones, "down": tones[::-1],
                           "updown": tones + tones[-2:0:-1]}.get(pat)
                    if pat == "random":
                        seq = tones
                    if seq is None:
                        raise KilnError(f"Unknown arp pattern {pat!r}.")
                    for j, k in enumerate(range(0, ln, step)):
                        pch = rng.choice(seq) if pat == "random" else seq[j % len(seq)]
                        notes.append(Note(t0 + st + k, int(step * 0.95), pch,
                                          _vel(base_v, s, sec, rng, 1.1 if k == 0 else 0.95)))
                elif role == "sparse":
                    dens = float(ins.get("density", 0.15))
                    pool_lo, pool_hi = center - 5, center + 12
                    pool = ([n for n in range(pool_lo, pool_hi) if n % 12 in ch.pcs]
                            if ins.get("chord_tones", True) else key.scale_notes(pool_lo, pool_hi))
                    for k in range(0, ln, beat_ticks // 2):
                        if rng.random() < dens / 2:
                            du = rng.choice([1, 2, 3]) * beat_ticks
                            notes.append(Note(t0 + st + k, du, rng.choice(pool),
                                              _vel(base_v * 0.8, s, sec, rng)))
            if role == "melody":
                notes.extend(_melody(ins, sec, spans, key, s, rng, t0, beat_ticks, bar_ticks))
        t0 += sec_len
    info = {"ticks_per_beat": TPB, "beat_ticks": beat_ticks, "bar_ticks": bar_ticks,
            "total_ticks": t0, "sections": sec_starts,
            "loop_start": s["loop"]["start_bar"] * bar_ticks,
            "loop_end": s["loop"]["end_bar"] * bar_ticks, "key": key}
    _humanize_timing(out, s, rng, info)
    return out, info


def _melody(ins, sec, spans, key, s, rng, t0, beat_ticks, bar_ticks) -> list[Note]:
    dens = float(ins.get("density", 0.5))
    center = 12 * (ins["octave"] + 1)
    scale = key.scale_notes(center - 7, center + 12)
    rhythms = [[2, 2], [1, 1, 2], [1.5, 0.5, 2], [1, 1, 1, 1], [3, 1], [4], [0.5, 0.5, 1, 2]]
    rhythms = sorted(rhythms, key=len)
    pick = rhythms[: max(1, int(round(1 + dens * (len(rhythms) - 1))))]
    beats = bar_ticks // beat_ticks
    motif = [rng.choice(pick) for _ in range(2)]
    notes, cur = [], rng.choice(scale)

    def chord_at(t):
        for st, ln, ch in spans:
            if st <= t < st + ln:
                return ch
        return None

    for bar in range(sec["bars"]):
        pattern = motif[bar % 2] if bar % 4 < 2 else rng.choice(pick)
        scale_beats = beats / 4
        t = 0.0
        for d in pattern:
            d *= scale_beats
            if t >= beats:
                break
            tick = bar * bar_ticks + int(t * beat_ticks)
            ch = chord_at(tick)
            strong = abs(t - round(t)) < 1e-6 and int(round(t)) % 2 == 0
            if strong and ch:
                cands = [n for n in scale if n % 12 in ch.pcs] or scale
            else:
                cands = [n for n in scale if abs(n - cur) <= 4] or scale
            cur = min(cands, key=lambda n: abs(n - cur) + rng.random() * 3)
            if rng.random() > 0.12 + 0.5 * (1 - dens) or strong:
                notes.append(Note(t0 + tick, int(d * beat_ticks * 0.95), cur,
                                  _vel(ins["velocity"], s, sec, rng, 1.05 if strong else 0.9)))
            t += d
    return notes


def _humanize_timing(out: dict[str, list[Note]], s: dict, rng: random.Random, info: dict) -> None:
    """Nudge onsets by up to ~humanize*12 ms, never across the loop boundaries."""
    max_ticks = int(s["humanize"] * 0.012 * s["tempo"] / 60 * TPB)
    if not max_ticks:
        return
    bounds = (info["loop_start"], info["loop_end"])
    for notes in out.values():
        for n in notes:
            if n.start in bounds or n.dur < 4 * max_ticks:
                continue
            d = rng.randint(-max_ticks, max_ticks)
            lo, hi = (bounds[0], bounds[1] - 1) if bounds[0] <= n.start < bounds[1] else (0, 10**9)
            n.start = max(lo, min(hi, n.start + d))


# ---- MIDI ------------------------------------------------------------------------------------------

def to_midi(s: dict, notes: dict[str, list[Note]], info: dict) -> bytes:
    mid = mido.MidiFile(type=1, ticks_per_beat=TPB)
    cond = mido.MidiTrack()
    mid.tracks.append(cond)
    cond.append(mido.MetaMessage("track_name", name="conductor", time=0))
    cond.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(s["tempo"]), time=0))
    ts = s["time_signature"]
    cond.append(mido.MetaMessage("time_signature", numerator=ts[0], denominator=ts[1], time=0))
    cond.append(mido.MetaMessage("key_signature", key=info["key"].midi_key_signature(), time=0))
    marks = [(t, f"section:{n}") for n, t in info["sections"]]
    marks += [(info["loop_start"], "loopStart"), (info["loop_end"], "loopEnd")]
    last = 0
    for t, text in sorted(marks):
        cond.append(mido.MetaMessage("marker", text=text, time=t - last))
        last = t
    cond.append(mido.MetaMessage("end_of_track", time=max(0, info["total_ticks"] - last)))

    melodic_channels = [c for c in range(16) if c != 9]
    ci = 0
    for ins in s["instruments"]:
        tr = mido.MidiTrack()
        mid.tracks.append(tr)
        if ins["role"] == "drums":
            ch = 9
        else:
            ch = melodic_channels[ci]
            ci += 1
        tr.append(mido.MetaMessage("track_name", name=ins["name"], time=0))
        tr.append(mido.Message("program_change", channel=ch, program=ins["program"], time=0))
        tr.append(mido.Message("control_change", channel=ch, control=7, value=ins["volume"]))
        tr.append(mido.Message("control_change", channel=ch, control=10,
                               value=int(round(64 + ins["pan"] * 63))))
        tr.append(mido.Message("control_change", channel=ch, control=91, value=ins["reverb"]))
        tr.append(mido.Message("control_change", channel=ch, control=93, value=ins["chorus"]))
        events = []
        for n in notes[ins["name"]]:
            events.append((n.start, 1, n.pitch, n.vel))
            events.append((n.start + max(1, n.dur), 0, n.pitch, 0))
        events.sort(key=lambda e: (e[0], e[1]))  # note-offs before note-ons at the same tick
        last = 0
        for t, on, pitch, vel in events:
            msg = "note_on" if on else "note_off"
            tr.append(mido.Message(msg, channel=ch, note=pitch, velocity=vel, time=t - last))
            last = t
        tr.append(mido.MetaMessage("end_of_track", time=max(0, info["total_ticks"] - last)))
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def piano_roll(s: dict, notes: dict[str, list[Note]], info: dict, title: str) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    colors = ["#29adff", "#ff77a8", "#ffa300", "#00e436", "#83769c", "#ffec27", "#ff004d",
              "#c2c3c7", "#7e2553", "#008751", "#ab5236", "#1d2b53", "#fff1e8", "#5f574f",
              "#ffccaa"]
    fig, ax = plt.subplots(figsize=(11, 5), dpi=100)
    fig.patch.set_facecolor("#1c1c24")
    ax.set_facecolor("#14141a")
    bar = info["bar_ticks"]
    total = info["total_ticks"]
    ax.axvspan(info["loop_start"] / bar, info["loop_end"] / bar, color="#ffffff", alpha=0.04)
    lo, hi = 127, 0
    handles = []
    for i, ins in enumerate(s["instruments"]):
        c = colors[i % len(colors)]
        for n in notes[ins["name"]]:
            ax.add_patch(Rectangle((n.start / bar, n.pitch - 0.4), n.dur / bar, 0.8, color=c,
                                   alpha=0.35 + 0.65 * n.vel / 127, lw=0))
            lo, hi = min(lo, n.pitch), max(hi, n.pitch)
        prog = "drums" if ins["role"] == "drums" else GM_PROGRAMS[ins["program"]]
        handles.append(plt.Line2D([], [], color=c, lw=6, label=f"{ins['name']} ({ins['role']}, {prog})"))
    for b in range(total // bar + 1):
        ax.axvline(b, color="#2e2e38", lw=0.6)
    for name, t in info["sections"]:
        ax.axvline(t / bar, color="#9a9aa6", lw=1)
        ax.text(t / bar + 0.05, (hi if hi >= lo else 72) + 2.5, name, color="#ededf0", fontsize=8)
    for t, lab in ((info["loop_start"], "loop start"), (info["loop_end"], "loop end")):
        ax.axvline(t / bar, color="#ffec27", lw=1, ls="--")
    if hi < lo:
        lo, hi = 48, 72
    ax.set_xlim(0, total / bar)
    ax.set_ylim(lo - 3, hi + 5)
    ticks = [n for n in range(lo - 3, hi + 5) if n % 12 == 0]
    ax.set_yticks(ticks)
    ax.set_yticklabels([note_name(t) for t in ticks])
    ax.tick_params(colors="#c8c8d0", labelsize=8)
    ax.set_xlabel("bar", color="#c8c8d0", fontsize=8)
    for sp in ax.spines.values():
        sp.set_color("#44444f")
    secs = info["total_ticks"] / info["beat_ticks"] * 60 / s["tempo"] * (4 / s["time_signature"][1])
    ax.set_title(f"{title}   {info['key'].name}   {s['tempo']} bpm   "
                 f"{s['time_signature'][0]}/{s['time_signature'][1]}   "
                 f"{total // bar} bars   {secs:.1f}s", color="#ededf0", fontsize=9, loc="left")
    ax.legend(handles=handles, loc="upper right", fontsize=7, facecolor="#1c1c24",
              labelcolor="#ededf0", edgecolor="#44444f", ncol=2)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    return buf.getvalue()
