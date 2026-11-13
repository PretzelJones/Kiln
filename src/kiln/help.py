"""Short, on-demand briefings for any Claude session that works with Kiln (kiln_help tool)."""

TOPICS: dict[str, str] = {
    "overview": """Kiln makes and stores assets: pixel sprites, tiles and backgrounds; sound effects, music and samples; \
3D models (Blender: rig, bake, LODs); animation clips and particle emitter specs; videos linked to the models, \
sounds and images they show. A persistent session (kiln-83, CT 113) runs it; it only makes what it is asked for.
Browse: http://kiln.pattywagon.lan:47655 (each asset has a Copy ID button). Fetch: asset_pull via the kiln-pull MCP, \
or give Kiln an asset id. New assets stay needs_review until Sean approves them.
More: kiln_help(topic) with topic = requests | tools | limits | roles.""",
    "requests": """How to ask Kiln for work (one message per batch keeps cost down):
- What: asset type and id, its job in the app, size or budget (3D props: 2000 triangles), palette or style notes.
- References: put files in library/inbox/ (or tell Kiln the path) and say their sha256; real art beats a description.
- Check first: search the library (asset_find on kiln-pull, or the library page) and use what exists; ask Kiln what exists for the job. Kiln answers exists / missing / cost. If something is \
missing (an animation, a tool), tell the user and ask before telling Kiln to build it.
- Return: Kiln replies with asset ids and revision numbers, not images, unless asked for a preview.
- Defaults: the CC0 library is checked first; wallpapers and photos stay full-size images; sprites are made only \
when asked or clearly the right form; nothing is generated that nobody requested.
- Cheap: sprites, sound effects. Slower: 3D rebuilds, bakes, videos (the Mac does the Blender work). Ask for several \
assets in one message and avoid asking for re-renders or extra previews.""",
    "tools": """Kiln tools by area: sprites and tiles (sprite_create, sprite_revise, sprite_from_image, tileset_create, \
background_create, palette_check, compare); sound (sfx_create, sfx_revise, sfx_variations, sfx_analyze, music_compose, \
music_render, sample_import, sample_process); 3D (model_create, model_revise, model_preview, model_check, reference_compare, texture_bake, \
lod_generate, rig_basic, video_render); records (animation_register, video_register), 2D cutout rigs (rig_2d); free assets (library_find, \
library_use and related); delivery (export, export_profiles, asset_pull); management (asset_list, asset_info, \
asset_revert, asset_delete, project_status, credits_export); styles (style_list, style_create; create tools take an \
optional `style`, else the project default applies). 3D review images are cheap to tune: `review` \
rough | detail | closeup | in_app, or `image: false` for none (see model_preview).""",
    "roles": """config_get shows the model/effort per role (builder, critic) and tier; pass them as the Agent tool's \
`model`/`effort` when you spawn that role. config_set changes them; Kiln only stores them.""",
    "limits": """Kiln cannot hear, so sound is judged from measurements and Sean must audition it. Art is drawn from code or \
converted from a reference, so a real reference image gives much better results than text. Rigs are simple (spin, \
hinge, biped, static). Kiln stays inside its own project: network, containers and system packages belong to the \
homelab session, and nothing is installed on Sean's Mac without his approval. Tokens and keys are never shared.""",
}


def get(topic: str = "overview") -> str:
    key = (topic or "overview").strip().lower()
    if key not in TOPICS:
        return f"Unknown topic {topic!r}. Topics: {', '.join(TOPICS)}."
    return TOPICS[key]
