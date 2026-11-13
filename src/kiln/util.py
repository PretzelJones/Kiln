"""Small shared helpers: naming rules, atomic JSON IO, timestamps."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
MAX_NAME_LEN = 64


class KilnError(Exception):
    """Base error for Kiln core. Messages are safe to show to the model."""


class NameError_(KilnError):
    pass


class CollisionError(KilnError):
    pass


class NotFoundError(KilnError):
    pass


def validate_name(name: str, what: str = "name") -> str:
    if not isinstance(name, str) or not NAME_RE.match(name) or len(name) > MAX_NAME_LEN:
        raise NameError_(
            f"Invalid {what} {name!r}: must be lowercase_snake_case "
            f"(start with a letter; letters, digits, single underscores; max {MAX_NAME_LEN} chars)."
        )
    return name


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_json(path: Path, obj: Any) -> None:
    atomic_write_bytes(path, (json.dumps(obj, indent=2, sort_keys=False) + "\n").encode("utf-8"))


def read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---- patch edits for *_revise tools ---------------------------------------------------

def apply_edits(text: str, edits: Any) -> str:
    """Apply [{find, replace, count?}] in order. Each find must occur exactly `count` times
    (default 1) in the text as it stands after the earlier edits; else KilnError names the pair."""
    if not isinstance(edits, list) or not edits:
        raise KilnError("edits must be a non-empty list of {find, replace} objects.")
    for i, ed in enumerate(edits):
        if (not isinstance(ed, dict) or not isinstance(ed.get("find"), str) or not ed["find"]
                or not isinstance(ed.get("replace"), str)):
            raise KilnError(f"edits[{i}] needs a non-empty string 'find' and a string 'replace'.")
        want = ed.get("count", 1)
        if isinstance(want, bool) or not isinstance(want, int) or want < 1:
            raise KilnError(f"edits[{i}] count must be an integer >= 1.")
        found = text.count(ed["find"])
        if found == 0:
            raise KilnError(f"edits[{i}]: find text not found.")
        if found != want:
            raise KilnError(f"edits[{i}]: find text matches {found} times, expected {want}; "
                            "add context to make it unique or set count.")
        text = text.replace(ed["find"], ed["replace"])
    return text


def revise_source(stored: Any, source: Any, edits: Any) -> tuple[Any, dict[str, Any] | None]:
    """Exactly one of `source` (full replacement) or `edits` (patch of the stored source).
    Returns (new_source, patch_info or None). A structured (dict/list) stored source is patched
    as its JSON text (indent=2) and parsed back."""
    if (source is None) == (edits is None):
        raise KilnError("Pass exactly one of source (full replacement) or edits (patch).")
    if edits is None:
        return source, None
    if stored is None:
        raise KilnError("This asset has no stored source to patch; pass a full replacement.")
    if isinstance(stored, str):
        return apply_edits(stored, edits), {"patch": True, "edits": len(edits)}
    out = apply_edits(json.dumps(stored, indent=2), edits)
    try:
        return json.loads(out), {"patch": True, "edits": len(edits)}
    except json.JSONDecodeError as exc:
        raise KilnError(f"Edited source is no longer valid JSON: {exc}") from exc
