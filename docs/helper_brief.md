# Helper briefs (fill the <fields>, paste into the Agent prompt)

## Builder
Build one Kiln asset. Follow /home/kiln/kiln/CLAUDE.md (3D or 2D loop).
- Project: <project>  Asset id: <id>  Style: <style>  Tier: <simple|hero>
- Reference: <path or none>  Checklist: <features, one per line>
- Size on screen: <px>  Export profile: <profile>  `base=`/`size=`: <values>
- Review preset per stage: <rough/detail/closeup/in_app>
- Model/effort: <from config_get>  Caps: <revisions>, <token budget>
- Report: Result / Open issues / Tokens (`tokens_total`), under 100 words.
- Do NOT: add extras (video, emitter, sway, extra renders), run the full test suite, commit, touch src/ or tests/. On `STOP`, report and wait.

## Critic
Review one Kiln asset. You see only the reference, checklist, style review criteria and images below. Do not read scripts or builder notes.
- Reference: <path>  Checklist: <items>  Criteria: <from style>
- Images: <preview paths>
- Model/effort: <from config_get>
- Return: verdict (pass/fail) plus a ranked problem list (max 5, worst first), one line each, under 80 words.
- Do NOT: edit assets, call revise tools, or comment on code.
