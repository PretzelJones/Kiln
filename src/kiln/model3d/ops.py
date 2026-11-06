"""3D model tools: create/revise from bpy scripts, preview sheets, checks, bake, LODs, rigs."""

from __future__ import annotations

import io
import json
import random
import shutil
import struct
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from ..project import AssetEntry, Project
from ..util import KilnError, atomic_write_bytes, validate_name, write_json
from . import blender

MAPS = ("base_color", "normal", "roughness", "ao")
RIG_TYPES = ("hinge", "spin", "biped", "static")


# ---- helpers -------------------------------------------------------------------------------------

def _style(p: Project) -> dict:
    return p.load_style()


def _seed(seed):
    return seed if isinstance(seed, int) and not isinstance(seed, bool) else random.randrange(2**31)


def _entry(p: Project, asset_id: str) -> AssetEntry:
    e = p.get(asset_id)
    if e.type != "model" or not e.master.endswith(".blend"):
        raise KilnError(f"{asset_id!r} is not a Blender-built model (type {e.type}, master "
                        f"{Path(e.master).name}).")
    return e


def _spec(p: Project, e: AssetEntry) -> dict:
    return json.loads(p.abs(e.source_spec).read_text())


def _base_job(p: Project, category: str, seed: int) -> dict:
    st = _style(p)
    return {"seed": seed, "category": category, "palette": st["palette"]["colors"],
            "style3d": st["3d"], "up_axis": st["3d"].get("up_axis", "Y")}


def _preview_cfg(textured_engine="eevee", size=256):
    if textured_engine not in ("eevee", "cycles", "workbench"):
        raise KilnError("textured_engine must be eevee, cycles or workbench.")
    if not 64 <= int(size) <= 1024:
        raise KilnError("size must be 64..1024.")
    return {"modes": ["solid", "wireframe", "textured"], "textured_engine": textured_engine,
            "size": int(size)}


def glb_info(data: bytes) -> dict:
    """Read a .glb's JSON chunk: counts of meshes, nodes, skins, animations, triangles."""
    if len(data) < 20 or data[:4] != b"glTF":
        return {"valid": False}
    clen, ctype = struct.unpack_from("<I4s", data, 12)
    if ctype != b"JSON":
        return {"valid": False}
    g = json.loads(data[20:20 + clen])
    tris = 0
    for m in g.get("meshes", []):
        for prim in m.get("primitives", []):
            if prim.get("mode", 4) != 4:
                continue
            idx = prim.get("indices")
            acc = g["accessors"][idx if idx is not None else prim["attributes"]["POSITION"]]
            tris += acc["count"] // 3
    return {"valid": True, "bytes": len(data), "meshes": len(g.get("meshes", [])),
            "nodes": len(g.get("nodes", [])), "materials": len(g.get("materials", [])),
            "images": len(g.get("images", [])), "skins": len(g.get("skins", [])),
            "animations": [a.get("name") for a in g.get("animations", [])],
            "triangles": tris, "generator": g.get("asset", {}).get("generator")}


def _font(size=12):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def review_sheet(job_dir: Path, res: dict, title: str) -> bytes:
    """The image returned inline to the agent: header, textured turntable and animation strips at
    a smaller tile (about a third of the full sheet's pixels, so far fewer tokens). The full sheet
    with solid and wireframe rows is still saved as the asset's preview."""
    modes = ["textured"] if "textured" in res["preview"]["frames"] else None
    return contact_sheet(job_dir, res, title, tile=104, modes=modes)


def contact_sheet(job_dir: Path, res: dict, title: str, tile: int = 160,
                  modes: list[str] | None = None) -> bytes:
    pv = res["preview"]
    chk = res.get("check") or {}
    rows = [(m, [job_dir / f for f in pv["frames"][m]]) for m in pv["frames"]
            if modes is None or m in modes]
    anims = [(f"anim: {name}", [(job_dir / f, fr) for f, fr in files])
             for name, files in pv.get("animation", {}).items()]
    labels = ["front", "front-right", "right", "back-right", "back", "back-left", "left",
              "front-left", "top"]
    pad, lab_w, head = 6, 90, 74
    cols = 9
    W = lab_w + cols * (tile + pad) + pad
    H = head + (len(rows) + len(anims)) * (tile + pad + 14) + pad
    sheet = Image.new("RGB", (W, H), (44, 44, 52))
    d = ImageDraw.Draw(sheet)
    d.text((pad, 4), title, fill=(240, 240, 240), font=_font(14))
    dims = chk.get("dimensions_m")
    line2 = (f"tris {chk.get('tris')} / budget {chk.get('budget')} ({chk.get('category')})   "
             f"size {' x '.join(f'{v:.2f}' for v in dims)} m (x, y, z)" if dims else "")
    d.text((pad, 24), line2, fill=(200, 200, 210), font=_font(12))
    times = "   ".join(f"{m}: {t['engine'].replace('BLENDER_', '').lower()} "
                       f"{t['seconds']:.2f}s/{t['frames']}f" for m, t in pv["times"].items())
    d.text((pad, 40), times, fill=(170, 170, 180), font=_font(11))
    status = (f"check: {'OK' if chk.get('ok') else 'ISSUES'}  {len(chk.get('issues', []))} issues, "
              f"{len(chk.get('warnings', []))} warnings" if chk else "")
    d.text((pad, 55), status, fill=(120, 220, 140) if chk.get("ok") else (255, 200, 80), font=_font(11))
    bg = Image.new("RGBA", (tile, tile), (92, 94, 102, 255))
    y = head
    for name, files in rows:
        d.text((pad, y + tile // 2 - 6), name, fill=(235, 235, 235), font=_font(12))
        for i, f in enumerate(files):
            x = lab_w + i * (tile + pad)
            with Image.open(f) as im:
                im = im.convert("RGBA").resize((tile, tile), Image.Resampling.LANCZOS)
            sheet.paste(Image.alpha_composite(bg, im).convert("RGB"), (x, y))
            d.text((x + 2, y + tile + 1), labels[i] if i < len(labels) else str(i),
                   fill=(170, 170, 180), font=_font(10))
        y += tile + pad + 14
    for name, files in anims:
        d.text((pad, y + tile // 2 - 6), name, fill=(235, 235, 235), font=_font(11))
        for i, (f, fr) in enumerate(files):
            x = lab_w + i * (tile + pad)
            with Image.open(f) as im:
                im = im.convert("RGBA").resize((tile, tile), Image.Resampling.LANCZOS)
            sheet.paste(Image.alpha_composite(bg, im).convert("RGB"), (x, y))
            d.text((x + 2, y + tile + 1), f"frame {fr}", fill=(170, 170, 180), font=_font(10))
        y += tile + pad + 14
    buf = io.BytesIO()
    sheet.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _image_input(p: Project, ref: str, job_dir: Path, n: int) -> str:
    """'asset_id' or 'tileset_id:tile_name' -> PNG copied into the job dir."""
    aid, _, tile = ref.partition(":")
    e = p.get(aid)
    if e.type not in ("sprite", "tile", "ui", "background", "texture"):
        raise KilnError(f"Texture input {aid!r} is a {e.type}; use an image asset.")
    rel = f"inputs/tex_{n}.png"
    (job_dir / "inputs").mkdir(exist_ok=True)
    with Image.open(p.abs(e.master)) as im:
        im = im.convert("RGBA")
        if tile:
            t = next((t for t in e.dimensions.get("tiles", []) if t["name"] == tile), None)
            if t is None:
                raise KilnError(f"{aid!r} has no tile {tile!r}.")
            ts = e.dimensions["tile_size"]
            im = im.crop((t["x"], t["y"], t["x"] + ts, t["y"] + ts))
        elif e.type in ("sprite", "ui") and e.dimensions.get("frames", 1) > 1:
            im = im.crop((0, 0, e.dimensions["width"], e.dimensions["height"]))
        im.save(job_dir / rel)
    return rel


def _ops_job(p: Project, job: dict, job_dir: Path, ops: list[dict]) -> None:
    """Translate the asset's op history into runner settings (last of each kind wins)."""
    last: dict[str, dict] = {}
    for op in ops:
        last[op["op"]] = op
    order = [o["op"] for o in ops if last.get(o["op"]) is o]
    job["ops"] = order
    for name in order:
        op = last[name]
        if name == "bake":
            inputs = {}
            for i, (mname, inp) in enumerate((op.get("inputs") or {}).items()):
                inputs[mname] = {**inp, "path": _image_input(p, inp["asset"], job_dir, i)}
            job["bake"] = {"maps": op["maps"], "size": op["size"], "samples": op.get("samples", 32),
                           "inputs": inputs}
        elif name == "lod":
            job["lod"] = {"levels": op["levels"]}
        elif name == "rig":
            job["rig"] = {k: v for k, v in op.items() if k != "op"}


def _run(p: Project, job: dict, job_dir: Path, worker: dict | None = None) -> dict:
    write_json(job_dir / "job.json", job)
    return blender.run_job(p, job_dir, worker)


def _commit(p: Project, *, asset_id: str, res: dict, job_dir: Path, spec: dict, meta: dict,
            overwrite: bool, note: str, seed: int, keep_parts: dict[str, bytes] | None = None
            ) -> dict[str, Any]:
    out = job_dir / "out"
    glb = (out / "model.glb").read_bytes()
    parts = dict(keep_parts or {})
    parts[f"{asset_id}.glb"] = glb
    for name, b in (res.get("bake") or {}).get("objects", {}).items():
        for fn in b["maps"].values():
            parts[fn] = (out / fn).read_bytes()
    for lv in (res.get("lod") or {}).get("levels", []):
        parts[lv["file"]] = (out / lv["file"]).read_bytes()
    sheet = contact_sheet(job_dir, res, f"{asset_id}  ({note})")
    chk = res.get("check", {})
    gi = glb_info(glb)
    dims = {"tris": chk.get("tris"), "budget": chk.get("budget"),
            "dimensions_m": chk.get("dimensions_m"), "check_ok": chk.get("ok"),
            "issues": len(chk.get("issues", [])), "warnings": len(chk.get("warnings", [])),
            "actions": chk.get("actions", []), "glb": gi, "blender": res.get("blender"),
            "lods": (res.get("lod") or {}).get("levels")}
    e = p.commit_generation(
        asset_id=asset_id, type="model", spec=spec, master=(out / "model.blend").read_bytes(),
        master_ext=".blend", preview=sheet, preview_ext=".png", seed=seed, overwrite=overwrite,
        parts=parts, revision_note=note, needs_review=True, dimensions=dims, **meta)
    timings = blender.log_renders(p, asset_id, res, note)
    return {"asset_id": e.id, "revision": e.current_revision, "master": e.master,
            "glb": f"{p.rel(p.parts_dir('model', e.id))}/{e.id}.glb", "preview": e.preview,
            "check": _brief_check(chk), "glb_info": _brief_glb(gi),
            "render_times": _times(res, timings), "worker": res.get("worker"),
            "_png": review_sheet(job_dir, res, f"{asset_id}  ({note})"),
            "full_sheet": "the preview file has solid, wireframe and textured rows; open it only "
                          "when the textured views aren't enough",
            **({"warnings_run": res["warnings"]} if res.get("warnings") else {}),
            **({"log": res["log"]} if res.get("log") else {})}


def _times(res: dict, entries: list[dict]) -> dict:
    """Short timing summary for tool replies; render_times() and renders.json keep the detail."""
    return {"machine": res.get("machine", {}).get("host"), "job_wall_s": res.get("wall_s"),
            "passes": [{k: e[k] for k in ("pass", "engine", "frames", "seconds") if k in e}
                       for e in entries]}


CHECK_BRIEF = ("ok", "issues", "warnings", "tris", "budget", "category", "dimensions_m", "origin", "actions")
GLB_BRIEF = ("valid", "bytes", "triangles", "materials", "images", "skins", "animations")


def _brief_check(chk: dict) -> dict:
    """Tool replies carry the verdict, not the per-object report (model_check has the full one)."""
    return {k: chk[k] for k in CHECK_BRIEF if k in chk}


def _brief_glb(gi: dict) -> dict:
    return {k: gi[k] for k in GLB_BRIEF if k in gi}


def _parts_bytes(p: Project, e: AssetEntry, keep=lambda name: True) -> dict[str, bytes]:
    return {Path(r).name: p.abs(r).read_bytes() for r in e.parts if keep(Path(r).name)}


def _meta(e: AssetEntry) -> dict:
    return dict(tags=e.tags, category=e.category, description=e.description,
                license=e.license, notes=e.notes)


# ---- tools ---------------------------------------------------------------------------------------

def model_create(p: Project, *, asset_id: str, script: str, seed: int | None = None,
                 tags: list[str] | None = None, category: str = "prop", description: str = "",
                 overwrite: bool = False, textured_engine: str = "eevee") -> dict[str, Any]:
    validate_name(asset_id, "asset id")
    budgets = _style(p)["3d"].get("poly_budgets", {})
    if category not in budgets:
        raise KilnError(f"category must be one of the style.json poly budgets: {sorted(budgets)}.")
    if not isinstance(script, str) or not script.strip():
        raise KilnError("script must be bpy Python source.")
    if not overwrite and asset_id in p.load_manifest()["assets"]:
        raise KilnError(f"Asset {asset_id!r} already exists; use model_revise or overwrite=true.")
    seed = _seed(seed)
    job_dir = blender.new_job_dir()
    try:
        (job_dir / "model_script.py").write_text(script)
        job = {**_base_job(p, category, seed), "mode": "build", "script": "model_script.py",
               "save": True, "check": True, "preview": _preview_cfg(textured_engine)}
        res = _run(p, job, job_dir)
        spec = {"kind": "model", "script": script, "seed": seed, "category": category,
                "ops": [], "note": "initial"}
        return _commit(p, asset_id=asset_id, res=res, job_dir=job_dir, spec=spec,
                       meta=dict(tags=tags, category=category, description=description),
                       overwrite=overwrite, note="initial", seed=seed)
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def model_revise(p: Project, asset_id: str, script: str, note: str = "",
                 textured_engine: str = "eevee", worker: str = "auto") -> dict[str, Any]:
    """New script; previously applied bakes/rigs/LODs are re-applied on top, in order. A replayed
    bake is the slow part, so those revisions go to a render worker when one is enabled."""
    e = _entry(p, asset_id)
    spec = _spec(p, e)
    w = (blender.pick_worker(p, worker, "final")
         if any(o.get("op") == "bake" for o in spec.get("ops", [])) else None)
    job_dir = blender.new_job_dir()
    try:
        (job_dir / "model_script.py").write_text(script)
        job = {**_base_job(p, spec["category"], spec["seed"]), "mode": "build",
               "script": "model_script.py", "save": True, "check": True,
               "preview": _preview_cfg(textured_engine)}
        _ops_job(p, job, job_dir, spec.get("ops", []))
        res = _run(p, job, job_dir, w)
        new_spec = {**spec, "script": script, "note": note}
        out = _commit(p, asset_id=e.id, res=res, job_dir=job_dir, spec=new_spec, meta=_meta(e),
                      overwrite=True, note=note or "revised", seed=spec["seed"])
        if spec.get("ops"):
            out["replayed_ops"] = job.get("ops")
        return out
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def _derived(p: Project, asset_id: str, op: dict, note: str, keep=lambda n: False,
             textured_engine="eevee", worker: str | None = None) -> dict[str, Any]:
    e = _entry(p, asset_id)
    spec = _spec(p, e)
    w = blender.pick_worker(p, worker, "final") if worker else None
    job_dir = blender.new_job_dir()
    try:
        shutil.copy2(p.abs(e.master), job_dir / "input.blend")
        job = {**_base_job(p, spec["category"], spec["seed"]), "mode": "open",
               "blend_in": "input.blend", "save": True, "check": True,
               "preview": _preview_cfg(textured_engine)}
        _ops_job(p, job, job_dir, [op])
        res = _run(p, job, job_dir, w)
        new_spec = {**spec, "ops": spec.get("ops", []) + [op], "note": note}
        return _commit(p, asset_id=e.id, res=res, job_dir=job_dir, spec=new_spec, meta=_meta(e),
                       overwrite=True, note=note, seed=spec["seed"],
                       keep_parts=_parts_bytes(p, e, keep))
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def model_preview(p: Project, asset_id: str, textured_engine: str = "eevee", size: int = 256,
                  worker: str = "auto") -> dict[str, Any]:
    e = _entry(p, asset_id)
    spec = _spec(p, e)
    w = blender.pick_worker(p, worker, "final") if textured_engine == "cycles" else (
        blender.pick_worker(p, worker, "preview") if worker not in ("auto", None) else None)
    job_dir = blender.new_job_dir()
    try:
        shutil.copy2(p.abs(e.master), job_dir / "input.blend")
        job = {**_base_job(p, spec["category"], spec["seed"]), "mode": "open",
               "blend_in": "input.blend", "check": True,
               "preview": _preview_cfg(textured_engine, size)}
        res = _run(p, job, job_dir, w)
        sheet = contact_sheet(job_dir, res, f"{asset_id}  r{e.current_revision:03d}  "
                                            f"({textured_engine})")
        atomic_write_bytes(p.abs(e.preview), sheet)
        entries = blender.log_renders(p, asset_id, res, f"preview:{textured_engine}")
        return {"asset_id": e.id, "revision": e.current_revision, "preview": e.preview,
                "render_times": _times(res, entries), "worker": res.get("worker"),
                "check_ok": res.get("check", {}).get("ok"),
                "_png": review_sheet(job_dir, res, f"{asset_id}  r{e.current_revision:03d}  "
                                                   f"({textured_engine})"),
                **({"warnings_run": res["warnings"]} if res.get("warnings") else {})}
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def model_check(p: Project, asset_id: str) -> dict[str, Any]:
    e = _entry(p, asset_id)
    spec = _spec(p, e)
    job_dir = blender.new_job_dir()
    try:
        shutil.copy2(p.abs(e.master), job_dir / "input.blend")
        job = {**_base_job(p, spec["category"], spec["seed"]), "mode": "open",
               "blend_in": "input.blend", "check": True}
        res = _run(p, job, job_dir)
        glb_part = next((r for r in e.parts if r.endswith(f"/{e.id}.glb")), None)
        out = {"asset_id": e.id, "revision": e.current_revision, **res["check"]}
        if glb_part:
            out["glb"] = glb_info(p.abs(glb_part).read_bytes())
            if out["glb"]["triangles"] != res["check"]["tris"]:
                out["warnings"].append(f"glTF has {out['glb']['triangles']} triangles vs "
                                       f"{res['check']['tris']} in Blender")
        return out
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def texture_bake(p: Project, asset_id: str, maps: list[str] | None = None, size: int = 512,
                 inputs: dict | None = None, samples: int = 32, worker: str = "auto"
                 ) -> dict[str, Any]:
    maps = list(maps or MAPS)
    bad = [m for m in maps if m not in MAPS]
    if bad:
        raise KilnError(f"Unknown maps {bad}; choose from {list(MAPS)}.")
    if size not in (128, 256, 512, 1024, 2048):
        raise KilnError("size must be a power of two from 128 to 2048.")
    inputs = inputs or {}
    for mname, inp in inputs.items():
        if not isinstance(inp, dict) or "asset" not in inp:
            raise KilnError("inputs: {material name or '*': {'asset': image asset id[:tile], "
                            "'scale': 1, 'pixelated': true, 'tint': true}}")
    op = {"op": "bake", "maps": maps, "size": size, "inputs": inputs, "samples": samples}
    return _derived(p, asset_id, op, f"baked {', '.join(maps)} @ {size}",
                    keep=lambda n: n.startswith("lod_"), worker=worker)


def lod_generate(p: Project, asset_id: str, levels: list[float] | None = None) -> dict[str, Any]:
    levels = levels or [0.5, 0.25]
    if not all(isinstance(r, (int, float)) and 0.01 <= r < 1 for r in levels):
        raise KilnError("levels are decimation ratios in (0, 1), e.g. [0.5, 0.25].")
    op = {"op": "lod", "levels": [float(r) for r in levels]}
    res = _derived(p, asset_id, op, f"LODs {levels}",
                   keep=lambda n: not n.startswith("lod_") and not n.endswith(".glb"))
    lods = p.get(asset_id).dimensions.get("lods") or []
    res["lods"] = lods
    tris0 = res["check"].get("tris") or 0
    if lods and tris0 and lods[0]["tris"] > 0.9 * tris0:
        res.setdefault("notes", []).append("model is already so low-poly that decimation barely "
                                           "reduces it; LODs may be unnecessary")
    return res


def rig_basic(p: Project, asset_id: str, type: str, animations: list[str] | None = None,
              part: str | None = None, open_degrees: float = 105,
              hinge_side: str = "back") -> dict[str, Any]:
    if type not in RIG_TYPES:
        raise KilnError(f"type must be one of {list(RIG_TYPES)}.")
    e = _entry(p, asset_id)
    if any(o["op"] == "rig" for o in _spec(p, e).get("ops", [])):
        raise KilnError("Model is already rigged; model_revise rebuilds it (the rig is re-applied "
                        "from history) or revert to an unrigged revision.")
    op = {"op": "rig", "type": type, "animations": animations, "part": part,
          "open_degrees": open_degrees, "hinge_side": hinge_side}
    return _derived(p, asset_id, op, f"rig {type}",
                    keep=lambda n: not n.endswith(".glb") or n.startswith("lod_"))
