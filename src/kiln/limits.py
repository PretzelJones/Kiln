"""Revision caps, token budgets and no-progress stops for *_revise tools (config: kiln_config.json)."""

from __future__ import annotations

import json
from typing import Any

from .project import KilnError, Project, read_json, root_from_env, write_json

DEFAULTS: dict[str, Any] = {
    "limits": {
        "revision_cap": {"simple": 3, "hero": 6},
        "token_budget": {"simple": 40000, "hero": 150000},
        "no_improve_stop": 2,
    }
}
STOP_REASON = "cap reached: ask requester"


def config_path():
    return root_from_env() / "kiln_config.json"


def load_limits() -> dict[str, Any]:
    """Limits from <data root>/kiln_config.json (created with defaults if absent; bad keys fall back)."""
    path = config_path()
    if not path.is_file():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, DEFAULTS)
        except OSError:
            pass
        return json.loads(json.dumps(DEFAULTS["limits"]))
    try:
        user = read_json(path).get("limits", {})
    except (ValueError, OSError, AttributeError):
        user = {}
    out = json.loads(json.dumps(DEFAULTS["limits"]))
    for key, dflt in DEFAULTS["limits"].items():
        val = user.get(key) if isinstance(user, dict) else None
        if isinstance(dflt, dict) and isinstance(val, dict):
            for t, v in val.items():
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    out[key][t] = v
        elif isinstance(dflt, int) and isinstance(val, int) and not isinstance(val, bool) and val >= 1:
            out[key] = val
    return out


def asset_tier(p: Project, asset_id: str, tier: str | None = None) -> str:
    """Tier of an asset: explicit arg, else its spec's `tier`, else simple."""
    if tier:
        return tier
    try:
        spec = read_json(p.abs(p.get(asset_id).source_spec))
        return spec.get("tier", "simple") if isinstance(spec, dict) else "simple"
    except Exception:
        return "simple"


def _state_path(p: Project, asset_id: str):
    return p.history_dir(asset_id) / "limits.json"


def _streak(p: Project, asset_id: str) -> int:
    try:
        return int(read_json(_state_path(p, asset_id)).get("no_improve", 0))
    except (ValueError, OSError, AttributeError, TypeError):
        return 0


def status(p: Project, asset_id: str, tier: str | None = None) -> dict[str, Any]:
    lim = load_limits()
    t = asset_tier(p, asset_id, tier)
    return {
        "tier": t,
        "revisions": max(len(p.get(asset_id).revisions) - 1, 0),
        "revision_cap": lim["revision_cap"].get(t, lim["revision_cap"]["simple"]),
        "tokens": p.asset_tokens_total(asset_id),
        "token_budget": lim["token_budget"].get(t, lim["token_budget"]["simple"]),
        "no_improve_streak": _streak(p, asset_id),
    }


def check(p: Project, asset_id: str, tier: str | None = None, improved: bool | None = None,
          override: bool = False) -> dict[str, Any] | None:
    """Record `improved` (about the previous revision), then return a STOP result or None to go on."""
    try:
        p.get(asset_id)
    except KilnError:
        return None  # let the tool report the missing asset
    if improved is not None:
        n = 0 if improved else _streak(p, asset_id) + 1
        path = _state_path(p, asset_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {"no_improve": n})
    if override:
        return None
    s = status(p, asset_id, tier)
    lim = load_limits()
    why = []
    if s["revisions"] >= s["revision_cap"]:
        why.append(f"revision cap {s['revision_cap']} reached ({s['tier']})")
    if s["tokens"] >= s["token_budget"]:
        why.append(f"token budget {s['token_budget']} reached ({s['tokens']} used)")
    if s["no_improve_streak"] >= lim["no_improve_stop"]:
        why.append(f"{s['no_improve_streak']} rounds in a row without improvement")
    if not why:
        return None
    return {"stop": True, "status": "STOP", "asset_id": asset_id, "reason": STOP_REASON,
            "detail": "; ".join(why), "limits": s,
            "next": "Report the current state to the requester; only the coordinator may pass override=true."}
