# Installing Kiln on Linux (Ubuntu 24.04)

Kiln is developed on macOS. Everything runs on Linux except Apple's `afconvert` (iOS audio falls back to ffmpeg) and macOS `sandbox-exec` (Pillow scripts use bubblewrap instead). Commands below assume an x86_64 machine; use the `arm64` packages on ARM.

## 1. System packages
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-dev git curl \
  ffmpeg fluidsynth libsndfile1 bubblewrap \
  libegl1 libgl1 libglx-mesa0 libgl1-mesa-dri libxi6 libxxf86vm1 libxfixes3 \
  libxrender1 libxkbcommon0 libsm6
```
- `ffmpeg`: CAF and M4A output for the `ios_native` profile.
- `fluidsynth`: music rendering.
- `bubblewrap`: sandbox for Pillow drawing scripts (read-only root, read-only throwaway home, no network, only the job folder writable). On every OS, the script runner also adds a Python audit hook that refuses process launches, native code (`ctypes`), sockets, and writes outside the job folder. A seccomp execve filter isn't used, because bubblewrap would apply it before its own exec of Python. It needs unprivileged user namespaces. In an LXC/Proxmox container, enable nesting (`features: nesting=1`). Without it, Kiln falls back to a timeout plus resource limits and `sandbox.isolation()` reports `timeout+rlimits only`.
- The `lib*` packages let headless Blender start and render. Ubuntu's own `blender` package is too old, so use the official build below.

## 2. Blender 5.2 LTS (official build)
Download the Linux x64 archive for Blender 5.2 LTS from https://www.blender.org/download/lts/ and unpack it:
```bash
sudo mkdir -p /opt/blender
sudo tar -xf blender-5.2.*-linux-x64.tar.xz -C /opt/blender --strip-components=1
/opt/blender/blender -b --python-expr "import bpy; print('OK', bpy.app.version_string)"
```
Without a GPU, Workbench and EEVEE render through Mesa's software rasterizer (slow but works), and Cycles runs on the CPU. Kiln logs per-machine render times to `renders.json`, so you can see what the box handles. The first Cycles run on any machine is slower while kernels load.

## 3. KTX-Software (optional, for KTX2 textures in the `generic` profile)
```bash
curl -LO https://github.com/KhronosGroup/KTX-Software/releases/download/v4.4.2/KTX-Software-4.4.2-Linux-x86_64.deb
sudo apt install ./KTX-Software-4.4.2-Linux-x86_64.deb
ktx --version
```
Without it, exports skip KTX2 and say so in the export report.

## 4. Kiln
```bash
git clone <repo URL> ~/kiln && cd ~/kiln
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```
SoundFont (38 MB, gitignored), from docs/SOUNDFONTS.md:
```bash
cd ~/kiln/soundfonts
curl -LO https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General.sf3
shasum -a 256 MuseScore_General.sf3   # 5b85b6c2c61d10b2b91cddd41efcce7b25cd31c8271d511c73afafbef20b6fa3
```

## 5. Environment variables
| Variable | Purpose | Default |
|---|---|---|
| `KILN_ROOT` | the asset project folder | `./kiln_project` |
| `KILN_BLENDER` | Blender executable | PATH, then `/Applications/Blender.app/...` (macOS) |
| `KILN_SOUNDFONT` | `.sf2`/`.sf3` for music | `<repo>/soundfonts/MuseScore_General.sf3` |
| `KILN_KTX` | `ktx` executable | PATH, then `/usr/local/bin`, `/usr/bin` |
| `KILN_BLENDER_TIMEOUT` | seconds per Blender job | 900 |
| `KILN_SERVE_PORT` | pull server port | 47653 |
| `KILN_SERVE_HOST` | hostname put in download URLs | machine's mDNS name, then LAN IP |
| `KILN_WORKERS` | remote render workers file | `$KILN_ROOT/workers.json` |
| `GITHUB_TOKEN` | higher GitHub API limit for library fetches | unset |

## 6. Run
```bash
export KILN_ROOT=~/kiln_project KILN_BLENDER=/opt/blender/blender
.venv/bin/python -c "from kiln.project import Project; Project().init('my_game', 1, 'pico8')"  # once
claude mcp add kiln -e KILN_ROOT=$KILN_ROOT -e KILN_BLENDER=$KILN_BLENDER -- ~/kiln/.venv/bin/kiln-mcp
```
### Kiln over HTTP (use CT 113's Kiln from Claude Code on another machine)
`kiln-mcp --transport http` serves the full Kiln toolset as streamable HTTP at `/mcp`, with a bearer token, plus `GET /health` without auth (for Uptime Kuma). Port 47654 by default (`--port` / `KILN_MCP_PORT`, `--host` / `KILN_MCP_HOST`). The token is created at `$KILN_ROOT/.kiln/mcp_token` on first start and is never printed.
```ini
# /etc/systemd/system/kiln-mcp.service
[Unit]
Description=Kiln MCP (HTTP)
After=network-online.target

[Service]
User=kiln
Environment=KILN_ROOT=/home/kiln/kiln_project
Environment=KILN_BLENDER=/opt/blender/blender
ExecStart=/home/kiln/kiln/.venv/bin/kiln-mcp --transport http --port 47654
Restart=on-failure

[Install]
WantedBy=multi-user.target
```
On the client machine (copy the token over a secure channel, never chat or git):
```bash
claude mcp add --transport http kiln http://kiln.pattywagon.lan:47654/mcp \
  --header "Authorization: Bearer $(cat /path/to/mcp_token)"
```
Uptime Kuma: an HTTP(s) keyword monitor on `http://kiln.pattywagon.lan:47654/health` with keyword `"ok":true`.

**Security:** anyone holding the token can run every Kiln tool on this machine as the `kiln` user, including Blender model scripts, which are arbitrary Python. Keep port 47654 on the LAN (firewall it from anything else) and rotate the token by deleting the file and restarting the service. The pull server (`kiln-pull-server`, port 47653) is the read-only alternative for game machines that only need exported files.

To serve exports to game projects on other machines, run it as a service:
```ini
# /etc/systemd/system/kiln-pull.service
[Unit]
Description=Kiln pull server
After=network-online.target

[Service]
User=kiln
Environment=KILN_ROOT=/home/kiln/kiln_project
ExecStart=/home/kiln/kiln/.venv/bin/kiln-pull-server
Restart=on-failure

[Install]
WantedBy=multi-user.target
```
The token is in `$KILN_ROOT/.kiln/serve_token`. Share it out of band, never in chat or git.

## 7. Tests
```bash
.venv/bin/pytest -q
```
On Linux, tests skip cleanly when an optional tool is missing: Blender jobs (no Blender), music rendering (no FluidSynth or soundfont), sandbox escape tests (no working bubblewrap), and CAF/M4A conversion (no ffmpeg).
