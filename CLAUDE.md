# Kiln

Workflow rules live only here. Pulling assets into a game project: see `kiln_help` / KILN_INSTRUCTIONS.

## Requests
- Form: project, what, style, tier, reference, size on screen, export profile, animation, sound. Style resolves request > project default > ask; never guess. Ask for anything missing in ONE message, then give a cost estimate (tier, expected revisions, image/token cost from the presets).
- Hero assets: show an early `rough` version and wait for OK before detailed work, unless the request skips the checkpoint.
- Report format: **Result** (final preview, check output) / **Open issues** / **Tokens** (`tokens_total`).
- No extras (video, emitter, sway, extra renders) unless asked. Batch requests; brief replies.

## Tiers and budgets
- Every model is tier `simple` or `hero`. Code caps: revisions 3 / 6; tokens 40000 / 150000. Hero poly budget ~4x simple (2x mobile).
- A revise returning `{"status":"STOP"}` (cap, budget, or two revisions in a row with `improved=false`): stop and ask the requester; `override=true` only if they say so.
- Review presets (`review`): `rough` (3 clay views, ~106 image tokens), `detail` (~269), `closeup` with `closeup_part` (~295), `in_app` (~22). `image:false` for none. Report spend via `tokens`.
- Roles: `config_get` gives builder/critic model and effort per tier; pass them to the Agent tool. Run each build in a fresh helper with a self-contained brief (`docs/helper_brief.md`).
- Revise with `edits` or `part` for small changes; full `script` only for big rewrites.

## 3D build loop
1. Hero builds go in stages: main forms (`rough`), features (`detail`), details (`closeup`). Fix each stage first. Simple builds: one pass.
2. With a reference, write a feature checklist first. Check every item each round; match the reference's features closely.
3. Read `model_check` (use `base=` and `size=` when given) and view the preview. Fix flagged issues and anything off.
4. Independent critic: a fresh helper that sees only the reference, checklist, the style's review criteria and the review images, never the script or builder notes. It returns a verdict and a short ranked problem list; fix the top item first. Run after each hero stage and once at the end of a simple build.
5. Palette names from the style; shape guidance comes from the style.

## Pixel 2D loop (pixel styles only)
After `sprite_create/revise`, `tileset_create`, `background_create`: open `previews/<id>.png`, run `palette_check`, critique silhouette (light, dark, checker), 1x readability, palette, light direction, consistency. `sprite_revise` with a `note` until clean; then report.

## Non-pixel 2D loop
After `art_import`, `image_register`, `rig_2d` or SVG work, view the full-size smooth preview and the `in_app` one. Check silhouette, readability at in-app size, clean edges and transparency, consistency with the style guide. Revise within the cap, then report. Image handoff to christmas-countdown is enabled (Sean, 2026-11-20): send `image_prompts` text there only for a real request.

## Sound loop
You cannot hear. After `sfx_*`, `sample_process`, `music_render`, read the analysis PNG and metrics: clipping, clicks, length vs job, muddy low end, loudness vs `style.json`. For music check the piano roll, `seam_ok` and the seam panel. Fix with `sfx_revise` and a `note`. Everything stays `needs_review`; only Sean judges how it sounds.

## Library
- Library first, enforced: `library_find(..., for_asset=<id>)` before every new `model_create`/`sprite_create` (the query and matches go in the asset's history; without it the build refuses). `library_skip=<reason>` only when Sean says to skip.
- Adapt over scratch: on a `close_match`, start from it: 3D `model_create(base=<file>)` and edit `BASE`; 2D `library_use` import then `sprite_revise`. Licenses: CC0, public domain, MIT; `library_use` and `base` rewrite CREDITS.md.
- Sources: Kenney GitHub starter kits and Quaternius fetch automatically (`library_search` > `library_fetch` > `library_verify` > `library_index`). kenney.nl and poly.pizza block bots: Sean drops packs into `library/inbox/packs/`; they are verified and indexed automatically.
- Approve/reject/delete live on the library page (delete keeps history in history/_deleted/); `last_reject_note` comes back on revise. Only approved assets are example/part sources.
- Never auto-convert pictures to sprites; wallpapers and photos stay full-size images.
- Ask Sean only about sound quality and final style approval. After a batch run `credits_export`.
