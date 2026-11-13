"""export(asset_ids | tag, profile): convert masters into an engine's formats under exports/<profile>/.

exports/<profile>/ mirrors the game project's layout: a file at exports/godot/assets/kiln/x.png
belongs at <game project>/assets/kiln/x.png. Bookkeeping files there start with 'kiln_' and are
never pulled. Profiles are JSON config files (package defaults in kiln/export/profiles/, project
overrides in <project>/export_profiles/).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PIL import Image

from .. import style as style_mod
from ..project import AssetEntry, Project
from ..util import KilnError, atomic_write_bytes, now_iso, read_json, validate_name, write_json

PKG_PROFILES = Path(__file__).resolve().parent / "profiles"
RESERVED = {"sfx", "music", "kiln"}  # exports/ subfolders used by other modules
IMAGE_TYPES = ("sprite", "ui", "tile", "background", "texture")
MANIFEST = "kiln_export_manifest.json"
REPORT_MD = "kiln_EXPORT_REPORT.md"
REPORT_JSON = "kiln_export_report.json"


# ---- profiles -------------------------------------------------------------------------------------

def profile_paths(p: Project) -> dict[str, Path]:
    out = {f.stem: f for f in sorted(PKG_PROFILES.glob("*.json"))}
    proj = p.root / "export_profiles"
    if proj.is_dir():
        out.update({f.stem: f for f in sorted(proj.glob("*.json"))})
    return out


def load_profile(p: Project, name: str) -> dict:
    paths = profile_paths(p)
    if name not in paths:
        raise KilnError(f"Unknown profile {name!r}. Available: {sorted(paths)} (add more as JSON "
                        f"in {p.rel(p.root / 'export_profiles')}/).")
    prof = read_json(paths[name])
    validate_name(prof.get("name", ""), "profile name")
    if prof["name"] != name or name in RESERVED:
        raise KilnError(f"Profile file {paths[name].name} must have name {name!r} (not one of "
                        f"{sorted(RESERVED)}).")
    for key in ("paths", "texture", "image", "animation", "model", "audio"):
        if key not in prof:
            raise KilnError(f"Profile {name!r} is missing {key!r}.")
    return prof


def list_profiles(p: Project) -> list[dict]:
    out = []
    for name, path in profile_paths(p).items():
        try:
            prof = read_json(path)
            out.append({"name": name, "engine": prof.get("engine"),
                        "description": prof.get("description"),
                        "source": "project" if path.parent.name == "export_profiles" else "built-in"})
        except (OSError, ValueError) as exc:
            out.append({"name": name, "error": str(exc)})
    return out


# ---- small helpers -------------------------------------------------------------------------------

def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _uid(*parts: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "kiln:" + ":".join(parts)).hex


def _pow2(n: int) -> int:
    return 1 << (max(1, n) - 1).bit_length()


def fit_texture(img: Image.Image, tex: dict, pixel_art: bool, notes: list[str], what: str
                ) -> Image.Image:
    """Max size (downscale), then pad to power-of-two / multiple-of-N (transparent, right/bottom).
    Padding keeps every pixel rect valid, so atlases and frame rects don't change."""
    max_size = int(tex.get("max_size", 4096))
    if max(img.size) > max_size:
        k = max_size / max(img.size)
        img = img.resize((max(1, int(img.width * k)), max(1, int(img.height * k))),
                         Image.Resampling.NEAREST if pixel_art else Image.Resampling.LANCZOS)
        notes.append(f"{what}: downscaled to {img.width}x{img.height} (max_size {max_size}); "
                     "frame rects no longer match, re-export at a smaller size")
    w, h = img.size
    if tex.get("power_of_two"):
        w, h = _pow2(w), _pow2(h)
    m = int(tex.get("multiple_of", 1) or 1)
    w, h = -(-w // m) * m, -(-h // m) * m
    if (w, h) != img.size:
        padded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        padded.paste(img, (0, 0))
        notes.append(f"{what}: padded {img.width}x{img.height} -> {w}x{h}")
        img = padded
    return img


def scale_nearest(img: Image.Image, k: int) -> Image.Image:
    return img if k == 1 else img.resize((img.width * k, img.height * k), Image.Resampling.NEAREST)


def _godot_texture_import(mipmaps: bool) -> str:
    # Godot 4 fills in uid/path/[deps] on import and keeps these params (verified on 4.7.2).
    return ("[remap]\n\nimporter=\"texture\"\ntype=\"CompressedTexture2D\"\n\n[params]\n\n"
            "compress/mode=0\n"  # Lossless: Godot's recommendation for pixel art
            f"mipmaps/generate={'true' if mipmaps else 'false'}\n"
            "process/fix_alpha_border=true\n")


def _godot_ogg_import(loop: bool, offset: float) -> str:
    return ("[remap]\n\nimporter=\"oggvorbisstr\"\ntype=\"AudioStreamOggVorbis\"\n\n[params]\n\n"
            f"loop={'true' if loop else 'false'}\nloop_offset={offset}\n")


def _godot_wav_import() -> str:
    return ("[remap]\n\nimporter=\"wav\"\ntype=\"AudioStreamWAV\"\n\n[params]\n\n"
            "edit/loop_mode=0\n")


def _spriteframes_tres(sheet_res: str, rects: list[tuple[int, int, int, int]],
                       durations_ms: list[int], fps: float, anim: str) -> str:
    base_ms = 1000.0 / fps
    out = [f'[gd_resource type="SpriteFrames" load_steps={len(rects) + 2} format=3]', "",
           f'[ext_resource type="Texture2D" path="{sheet_res}" id="1_sheet"]', ""]
    for i, (x, y, w, h) in enumerate(rects):
        out += [f'[sub_resource type="AtlasTexture" id="AtlasTexture_{i}"]',
                'atlas = ExtResource("1_sheet")', f"region = Rect2({x}, {y}, {w}, {h})", ""]
    frames = ", ".join('{\n"duration": %s,\n"texture": SubResource("AtlasTexture_%d")\n}'
                       % (round(d / base_ms, 4), i) for i, d in enumerate(durations_ms))
    out += ["[resource]", f'animations = [{{\n"frames": [{frames}],\n"loop": true,\n'
                          f'"name": &"{anim}",\n"speed": {float(fps)}\n}}]', ""]
    return "\n".join(out)


def _internal_id(guid: str, name: str) -> int:
    """Deterministic signed 64-bit id, like the ones Unity writes for sub-sprites."""
    v = int(_uid(guid, "internal", name)[:16], 16)
    return v - (1 << 64) if v >= (1 << 63) else v


def _unity_meta(guid: str, w: int, h: int, sprites: list[tuple[str, int, int, int, int]],
                ppu: int, max_size: int, mipmaps: bool) -> str:
    """TextureImporter .meta: Sprite type, Point filter, no compression; Multiple mode with rects
    when there's more than one sprite. Structure follows a Unity-written sprite sheet .meta
    (Unity-Technologies/2d-extras, TextureImporter serializedVersion 11, which newer editors
    upgrade on import). Rect y counts from the bottom of the texture."""
    mode = 2 if len(sprites) > 1 else 1
    ids = {name: _internal_id(guid, name) for name, *_ in sprites} if mode == 2 else {}
    lines = ["fileFormatVersion: 2", f"guid: {guid}", "TextureImporter:"]
    if ids:
        lines.append("  internalIDToNameTable:")
        for name, iid in ids.items():
            lines += ["  - first:", f"      213: {iid}", f"    second: {name}"]
    else:
        lines.append("  internalIDToNameTable: []")
    lines += [
        "  externalObjects: {}", "  serializedVersion: 11", "  mipmaps:",
        f"    enableMipMap: {1 if mipmaps else 0}", "    sRGBTexture: 1", "  isReadable: 0",
        "  textureFormat: 1", f"  maxTextureSize: {max_size}", "  textureSettings:",
        "    serializedVersion: 2", "    filterMode: 0", "    aniso: 1", "    mipBias: 0",
        "    wrapU: 1", "    wrapV: 1", "    wrapW: 1", "  nPOTScale: 0", "  lightmap: 0",
        "  compressionQuality: 50", f"  spriteMode: {mode}", "  spriteExtrude: 1",
        "  spriteMeshType: 0", "  alignment: 0", "  spritePivot: {x: 0.5, y: 0.5}",
        f"  spritePixelsToUnits: {ppu}", "  spriteBorder: {x: 0, y: 0, z: 0, w: 0}",
        "  spriteGenerateFallbackPhysicsShape: 1", "  alphaUsage: 1", "  alphaIsTransparency: 1",
        "  textureType: 8", "  textureShape: 1", "  platformSettings:",
        "  - serializedVersion: 3", "    buildTarget: DefaultTexturePlatform",
        f"    maxTextureSize: {max_size}", "    resizeAlgorithm: 0", "    textureFormat: -1",
        "    textureCompression: 0", "    compressionQuality: 50", "    overridden: 0",
        "  spriteSheet:", "    serializedVersion: 2"]
    if mode == 2:
        lines.append("    sprites:")
        for name, x, y, sw, sh in sprites:
            lines += ["    - serializedVersion: 2", f"      name: {name}", "      rect:",
                      "        serializedVersion: 2", f"        x: {x}", f"        y: {h - y - sh}",
                      f"        width: {sw}", f"        height: {sh}", "      alignment: 0",
                      "      pivot: {x: 0.5, y: 0.5}", "      border: {x: 0, y: 0, z: 0, w: 0}",
                      "      outline: []", "      physicsShape: []", "      tessellationDetail: 0",
                      "      bones: []", f"      spriteID: {_uid(guid, name)}",
                      f"      internalID: {ids[name]}", "      vertices: []", "      indices: ",
                      "      edges: []", "      weights: []"]
    else:
        lines.append("    sprites: []")
    lines += ["    outline: []", "    physicsShape: []", "    bones: []",
              f"    spriteID: {_uid(guid, 'sheet')}", "    internalID: 0", "    vertices: []",
              "    indices: ", "    edges: []", "    weights: []", "    secondaryTextures: []",
              "  spritePackingTag: ", "  userData: ", "  assetBundleName: ",
              "  assetBundleVariant: ", ""]
    return "\n".join(lines)


XC_INFO = {"author": "xcode", "version": 1}


def _imageset(dirpath: str, name: str, img: Image.Image, scales: list[int]) -> dict[str, bytes]:
    files, images = {}, []
    for k in scales:
        fn = f"{name}.png" if k == 1 else f"{name}@{k}x.png"
        files[f"{dirpath}/{name}.imageset/{fn}"] = _png(scale_nearest(img, k))
        images.append({"idiom": "universal", "filename": fn, "scale": f"{k}x"})
    files[f"{dirpath}/{name}.imageset/Contents.json"] = json.dumps(
        {"images": images, "info": XC_INFO}, indent=2).encode()
    return files


def find_ktx() -> str | None:
    """Khronos' `ktx` CLI: $KILN_KTX, then PATH, then where the official packages install it."""
    env = os.environ.get("KILN_KTX")
    if env and Path(env).is_file():
        return env
    exe = shutil.which("ktx")
    if exe:
        return exe
    for c in ("/usr/local/bin/ktx", "/opt/homebrew/bin/ktx", "/usr/bin/ktx",
              str(Path.home() / ".local/bin/ktx"),  # user-level install (no admin needed)
              str(Path.home() / ".local/opt/ktx-software/bin/ktx")):
        if Path(c).is_file():
            return c
    return None


def _ktx2(png_bytes: bytes, encode: str, mipmaps: bool, notes: list[str], what: str) -> bytes | None:
    exe = find_ktx()
    if not exe:
        notes.append(f"{what}: KTX2 skipped (KTX-Software's `ktx` tool isn't installed; see "
                     "docs/EXPORT.md)")
        return None
    with tempfile.TemporaryDirectory() as td:
        src, dst = Path(td) / "in.png", Path(td) / "out.ktx2"
        src.write_bytes(png_bytes)
        cmd = [exe, "create", "--format", "R8G8B8A8_SRGB", "--encode", encode]
        if mipmaps:
            cmd.append("--generate-mipmap")
        r = subprocess.run(cmd + [str(src), str(dst)], capture_output=True, text=True, timeout=300)
        if r.returncode or not dst.is_file():
            notes.append(f"{what}: KTX2 encode failed: {(r.stderr or r.stdout).strip()[-200:]}")
            return None
        return dst.read_bytes()


# ---- converters per asset type ----------------------------------------------------------------------

def _frames(p: Project, e: AssetEntry):
    from ..image.ops import load_frames

    return load_frames(p, e)


def _image_files(p: Project, e: AssetEntry, prof: dict, notes: list[str]) -> dict[str, bytes]:
    tex, img_cfg = prof["texture"], prof["image"]
    files: dict[str, bytes] = {}
    with Image.open(p.abs(e.master)) as im:
        sheet = im.convert("RGBA").copy()
    frames, durations, labels = _frames(p, e) if e.type != "texture" else ([sheet], [120], ["0"])
    d = e.dimensions
    animated = e.type in ("sprite", "ui") and d.get("frames", 1) > 1
    if e.type == "tile":
        ts = d["tile_size"]
        rects = [(t["x"], t["y"], ts, ts) for t in d["tiles"]]
        names = [f"{e.id}_{t['name']}" for t in d["tiles"]]
    elif animated:
        fw, fh = d["width"], d["height"]
        rects = [(i * fw, 0, fw, fh) for i in range(len(frames))]
        names = [f"{e.id}_{i}" for i in range(len(frames))]
    else:
        rects, names = [(0, 0, sheet.width, sheet.height)], [e.id]
    layers = []
    if e.type == "background":
        layers = [(m["name"], m["file"]) for m in d.get("layers", [])]

    fmt = img_cfg["format"]
    if fmt == "xcassets":
        cat = f"{prof['paths']['catalog']}/{prof['paths'].get('kiln_group', 'Kiln')}"
        scales = img_cfg.get("scales", [1, 2, 3])
        if animated or e.type == "tile":
            atlas = f"{cat}/{e.id}.spriteatlas"
            files[f"{atlas}/Contents.json"] = json.dumps(
                {"info": XC_INFO, "properties": {"provides-namespace": False}}, indent=2).encode()
            for fr, name in zip(frames, names):
                files.update(_imageset(atlas, name, fr, scales))
        else:
            files.update(_imageset(cat, e.id, frames[0] if e.type != "background" else sheet, scales))
            for lname, lrel in layers:
                with Image.open(p.abs(lrel)) as li:
                    files.update(_imageset(cat, f"{e.id}_{lname}", li.convert("RGBA").copy(), scales))
        files[f"{cat}/Contents.json"] = json.dumps({"info": XC_INFO}, indent=2).encode()
        if animated:  # frame order + timing travel as data next to the app's resources
            meta = {"atlas": e.id, "frames": names, "durations_ms": durations,
                    "note": "Load with SKTextureAtlas(named: \"%s\"); set filteringMode = .nearest "
                            "for pixel art." % e.id}
            files[f"{prof['paths'].get('data', 'Resources/Kiln/Data')}/{e.id}.animation.json"] = \
                json.dumps(meta, indent=2).encode()
        return files

    if fmt == "android_res":
        res = prof["paths"]["res"]
        dens = img_cfg.get("densities", {"mdpi": 1, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4})
        if animated or e.type == "tile":
            items = list(zip(names, frames))
        elif e.type == "background":
            items = [(e.id, sheet)]
            for lname, lrel in layers:
                with Image.open(p.abs(lrel)) as li:
                    items.append((f"{e.id}_{lname}", li.convert("RGBA").copy()))
        else:
            items = [(e.id, frames[0])]
        for name, img in items:
            for folder, k in dens.items():
                files[f"{res}/drawable-{folder}/{name}.png"] = _png(scale_nearest(img, int(k)))
        if animated:  # native AnimationDrawable: R.drawable.<id>_anim
            rows = "\n".join(f'    <item android:drawable="@drawable/{n}" android:duration="{d}" />'
                             for n, d in zip(names, durations))
            files[f"{res}/drawable/{e.id}_anim.xml"] = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<animation-list xmlns:android="http://schemas.android.com/apk/res/android"\n'
                f'    android:oneshot="false">\n{rows}\n</animation-list>\n').encode()
            files[f"{prof['paths']['assets']}/{e.id}.animation.json"] = json.dumps(
                {"frames": names, "durations_ms": durations,
                 "note": "Pixel art: draw with filtering off (Compose: FilterQuality.None; "
                         "Views: BitmapDrawable.setFilterBitmap(false))."}, indent=2).encode()
        return files

    base = prof["paths"].get(e.type, prof["paths"].get("sprite"))
    out_sheet = fit_texture(sheet, tex, True, notes, e.id)
    mip = bool(tex.get("mipmaps_2d"))
    sheet_rel = f"{base}/{e.id}.png"
    files[sheet_rel] = _png(out_sheet)
    for lname, lrel in layers:
        with Image.open(p.abs(lrel)) as li:
            files[f"{base}/{e.id}_{lname}.png"] = _png(fit_texture(li.convert("RGBA").copy(), tex,
                                                                   True, notes, f"{e.id}/{lname}"))
    side = img_cfg.get("sidecar")
    if side == "godot_import":
        files[sheet_rel + ".import"] = _godot_texture_import(mip).encode()
        for lname, _ in layers:
            files[f"{base}/{e.id}_{lname}.png.import"] = _godot_texture_import(mip).encode()
        if animated or e.type == "tile":
            fps = float(prof["animation"].get("fps", 10))
            durs = durations if animated else [1000 / fps] * len(rects)
            anim = "default" if animated else "tiles"
            files[f"{base}/{e.id}_frames.tres"] = _spriteframes_tres(
                f"res://{sheet_rel}", rects, durs, fps, anim).encode()
    elif side == "unity_meta":
        guid = _uid(e.id, sheet_rel)
        sprites = [(n, *r) for n, r in zip(names, rects)]
        files[sheet_rel + ".meta"] = _unity_meta(
            guid, out_sheet.width, out_sheet.height, sprites, int(img_cfg.get("pixels_per_unit", 32)),
            int(tex.get("max_size", 2048)), mip).encode()
    elif side == "atlas_json":
        atlas = {"image": f"{e.id}.png", "size": list(out_sheet.size),
                 "source_size": list(sheet.size),
                 "frames": [{"name": n, "x": r[0], "y": r[1], "w": r[2], "h": r[3],
                             **({"duration_ms": durations[i]} if animated else {})}
                            for i, (n, r) in enumerate(zip(names, rects))]}
        files[f"{base}/{e.id}.atlas.json"] = json.dumps(atlas, indent=2).encode()
    kt = prof.get("ktx2")
    if kt and kt.get("enabled"):
        data = _ktx2(files[sheet_rel], kt.get("color", "basis-lz"), kt.get("generate_mipmap", True),
                     notes, e.id)
        if data:
            files[f"{base}/{e.id}.ktx2"] = data
    return files


def _wav_to(fmt: str, wav_path: Path, notes: list[str], what: str) -> bytes:
    if fmt == "wav":
        return wav_path.read_bytes()
    if fmt == "ogg":
        x, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        buf = io.BytesIO()
        sf.write(buf, x, sr, format="OGG", subtype="VORBIS")
        return buf.getvalue()
    if fmt in ("caf", "m4a"):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / f"out.{fmt}"
            if shutil.which("afconvert"):  # macOS: Apple's own encoder
                args = (["-f", "caff", "-d", "LEI16"] if fmt == "caf"
                        else ["-f", "m4af", "-d", "aac", "-b", "192000"])
                cmd = ["afconvert", *args, str(wav_path), str(out)]
            elif shutil.which("ffmpeg"):  # Linux and elsewhere
                codec = (["-c:a", "pcm_s16le", "-f", "caf"] if fmt == "caf"
                         else ["-c:a", "aac", "-b:a", "192k", "-f", "ipod"])
                cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(wav_path),
                       *codec, str(out)]
            else:
                raise KilnError(f"{fmt.upper()} output needs afconvert (macOS) or ffmpeg "
                                "(Linux: sudo apt install ffmpeg).")
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            except OSError as exc:  # e.g. an Intel-only binary on Apple Silicon
                raise KilnError(f"{cmd[0]} can't run here ({exc.strerror}); install a native "
                                "build.") from exc
            if r.returncode or not out.is_file():
                raise KilnError(f"{cmd[0]} failed for {what}: {(r.stderr or r.stdout).strip()[-200:]}")
            return out.read_bytes()
    raise KilnError(f"Unknown audio format {fmt!r} in profile.")


def _audio_files(p: Project, e: AssetEntry, prof: dict, notes: list[str]) -> dict[str, bytes]:
    files = {}
    kind = "music" if e.type == "music" else "sfx"
    fmt = prof["audio"][kind]
    base = prof["paths"].get(kind) or f"{prof['paths']['res']}/raw"  # android: res/raw
    if e.type == "music" and e.master.endswith(".mid"):
        wav = p.abs(f"exports/music/{e.id}.wav")
        if not wav.is_file() or e.dimensions.get("rendered_revision") != e.current_revision:
            raise KilnError(f"{e.id!r} has no current render; run music_render first.")
        intro = p.abs(f"exports/music/{e.id}.intro.wav")
    else:
        wav, intro = p.abs(e.master), None
    rel = f"{base}/{e.id}.{fmt}"
    files[rel] = _wav_to(fmt, wav, notes, e.id)
    if e.type == "music":
        info = sf.info(str(wav))
        loop = {"asset_id": e.id, "file": Path(rel).name, "loop": True, "loop_start_s": 0.0,
                "loop_end_s": round(info.frames / info.samplerate, 6), "loop_start_sample": 0,
                "loop_end_sample": info.frames, "sample_rate": info.samplerate,
                "note": "The whole file is the loop; play it with looping on."}
        if intro is not None and intro.is_file():
            irel = f"{base}/{e.id}_intro.{fmt}"
            files[irel] = _wav_to(fmt, intro, notes, f"{e.id} intro")
            loop["intro_file"] = Path(irel).name
            loop["note"] += " Play intro_file once first, then the loop."
        if fmt == "m4a":
            loop["note"] += (" AAC adds encoder padding; if you hear a gap at the loop point, "
                             "use CAF/WAV for this track.")
            notes.append(f"{e.id}: AAC (.m4a) loops may not be sample-exact (encoder padding)")
        meta = prof["audio"].get("loop_metadata")
        if meta == "godot_import" and fmt == "ogg":
            files[rel + ".import"] = _godot_ogg_import(True, 0.0).encode()
            if "intro_file" in loop:
                files[f"{base}/{loop['intro_file']}.import"] = _godot_ogg_import(False, 0.0).encode()
        else:  # res/raw only takes plain resource files, so loop data goes to assets
            meta_dir = prof["paths"].get("assets", base)
            files[f"{meta_dir}/{e.id}.loop.json"] = json.dumps(loop, indent=2).encode()
    elif fmt == "wav" and prof["audio"].get("loop_metadata") == "godot_import":
        files[rel + ".import"] = _godot_wav_import().encode()
    return files


def _hero_budget_note(p: Project, e: AssetEntry, prof: dict, notes: list[str]) -> None:
    """Warn when a hero model is over the profile's hero budget for its category."""
    try:
        tier = read_json(p.abs(e.source_spec)).get("tier", "simple")
    except (OSError, ValueError, KeyError):
        return
    tris = (e.dimensions or {}).get("tris")
    cap = (prof["model"].get("hero_budgets") or {}).get(e.category)
    if tier == "hero" and tris and cap and tris > cap:
        notes.append(f"{e.id}: hero model has {tris} triangles, over the {prof['name']} hero budget "
                     f"of {cap} ({e.category}); make a LOD or slim it down.")


def _model_files(p: Project, e: AssetEntry, prof: dict, notes: list[str]) -> dict[str, bytes]:
    files = {}
    base = prof["paths"].get("model") or f"{prof['paths']['assets']}/models"
    fmts = prof["model"]["formats"]
    _hero_budget_note(p, e, prof, notes)
    glb = next((r for r in e.parts if r.endswith(f"/{e.id}.glb")), None)
    if e.master.endswith((".glb", ".gltf")) and not glb:
        glb = e.master
    need_blender = [f for f in fmts if f in ("fbx", "usdz")]
    if "glb" in fmts:
        if not glb:
            raise KilnError(f"{e.id!r} has no glTF; rebuild it with model_create.")
        files[f"{base}/{e.id}.glb"] = p.abs(glb).read_bytes()
    if need_blender:
        if not e.master.endswith(".blend"):
            raise KilnError(f"{e.id!r} has no .blend master, so it can't be converted to "
                            f"{need_blender}.")
        from ..model3d import blender

        job_dir = blender.new_job_dir()
        try:
            shutil.copy2(p.abs(e.master), job_dir / "input.blend")
            st = p.load_style()
            write_json(job_dir / "job.json", {
                "mode": "open", "blend_in": "input.blend", "seed": e.seed or 0,
                "palette": style_mod.palette_3d(st), "style3d": style_mod.style_3d(st),
                "up_axis": style_mod.style_3d(st).get("up_axis", "Y"),
                "export": {f: f"model.{f}" for f in need_blender}})
            res = blender.run_job(p, job_dir)
            for f in need_blender:
                out = job_dir / "out" / f"model.{f}"
                if not out.is_file():
                    raise KilnError(f"Blender didn't write {f} for {e.id}: {res.get('log')}")
                files[f"{base}/{e.id}.{f}"] = out.read_bytes()
            for extra in sorted((job_dir / "out").glob("model_*.usdz")):  # one per animation
                files[f"{base}/{e.id}{extra.name[len('model'):]}"] = extra.read_bytes()
            for m in dict.fromkeys(res.get("log", [])):
                if "export" in m.lower():
                    notes.append(f"{e.id}: {m}")
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)
    return files


# ---- export ---------------------------------------------------------------------------------------

def export(p: Project, profile: str, asset_ids: list[str] | None = None,
           tag: str | None = None) -> dict[str, Any]:
    prof = load_profile(p, profile)
    if bool(asset_ids) == bool(tag):
        raise KilnError("Pass exactly one of asset_ids or tag.")
    entries = p.list_assets(f"tag:{tag}") if tag else [p.get(a) for a in asset_ids or []]
    if not entries:
        raise KilnError(f"No assets tagged {tag!r}.")
    root = p.root / "exports" / profile
    root.mkdir(parents=True, exist_ok=True)
    mpath = root / MANIFEST
    manifest = read_json(mpath) if mpath.is_file() else {"profile": profile, "assets": {}}
    results, skipped, notes = [], [], []
    for e in entries:
        if e.type == "sample":
            skipped.append({"asset_id": e.id, "reason": "samples are source material; export the "
                                                        "sfx made from them"})
            continue
        try:
            if e.type in IMAGE_TYPES:
                files = _image_files(p, e, prof, notes)
            elif e.type in ("sfx", "music"):
                files = _audio_files(p, e, prof, notes)
            elif e.type == "model":
                files = _model_files(p, e, prof, notes)
            elif e.type == "animation" and e.category == "rig_2d":
                from .. import rig2d

                files = rig2d.export_files(p, e, prof, notes)
            else:
                skipped.append({"asset_id": e.id, "reason": f"type {e.type} not exportable"})
                continue
        except KilnError as exc:
            skipped.append({"asset_id": e.id, "reason": str(exc)})
            continue
        old = manifest["assets"].get(e.id, {}).get("files", [])
        for f in old:  # drop files from this asset's previous export that are gone now
            if f["target"] not in files:
                (root / f["target"]).unlink(missing_ok=True)
        recs = []
        for target, data in sorted(files.items()):
            if target.split("/")[0].startswith("kiln_") or ".." in Path(target).parts:
                raise KilnError(f"Bad export path {target!r}.")
            atomic_write_bytes(root / target, data)
            recs.append({"target": target, "sha256": hashlib.sha256(data).hexdigest(),
                         "bytes": len(data)})
        manifest["assets"][e.id] = {"revision": e.current_revision, "type": e.type,
                                    "exported_at": datetime.now(timezone.utc).isoformat(
                                        timespec="microseconds"), "epoch": time.time(),
                                    "needs_review": e.needs_review, "files": recs}
        results.append({"asset_id": e.id, "type": e.type, "revision": e.current_revision,
                        "files": [r["target"] for r in recs], "needs_review": e.needs_review})
    manifest["updated"] = now_iso()
    write_json(mpath, manifest)
    report = _write_report(p, prof, root, manifest, results, skipped, notes)
    return {"profile": profile, "exported": results, "skipped": skipped, "notes": notes,
            "needs_review": report["needs_review"], "report": p.rel(root / REPORT_MD),
            "export_dir": p.rel(root)}


def _write_report(p: Project, prof: dict, root: Path, manifest: dict, results: list,
                  skipped: list, notes: list) -> dict:
    assets = p.load_manifest()["assets"]
    exported_ids = list(manifest["assets"])
    nr = [aid for aid in exported_ids if assets.get(aid, {}).get("needs_review")]
    lines = [f"# Kiln export report: {prof['name']}", "", f"_{now_iso()}_  |  {prof.get('engine')}",
             "", f"Copy into: {prof.get('project_root')}", ""]
    lines += ["## Still marked needs_review", ""]
    lines += [f"- `{a}` (r{assets[a]['current_revision']:03d}, {assets[a]['type']})" for a in nr] or \
             ["- nothing: every exported asset has been reviewed"]
    lines += ["", "## This export", ""]
    for r in results:
        lines.append(f"- `{r['asset_id']}` r{r['revision']:03d} ({r['type']}): {len(r['files'])} files")
    if skipped:
        lines += ["", "## Skipped", ""] + [f"- `{s['asset_id']}`: {s['reason']}" for s in skipped]
    if notes:
        lines += ["", "## Notes", ""] + [f"- {n}" for n in notes]
    lines += ["", "## Everything in this export folder", ""]
    for aid, a in sorted(manifest["assets"].items()):
        lines.append(f"- `{aid}` r{a['revision']:03d}, exported {a['exported_at']}")
        lines += [f"  - {f['target']}" for f in a["files"]]
    atomic_write_bytes(root / REPORT_MD, ("\n".join(lines) + "\n").encode())
    rep = {"profile": prof["name"], "generated": now_iso(), "needs_review": nr,
           "this_export": results, "skipped": skipped, "notes": notes}
    write_json(root / REPORT_JSON, rep)
    return rep


# ---- pull listing --------------------------------------------------------------------------------

def pull_list(p: Project, profile: str, since: str | None = None) -> list[dict]:
    load_profile(p, profile)
    mpath = p.root / "exports" / profile / MANIFEST
    if not mpath.is_file():
        raise KilnError(f"Nothing exported for {profile!r} yet; run export first.")
    manifest = read_json(mpath)
    cutoff = None
    if since:
        try:
            dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError as exc:
            raise KilnError(f"since must be an ISO timestamp, got {since!r}.") from exc
        cutoff = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    out = []
    for aid, a in sorted(manifest["assets"].items()):
        exported = datetime.fromisoformat(a["exported_at"]).timestamp()
        if cutoff is not None and exported <= cutoff:
            continue
        for f in a["files"]:
            out.append({**f, "asset_id": aid, "revision": a["revision"],
                        "exported_at": a["exported_at"], "needs_review": a.get("needs_review")})
    return out
