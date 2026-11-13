"""Revision caps, token budgets and no-progress stops (fast, fake assets)."""

import json

import pytest

from kiln import limits
from kiln.project import Project
from test_server import call, payload, root  # noqa: F401


def _mk(root, tier=None, revs=1, aid="a"):
    if not (root / "assets.json").exists():
        call("project_init", {"name": "demo"})
    p = Project(root)
    spec = {"tier": tier} if tier else {}
    for _ in range(revs):
        p.commit_generation(asset_id=aid, type="sprite", spec=spec, master=b"m", master_ext=".png",
                            preview=b"p", preview_ext=".png", overwrite=True)
    return p


def test_config_created_with_defaults(root):
    _mk(root)
    lim = limits.load_limits()
    assert lim["revision_cap"] == {"simple": 3, "hero": 6}
    assert json.loads((root / "kiln_config.json").read_text())["limits"]["token_budget"]["hero"] == 150000


def test_config_override_and_bad_values(root):
    _mk(root)
    (root / "kiln_config.json").write_text(json.dumps(
        {"limits": {"revision_cap": {"simple": 1, "hero": "x"}}, "roles": {}}))
    lim = limits.load_limits()
    assert lim["revision_cap"] == {"simple": 1, "hero": 6}


def test_revision_cap_per_tier(root):
    p = _mk(root, revs=4)  # 3 revisions after the first = simple cap
    stop = limits.check(p, "a")
    assert stop["status"] == "STOP" and stop["reason"] == "cap reached: ask requester"
    assert limits.check(p, "a", override=True) is None
    p = _mk(root, tier="hero", revs=4, aid="h")
    assert limits.check(p, "h") is None
    p = _mk(root, tier="hero", revs=7, aid="h2")
    assert limits.check(p, "h2")["limits"]["revision_cap"] == 6


def test_token_budget(root):
    p = _mk(root)
    p.log_tokens("a", 39999)
    assert limits.check(p, "a") is None
    p.log_tokens("a", 1)
    assert "token budget" in limits.check(p, "a")["detail"]


def test_no_improvement_streak_persists(root):
    p = _mk(root)
    assert limits.check(p, "a", improved=False) is None
    assert limits.check(p, "a", improved=True) is None  # resets
    assert limits.check(p, "a", improved=False) is None
    stop = limits.check(Project(root), "a", improved=False)  # new Project: state survives
    assert stop and "without improvement" in stop["detail"]
    assert limits.check(p, "a", improved=False, override=True) is None


def test_missing_asset_is_not_a_stop(root):
    p = _mk(root)
    assert limits.check(p, "nope") is None


def test_tool_returns_stop_not_error(root):
    _mk(root, revs=4)
    r = call("sprite_revise", {"asset_id": "a", "source": "x", "tokens": 5})
    assert not r.is_error
    out = payload(r)
    assert out["status"] == "STOP" and out["tokens_total"] == 5


def test_roles_defaults_set_and_preserve(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "kiln_config.json").write_text(json.dumps({"limits": {"no_improve_stop": 5}, "x": 1}))
    d = payload(call("config_get"))
    assert d["roles"]["critic"]["hero"] == {"model": "claude-sonnet-5-5", "effort": "medium"}
    assert d["limits"]["no_improve_stop"] == 5
    r = payload(call("config_set", {"role": "builder", "tier": "hero", "effort": "high"}))
    assert r["effort"] == "high" and r["model"] == "claude-sonnet-5-5"
    cfg = json.loads((root / "kiln_config.json").read_text())
    assert cfg["x"] == 1 and cfg["limits"]["no_improve_stop"] == 5
    assert limits.role_settings("builder", "hero")["effort"] == "high"
    assert limits.role_settings("builder", "simple")["effort"] == "medium"


def test_roles_validation(root):
    from kiln.util import KilnError
    for bad in ({"role": "x", "tier": "simple"}, {"role": "critic", "tier": "x"},
                {"role": "critic", "tier": "simple", "effort": "ultra"},
                {"role": "critic", "tier": "simple", "model": " "}):
        with pytest.raises(KilnError):
            limits.set_role(**bad)
