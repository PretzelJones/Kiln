"""library_use (reference or import) and credits_export."""

from __future__ import annotations

import io
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from .. import style as style_mod
from ..project import Project
from ..util import KilnError, atomic_write_bytes, now_iso, validate_name, write_json
from .library import Library, _font, _png

IMPORT_TYPES = {"sprite": "sprite", "vector": "sprite", "tile": "tile", "ui": "ui",
                "background": "background", "texture": "texture", "sfx": "sfx",
                "music": "music", "model": "model"}


ALLOWED_LICENSES = ("CC0-1.0", "Public-Domain", "MIT")
LICENSE_URLS = {"CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
                "Public-Domain": "public domain",
                "MIT": "https://opensource.org/license/mit"}


MIT_TEXT = """Permission is hereby granted, free of charge, to any person obtaining a copy of this
software and associated documentation files (the "Software"), to deal in the Software without
restriction, including without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE."""


def library_use(p: Project, file: str, asset_id: str, mode: str, tile_size: int | None = None,
                as_type: str | None = None, overwrite: bool = False,
                tags: list[str] | None = None, description: str = "") -> dict[str, Any]:
    lib = Library(p)
    rec = lib.lookup(file)
    idx = lib.load_index()
    pack = idx["packs"][rec["pack"]]
    if pack.get("license") not in ALLOWED_LICENSES:
        raise KilnError(f"Pack {rec['pack']!r} is not verified CC0, public domain or MIT.")
    validate_name(asset_id, "asset id")
    if mode == "reference":
        idx.setdefault("references", []).append(
            {"asset_id": asset_id, "file": rec["id"], "at": now_iso()})
        write_json(lib.index_path, idx)
        out = {"mode": "reference", "asset_id": asset_id, "file": rec["file"], "type": rec["type"],
               **{k: rec[k] for k in ("width", "height", "colors", "palette", "duration_s")
                  if k in rec},
               "rule": "Style inspiration only. Generate an original asset; don't copy pixels or "
                       "audio. Nothing was added to assets.json."}
        if rec["type"] in ("sprite", "tile", "ui", "background", "texture"):
            from ..image.preview import preview_sheet

            with Image.open(p.abs(rec["file"])) as im:
                out["_png"] = _png(preview_sheet([im.convert("RGBA")], f"reference: {rec['id']}"))
        return out
    if mode != "import":
        raise KilnError("mode must be 'reference' or 'import'.")

    a_type = as_type or IMPORT_TYPES.get(rec["type"])
    if a_type is None or a_type not in IMPORT_TYPES.values():
        raise KilnError(f"Can't import a {rec['type']} file.")
    if asset_id in p.load_manifest()["assets"] and not overwrite:
        raise KilnError(f"Asset {asset_id!r} already exists; pick another id or overwrite=true.")
    src = p.abs(rec["file"])
    commit_sha = pack.get("commit")
    rel_in_pack = rec["id"].split("/", 1)[1]
    src_url = (f"{pack['source_url']}/blob/{commit_sha}/{rel_in_pack}"
               if pack.get("source_url", "").startswith("https://github.com/") and commit_sha
               else pack.get("source_url"))
    spec = {"kind": "library_import", "pack": rec["pack"], "file": rel_in_pack,
            "library_id": rec["id"], "source_url": src_url, "pack_url": pack.get("source_url"),
            "commit": commit_sha, "author": pack.get("author"), "license": pack["license"],
            "license_evidence": pack.get("license_evidence"),
            "license_notice": pack.get("license_notice", []), "imported_at": now_iso(),
            "note": "imported from library"}
    meta = dict(tags=sorted(set(tags or []) | {"library", rec["pack"]}),
                category=rec["type"], description=description or f"{Path(rel_in_pack).name} "
                f"from {rec['pack']}", license=pack["license"], source_url=src_url or "",
                notes=f"{pack['license']} import from {rec['pack']} "
                      f"({pack.get('author') or 'unknown'})")
    if a_type in ("sfx", "music"):
        out = _import_audio(p, rec, src, asset_id, a_type, spec, meta, overwrite)
    elif a_type == "model":
        out = _import_model(p, rec, src, asset_id, spec, meta, overwrite)
    else:
        out = _import_image(p, rec, src, asset_id, a_type, spec, meta, overwrite, tile_size)
    out["credits"] = credits_export(p)["path"]  # license + attribution logged on every import
    return out


def _result(e, extra=None) -> dict:
    return {"mode": "import", "asset_id": e.id, "type": e.type, "revision": e.current_revision,
            "master": e.master, "preview": e.preview, "license": e.license,
            "source_url": e.source_url, **(extra or {})}


def _import_image(p, rec, src, asset_id, a_type, spec, meta, overwrite, tile_size):
    from ..image import preview as ip
    from ..image.render import png_bytes

    if src.suffix.lower() == ".svg":
        from ..image.render import render_svg

        img = render_svg(src.read_text(), None, None).frames[0]
    else:
        with Image.open(src) as im:
            img = im.convert("RGBA").copy()
    dims: dict[str, Any] = {"width": img.width, "height": img.height}
    if a_type == "tile" and tile_size:
        if img.width % tile_size or img.height % tile_size:
            raise KilnError(f"Image {img.width}x{img.height} isn't a grid of {tile_size}px tiles.")
        cols, rows = img.width // tile_size, img.height // tile_size
        tiles, frames, labels = [], [], []
        for r in range(rows):
            for c in range(cols):
                cell = img.crop((c * tile_size, r * tile_size, (c + 1) * tile_size,
                                 (r + 1) * tile_size))
                if cell.getbbox() is None:
                    continue  # empty cell
                name = f"tile_{r}_{c}"
                tiles.append({"name": name, "index": len(tiles), "x": c * tile_size,
                              "y": r * tile_size})
                frames.append(cell)
                labels.append(name)
        dims.update(tile_size=tile_size, columns=cols, rows=rows, count=len(tiles), tiles=tiles)
        sheet = ip.tileset_sheet(list(zip(labels, frames))[:16])
    elif a_type == "tile":
        dims.update(tile_size=img.width if img.width == img.height else None, columns=1, rows=1,
                    count=1, tiles=[{"name": "tile_0", "index": 0, "x": 0, "y": 0}])
        if img.width != img.height:
            raise KilnError("Non-square tile image: pass tile_size to split it into tiles.")
        sheet = ip.tileset_sheet([("tile_0", img)])
    else:
        dims.update(frames=1, durations_ms=[120], layout="horizontal_strip")
        sheet = ip.preview_sheet([img], asset_id)
    e = p.commit_generation(asset_id=asset_id, type=a_type, spec=spec, master=png_bytes(img),
                            master_ext=".png", preview=png_bytes(sheet), preview_ext=".png",
                            overwrite=overwrite, needs_review=True, dimensions=dims,
                            parts={f"original{src.suffix.lower()}": src.read_bytes()},
                            revision_note="imported from library", **meta)
    return _result(e, {"dimensions": {k: v for k, v in dims.items() if k != "tiles"}})


def _import_audio(p, rec, src, asset_id, a_type, spec, meta, overwrite):
    import soundfile as sf

    from ..audio import analyze, dsp
    from ..audio import master as am

    style_audio = style_mod.audio_style(p.load_style())
    sr = int(style_audio.get("sample_rate", 44100))
    x, sr_in = sf.read(str(src), dtype="float64", always_2d=True)
    x = dsp.resample(x, sr_in, sr)
    if a_type == "sfx":
        y, info = am.master(x, sr, style_audio, {"trim": False, "fade_ms": 2})
    else:
        target = float(style_audio.get("music_loudness_target_lufs", -20.0))
        y, info = am.master(x, sr, {**style_audio, "loudness_target_lufs": target},
                            {"trim": False, "fade_ms": 0})
    spec["mastering"] = info
    pcm = am.to_pcm16(y, 0)
    pcm = pcm[:, 0] if pcm.shape[1] == 1 else pcm
    m = analyze.metrics(pcm, sr)
    png = analyze.plot(pcm, sr, asset_id, m)
    e = p.commit_generation(asset_id=asset_id, type=a_type, spec=spec,
                            master=am.wav_bytes(pcm, sr), master_ext=".wav", preview=png,
                            preview_ext=".png", overwrite=overwrite, needs_review=True,
                            parts={f"original{src.suffix.lower()}": src.read_bytes()},
                            dimensions={"duration_s": m["duration_s"], "sample_rate": sr,
                                        "channels": m["channels"], "lufs": m["lufs"],
                                        "peak_dbfs": m["peak_dbfs"]},
                            revision_note="imported from library", **meta)
    ogg = f"exports/{'sfx' if a_type == 'sfx' else 'music'}/{asset_id}.ogg"
    atomic_write_bytes(p.abs(ogg), am.ogg_bytes(pcm, sr))
    return _result(e, {"ogg": ogg, "metrics": m, "mastering": info})


def _import_model(p, rec, src, asset_id, spec, meta, overwrite):
    parts = {}
    for sib in src.parent.iterdir():  # .mtl / .bin / textures sharing the stem travel along
        if sib != src and sib.stem == src.stem and sib.suffix.lower() in (".mtl", ".bin", ".png"):
            parts[f"{sib.stem.lower().replace('-', '_')}{sib.suffix.lower()}"] = sib.read_bytes()
    card = Image.new("RGBA", (420, 120), (30, 30, 40, 255))
    d = ImageDraw.Draw(card)
    d.text((12, 12), f"{asset_id}  (3D model, no render preview yet)", fill=(235, 235, 235, 255),
           font=_font(13))
    d.text((12, 40), f"{src.name}  {src.stat().st_size // 1024} KB", fill=(200, 200, 210, 255),
           font=_font(11))
    d.text((12, 62), f"{rec['pack']}  {spec['license']}", fill=(160, 160, 170, 255), font=_font(11))
    e = p.commit_generation(asset_id=asset_id, type="model", spec=spec, master=src.read_bytes(),
                            master_ext=src.suffix.lower(), preview=_png(card), preview_ext=".png",
                            overwrite=overwrite, needs_review=True, parts=parts or None,
                            dimensions={"format": src.suffix.lower().lstrip("."),
                                        "bytes": src.stat().st_size},
                            revision_note="imported from library", **meta)
    return _result(e)


# ---- credits ------------------------------------------------------------------------------------

def credits_export(p: Project) -> dict[str, Any]:
    assets = p.load_manifest()["assets"]
    packs: dict[str, dict] = {}
    samples: list[dict] = []
    music_rendered = False
    for aid, d in sorted(assets.items()):
        spec_path = p.abs(d.get("source_spec", ""))
        spec = json.loads(spec_path.read_text()) if d.get("source_spec") and spec_path.is_file() else {}
        srcs = [spec] if spec.get("kind") == "library_import" else spec.get("base") or []
        for src in (srcs if isinstance(srcs, list) else [srcs]):
            if not (isinstance(src, dict) and src.get("pack")):
                continue
            pk = packs.setdefault(src["pack"], {"author": src.get("author"),
                                                "url": src.get("pack_url"),
                                                "license": src.get("license"),
                                                "notice": src.get("license_notice") or [],
                                                "commit": src.get("commit"), "assets": []})
            pk["assets"].append((aid, src.get("file") + ("" if src is spec else " (adapted)")))
        if d.get("type") == "sample" or spec.get("kind") == "sample_process":
            samples.append({"id": aid, "license": d.get("license"), "url": d.get("source_url")})
        if d.get("type") == "music" and d.get("dimensions", {}).get("soundfont"):
            music_rendered = True
    refs = Library(p).load_index().get("references", [])
    lines = [f"# Credits", "", f"_Generated by Kiln on {now_iso()}._", ""]
    if any(pk["license"] == "MIT" for pk in packs.values()):
        lines += ["Third-party assets below are CC0, public domain or MIT. MIT packs require "
                  "keeping their copyright and license notice, reproduced below.", ""]
    elif all(x["license"] in ("CC0-1.0", "Public-Domain") for x in samples):
        lines += ["All third-party assets below are CC0 (public domain dedication) or public domain. "
                  "Credit isn't legally required; it's given anyway.", ""]
    else:
        lines += ["Third-party assets below; imported samples list the license and source as entered "
                  "(some may be unspecified).", ""]
    if packs:
        lines += ["## Asset packs", ""]
        for name, pk in sorted(packs.items()):
            lines.append(f"### {name}")
            lines.append(f"- Author: {pk['author'] or 'unknown'}")
            if pk["url"]:
                lines.append(f"- Source: {pk['url']}" + (f" (commit {pk['commit'][:12]})"
                                                         if pk.get("commit") else ""))
            lines.append(f"- License: {pk['license']} ({LICENSE_URLS.get(pk['license'], 'see pack')})")
            if pk["license"] == "MIT":
                for n in pk["notice"] or [f"Copyright (c) {pk['author'] or 'the pack author'}"]:
                    lines.append(f"- Notice: {n}")
                lines += ["", "```", MIT_TEXT, "```"]
            lines.append("- Used in this game: " + ", ".join(f"`{a}` ({f})" for a, f in pk["assets"]))
            lines.append("")
    if samples:
        lines += ["## Samples", ""]
        for s in samples:
            lines.append(f"- `{s['id']}`: {s['license']}, {s['url'] or 'source unknown'}")
        lines.append("")
    if music_rendered:
        lines += ["## Music rendering", "",
                  "Music rendered with the MuseScore_General SoundFont (MIT): FluidR3 by Frank Wen, "
                  "FluidR3Mono by Michael Cowgill, adaptation by S. Christian Collins.", ""]
    if refs:
        used = sorted({r["file"].split("/")[0] for r in refs})
        lines += ["## Style references (not included in the game)", "",
                  "These packs were looked at for inspiration only: " + ", ".join(used) + ".", ""]
    if not (packs or samples or music_rendered):
        lines += ["No third-party assets are used yet.", ""]
    text = "\n".join(lines)
    atomic_write_bytes(p.abs("CREDITS.md"), text.encode())
    return {"path": "CREDITS.md", "packs": sorted(packs), "samples": len(samples),
            "music_soundfont_credit": music_rendered}
