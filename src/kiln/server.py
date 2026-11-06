"""Kiln MCP server (stdio). Project root comes from KILN_ROOT (default ./kiln_project)."""

from __future__ import annotations

import logging
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from . import help as kiln_help_text
from . import media
from .audio import ops as sfx
from .audio import samples as smp
from .music import ops as mus
from .image import ops as img
from .image import convert
from .library.library import Library
from .library import use as libuse
from .model3d import ops as m3d
from .model3d import video as m3dvideo
from .model3d import blender as m3d_blender
from .export import exporter as kexport
from .export import serve as kserve
from .project import AssetEntry, Project
from .util import KilnError

log = logging.getLogger("kiln")  # logging goes to stderr; stdout is the MCP wire

KILN_INSTRUCTIONS = """Kiln is the game-asset pipeline: art, sound effects, music and 3D models, with revision \
history, a CC0 library, and exports for game engines and apps. Call project_status first.

MAKING ASSETS
- Check the library first (library_find). If a CC0 asset fits, library_use it (import). If not, generate an \
original: sprite_create, tileset_create, background_create, sfx_create, music_compose then music_render, \
model_create.
- Make only what was asked for. Never turn a picture into a sprite on your own; wallpapers and photos stay \
full-size images. When a sprite is wanted and a reference picture exists (the app's own art, a Gemini image, a file \
in library/inbox/), sprite_from_image converts it (background removed, palette-snapped, outlined); recommend it \
when it fits, then review the result like any sprite. kiln_help(topic) gives a short briefing on how to work with Kiln.
- Review before showing the user. Images: view the preview PNG and run palette_check; fix silhouette, \
readability at 1x, palette and top-left lighting. Sounds: you can't hear, so read sfx_analyze (clipping, clicks, \
length, muddy low end, loudness) and fix what the numbers show. 3D: view the preview sheet and model_check. \
Revise at most 3 times, then report.
- Save every animation you make as its own asset (animation_register), and every video you render \
with video_register, linked to the models, animations, sounds and images it shows, so the library \
page can show each of them in action.
- Only the user judges how sounds actually sound and gives final art-style approval. Decide everything else \
yourself. New assets stay needs_review until the user approves them.
- Keep token use low. Use your default model for all work, including 3D. Delegate to an Opus subagent \
(Agent tool, model opus) only when the user asks for it, or for a hard 3D or rigging job after two failed \
revisions, and tell the user first because it costs much more. Tool replies are brief on purpose; call \
model_check or render_times only when you need the detail.

PUTTING ASSETS IN THE USER'S PROJECT
- Pick the export profile from the project: ios_native (Xcode/Swift), android (Gradle app), godot (project.godot), \
unity (Assets/ + ProjectSettings/), generic (custom engines). export(profile, asset_ids or tag).
- Then asset_pull(profile, since=<pulled_at from the record file>). Targets are relative to the profile's \
project_root: ios_native = the app source folder holding Assets.xcassets; android/godot/unity = the project root. \
For each file: mkdir -p its folder, curl -fsSL -o <target> "<url>", and check shasum -a 256 equals sha256 (on a \
mismatch delete that file and stop).
- Record every file written (target, sha256, asset id, revision) plus pulled_at in the payload's record_file.
- Never delete or overwrite files Kiln did not create. Only files in the record are Kiln's; if a target exists \
and isn't in the record, skip it and tell the user.
- Pixel art: draw with filtering off (SwiftUI Image(...).interpolation(.none); SpriteKit .nearest; Compose \
FilterQuality.None; Godot nearest texture filter)."""

mcp = MCPServer("kiln", instructions=KILN_INSTRUCTIONS)


def _project() -> Project:
    return Project()  # re-reads KILN_ROOT each call


def _summary(e: AssetEntry) -> dict[str, Any]:
    return {
        "id": e.id,
        "type": e.type,
        "category": e.category,
        "revision": e.current_revision,
        "tags": e.tags,
        "needs_review": e.needs_review,
        "master": e.master,
    }


def _wrap(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KilnError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def kiln_help(topic: str = "overview") -> str:
    """Short briefing on what Kiln does and how to work with it. topic: overview | requests | tools |
    limits. Call it once when you first work with Kiln; each topic is about 150 words."""
    return kiln_help_text.get(topic)


@mcp.tool()
def project_init(name: str, pixel_scale: int = 1, default_palette: str | list[str] = "pico8") -> dict:
    """Create a new Kiln project at KILN_ROOT: folder tree, style.json and an empty assets.json.

    name: lowercase_snake_case project name.
    pixel_scale: integer 1..64.
    default_palette: built-in name (pico8, db16, gameboy), comma-separated hex, or list of #rrggbb.
    Refuses if a project already exists there.
    """
    p = _project()
    style = _wrap(p.init, name, pixel_scale, default_palette)
    return {"root": str(p.root), "created": True, "style": style}


@mcp.tool()
def asset_list(filter: str = "") -> dict:
    """List assets. filter: space-separated terms, all must match.

    key:value terms: type:sprite, category:enemy, tag:boss, license:cc0, needs_review:true.
    Bare words match id, description, category or tags. Empty filter lists everything.
    """
    p = _project()
    entries = _wrap(p.list_assets, filter)
    return {"count": len(entries), "assets": [_summary(e) for e in entries]}


@mcp.tool()
def asset_info(asset_id: str) -> dict:
    """Full manifest entry for one asset, including every revision."""
    p = _project()
    e = _wrap(p.get, asset_id)
    d = e.to_dict()
    d["files_present"] = {
        k: p.abs(getattr(e, k)).is_file() for k in ("master", "source_spec", "preview")
    }
    if e.type != "video":
        d["linked_videos"] = [v.id for v in p.videos_using(asset_id)]
    return d


@mcp.tool()
def asset_revert(asset_id: str, revision: int | str) -> dict:
    """Restore an asset's live master, spec, preview and metadata from an earlier revision.

    revision: integer (3) or 'r003'. History is never deleted.
    """
    p = _project()
    e = _wrap(p.revert, asset_id, revision)
    if e.type == "sfx":  # keep the derived OGG export in sync with the restored master
        _wrap(sfx.sfx_analyze, p, asset_id).pop("_png", None)
    elif e.type == "music" and p.abs(mus.paths(asset_id)["wav"]).exists():
        _wrap(mus.music_render, p, asset_id).pop("_png", None)  # renders follow the score
    return {"reverted": True, **_summary(e)}


@mcp.tool()
def asset_delete(asset_id: str, purge_history: bool = False) -> dict:
    """Delete an asset: manifest entry, live master/spec/preview/parts and derived previews and
    exports. Its history is moved to history/_deleted/<id>_<timestamp>/ so it can be recovered,
    unless purge_history=true. Only delete when the user asked for it."""
    return _wrap(_project().delete, asset_id, purge_history)


@mcp.tool()
def project_status() -> dict:
    """Project root, asset counts by type, items needing review, integrity problems, style summary."""
    return _wrap(_project().status)


@mcp.tool()
def review_apply(notes: str | dict) -> dict:
    """Apply human review verdicts, e.g. the JSON from the audition page's 'Copy notes':
    {"coin": {"revision": 2, "verdict": "approve"|"redo", "text": "..."}, ...}.
    approve -> needs_review=false; redo -> stays needs_review with the note recorded for the next
    revision; text without a verdict is recorded as a comment. Verdicts for a revision that is no
    longer current are skipped. Re-sending notes already applied changes nothing."""
    import json as _json

    if isinstance(notes, str):
        try:
            notes = _json.loads(notes)
        except ValueError as exc:
            raise ToolError(f"notes is not valid JSON: {exc}") from exc
    if not isinstance(notes, dict):
        raise ToolError("notes must be an object keyed by asset id.")
    p = _project()
    results = {}
    for aid, n in notes.items():
        if not isinstance(n, dict):
            results[aid] = {"status": "skipped", "reason": "entry must be an object"}
            continue
        text = (n.get("text") or "").strip()
        verdict = n.get("verdict") or ("comment" if text else None)
        if verdict not in ("approve", "redo", "comment"):
            results[aid] = {"status": "skipped", "reason": "no verdict or text"}
            continue
        try:
            e = p.set_review(aid, verdict, text, n.get("revision"))
            results[aid] = {"status": {"approve": "approved", "redo": "needs_work",
                                       "comment": "comment"}[verdict],
                            "revision": e.current_revision, "note": text,
                            "needs_review": e.needs_review}
        except KilnError as exc:
            results[aid] = {"status": "skipped", "reason": str(exc)}
    return {"results": results}


# ---- image module ----------------------------------------------------------------

def _with_image(res: dict) -> list:
    data = res.pop("_png", None)
    return [res, Image(data=data, format="png")] if data else [res]


@mcp.tool()
def sprite_create(
    asset_id: str,
    format: str,
    source: str | dict | list,
    width: int | None = None,
    height: int | None = None,
    frames: int = 1,
    seed: int | None = None,
    tags: list[str] | None = None,
    type: str = "sprite",
    category: str = "",
    description: str = "",
    overwrite: bool = False,
) -> dict:
    """Create a sprite (or ui element) from one of three formats. Writes master (horizontal
    frame strip PNG), source spec, preview sheet (+ GIF/strip if animated) and a manifest entry.

    format="grid": source = {"palette": {"k": "#000000", ...}, "layers": ["body", "arm"],
        "frames": [{"duration": 150, "layers": {"body": [rows...], "arm": [rows...]}},
                   {"layers": {"body": {"dy": 1}}}]}
        '.' and ' ' are transparent. Omitted layers/rows inherit from the previous frame;
        {"dx","dy"} offsets a layer. Shorthand: {"palette": {...}, "rows": [...]}.
    format="svg": source = SVG string, or list of SVG strings (one per frame); rendered with resvg
        at width x height. External hrefs are rejected.
    format="pillow": source = Python script run in a sandbox (no network/files/subprocess, 10 s).
        Globals: W, H, FRAMES, SEED, PALETTE, rng, Image, ImageDraw, ImageFilter, ImageChops, math,
        new_canvas(). Define render(i) -> RGBA Image, or set result = Image | [Image].
    width/height are required for svg/pillow and checked for grid. Collisions are rejected unless
    overwrite=true (history is kept). After creating, view the preview PNG and run palette_check.
    """
    return _wrap(img.sprite_create, _project(), asset_id=asset_id, format=format, source=source,
                 width=width, height=height, frames=frames, seed=seed, tags=tags, type=type,
                 category=category, description=description, overwrite=overwrite)


@mcp.tool()
def sprite_from_image(
    asset_id: str,
    image: str,
    width: int,
    height: int | None = None,
    background: str = "auto",
    tolerance: int = 24,
    align: str = "bottom",
    alpha_threshold: int = 128,
    outline: bool | None = None,
    tags: list[str] | None = None,
    type: str = "sprite",
    category: str = "",
    description: str = "",
    overwrite: bool = False,
) -> list:
    """Convert any picture into a clean pixel-art sprite in the project style: removes a plain
    background (or keeps the alpha channel), crops to the subject, downscales to width x height
    (height defaults to the picture's aspect), snaps every pixel to the style.json palette and
    draws the style's 1px outline. image: an image asset id, or a file inside the project folder
    (for example library/inbox/snowman.png). background: auto | off | #rrggbb (the backdrop color
    to flood out from the edges; tolerance is the per-channel color distance). align: bottom |
    center. The result is an ordinary grid sprite, so sprite_revise can fix single pixels. Then
    run the usual review loop: view the preview and palette_check."""
    return _with_image(_wrap(convert.sprite_from_image, _project(), asset_id=asset_id, image=image,
                             width=width, height=height, background=background, tolerance=tolerance,
                             align=align, alpha_threshold=alpha_threshold, outline=outline, tags=tags,
                             type=type, category=category, description=description,
                             overwrite=overwrite))


@mcp.tool()
def sprite_revise(asset_id: str, source: str | dict | list, note: str = "") -> dict:
    """Add a new revision of an image asset (sprite, ui, tileset or background) from a new source
    in the same format and size as its current spec. note: what changed and why.
    For tilesets source is the new `tiles`; for backgrounds the new `layers`."""
    return _wrap(img.sprite_revise, _project(), asset_id, source, note)


@mcp.tool()
def sprite_preview(asset_id: str) -> list:
    """Regenerate and return the preview: frames at 8x nearest-neighbour on light, dark and
    checkerboard, plus a 1x/2x row; animated sprites also get previews/<id>.anim.gif and
    previews/<id>.strip.png. Tilesets show 3x3 repeats; backgrounds a composite + layers +
    parallax GIF."""
    return _with_image(_wrap(img.sprite_preview, _project(), asset_id))


@mcp.tool()
def palette_check(asset_id: str) -> dict:
    """Check an image asset against style.json: off-palette colors (with nearest palette color),
    stray semi-transparent pixels, outline gaps on the silhouette edge, and border clipping."""
    return _wrap(img.palette_check, _project(), asset_id)


@mcp.tool()
def compare(asset_ids: list[str]) -> list:
    """Side-by-side contact sheet (shared integer scale, bottom-aligned, dark + light + 1x) to
    judge style consistency across assets. Saved under previews/compare/."""
    return _with_image(_wrap(img.compare, _project(), asset_ids))


@mcp.tool()
def tileset_create(
    asset_id: str,
    tile_size: int,
    tiles: str | dict | list,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "",
    description: str = "",
    overwrite: bool = False,
) -> dict:
    """Create a tileset. tiles = {"palette": {...}, "columns": 4, "tiles": [
        {"name": "grass", "rows": [...]}, {"name": "water", "svg": "<svg...>"},
        {"name": "dirt", "script": "<pillow script>"}]}  (or just the list of tiles).
    Master is the packed tileset PNG; preview shows every tile as a 3x3 repeat to expose seams."""
    return _wrap(img.tileset_create, _project(), asset_id=asset_id, tile_size=tile_size,
                 tiles=tiles, seed=seed, tags=tags, category=category,
                 description=description, overwrite=overwrite)


@mcp.tool()
def spritesheet_export(
    asset_ids: list[str] | None = None,
    tag: str | None = None,
    layout: str = "pack",
    padding: int = 1,
    name: str | None = None,
) -> dict:
    """Pack sprite/ui/tile frames into exports/<name>.png plus a JSON atlas (frames with x/y/w/h
    and duration, animations per asset, meta). Pass asset_ids OR tag.
    layout: row | column | grid | pack. padding: px between and around frames."""
    return _wrap(img.spritesheet_export, _project(), asset_ids=asset_ids, tag=tag,
                 layout=layout, padding=padding, name=name)


@mcp.tool()
def background_create(
    asset_id: str,
    layers: str | list,
    width: int | None = None,
    height: int | None = None,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "",
    description: str = "",
    overwrite: bool = False,
) -> dict:
    """Create a parallax background. layers (back to front) = [{"name": "sky", "format":
    "svg"|"grid"|"pillow", "source": ..., "parallax": 0.1}, ...]. Each layer is exported as its
    own PNG under art/backgrounds/<id>.parts/; the master is the flattened composite. Preview
    includes a parallax-scroll GIF."""
    return _wrap(img.background_create, _project(), asset_id=asset_id, layers=layers,
                 width=width, height=height, seed=seed, tags=tags, category=category,
                 description=description, overwrite=overwrite)


# ---- audio: sfx ---------------------------------------------------------------------

@mcp.tool()
def sfx_create(
    asset_id: str,
    recipe: str | dict | None = None,
    preset: str | None = None,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "",
    description: str = "",
    overwrite: bool = False,
) -> dict:
    """Synthesize a sound effect from a JSON recipe OR a preset name (exactly one).
    Writes a 16-bit WAV master (audio/sfx/<id>.wav), an OGG export (exports/sfx/<id>.ogg), the
    recipe as source spec, and an analysis PNG preview. Mastered to style.json loudness target
    (capped by the true-peak ceiling), silence trimmed, 5 ms fades. Always marked needs_review.

    Presets: jump, double_jump, land, dash, sword_swing, hit, enemy_hurt, death, pickup, coin, heal,
    door, ui_select, ui_confirm, ui_back, explosion, magic_cast, footstep_1..footstep_4.

    Recipe: {"duration": s, "channels": "auto"|1|2, "layers": [{"source": "osc"|"noise",
      "wave": sine|square|saw|triangle|pulse, "pulse_width", "color": white|pink|brown,
      "freq" | "pitch": {"start","end","time","curve": linear|exp|log},
      "vibrato": {"rate","depth"(semitones),"delay"},
      "adsr": {"attack","decay","sustain","release"}, "length", "start", "gain"|"gain_db", "pan",
      "effects": [...]}],
     "effects": [{"type": lowpass|highpass|bandpass, "cutoff", "cutoff_end", "sweep_time", "q"},
      {"type": "bitcrush", "bits", "downsample"}, {"type": "distortion", "drive", "mix"},
      {"type": "reverb", "room", "damping", "mix"}, {"type": "delay", "time", "feedback", "mix"},
      {"type": "compressor", "threshold_db", "ratio", "attack", "release", "makeup_db"}],
     "master": {"normalize": true, "trim": true, "fade_ms": 5, "loudness_lufs": null,
                "max_limit_db": 6}}  (raise max_limit_db for very transient sounds that land quiet)
    Read a preset's recipe from its source spec (asset_info -> source_spec) to start revising."""
    return _wrap(sfx.sfx_create, _project(), asset_id=asset_id, recipe=recipe, preset=preset,
                 seed=seed, tags=tags, category=category, description=description,
                 overwrite=overwrite)


@mcp.tool()
def sfx_revise(asset_id: str, recipe: str | dict, note: str = "") -> dict:
    """New revision of an sfx from a full replacement recipe (same seed). note: what changed."""
    return _wrap(sfx.sfx_revise, _project(), asset_id, recipe, note)


@mcp.tool()
def sfx_variations(asset_id: str, count: int = 4, pitch_semitones: float = 1.0,
                   time_jitter: float = 0.08) -> dict:
    """Create `count` new assets <id>_v01.. with small random pitch (+-pitch_semitones) and timing
    (x 1+-time_jitter) changes and a different noise seed. Tagged 'variation'."""
    return _wrap(sfx.sfx_variations, _project(), asset_id, count, pitch_semitones, time_jitter)


@mcp.tool()
def sfx_analyze(asset_id: str) -> list:
    """Waveform + spectrogram PNG and numbers for an sfx: duration, peak, true peak, RMS, LUFS,
    spectral centroid/rolloff, low-end ratio, clipping, clicks, endpoint amplitude, DC offset,
    plus warnings. Also refreshes the OGG export."""
    res = _wrap(sfx.sfx_analyze, _project(), asset_id)
    return _with_image(res)


@mcp.tool()
def sfx_audition_page() -> dict:
    """Write <project>/audition.html: every sound with play button, analysis image, verdict
    buttons and a notes box (saved in the browser; 'Copy notes' gives JSON to paste back)."""
    return _wrap(sfx.sfx_audition_page, _project())


# ---- samples ---------------------------------------------------------------------------

@mcp.tool()
def sample_import(
    path: str,
    license: str,
    source_url: str,
    asset_id: str | None = None,
    tags: list[str] | None = None,
    description: str = "",
    overwrite: bool = False,
) -> dict:
    """Import an audio file (wav/flac/ogg/aiff/mp3) as a 'sample' asset in audio/samples/.
    Only CC0 or public-domain material is accepted; the license (normalized to 'CC0-1.0' or
    'Public-Domain') and source_url are stored in the manifest. Anything else (CC-BY, NC,
    royalty-free EULAs) is rejected. The untouched original file is kept with the asset.
    asset_id defaults to the file name in snake_case. See docs/SAMPLES.md for sources."""
    return _wrap(smp.sample_import, _project(), path=path, license=license,
                 source_url=source_url, asset_id=asset_id, tags=tags, description=description,
                 overwrite=overwrite)


@mcp.tool()
def sample_process(
    asset_id: str,
    chain: str | list,
    output_id: str | None = None,
    output_type: str = "sfx",
    master: bool | None = None,
    note: str = "",
) -> dict:
    """Process an imported sample. Always starts from the untouched original, so the chain is
    the full recipe. Without output_id: new revision of the sample (unmastered unless
    master=true). With output_id: a new derived asset (sfx by default, mastered to the loudness
    target; revise it later with sfx_revise passing a new chain).

    chain ops (in order): {"op": "trim", "start": s, "end": s} | {"op": "trim_silence",
    "threshold_db": -50} | {"op": "pitch", "semitones": n, "preserve_time": true} |
    {"op": "stretch", "rate": r} (2 = twice as fast, same pitch) | {"op": "reverse"} |
    {"op": "gain", "db": x} | {"op": "fade", "in_ms", "out_ms"} | {"op": "mono"} |
    {"op": "eq", "bands": [{"type": lowpass|highpass|bandpass|lowshelf|highshelf|peak|notch,
      "freq", "gain_db", "q"}]} |
    {"op": "layer", "sample": "<asset id>" | "synth": <sfx recipe>, "offset": s, "gain_db": x,
      "chain": [...]} |
    any sfx effect as an op: lowpass/highpass/bandpass (cutoff, cutoff_end, sweep_time, q),
    bitcrush, distortion, reverb, delay, compressor (same params as sfx recipes)."""
    return _wrap(smp.sample_process, _project(), asset_id, chain, output_id, output_type,
                 master, note)


# ---- music -------------------------------------------------------------------------------

@mcp.tool()
def music_compose(
    asset_id: str,
    spec: str | dict,
    tags: list[str] | None = None,
    description: str = "",
    overwrite: bool = False,
) -> dict:
    """Write a MIDI score (audio/music/<id>.mid) from a composition spec and draw a piano roll
    preview. Does not render audio; call music_render next.

    spec: {"key": "D minor", "tempo": 64, "time_signature": [4, 4], "mood": "dark quiet",
      "seed": 1, "humanize": 0.3, "loudness_lufs": -20 (optional render target),
      "sections": [{"name": "a", "bars": 4, "chords": ["i", "VI", "iv:2", "v:2"],
                    "intensity": 0.6}],
      "loop": {"start_bar": 0, "end_bar": 8},
      "instruments": [{"name": "pad", "program": "Pad 2 (warm)" | 0..127, "role": ROLE,
         "octave": 3, "velocity": 50, "volume": 100, "pan": -1..1, "reverb": 0..127,
         "chorus": 0..127, "sections": ["a"], ...role options,
         "notes": {"a": [[beat, "D5", beats, velocity], ...]}}]}
    Chords: roman numerals relative to the key (case = quality: i, VI, v7, bVII, ii°) or names
    (Am, F, Cmaj7, Dm7, G7, Esus4); 'X:beats' sets the length (default one bar); '-' = none.
    Roles: pad (voice-led chords) | drone (tonic+fifth held) | bass (pattern sustain|pulse|
    eighths|root_fifth) | arp (rate beats, pattern up|down|updown|random, octaves) | melody
    (density 0..1) | sparse (density notes/beat, chord_tones) | drums (pattern basic|half_time|
    sparse|heartbeat|none or [[beat, "kick", vel]...]) | notes (explicit only).
    Explicit `notes` for a section override the role there. Instruments default from the mood
    (dark, calm, tense, heroic, happy) when omitted. Collisions need overwrite=true (history
    kept); a new revision makes old renders stale."""
    return _wrap(mus.music_compose, _project(), asset_id, spec, tags, description, overwrite)


@mcp.tool()
def music_render(asset_id: str) -> list:
    """Render the current MIDI with FluidSynth (MuseScore_General soundfont) to a seamless loop:
    exports/music/<id>.wav (16-bit) and .ogg, exactly loop-length; an intro file too if the loop
    starts after bar 0. Mastered to style.json music_loudness_target_lufs with a circular
    limiter (no fades/trim, so the seam stays continuous). Writes previews/<id>.render.png:
    waveform, spectrogram, seam zoom and level across two passes."""
    return _with_image(_wrap(mus.music_render, _project(), asset_id))


@mcp.tool()
def music_stems(asset_id: str) -> dict:
    """Export each instrument separately (exports/music/<id>.stems/<name>.wav/.ogg + stems.json)
    for adaptive music. Stems use the full mix's gain and loop length so they stay aligned and
    sum back to the mix. Renders the mix first if it's missing or stale."""
    return _wrap(mus.music_stems, _project(), asset_id)


# ---- asset library -----------------------------------------------------------------------

@mcp.tool()
def library_search(query: str = "", type: str = "any", refresh: bool = False) -> dict:
    """Search for CC0 asset packs: Kenney's GitHub starter kits (catalog cached 24 h) plus
    anything in library/inbox/. type: sprites | tiles | ui | audio | models | textures |
    backgrounds | any. Returns name, tags, per-type file counts, tile size (once indexed),
    page URL, and whether it's already fetched/verified. kenney.nl itself is never contacted
    (its robots.txt disallows bots); download other Kenney packs by hand into library/inbox/."""
    return _wrap(Library(_project()).search, query, type, refresh)


@mcp.tool()
def library_fetch(pack_url: str) -> dict:
    """Download a pack once and unzip it into library/kenney/<pack>/ (cached by commit/sha, never
    downloaded twice). pack_url: a GitHub repo URL from library_search, or 'inbox:<file or
    folder>' for something you downloaded by hand. GitHub requests go one at a time, 3 s apart,
    with a Kiln User-Agent. Run library_verify next."""
    return _wrap(Library(_project()).fetch, pack_url)


@mcp.tool()
def library_verify(pack: str) -> dict:
    """Check the pack's license files say CC0 or public domain (and nothing conflicting). Packs
    that fail are never indexed or usable. Screenshots, logos, splash screens and fonts are
    excluded from use."""
    return _wrap(Library(_project()).verify, pack)


@mcp.tool()
def library_index() -> dict:
    """Scan all verified packs; record every usable file (pack, type, size, dimensions or
    duration, palette, license, tags) in library/library.json and build contact sheets per pack
    and per category under library/sheets/."""
    return _wrap(Library(_project()).index)


@mcp.tool()
def library_find(description: str, type: str | None = None, limit: int = 12) -> list:
    """Search the library index (e.g. 'coin pickup sound', '16x16 grass tile') and return the
    best matching files with a contact sheet of them to look at. type narrows to one asset type
    (sprite, tile, ui, background, texture, sfx, music, model, vector)."""
    return _with_image(_wrap(Library(_project()).find, description, type, limit))


@mcp.tool()
def library_use(
    file: str,
    asset_id: str,
    mode: str,
    tile_size: int | None = None,
    as_type: str | None = None,
    tags: list[str] | None = None,
    description: str = "",
    overwrite: bool = False,
) -> list:
    """Use a library file. mode='reference': style inspiration only for an original asset
    (logged in library.json, nothing added to the game). mode='import': copy it into the game
    as a normal asset (sfx are loudness-matched to style.json; the untouched original is kept)
    with license, pack and exact source URL logged in assets.json. tile_size splits an imported
    tileset image into tiles. Imports are marked needs_review."""
    res = _wrap(libuse.library_use, _project(), file, asset_id, mode, tile_size, as_type,
                overwrite, tags, description)
    return _with_image(res)


@mcp.tool()
def credits_export() -> dict:
    """Write CREDITS.md in the project root: every imported pack (author, source, commit,
    license, which assets use it), imported samples, the SoundFont credit if music was rendered,
    and packs used only as style references."""
    return _wrap(libuse.credits_export, _project())


# ---- animation clips and videos ---------------------------------------------------------------

@mcp.tool()
def animation_register(asset_id: str, clip: dict, tags: list[str] | None = None,
                       description: str = "", overwrite: bool = False) -> dict:
    """Store a reusable animation clip as its own asset (animations/<id>.json) with a curve chart
    as preview. clip: {"fps": 24, "frames": 49, "loop": true, "curves": {"<channel>": [[frame,
    value], ...]}, "units": {...}, "applies_to": [...], "realized_by": {...}}. Channels are plain
    numbers over frames (e.g. lift as a fraction of model size, yaw_turns) so 3D rigs, sprites and
    videos can all read them. Store every animation you make this way, not only inside a model."""
    return _wrap(media.animation_register, _project(), asset_id, clip, tags, description, overwrite)


@mcp.tool()
def video_register(asset_id: str, file_path: str, links: dict | None = None, poster: str | None = None,
                   tags: list[str] | None = None, description: str = "", render: dict | None = None,
                   overwrite: bool = False) -> dict:
    """Store an mp4/webm as a video asset and link it to what it shows. links: {"models": [ids],
    "animations": [ids], "sounds": [ids], "images": [ids]}; ids must exist. The library page
    lists the video on every linked asset and the linked assets on the video. poster: optional
    png (default: the middle frame). render: optional notes such as engine and machine."""
    return _wrap(media.video_register, _project(), asset_id, file_path, links, poster, tags,
                 description, render, overwrite)


# ---- 3D (Blender, headless) ----------------------------------------------------------------

@mcp.tool()
def model_create(
    asset_id: str,
    script: str,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "prop",
    description: str = "",
    overwrite: bool = False,
) -> list:
    """Build a 3D model by running a bpy script in headless Blender. Saves a .blend master and a
    glTF (.glb, Y-up) next to it, runs model_check and renders the preview sheet (8-angle
    turntable + top view in solid, wireframe and textured modes) shown in the result.

    The script starts from an empty metric scene (Z up in Blender, 1 unit = 1 m). Globals: bpy,
    bmesh, math, random (seeded), Vector, Matrix, SEED, PALETTE (style.json hex colors), STYLE
    (style.json 3d settings) and `k`, a helper module:
      k.mat(name, "#hex" | palette_index, roughness, metallic, emission=None)
      k.box(name, (x, y, z), location=(..), bevel=0.0, material=m)    # bottom at origin z
      k.cylinder(name, radius, depth, vertices=12, location, axis="Z"|"X"|"Y", material)
      k.wedge(name, (x, y, z), location, material); k.add_bevel(obj, width, segments)
      k.box_uv(obj, size); k.parent(child, parent); k.join([objs], name)
      k.origin_bottom(obj); k.origin_at(obj, point); k.image_material(name, png_path)
    Build with applied transforms, put the origin at the bottom-center of one root object, face
    the front toward -Y, and name moving parts ('lid', 'door') for rig_basic.
    category picks the style.json poly budget: prop_small | prop | character | vehicle |
    environment."""
    res = _wrap(m3d.model_create, _project(), asset_id=asset_id, script=script, seed=seed,
                tags=tags, category=category, description=description, overwrite=overwrite)
    return _with_image(res)


@mcp.tool()
def model_revise(asset_id: str, script: str, note: str = "", worker: str = "auto") -> list:
    """New revision from a full replacement script (same seed). Bakes, rigs and LODs applied
    earlier are re-applied automatically, in order."""
    return _with_image(_wrap(m3d.model_revise, _project(), asset_id, script, note, worker=worker))


@mcp.tool()
def model_preview(asset_id: str, textured_engine: str = "eevee", size: int = 256,
                  worker: str = "auto") -> list:
    """Re-render the preview sheet: turntable from 8 angles + top view in solid, wireframe and
    textured modes (+ animation strips if rigged). textured_engine: eevee (default), cycles
    (final quality; sent to a remote worker from workers.json if one is enabled), workbench.
    worker: auto | local | <worker name>. Render times are logged to renders.json."""
    return _with_image(_wrap(m3d.model_preview, _project(), asset_id, textured_engine, size,
                             worker))


@mcp.tool()
def model_check(asset_id: str) -> dict:
    """Triangles vs the style.json poly budget, size in meters, origin and up axis, flipped
    normals, non-manifold/open geometry, missing or overlapping UVs, unapplied transforms,
    texture sizes and texel density, and the exported glTF's triangle count."""
    return _wrap(m3d.model_check, _project(), asset_id)


@mcp.tool()
def texture_bake(asset_id: str, maps: list[str] | None = None, size: int = 512,
                 inputs: dict | None = None, samples: int = 32, worker: str = "auto") -> list:
    """Bake base_color, normal, roughness and ao maps with Cycles (GPU if available) and replace
    each object's materials with one baked material (AO wired for glTF). inputs feed image-module
    textures in first: {"<material name or *>": {"asset": "<image asset id>[:<tile name>]",
    "scale": 1.0, "pixelated": true, "tint": true}} (box-projected, multiplied with the material
    color when tint). Objects without clean UVs get a new non-overlapping UV map. worker: auto (the
    Mac render worker when it is enabled and awake, else local) | local | <worker name>."""
    return _with_image(_wrap(m3d.texture_bake, _project(), asset_id, maps, size, inputs, samples,
                             worker=worker))


@mcp.tool()
def video_render(
    asset_id: str,
    video_id: str,
    action: str,
    particles: str | None = None,
    sound: str | None = None,
    clips: list[str] | None = None,
    frame_end: int | None = None,
    resolution: int = 540,
    samples: int = 14,
    tags: list[str] | None = None,
    description: str = "",
    overwrite: bool = False,
    worker: str = "auto",
) -> dict:
    """Render a rigged model's animation as a video asset: studio set, the model playing `action`,
    optional particles (the animation asset holding an emitter spec, e.g. snowman_spin_particles)
    and optional sound (an sfx/music/sample asset), encoded as mp4 and registered with links to
    everything it shows. The frames render on the Mac worker when it is enabled (auto), else here.
    clips: animation clip assets to link. frame_end defaults to the particle clip's length.
    Only render when the user asks for a video; it takes minutes locally."""
    return _wrap(m3dvideo.video_render, _project(), asset_id, video_id, action, particles=particles,
                 sound=sound, clips=clips, frame_end=frame_end, resolution=resolution, samples=samples,
                 tags=tags, description=description, overwrite=overwrite, worker=worker)


@mcp.tool()
def lod_generate(asset_id: str, levels: list[float] | None = None) -> list:
    """Decimated LODs (ratios, default [0.5, 0.25]) exported as lod_N.glb next to the model,
    with triangle counts."""
    return _with_image(_wrap(m3d.lod_generate, _project(), asset_id, levels))


@mcp.tool()
def rig_basic(asset_id: str, type: str, animations: list[str] | None = None,
              part: str | None = None, open_degrees: float = 105,
              hinge_side: str = "back") -> list:
    """Add a simple armature and keyframed actions (exported in the glTF).
    type: hinge (a part named lid/door, or `part`, rotates on its back edge; open/close) |
    spin (spin, idle) | biped (auto-weighted simple skeleton; idle, walk) | static (idle).
    animations overrides the default list."""
    return _with_image(_wrap(m3d.rig_basic, _project(), asset_id, type, animations, part,
                             open_degrees, hinge_side))


@mcp.tool()
def render_times() -> dict:
    """Render-time history from renders.json, summarized per machine, engine and resolution,
    plus the configured remote workers."""
    p = _project()
    return {"summary": m3d_blender.render_summary(p),
            "workers": [{k: w.get(k) for k in ("name", "transport", "host", "enabled", "use_for")}
                        for w in _wrap(m3d_blender.load_workers, p)],
            "blender": _wrap(m3d_blender.find_blender)}


# ---- export + pull -------------------------------------------------------------------------

@mcp.tool()
def export(profile: str, asset_ids: list[str] | None = None, tag: str | None = None) -> dict:
    """Convert masters into an engine's formats under exports/<profile>/, laid out exactly as they
    go in the game project, and write kiln_EXPORT_REPORT.md listing anything still marked
    needs_review. Pass asset_ids OR tag. Profiles: godot, unity, ios_native, generic (JSON configs;
    add more in <project>/export_profiles/). Music needs a current music_render; models need a
    .blend master for FBX/USDZ."""
    return _wrap(kexport.export, _project(), profile, asset_ids, tag)


@mcp.tool()
def asset_pull(profile: str, since: str | None = None) -> dict:
    """Exported files for a profile with download URLs served by Kiln (token included), sha256
    checksums and each file's target path inside the game project. since: ISO timestamp; only
    files exported after it. Starts Kiln's LAN file server on first use (port 47653, or
    KILN_SERVE_PORT). For another machine, run `kiln-pull-server` instead."""
    p = _project()
    base = _wrap(kserve.ensure_server, p)
    return _wrap(kserve.pull_payload, p, profile, since, base)


@mcp.tool()
def export_profiles() -> list:
    """Available export profiles (built-in and project-defined)."""
    return _wrap(kexport.list_profiles, _project())


# ---- transports ---------------------------------------------------------------------------

DEFAULT_HTTP_PORT = 47654


@mcp.custom_route("/health", methods=["GET"])
async def _health(request):  # no auth: for uptime checks
    from starlette.responses import JSONResponse

    p = _project()
    return JSONResponse({"kiln": "mcp", "ok": True, "initialized": p.is_initialized(),
                         "project": p.load_manifest().get("project") if p.is_initialized() else None})


def mcp_token(p: Project) -> str:
    """Bearer token for the HTTP transport: $KILN_ROOT/.kiln/mcp_token (created on first use)."""
    import secrets

    f = p.root / ".kiln" / "mcp_token"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_urlsafe(32))
        f.chmod(0o600)
    tok = f.read_text().strip()
    if len(tok) < 24:
        raise SystemExit(f"{f} holds a token shorter than 24 characters; refusing to serve.")
    return tok


def http_app(p: Project):
    """Full Kiln MCP over streamable HTTP at /mcp, every request except GET /health needing
    `Authorization: Bearer <token>`. Anyone with the token can run every tool, including
    Blender model scripts, as this user, so keep it on a trusted network."""
    import hmac

    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.responses import JSONResponse

    tok = mcp_token(p).encode()
    app = mcp.streamable_http_app(
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    async def guarded(scope, receive, send):
        if scope["type"] == "http" and not (scope["path"] == "/health" and scope["method"] == "GET"):
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            auth = headers.get("authorization", "")
            got = auth[7:].strip().encode() if auth.lower().startswith("bearer ") else b""
            if not got or not hmac.compare_digest(got, tok):
                return await JSONResponse({"error": "missing or wrong bearer token"},
                                          status_code=401)(scope, receive, send)
        return await app(scope, receive, send)

    return guarded


def main(argv: list[str] | None = None) -> None:
    import argparse
    import os
    import sys

    ap = argparse.ArgumentParser(prog="kiln-mcp", description="Kiln MCP server")
    ap.add_argument("--transport", choices=["stdio", "http"],
                    default=os.environ.get("KILN_MCP_TRANSPORT", "stdio"))
    ap.add_argument("--host", default=os.environ.get("KILN_MCP_HOST", "::"),
                    help="HTTP bind address (default :: = all interfaces, IPv4 and IPv6)")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("KILN_MCP_PORT", DEFAULT_HTTP_PORT)))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s",
                        stream=sys.stderr)
    if args.transport == "stdio":
        mcp.run()
        return
    import socket

    import uvicorn

    p = _project()
    app = http_app(p)  # creates the token before we announce anything
    fam = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    sock = socket.socket(fam, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if fam == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.bind((args.host, args.port))
    sock.listen(128)
    sock.setblocking(False)
    print(f"kiln-mcp (http) for {p.root}\n  MCP:    http://<this host>:{args.port}/mcp\n"
          f"  health: http://<this host>:{args.port}/health (no auth)\n"
          f"  token:  {p.root / '.kiln' / 'mcp_token'} (send as Authorization: Bearer <token>)",
          file=sys.stderr)
    uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])


if __name__ == "__main__":
    main()
