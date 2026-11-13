"""Kiln project: folder layout, assets.json manifest, revision history.

Layout (all manifest paths are POSIX, relative to the project root):

    <root>/style.json
    <root>/assets.json
    <root>/<type folder>/<id><ext>          live master
    <root>/<type folder>/<id>.spec.json     live source spec
    <root>/previews/<id><ext>               live preview
    <root>/history/<id>/rNNN/               immutable revision snapshot:
        master<ext>, spec.json, preview<ext>, entry.json
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import style as style_mod
from . import style_lib
from .util import (
    CollisionError,
    KilnError,
    NotFoundError,
    atomic_write_bytes,
    now_iso,
    read_json,
    validate_name,
    write_json,
)

FOLDERS = [
    "art/sprites", "art/tiles", "art/ui", "art/backgrounds",
    "textures", "models", "animations", "videos",
    "audio/sfx", "audio/music", "audio/samples",
    "library", "previews", "exports", "history",
]

TYPE_FOLDERS = {
    "sprite": "art/sprites",
    "tile": "art/tiles",
    "ui": "art/ui",
    "background": "art/backgrounds",
    "texture": "textures",
    "model": "models",
    "animation": "animations",
    "video": "videos",
    "sfx": "audio/sfx",
    "music": "audio/music",
    "sample": "audio/samples",
}
ASSET_TYPES = tuple(TYPE_FOLDERS)

MANIFEST_VERSION = 1
DEFAULT_ROOT = "./kiln_project"

# Fields restored from a revision snapshot on revert.
SNAPSHOT_FIELDS = (
    "category", "description", "seed", "tags", "dimensions", "license", "source_url", "notes",
    "needs_review", "links", "style",
)

PART_RE = re.compile(r"^[a-z0-9][a-z0-9_]*\.[a-z0-9]+$")

_lock = threading.RLock()  # MCP SDK v2 runs sync tools on worker threads.


STATUSES = ("needs_review", "approved", "rejected", "prompted")


def status_of(e: "AssetEntry | dict") -> str:
    """needs_review (default) | approved | rejected (needs_review after a 'redo' verdict on the
    current revision). Derived from needs_review and the review history."""
    d = e if isinstance(e, dict) else e.to_dict()
    if d.get("prompts") and not d.get("current_revision"):
        return "prompted"  # placeholder from image_prompts, no image yet
    if not d.get("needs_review", True):
        return "approved"
    cur = [r for r in d.get("reviews", []) if r.get("revision") == d.get("current_revision")
           and r.get("verdict") != "comment"]
    return "rejected" if cur and cur[-1].get("verdict") == "redo" else "needs_review"


def last_reject_note(e: "AssetEntry | dict") -> str:
    """Note of the latest 'redo' verdict, unless an approval came after it ('' if none)."""
    d = e if isinstance(e, dict) else e.to_dict()
    for r in reversed(d.get("reviews", [])):
        if r.get("verdict") == "approve":
            return ""
        if r.get("verdict") == "redo":
            return r.get("note", "")
    return ""


def is_approved(project: "Project", asset_id: str) -> bool:
    """True if the asset exists in the project and is approved (for example sources and parts)."""
    try:
        return status_of(project.get(asset_id)) == "approved"
    except NotFoundError:
        return False


def root_from_env() -> Path:
    return Path(os.environ.get("KILN_ROOT", DEFAULT_ROOT)).expanduser().resolve()


def projects_root() -> Path:
    """Folder holding the projects: $KILN_PROJECTS, else the parent of KILN_ROOT."""
    env = os.environ.get("KILN_PROJECTS")
    return Path(env).expanduser().resolve() if env else root_from_env().parent


def project_dirs() -> dict[str, Path]:
    """name (folder name) -> folder for every Kiln project: the default KILN_ROOT plus the
    initialized project folders directly under projects_root()."""
    default = root_from_env()
    out = {default.name: default}
    base = projects_root()
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if d.is_dir() and not d.name.startswith(".") and (d / "assets.json").is_file():
                out.setdefault(d.name, d.resolve())
    return out


def resolve_project(name: str | None) -> Path:
    """Folder for a project name; None/'' = the default KILN_ROOT. The default project is also
    known by its manifest name. Unknown name -> error listing the names."""
    default = root_from_env()
    if not name:
        return default
    dirs = project_dirs()
    if name in dirs:
        return dirs[name]
    try:
        if read_json(default / "assets.json").get("project") == name:
            return default
    except (OSError, ValueError, AttributeError):
        pass
    raise NotFoundError(f"No project named {name!r} (projects: {', '.join(dirs)}). "
                        "project_init creates one.")


def rev_dirname(n: int) -> str:
    return f"r{n:03d}"


def parse_revision(rev: int | str) -> int:
    if isinstance(rev, bool):
        raise KilnError(f"Invalid revision {rev!r}.")
    if isinstance(rev, int):
        n = rev
    else:
        s = str(rev).strip().lower()
        s = s[1:] if s.startswith("r") else s
        if not s.isdigit():
            raise KilnError(f"Invalid revision {rev!r}; use an integer or 'rNNN'.")
        n = int(s)
    if n < 1:
        raise KilnError(f"Revision must be >= 1, got {rev!r}.")
    return n


@dataclass
class AssetEntry:
    id: str
    type: str
    category: str
    description: str
    seed: int | None
    source_spec: str
    master: str
    preview: str
    current_revision: int
    revisions: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    dimensions: dict[str, Any] = field(default_factory=dict)
    license: str = "proprietary"
    source_url: str = ""
    notes: str = ""
    style: str = ""  # style name used ("" = the project's current style)
    needs_review: bool = True
    parts: list[str] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    links: dict[str, list[str]] = field(default_factory=dict)  # videos: role -> asset ids used
    prompts: list[dict[str, Any]] = field(default_factory=list)  # image_prompts: [{kind, text, ...}]
    created: str = ""
    updated: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AssetEntry":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})


def _to_bytes_and_ext(data: bytes | Path | str, ext: str | None, what: str) -> tuple[bytes, str]:
    if isinstance(data, (bytes, bytearray)):
        if not ext:
            raise KilnError(f"{what}_ext is required when {what} is given as bytes.")
        payload = bytes(data)
    else:
        p = Path(data)
        if not p.is_file():
            raise KilnError(f"{what} file not found: {p}")
        payload = p.read_bytes()
        ext = ext or p.suffix
    ext = ext if ext.startswith(".") else f".{ext}"
    if ext == "." or "/" in ext or "\\" in ext:
        raise KilnError(f"Invalid {what} extension {ext!r}.")
    return payload, ext.lower()


class Project:
    def __init__(self, root: Path | str | None = None, styles_dir: Path | str | None = None):
        self.root = Path(root).expanduser().resolve() if root is not None else root_from_env()
        self._styles_dir = Path(styles_dir) if styles_dir is not None else None
        self._style_name: str | None = None  # request override, or the style of the asset being revised
        self._style_explicit = False

    # ---- paths -------------------------------------------------------------
    @property
    def manifest_path(self) -> Path:
        return self.root / "assets.json"

    @property
    def style_path(self) -> Path:
        return self.root / "style.json"

    def abs(self, rel: str) -> Path:
        return self.root / rel

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def is_initialized(self) -> bool:
        return self.manifest_path.is_file() and (self.style_path.is_file() or bool(self._default_style()))

    def require_initialized(self) -> None:
        if not self.is_initialized():
            raise KilnError(f"No Kiln project at {self.root}. Run project_init first.")

    # ---- init / style ------------------------------------------------------
    def init(self, name: str, pixel_scale: int = 1, default_palette: str | list[str] = "pico8",
             sections: Any = ("pixel", "3d", "audio"), kind: str | None = None,
             style: str | None = None) -> dict[str, Any]:
        """style: name of a shared style (styles/) to use as the project default instead of
        writing a project style.json."""
        validate_name(name, "project name")
        with _lock:
            if self.manifest_path.exists() or self.style_path.exists():
                raise CollisionError(
                    f"A Kiln project already exists at {self.root}; refusing to overwrite it."
                )
            if style:
                st = style_lib.load(self.styles_dir, style)  # must exist
            else:
                st = style_mod.default_style(name, pixel_scale, default_palette, sections, kind)
            for folder in FOLDERS:
                (self.root / folder).mkdir(parents=True, exist_ok=True)
            manifest = self._empty_manifest(name)
            if style:
                manifest["default_style"] = style
            else:
                write_json(self.style_path, st)
            write_json(self.manifest_path, manifest)
        return st

    # ---- named styles (shared library) -------------------------------------
    @classmethod
    def named(cls, name: str | None) -> "Project":
        """The project called `name` (None = default). The styles library is shared: every
        project uses the default project's styles (or $KILN_STYLES_ROOT)."""
        root = resolve_project(name)
        return cls(root, style_lib.styles_root(root_from_env()))

    @property
    def styles_dir(self) -> Path:
        return self._styles_dir or style_lib.styles_root(self.root)

    def set_default_style(self, name: str) -> None:
        """Make a shared style the project default (assets.json default_style)."""
        with _lock:
            style_lib.load(self.styles_dir, name)  # must exist
            m = self.load_manifest()
            m["default_style"] = name
            self.save_manifest(m)

    def _default_style(self) -> str:
        """The project's named default style ('' when it just uses its own style.json)."""
        if not self.manifest_path.is_file():
            return ""
        try:
            d = read_json(self.manifest_path)
        except (OSError, ValueError):
            return ""
        return d.get("default_style") or "" if isinstance(d, dict) else ""

    def _own_style(self) -> dict[str, Any] | None:
        if not self.style_path.is_file():
            return None
        style = read_json(self.style_path)
        style_mod.validate_style(style)
        return style_mod.normalize_style(style)

    def _resolve_style(self, name: str) -> dict[str, Any]:
        own = self._own_style()
        if own is not None and name == own.get("name") and not (self.styles_dir / name).is_dir():
            return own
        return style_lib.load(self.styles_dir, name)

    def set_style(self, name: str | None) -> None:
        """Request override (the `style` param of create tools); None/'' keeps the default."""
        if not name:
            return
        self.require_initialized()
        self._resolve_style(name)  # fail early with the list of available styles
        self._style_name, self._style_explicit = name, True

    def adopt_asset_style(self, e: "AssetEntry") -> None:
        """Revisions/checks use the style the asset was made in (if it still resolves)."""
        if self._style_explicit or not e.style:
            return
        try:
            self._resolve_style(e.style)
        except KilnError:
            return
        self._style_name = e.style

    def load_style(self) -> dict[str, Any]:
        """Effective v2 style: request override > project default style > project style.json."""
        self.require_initialized()
        name = self._style_name or self._default_style()
        ask = ("Name one with the `style` parameter "
               f"(available: {', '.join(style_lib.names(self.styles_dir))}).")
        if name:
            try:
                return self._resolve_style(name)
            except NotFoundError as exc:
                if self._style_name:
                    raise
                raise KilnError(f"Project default style {name!r} no longer exists. {ask}") from exc
        own = self._own_style()
        if own is None:
            raise KilnError(f"No style set for this project. {ask}")
        return own  # v1 files migrate in memory

    def style_name(self) -> str:
        """Name of the effective style, '' if none resolves (for records)."""
        try:
            return self.load_style().get("name") or ""
        except KilnError:
            return ""

    # ---- manifest ----------------------------------------------------------
    @staticmethod
    def _empty_manifest(name: str) -> dict[str, Any]:
        return {"version": MANIFEST_VERSION, "project": name, "created": now_iso(), "assets": {}}

    def load_manifest(self) -> dict[str, Any]:
        self.require_initialized()
        data = read_json(self.manifest_path)
        if not isinstance(data, dict) or not isinstance(data.get("assets"), dict):
            raise KilnError("assets.json is malformed (expected an object with an 'assets' map).")
        return data

    def save_manifest(self, data: dict[str, Any]) -> None:
        write_json(self.manifest_path, data)

    def get(self, asset_id: str) -> AssetEntry:
        assets = self.load_manifest()["assets"]
        if asset_id not in assets:
            raise NotFoundError(f"No asset named {asset_id!r}.")
        return AssetEntry.from_dict(assets[asset_id])

    def list_assets(self, filter: str = "") -> list[AssetEntry]:
        entries = [AssetEntry.from_dict(d) for d in self.load_manifest()["assets"].values()]
        pred = parse_filter(filter)
        return sorted((e for e in entries if pred(e)), key=lambda e: (e.type, e.id))

    # ---- history -----------------------------------------------------------
    def videos_using(self, asset_id: str) -> list[AssetEntry]:
        """Videos whose links include this asset (the reverse of a video's `links`)."""
        return [e for e in self.list_assets()
                if e.type == "video" and any(asset_id in ids for ids in e.links.values())]

    def history_dir(self, asset_id: str) -> Path:
        return self.root / "history" / asset_id

    def _next_revision(self, asset_id: str, existing: AssetEntry | None) -> int:
        """Max of manifest revisions and on-disk rNNN dirs, so orphans are never clobbered."""
        highest = max((r["revision"] for r in existing.revisions), default=0) if existing else 0
        hdir = self.history_dir(asset_id)
        if hdir.is_dir():
            for d in hdir.iterdir():
                if d.is_dir() and d.name.startswith("r") and d.name[1:].isdigit():
                    highest = max(highest, int(d.name[1:]))
        return highest + 1

    # ---- generation commit -------------------------------------------------
    def commit_generation(
        self,
        *,
        asset_id: str,
        type: str,
        spec: dict[str, Any],
        master: bytes | Path | str,
        preview: bytes | Path | str,
        master_ext: str | None = None,
        preview_ext: str | None = None,
        category: str = "",
        description: str = "",
        seed: int | None = None,
        tags: list[str] | None = None,
        dimensions: dict[str, Any] | None = None,
        license: str = "proprietary",
        notes: str = "",
        needs_review: bool = True,
        overwrite: bool = False,
        source_url: str = "",
        parts: dict[str, bytes] | None = None,
        revision_note: str = "",
        links: dict[str, list[str]] | None = None,
        style: str | None = None,
    ) -> AssetEntry:
        """The one write path every generator uses.

        Writes the source spec, the master, the preview, a history snapshot and the
        manifest update. Optional `parts` (e.g. parallax layers) are extra files that
        live in <folder>/<id>.parts/ and are snapshotted/reverted with the asset. Order: history snapshot -> live files -> manifest (last), so a
        crash never leaves the manifest pointing at files that don't exist.
        """
        validate_name(asset_id, "asset id")
        if type not in TYPE_FOLDERS:
            raise KilnError(f"Unknown asset type {type!r}; expected one of {list(ASSET_TYPES)}.")
        if not isinstance(spec, dict):
            raise KilnError("spec must be a JSON object.")
        master_bytes, m_ext = _to_bytes_and_ext(master, master_ext, "master")
        preview_bytes, p_ext = _to_bytes_and_ext(preview, preview_ext, "preview")
        tags = sorted({validate_name(t, "tag") for t in (tags or [])})
        parts = dict(parts or {})
        for pname in parts:
            if not PART_RE.match(pname):
                raise KilnError(f"Invalid part file name {pname!r} (want e.g. 'far_hills.png').")

        with _lock:
            manifest = self.load_manifest()
            assets = manifest["assets"]
            existing = AssetEntry.from_dict(assets[asset_id]) if asset_id in assets else None
            if existing and not overwrite:
                raise CollisionError(
                    f"Asset {asset_id!r} already exists (r{existing.current_revision:03d}). "
                    "Pass overwrite=true to add a new revision (history is kept), or pick another name."
                )
            if existing and existing.type != type:
                raise CollisionError(
                    f"Asset {asset_id!r} is a {existing.type}; cannot overwrite it as a {type}."
                )

            rev = self._next_revision(asset_id, existing)
            ts = now_iso()
            rdir = self.history_dir(asset_id) / rev_dirname(rev)
            if rdir.exists():  # defensive; _next_revision should make this impossible
                raise KilnError(f"History dir {self.rel(rdir)} already exists.")

            folder = self.root / TYPE_FOLDERS[type]
            live_master = folder / f"{asset_id}{m_ext}"
            live_spec = folder / f"{asset_id}.spec.json"
            live_preview = self.root / "previews" / f"{asset_id}{p_ext}"
            live_parts = self.parts_dir(type, asset_id)

            entry = AssetEntry(
                id=asset_id,
                type=type,
                category=category,
                description=description,
                seed=seed,
                source_spec=self.rel(live_spec),
                master=self.rel(live_master),
                preview=self.rel(live_preview),
                current_revision=rev,
                revisions=list(existing.revisions) if existing else [],
                reviews=list(existing.reviews) if existing else [],
                tags=tags,
                dimensions=dict(dimensions or {}),
                license=license,
                source_url=source_url,
                notes=notes,
                style=style or self.style_name(),
                needs_review=needs_review,
                links={k: list(v) for k, v in (links or {}).items()},
                parts=[self.rel(live_parts / n) for n in sorted(parts)],
                created=existing.created if existing else ts,
                updated=ts,
            )
            rev_record = {
                "revision": rev,
                "created": ts,
                "dir": self.rel(rdir),
                "master": self.rel(rdir / f"master{m_ext}"),
                "source_spec": self.rel(rdir / "spec.json"),
                "preview": self.rel(rdir / f"preview{p_ext}"),
                "seed": seed,
                "parts": [self.rel(rdir / "parts" / n) for n in sorted(parts)],
                "note": revision_note,
                "style": entry.style,
            }
            entry.revisions.append(rev_record)

            # 1. immutable snapshot
            atomic_write_bytes(rdir / f"master{m_ext}", master_bytes)
            write_json(rdir / "spec.json", spec)
            atomic_write_bytes(rdir / f"preview{p_ext}", preview_bytes)
            for pname, pdata in parts.items():
                atomic_write_bytes(rdir / "parts" / pname, pdata)
            write_json(rdir / "entry.json", _snapshot(entry))

            # 2. live files (drop stale live files if the extension changed)
            if existing:
                self._remove_stale(existing.master, live_master)
                self._remove_stale(existing.preview, live_preview)
            atomic_write_bytes(live_master, master_bytes)
            write_json(live_spec, spec)
            atomic_write_bytes(live_preview, preview_bytes)
            self._replace_parts(live_parts, {n: d for n, d in parts.items()})

            # 3. manifest
            assets[asset_id] = entry.to_dict()
            self.save_manifest(manifest)
            return entry

    def parts_dir(self, type: str, asset_id: str) -> Path:
        return self.root / TYPE_FOLDERS[type] / f"{asset_id}.parts"

    def _replace_parts(self, live_parts: Path, parts: dict[str, bytes]) -> None:
        if live_parts.is_dir():
            shutil.rmtree(live_parts)
        for pname, pdata in parts.items():
            atomic_write_bytes(live_parts / pname, pdata)

    def _remove_stale(self, old_rel: str, new_abs: Path) -> None:
        old = self.abs(old_rel)
        if old != new_abs and old.is_file():
            old.unlink()

    # ---- revert ------------------------------------------------------------
    def revert(self, asset_id: str, revision: int | str) -> AssetEntry:
        """Point the asset back at an earlier revision.

        Live files and metadata are restored from history/<id>/rNNN/. History is never
        deleted; the next generation still gets a fresh, higher revision number.
        """
        n = parse_revision(revision)
        with _lock:
            manifest = self.load_manifest()
            assets = manifest["assets"]
            if asset_id not in assets:
                raise NotFoundError(f"No asset named {asset_id!r}.")
            entry = AssetEntry.from_dict(assets[asset_id])
            rec = next((r for r in entry.revisions if r["revision"] == n), None)
            if rec is None:
                have = ", ".join(rev_dirname(r["revision"]) for r in entry.revisions)
                raise NotFoundError(f"{asset_id!r} has no revision {rev_dirname(n)} (have: {have}).")
            src_master = self.abs(rec["master"])
            src_spec = self.abs(rec["source_spec"])
            src_preview = self.abs(rec["preview"])
            src_parts = [self.abs(r) for r in rec.get("parts", [])]
            for p in (src_master, src_spec, src_preview, *src_parts):
                if not p.is_file():
                    raise KilnError(f"History file missing: {self.rel(p)}; cannot revert.")

            folder = self.root / TYPE_FOLDERS[entry.type]
            live_master = folder / f"{asset_id}{src_master.suffix}"
            live_spec = folder / f"{asset_id}.spec.json"
            live_preview = self.root / "previews" / f"{asset_id}{src_preview.suffix}"

            self._remove_stale(entry.master, live_master)
            self._remove_stale(entry.preview, live_preview)
            atomic_write_bytes(live_master, src_master.read_bytes())
            atomic_write_bytes(live_spec, src_spec.read_bytes())
            atomic_write_bytes(live_preview, src_preview.read_bytes())
            live_parts = self.parts_dir(entry.type, asset_id)
            self._replace_parts(live_parts, {p.name: p.read_bytes() for p in src_parts})
            entry.parts = [self.rel(live_parts / p.name) for p in sorted(src_parts)]

            snap_path = self.abs(rec["dir"]) / "entry.json"
            if snap_path.is_file():
                snap = read_json(snap_path)
                for k in SNAPSHOT_FIELDS:
                    if k in snap:
                        setattr(entry, k, snap[k])
            entry.master = self.rel(live_master)
            entry.source_spec = self.rel(live_spec)
            entry.preview = self.rel(live_preview)
            entry.current_revision = n
            verdict = _latest_verdict(entry, n)
            if verdict is not None:  # approval belongs to a revision; restore it with that revision
                entry.needs_review = verdict != "approve"
            entry.updated = now_iso()
            assets[asset_id] = entry.to_dict()
            self.save_manifest(manifest)
            return entry

    # ---- status ------------------------------------------------------------
    # ---- derived-data updates ----------------------------------------------
    def update_dimensions(self, asset_id: str, values: dict[str, Any]) -> AssetEntry:
        """Merge derived facts (e.g. render results) into an asset's dimensions without
        creating a revision."""
        with _lock:
            manifest = self.load_manifest()
            if asset_id not in manifest["assets"]:
                raise NotFoundError(f"No asset named {asset_id!r}.")
            entry = AssetEntry.from_dict(manifest["assets"][asset_id])
            entry.dimensions = {**entry.dimensions, **values}
            entry.updated = now_iso()
            manifest["assets"][asset_id] = entry.to_dict()
            self.save_manifest(manifest)
            return entry

    # ---- delete ------------------------------------------------------------
    def delete(self, asset_id: str, purge_history: bool = False) -> dict[str, Any]:
        """Remove an asset: manifest entry, live files, parts, derived previews/exports.
        History is moved to history/_deleted/<id>_<timestamp>/ (recoverable) unless
        purge_history=true. Asset ids can't start with '_', so the trash never collides."""
        with _lock:
            manifest = self.load_manifest()
            assets = manifest["assets"]
            if asset_id not in assets:
                raise NotFoundError(f"No asset named {asset_id!r}.")
            entry = AssetEntry.from_dict(assets[asset_id])
            dependents = sorted(
                other for other, d in assets.items() if other != asset_id
                and self._spec_field(d.get("source_spec"), "variation_of") == asset_id
            )
            # manifest first: if file cleanup fails, the asset is already gone, not half-there
            del assets[asset_id]
            self.save_manifest(manifest)

            removed: list[str] = []
            for rel in (entry.master, entry.source_spec, entry.preview, *entry.parts):
                f = self.abs(rel)
                if f.is_file():
                    f.unlink()
                    removed.append(rel)
            pdir = self.parts_dir(entry.type, asset_id)
            if pdir.is_dir():
                shutil.rmtree(pdir)
            # derived files: previews/<id>.* and exports/<sub>/<id>.* ('.' can't occur in ids)
            derived = list((self.root / "previews").glob(f"{asset_id}.*"))
            derived += list((self.root / "exports").glob(f"*/{asset_id}.*"))
            for f in derived:
                if f.is_file():
                    f.unlink()
                    removed.append(self.rel(f))
                elif f.is_dir():  # e.g. exports/music/<id>.stems/
                    shutil.rmtree(f)
                    removed.append(self.rel(f) + "/")

            hdir = self.history_dir(asset_id)
            history = None
            if hdir.is_dir():
                if purge_history:
                    shutil.rmtree(hdir)
                    history = "purged"
                else:
                    stamp = now_iso().replace(":", "").replace("-", "").replace("+0000", "Z")
                    dest = self.root / "history" / "_deleted" / f"{asset_id}_{stamp}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    write_json(hdir / "entry_at_delete.json", entry.to_dict())
                    shutil.move(str(hdir), str(dest))
                    history = self.rel(dest)
            return {"deleted": asset_id, "type": entry.type, "files_removed": sorted(removed),
                    "history": history, "variations_left_behind": dependents}

    def _spec_field(self, spec_rel: str | None, key: str) -> Any:
        if not spec_rel or not self.abs(spec_rel).is_file():
            return None
        try:
            return read_json(self.abs(spec_rel)).get(key)
        except (ValueError, OSError):
            return None

    def mark_revision(self, asset_id: str, revision: int, **fields: Any) -> None:
        """Add extra fields (e.g. patch info) to a revision's history record."""
        with _lock:
            manifest = self.load_manifest()
            entry = AssetEntry.from_dict(manifest["assets"][asset_id])
            for r in entry.revisions:
                if r["revision"] == revision:
                    r.update(fields)
            manifest["assets"][asset_id] = entry.to_dict()
            self.save_manifest(manifest)

    # ---- token log -----------------------------------------------------------
    def log_tokens(self, asset_id: str, tokens: int, role: str = "", note: str = "") -> dict[str, Any]:
        """Record caller-reported token spend for an asset (Kiln can't measure it itself).
        Appends to history/<id>/tokens.json and adds to the current revision's `tokens`."""
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise KilnError("tokens must be a non-negative integer.")
        with _lock:
            entry = self.get(asset_id)
            rev = entry.current_revision
            path = self.history_dir(asset_id) / "tokens.json"
            log = self._read_token_log(path)
            log.append({"tokens": tokens, "role": role, "note": note,
                        "revision": rev, "at": now_iso()})
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, log)
            cur = next((r.get("tokens", 0) for r in entry.revisions if r["revision"] == rev), 0)
            self.mark_revision(asset_id, rev, tokens=cur + tokens)
        return {"asset_id": asset_id, "logged": tokens, "tokens_total": sum(x["tokens"] for x in log)}

    @staticmethod
    def _read_token_log(path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        try:
            data = read_json(path)
        except (ValueError, OSError):
            return []
        return data if isinstance(data, list) else []

    def asset_tokens_total(self, asset_id: str) -> int:
        """Sum of tokens logged for the asset (0 if none)."""
        log = self._read_token_log(self.history_dir(asset_id) / "tokens.json")
        return sum(int(x.get("tokens", 0)) for x in log)

    # ---- review ------------------------------------------------------------
    def set_review(self, asset_id: str, verdict: str, note: str = "",
                   revision: int | None = None) -> AssetEntry:
        """Record a human verdict on the asset's current revision: 'approve', 'redo', or
        'comment' (a note that leaves needs_review unchanged). Metadata only, no new revision.
        A stale revision number is rejected; re-sending the same verdict+note is a no-op."""
        if verdict not in ("approve", "redo", "comment"):
            raise KilnError(f"verdict must be 'approve', 'redo' or 'comment', got {verdict!r}.")
        with _lock:
            manifest = self.load_manifest()
            assets = manifest["assets"]
            if asset_id not in assets:
                raise NotFoundError(f"No asset named {asset_id!r}.")
            entry = AssetEntry.from_dict(assets[asset_id])
            if revision is not None and parse_revision(revision) != entry.current_revision:
                raise KilnError(
                    f"{asset_id!r}: verdict is for {rev_dirname(parse_revision(revision))} but the "
                    f"current revision is {rev_dirname(entry.current_revision)}; not applied."
                )
            same = [r for r in entry.reviews if r.get("revision") == entry.current_revision]
            if same and same[-1].get("verdict") == verdict and same[-1].get("note") == note:
                return entry  # already recorded (notes pasted again)
            entry.reviews.append({"revision": entry.current_revision, "verdict": verdict,
                                  "note": note, "at": now_iso()})
            if verdict != "comment":
                entry.needs_review = verdict != "approve"
            entry.updated = now_iso()
            assets[asset_id] = entry.to_dict()
            self.save_manifest(manifest)
            return entry

    @staticmethod
    def _style_summary(style: dict[str, Any]) -> dict[str, Any]:
        sm = style_mod
        out: dict[str, Any] = {"version": style["version"], "kind": style.get("kind"),
                               "name": style.get("name"), "sections": [s for s in sm.SECTIONS if s in style]}
        if "pixel" in style:
            pal = sm.pixel_palette(style)
            out.update(palette=f"{pal['name']} ({len(pal['colors'])} colors)",
                       pixel_scale=sm.pixel_scale(style), light_direction=sm.light_direction(style))
        if style.get("review"):
            out["review"] = style["review"]
        out["loudness_target_lufs"] = sm.audio_style(style)["loudness_target_lufs"]
        if "3d" in style:
            t = sm.style_3d(style)
            out["3d"] = f"{t['units']}, up={t['up_axis']}"
        return out

    def status(self) -> dict[str, Any]:
        if not self.is_initialized():
            return {"initialized": False, "root": str(self.root)}
        manifest = self.load_manifest()
        style = self.load_style()
        entries = [AssetEntry.from_dict(d) for d in manifest["assets"].values()]
        by_type = {t: 0 for t in ASSET_TYPES}
        missing: list[str] = []
        for e in entries:
            by_type[e.type] = by_type.get(e.type, 0) + 1
            for rel in (e.master, e.source_spec, e.preview, *e.parts):
                if not self.abs(rel).is_file():
                    missing.append(rel)
        missing_folders = [f for f in FOLDERS if not (self.root / f).is_dir()]
        return {
            "initialized": True,
            "root": str(self.root),
            "project": manifest.get("project"),
            "asset_count": len(entries),
            "by_type": by_type,
            "total_revisions": sum(len(e.revisions) for e in entries),
            "needs_review": sorted(e.id for e in entries if e.needs_review),
            "missing_files": missing,
            "missing_folders": missing_folders,
            "style": self._style_summary(style),
            "default_style": self._default_style() or None,
        }


def _snapshot(entry: AssetEntry) -> dict[str, Any]:
    d = entry.to_dict()
    for k in ("revisions", "current_revision", "created", "updated", "parts", "reviews"):
        d.pop(k, None)
    d["revision"] = entry.current_revision
    return d


def _latest_verdict(entry: AssetEntry, revision: int) -> str | None:
    for r in reversed(entry.reviews):
        if r.get("revision") == revision and r.get("verdict") != "comment":
            return r.get("verdict")
    return None


def parse_filter(text: str):
    """Filter syntax: space-separated terms, all must match.

    key:value  -> type:, category:, tag:, license:, needs_review:true|false
    bare word  -> substring of id, description, category or any tag
    """
    terms = (text or "").split()
    checks = []
    for term in terms:
        key, sep, val = term.partition(":")
        key, val = key.lower(), val.lower()
        if sep and key == "type":
            if val not in TYPE_FOLDERS:
                raise KilnError(f"Unknown type {val!r} in filter; expected one of {list(ASSET_TYPES)}.")
            checks.append(lambda e, v=val: e.type == v)
        elif sep and key == "category":
            checks.append(lambda e, v=val: e.category.lower() == v)
        elif sep and key == "tag":
            checks.append(lambda e, v=val: v in e.tags)
        elif sep and key == "license":
            checks.append(lambda e, v=val: e.license.lower() == v)
        elif sep and key == "needs_review":
            if val not in {"true", "false"}:
                raise KilnError("needs_review filter must be true or false.")
            checks.append(lambda e, v=(val == "true"): e.needs_review is v)
        elif sep:
            raise KilnError(
                f"Unknown filter key {key!r}; use type, category, tag, license, needs_review."
            )
        else:
            w = term.lower()
            checks.append(
                lambda e, w=w: w in e.id
                or w in e.description.lower()
                or w in e.category.lower()
                or any(w in t for t in e.tags)
            )
    return lambda e: all(c(e) for c in checks)


def asset_tokens_total(project: Project, asset_id: str) -> int:
    """Total caller-reported tokens logged for an asset (used by limits)."""
    return project.asset_tokens_total(asset_id)
