"""Polite HTTP for the asset library: one request at a time, spaced out, allow-listed hosts.

Sources fetched automatically:
- GitHub API (Kenney's starter kits).
- Quaternius: pack pages on quaternius.com (no robots.txt restrictions) link public Google Drive
  folders, listed through Drive's embedded folder view and downloaded file by file.
Not fetched (drop packs into library/inbox/packs/ instead, indexed automatically):
- kenney.nl: robots.txt disallows /assets/, /downloads/, /files/ for all bots and the whole site
  for AI agents (ClaudeBot, Claude-User, ...).
- poly.pizza: the site is behind a Cloudflare bot challenge, robots.txt disallows /api/, and the
  API (api.poly.pizza) needs an account key.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..util import KilnError

USER_AGENT = "Kiln-asset-library/0.1 (local game-asset pipeline; polite, cached, one request at a time)"
API = "https://api.github.com"
MIN_INTERVAL_S = 3.0
TIMEOUT_S = 60
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024
ALLOWED_OWNERS = {"kenneynl"}  # sources whose CC0 claims we trust enough to try
BLOCKED_HOSTS = {"kenney.nl", "www.kenney.nl", "poly.pizza", "api.poly.pizza", "static.poly.pizza"}
GITHUB_HOSTS = {"api.github.com", "codeload.github.com"}
OTHER_HOSTS = {"quaternius.com", "drive.google.com", "drive.usercontent.google.com"}
FAST_HOSTS = {"drive.usercontent.google.com"}  # file downloads: 1 s spacing instead of 3 s


class Polite:
    """Cross-process: a lock file serializes requests; a state file spaces them out."""

    def __init__(self, state_dir: Path):
        self.dir = state_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.dir / ".http.lock"
        self.state_path = self.dir / ".http_state.json"

    def _wait_turn(self, interval: float = MIN_INTERVAL_S) -> None:
        try:
            last = json.loads(self.state_path.read_text()).get("last", 0)
        except (OSError, ValueError):
            last = 0
        delay = last + interval - time.time()
        if delay > 0:
            time.sleep(delay)

    def _mark(self) -> None:
        self.state_path.write_text(json.dumps({"last": time.time()}))

    def request(self, url: str, accept: str = "application/vnd.github+json",
                to_file: Path | None = None) -> bytes | dict:
        host = check_url(url)
        github = host in GITHUB_HOSTS
        headers = {"User-Agent": USER_AGENT, "Accept": accept if github else "*/*"}
        if github:
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            token = os.environ.get("GITHUB_TOKEN")
            if token:
                headers["Authorization"] = f"Bearer {token}"
        with open(self.lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # one request at a time, across processes
            try:
                self._wait_turn(1.0 if host in FAST_HOSTS else MIN_INTERVAL_S)
                req = urllib.request.Request(url, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                        if to_file is None:
                            data = resp.read(MAX_DOWNLOAD_BYTES + 1)
                            if len(data) > MAX_DOWNLOAD_BYTES:
                                raise KilnError("Response too large.")
                            return data
                        total, h = 0, hashlib.sha256()
                        with open(to_file, "wb") as f:
                            while chunk := resp.read(1 << 20):
                                total += len(chunk)
                                if total > MAX_DOWNLOAD_BYTES:
                                    raise KilnError("Download exceeds the size limit.")
                                h.update(chunk)
                                f.write(chunk)
                        return {"bytes": total, "sha256": h.hexdigest()}
                except urllib.error.HTTPError as exc:
                    if exc.code in (403, 429) and github:
                        reset = exc.headers.get("X-RateLimit-Reset") or exc.headers.get("Retry-After")
                        raise KilnError(f"GitHub rate limit hit (HTTP {exc.code}); try again later"
                                        f"{' (reset ' + reset + ')' if reset else ''}, or set "
                                        "GITHUB_TOKEN for a higher limit.") from exc
                    if exc.code == 404:
                        raise KilnError(f"Not found: {url}") from exc
                    raise KilnError(f"HTTP {exc.code} for {url}") from exc
                except urllib.error.URLError as exc:
                    raise KilnError(f"Network error for {url}: {exc.reason}") from exc
                finally:
                    self._mark()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def json(self, url: str) -> Any:
        return json.loads(self.request(url))


def check_url(url: str) -> str:
    m = re.match(r"^https://([^/]+)/", url)
    if not m:
        raise KilnError(f"Only https URLs are allowed: {url}")
    host = m.group(1).lower()
    if host in BLOCKED_HOSTS:
        why = ("disallows automated access in its robots.txt (all bots on /assets/ and "
               "/downloads/, AI agents site-wide)" if "kenney" in host else
               "is behind a bot challenge and its API needs an account key")
        raise KilnError(f"{host} {why}. Download the pack by hand into library/inbox/packs/ "
                        "(zip or folder); it is verified and indexed automatically.")
    if host not in GITHUB_HOSTS | OTHER_HOSTS:
        raise KilnError(f"Host {host} is not an allowed library source.")
    return host


def parse_repo(url: str) -> tuple[str, str]:
    m = re.match(r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+?)(?:\.git)?/?$", url.strip())
    if not m:
        hm = re.match(r"^https?://((?:www\.)?(?:kenney\.nl|poly\.pizza))", url.strip())
        if hm:
            check_url(f"https://{hm.group(1)}/")
        raise KilnError(f"Not a GitHub repo URL: {url!r} (want https://github.com/<owner>/<repo>).")
    owner, repo = m.group(1), m.group(2)
    if owner.lower() not in ALLOWED_OWNERS:
        raise KilnError(f"GitHub owner {owner!r} is not an allowed source "
                        f"(allowed: {sorted(ALLOWED_OWNERS)}).")
    return owner, repo


def download_to_temp(polite: Polite, url: str) -> tuple[Path, dict]:
    fd, tmp = tempfile.mkstemp(prefix="kiln_dl_", suffix=".zip")
    os.close(fd)
    try:
        info = polite.request(url, accept="application/vnd.github+json", to_file=Path(tmp))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Path(tmp), info


# ---- Quaternius (quaternius.com pages -> public Google Drive folders) ------------------------------

QUATERNIUS = "https://quaternius.com"


def quaternius_catalog(polite: Polite) -> list[dict]:
    html = polite.request(f"{QUATERNIUS}/", accept="text/html").decode("utf-8", "replace")
    out, seen = [], set()
    for m in re.finditer(r'href="/packs/([a-z0-9_-]+)\.html"[^>]*>.*?class="PackText">([^<]*)<'
                         r'(.*?)(?=href="/packs/|$)', html, re.S):
        slug, title, rest = m.group(1), " ".join(m.group(2).split()), m.group(3)
        if slug in seen:
            continue
        seen.add(slug)
        tags = re.findall(r'class="viewtag tags">([^<]+)<', rest[:3000])
        out.append({"slug": slug, "title": title or slug, "tags": [t.strip() for t in tags],
                    "page_url": f"{QUATERNIUS}/packs/{slug}.html"})
    return out


def quaternius_pack_info(polite: Polite, page_url: str) -> dict:
    if not re.match(r"^https://quaternius\.com/packs/[a-z0-9_-]+\.html$", page_url):
        raise KilnError(f"Not a Quaternius pack page: {page_url}")
    html = polite.request(page_url, accept="text/html").decode("utf-8", "replace")
    folder = re.search(r"drive\.google\.com/drive/folders/([A-Za-z0-9_-]+)", html)
    if not folder:
        raise KilnError("No public Google Drive folder on that page (itch.io/Patreon-only pack?). "
                        "Download it by hand into library/inbox/packs/.")
    cc0 = re.search(r'creativecommons\.org/publicdomain/zero/1\.0/?"[^>]*>\s*CC0', html)
    title = re.search(r"<title>([^<]*)</title>", html)
    return {"folder": folder.group(1), "cc0": bool(cc0),
            "title": (title.group(1).strip() if title else page_url)}


def drive_list(polite: Polite, folder_id: str) -> list[dict]:
    """Entries of a public Drive folder: [{id, title, folder: bool}]."""
    html = polite.request(f"https://drive.google.com/embeddedfolderview?id={folder_id}",
                          accept="text/html").decode("utf-8", "replace")
    out = []
    for m in re.finditer(r'href="https://drive\.google\.com/(drive/folders|file/d)/([A-Za-z0-9_-]+)'
                         r'[^"]*".*?flip-entry-title">([^<]*)<', html, re.S):
        out.append({"id": m.group(2), "title": m.group(3).strip(),
                    "folder": m.group(1) == "drive/folders"})
    return out


def drive_download(polite: Polite, file_id: str, dest: Path) -> dict:
    info = polite.request(f"https://drive.usercontent.google.com/download?id={file_id}"
                          "&export=download&confirm=t", accept="*/*", to_file=dest)
    with open(dest, "rb") as f:
        head = f.read(512).lower()
    if head.lstrip().startswith((b"<!doctype html", b"<html")):
        dest.unlink(missing_ok=True)
        why = "download quota exceeded" if b"quota" in head or info["bytes"] < 4096 else "HTML page"
        raise KilnError(f"Google Drive returned an HTML page instead of the file ({why}). Google "
                        "limits downloads of popular shared files: download the pack by hand "
                        "into library/inbox/packs/ (indexed automatically).")
    return info
