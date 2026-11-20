"""Asset library: search, fetch (GitHub API / local inbox), verify CC0, index, find, use, credits.

Layout under <project>/library/:
    kenney/<pack>/            unzipped Kenney packs (+ .kiln_pack.json: source, sha, verification)
    local/<pack>/             other packs from the inbox
    inbox/                    zips or folders you download by hand
    sheets/                   contact sheets per pack/type and per category
    catalog.json              cached remote catalog (24 h)
    library.json              index of every usable file
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .. import style as style_mod
from ..project import Project
from ..util import KilnError, atomic_write_bytes, now_iso, read_json, validate_name, write_json
from . import remote

CATALOG_TTL_S = 24 * 3600
MAX_UNZIPPED = 1024 * 1024 * 1024
MAX_FILES = 50_000
PACK_META = ".kiln_pack.json"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
VECTOR_EXT = {".svg"}
AUDIO_EXT = {".ogg", ".wav", ".mp3", ".flac"}
MODEL_EXT = {".glb", ".gltf", ".obj", ".fbx", ".dae"}
FONT_EXT = {".ttf", ".otf"}
LICENSE_NAMES = re.compile(r"^(licen[cs]e|copying|readme)[^/]*$", re.I)

TOKENS = {
    "tile": {"tile", "tiles", "tileset", "tilesets", "tilemap", "terrain", "ground", "platform",
             "platforms"},
    "ui": {"ui", "interface", "button", "buttons", "cursor", "cursors", "icon", "icons", "hud",
           "panel", "menu", "gui", "crosshair", "crosshairs"},
    "background": {"background", "backgrounds", "bg", "sky", "skybox", "parallax"},
    "texture": {"texture", "textures", "material", "materials", "colormap"},
    "music": {"music", "song", "theme", "loop", "loops", "jingle", "jingles"},
    "meta": {"screenshot", "screenshots", "splash", "logo", "preview", "previews", "thumbnail"},
}
SYNONYMS = {
    "coin": {"coin", "coins", "gold", "pickup", "collect", "money"},
    "pickup": {"pickup", "collect", "coin", "item", "powerup"},
    "jump": {"jump", "hop", "bounce"},
    "hit": {"hit", "impact", "punch", "hurt", "damage"},
    "explosion": {"explosion", "explode", "boom", "blast"},
    "step": {"step", "footstep", "footsteps", "walk"},
    "footstep": {"step", "footstep", "footsteps", "walk"},
    "platformer": {"platformer", "platform", "jump", "tile", "tiles"},
    "tileset": {"tile", "tiles", "tileset", "terrain", "ground", "block", "blocks"},
    "button": {"button", "buttons", "ui", "click"},
    "click": {"click", "select", "button", "ui"},
}
TYPE_WORDS = {
    "sfx": {"sound", "sounds", "sfx", "audio", "effect", "noise"},
    "music": {"music", "song", "track", "theme", "loop"},
    "tile": {"tile", "tiles", "tileset", "tilemap"},
    "ui": {"ui", "button", "icon", "cursor", "hud", "interface"},
    "sprite": {"sprite", "sprites", "character"},
    "model": {"model", "models", "3d", "mesh"},
    "background": {"background", "backdrop", "sky"},
    "texture": {"texture", "material"},
}
SEARCH_TYPES = {"sprites": {"sprite", "vector"}, "tiles": {"tile"}, "ui": {"ui"},
                "audio": {"sfx", "music"}, "models": {"model"}, "textures": {"texture"},
                "backgrounds": {"background"}, "any": None}
STOP = {"a", "an", "the", "for", "of", "with", "and", "to", "in", "on", "my", "some", "x"}


def tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t and not t.isdigit()]


def classify(rel: str) -> str:
    """Asset type from extension + path words. 'meta'/'code' are not usable assets."""
    p = Path(rel)
    ext = p.suffix.lower()
    toks = set(tokens(str(p.with_suffix(""))))
    if ext in AUDIO_EXT:
        return "music" if toks & TOKENS["music"] else "sfx"
    if ext in MODEL_EXT:
        return "model"
    if ext in FONT_EXT:
        return "font"
    if ext in VECTOR_EXT:
        return "vector"
    if ext in IMAGE_EXT:
        if toks & TOKENS["meta"] or (len(p.parts) == 1 and p.stem.lower() in ("icon", "preview")):
            return "meta"
        for t in ("tile", "ui", "background", "texture"):
            if toks & TOKENS[t]:
                return t
        return "sprite"
    return "code"


def pack_slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    s = re.sub(r"^[^a-z]+", "", s)
    return validate_name(s[:64].rstrip("_") or "pack", "pack name")


class Library:
    def __init__(self, project: Project):
        self.p = project
        self.root = project.root / "library"
        self.root.mkdir(parents=True, exist_ok=True)
        self.polite = remote.Polite(self.root)

    # ---- paths / meta ---------------------------------------------------------------------
    @property
    def index_path(self) -> Path:
        return self.root / "library.json"

    def pack_dirs(self) -> list[Path]:
        out = []
        for src in ("kenney", "quaternius", "local"):
            d = self.root / src
            if d.is_dir():
                out += sorted(x for x in d.iterdir() if x.is_dir() and (x / PACK_META).is_file())
        return out

    def pack_dir(self, pack: str) -> Path:
        for d in self.pack_dirs():
            if d.name == pack:
                return d
        raise KilnError(f"No downloaded pack named {pack!r}. Fetched: "
                        f"{[d.name for d in self.pack_dirs()] or 'none'}.")

    def meta(self, d: Path) -> dict:
        return read_json(d / PACK_META)

    def save_meta(self, d: Path, m: dict) -> None:
        write_json(d / PACK_META, m)

    def load_index(self) -> dict:
        if not self.index_path.is_file():
            return {"version": 1, "packs": {}, "files": [], "references": []}
        return read_json(self.index_path)

    # ---- catalog / search ----------------------------------------------------------------------
    def catalog(self, refresh: bool = False) -> dict:
        path = self.root / "catalog.json"
        if path.is_file() and not refresh:
            cat = read_json(path)
            if time.time() - cat.get("fetched_epoch", 0) < CATALOG_TTL_S:
                return cat
        packs = []
        for owner in sorted(remote.ALLOWED_OWNERS):
            repos = self.polite.json(f"{remote.API}/users/{owner}/repos?per_page=100&sort=updated")
            for r in repos:
                if not r["name"].lower().startswith("starter-kit"):
                    continue  # only repos that ship CC0 game assets
                tree = self.polite.json(f"{remote.API}/repos/{r['full_name']}/git/trees/"
                                        f"{r['default_branch']}?recursive=1")
                files = [t["path"] for t in tree.get("tree", []) if t["type"] == "blob"]
                counts: dict[str, int] = {}
                for f in files:
                    c = classify(f)
                    if c not in ("code", "meta", "font"):
                        counts[c] = counts.get(c, 0) + 1
                dirs = {f.split("/")[0].lower() for f in files if "/" in f}
                tags = sorted((set(tokens(r["name"])) - {"starter", "kit"})
                              | {d for d in dirs if d in ("sprites", "sounds", "audio", "models",
                                                          "textures", "vector", "fonts")}
                              | set(tokens(r.get("description") or "")))
                packs.append({
                    "name": pack_slug(r["name"]), "repo": r["full_name"],
                    "page_url": r["html_url"], "description": r.get("description") or "",
                    "default_branch": r["default_branch"], "size_kb": r["size"],
                    "repo_license": (r.get("license") or {}).get("spdx_id"),
                    "source": "github", "tags": tags, "counts": counts,
                    "file_count": sum(counts.values()), "tile_size": None,
                    "pushed_at": r.get("pushed_at")})
        try:
            for q in remote.quaternius_catalog(self.polite):
                packs.append({
                    "name": "quaternius_" + pack_slug(q["slug"]), "page_url": q["page_url"],
                    "description": q["title"], "source": "quaternius",
                    "repo_license": "CC0-1.0 (stated on site)",
                    "tags": sorted(set(tokens(q["title"])) | {t for tag in q["tags"]
                                                              for t in tokens(tag)}),
                    "counts": {}, "file_count": None, "tile_size": None})
        except KilnError as exc:
            packs.append({"name": "quaternius_unavailable", "page_url": remote.QUATERNIUS,
                          "description": f"catalog fetch failed: {exc}", "source": "quaternius",
                          "tags": [], "counts": {}, "file_count": None, "tile_size": None})
        cat = {"fetched_epoch": time.time(), "fetched_at": now_iso(), "packs": packs}
        write_json(path, cat)
        return cat

    def inbox_items(self) -> list[Path]:
        inbox = self.root / "inbox"
        (inbox / "packs").mkdir(parents=True, exist_ok=True)
        return sorted(x for d in (inbox, inbox / "packs") for x in d.iterdir()
                      if not x.name.startswith(".") and x.name != "packs"
                      and ((x.is_file() and x.suffix.lower() == ".zip") or x.is_dir()))

    def sync_inbox(self) -> list[dict]:
        """Fetch + verify every new zip/folder in library/inbox/packs/ (automatic indexing)."""
        out = []
        known = {self.meta(d).get("source_url") for d in self.pack_dirs()}
        known_sha = {self.meta(d).get("zip_sha256") for d in self.pack_dirs()}
        for item in sorted((self.root / "inbox" / "packs").glob("*")) if (
                self.root / "inbox" / "packs").is_dir() else []:
            if item.name.startswith(".") or not (item.is_dir() or item.suffix.lower() == ".zip"):
                continue
            ref = f"inbox:packs/{item.name}"
            if ref in known and item.is_dir():
                continue
            if item.is_file() and hashlib.sha256(item.read_bytes()).hexdigest() in known_sha:
                continue
            try:
                f = self._fetch_inbox(ref)
                v = self.verify(f["pack"])
                out.append({"pack": f["pack"], "verified": v["verified"],
                            "license": v["license"], "reason": v["reason"]})
            except KilnError as exc:
                out.append({"item": item.name, "error": str(exc)})
        return out

    def inbox_pending(self) -> bool:
        d = self.root / "inbox" / "packs"
        if not d.is_dir():
            return False
        known = {self.meta(x).get("source_url") for x in self.pack_dirs()}
        return any(f"inbox:packs/{x.name}" not in known for x in d.iterdir()
                   if not x.name.startswith(".") and (x.is_dir() or x.suffix.lower() == ".zip"))

    def search(self, query: str = "", type: str = "any", refresh: bool = False) -> dict:
        if type not in SEARCH_TYPES:
            raise KilnError(f"type must be one of {list(SEARCH_TYPES)}.")
        want = SEARCH_TYPES[type]
        cat = self.catalog(refresh)
        idx = self.load_index()
        local = {d.name: self.meta(d) for d in self.pack_dirs()}
        rows = []
        for pk in cat["packs"]:
            lm = local.get(pk["name"], {})
            rows.append({**pk, "fetched": pk["name"] in local,
                         "verified": lm.get("verification", {}).get("ok"),
                         "tile_size": idx.get("packs", {}).get(pk["name"], {}).get("tile_size")})
        for item in self.inbox_items():
            name = pack_slug(item.stem)
            rows.append({"name": name, "page_url": f"inbox:{item.name}", "source": "inbox",
                         "description": "downloaded by hand", "tags": tokens(item.stem),
                         "counts": {}, "file_count": None, "tile_size": None,
                         "fetched": name in local,
                         "verified": local.get(name, {}).get("verification", {}).get("ok")})
        for name, m in local.items():  # fetched packs no longer in catalog/inbox
            if not any(r["name"] == name for r in rows):
                ip = idx.get("packs", {}).get(name, {})
                rows.append({"name": name, "page_url": m.get("source_url"), "source": m["source"],
                             "description": "", "tags": ip.get("tags", []),
                             "counts": ip.get("by_type", {}), "file_count": ip.get("file_count"),
                             "tile_size": ip.get("tile_size"), "fetched": True,
                             "verified": m.get("verification", {}).get("ok")})
        q = set(tokens(query))
        q |= {s for t in list(q) for s in SYNONYMS.get(t, ())}
        out = []
        for r in rows:
            if want is not None and r["counts"] and not any(r["counts"].get(t) for t in want):
                continue
            hay = set(r["tags"]) | set(tokens(r["name"])) | set(tokens(r["description"]))
            score = len(q & hay) if q else 1
            if q and not score and r["source"] != "inbox":
                continue
            out.append({**r, "score": score})
        out.sort(key=lambda r: (-r["score"], -(r["file_count"] or 0)))
        keep = ("name", "source", "page_url", "tags", "counts", "file_count", "tile_size",
                "description", "fetched", "verified", "score")
        return {"query": query, "type": type, "catalog_fetched_at": cat["fetched_at"],
                "results": [{k: r.get(k) for k in keep} for r in out],
                "note": "Fetched automatically: Kenney GitHub starter kits, Quaternius packs. "
                        "kenney.nl and poly.pizza block bots: download those packs by hand into "
                        "library/inbox/packs/ (indexed automatically)."}

    # ---- fetch ---------------------------------------------------------------------------------
    def fetch(self, pack_url: str) -> dict:
        if pack_url.startswith("inbox:") or not re.match(r"^https?://", pack_url):
            return self._fetch_inbox(pack_url)
        if re.match(r"^https?://(www\.)?quaternius\.com/", pack_url):
            return self._fetch_quaternius(pack_url.replace("http://", "https://").replace(
                "://www.", "://"))
        owner, repo = remote.parse_repo(pack_url)
        name = pack_slug(repo)
        dest = self.root / "kenney" / name
        if (dest / PACK_META).is_file():
            m = self.meta(dest)
            return {"pack": name, "cached": True, "path": self.p.rel(dest),
                    "files": m.get("file_count"), "verified": m.get("verification", {}).get("ok"),
                    "next": None if m.get("verification") else "library_verify"}
        info = self.polite.json(f"{remote.API}/repos/{owner}/{repo}")
        branch = info["default_branch"]
        commit = self.polite.json(f"{remote.API}/repos/{owner}/{repo}/commits/{branch}")["sha"]
        tmp, dl = remote.download_to_temp(self.polite,
                                          f"{remote.API}/repos/{owner}/{repo}/zipball/{commit}")
        try:
            n = self._extract(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        meta = {"pack": name, "source": "github", "source_url": info["html_url"],
                "repo": info["full_name"], "commit": commit, "zip_sha256": dl["sha256"],
                "zip_bytes": dl["bytes"], "fetched_at": now_iso(), "file_count": n,
                "author": "Kenney (www.kenney.nl)" if owner.lower() == "kenneynl" else owner}
        self.save_meta(dest, meta)
        return {"pack": name, "cached": False, "path": self.p.rel(dest), "files": n,
                "commit": commit[:12], "zip_bytes": dl["bytes"], "next": "library_verify"}

    def _fetch_quaternius(self, page_url: str) -> dict:
        slug = pack_slug(Path(page_url).stem)
        name = f"quaternius_{slug}"
        dest = self.root / "quaternius" / name
        if (dest / PACK_META).is_file():
            m = self.meta(dest)
            return {"pack": name, "cached": True, "path": self.p.rel(dest),
                    "files": m.get("file_count"), "verified": m.get("verification", {}).get("ok"),
                    "next": None if m.get("verification") else "library_verify"}
        info = remote.quaternius_pack_info(self.polite, page_url)
        top = remote.drive_list(self.polite, info["folder"])
        prefs = (("gltf", "glb"), ("fbx",), ("obj",))
        chosen = None
        for words in prefs:
            chosen = next((e for e in top if e["folder"]
                           and any(w in e["title"].lower() for w in words)), None)
            if chosen:
                break
        files: list[tuple[str, str]] = []  # (relative path, drive id)

        def walk(folder_id: str, prefix: str, depth: int) -> None:
            for e in remote.drive_list(self.polite, folder_id):
                if e["folder"]:
                    if depth < 2:
                        walk(e["id"], f"{prefix}{e['title']}/", depth + 1)
                elif Path(e["title"]).suffix.lower() in (MODEL_EXT | IMAGE_EXT | {".mtl", ".bin"}):
                    files.append((prefix + e["title"], e["id"]))
                if len(files) > 600:
                    raise KilnError("Pack has too many files to fetch one by one; download it "
                                    "by hand into library/inbox/packs/.")

        if chosen:
            walk(chosen["id"], f"{chosen['title']}/", 0)
        else:  # files at top level
            files = [(e["title"], e["id"]) for e in top if not e["folder"]
                     and Path(e["title"]).suffix.lower() in (MODEL_EXT | IMAGE_EXT | {".mtl"})]
        if not any(Path(f).suffix.lower() in MODEL_EXT for f, _ in files):
            raise KilnError("No glTF/FBX/OBJ files found in the pack's Drive folder; download it "
                            "by hand into library/inbox/packs/.")
        tmp = self.root / ".staging" / name
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        root = tmp.resolve()
        total = 0
        for i, (rel, fid) in enumerate(files):
            safe = "/".join(pack_slug(x) if i < len(rel.split("/")) - 1 else x.replace("/", "_")
                            for i, x in enumerate(rel.split("/")))
            target = (tmp / safe).resolve()
            if root not in target.parents:
                raise KilnError(f"Unsafe file name in Drive folder: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                total += remote.drive_download(self.polite, fid, target)["bytes"]
            except KilnError:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
        if info["cc0"]:
            (tmp / "License.txt").write_text(
                f"License stated on {page_url}:\nCC0 1.0 Universal "
                "(https://creativecommons.org/publicdomain/zero/1.0/)\nAuthor: Quaternius\n")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(tmp), str(dest))
        meta = {"pack": name, "source": "quaternius", "source_url": page_url,
                "drive_folder": info["folder"], "format_folder": chosen["title"] if chosen else None,
                "fetched_at": now_iso(), "file_count": len(files), "bytes": total,
                "author": "Quaternius (quaternius.com)"}
        self.save_meta(dest, meta)
        return {"pack": name, "cached": False, "path": self.p.rel(dest), "files": len(files),
                "bytes": total, "format": meta["format_folder"], "next": "library_verify"}

    def _fetch_inbox(self, ref: str) -> dict:
        name_part = ref[len("inbox:"):] if ref.startswith("inbox:") else ref
        src = Path(name_part).expanduser()
        if not src.is_absolute():
            src = self.root / "inbox" / name_part
        if not src.exists():
            raise KilnError(f"Not in the inbox: {src}. Download packs by hand into "
                            f"{self.p.rel(self.root / 'inbox')}/.")
        name = pack_slug(src.stem if src.is_file() else src.name)
        raw = src.read_bytes() if src.is_file() else None
        sha = hashlib.sha256(raw).hexdigest() if raw else None
        for d in self.pack_dirs():
            if d.name == name and (not sha or self.meta(d).get("zip_sha256") == sha):
                m = self.meta(d)
                return {"pack": name, "cached": True, "path": self.p.rel(d),
                        "files": m.get("file_count"),
                        "verified": m.get("verification", {}).get("ok")}
        tmpdir = self.root / ".staging" / name
        if tmpdir.exists():
            shutil.rmtree(tmpdir)
        if src.is_file():
            n = self._extract(src, tmpdir)
        else:
            shutil.copytree(src, tmpdir, symlinks=False,
                            ignore=shutil.ignore_patterns(".*", "__MACOSX"))
            n = sum(1 for f in tmpdir.rglob("*") if f.is_file())
        lic_text = " ".join(f.read_text(errors="ignore")[:4000] for f in tmpdir.rglob("*")
                            if f.is_file() and LICENSE_NAMES.match(f.name))
        source = "kenney" if re.search(r"kenney", lic_text, re.I) else "local"
        dest = self.root / source / name
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmpdir), str(dest))
        author = ("Kenney (www.kenney.nl)" if source == "kenney" else
                  "Quaternius (quaternius.com)" if re.search(r"quaternius", lic_text, re.I)
                  else "unknown")
        meta = {"pack": name, "source": f"inbox/{source}",
                "source_url": ref if ref.startswith("inbox:") else f"inbox:{src.name}",
                "zip_sha256": sha, "fetched_at": now_iso(), "file_count": n, "author": author}
        self.save_meta(dest, meta)
        return {"pack": name, "cached": False, "path": self.p.rel(dest), "files": n,
                "next": "library_verify"}

    def _extract(self, zpath: Path, dest: Path) -> int:
        try:
            zf = zipfile.ZipFile(zpath)
        except zipfile.BadZipFile as exc:
            raise KilnError(f"Not a valid zip: {zpath.name}") from exc
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > MAX_FILES:
                raise KilnError("Zip has too many files.")
            if sum(i.file_size for i in infos) > MAX_UNZIPPED:
                raise KilnError("Zip is too large when unpacked.")
            names = [i.filename for i in infos]
            tops = {n.split("/")[0] for n in names}
            strip = len(tops) == 1 and all("/" in n for n in names)
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True)
            root = dest.resolve()
            n = 0
            for i in infos:
                rel = i.filename.split("/", 1)[1] if strip else i.filename
                if not rel or "__MACOSX" in rel or Path(rel).name.startswith("."):
                    continue
                if (i.external_attr >> 16) & 0o170000 == 0o120000:
                    continue  # symlink
                target = (dest / rel).resolve()
                if root not in target.parents:
                    raise KilnError(f"Unsafe path in zip: {i.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(i) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                n += 1
        return n

    # ---- verify ----------------------------------------------------------------------------------
    def verify(self, pack: str) -> dict:
        d = self.pack_dir(pack)
        m = self.meta(d)
        lic_files = sorted((f for f in d.rglob("*") if f.is_file() and LICENSE_NAMES.match(f.name)),
                           key=lambda f: (len(f.relative_to(d).parts),
                                          not f.name.lower().startswith("licen")))
        evidence, others, exceptions, candidates = None, [], [], []
        mit_evidence, notices = None, []
        mit_re = re.compile(r"(\bMIT License\b|Permission is hereby granted, free of charge)", re.I)
        cc0_re = re.compile(r"(creative\s*commons\s*(zero|0)|\bcc0\b|cc-?zero|"
                            r"creativecommons\.org/publicdomain/zero|public\s+domain)", re.I)
        bad_re = re.compile(r"\b(cc[- ]?by|attribution[- ]share|non-?commercial|cc[- ]?nc|"
                            r"all rights reserved|gpl)\b", re.I)
        for f in lic_files:
            if classify(str(f.relative_to(d))) == "font" or "font" in f.parent.name.lower():
                continue  # fonts are excluded from use, so their own license doesn't apply
            text = f.read_text(errors="ignore")
            for line in text.splitlines():
                ls = line.strip()
                if not ls:
                    continue
                if cc0_re.search(ls):
                    score = (2 * bool(re.search(r"publicdomain/zero", ls))
                             + bool(re.search(r"\bassets?\b", ls, re.I))
                             + bool(f.name.lower().startswith("licen")))
                    candidates.append((score, {"file": str(f.relative_to(d)), "quote": ls[:300]}))
                if mit_re.search(ls) and mit_evidence is None:
                    mit_evidence = {"file": str(f.relative_to(d)), "quote": ls[:300]}
                if re.match(r"^copyright\b", ls, re.I) and len(notices) < 5:
                    notices.append(ls[:200])
                if bad_re.search(ls):
                    others.append({"file": str(f.relative_to(d)), "line": ls[:200]})
                if re.search(r"\b(made by|by [A-Z][a-z]+ [A-Z][a-z]+|except|not included|"
                             r"excluding)\b", ls) and not cc0_re.search(ls):
                    exceptions.append({"file": str(f.relative_to(d)), "line": ls[:200]})
        if candidates:  # strongest statement: CC0 URL, mentions assets, in a LICENSE file
            evidence = max(candidates, key=lambda c: c[0])[1]
        license_id = ("CC0-1.0" if evidence is not None else
                      "MIT" if mit_evidence is not None else None)
        if evidence is None and mit_evidence is not None:
            evidence = mit_evidence
        ok = evidence is not None and not others
        # "Small Godot logo made by X" -> exclude files whose path contains "godot"
        logo_words = {w.lower() for e in exceptions
                      for w in re.findall(r"(\w+)\s+logo", e["line"], re.I)
                      if w.lower() not in ("small", "the", "a", "our", "this")}
        excluded = []
        for f in d.rglob("*"):
            if not f.is_file() or f.name == PACK_META:
                continue
            rel = str(f.relative_to(d))
            c = classify(rel)
            reason = None
            if c in ("code",):
                continue  # not an asset; never indexed
            if c == "meta":
                reason = "screenshot/splash/logo/preview, not a game asset"
            elif c == "font":
                reason = "fonts often carry their own license; not covered unless stated"
            elif exceptions and any(w in rel.lower() for w in ("logo", "splash", "icon.png")):
                reason = "named in a license exception"
            elif logo_words & set(tokens(rel)):
                reason = f"third-party logo named in the license ({', '.join(sorted(logo_words))})"
            if reason:
                excluded.append({"file": rel, "reason": reason})
        if evidence is None:
            reason = "no CC0, public-domain or MIT statement found in any license/readme file"
        elif others:
            reason = "license text also mentions a non-CC0/MIT license; refusing to guess"
        else:
            reason = None
        m["verification"] = {"ok": ok, "license": license_id if ok else None,
                             "mit_notice": notices if license_id == "MIT" else [],
                             "evidence": evidence, "conflicts": others[:10],
                             "exceptions": exceptions[:10], "excluded": excluded,
                             "license_files": [str(f.relative_to(d)) for f in lic_files],
                             "checked_at": now_iso(), "reason": reason}
        self.save_meta(d, m)
        return {"pack": pack, "verified": ok, "license": m["verification"]["license"],
                "evidence": evidence, "reason": reason, "conflicts": others[:5],
                "exceptions": exceptions[:5], "excluded_files": len(excluded),
                "next": "library_index" if ok else None}

    # ---- index -----------------------------------------------------------------------------------
    def index(self) -> dict:
        style = self.p.load_style()
        style_pal = {tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in style_mod.pixel_palette_colors(style)}
        inbox = self.sync_inbox()
        old = self.load_index()
        files, packs, skipped = [], {}, []
        for d in self.pack_dirs():
            m = self.meta(d)
            v = m.get("verification") or {}
            if not v.get("ok"):
                skipped.append({"pack": d.name, "reason": "not verified CC0/MIT (run library_verify)"
                                if not v else v.get("reason")})
                continue
            excluded = {e["file"] for e in v.get("excluded", [])}
            by_type: dict[str, int] = {}
            sizes: dict[tuple, int] = {}
            pack_files = []
            for f in sorted(d.rglob("*")):
                if not f.is_file() or f.name == PACK_META:
                    continue
                rel = str(f.relative_to(d))
                t = classify(rel)
                if t in ("code", "meta", "font") or rel in excluded:
                    continue
                rec = {"id": f"{d.name}/{rel}", "pack": d.name, "file": self.p.rel(f),
                       "type": t, "bytes": f.stat().st_size, "license": v["license"],
                       "tags": sorted(set(tokens(rel)) - {"png", "ogg", "wav", "glb"})}
                try:
                    rec.update(_file_info(f, t, style_pal))
                except Exception as exc:  # unreadable file: index it, but flag it
                    rec["error"] = str(exc)[:120]
                if rec.get("type") != t:
                    t = rec["type"]
                by_type[t] = by_type.get(t, 0) + 1
                if t == "tile" and rec.get("width") and rec["width"] == rec.get("height"):
                    sizes[(rec["width"],)] = sizes.get((rec["width"],), 0) + 1
                pack_files.append(rec)
            pack_files = _collapse_formats(pack_files)
            by_type = {}
            for r in pack_files:
                by_type[r["type"]] = by_type.get(r["type"], 0) + 1
            tile = max(sizes, key=sizes.get)[0] if sizes else None
            packs[d.name] = {"source": m["source"], "source_url": m.get("source_url"),
                             "author": m.get("author"), "commit": m.get("commit"),
                             "license": v["license"], "license_evidence": v.get("evidence"),
                             "license_notice": v.get("mit_notice", []),
                             "file_count": len(pack_files), "by_type": by_type,
                             "tile_size": tile, "tags": sorted({t for r in pack_files
                                                                for t in r["tags"]})[:60]}
            files += pack_files
        sheets = self._sheets(files, packs)
        idx = {"version": 1, "generated": now_iso(), "packs": packs, "files": files,
               "sheets": sheets, "references": old.get("references", [])}
        write_json(self.index_path, idx)
        return {"packs": {k: {"files": v["file_count"], "by_type": v["by_type"],
                              "tile_size": v["tile_size"]} for k, v in packs.items()},
                "files": len(files), "skipped": skipped, "inbox": inbox,
                "index": self.p.rel(self.index_path),
                "sheets": sheets}

    def _sheets(self, files: list[dict], packs: dict) -> dict:
        sdir = self.root / "sheets"
        if sdir.exists():
            shutil.rmtree(sdir)
        sdir.mkdir(parents=True)
        out: dict[str, list[str]] = {}
        groups: dict[str, list[dict]] = {}
        for r in files:
            groups.setdefault(f"{r['pack']}__{r['type']}", []).append(r)
            groups.setdefault(f"category__{r['type']}", []).append(r)
        for key, items in sorted(groups.items()):
            if key.startswith("category__") and len(packs) < 2:
                continue  # identical to the per-pack sheet
            paths = []
            for page, start in enumerate(range(0, len(items), 100)):
                img = contact_sheet(self.p, items[start:start + 100], key.replace("__", " / "))
                rel = f"library/sheets/{key}_{page + 1}.png"
                atomic_write_bytes(self.p.abs(rel), _png(img))
                paths.append(rel)
            out[key] = paths
        return out

    # ---- find ------------------------------------------------------------------------------------
    @property
    def find_log_path(self) -> Path:
        return self.root / "find_log.json"

    def find_record(self, asset_id: str) -> dict | None:
        """Latest library_find record for an asset id (library-first gate)."""
        if not self.find_log_path.is_file():
            return None
        recs = read_json(self.find_log_path).get(asset_id) or []
        return recs[-1] if recs else None

    def _log_find(self, asset_id: str, res: dict) -> dict:
        validate_name(asset_id, "asset id")
        log = read_json(self.find_log_path) if self.find_log_path.is_file() else {}
        rec = {"at": now_iso(), "query": res["query"], "types": res.get("types", []),
               "matches": [{"id": m["id"], "score": m["score"], "type": m["type"],
                            "license": m.get("license")} for m in res["matches"][:5]],
               "close_match": res.get("close_match"),
               "index_files": res.get("index_files", 0)}
        log.setdefault(asset_id, []).append(rec)
        log[asset_id] = log[asset_id][-10:]
        write_json(self.find_log_path, log)
        return rec

    def find(self, description: str, type: str | None = None, limit: int = 12,
             for_asset: str | None = None) -> dict:
        res = self._find(description, type, limit)
        if for_asset:
            res["recorded_for"] = for_asset
            self._log_find(for_asset, res)
        return res

    def _find(self, description: str, type: str | None = None, limit: int = 12) -> dict:
        synced = self.sync_inbox() if self.inbox_pending() else []
        if synced:
            self.index()
        idx = self.load_index()
        if not idx["files"]:
            return {"query": description, "types": [type] if type else [], "matches": [],
                    "close_match": None, "index_files": 0,
                    "note": "Library index is empty. library_search -> "
                            "library_fetch -> library_verify -> library_index."}
        q = [t for t in tokens(description) if t not in STOP]
        dims = re.search(r"(\d+)\s*[x×]\s*(\d+)", description.lower())
        want_types = {k for k, words in TYPE_WORDS.items() if set(q) & words}
        if type:
            want_types = {type}
        expanded = {t: (SYNONYMS.get(t, set()) | {t}) for t in q}
        scored = []
        hits: dict[str, int] = {}
        content_set = {t for t in q if not any(t in w for w in TYPE_WORDS.values())}
        for r in idx["files"]:
            ftoks = set(tokens(Path(r["file"]).stem))
            ptoks = set(r["tags"])
            s = 0.0
            h = 0
            for t, alts in expanded.items():
                if alts & ftoks:
                    s += 3 if t in ftoks else 2
                    h += t in content_set
                elif alts & ptoks:
                    s += 1
            if want_types:
                if r["type"] in want_types or (r["type"] == "vector" and "sprite" in want_types):
                    s += 2
                else:
                    s -= 4
            if dims:
                w, h = int(dims.group(1)), int(dims.group(2))
                if (r.get("width"), r.get("height")) == (w, h):
                    s += 3
                elif r["type"] in ("tile", "sprite", "ui") and r.get("width") is not None:
                    s -= 2
            if s > 0:
                scored.append((s, r))
                hits[r["id"]] = h if (not want_types or r["type"] in want_types) else 0
        scored.sort(key=lambda x: (-x[0], x[1]["file"]))
        top = [dict(r, score=round(s, 1)) for s, r in scored[:limit]]
        if dims:
            for r in top:
                r["fits_dims"] = (r.get("width"), r.get("height")) == (int(dims.group(1)),
                                                                       int(dims.group(2)))
        # close match: the file name covers most of the query's words (and the type fits)
        content = [t for t in q if not any(t in w for w in TYPE_WORDS.values())]
        need = max(1, math.ceil(0.6 * len(content))) if content else 99
        close = next((r["id"] for r in top if hits.get(r["id"], 0) >= need), None)
        res = {"query": description, "types": sorted(want_types), "matches": top,
               "close_match": close, "index_files": len(idx["files"])}
        if close:
            res["adapt"] = ("Close match: start from it instead of scripting from scratch. 3D: "
                            f"model_create(base='{close}', script=<changes>) or library_use import. "
                            "2D: library_use(mode='import') then sprite_revise.")
        if top:
            slug = re.sub(r"[^a-z0-9]+", "_", description.lower()).strip("_")[:50] or "query"
            rel = f"previews/library_find/{slug}.png"
            data = _png(contact_sheet(self.p, top, f"library_find: {description}", cell=96))
            atomic_write_bytes(self.p.abs(rel), data)
            res["contact_sheet"] = rel
            res["_png"] = data
        else:
            res["note"] = ("No good match. Per the library rule: search for a pack that fits, "
                           "or generate an original asset.")
        return res

    def lookup(self, file: str) -> dict:
        idx = self.load_index()
        for r in idx["files"]:
            if file in (r["id"], r["file"]) or r["file"].endswith("/" + file.lstrip("/")):
                return r
        raise KilnError(f"{file!r} is not in the library index (only verified CC0/MIT packs are "
                        "indexed). Use an id or path from library_find.")


# ---- helpers ------------------------------------------------------------------------------------

MODEL_PREF = (".glb", ".gltf", ".fbx", ".obj", ".dae")


def _collapse_formats(files: list[dict]) -> list[dict]:
    """One index entry per model: the same name in GLB/OBJ/FBX/DAE folders collapses to the
    preferred format (GLB first); the other copies stay on disk, listed in alt_formats."""
    groups: dict[str, list[dict]] = {}
    out = []
    for r in files:
        if r["type"] == "model":
            groups.setdefault(Path(r["file"]).stem.lower(), []).append(r)
        else:
            out.append(r)
    for recs in groups.values():
        recs.sort(key=lambda r: MODEL_PREF.index(Path(r["file"]).suffix.lower())
                  if Path(r["file"]).suffix.lower() in MODEL_PREF else 99)
        keep = dict(recs[0])
        if len(recs) > 1:
            keep["alt_formats"] = [r["file"] for r in recs[1:]]
        out.append(keep)
    return out


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _file_info(f: Path, t: str, style_pal: set) -> dict:
    if t in ("sprite", "tile", "ui", "background", "texture"):
        with Image.open(f) as im:
            im = im.convert("RGBA")
            w, h = im.size
            colors = im.getcolors(maxcolors=4096)
            info: dict[str, Any] = {"width": w, "height": h}
            if colors is None:
                info.update(colors=">4096", palette=[], fits_style_palette=False)
            else:
                opaque = sorted(((n, c) for n, c in colors if c[3] > 0), reverse=True)
                info["colors"] = len(opaque)
                info["palette"] = ["#%02x%02x%02x" % c[:3] for _, c in opaque[:16]]
                info["fits_style_palette"] = all(c[:3] in style_pal for _, c in opaque)
            return info
    if t in ("sfx", "music"):
        import soundfile as sf

        i = sf.info(str(f))
        dur = i.frames / i.samplerate
        return {"duration_s": round(dur, 3), "sample_rate": i.samplerate,
                "channels": i.channels, "type": "music" if dur > 20 and t == "sfx" else t}
    return {}


def _font(size=11):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def contact_sheet(p: Project, items: list[dict], title: str, cell: int = 72) -> Image.Image:
    cols = max(1, min(10, math.ceil(math.sqrt(len(items) * 1.6))))
    rows = math.ceil(len(items) / cols)
    pad, label_h, head = 6, 24, 20
    W = pad + cols * (cell + pad)
    H = head + rows * (cell + label_h + pad) + pad
    sheet = Image.new("RGBA", (W, H), (60, 60, 70, 255))
    d = ImageDraw.Draw(sheet)
    d.text((pad, 4), f"{title}  ({len(items)})", fill=(235, 235, 235, 255), font=_font(12))
    from ..image.preview import checker

    for i, r in enumerate(items):
        x = pad + (i % cols) * (cell + pad)
        y = head + (i // cols) * (cell + label_h + pad)
        thumb = _thumb(p, r, cell)
        sheet.paste(Image.alpha_composite(checker((cell, cell), 6), thumb), (x, y))
        name = Path(r["file"]).name
        name = name if len(name) <= 16 else name[:13] + "..."
        d.text((x, y + cell + 1), name, fill=(235, 235, 235, 255), font=_font(10))
        sub = (f"{r.get('width')}x{r.get('height')}" if r.get("width")
               else f"{r.get('duration_s', '?')}s" if r["type"] in ("sfx", "music") else r["type"])
        d.text((x, y + cell + 12), sub, fill=(170, 170, 180, 255), font=_font(9))
    return sheet


def _thumb(p: Project, r: dict, cell: int) -> Image.Image:
    out = Image.new("RGBA", (cell, cell), (0, 0, 0, 0))
    f = p.abs(r["file"])
    try:
        if r["type"] in ("sprite", "tile", "ui", "background", "texture"):
            with Image.open(f) as im:
                im = im.convert("RGBA")
                s = cell / max(im.size)
                if s >= 1:
                    k = max(1, int(s))
                    im = im.resize((im.width * k, im.height * k), Image.Resampling.NEAREST)
                else:
                    im.thumbnail((cell, cell), Image.Resampling.LANCZOS)
                out.paste(im, ((cell - im.width) // 2, (cell - im.height) // 2))
        elif r["type"] in ("sfx", "music"):
            import soundfile as sf

            x, _ = sf.read(str(f), dtype="float32", always_2d=True, frames=44100 * 20)
            mono = x.mean(axis=1)
            d = ImageDraw.Draw(out)
            d.rectangle([0, 0, cell, cell], fill=(20, 20, 26, 255))
            if len(mono):
                bins = np.array_split(np.abs(mono), cell)
                peak = max(1e-6, float(np.max(np.abs(mono))))
                for xi, b in enumerate(bins):
                    v = (float(b.max()) if len(b) else 0) / peak
                    hh = int(v * (cell / 2 - 4))
                    d.line([xi, cell // 2 - hh, xi, cell // 2 + hh], fill=(41, 173, 255, 255))
        else:
            d = ImageDraw.Draw(out)
            d.rectangle([0, 0, cell - 1, cell - 1], fill=(30, 30, 40, 255), outline=(90, 90, 100, 255))
            d.text((6, cell // 2 - 6), r["type"], fill=(220, 220, 220, 255), font=_font(11))
    except Exception:
        ImageDraw.Draw(out).text((4, 4), "?", fill=(255, 80, 80, 255))
    return out
