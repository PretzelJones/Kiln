# Kiln

## Asset review loop (required)

After every `sprite_create`, `sprite_revise`, `tileset_create` or `background_create`:

1. Open the preview PNG (`previews/<asset_id>.png`) and look at it.
2. Run `palette_check` on the asset.
3. Critique, concretely:
   - **Silhouette**: reads clearly as a solid shape on light, dark and checker backgrounds.
   - **Readability at 1x**: the 1x/2x row still communicates the subject.
   - **Palette**: only `style.json` colors, no stray semi-transparent pixels, outline per the style rules.
   - **Light direction**: highlights and shadows match `style.json` `light_direction`.
   - **Consistency**: matches existing assets in scale, outline weight and shading (use `compare` when related assets exist).
4. If anything fails, `sprite_revise` with a `note` saying what changed, then repeat from step 1.
5. Revise at most 3 times, then report to the user: final preview, `palette_check` result, and any issues left open.

## Sound review loop (required)

You cannot hear. After every `sfx_create`, `sfx_revise`, `sfx_variations`, `sample_process` or `music_render`:

1. Open the analysis PNG (`previews/<asset_id>.png`) and read the metrics (`sfx_analyze` if needed).
2. Check for:
   - **Clipping**: `clipping_samples` > 0, or true peak above the `style.json` ceiling.
   - **Clicks**: `clicks_s` not empty, `start_amp`/`end_amp` above 0.01, or vertical broadband lines in the spectrogram.
   - **Wrong length**: `duration_s` doesn't fit the sound's job (UI blips < 0.15 s, impacts < 0.4 s), or a length warning.
   - **Muddy low end**: `low_end_ratio` high with a low spectral centroid, or energy piled up under 150 Hz that the sound doesn't need.
   - **Loudness**: `lufs` more than 1 LU off the `style.json` target.
3. Fix what you can see with `sfx_revise` (filters, envelopes, gains, layer timing) and a `note` saying what changed.
4. Leave it marked `needs_review` (sfx tools always set it) and tell the user the sound is ready to audition, with any concerns. Only the user can approve how it sounds.

For music, also open the piano roll (`previews/<id>.png`) after `music_compose`, and the render analysis (`previews/<id>.render.png`) after `music_render`. Check `seam_ok`, the seam panel and the two-pass RMS panel for a loop-point jump, and check loudness against `style.json` `music_loudness_target_lufs`.

## Asset library (automation rules)

- When the user asks for an asset, check the library first (`library_find`). If a CC0 file fits, `library_use` it: `import` to use it as is, or `import` then revise to adapt it. If nothing fits, generate an original (use `mode="reference"` for style inspiration when it helps).
- If no downloaded pack fits, run `library_search` → `library_fetch` → `library_verify` → `library_index` → `library_find`, then continue without asking.
- Never contact kenney.nl: its robots.txt disallows bots (and AI agents site-wide). Automatic fetching covers only Kenney's GitHub starter kits. Other Kenney packs come in through `library/inbox/`, which the user fills by hand. If the right pack is only on kenney.nl, name it and ask the user to drop it in the inbox, and generate an original in the meantime.
- Only stop and ask the user about what you can't judge: how sounds actually sound, and final approval of the art style. Decide everything else yourself.
- After every completed batch: run `credits_export`, then commit the asset project: `git -C kiln_project add -A && git -C kiln_project commit -m "<what the batch added>"`.

## 3D model loop (required)

After every `model_create`, `model_revise`, `texture_bake`, `lod_generate` or `rig_basic`:

1. View the preview sheet (returned inline, also at `previews/<asset_id>.png`) and read the `model_check` output in the result.
2. Fix what's wrong: check issues (flipped normals, non-manifold edges, over budget, bad scale or origin, unapplied transforms, missing UVs), plus anything that looks off in the sheet (silhouette, proportions, parts floating or intersecting, animation strips).
3. `model_revise` with a `note`, at most 3 times, then report: preview sheet, check result, render times.

Prefer low-poly, stylized or hard-surface designs that build well from code: boxes, cylinders, wedges, bevels, palette materials. Avoid organic sculpting. Build with the `k` helpers so transforms stay applied, put the origin at the bottom-center of a single root object, face the front toward -Y, and name moving parts (`lid`, `door`) for `rig_basic`.

## Pulling assets into a game project (on another machine)

When the user is working in a game project on a machine other than the Kiln Mac:

1. Call `asset_pull(profile, since)` through the `kiln-pull` MCP server. Use the last `pulled_at` from the record file as `since` for incremental pulls.
2. For each file: `mkdir -p` its target's folder (relative to the game project root the profile describes), then `curl -fsSL -o <target> "<url>"`.
3. Verify each download: `shasum -a 256 <target>` must equal `sha256`. On a mismatch, delete that download and stop.
4. Record every target you wrote, with its sha256, asset id and revision, in the payload's `record_file` (e.g. `.kiln/pulled_godot.json`).
5. Never delete or overwrite files in the game project that Kiln did not create. Only files listed in the record are Kiln's. If a target path already exists and isn't in the record, skip it and tell the user.
