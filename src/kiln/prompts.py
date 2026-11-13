"""image_prompts: template-based prompt packs for external image generators (no model calls)."""

from __future__ import annotations

import re
from typing import Any

from . import style_lib
from .project import AssetEntry, Project, _lock
from .util import KilnError, now_iso, validate_name

# (name, hex, words that mean the colour may appear in the subject)
BG_CHOICES = [("bright green", "#00FF00", ("green", "grass", "leaf", "frog", "slime", "plant", "tree", "emerald")),
              ("magenta", "#FF00FF", ("magenta", "pink", "purple", "violet")),
              ("cyan", "#00FFFF", ("cyan", "aqua", "ice", "water", "blue", "sky")),
              ("flat mid-grey", "#808080", ("grey", "gray", "stone", "metal", "steel", "silver"))]
MAX_SUBJECTS = 24


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    s = re.sub(r"^[^a-z]+", "", s)[:40].strip("_")
    return s or "subject"


def _background(text: str) -> tuple[str, str]:
    t = text.lower()
    for name, hexv, words in BG_CHOICES:
        if not any(w in t for w in words):
            return name, hexv
    return "pure white", "#FFFFFF"


def _style_words(st: dict[str, Any], guide: str) -> str:
    bits = []
    for ln in guide.splitlines():
        ln = ln.strip().lstrip("-* ").strip()
        if ln and not ln.startswith("#"):
            bits.append(ln)
            if len(bits) == 2:
                break
    pt = st.get("painted_2d")
    if pt:
        line = pt.get("line") or {}
        if line.get("enabled", True):
            bits.append(f"clean {line.get('width_px', 2)} px outline in {line.get('color', '#000000')}")
        bits.append(f"{(pt.get('edge') or {}).get('style', 'soft')} edges")
    elif st.get("pixel"):
        bits.append("pixel art, limited palette")
    return "; ".join(b.rstrip(".") for b in bits)


def _norm_subjects(subjects: list[Any]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for s in subjects:
        d = {"name": s} if isinstance(s, str) else dict(s) if isinstance(s, dict) else None
        if d is None or not str(d.get("name", "")).strip():
            raise KilnError("Each subject must be a string or an object with a 'name'.")
        name = str(d["name"]).strip()
        if name.lower().startswith("character:"):
            name, d["character"] = name[10:].strip(), True
        d["name"] = name
        d["id"] = validate_name(d["id"], "asset id") if d.get("id") else _slug(name)
        if d["id"] in seen:
            raise KilnError(f"Duplicate subject id {d['id']!r}.")
        seen.add(d["id"])
        out.append(d)
    return out


def image_prompts(p: Project, request: str, subjects: list[Any]) -> dict[str, Any]:
    """One batch of prompts; each is stored on its asset record (new asset = placeholder, status
    'prompted'; existing asset keeps its status). A repeat batch replaces earlier prompts."""
    if not request or not request.strip():
        raise KilnError("request is required (what the batch is for).")
    subs = _norm_subjects(subjects or [])
    if not subs:
        raise KilnError("subjects must list at least one subject.")
    if len(subs) > MAX_SUBJECTS:
        raise KilnError(f"At most {MAX_SUBJECTS} subjects per batch.")
    req = request.strip()
    st = p.load_style()
    style_name = st.get("name", "")
    look = _style_words(st, style_lib.guide_text(p.styles_dir, style_name) if style_name else "")
    bg_name, bg_hex = _background(req + " " + " ".join(s["name"] for s in subs))
    design = (f"Style: {look}. " if look else "") + \
        "Consistent design across the set: same line weight, shading and proportions."
    bg = f"on a plain solid {bg_name} ({bg_hex}) background with no shadow, gradient, props or text"
    items: list[dict[str, Any]] = []
    for s in subs:
        if s.get("character"):
            items.append({"asset": f"{s['id']}_sheet", "kind": "character_sheet", "subject": s["name"], "text": (
                f"Character sheet of {s['name']} ({req}): front, side and back views in a neutral pose plus "
                f"3 expressions, same character and scale, evenly spaced. {design} Single character, {bg}.")})
    for s in subs:
        ref = " Match the attached character sheet exactly." if s.get("character") else ""
        items.append({"asset": s["id"], "kind": "character" if s.get("character") else "subject",
                      "subject": s["name"],
                      "text": f"{s['name']} ({req}). {design} Single subject, centered, fully in frame, {bg}.{ref}"})
    stamp = now_iso()
    with _lock:
        data = p.load_manifest()
        for it in items:
            entry = [{"kind": it["kind"], "style": style_name, "background": bg_hex,
                      "text": it["text"], "created": stamp}]
            rec = data["assets"].get(it["asset"])
            if rec is None:
                e = AssetEntry(id=it["asset"], type="sprite", category="", description=it["subject"], seed=None,
                               source_spec="", master="", preview="", current_revision=0, style=style_name,
                               prompts=entry, created=stamp, updated=stamp)
                data["assets"][it["asset"]] = e.to_dict()
            else:
                rec["prompts"] = entry
                rec["updated"] = stamp
        p.save_manifest(data)
    lines = [f"{len(items)} prompts, style {style_name or '-'}, background {bg_name} {bg_hex}"]
    lines += [f"[{i}] {it['asset']} ({it['kind']}): {it['text']}" for i, it in enumerate(items, 1)]
    return {"count": len(items), "assets": [it["asset"] for it in items], "text": "\n".join(lines)}
