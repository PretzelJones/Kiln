# Kiln

A game asset pipeline exposed as an MCP server. Claude (or any MCP client) builds sprites, tilesets, sound effects, music and 3D models from code, checks them, keeps every revision, pulls in CC0 assets, and exports everything in the formats Godot, Unity, iOS or a custom engine expect.

## Modules
| Module | Tools |
|---|---|
| Core | `project_init`, `project_status`, `asset_list`, `asset_info`, `asset_revert`, `asset_delete`, `review_apply` |
| Image | `sprite_create`, `sprite_revise`, `sprite_preview`, `palette_check`, `compare`, `tileset_create`, `spritesheet_export`, `background_create` |
| Sound effects | `sfx_create`, `sfx_revise`, `sfx_variations`, `sfx_analyze`, `sfx_audition_page` |
| Samples & music | `sample_import` (CC0/public domain only), `sample_process`, `music_compose`, `music_render` (seamless loops), `music_stems` |
| Asset library | `library_search`, `library_fetch`, `library_verify`, `library_index`, `library_find`, `library_use`, `credits_export` |
| 3D (headless Blender) | `model_create`, `model_revise`, `model_preview`, `model_check`, `texture_bake`, `lod_generate`, `rig_basic`, `render_times` |
| Export | `export`, `asset_pull`, `export_profiles`, plus the `kiln-pull-server` entry point for other machines |
| Browse | `kiln-library-server`: a read-only web page for browsing every asset (docs/LIBRARY_WEB.md) |

## Install (macOS)
```bash
brew install fluid-synth
brew install --cask blender          # 5.2 LTS
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
# SoundFont: see docs/SOUNDFONTS.md
claude mcp add kiln -e KILN_ROOT=$PWD/kiln_project -- $PWD/.venv/bin/kiln-mcp
```
Linux: see [docs/INSTALL_LINUX.md](docs/INSTALL_LINUX.md).

Remote use: `kiln-mcp --transport http` (port 47654, bearer token in `$KILN_ROOT/.kiln/mcp_token`, `GET /health` without auth), then on the client: `claude mcp add --transport http kiln http://<host>:47654/mcp --header "Authorization: Bearer <token>"`. The token grants every tool, so keep it on a trusted network.

The asset project (`KILN_ROOT`, by default `./kiln_project`) is a separate folder with its own git history. It isn't part of this repo.

## Docs
- [docs/EXPORT.md](docs/EXPORT.md): export profiles, sources, and what was verified in each engine
- [docs/SAMPLES.md](docs/SAMPLES.md): verified CC0 sample sources
- [docs/SOUNDFONTS.md](docs/SOUNDFONTS.md): the music SoundFont and its license
- [docs/RENDER_WORKERS.md](docs/RENDER_WORKERS.md): sending final renders to another machine
- [docs/INSTALL_LINUX.md](docs/INSTALL_LINUX.md): Ubuntu 24.04 setup
- [docs/LIBRARY_WEB.md](docs/LIBRARY_WEB.md): the asset library web page
- `CLAUDE.md`: the review loops and automation rules Claude follows when using Kiln

## Verification status
| Area | Status |
|---|---|
| Godot export | Verified: imported and loaded in Godot 4.7.2 (SpriteFrames, Ogg loop, WAV, skinned glTF with animations) |
| iOS export | Verified: Xcode 27.2 simulator build; SpriteKit atlas playback; USDZ animations load in SceneKit |
| Unity export | **Unverified in Unity.** The `.meta` files follow the structure of a Unity-written sprite-sheet `.meta` (Unity-Technologies/2d-extras), and a test checks that structure, but no Unity editor has imported them yet. |
| KTX2 (generic) | Needs Khronos' `ktx` CLI; skipped with a note in the export report when it's missing |
| Remote render workers | Tested through the local loopback transport only; an ssh worker needs key-based login |

## Tests
```bash
.venv/bin/pytest -q
```
Tests that need Blender, FluidSynth, a sandbox, or ffmpeg/afconvert skip cleanly when those tools aren't installed.
