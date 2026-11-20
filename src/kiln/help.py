"""Short, on-demand briefings for any Claude session that works with Kiln (kiln_help tool)."""

TOPICS: dict[str, str] = {
    "overview": """Kiln makes and stores game assets: pixel sprites, tiles, backgrounds, non-pixel 2D art; sound effects, \
music; 3D models (Blender); animations and videos. It only makes what is asked, and new assets stay needs_review \
until Sean approves them. Browse: http://kiln.pattywagon.lan:47655 (Approve/Reject buttons, Copy ID). Fetch: \
asset_pull via kiln-pull.
Topics: requests | tiers | tools | styles | roles | limits.""",
    "requests": """Request form: project, what (type, id, job in the app), style, tier, reference, size on screen, \
export profile, animation, sound. Ask for anything missing in ONE message; Kiln replies with a cost estimate (tier, \
expected revisions, image/token cost) before building.
Style: request, else project default, else Kiln asks. A real reference image beats a description; put it in \
library/inbox/. The CC0/MIT library is checked first (library_find for_asset=<id> is required before \
model_create/sprite_create; close matches are adapted, not rebuilt). Batch several assets in one message. Extras (video, emitter, \
extra renders) only when asked. Kiln reports Result / Open issues / Tokens. Hero assets: you see a rough version \
first and must OK it before detail work.""",
    "tiers": """Every model is tier simple or hero. Revision cap 3 / 6; token budget 40k / 150k; hero poly budgets are \
about 4x simple (2x on mobile). Over a cap or budget, or after two revisions with no improvement, revise tools \
return STOP: stop and ask the requester; override only if they say so.
3D review presets: rough (3 clay views, ~106 image tokens), detail (~269), closeup of a named part (~295), in_app \
(one render at display size, ~22); default sheet ~296; image:false returns none. Hero builds go in stages \
(forms, features, details) with an independent critic after each; simple builds get one critic pass at the end.""",
    "tools": """Sprites and tiles: sprite_create/revise/from_image, tileset_create, background_create, palette_check, \
compare. Non-pixel 2D: art_import, image_register, image_prompts, rig_2d. Sound: sfx_*, music_compose/render, \
sample_*. 3D: model_create/revise/preview/check, reference_compare, texture_bake, lod_generate, rig_basic, \
video_render; parts: part_save/list/use. Records: animation_register, video_register. Library: library_*. \
Delivery: export, export_profiles, asset_pull. Management: asset_list/info/revert/delete, project_status, \
credits_export, style_list/create, config_get/set. Small changes: revise with `edits` or `part`, not a full script.""",
    "styles": """Shared styles: style_list, style_create (docstring has the 3d example). Sections pixel, painted_2d, 3d, \
audio. 3d.palette is a {name: '#rrggbb'} mapping (a list of '#hex' or [name, '#hex'] is converted; bare hex becomes \
color_1..). Other 3d keys: units (meters), up_axis, shading, segments, bevel, texture, poly_budgets. Errors repeat the \
schema. Create tools take `style` or use the project default.""",
    "roles": """config_get shows model/effort for builder and critic per tier (default claude-sonnet-5-5 / medium); \
pass them as the Agent tool's model/effort. config_set changes them; Kiln only stores them.""",
    "limits": """Kiln cannot hear: sound is judged from measurements and Sean must audition it. Art comes from code or a \
reference. Rigs are simple (spin, hinge, biped, static). Kiln stays inside its own project; network, containers \
and system packages belong to the homelab session.""",
}


def get(topic: str = "overview") -> str:
    key = (topic or "overview").strip().lower()
    if key not in TOPICS:
        return f"Unknown topic {topic!r}. Topics: {', '.join(TOPICS)}."
    return TOPICS[key]
