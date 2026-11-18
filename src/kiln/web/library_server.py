"""kiln-library-server: a LAN-only web page for browsing every asset Kiln has made.

Library root ($KILN_LIBRARY_ROOT, else $KILN_ROOT): either one Kiln project (a folder with
assets.json) or a folder of projects (each subfolder with its own assets.json). With $KILN_PROJECTS
set (and no $KILN_LIBRARY_ROOT) its projects are listed too. /api/assets?project=<name> and the
page's project selector (also ?project= in the page URL) show one project; default = all. Nothing
needs a login. The only writes: POST /api/asset/<project>/<id>/approve|reject {note} (review status) and /delete {confirm:true} (history kept in history/_deleted/),
guarded by a per-process CSRF token in the page + same-origin check). Only files that belong to assets are served: never anything
under a dot-folder (.kiln/ holds serve_token and mcp_token), never workers.json, never source
code. See docs/LIBRARY_WEB.md.
"""

from __future__ import annotations

import gzip
import hmac
import json
import mimetypes
import os
import re
import secrets
import socket
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from kiln.project import Project, last_reject_note, status_of
from kiln import style_lib
from kiln.util import KilnError

DEFAULT_PORT = 47655
STATIC = Path(__file__).resolve().parent / "static"
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# Top-level project folders whose files may be downloaded (everything an asset points at).
SERVE_DIRS = {"art", "audio", "textures", "models", "animations", "videos", "previews", "exports",
              "history"}
MIME = {".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".ogg": "audio/ogg",
        ".wav": "audio/wav", ".m4a": "audio/mp4", ".caf": "audio/x-caf", ".mid": "audio/midi",
        ".json": "application/json", ".blend": "application/octet-stream",
        ".js": "text/javascript", ".png": "image/png", ".gif": "image/gif",
        ".mp4": "video/mp4", ".webm": "video/webm"}

SECTIONS = [  # (key, label) in display order; assets map to exactly one
    ("sprites", "Sprites"), ("animations", "Animations"), ("ui", "UI"), ("tilesets", "Tilesets"),
    ("backgrounds", "Backgrounds"), ("textures", "Textures"), ("sfx", "Sound effects"),
    ("music", "Music"), ("samples", "Samples"), ("models", "3D models"),
    ("clips", "Animation clips"), ("videos", "Videos"),
]


def section_of(entry: dict) -> str:
    t = entry.get("type")
    if t == "sprite":
        return "animations" if entry.get("dimensions", {}).get("frames", 1) > 1 else "sprites"
    return {"ui": "ui", "tile": "tilesets", "background": "backgrounds", "texture": "textures",
            "sfx": "sfx", "music": "music", "sample": "samples", "model": "models",
            "animation": "clips", "video": "videos"}.get(t, "sprites")


class Library:
    """Discovers projects under the root and reads their manifests (cached by mtime)."""

    def __init__(self, root: Path, extra: Path | None = None):
        """extra: another folder of projects (e.g. $KILN_PROJECTS) listed after the root's."""
        self.root = root.resolve()
        self.extra = extra.resolve() if extra is not None else None
        self._cache: dict[str, tuple[float, dict]] = {}
        self._thumbs: dict[tuple, bytes] = {}
        self._lock = threading.Lock()

    def projects(self) -> dict[str, Path]:
        out: dict[str, Path] = {}
        if (self.root / "assets.json").is_file():
            out[self.root.name if PROJECT_RE.match(self.root.name) else "project"] = self.root
        for base in (self.root, self.extra):
            if base is not None and base.is_dir():
                for d in sorted(base.iterdir()):
                    if (d.is_dir() and not d.name.startswith(".") and PROJECT_RE.match(d.name)
                            and (d / "assets.json").is_file()):
                        out.setdefault(d.name, d)
        return out

    def manifest(self, key: str) -> dict:
        d = self.projects().get(key)
        if d is None:
            raise KeyError(key)
        f = d / "assets.json"
        mtime = f.stat().st_mtime
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] == mtime:
                return hit[1]
            try:
                data = json.loads(f.read_text())
            except (OSError, ValueError):
                data = {"assets": {}}
            self._cache[key] = (mtime, data)
            return data

    # ---- listing -------------------------------------------------------------------------
    def card(self, key: str, e: dict) -> dict:
        root = self.projects()[key]
        d = e.get("dimensions", {})
        sec = section_of(e)
        c = {"project": key, "id": e["id"], "type": e["type"], "section": sec,
             "category": e.get("category", ""), "description": e.get("description", ""),
             "tags": e.get("tags", []), "created": e.get("created"), "updated": e.get("updated"),
             "revision": e.get("current_revision"), "needs_review": e.get("needs_review", False),
             "status": status_of(e), "last_reject_note": last_reject_note(e),
             "license": e.get("license"), "dimensions": {
                 k: d[k] for k in ("width", "height", "frames", "durations_ms", "tile_size",
                                   "columns", "rows", "count", "duration_s", "tris", "key",
                                   "tempo", "loop_seconds", "dimensions_m", "fps") if k in d},
             "preview": self._url(key, e.get("preview"))}
        master = e.get("master")
        if sec in ("sprites", "animations", "ui", "tilesets", "backgrounds", "textures"):
            c["image"] = self._url(key, master)
        elif sec in ("sfx", "samples"):
            c["audio"] = self._url(key, master)
            ogg = f"exports/sfx/{e['id']}.ogg"
            c["audio_ogg"] = self._url(key, ogg) if (root / ogg).is_file() else None
        elif sec == "music":
            rendered = f"exports/music/{e['id']}.wav"
            if (root / rendered).is_file():
                c["audio"] = self._url(key, rendered)
            elif master and master.endswith((".wav", ".ogg")):
                c["audio"] = self._url(key, master)
            c["loop"] = True
            c["roll"] = self._url(key, e.get("preview"))
            c["duration_s"] = d.get("duration_s")
        elif sec == "models":
            glb = next((p for p in e.get("parts", []) if p.endswith(f"/{e['id']}.glb")), None)
            if glb is None and master and master.endswith((".glb", ".gltf")):
                glb = master
            c["glb"] = self._url(key, glb)
            c["thumb"] = f"/thumb/{urllib.parse.quote(key)}/{urllib.parse.quote(e['id'])}"
        elif sec == "videos":
            c["video"] = self._url(key, master)
            c["poster"] = self._url(key, e.get("preview"))
        return c

    def _ref(self, key: str, e: dict) -> dict:
        """A compact reference to an asset, for the links shown on videos and on linked assets."""
        c = self.card(key, e)
        thumb = c.get("thumb") or c.get("image") if c["section"] != "clips" else None
        return {"project": key, "id": e["id"], "type": e["type"], "section": c["section"],
                "thumb": thumb or c.get("poster") or c.get("preview")}

    def _url(self, key: str, rel: str | None) -> str | None:
        if not rel:
            return None
        return f"/f/{urllib.parse.quote(key)}/" + "/".join(urllib.parse.quote(p) for p in rel.split("/"))

    def listing(self, project: str | None = None) -> dict:
        """project: only that project's assets (KeyError if unknown); default = all."""
        names = list(self.projects())
        if project and project not in names:
            raise KeyError(project)
        cards = []
        for key in [project] if project else names:
            for e in self.manifest(key).get("assets", {}).values():
                try:
                    cards.append(self.card(key, e))
                except (KeyError, TypeError):
                    continue
        cards.sort(key=lambda c: c.get("updated") or c.get("created") or "", reverse=True)
        counts = {k: 0 for k, _ in SECTIONS}
        for c in cards:
            counts[c["section"]] += 1
        tags = sorted({t for c in cards for t in c["tags"]})
        return {"sections": [{"key": k, "label": lab, "count": counts[k]} for k, lab in SECTIONS],
                "projects": names, "project": project or "", "tags": tags, "assets": cards,
                "root": self.root.name}

    # ---- styles --------------------------------------------------------------------------
    def _style_dirs(self) -> dict[str, Path]:
        """style name -> folder, from each project's styles/ (on a clash, the copy with an example wins)."""
        out: dict[str, Path] = {}
        for d in self.projects().values():
            sd = d / "styles"
            if sd.is_dir():
                for f in sorted(sd.iterdir()):
                    if f.is_dir() and (f / "style.json").is_file() and PROJECT_RE.match(f.name):
                        old = out.get(f.name)  # prefer a copy with an example picture
                        if old is None or (not (old / style_lib.EXAMPLE).is_file()
                                           and (f / style_lib.EXAMPLE).is_file()):
                            out[f.name] = f
        return out

    def styles(self) -> dict:
        rows = []
        for name, f in sorted(self._style_dirs().items()):
            try:
                st = json.loads((f / "style.json").read_text())
            except (OSError, ValueError):
                continue
            guide = (f / "guide.md").read_text() if (f / "guide.md").is_file() else ""
            rows.append({"name": name, "description": style_lib._one_line(st, guide), "guide": guide,
                         "review": st.get("review", []),
                         "example": f"/style/{urllib.parse.quote(name)}/example.png"
                         if (f / style_lib.EXAMPLE).is_file() else None,
                         "say": f"use the {name} style"})
        return {"styles": rows}

    def style_example(self, name: str) -> Path | None:
        f = self._style_dirs().get(name)
        return f / style_lib.EXAMPLE if f and (f / style_lib.EXAMPLE).is_file() else None

    # ---- review (the only writes) --------------------------------------------------------
    def review(self, key: str, asset_id: str, verdict: str, note: str) -> dict:
        d = self.projects().get(key)
        if d is None or asset_id not in self.manifest(key).get("assets", {}):
            raise KeyError(asset_id)
        e = Project(d).set_review(asset_id, verdict, note)
        return {"project": key, "id": asset_id, "status": status_of(e),
                "needs_review": e.needs_review, "last_reject_note": last_reject_note(e)}

    def remove(self, key: str, asset_id: str) -> dict:
        """Delete an asset (history kept in history/_deleted/, recoverable)."""
        d = self.projects().get(key)
        if d is None or asset_id not in self.manifest(key).get("assets", {}):
            raise KeyError(asset_id)
        r = Project(d).delete(asset_id)
        self._thumbs.clear()
        return {"project": key, "deleted": asset_id, "files_removed": len(r["files_removed"]),
                "history": r["history"]}

    # ---- detail --------------------------------------------------------------------------
    def detail(self, key: str, asset_id: str) -> dict:
        m = self.manifest(key)
        e = m.get("assets", {}).get(asset_id)
        if e is None:
            raise KeyError(asset_id)
        root = self.projects()[key]
        spec = {}
        sp = e.get("source_spec")
        if sp and (root / sp).is_file() and self.allowed(key, sp):
            try:
                spec = json.loads((root / sp).read_text())
            except (OSError, ValueError):
                spec = {}
        files = []
        seen = set()
        for role, rel in [("master", e.get("master")), ("source spec", sp), ("preview", e.get("preview"))] + [
                ("part", p) for p in e.get("parts", [])]:
            if rel and rel not in seen and (root / rel).is_file() and self.allowed(key, rel):
                seen.add(rel)
                files.append({"role": role, "path": rel, "bytes": (root / rel).stat().st_size,
                              "url": self._url(key, rel)})
        for sub in ("exports", "previews"):  # exports and extra previews for this id
            base = root / sub
            if not base.is_dir():
                continue
            for f in sorted(base.rglob(f"{asset_id}*")):
                rel = f.relative_to(root).as_posix()
                if (f.is_file() and rel not in seen and self.allowed(key, rel)
                        and re.fullmatch(rf"{re.escape(asset_id)}(\.[A-Za-z0-9_.-]+)?", f.name)):
                    seen.add(rel)
                    files.append({"role": "export" if sub == "exports" else "preview", "path": rel,
                                  "bytes": f.stat().st_size, "url": self._url(key, rel)})
        variations = [{"id": a["id"], "preview": self._url(key, a.get("preview")),
                       "note": a.get("description", "")}
                      for a in m.get("assets", {}).values()
                      if self._variation_of(root, a) == asset_id]
        credits = {"license": e.get("license"), "source_url": e.get("source_url") or None,
                   "notes": e.get("notes") or None}
        if spec.get("kind") == "library_import":
            credits.update(pack=spec.get("pack"), author=spec.get("author"),
                           file=spec.get("file"), commit=spec.get("commit"),
                           pack_url=spec.get("pack_url"))
        if e.get("type") == "music" and e.get("dimensions", {}).get("soundfont"):
            credits["soundfont"] = ("Rendered with MuseScore_General (MIT): FluidR3 by Frank Wen, "
                                    "FluidR3Mono by Michael Cowgill, adaptation by S. Christian Collins")
        card = self.card(key, e)
        uses = []  # for a video: what it shows (missing ids are skipped)
        for role, ids in (e.get("links") or {}).items():
            for aid in ids:
                t = m.get("assets", {}).get(aid)
                if t is not None:
                    uses.append({"role": role, **self._ref(key, t)})
        seen_in = [self._ref(key, v) for v in m.get("assets", {}).values()
                   if v.get("type") == "video"
                   and any(asset_id in ids for ids in (v.get("links") or {}).values())]
        revs = [{"revision": r.get("revision"), "created": r.get("created"), "note": r.get("note", ""),
                 "preview": self._url(key, r.get("preview"))} for r in e.get("revisions", [])]
        return {**card, "files": files, "variations": variations, "credits": credits,
                "uses": uses, "seen_in": seen_in,
                "clip": ({k: spec[k] for k in ("fps", "frames", "loop", "units", "applies_to",
                                               "realized_by") if k in spec}
                         if e.get("type") == "animation" else None),
                "revisions": revs, "reviews": e.get("reviews", []),
                "notes": e.get("notes", ""), "source_spec_kind": spec.get("kind"),
                "pull": {"say": f"pull kiln asset {asset_id} into the app",
                         "project": key, "profile_hint": {
                             "ios_native": "Xcode/Swift app", "android": "Android app",
                             "godot": "Godot project", "unity": "Unity project"}}}

    @staticmethod
    def _variation_of(root: Path, a: dict) -> str | None:
        sp = a.get("source_spec")
        if not sp or not (root / sp).is_file():
            return None
        try:
            return json.loads((root / sp).read_text()).get("variation_of")
        except (OSError, ValueError):
            return None

    # ---- model thumbnails ----------------------------------------------------------------
    SHEET = {"tile": 160, "pad": 6, "lab_w": 90, "head": 74, "row": 180, "cols": 9}

    def model_thumb(self, key: str, asset_id: str) -> bytes | None:
        """Crop the textured front-right view out of a model's turntable contact sheet
        (layout fixed in kiln.model3d.ops.contact_sheet). None if the sheet looks different."""
        import io

        from PIL import Image

        e = self.manifest(key).get("assets", {}).get(asset_id)
        if not e or e.get("type") != "model":
            return None
        f = self.resolve(key, e.get("preview") or "")
        if f is None:
            return None
        ck = (key, asset_id, f.stat().st_mtime)
        with self._lock:
            if ck in self._thumbs:
                return self._thumbs[ck]
        g = self.SHEET
        try:
            with Image.open(f) as im:
                im.load()
                if im.width != g["lab_w"] + g["cols"] * (g["tile"] + g["pad"]) + g["pad"] or im.height < g["head"] + 3 * g["row"]:
                    return None
                x = g["lab_w"] + 1 * (g["tile"] + g["pad"])  # front-right
                y = g["head"] + 2 * g["row"]                  # textured row
                crop = im.crop((x, y, x + g["tile"], y + g["tile"])).convert("RGB")
        except (OSError, ValueError):
            return None
        buf = io.BytesIO()
        crop.resize((320, 320), Image.Resampling.LANCZOS).save(buf, "PNG", optimize=True)
        with self._lock:
            if len(self._thumbs) > 512:
                self._thumbs.clear()
            self._thumbs[ck] = buf.getvalue()
        return buf.getvalue()

    # ---- file access ---------------------------------------------------------------------
    def allowed(self, key: str, rel: str) -> bool:
        parts = Path(urllib.parse.unquote(rel)).parts
        if not parts or parts[0] not in SERVE_DIRS or any(p.startswith(".") or p in ("..", "")
                                                           for p in parts):
            return False
        if parts[-1].startswith("kiln_") or "token" in parts[-1].lower():
            return False
        return True

    def resolve(self, key: str, rel: str) -> Path | None:
        d = self.projects().get(key)
        if d is None or not self.allowed(key, rel):
            return None
        root = d.resolve()
        f = (root / urllib.parse.unquote(rel)).resolve()
        if root not in f.parents or not f.is_file():
            return None
        return f


class Handler(BaseHTTPRequestHandler):
    library: Library = None  # set on the subclass
    csrf: str = ""  # per-process token, embedded in the served page
    server_version = "kiln-library"

    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        body = json.dumps(obj).encode()
        extra = {"Cache-Control": "no-cache"}
        if len(body) > 2048 and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 5)
            extra["Content-Encoding"] = "gzip"
        self._send(code, body, "application/json", extra)

    MAX_BODY = 8192

    def do_POST(self) -> None:  # noqa: N802
        m = re.fullmatch(r"/api/asset/([^/]+)/([^/]+)/(approve|reject|delete)", urllib.parse.urlparse(self.path).path)
        if not m:
            return self._json({"error": "not found"}, 404)
        host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
        if (not hmac.compare_digest(self.headers.get("X-Kiln-CSRF", ""), self.csrf)
                or (origin is not None and urllib.parse.urlparse(origin).netloc != host)
                or self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")
                or not self.headers.get("Content-Type", "").startswith("application/json")):
            return self._json({"error": "forbidden"}, 403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 <= n <= self.MAX_BODY:
                return self._json({"error": "body too large"}, 413)
            body = json.loads(self.rfile.read(n) or b"{}")
            if m.group(3) == "delete":
                if not (isinstance(body, dict) and body.get("confirm") is True):
                    return self._json({"error": "confirm required"}, 400)
                return self._json(self.library.remove(urllib.parse.unquote(m.group(1)),
                                                      urllib.parse.unquote(m.group(2))))
            note = body.get("note", "") if isinstance(body, dict) else None
            if not isinstance(note, str) or len(note) > 2000:
                return self._json({"error": "note must be a string up to 2000 chars"}, 400)
            res = self.library.review(urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2)),
                                      "approve" if m.group(3) == "approve" else "redo", note.strip())
            return self._json(res)
        except KeyError:
            return self._json({"error": "not found"}, 404)
        except (KilnError, ValueError, OSError):
            return self._json({"error": "bad request"}, 400)

    do_HEAD = lambda self: self.do_GET()  # noqa: E731

    def do_GET(self) -> None:  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        path = u.path
        lib = self.library
        try:
            if path == "/health":
                return self._json({"kiln": "library", "ok": True, "projects": list(lib.projects())})
            if path == "/" or path == "/index.html":
                page = (STATIC / "index.html").read_bytes().replace(b"__KILN_CSRF__", self.csrf.encode())
                return self._send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            icons = {"/favicon.svg": ("favicon.svg", "image/svg+xml"),
                     "/favicon.ico": ("favicon.ico", "image/x-icon"),
                     "/favicon-32.png": ("favicon-32.png", "image/png"),
                     "/static/icon-180.png": ("icon-180.png", "image/png")}
            if path in icons:
                name, ctype = icons[path]
                return self._send(200, (STATIC / name).read_bytes(), ctype,
                                  {"Cache-Control": "public, max-age=86400"})
            if path == "/static/model-viewer.min.js":
                return self._send(200, (STATIC / "model-viewer.min.js").read_bytes(),
                                  "text/javascript", {"Cache-Control": "public, max-age=604800"})
            if path == "/api/styles":
                return self._json(lib.styles())
            m = re.fullmatch(r"/style/([^/]+)/example\.png", path)
            if m:
                f = lib.style_example(urllib.parse.unquote(m.group(1)))
                if f is None:
                    return self._json({"error": "not found"}, 404)
                return self._send(200, f.read_bytes(), "image/png", {"Cache-Control": "no-cache"})
            if path == "/api/assets":
                proj = (urllib.parse.parse_qs(u.query).get("project") or [""])[0]
                try:
                    return self._json(lib.listing(proj or None))
                except KeyError:
                    return self._json({"error": f"unknown project {proj!r}",
                                       "projects": list(lib.projects())}, 404)
            m = re.fullmatch(r"/api/asset/([^/]+)/([^/]+)", path)
            if m:
                return self._json(lib.detail(urllib.parse.unquote(m.group(1)),
                                             urllib.parse.unquote(m.group(2))))
            m = re.fullmatch(r"/thumb/([^/]+)/([^/]+)", path)
            if m:
                png = lib.model_thumb(urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2)))
                if png is None:
                    return self._json({"error": "not found"}, 404)
                return self._send(200, png, "image/png", {"Cache-Control": "public, max-age=300"})
            m = re.fullmatch(r"/f/([^/]+)/(.+)", path)
            if m:
                return self._file(urllib.parse.unquote(m.group(1)), m.group(2))
        except KeyError:
            return self._json({"error": "not found"}, 404)
        except (OSError, ValueError):
            return self._json({"error": "bad request"}, 400)
        return self._json({"error": "not found"}, 404)

    def _file(self, key: str, rel: str) -> None:
        f = self.library.resolve(key, rel)
        if f is None:
            return self._json({"error": "not found"}, 404)
        size = f.stat().st_size
        ctype = MIME.get(f.suffix.lower()) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        etag = f'"{size:x}-{int(f.stat().st_mtime):x}"'
        headers = {"Accept-Ranges": "bytes", "ETag": etag, "Cache-Control": "public, max-age=300"}
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range", "")
        mt = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip()) if rng else None
        if mt and (mt.group(1) or mt.group(2)):
            if mt.group(1):
                start = int(mt.group(1))
                end = int(mt.group(2)) if mt.group(2) else size - 1
            else:  # suffix range: last N bytes
                start = max(0, size - int(mt.group(2)))
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        with open(f, "rb") as fh:
            fh.seek(start)
            body = fh.read(end - start + 1)
        self._send(code, body, ctype, headers)


class DualStackServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server(root: Path, host: str = "::", port: int = DEFAULT_PORT,
                extra: Path | None = None) -> ThreadingHTTPServer:
    handler = type("LibraryHandler", (Handler,), {"library": Library(root, extra),
                                                  "csrf": secrets.token_urlsafe(32)})
    cls = DualStackServer if ":" in host else ThreadingHTTPServer
    return cls((host, port), handler)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(prog="kiln-library-server",
                                 description="Read-only web page for browsing Kiln assets")
    ap.add_argument("--root", default=os.environ.get("KILN_LIBRARY_ROOT") or os.environ.get(
        "KILN_ROOT", "./kiln_project"))
    ap.add_argument("--host", default=os.environ.get("KILN_LIBRARY_HOST", "::"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("KILN_LIBRARY_PORT", DEFAULT_PORT)))
    args = ap.parse_args()
    root = Path(args.root).expanduser()
    extra = os.environ.get("KILN_PROJECTS")  # other projects beside the root (not with KILN_LIBRARY_ROOT)
    srv = make_server(root, args.host, args.port,
                      Path(extra).expanduser() if extra and not os.environ.get("KILN_LIBRARY_ROOT")
                      else None)
    projects = list(srv.RequestHandlerClass.library.projects())
    print(f"kiln-library-server: {root.resolve()}  projects: {projects or 'none yet'}\n"
          f"  http://<this host>:{args.port}/   (no login, review buttons only: keep it on your LAN)",
          file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
