# Kiln library web page

A read-only page for browsing every asset Kiln has made, then telling Claude "pull kiln asset `<id>` into the app".

## Run it
```bash
KILN_LIBRARY_ROOT=/home/kiln kiln-library-server        # default port 47655, all interfaces (IPv4 + IPv6)
```
Env: `KILN_LIBRARY_ROOT` (falls back to `KILN_ROOT`), `KILN_LIBRARY_PORT` (47655), `KILN_LIBRARY_HOST` (`::`). Flags: `--root`, `--port`, `--host`. `GET /health` returns `{"kiln":"library","ok":true,...}` for uptime checks.

systemd (CT 113):
```ini
[Unit]
Description=Kiln library web page
After=network-online.target

[Service]
User=kiln
Environment=KILN_LIBRARY_ROOT=/home/kiln
ExecStart=/home/kiln/kiln/.venv/bin/kiln-library-server
Restart=on-failure
NoNewPrivileges=yes
ProtectSystem=strict
ReadOnlyPaths=/home/kiln

[Install]
WantedBy=multi-user.target
```

## Library root assumptions
- The root is **either** one Kiln project (a folder containing `assets.json`) **or** a folder of projects, each subfolder having its own `assets.json`. Projects appear in the project dropdown (hidden when there's only one). Folder names must match `[A-Za-z0-9][A-Za-z0-9_.-]*`; dot-folders are ignored.
- Example for CT 113: `KILN_LIBRARY_ROOT=/home/kiln` finds `/home/kiln/kiln_project` and any sibling project folders. Pointing it at `/home/kiln/kiln_project` itself shows just that one project.
- Multiple Kiln projects (`KILN_PROJECTS`): when set (and `KILN_LIBRARY_ROOT` is not), its projects are listed too. `/api/assets?project=<name>` and the page URL `/?project=<name>` show one project; the dropdown default is all projects, as before.
- Storage is local to the machine. Nothing is copied, indexed or written; the manifest is re-read when `assets.json` changes.

## What's shown
Tabs with counts (empty ones hidden): Sprites, Animations (sprites with more than one frame, playing at their real frame timings), UI, Tilesets, Backgrounds, Textures, Sound effects, Music (looping player), Samples, 3D models. Animation clips (reusable curves, shown as a chart) and Videos (a player). Videos are linked to what they show: a video's detail lists its models, animations, sounds and images, and each of those assets lists the videos that use it under "See it in action". Links are made with the `video_register` tool. Search box (id, tag, description, category), project filter, tag chips. Cards show the preview (crisp pixel art), id, project, size or duration, date, tags, a "needs review" badge and a **Copy ID** button.

Click a card for the detail view: media (audio player, a `<model-viewer>` that spins the `.glb`, animation, preview sheet), metadata, license and credits for library imports (pack, author, source URL, commit), variations, revisions, every downloadable file, and the text to say to Claude: `pull kiln asset <id> into the app`.

Previews lazy-load; animations only tick while on screen. `model-viewer` 4.0.0 (Apache-2.0) is vendored at `src/kiln/web/static/` and loaded only when a 3D detail view opens: no CDN anywhere.

## Security
- **Read-only, no login, LAN-only.** Anyone who can reach port 47655 can see and download every asset, so keep it off the internet.
- Only asset files are served, from `art/`, `audio/`, `textures/`, `models/`, `previews/`, `exports/` and `history/`. Never served: anything under a dot-folder (that's where `serve_token` and `mcp_token` live: `.kiln/`), `assets.json`, `workers.json`, anything named `kiln_*` or containing "token", `library/`, source code. Paths are resolved and must stay inside the project folder (no `..`, no symlink escapes). Tests cover the traversal and token cases.
- Only GET/HEAD are handled; the server never writes.
- HTTP range requests are supported, so audio seeks in Safari.
