# Export profiles

`export(profile, asset_ids | tag)` writes each asset into `exports/<profile>/`, laid out exactly as it goes into the game project. `asset_pull(profile, since)` lists those files with download URLs, SHA-256 checksums and target paths. Profiles are JSON files: built-ins live in `src/kiln/export/profiles/`, and your own go in `kiln_project/export_profiles/<name>.json`. To add an engine, copy a profile, change its paths and formats, and add a converter if it needs a new format.

Research done on 2026-11-04. Where an official page couldn't be read (404 or JavaScript-only), I tested the behaviour directly with the real tool, and say so below.

## How each profile converts

| Asset | godot | unity | ios_native | generic |
|---|---|---|---|---|
| Sprite / UI (static) | PNG + `.import` | PNG + `.meta` | `@1x/@2x/@3x` image set in `Assets.xcassets/Kiln/` | PNG (+ KTX2) + `.atlas.json` |
| Animated sprite | sheet PNG + `.import` + **SpriteFrames `.tres`** | sheet PNG + `.meta` (Multiple, one rect per frame) | **`.spriteatlas`** of per-frame image sets + `Resources/Kiln/Data/<id>.animation.json` (order, durations) | sheet PNG (+ KTX2) + `.atlas.json` with durations |
| Tileset | sheet PNG + `.import` + SpriteFrames of tiles | sheet + `.meta` rects | `.spriteatlas` of tiles | sheet + atlas JSON |
| Background | layer PNGs + `.import` | layer PNGs + `.meta` | image set per layer | layer PNGs |
| SFX | WAV + `.import` | WAV | CAF, 16-bit PCM (`afconvert -f caff -d LEI16`) | WAV |
| Music (loop) | Ogg Vorbis + `.import` with `loop=true` | Ogg + `.loop.json` | AAC `.m4a` (`afconvert -f m4af -d aac`) + `.loop.json` | WAV + `.loop.json` |
| Model | `.glb` | `.fbx` + `.glb` | `.usdz` (+ one `<id>_<action>.usdz` per animation) | `.glb` |

## android
- Images: PNG per density bucket in `app/src/main/res/drawable-{mdpi,xhdpi,xxhdpi,xxxhdpi}/` (1x/2x/3x/4x, nearest-neighbour).
- Animations: an `AnimationDrawable` (`res/drawable/<id>_anim.xml`).
- Audio: OGG in `res/raw/`.
- glTF models and loop/animation JSON: in `app/src/main/assets/kiln/`.
- **Verified:** aapt2 35.0.0 compiled and linked the resources against android-36.1 (`drawable/<id>_0…`, `drawable/<id>_anim`, `raw/<id>`). Not yet run in an app.

## Texture rules (per profile, in its `texture` block)
- `max_size`: larger images are downscaled (nearest for pixel art), with a warning in the report.
- `power_of_two` / `multiple_of`: images are padded with transparency on the right and bottom, never scaled, so frame rectangles stay valid. `generic` pads to power-of-two (and multiples of 4 for block compression). The others don't need it.
- Mipmaps: off for 2D pixel art (Godot `mipmaps/generate=false`, Unity `enableMipMap: 0`), on in `generic`'s KTX2.
- KTX2 (`generic` only): `basis-lz` (ETC1S) for color textures, `uastc` for normal/roughness data, mipmaps generated. KTX2 needs Khronos' `ktx` CLI (KTX-Software). It isn't installed on this Mac, so `generic` currently skips KTX2 and says so in the report. To enable it, install the KTX-Software release package from https://github.com/KhronosGroup/KTX-Software/releases. The legacy `toktx` tool has been removed, so Kiln uses `ktx create`.

## Sources and verification

### Godot (stable docs = 4.7; tested with Godot 4.7.2 installed here)
- Import process and `.import` files: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/import_process.html: "Importing will add an extra `<asset>.import` file next to the source file", "Make sure to commit these files to your version control system", and don't commit `.godot/`.
- Images: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_images.html: Lossless "is also the recommended setting for pixel art". Mipmaps in 2D "should only be enabled if your project visibly benefits". "Since Godot 4.0, texture filter and repeat modes are set in the CanvasItem properties in 2D (with a project setting acting as a default)."
- Audio: https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_audio_samples.html: "Consider using WAV for short and repetitive sound effects, and Ogg Vorbis for music, speech, and long sound effects." Ogg loops via Loop / Loop Offset and "only support a 'loop begin' loop point". That's why SFX are WAV and music is Ogg, rather than Ogg for everything.
- SpriteFrames: https://docs.godotengine.org/en/stable/classes/class_spriteframes.html (frame duration is relative: `absolute = relative / fps`).
- Not readable: the `.tscn`/`.tres` format page (404). **Tested directly instead:** Godot 4.7.2 imported a hand-written `.import` containing only `[remap] importer/type` and `[params]`, filled in its own `uid`, `path` and `[deps]`, and kept our parameters (`loop=true`, `compress/mode=0`). It loaded our hand-written SpriteFrames `.tres` (AtlasTexture regions, durations, speed) correctly. The parameter names come from `.import` files Godot itself generated.
- Pixel art filtering: the sample project sets `rendering/textures/canvas_textures/default_texture_filter=0` (Nearest). Add that to your game's `project.godot`.

### Unity (Unity 6 manual at docs.unity.com)
- Models: https://docs.unity.com/en-us/engine/current/manual/assets-and-media/asset-types/models/creating-dccassets/3d-formats: "Unity uses the .fbx file format as its internal importing chain." glTF isn't listed, so `.glb` needs a package such as glTFast. FBX is exported with metric scale and Y up.
- Sprites: https://docs.unity.com/en-us/engine/current/manual/unity2d/sprite/import-images-sprites ("Multiple to divide the texture into multiple sprites"). The Sprite Editor reference says rect "Y: The y coordinate of the bottom of the sprite", so Kiln flips rects to bottom-origin.
- Audio: https://docs.unity.com/en-us/engine/current/manual/audio/files/compatibility (WAV, OGG supported). https://docs.unity.com/en-us/engine/current/manual/audio/reference/class-audio-clip: PCM "for short sound effects", Vorbis "best for medium length sound effects and music". No documented loop-point metadata, so loops travel as `.loop.json`.
- **Not verified:** the `.meta` file fields (the docs pages 404'd and Unity isn't installed here). The `.meta` Kiln writes follows the standard TextureImporter layout (Sprite type, Point filter, no compression, rects). Open the project in Unity once to confirm before relying on it.

### iOS (Xcode 27.2 installed here)
- Asset catalogs: https://developer.apple.com/library/archive/documentation/Xcode/Reference/xcode_ref-Asset_Catalog_Format/ImageSetType.html (`.imageset`, `images[{idiom, filename, scale}]`, scales `1x/2x/3x`, `info{author, version}`) and https://developer.apple.com/library/archive/documentation/Xcode/Reference/xcode_ref-Asset_Catalog_Format/SpriteAtlasType.html (`.spriteatlas` holds image sets; "loaded using the `textureNamed:` method of `SKTextureAtlas`"; `provides-namespace`).
- Audio: https://developer.apple.com/library/archive/documentation/MusicAudio/Conceptual/CoreAudioOverview/SupportedAudioFormatsMacOSX/SupportedAudioFormatsMacOSX.html (CAF "can contain audio data of any format"; `.m4a` with AAC).
- USDZ: https://developer.apple.com/augmented-reality/quick-look/. The SceneKit/RealityKit API pages render with JavaScript and couldn't be read.
- **Tested directly:** the sample Xcode project built for the iOS simulator. actool compiled the `.spriteatlas` into packed @1x/@2x/@3x images, and the app ran in the iOS 27 simulator, where SpriteKit played the hero animation from `SKTextureAtlas(named: "hero_idle")` with `.nearest` filtering. SceneKit loaded each exported USDZ with its skinned meshes and animation (`open`, `close`). `afinfo` confirmed CAF = 16-bit PCM and M4A = AAC, 30.0 s.
- Caveats: USD carries one animation timeline per file, so Kiln writes one USDZ per action. AAC adds encoder padding, so a music loop may not be sample-exact in `.m4a`; switch `audio.music` to `"caf"` in the profile if you hear a gap.
- Never written: the catalog's root `Assets.xcassets/Contents.json`, which belongs to your project. Kiln only adds the `Kiln/` group inside it. The pull record lives next to the `.xcodeproj` (`../.kiln/`) so Xcode doesn't bundle it.

### Generic / KTX2 / glTF
- KTX-Software: https://github.com/KhronosGroup/KTX-Software ("LZ/ETC1S ... and UASTC") and its RELEASE_NOTES ("The legacy tools have been removed"; `toktx` → `ktx create`). `ktx create` options (`--format`, `--encode basis-lz|uastc`, `--generate-mipmap`) were read from tools/ktx/command_create.cpp.
- KHR_texture_basisu: https://github.com/KhronosGroup/glTF/blob/main/extensions/2.0/Khronos/KHR_texture_basisu/README.md: "textures with color data should use ETC1S while textures with non-color data ... should use UASTC"; "`pixelWidth` and `pixelHeight` MUST be multiples of 4"; "Exporters may opt to make the dimensions powers of 2".
- glTF 2.0: https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html §3.8.4.5 (clients SHOULD resize non-power-of-two textures on platforms with limited support).

## Pulling into a game project on another machine
1. On the Kiln Mac: `KILN_ROOT=~/kiln/kiln_project kiln-pull-server`. It prints the URL and token. It listens on port 47653 (`KILN_SERVE_PORT` to change it), on IPv4 and IPv6.
2. On the game machine: `claude mcp add --transport http kiln-pull http://<mac>.local:47653/mcp --header "Authorization: Bearer <token>"`. That endpoint only exposes read-only tools (`asset_pull`, `export_report`, `export_profiles`). Nothing that writes or runs code is reachable over the network.
3. Claude there follows the CLAUDE.md rule: call `asset_pull`, curl each file into its target path, verify its SHA-256, and record it in `.kiln/pulled_<profile>.json`. It never deletes or overwrites a file that isn't in that record.

The token lives in `kiln_project/.kiln/serve_token` (gitignored). Requests without it get 401, and files outside `exports/<profile>/` are never served.
