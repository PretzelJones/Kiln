"""Kiln MCP server (stdio). Project root comes from KILN_ROOT (default ./kiln_project)."""

from __future__ import annotations

import functools
import inspect
import logging
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from . import gemini
from . import help as kiln_help_text
from . import media
from . import prompts
from . import rig2d
from . import review as review_mod
from . import style_lib
from .audio import ops as sfx
from .audio import samples as smp
from .music import ops as mus
from .image import ops as img
from .image import convert
from .library.library import Library
from .library import use as libuse
from . import limits
from .model3d import ops as m3d
from . import parts_lib
from . import refcompare
from .model3d import video as m3dvideo
from .model3d import blender as m3d_blender
from .export import exporter as kexport
from .export import serve as kserve
from .project import (AssetEntry, Project, last_reject_note, project_dirs, projects_root,
                      resolve_project, status_of)
from .util import KilnError, validate_name

log = logging.getLogger("kiln")  # logging goes to stderr; stdout is the MCP wire

KILN_INSTRUCTIONS = """Kiln is the game-asset pipeline: art, sound effects, music and 3D models, with revision \
history, a CC0 library, and exports for game engines and apps. Call project_status first. Workflow rules \
(review loops, tiers, reports) are in the project CLAUDE.md; kiln_help(topic) is the short requester guide.

CALLING TOOLS
- Library first: library_find, then library_use. Otherwise create an original (sprite_create, tileset_create, \
background_create, sfx_create, music_compose then music_render, model_create).
- Make only what was asked. Never turn a picture into a sprite on your own; wallpapers and photos stay \
full-size images (sprite_from_image only when a sprite is wanted).
- Every tool takes an optional `project` (omitted = default project). Create tools take an optional `style`; \
otherwise the project default applies; if none resolves, ask, never guess.
- Revise tools enforce tier caps and token budgets. {"status":"STOP"} means stop and ask the requester \
(override=true only if they say so). Pass `tokens` to log spend.
- Save animations (animation_register) and videos (video_register), linked to what they show.
- Only the user judges how sounds sound and gives final style approval. Assets stay needs_review until approved.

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

# Tools that may return a dict plus a preview image. The annotation must name Image: a bare `list` makes
# the MCP layer try to serialise the Image as structured data and the call fails.
ImgOut = list[dict | Image]
_mcp_tool = mcp.tool


def _project(style: str | None = None, project: str | None = None) -> Project:
    p = _wrap(Project.named, project)  # re-reads KILN_ROOT each call; None = the default project
    _wrap(p.set_style, style)  # optional per-request style override (see style_list)
    return p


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


def _err_text(exc: BaseException) -> str:
    """`Type: message`, one line, no traceback. The MCP layer hides the text of non-ToolError exceptions."""
    msg = " ".join(str(exc).split())[:600]
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _safe_tool(*targs, **tkw):
    """mcp.tool() that turns any exception into a ToolError carrying the real error text."""
    reg = _mcp_tool(*targs, **tkw)

    def deco(fn):
        @functools.wraps(fn)
        def guarded(*a, **k):
            try:
                return fn(*a, **k)
            except ToolError:
                raise
            except KilnError as exc:
                raise ToolError(str(exc)) from exc
            except Exception as exc:
                raise ToolError(_err_text(exc)) from exc

        return reg(guarded)

    return deco


mcp.tool = _safe_tool  # type: ignore[method-assign]


def _library_gate(p: Project, asset_id: str, overwrite: bool, library_skip: str | None,
                  based: bool = False) -> dict:
    """Library-first rule for new model_create/sprite_create assets: a library_find recorded for
    this asset id (library_find(for_asset=...)) is required, and a close match must be adapted,
    unless library_skip gives Sean's reason. Returns fields for the revision's history."""
    if overwrite and asset_id in p.load_manifest()["assets"]:
        return {}
    skip = (library_skip or "").strip()
    rec = Library(p).find_record(asset_id)
    if rec is None and not skip:
        raise KilnError(f"Library first: run library_find('<what you need>', for_asset='{asset_id}') "
                        "before building, or pass library_skip='<reason Sean gave>' if Sean said "
                        "to skip the library check.")
    if rec and rec.get("close_match") and not based and not skip:
        raise KilnError(f"library_find found a close match for {asset_id!r}: "
                        f"{rec['close_match']}. Start from it (3D: model_create(base=...); 2D: "
                        "library_use(mode='import') then sprite_revise), or pass "
                        "library_skip='<reason Sean gave>' to build from scratch.")
    out = {}
    if rec:
        out["library_find"] = rec
    if skip:
        out["library_skip"] = skip[:300]
    return out


def _mark_library(p: Project, res, fields: dict):
    if fields and isinstance(res, dict) and res.get("asset_id") and res.get("revision"):
        p.mark_revision(res["asset_id"], res["revision"], **fields)
        res["library_check"] = {k: (v if k in ("library_skip", "rebuild") else
                                    {"query": v["query"], "close_match": v.get("close_match"),
                                     "matches": len(v["matches"])}) for k, v in fields.items()}
    return res


def _wrap(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KilnError as exc:
        raise ToolError(str(exc)) from exc
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(_err_text(exc)) from exc


def _tracked(fn):
    """Add optional `tokens`/`role` params (caller-reported spend, logged to the asset's history)
    and put `tokens_total` in the result."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, tokens: int | None = None, role: str = "", **kwargs):
        res = fn(*args, **kwargs)
        if isinstance(res, dict):
            head = res
        elif isinstance(res, list):
            head = next((x for x in res if isinstance(x, dict)), None)
        else:
            head = None
        aid = kwargs.get("asset_id") or (head or {}).get("asset_id")
        if head is None or not isinstance(aid, str):
            return res
        p = _wrap(Project.named, kwargs.get("project"))
        try:
            if tokens is not None:
                _wrap(p.log_tokens, aid, tokens, role)
            head["tokens_total"] = p.asset_tokens_total(aid)
            note = last_reject_note(p.get(aid))
            if note:
                head["last_reject_note"] = note
        except ToolError:
            raise
        except Exception:
            pass  # asset missing or unreadable log: leave the result as is
        return res

    params = [q for q in sig.parameters.values() if q.kind != q.VAR_KEYWORD]
    params += [inspect.Parameter("tokens", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=int | None),
               inspect.Parameter("role", inspect.Parameter.KEYWORD_ONLY, default="", annotation=str)]
    wrapper.__signature__ = sig.replace(parameters=params)
    return wrapper


def _limited(fn):
    """Revise-tool guard (see limits.py): optional `improved` and `override` params; at a cap,
    budget or no-progress stop the tool returns a STOP result instead of revising."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, improved: bool | None = None, override: bool = False, **kwargs):
        aid = kwargs.get("asset_id") or (args[0] if args else None)
        p = _wrap(Project.named, kwargs.get("project"))
        if isinstance(aid, str):
            stop = limits.check(p, aid, kwargs.get("tier"), improved, override)
            if stop:
                return stop
        res = fn(*args, **kwargs)
        head = res if isinstance(res, dict) else next((x for x in res if isinstance(x, dict)), None) \
            if isinstance(res, list) else None
        if head is not None and isinstance(aid, str):
            try:
                head["limits"] = limits.status(p, aid, kwargs.get("tier"))
            except Exception:
                pass
        return res

    params = [q for q in sig.parameters.values() if q.kind != q.VAR_KEYWORD]
    params += [inspect.Parameter("improved", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=bool | None),
               inspect.Parameter("override", inspect.Parameter.KEYWORD_ONLY, default=False, annotation=bool)]
    ann = sig.return_annotation
    wrapper.__signature__ = sig.replace(parameters=params, return_annotation=(
        ImgOut | dict if ann in ("ImgOut", ImgOut) else ann))  # a STOP result is a plain dict
    return wrapper


@mcp.tool()
def kiln_help(topic: str = "overview") -> str:
    """Short briefing on what Kiln does and how to work with it. topic: overview | requests | tools |
    limits | roles | styles. Call it once when you first work with Kiln; each topic is about 150 words."""
    return kiln_help_text.get(topic)


@mcp.tool()
def config_get() -> dict:
    """Kiln config: revision/token limits and model+effort per role (builder, critic) and tier (simple, hero)."""
    return {"limits": limits.load_limits(), "roles": limits.load_roles()}


@mcp.tool()
def config_set(role: str, tier: str, model: str | None = None, effort: str | None = None) -> dict:
    """Set model and/or effort (low|medium|high|xhigh|max) for role builder|critic and tier simple|hero.
    Kiln only stores it; the caller passes it to the Agent tool."""
    return {"role": role, "tier": tier, **limits.set_role(role, tier, model, effort)}


@mcp.tool()
def project_init(name: str, pixel_scale: int = 1, default_palette: str | list[str] = "pico8",
                 sections: list[str] | None = None, kind: str | None = None,
                 style: str | None = None, project: str | None = None) -> dict:
    """Create a Kiln project: folder tree, style.json and an empty assets.json.

    name: lowercase_snake_case project name.
    Where: the folder `project` (under the projects root) if given; else KILN_ROOT while it has no
    project yet; else a new folder called `name` beside the other projects. Refuses to overwrite.
    pixel_scale: integer 1..64.
    default_palette: built-in name (pico8, db16, gameboy), comma-separated hex, or list of #rrggbb.
    sections: style sections to create, from pixel, painted_2d, 3d, audio (default pixel+3d+audio).
    kind: optional label pixel | painted_2d | 3d | mixed (derived when omitted).
    style: name of a shared style (style_list) to make the project default; the other style
    options are then ignored and no project style.json is written.
    """
    default = Project.named(None)
    if project:
        _wrap(validate_name, project, "project")
        folder = project_dirs().get(project) or projects_root() / project
    elif not (default.manifest_path.exists() or default.style_path.exists()):
        folder = default.root
    else:
        _wrap(validate_name, name, "project name")
        try:
            folder = resolve_project(name)  # already exists: init refuses
        except KilnError:
            folder = projects_root() / name
    p = Project(folder, default.styles_dir)
    style = _wrap(p.init, name, pixel_scale, default_palette,
                 tuple(sections) if sections else ("pixel", "3d", "audio"), kind, style)
    return {"root": str(p.root), "created": True, "style": style}


@mcp.tool()
def project_list() -> dict:
    """Projects: name, project (manifest name), default flag, asset count, default style. Every
    other tool takes an optional `project` name; omitted = the default project."""
    default = Project.named(None).root
    rows = []
    for nm, d in project_dirs().items():
        p = Project(d)
        row = {"name": nm, "default": d == default, "initialized": p.is_initialized()}
        if row["initialized"]:
            m = _wrap(p.load_manifest)
            row.update(project=m.get("project"), assets=len(m["assets"]),
                       default_style=p._default_style() or None)
        rows.append(row)
    return {"projects": rows}


@mcp.tool()
def project_set_style(project: str, style: str) -> dict:
    """Set a project's default style to a shared style (see style_list)."""
    p = _project(project=project)
    _wrap(p.set_default_style, style)
    return {"project": project, "default_style": style}


@mcp.tool()
def asset_list(filter: str = "", project: str | None = None) -> dict:
    """List assets. filter: space-separated terms, all must match.

    key:value terms: type:sprite, category:enemy, tag:boss, license:cc0, needs_review:true.
    Bare words match id, description, category or tags. Empty filter lists everything.
    """
    p = _project(project=project)
    entries = _wrap(p.list_assets, filter)
    return {"count": len(entries), "assets": [_summary(e) for e in entries]}


@mcp.tool()
def tokens_log(asset_id: str, tokens: int, role: str = "", note: str = "", project: str | None = None) -> dict:
    """Record token spend you (the caller) used on an asset; Kiln can't measure it. role: e.g.
    "build", "review". Returns the asset's tokens_total. Create/revise/review tools also take
    optional tokens/role."""
    return _wrap(_project(project=project).log_tokens, asset_id, tokens, role, note)


@mcp.tool()
@_tracked
def asset_info(asset_id: str, project: str | None = None) -> dict:
    """Full manifest entry for one asset, including every revision."""
    p = _project(project=project)
    e = _wrap(p.get, asset_id)
    d = e.to_dict()
    d["status"] = status_of(e)
    d["last_reject_note"] = last_reject_note(e)
    d["files_present"] = {
        k: p.abs(getattr(e, k)).is_file() for k in ("master", "source_spec", "preview")
    }
    if e.type != "video":
        d["linked_videos"] = [v.id for v in p.videos_using(asset_id)]
    return d


@mcp.tool()
def asset_revert(asset_id: str, revision: int | str, project: str | None = None) -> dict:
    """Restore an asset's live master, spec, preview and metadata from an earlier revision.

    revision: integer (3) or 'r003'. History is never deleted.
    """
    p = _project(project=project)
    e = _wrap(p.revert, asset_id, revision)
    if e.type == "sfx":  # keep the derived OGG export in sync with the restored master
        _wrap(sfx.sfx_analyze, p, asset_id).pop("_png", None)
    elif e.type == "music" and p.abs(mus.paths(asset_id)["wav"]).exists():
        _wrap(mus.music_render, p, asset_id).pop("_png", None)  # renders follow the score
    return {"reverted": True, **_summary(e)}


@mcp.tool()
def asset_delete(asset_id: str, purge_history: bool = False, project: str | None = None) -> dict:
    """Delete an asset: manifest entry, live master/spec/preview/parts and derived previews and
    exports. Its history is moved to history/_deleted/<id>_<timestamp>/ so it can be recovered,
    unless purge_history=true. Only delete when the user asked for it."""
    return _wrap(_project(project=project).delete, asset_id, purge_history)


@mcp.tool()
def project_status(project: str | None = None) -> dict:
    """Project root, asset counts by type, items needing review, integrity problems, style summary."""
    return _wrap(_project(project=project).status)


@mcp.tool()
def review_apply(notes: str | dict, project: str | None = None) -> dict:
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
    p = _project(project=project)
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

def _with_image(res: dict) -> ImgOut:
    data = res.pop("_png", None)
    if data:
        res.setdefault("est_image_tokens", review_mod.png_tokens(data))
    return [res, Image(data=data, format="png")] if data else [res]


def _review(review, views, render, tile, image, display_px, closeup_part, glass=None):
    return _wrap(review_mod.resolve, review, views, render, tile, image, display_px, closeup_part, glass)


@mcp.tool()
def style_list(name: str = "", project: str | None = None) -> dict:
    """Shared styles: name, one-line description, kind and sections ("kinds"). With a name, also its
    guide.md and review criteria. Create tools take an optional `style`; otherwise the project's
    default style applies."""
    p = _wrap(Project.named, project)
    rows = _wrap(style_lib.list_styles, p.styles_dir, name)
    return {"styles": rows, "project_default": p._default_style() or None}


@mcp.tool()
def style_create(name: str, guide: str, settings: str | dict, review: list[str],
                 overwrite: bool = False) -> dict:
    """Add a shared style. name: lowercase_snake_case. guide: how art in this style looks (under 250
    words, becomes guide.md). settings: style.json v2 sections, e.g. {"pixel": {"palette":
    {"colors": [...]}, "pixel_scale": 1, "outline": {...}, "light_direction": "top_left"},
    "audio": {...}, "3d": {...}} (pixel, painted_2d, 3d, audio; optional "kind"). review: 1-20
    short criteria strings critics check. Refuses to replace an existing style unless overwrite=true.
    3d example: {"3d": {"palette": {"wood": "#ab5236"}, "units": "meters", "up_axis": "Y",
    "shading": {"mode": "flat"}, "segments": {"cylinder": 12}, "bevel": {"width": 0.02, "segments": 2},
    "texture": {"approach": "palette"}, "poly_budgets": {"prop": 800}}}"""
    return _wrap(style_lib.create, Project.named(None).styles_dir, name, guide, settings, review, overwrite)


@mcp.tool()
@_tracked
def style_set_example(name: str, asset_ids: list[str], project: str | None = None) -> dict:
    """Set a shared style's example picture (shown on the library page's Styles tab): the given
    image assets' PNGs (1-4, from `project`) cropped and placed side by side."""
    p = _wrap(Project.named, project)

    def run():
        files = []
        for aid in asset_ids or []:
            e = p.get(aid)
            rel = e.master if str(e.master).endswith(".png") else e.preview
            if not rel or not p.abs(rel).is_file():
                raise KilnError(f"{aid} has no PNG image.")
            files.append(p.abs(rel))
        return style_lib.set_example(p.styles_dir, name, files)
    return _wrap(run)


def _gem_ref(p: Project, ref: str) -> Path:
    f = Path(ref).expanduser()
    if f.is_file():
        return f
    e = p.get(ref)
    rel = e.master if str(e.master).endswith(".png") else e.preview
    if not rel or not p.abs(rel).is_file():
        raise KilnError(f"{ref} is not an asset id or an image file.")
    return p.abs(rel)


@mcp.tool()
def gemini_image(prompt: str, name: str, references: list[str] | None = None, aspect: str = "1:1",
                 model: str | None = None, project: str | None = None) -> dict:
    """Generate an image with the Gemini API (free/paid per Sean's Google project; capped per day,
    see gemini_daily_cap in kiln_config.json). Saved as art/gemini/<name>.png in the project;
    then use art_import / image_register to make it an asset. references: up to 6 asset ids or
    image paths (used for consistency, e.g. an existing character). aspect: 1:1, 16:9, 9:16, 4:3,
    3:4, 3:2, 2:3. Name is lowercase snake_case. Returns the path and today's usage."""
    p = _project(project=project)
    validate_name(name)
    return _wrap(lambda: gemini.generate_image(
        p.root, prompt, p.root / "art" / "gemini" / f"{name}.png",
        [_gem_ref(p, r) for r in (references or [])], aspect, model))


@mcp.tool()
def gemini_tts(text: str, name: str, voice: str = "Kore", style: str = "", model: str | None = None,
               project: str | None = None) -> dict:
    """Generate speech with the Gemini API (capped per day). Saved as audio/gemini/<name>.wav
    (24 kHz mono); import it with sample_import to make an asset. voice: a Gemini voice name
    (e.g. Kore, Puck, Charon, Aoede, Fenrir, Zephyr). style: optional delivery direction such as
    "Say warmly and slowly". Returns the path, length in seconds and today's usage."""
    p = _project(project=project)
    validate_name(name)
    return _wrap(lambda: gemini.generate_speech(p.root, text, p.root / "audio" / "gemini" / f"{name}.wav",
                                                voice, style, model))


@mcp.tool()
@_tracked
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
    style: str | None = None,
    project: str | None = None,
    library_skip: str | None = None,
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
    format="pillow": source = Python script run in a sandbox (no network/files/subprocess, 30 s).
        Globals: W, H, FRAMES, SEED, PALETTE, rng, Image, ImageDraw, ImageFilter, ImageChops, math,
        new_canvas(). Inked look: svg_image(svg) renders an SVG string at WxH; stroke_poly(pts, widths,
        wobble_amount, seed, fill) -> filled variable-width <path>; wobble(pts, amount, seed);
        ink_filter(id) -> <defs> paper/ink texture, use filter="url(#ink)" on a <g>.
        Define render(i) -> RGBA Image, or set result = Image | [Image].
    Library first: a new asset needs library_find(..., for_asset=asset_id) beforehand (recorded in
    its history); a close match must be adapted (library_use import, then sprite_revise).
    library_skip: Sean's reason, only when he said to skip.
    width/height are required for svg/pillow and checked for grid. Collisions are rejected unless
    overwrite=true (history is kept). Review per the project CLAUDE.md.
    style: optional style name from style_list; default is the project's style.
    """
    p = _project(style, project)
    lib = _wrap(_library_gate, p, asset_id, overwrite, library_skip)
    res = _wrap(img.sprite_create, p, asset_id=asset_id, format=format, source=source,
                width=width, height=height, frames=frames, seed=seed, tags=tags, type=type,
                category=category, description=description, overwrite=overwrite)
    return _mark_library(p, res, lib)


@mcp.tool()
@_tracked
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
    style: str | None = None,
    project: str | None = None,
) -> ImgOut:
    """Convert any picture into a clean pixel-art sprite in the project style: removes a plain
    background (or keeps the alpha channel), crops to the subject, downscales to width x height
    (height defaults to the picture's aspect), snaps every pixel to the style.json palette and
    draws the style's 1px outline. image: an image asset id, or a file inside the project folder
    (for example library/inbox/snowman.png). background: auto | off | #rrggbb (the backdrop color
    to flood out from the edges; tolerance is the per-channel color distance). align: bottom |
    center. The result is an ordinary grid sprite, so sprite_revise can fix single pixels.
    style: optional style name from style_list; default is the project's style."""
    return _with_image(_wrap(convert.sprite_from_image, _project(style, project), asset_id=asset_id, image=image,
                             width=width, height=height, background=background, tolerance=tolerance,
                             align=align, alpha_threshold=alpha_threshold, outline=outline, tags=tags,
                             type=type, category=category, description=description,
                             overwrite=overwrite))


@mcp.tool()
@_tracked
@_limited
def sprite_revise(asset_id: str, source: str | dict | list | None = None, note: str = "",
                  project: str | None = None, edits: list[dict] | None = None) -> dict:
    """Add a new revision of an image asset (sprite, ui, tileset or background) from a new source
    in the same format and size as its current spec. note: what changed and why.
    For tilesets source is the new `tiles`; for backgrounds the new `layers`.
    Pass exactly one of source (full replacement) or edits: [{find, replace, count?}] patching the
    stored source (each find must match exactly count times, default 1; JSON sources are patched
    as their indent=2 JSON text).
    Limits (limits.py): improved=<bool> says whether the previous revision improved; at a cap or
    after 2 non-improvements a STOP result comes back; override=true (coordinator only) bypasses."""
    return _wrap(img.sprite_revise, _project(project=project), asset_id, source, note, edits)


@mcp.tool()
@_tracked
def sprite_preview(asset_id: str, project: str | None = None, display_px: int | None = None,
                   image: bool = True) -> ImgOut:
    """Regenerate and return the preview: frames at 8x nearest-neighbour on light, dark and
    checkerboard, plus a 1x/2x row; animated sprites also get previews/<id>.anim.gif and
    previews/<id>.strip.png. Tilesets show 3x3 repeats; backgrounds a composite + layers +
    parallax GIF. Non-pixel (painted_2d) styles: full size, smooth scaling, plus an in-app size
    (display_px, default 128). image=false saves the preview but returns no image.
    Results carry est_image_tokens = ceil(w*h/750)."""
    return _with_image(_wrap(img.sprite_preview, _project(project=project), asset_id, display_px, image))


@mcp.tool()
@_tracked
def palette_check(asset_id: str, project: str | None = None) -> dict:
    """Pixel styles only (others: "not applicable"). Check an image asset against style.json: off-palette
    colors (with nearest palette color), stray semi-transparent pixels, outline gaps, border clipping."""
    return _wrap(img.palette_check, _project(project=project), asset_id)


@mcp.tool()
def compare(asset_ids: list[str], project: str | None = None) -> list:
    """Side-by-side contact sheet (shared integer scale, bottom-aligned, dark + light + 1x) to
    judge style consistency across assets. Saved under previews/compare/."""
    return _with_image(_wrap(img.compare, _project(project=project), asset_ids))


@mcp.tool()
@_tracked
def tileset_create(
    asset_id: str,
    tile_size: int,
    tiles: str | dict | list,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "",
    description: str = "",
    overwrite: bool = False,
    style: str | None = None,
    project: str | None = None,
) -> dict:
    """Create a tileset. tiles = {"palette": {...}, "columns": 4, "tiles": [
        {"name": "grass", "rows": [...]}, {"name": "water", "svg": "<svg...>"},
        {"name": "dirt", "script": "<pillow script>"}]}  (or just the list of tiles).
    Master is the packed tileset PNG; preview shows every tile as a 3x3 repeat to expose seams.
    style: optional style name from style_list; default is the project's style."""
    return _wrap(img.tileset_create, _project(style, project), asset_id=asset_id, tile_size=tile_size,
                 tiles=tiles, seed=seed, tags=tags, category=category,
                 description=description, overwrite=overwrite)


@mcp.tool()
def spritesheet_export(
    asset_ids: list[str] | None = None,
    tag: str | None = None,
    layout: str = "pack",
    padding: int = 1,
    name: str | None = None,
    project: str | None = None,
) -> dict:
    """Pack sprite/ui/tile frames into exports/<name>.png plus a JSON atlas (frames with x/y/w/h
    and duration, animations per asset, meta). Pass asset_ids OR tag.
    layout: row | column | grid | pack. padding: px between and around frames."""
    return _wrap(img.spritesheet_export, _project(project=project), asset_ids=asset_ids, tag=tag,
                 layout=layout, padding=padding, name=name)


@mcp.tool()
@_tracked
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
    style: str | None = None,
    project: str | None = None,
) -> dict:
    """Create a parallax background. layers (back to front) = [{"name": "sky", "format":
    "svg"|"grid"|"pillow", "source": ..., "parallax": 0.1}, ...]. Each layer is exported as its
    own PNG under art/backgrounds/<id>.parts/; the master is the flattened composite. Preview
    includes a parallax-scroll GIF.
    style: optional style name from style_list; default is the project's style."""
    return _wrap(img.background_create, _project(style, project), asset_id=asset_id, layers=layers,
                 width=width, height=height, seed=seed, tags=tags, category=category,
                 description=description, overwrite=overwrite)


# ---- audio: sfx ---------------------------------------------------------------------

@mcp.tool()
@_tracked
def sfx_create(
    asset_id: str,
    recipe: str | dict | None = None,
    preset: str | None = None,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "",
    description: str = "",
    overwrite: bool = False,
    style: str | None = None,
    project: str | None = None,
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
    Read a preset's recipe from its source spec (asset_info -> source_spec) to start revising.
    style: optional style name from style_list; default is the project's style."""
    return _wrap(sfx.sfx_create, _project(style, project), asset_id=asset_id, recipe=recipe, preset=preset,
                 seed=seed, tags=tags, category=category, description=description,
                 overwrite=overwrite)


@mcp.tool()
@_tracked
@_limited
def sfx_revise(asset_id: str, recipe: str | dict, note: str = "", project: str | None = None) -> dict:
    """New revision of an sfx from a full replacement recipe (same seed). note: what changed."""
    return _wrap(sfx.sfx_revise, _project(project=project), asset_id, recipe, note)


@mcp.tool()
@_tracked
def sfx_variations(asset_id: str, count: int = 4, pitch_semitones: float = 1.0,
                   time_jitter: float = 0.08, project: str | None = None) -> dict:
    """Create `count` new assets <id>_v01.. with small random pitch (+-pitch_semitones) and timing
    (x 1+-time_jitter) changes and a different noise seed. Tagged 'variation'."""
    return _wrap(sfx.sfx_variations, _project(project=project), asset_id, count, pitch_semitones, time_jitter)


@mcp.tool()
@_tracked
def sfx_analyze(asset_id: str, project: str | None = None) -> ImgOut:
    """Waveform + spectrogram PNG and numbers for an sfx: duration, peak, true peak, RMS, LUFS,
    spectral centroid/rolloff, low-end ratio, clipping, clicks, endpoint amplitude, DC offset,
    plus warnings. Also refreshes the OGG export."""
    res = _wrap(sfx.sfx_analyze, _project(project=project), asset_id)
    return _with_image(res)


@mcp.tool()
def sfx_audition_page(project: str | None = None) -> dict:
    """Write <project>/audition.html: every sound with play button, analysis image, verdict
    buttons and a notes box (saved in the browser; 'Copy notes' gives JSON to paste back)."""
    return _wrap(sfx.sfx_audition_page, _project(project=project))


# ---- samples ---------------------------------------------------------------------------

@mcp.tool()
def sample_import(
    path: str,
    license: str = "",
    source_url: str = "",
    asset_id: str | None = None,
    tags: list[str] | None = None,
    description: str = "",
    overwrite: bool = False,
    project: str | None = None,
) -> dict:
    """Import an audio file (wav/flac/ogg/aiff/mp3) as a 'sample' asset in audio/samples/.
    license and source_url are optional; if given they are stored in the manifest (CC0 and
    public domain spellings are normalized). The untouched original file is kept with the asset.
    asset_id defaults to the file name in snake_case. See docs/SAMPLES.md for sources."""
    return _wrap(smp.sample_import, _project(project=project), path=path, license=license,
                 source_url=source_url, asset_id=asset_id, tags=tags, description=description,
                 overwrite=overwrite)


@mcp.tool()
@_tracked
def sample_process(
    asset_id: str,
    chain: str | list,
    output_id: str | None = None,
    output_type: str = "sfx",
    master: bool | None = None,
    note: str = "",
    project: str | None = None,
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
    return _wrap(smp.sample_process, _project(project=project), asset_id, chain, output_id, output_type,
                 master, note)


# ---- music -------------------------------------------------------------------------------

@mcp.tool()
@_tracked
def music_compose(
    asset_id: str,
    spec: str | dict,
    tags: list[str] | None = None,
    description: str = "",
    overwrite: bool = False,
    style: str | None = None,
    project: str | None = None,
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
    kept); a new revision makes old renders stale.
    style: optional style name from style_list; default is the project's style."""
    return _wrap(mus.music_compose, _project(style, project), asset_id, spec, tags, description, overwrite)


@mcp.tool()
@_tracked
def music_render(asset_id: str, project: str | None = None) -> ImgOut:
    """Render the current MIDI with FluidSynth (MuseScore_General soundfont) to a seamless loop:
    exports/music/<id>.wav (16-bit) and .ogg, exactly loop-length; an intro file too if the loop
    starts after bar 0. Mastered to style.json music_loudness_target_lufs with a circular
    limiter (no fades/trim, so the seam stays continuous). Writes previews/<id>.render.png:
    waveform, spectrogram, seam zoom and level across two passes."""
    return _with_image(_wrap(mus.music_render, _project(project=project), asset_id))


@mcp.tool()
def music_stems(asset_id: str, project: str | None = None) -> dict:
    """Export each instrument separately (exports/music/<id>.stems/<name>.wav/.ogg + stems.json)
    for adaptive music. Stems use the full mix's gain and loop length so they stay aligned and
    sum back to the mix. Renders the mix first if it's missing or stale."""
    return _wrap(mus.music_stems, _project(project=project), asset_id)


# ---- asset library -----------------------------------------------------------------------

@mcp.tool()
def library_search(query: str = "", type: str = "any", refresh: bool = False, project: str | None = None) -> dict:
    """Search for CC0/MIT asset packs: Kenney's GitHub starter kits and Quaternius packs (catalog
    cached 24 h) plus anything in library/inbox/ (and inbox/packs/). type: sprites | tiles | ui | audio | models | textures |
    backgrounds | any. Returns name, tags, per-type file counts, tile size (once indexed),
    page URL, and whether it's already fetched/verified. kenney.nl (robots.txt disallows bots) and
    poly.pizza (bot challenge, keyed API) are never contacted: download those packs by hand into
    library/inbox/packs/; they are verified and indexed automatically."""
    return _wrap(Library(_project(project=project)).search, query, type, refresh)


@mcp.tool()
def library_fetch(pack_url: str, project: str | None = None) -> dict:
    """Download a pack once into library/<source>/<pack>/ (cached, never downloaded twice).
    pack_url: a GitHub repo URL or quaternius.com pack page from library_search, or 'inbox:<file
    or folder>' for something downloaded by hand. Quaternius files come from the pack's public
    Google Drive folder (glTF preferred, else FBX, else OBJ). GitHub requests go one at a time, 3 s apart,
    with a Kiln User-Agent. Run library_verify next."""
    return _wrap(Library(_project(project=project)).fetch, pack_url)


@mcp.tool()
def library_verify(pack: str, project: str | None = None) -> dict:
    """Check the pack's license files say CC0, public domain or MIT (and nothing conflicting). Packs
    that fail are never indexed or usable. Screenshots, logos, splash screens and fonts are
    excluded from use."""
    return _wrap(Library(_project(project=project)).verify, pack)


@mcp.tool()
def library_index(project: str | None = None) -> dict:
    """Scan all verified packs; record every usable file (pack, type, size, dimensions or
    duration, palette, license, tags) in library/library.json and build contact sheets per pack
    and per category under library/sheets/."""
    return _wrap(Library(_project(project=project)).index)


@mcp.tool()
def library_find(description: str, type: str | None = None, limit: int = 12,
                 for_asset: str | None = None, project: str | None = None) -> ImgOut:
    """Search the library index (e.g. 'coin pickup sound', '16x16 grass tile') and return the
    best matching files with a contact sheet of them to look at. type narrows to one asset type
    (sprite, tile, ui, background, texture, sfx, music, model, vector). New packs in
    library/inbox/packs/ are verified and indexed first. for_asset: the asset id you are about to
    build; the query and matches are recorded (required before model_create/sprite_create).
    close_match: a file whose name covers most of the query; adapt it rather than build anew."""
    return _with_image(_wrap(Library(_project(project=project)).find, description, type, limit,
                             for_asset))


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
    project: str | None = None,
) -> ImgOut:
    """Use a library file. mode='reference': style inspiration only for an original asset
    (logged in library.json, nothing added to the game). mode='import': copy it into the game
    as a normal asset (sfx are loudness-matched to style.json; the untouched original is kept)
    with license, pack and exact source URL logged in assets.json; CREDITS.md is rewritten with the
    license and attribution. CC0, public-domain and MIT packs only. tile_size splits an imported
    tileset image into tiles. Imports are marked needs_review."""
    res = _wrap(libuse.library_use, _project(project=project), file, asset_id, mode, tile_size, as_type,
                overwrite, tags, description)
    return _with_image(res)


@mcp.tool()
def credits_export(project: str | None = None) -> dict:
    """Write CREDITS.md in the project root: every imported pack (author, source, commit,
    license, which assets use it), imported samples, the SoundFont credit if music was rendered,
    and packs used only as style references."""
    return _wrap(libuse.credits_export, _project(project=project))


# ---- animation clips and videos ---------------------------------------------------------------

@mcp.tool()
def animation_register(asset_id: str, clip: dict, tags: list[str] | None = None,
                       description: str = "", overwrite: bool = False, project: str | None = None) -> dict:
    """Store a reusable animation clip as its own asset (animations/<id>.json) with a curve chart
    as preview. clip: {"fps": 24, "frames": 49, "loop": true, "curves": {"<channel>": [[frame,
    value], ...]}, "units": {...}, "applies_to": [...], "realized_by": {...}}. Channels are plain
    numbers over frames (e.g. lift as a fraction of model size, yaw_turns) so 3D rigs, sprites and
    videos can all read them. Store every animation you make this way, not only inside a model."""
    return _wrap(media.animation_register, _project(project=project), asset_id, clip, tags, description, overwrite)


@mcp.tool()
def video_register(asset_id: str, file_path: str, links: dict | None = None, poster: str | None = None,
                   tags: list[str] | None = None, description: str = "", render: dict | None = None,
                   overwrite: bool = False, project: str | None = None) -> dict:
    """Store an mp4/webm as a video asset and link it to what it shows. links: {"models": [ids],
    "animations": [ids], "sounds": [ids], "images": [ids]}; ids must exist. The library page
    lists the video on every linked asset and the linked assets on the video. poster: optional
    png (default: the middle frame). render: optional notes such as engine and machine."""
    return _wrap(media.video_register, _project(project=project), asset_id, file_path, links, poster, tags,
                 description, render, overwrite)


@mcp.tool()
@_tracked
def image_register(asset_id: str, file_path: str, type: str = "background", tags: list[str] | None = None,
                   description: str = "", source: str = "", category: str = "", license: str = "proprietary",
                   copy_to_library: bool = False, overwrite: bool = False,
                   style: str | None = None, project: str | None = None) -> dict:
    """Register an existing png/jpg/webp as an asset with history, as is (no processing), marked
    needs_review. type: sprite|tile|ui|background|texture. source: note on where it came from.
    copy_to_library also copies the file to library/images/."""
    return _wrap(media.image_register, _project(style, project), asset_id, file_path, type, tags,
                 description, source, category, license, copy_to_library, overwrite)


@mcp.tool()
@_tracked
def art_import(asset_id: str, file_path: str, type: str = "sprite", remove_bg: bool | None = None,
               bg_color: str | None = None, tolerance: int = 24, trim: bool | None = None, padding: int = 0,
               defringe: bool | None = None, outline: bool | None = None, profiles: list[str] | None = None,
               size: int | None = None, tags: list[str] | None = None, description: str = "",
               source: str = "", license: str = "proprietary", overwrite: bool = False,
               style: str | None = None, project: str | None = None) -> dict:
    """Import smooth (non-pixel) art: matte out the background (flood fill from edges, soft edge),
    trim+padding, de-fringe, optional outline in the style's painted_2d line, Lanczos resize to
    size (longest side) and the given export profiles' limits. Steps default on for sprite/ui and
    off for other types; type=wallpaper (stored as background) is imported as is. Records source
    hash and steps in history. Refused for pixel styles."""
    return _wrap(media.art_import, _project(style, project), asset_id, file_path, type, remove_bg,
                 bg_color, tolerance, trim, padding, defringe, outline, profiles, size, tags, description,
                 source, license, overwrite)


@mcp.tool()
def image_prompts(request: str, subjects: list, style: str | None = None, project: str | None = None) -> dict:
    """Write one batch of image-generator prompts from the style guide (no model calls). subjects:
    names, or {name, id?, character?}; "character: Name" also works. Characters get a sheet prompt
    first. Single subject per prompt, plain solid background. Each prompt is stored on its asset
    (placeholder asset, status 'prompted', if new). Returns the prompts as text."""
    return _wrap(prompts.image_prompts, _project(style, project), request, subjects)


@mcp.tool()
@_tracked
def rig_2d(asset_id: str, rig: dict, preview_animation: str | None = None, frames: int = 8,
           tile: int | None = None, tags: list[str] | None = None, description: str = "",
           overwrite: bool = False, note: str = "", project: str | None = None) -> dict:
    """2D cutout rig from image assets. rig = {fps, parts: [{name, asset, parent?, pivot? [x,y] px
    (default centre), offset? [x,y] from parent pivot, z?}], animations: {name: {duration (s), loop?,
    tracks: {part: {rotation (deg) | translation [x,y] | scale | visible: [{t, v, ease?}]}}}}}.
    ease: linear|step|ease_in|ease_out|ease_in_out. Renders a preview strip (frames tiles of
    `tile` px, one animation). overwrite=true revises (spec kept in history). export() writes
    rig JSON, part PNGs and per-animation spritesheets in the profile's format."""
    return _wrap(rig2d.rig_2d, _project(project=project), asset_id, rig, preview_animation, frames,
                 tile, tags, description, overwrite, note)


# ---- 3D (Blender, headless) ----------------------------------------------------------------

@mcp.tool()
@_tracked
def model_create(
    asset_id: str,
    script: str | None = None,
    seed: int | None = None,
    tags: list[str] | None = None,
    category: str = "prop",
    description: str = "",
    overwrite: bool = False,
    style: str | None = None,
    project: str | None = None,
    parts: dict[str, str] | None = None,
    review: str | None = None, views: list[str | dict] | None = None, render: str | None = None,
    tile: int | None = None, image: bool = True, display_px: int | None = None,
    closeup_part: str | None = None, glass: str | None = None,
    tier: str | None = None,
    base: str | list[str] | None = None,
    library_skip: str | None = None,
) -> ImgOut:
    """Build a 3D model by running a bpy script in headless Blender. Saves a .blend master and a
    glTF (.glb, Y-up) next to it, runs model_check and renders the preview sheet (8-angle
    turntable + top view in solid, wireframe and textured modes) shown in the result.

    The script starts from an empty metric scene (Z up in Blender, 1 unit = 1 m). Globals: bpy,
    bmesh, math, random (seeded), Vector, Matrix, SEED, PALETTE (style.json hex colors), STYLE
    (style.json 3d settings) and `k`, a helper module:
      k.mat(name, color="#hex" | palette name, roughness, metallic, emission="#hex"|("#hex", strength))  # names: style 3d.palette
                                                      # (PALETTE_NAMES); k.mat("gingerbread") = that color
      k.box(name, (x, y, z), location=(..), bevel=0.0, material=m)    # bottom at origin z
      k.cylinder(name, radius, depth, vertices=None, location, axis="Z"|"X"|"Y", material)
      k.cone(...), k.sphere(name, radius, segments), k.torus(name, major, minor); k.smooth(obj, angle=30)
      (segments, bevel segments and shading default from style 3d.segments/bevel/shading)
      k.wedge(name, (x, y, z), location, material); k.add_bevel(obj, width, segments)
      k.glass(name, color, alpha=0.3)  # transparent material (GLB BLEND, USDZ opacity)
      Origin: box/cylinder/cone/sphere/torus/wedge sit with the origin at bottom-center (on_ground=False
      or cylinder axis X/Y = center). Wedge: ridge along X at -Y (full height), slopes to +Y, base z=0.
      k.box_uv(obj, size); k.parent(child, parent); k.join([objs], name)
      k.origin_bottom(obj); k.origin_at(obj, point); k.image_material(name, png_path)
    Shapes (material = object or palette name; segments/bevel/shading from style):
      k.extrude_outline(n, [(0,0),(1,0),(1,.5,0,1)], depth=.1, bevel=.01)  # (cx,cy,x,y) = curve; plane="XZ" = plate
      k.lathe(n, [(.3,0),(.4,.2),(.1,.5)], segments)                       # profile (radius, z) revolved
      k.pipe_along_curve(n, [(0,0,0),(1,0,.5),(2,0,0)], radius=.03)        # tube; subdiv, closed
      k.scallop_edge(n, length=1, height=.15, count=6, depth=.05)          # wavy-bottom trim strip
      k.panel_with_cutouts(n, (2,.1,1.5), [(0,.7,.4,.5),(.6,.7,.15)])      # (x,z,w,h) rect or (x,z,r) hole
      k.array_along_path(n, obj, [(0,0),(3,0)], count=5)                   # copies on a polyline; spacing=
      k.layered_stack(n, [{"size":.5,"height":.2,"material":"cake"},{"size":.35,"height":.15}])
    Build with applied transforms, put the origin at the bottom-center of one root object, face
    the front toward -Y, and name moving parts ('lid', 'door') for rig_basic.
    category picks the style.json poly budget: prop_small | prop | character | vehicle |
    environment. tier: "simple" (default) or "hero" (larger budget per category, see
    style_mod.DEFAULT_HERO_BUDGETS; export profiles cap hero models, mobile lower).
    parts: instead of script, an ordered {name: script section}; run in order in one shared
    namespace, each tagged with its name so one part can later be revised (model_revise part=)
    or previewed alone (model_preview only_parts=) without resending the rest.
    style: optional style name from style_list; default is the project's style.
    Review image params (review, views, render, tile, image, display_px, closeup_part, glass): see
    model_preview. Default sheet unchanged.
    Library first: a new asset needs library_find(..., for_asset=asset_id) beforehand (recorded in
    its history); if it found a close match, adapt it. base: a library file id/path (glTF/GLB,
    OBJ or FBX, CC0 or MIT), or a list of up to 12 (modular kits), imported into the scene before
    the script runs: BASE = all imported objects, BASES = {file stem: [objects]} (each file once;
    duplicate objects to reuse a piece). The script edits/assembles them (may be omitted). Base
    and license are kept in the spec and credited in CREDITS.md. library_skip: Sean's reason, only
    when he said to skip the library check or build from scratch despite a match."""
    rv = _review(review, views, render, tile, image, display_px, closeup_part, glass)
    p = _project(style, project)
    lib = _wrap(_library_gate, p, asset_id, overwrite, library_skip, based=bool(base))
    if base and overwrite and asset_id in p.load_manifest()["assets"]:
        lib["rebuild"] = True  # limits count revisions/tokens from here
    res = _wrap(m3d.model_create, p, asset_id=asset_id, script=script, seed=seed,
                tags=tags, category=category, description=description, overwrite=overwrite, parts=parts,
                rv=rv, tier=tier, base=base)
    if base:
        libuse.credits_export(p)
    return _with_image(_mark_library(p, res, lib))


@mcp.tool()
@_tracked
@_limited
def model_revise(asset_id: str, script: str | None = None, note: str = "", worker: str = "auto",
                 project: str | None = None, edits: list[dict] | None = None,
                 part: str | None = None, add_part: str | None = None,
                 remove_part: str | None = None,
                 review: str | None = None, views: list[str | dict] | None = None,
                 render: str | None = None, tile: int | None = None, image: bool = True,
                 display_px: int | None = None, closeup_part: str | None = None, glass: str | None = None,
                 tier: str | None = None) -> ImgOut:
    """New revision (same seed) from a full replacement script, or edits: [{find, replace, count?}]
    patching the stored script (each find must match exactly count times, default 1). Pass exactly
    one. Bakes, rigs and LODs applied earlier are re-applied automatically, in order.
    Part models: pass part=<name> (script/edits then change only that part), or add_part=<name>
    with its script (appended last), or remove_part=<name>. A plain script model is part "main".
    tier: "simple" (default) or "hero" (bigger poly budget); omit to keep the asset's tier.
    Review image params: see model_preview."""
    rv = _review(review, views, render, tile, image, display_px, closeup_part, glass)
    return _with_image(_wrap(m3d.model_revise, _project(project=project), asset_id, script, note,
                             worker=worker, edits=edits, part=part, add_part=add_part,
                             remove_part=remove_part, rv=rv, tier=tier))


@mcp.tool()
def part_save(asset_id: str, part: str, name: str, tags: list[str] | None = None,
              description: str = "", overwrite: bool = False, allow_unapproved: bool = False,
              project: str | None = None) -> dict:
    """Save a part (script section; "main" for plain models) of an approved model to the parts
    library of its style as `name`. allow_unapproved=true skips the approval check."""
    return _wrap(parts_lib.part_save, _project(project=project), asset_id, part, name, tags,
                 description, overwrite, allow_unapproved)


@mcp.tool()
def part_list(style: str | None = None, query: str = "", project: str | None = None) -> list:
    """Saved parts of a style (default: the project's), filtered by words in name, tags, description."""
    return _wrap(parts_lib.part_list, _project(project=project), style, query)


@mcp.tool()
def part_use(name: str, style: str | None = None, project: str | None = None) -> dict:
    """A saved part's script, ready to use as a part in model_create(parts=) or model_revise(add_part=)."""
    return _wrap(parts_lib.part_use, _project(project=project), name, style)


@mcp.tool()
@_tracked
def model_preview(asset_id: str, textured_engine: str = "eevee", size: int = 256,
                  worker: str = "auto", project: str | None = None,
                  only_parts: list[str] | None = None,
                  review: str | None = None, views: list[str | dict] | None = None,
                  render: str | None = None, tile: int | None = None, image: bool = True,
                  display_px: int | None = None, closeup_part: str | None = None, glass: str | None = None) -> ImgOut:
    """Re-render the preview sheet: turntable from 8 angles + top view in solid, wireframe and
    textured modes (+ animation strips if rigged). textured_engine: eevee (default), cycles
    (final quality; sent to a remote worker from workers.json if one is enabled), workbench.
    worker: auto | local | <worker name>. Render times are logged to renders.json.
    only_parts: render just those named parts, isolated (stored preview and check untouched).
    Review image (all 3D create/revise/preview/bake/lod/rig tools take these; default = the
    9-view sheet): review = rough (3 clay views, small) | detail (front, three_quarter, right,
    textured, larger) | closeup (+closeup_part=<part>, isolated) | in_app (one render of
    display_px, default 128). views: names front back left right three_quarter top, or
    "az=45,el=30" / {"az":45,"el":30}. render: clay | textured | wire (comma-separated for rows).
    tile: px per view. glass: ghost (default) | hide | show, for transparent materials in clay/wire
    views. image=false returns no image (check text and saved preview remain). A custom
    review is saved to previews/<id>.review.png here (stored preview kept), animation strips skipped.
    Results carry est_image_tokens = ceil(w*h/750)."""
    rv = _review(review, views, render, tile, image, display_px, closeup_part, glass)
    return _with_image(_wrap(m3d.model_preview, _project(project=project), asset_id, textured_engine, size,
                             worker, only_parts=only_parts, rv=rv))


@mcp.tool()
@_tracked
def reference_compare(reference: str, asset_id: str, tile: int = 192, image: bool = True,
                      worker: str = "auto", project: str | None = None) -> ImgOut:
    """Reference image (image asset id, or file path) beside the closest render of an asset, saved
    to previews/<id>.refcompare.png. Models: the clay view (front, right, back, left, three_quarter,
    three_quarter_left, top) with the best silhouette IoU (bbox-normalised masks); 2D: the asset
    image. Returns silhouette_iou and view. tile: px per side (48..512); image=false skips the image."""
    return _with_image(_wrap(refcompare.reference_compare, _project(project=project), reference,
                             asset_id, tile, image, worker))


@mcp.tool()
@_tracked
def model_check(asset_id: str, project: str | None = None, base: str | None = None,
                size: list[float | None] | None = None, size_tol: float = 0.02,
                ignore: list[str] | None = None) -> dict:
    """Triangles vs the style.json poly budget, size in meters, origin and up axis, flipped
    normals, non-manifold/open geometry, missing or overlapping UVs, unapplied transforms,
    texture sizes and texel density, and the exported glTF's triangle count. Also flags floating
    (untouching) objects (ignore=[object or part names] to allow), round shapes flat-shaded or with
    fewer segments than the style, base="name" (object or part): anything past its XY footprint,
    size=[w,d,h] metres (x,y,z; null skips an axis) within size_tol."""
    return _wrap(m3d.model_check, _project(project=project), asset_id, base=base, size=size,
                 size_tol=size_tol, ignore=ignore)


@mcp.tool()
@_tracked
def texture_bake(asset_id: str, maps: list[str] | None = None, size: int = 512,
                 inputs: dict | None = None, samples: int = 32, worker: str = "auto", project: str | None = None,
                 review: str | None = None, views: list[str | dict] | None = None,
                 render: str | None = None, tile: int | None = None, image: bool = True,
                 display_px: int | None = None, closeup_part: str | None = None, glass: str | None = None,
                 per_material: bool = False) -> ImgOut:
    """Bake base_color, normal, roughness and ao maps (optional: emission, kept in GLB/USDZ) with
    Cycles (GPU if available) and replace each object's materials with one baked material (AO
    wired for glTF). per_material=true: no combined atlas; one texture set (own UVs, size) per material. inputs feed image-module
    textures in first: {"<material name or *>": {"asset": "<image asset id>[:<tile name>]",
    "scale": 1.0, "pixelated": true, "tint": true}} (box-projected, multiplied with the material
    color when tint). Objects without clean UVs get a new non-overlapping UV map. worker: auto (the
    Mac render worker when it is enabled and awake, else local) | local | <worker name>.
    Review image params: see model_preview."""
    rv = _review(review, views, render, tile, image, display_px, closeup_part, glass)
    return _with_image(_wrap(m3d.texture_bake, _project(project=project), asset_id, maps, size, inputs, samples,
                             worker=worker, rv=rv, per_material=per_material))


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
    project: str | None = None,
) -> dict:
    """Render a rigged model's animation as a video asset: studio set, the model playing `action`,
    optional particles (the animation asset holding an emitter spec, e.g. snowman_spin_particles)
    and optional sound (an sfx/music/sample asset), encoded as mp4 and registered with links to
    everything it shows. The frames render on the Mac worker when it is enabled (auto), else here.
    clips: animation clip assets to link. frame_end defaults to the particle clip's length.
    Only render when the user asks for a video; it takes minutes locally."""
    return _wrap(m3dvideo.video_render, _project(project=project), asset_id, video_id, action, particles=particles,
                 sound=sound, clips=clips, frame_end=frame_end, resolution=resolution, samples=samples,
                 tags=tags, description=description, overwrite=overwrite, worker=worker)


@mcp.tool()
@_tracked
def lod_generate(asset_id: str, levels: list[float] | None = None, project: str | None = None,
                 review: str | None = None, views: list[str | dict] | None = None,
                 render: str | None = None, tile: int | None = None, image: bool = True,
                 display_px: int | None = None, closeup_part: str | None = None, glass: str | None = None) -> ImgOut:
    """Decimated LODs (ratios, default [0.5, 0.25]) exported as lod_N.glb next to the model,
    with triangle counts. Review image params: see model_preview."""
    rv = _review(review, views, render, tile, image, display_px, closeup_part, glass)
    return _with_image(_wrap(m3d.lod_generate, _project(project=project), asset_id, levels, rv=rv))


@mcp.tool()
@_tracked
def rig_basic(asset_id: str, type: str, animations: list[str] | None = None,
              part: str | None = None, open_degrees: float = 105,
              hinge_side: str = "back", project: str | None = None,
              review: str | None = None, views: list[str | dict] | None = None,
              render: str | None = None, tile: int | None = None, image: bool = True,
              display_px: int | None = None, closeup_part: str | None = None, glass: str | None = None) -> ImgOut:
    """Add a simple armature and keyframed actions (exported in the glTF).
    type: hinge (a part named lid/door, or `part`, rotates on its back edge; open/close) |
    spin (spin, idle) | biped (auto-weighted simple skeleton; idle, walk) | static (idle).
    animations overrides the default list. Review image params: see model_preview (the default
    sheet shows the animation strips; custom reviews skip them)."""
    rv = _review(review, views, render, tile, image, display_px, closeup_part, glass)
    return _with_image(_wrap(m3d.rig_basic, _project(project=project), asset_id, type, animations, part,
                             open_degrees, hinge_side, rv=rv))


@mcp.tool()
def render_times(project: str | None = None) -> dict:
    """Render-time history from renders.json, summarized per machine, engine and resolution,
    plus the configured remote workers."""
    p = _project(project=project)
    return {"summary": m3d_blender.render_summary(p),
            "workers": [{k: w.get(k) for k in ("name", "transport", "host", "enabled", "use_for")}
                        for w in _wrap(m3d_blender.load_workers, p)],
            "blender": _wrap(m3d_blender.find_blender)}


# ---- export + pull -------------------------------------------------------------------------

@mcp.tool()
def export(profile: str, asset_ids: list[str] | None = None, tag: str | None = None, project: str | None = None) -> dict:
    """Convert masters into an engine's formats under exports/<profile>/, laid out exactly as they
    go in the game project, and write kiln_EXPORT_REPORT.md listing anything still marked
    needs_review. Pass asset_ids OR tag. Profiles: godot, unity, ios_native, generic (JSON configs;
    add more in <project>/export_profiles/). Music needs a current music_render; models need a
    .blend master for FBX/USDZ."""
    return _wrap(kexport.export, _project(project=project), profile, asset_ids, tag)


@mcp.tool()
def asset_pull(profile: str, since: str | None = None, project: str | None = None) -> dict:
    """Exported files for a profile with download URLs served by Kiln (token included), sha256
    checksums and each file's target path inside the game project. since: ISO timestamp; only
    files exported after it. Starts Kiln's LAN file server on first use (port 47653, or
    KILN_SERVE_PORT). For another machine, run `kiln-pull-server` instead."""
    p = _project()  # the default project owns the file server and its token
    _project(project=project)  # unknown name -> error listing the projects
    base = _wrap(kserve.ensure_server, p)
    return _wrap(kserve.pull_payload, p, profile, since, base, project)


@mcp.tool()
def export_profiles(project: str | None = None) -> list:
    """Available export profiles (built-in and project-defined)."""
    return _wrap(kexport.list_profiles, _project(project=project))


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
