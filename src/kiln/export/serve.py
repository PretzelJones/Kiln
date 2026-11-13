"""Serving exports to game projects on other machines.

Two ways to run it (both need the token from <project>/.kiln/serve_token):
- Inside the normal stdio MCP server: the first asset_pull starts a background HTTP file server.
- `kiln-pull-server`: a standalone server for other machines. It speaks MCP over HTTP at /mcp
  with only read-only tools (asset_pull, export_report, export_profiles, asset_find, project_list, kiln_help), so another machine's
  Claude Code can call asset_pull, and it serves the files. No tool that writes files or runs
  code is reachable over the network.

Routes: GET /health (no token), GET /files/<profile>/<path>, GET /pull?profile=&since=. Both
accept &project=<name> (default: the default project; the default project's token guards all).
Auth: `Authorization: Bearer <token>` or `?token=<token>`. Files are read-only and confined to
exports/<profile>/.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import subprocess
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..project import Project, resolve_project
from ..util import KilnError
from . import exporter

DEFAULT_PORT = 47653  # uncommon high port; 8765 is often taken by dev servers
_server: ThreadingHTTPServer | None = None
_lock = threading.Lock()


def token(p: Project) -> str:
    f = p.root / ".kiln" / "serve_token"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_urlsafe(24))
        f.chmod(0o600)
    return f.read_text().strip()


def port() -> int:
    return int(os.environ.get("KILN_SERVE_PORT", DEFAULT_PORT))


def public_hosts() -> list[str]:
    """Names other machines on the LAN can use for this Mac: Bonjour name, then IP."""
    hosts = []
    if os.environ.get("KILN_SERVE_HOST"):
        hosts.append(os.environ["KILN_SERVE_HOST"])
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True,
                              text=True, timeout=5).stdout.strip()
        if name:
            hosts.append(f"{name}.local")
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))  # no packet is sent; picks the LAN interface
        hosts.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return list(dict.fromkeys(hosts)) or ["127.0.0.1"]


def check_token(p: Project, header: str | None, query_token: str | None) -> bool:
    want = token(p)
    got = query_token or ""
    if header and header.lower().startswith("bearer "):
        got = header[7:].strip()
    return bool(got) and hmac.compare_digest(got.encode(), want.encode())


def for_project(p: Project, name: str | None) -> Project:
    """The project to read: `name`, or p (the default, whose token guards everything) when omitted."""
    if not name or name == p.root.name:
        return p
    return Project(resolve_project(name), p.styles_dir)


def resolve_file(p: Project, profile: str, rel: str, project: str | None = None) -> Path | None:
    p = for_project(p, project)
    exporter.load_profile(p, profile)
    root = (p.root / "exports" / profile).resolve()
    f = (root / urllib.parse.unquote(rel)).resolve()
    if root not in f.parents or not f.is_file() or f.name.startswith("kiln_"):
        return None
    return f


def pull_payload(p: Project, profile: str, since: str | None, base: str,
                 project: str | None = None) -> dict:
    """p: the default project (its token guards the server); project: name of the one to read."""
    tok = token(p)
    p = for_project(p, project)
    files = exporter.pull_list(p, profile, since)
    hosts = public_hosts()
    out = []
    suffix = f"&project={urllib.parse.quote(project)}" if project else ""
    for f in files:
        q = urllib.parse.quote(f["target"])
        out.append({**f, "url": f"{base}/files/{profile}/{q}?token={tok}{suffix}"})
    prof = exporter.load_profile(p, profile)
    return {
        "profile": profile, "kiln_project": project or None, "project_root": prof.get("project_root"), "since": since,
        "count": len(out), "files": out,
        "server": base, "alternate_hosts": [f"http://{h}:{port()}" for h in hosts],
        "record_file": prof.get("record_file", f".kiln/pulled_{profile}.json"),
        "how_to": ("From the game project root: for each file, `mkdir -p` its target folder, "
                   "`curl -fsSL -o <target> <url>`, then check `shasum -a 256 <target>` equals "
                   "sha256. Record every target you wrote in the record_file. Never delete files "
                   "that aren't listed in that record."),
    }


class _Handler(BaseHTTPRequestHandler):
    project: Project = None  # set on the subclass

    def log_message(self, *a):  # keep stdout clean (it's the MCP wire in stdio mode)
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        p = self.project
        if u.path == "/health":
            return self._send(200, json.dumps({"kiln": "pull",
                                               "project": p.load_manifest().get("project")}).encode())
        if not check_token(p, self.headers.get("Authorization"), (qs.get("token") or [None])[0]):
            return self._send(401, b'{"error": "missing or wrong token"}')
        try:
            if u.path == "/pull":
                prof = (qs.get("profile") or [""])[0]
                since = (qs.get("since") or [None])[0]
                base = f"http://{self.headers.get('Host') or public_hosts()[0]}"
                proj = (qs.get("project") or [None])[0]
                return self._send(200, json.dumps(pull_payload(p, prof, since, base, proj)).encode())
            if u.path.startswith("/files/"):
                _, _, rest = u.path.partition("/files/")
                profile, _, rel = rest.partition("/")
                f = resolve_file(p, profile, rel, (qs.get("project") or [None])[0])
                if f is None:
                    return self._send(404, b'{"error": "not found"}')
                return self._send(200, f.read_bytes(), "application/octet-stream")
        except KilnError as exc:
            return self._send(400, json.dumps({"error": str(exc)}).encode())
        return self._send(404, b'{"error": "not found"}')


class _DualStackServer(ThreadingHTTPServer):
    """Listens on IPv6 and IPv4 (macOS resolves `<name>.local` to IPv6 first)."""
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def _dual_stack_sockets(port_: int) -> list[socket.socket]:
    s6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    s6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    s6.bind(("::", port_))
    s6.listen(128)
    s6.setblocking(False)
    return [s6]


def _probe(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return json.loads(r.read()).get("kiln") == "pull"
    except Exception:  # noqa: BLE001
        return False


def ensure_server(p: Project) -> str:
    """Start the background file server once (or reuse one already on the port)."""
    global _server
    with _lock:
        if _server is None:
            handler = type("Handler", (_Handler,), {"project": p})
            try:
                _server = _DualStackServer(("::", port()), handler)
            except OSError:
                if _probe(f"http://127.0.0.1:{port()}/health"):
                    return f"http://{public_hosts()[0]}:{port()}"
                raise KilnError(f"Port {port()} is busy; set KILN_SERVE_PORT to another port.")
            threading.Thread(target=_server.serve_forever, daemon=True, name="kiln-serve").start()
    return f"http://{public_hosts()[0]}:{port()}"


# ---- standalone pull server (MCP over HTTP + files) ----------------------------------------------

def run_pull_server() -> None:
    import uvicorn
    from mcp.server import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.responses import JSONResponse, Response

    p = Project()
    p.require_initialized()
    tok = token(p)
    base = f"http://{public_hosts()[0]}:{port()}"
    mcp = MCPServer("kiln-pull", instructions="Read-only access to Kiln exports. Call asset_pull, "
                    "then download each file with curl into its target path and verify sha256.")

    @mcp.tool()
    def asset_pull(profile: str, since: str | None = None, project: str | None = None) -> dict:
        """Exported files for a profile (godot, unity, ios_native, generic) with download URLs,
        sha256 checksums and target paths inside the game project. since: ISO time; only files
        exported after it. project: Kiln project name (project_list); default = the default one."""
        return pull_payload(p, profile, since, base, project)

    @mcp.tool()
    def export_report(profile: str, project: str | None = None) -> str:
        """The latest export report for a profile, including assets still marked needs_review."""
        f = for_project(p, project).root / "exports" / profile / exporter.REPORT_MD
        return f.read_text() if f.is_file() else f"No export report for {profile!r} yet."

    @mcp.tool()
    def export_profiles(project: str | None = None) -> list:
        """Available export profiles."""
        return exporter.list_profiles(for_project(p, project))

    @mcp.tool()
    def project_list() -> list:
        """Kiln projects (pass the name as `project` to the other tools). One line each:
        name | default | assets."""
        from ..project import project_dirs

        rows = []
        for nm, d in project_dirs().items():
            try:
                n = len(json.loads((d / "assets.json").read_text()).get("assets", {}))
            except (OSError, ValueError):
                continue
            rows.append(f"{nm} | {'default' if d == p.root else ''} | {n} assets")
        return rows

    @mcp.tool()
    def asset_find(query: str = "", type: str = "", project: str | None = None) -> str:
        """Search Kiln's asset library (read-only). One line per asset: id | type | revision | tags |
        description | needs_review. query matches the id, tags and description (all words);
        type filters (sprite, tile, background, sfx, music, sample, model, animation, video).
        Check this before asking Kiln to make anything."""
        words = query.lower().split()
        rows = []
        for aid, e in sorted(for_project(p, project).load_manifest()["assets"].items()):
            hay = " ".join([aid, e.get("description", ""), " ".join(e.get("tags", []))]).lower()
            if type and e["type"] != type or not all(w in hay for w in words):
                continue
            rows.append(f"{aid} | {e['type']} | r{e['current_revision']} | {','.join(e.get('tags', []))} | "
                        f"{e.get('description', '')[:90]} | {'needs_review' if e.get('needs_review') else 'approved'}")
        return "\n".join(rows[:50]) or "No matching assets."

    @mcp.tool()
    def kiln_help(topic: str = "overview") -> str:
        """Short briefing on what Kiln makes and how to ask it for work. topic: overview | requests |
        tools | limits."""
        from .. import help as kiln_help_text
        return kiln_help_text.get(topic)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request):
        return JSONResponse({"kiln": "pull", "project": p.load_manifest().get("project")})

    @mcp.custom_route("/files/{profile}/{path:path}", methods=["GET"])
    async def files(request):
        f = resolve_file(p, request.path_params["profile"], request.path_params["path"],
                         request.query_params.get("project"))
        if f is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return Response(f.read_bytes(), media_type="application/octet-stream")

    @mcp.custom_route("/pull", methods=["GET"])
    async def pull(request):
        try:
            return JSONResponse(pull_payload(p, request.query_params.get("profile", ""),
                                             request.query_params.get("since"), base,
                                             request.query_params.get("project")))
        except KilnError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    app = mcp.streamable_http_app(
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    async def guarded(scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/health":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            qs = urllib.parse.parse_qs(scope.get("query_string", b"").decode())
            if not check_token(p, headers.get("authorization"), (qs.get("token") or [None])[0]):
                resp = JSONResponse({"error": "missing or wrong token"}, status_code=401)
                return await resp(scope, receive, send)
        return await app(scope, receive, send)

    import sys

    print(f"kiln-pull-server for {p.root}\n  MCP:   {base}/mcp\n"
          f"  token: {p.root / '.kiln' / 'serve_token'}\n  add on the other machine:\n"
          f"  claude mcp add --transport http kiln-pull {base}/mcp "
          f"--header \"Authorization: Bearer <token>\"", file=sys.stderr)
    config = uvicorn.Config(guarded, log_level="warning")
    uvicorn.Server(config).run(sockets=_dual_stack_sockets(port()))


def main() -> None:
    run_pull_server()
