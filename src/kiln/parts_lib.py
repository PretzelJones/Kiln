"""Parts library: reusable model parts saved per style at <styles root>/<style>/parts/<name>.json."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .model3d import ops
from .project import Project, is_approved
from .util import CollisionError, KilnError, NotFoundError, now_iso, read_json, validate_name, write_json


def _dir(p: Project, style: str) -> Path:
    return p.styles_dir / validate_name(style, "style") / "parts"


def _style(p: Project, style: str | None) -> str:
    s = style or p.style_name()
    if not s:
        raise KilnError("No style resolved; pass style.")
    return s


def part_save(p: Project, asset_id: str, part: str, name: str, tags: list[str] | None = None,
              description: str = "", overwrite: bool = False,
              allow_unapproved: bool = False) -> dict[str, Any]:
    """Save one script section of a model as a named snippet in the asset's style."""
    validate_name(name, "part library name")
    e = ops._entry(p, asset_id)
    if not allow_unapproved and not is_approved(p, asset_id):
        raise KilnError(f"{asset_id!r} is not approved; approve it or pass allow_unapproved=true.")
    spec = ops._spec(p, e)
    secs = ops.spec_parts(spec)
    if part not in secs:
        raise KilnError(f"No part {part!r} in {asset_id!r}; parts: {list(secs)}.")
    style = e.style or p.style_name()
    if not style:
        raise KilnError("Asset has no resolvable style.")
    path = _dir(p, style) / f"{name}.json"
    if path.exists() and not overwrite:
        raise CollisionError(f"Part {name!r} exists in style {style!r}; pass overwrite=true.")
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"name": name, "style": style, "script": secs[part].rstrip() + "\n",
           "bbox_m": e.dimensions.get("dimensions_m"), "bbox_scope": "asset",
           "source": {"asset_id": asset_id, "revision": e.current_revision, "part": part},
           "tags": sorted({*(tags or []), *e.tags}), "description": description,
           "approved": is_approved(p, asset_id), "saved": now_iso()}
    write_json(path, rec)
    return {k: v for k, v in rec.items() if k != "script"}


def part_list(p: Project, style: str | None = None, query: str = "") -> list[dict[str, Any]]:
    d = _dir(p, _style(p, style))
    words = query.lower().split()
    out = []
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        r = read_json(f)
        hay = " ".join([r["name"], r.get("description", ""), *r.get("tags", [])]).lower()
        if all(w in hay for w in words):
            out.append({k: v for k, v in r.items() if k != "script"})
    return out


def part_use(p: Project, name: str, style: str | None = None) -> dict[str, Any]:
    """The saved section, ready to pass as parts={<name>: script} or add_part=<name>, script=..."""
    st = _style(p, style)
    path = _dir(p, st) / f"{validate_name(name, 'part library name')}.json"
    if not path.is_file():
        raise NotFoundError(f"No saved part {name!r} in style {st!r}.")
    r = read_json(path)
    return {"name": name, "script": r["script"], "bbox_m": r.get("bbox_m"), "source": r["source"],
            "use": "model_create(parts={name: script, ...}) or model_revise(add_part=name, script=script)"}
