"""Keys, modes, chords, note names and General MIDI tables."""

from __future__ import annotations

import re

from ..util import KilnError

NOTE_PC = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
PC_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

MODES = {
    "major": [0, 2, 4, 5, 7, 9, 11], "ionian": [0, 2, 4, 5, 7, 9, 11],
    "dorian": [0, 2, 3, 5, 7, 9, 10], "phrygian": [0, 1, 3, 5, 7, 8, 10],
    "lydian": [0, 2, 4, 6, 7, 9, 11], "mixolydian": [0, 2, 4, 5, 7, 9, 10],
    "minor": [0, 2, 3, 5, 7, 8, 10], "aeolian": [0, 2, 3, 5, 7, 8, 10],
    "locrian": [0, 1, 3, 5, 6, 8, 10], "harmonic_minor": [0, 2, 3, 5, 7, 8, 11],
}
# semitones from the mode's tonic down to its relative major (for MIDI key signatures)
MODE_TO_MAJOR = {"major": 0, "ionian": 0, "dorian": 2, "phrygian": 4, "lydian": 5,
                 "mixolydian": 7, "minor": 9, "aeolian": 9, "locrian": 11, "harmonic_minor": 9}

QUALITIES = {
    "maj": [0, 4, 7], "min": [0, 3, 7], "dim": [0, 3, 6], "aug": [0, 4, 8],
    "sus2": [0, 2, 7], "sus4": [0, 5, 7], "5": [0, 7],
}


def parse_pc(name: str) -> int:
    m = re.fullmatch(r"([A-Ga-g])([#b]?)", name.strip())
    if not m:
        raise KilnError(f"Bad note name {name!r}.")
    return (NOTE_PC[m.group(1).lower()] + {"#": 1, "b": -1, "": 0}[m.group(2)]) % 12


def parse_note(n: int | str) -> int:
    """'C4' (= 60), 'F#2', 'Bb5', or a MIDI number."""
    if isinstance(n, bool):
        raise KilnError(f"Bad note {n!r}.")
    if isinstance(n, int):
        v = n
    else:
        m = re.fullmatch(r"([A-Ga-g][#b]?)(-?\d)", str(n).strip())
        if not m:
            raise KilnError(f"Bad note {n!r}; use names like 'C4', 'F#3' or MIDI numbers.")
        v = parse_pc(m.group(1)) + 12 * (int(m.group(2)) + 1)
        if m.group(1)[0].lower() == "b" and m.group(1).endswith("#"):
            v += 12  # B#4 is C5
        if m.group(1)[0].lower() == "c" and m.group(1).endswith("b"):
            v -= 12  # Cb4 is B3
    if not 0 <= v <= 127:
        raise KilnError(f"Note {n!r} is outside MIDI range.")
    return v


def note_name(v: int) -> str:
    return f"{PC_NAMES[v % 12]}{v // 12 - 1}"


class Key:
    def __init__(self, text: str):
        m = re.fullmatch(r"\s*([A-Ga-g][#b]?)\s*(.*?)\s*", str(text))
        if not m:
            raise KilnError(f"Bad key {text!r}; use e.g. 'D minor', 'Eb major', 'A dorian'.")
        self.tonic = parse_pc(m.group(1))
        mode = (m.group(2) or "major").lower().replace(" ", "_").replace("-", "_")
        mode = {"m": "minor", "min": "minor", "maj": "major", "": "major"}.get(mode, mode)
        if mode not in MODES:
            raise KilnError(f"Unknown mode {mode!r}; use one of {sorted(MODES)}.")
        self.mode = mode
        self.scale = [(self.tonic + i) % 12 for i in MODES[mode]]
        self.name = f"{PC_NAMES[self.tonic]} {mode}"

    def midi_key_signature(self) -> str:
        """mido key_signature value: relative major/minor with the same accidentals."""
        major_pc = (self.tonic - MODE_TO_MAJOR[self.mode]) % 12
        names = {0: "C", 1: "Db", 2: "D", 3: "Eb", 4: "E", 5: "F", 6: "F#", 7: "G", 8: "Ab",
                 9: "A", 10: "Bb", 11: "B"}
        if self.mode in ("minor", "aeolian", "harmonic_minor"):
            minor_names = {0: "Cm", 1: "C#m", 2: "Dm", 3: "Ebm", 4: "Em", 5: "Fm", 6: "F#m",
                           7: "Gm", 8: "G#m", 9: "Am", 10: "Bbm", 11: "Bm"}
            return minor_names[self.tonic]
        return names[major_pc]

    def scale_notes(self, lo: int, hi: int) -> list[int]:
        return [n for n in range(lo, hi + 1) if n % 12 in self.scale]


ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii"]
ROMAN_RE = re.compile(r"^([b#]?)(vii|vi|v|iv|iii|ii|i)(°|o|dim|\+|aug)?(maj7|7|sus2|sus4|add9)?$",
                      re.IGNORECASE)
NAME_RE = re.compile(r"^([A-G][#b]?)(m(?!aj)|min|maj(?!7)|dim|°|aug|\+|sus2|sus4|5)?"
                     r"(maj7|m7|7|add9|9)?$")


class Chord:
    def __init__(self, root: int, intervals: list[int], symbol: str):
        self.root = root % 12
        self.intervals = intervals
        self.symbol = symbol

    @property
    def pcs(self) -> list[int]:
        return [(self.root + i) % 12 for i in self.intervals]


def parse_chord(sym: str, key: Key) -> Chord | None:
    """Roman numeral relative to the key (case = quality: 'i', 'VI', 'v7', 'ii°', 'bVII') or a
    chord name ('Am', 'F', 'Cmaj7', 'Dm7', 'G7', 'Esus4', 'Bdim', 'C5'). '-' or 'N' = no chord."""
    s = sym.strip()
    if s in ("-", "N", "n", "rest"):
        return None
    m = ROMAN_RE.match(s)
    if m:
        acc, numeral, qual, ext = m.groups()
        degree = ROMAN.index(numeral.lower())
        root = key.scale[degree] + {"b": -1, "#": 1, "": 0}[acc]
        if qual in ("°", "o", "dim"):
            iv = list(QUALITIES["dim"])
        elif qual in ("+", "aug"):
            iv = list(QUALITIES["aug"])
        elif ext in ("sus2", "sus4"):
            iv = list(QUALITIES[ext])
        else:
            iv = list(QUALITIES["maj" if numeral.isupper() else "min"])
        if ext == "7":
            iv.append(10)  # dominant 7 on major, minor 7 on minor, half-dim on dim
        elif ext == "maj7":
            iv.append(11)
        elif ext == "add9":
            iv.append(14)
        return Chord(root, iv, s)
    m = NAME_RE.match(s)
    if m:
        root_name, qual, ext = m.groups()
        q = {None: "maj", "m": "min", "min": "min", "maj": "maj", "dim": "dim", "°": "dim",
             "aug": "aug", "+": "aug", "sus2": "sus2", "sus4": "sus4", "5": "5"}[qual]
        iv = list(QUALITIES[q])
        if ext == "m7":
            iv = list(QUALITIES["min"]) + [10]
        elif ext == "7":
            iv.append(10)
        elif ext == "maj7":
            iv.append(11)
        elif ext in ("add9", "9"):
            iv.append(14)
        return Chord(parse_pc(root_name), iv, s)
    raise KilnError(f"Can't parse chord {sym!r}. Use roman numerals (i, VI, v7, bVII, ii°) or "
                    "names (Am, F, Cmaj7, Dm7, G7, Esus4).")


GM_PROGRAMS = [
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano", "Honky-tonk Piano",
    "Electric Piano 1", "Electric Piano 2", "Harpsichord", "Clavinet", "Celesta", "Glockenspiel",
    "Music Box", "Vibraphone", "Marimba", "Xylophone", "Tubular Bells", "Dulcimer",
    "Drawbar Organ", "Percussive Organ", "Rock Organ", "Church Organ", "Reed Organ", "Accordion",
    "Harmonica", "Tango Accordion", "Acoustic Guitar (nylon)", "Acoustic Guitar (steel)",
    "Electric Guitar (jazz)", "Electric Guitar (clean)", "Electric Guitar (muted)",
    "Overdriven Guitar", "Distortion Guitar", "Guitar Harmonics", "Acoustic Bass",
    "Electric Bass (finger)", "Electric Bass (pick)", "Fretless Bass", "Slap Bass 1",
    "Slap Bass 2", "Synth Bass 1", "Synth Bass 2", "Violin", "Viola", "Cello", "Contrabass",
    "Tremolo Strings", "Pizzicato Strings", "Orchestral Harp", "Timpani", "String Ensemble 1",
    "String Ensemble 2", "Synth Strings 1", "Synth Strings 2", "Choir Aahs", "Voice Oohs",
    "Synth Choir", "Orchestra Hit", "Trumpet", "Trombone", "Tuba", "Muted Trumpet",
    "French Horn", "Brass Section", "Synth Brass 1", "Synth Brass 2", "Soprano Sax", "Alto Sax",
    "Tenor Sax", "Baritone Sax", "Oboe", "English Horn", "Bassoon", "Clarinet", "Piccolo",
    "Flute", "Recorder", "Pan Flute", "Blown Bottle", "Shakuhachi", "Whistle", "Ocarina",
    "Lead 1 (square)", "Lead 2 (sawtooth)", "Lead 3 (calliope)", "Lead 4 (chiff)",
    "Lead 5 (charang)", "Lead 6 (voice)", "Lead 7 (fifths)", "Lead 8 (bass + lead)",
    "Pad 1 (new age)", "Pad 2 (warm)", "Pad 3 (polysynth)", "Pad 4 (choir)", "Pad 5 (bowed)",
    "Pad 6 (metallic)", "Pad 7 (halo)", "Pad 8 (sweep)", "FX 1 (rain)", "FX 2 (soundtrack)",
    "FX 3 (crystal)", "FX 4 (atmosphere)", "FX 5 (brightness)", "FX 6 (goblins)",
    "FX 7 (echoes)", "FX 8 (sci-fi)", "Sitar", "Banjo", "Shamisen", "Koto", "Kalimba",
    "Bagpipe", "Fiddle", "Shanai", "Tinkle Bell", "Agogo", "Steel Drums", "Woodblock",
    "Taiko Drum", "Melodic Tom", "Synth Drum", "Reverse Cymbal", "Guitar Fret Noise",
    "Breath Noise", "Seashore", "Bird Tweet", "Telephone Ring", "Helicopter", "Applause",
    "Gunshot",
]

GM_DRUMS = {
    "kick": 36, "kick2": 35, "side_stick": 37, "rim": 37, "snare": 38, "clap": 39,
    "snare2": 40, "low_floor_tom": 41, "hat": 42, "closed_hat": 42, "high_floor_tom": 43,
    "pedal_hat": 44, "low_tom": 45, "open_hat": 46, "low_mid_tom": 47, "hi_mid_tom": 48,
    "crash": 49, "high_tom": 50, "ride": 51, "china": 52, "ride_bell": 53, "tambourine": 54,
    "splash": 55, "cowbell": 56, "crash2": 57, "vibraslap": 58, "ride2": 59, "hi_bongo": 60,
    "low_bongo": 61, "mute_conga": 62, "open_conga": 63, "low_conga": 64, "high_timbale": 65,
    "low_timbale": 66, "shaker": 70, "maracas": 70, "claves": 75, "hi_wood_block": 76,
    "low_wood_block": 77, "mute_triangle": 80, "triangle": 81,
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def program_number(p: int | str) -> int:
    if isinstance(p, bool):
        raise KilnError(f"Bad program {p!r}.")
    if isinstance(p, int):
        if not 0 <= p <= 127:
            raise KilnError("program numbers are 0..127 (General MIDI, zero-based).")
        return p
    key = _norm(str(p))
    exact = [i for i, n in enumerate(GM_PROGRAMS) if _norm(n) == key]
    if exact:
        return exact[0]
    partial = [i for i, n in enumerate(GM_PROGRAMS) if key and key in _norm(n)]
    if len(partial) == 1:
        return partial[0]
    if partial:
        raise KilnError(f"Program {p!r} is ambiguous: {[GM_PROGRAMS[i] for i in partial[:8]]}.")
    raise KilnError(f"Unknown General MIDI program {p!r}. Examples: 'Pad 2 (warm)', 'Cello', "
                    "'Celesta', 'String Ensemble 1', or a number 0..127.")
