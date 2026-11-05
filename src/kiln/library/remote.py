"""Polite HTTP for the asset library: GitHub API only, one request at a time, spaced out.

Why GitHub and not kenney.nl: kenney.nl/robots.txt disallows /assets/, /downloads/ and /files/
for all bots and the whole site for AI agents (ClaudeBot, Claude-User, ...). Kenney publishes
starter kits on GitHub, whose robots.txt points automated clients at its API.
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
BLOCKED_HOSTS = {"kenney.nl", "www.kenney.nl"}


class Polite:
    """Cross-process: a lock file serializes requests; a state file spaces them out."""

    def __init__(self, state_dir: Path):
        self.dir = state_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.dir / ".http.lock"
        self.state_path = self.dir / ".http_state.json"

    def _wait_turn(self) -> None:
        try:
            last = json.loads(self.state_path.read_text()).get("last", 0)
        except (OSError, ValueError):
            last = 0
        delay = last + MIN_INTERVAL_S - time.time()
        if delay > 0:
            time.sleep(delay)

    def _mark(self) -> None:
        self.state_path.write_text(json.dumps({"last": time.time()}))

    def request(self, url: str, accept: str = "application/vnd.github+json",
                to_file: Path | None = None) -> bytes | dict:
        check_url(url)
        headers = {"User-Agent": USER_AGENT, "Accept": accept,
                   "X-GitHub-Api-Version": "2022-11-28"}
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        with open(self.lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # one request at a time, across processes
            try:
                self._wait_turn()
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
                    if exc.code in (403, 429):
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


def check_url(url: str) -> None:
    m = re.match(r"^https://([^/]+)/", url)
    if not m:
        raise KilnError(f"Only https URLs are allowed: {url}")
    host = m.group(1).lower()
    if host in BLOCKED_HOSTS:
        raise KilnError("kenney.nl disallows automated access in its robots.txt (all bots on "
                        "/assets/ and /downloads/, AI agents site-wide). Use Kenney's GitHub "
                        "starter kits, or download the pack by hand into library/inbox/.")
    if host not in ("api.github.com", "codeload.github.com"):
        raise KilnError(f"Host {host} is not an allowed library source.")


def parse_repo(url: str) -> tuple[str, str]:
    m = re.match(r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+?)(?:\.git)?/?$", url.strip())
    if not m:
        if re.match(r"^https?://(www\.)?kenney\.nl", url.strip()):
            check_url("https://kenney.nl/")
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
