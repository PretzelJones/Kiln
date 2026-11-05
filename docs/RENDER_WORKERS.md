# Remote render workers

`model_preview(textured_engine="cycles")` (final-quality renders) goes to the first enabled worker in `workers.json` whose `use_for` includes `"final"`. If that worker fails, Kiln renders locally and says so in the result. Each worker runs one job at a time.

## workers.json
Put it in the project root (`kiln_project/workers.json`), or point `KILN_WORKERS` at it.
```json
{
  "workers": [
    {"name": "studio-pc", "transport": "ssh", "host": "me@studio-pc.local",
     "blender": "/usr/bin/blender", "workdir": "/tmp/kiln-jobs",
     "enabled": true, "use_for": ["final"]}
  ]
}
```

## Setting up an ssh worker (one time)
1. Install Blender on the worker (same major version as this Mac, ideally).
2. On this Mac, set up key login so Kiln never hits a password prompt:
   ```bash
   ssh-keygen -t ed25519            # if you don't have a key yet
   ssh-copy-id me@studio-pc.local
   ssh -o BatchMode=yes me@studio-pc.local 'blender --version'   # must work with no prompt
   ```
3. Add the worker to `workers.json`.

## How a job runs
Kiln copies the job folder (runner, helpers, job.json, the .blend) to `workdir/<job id>` with `scp`, runs `blender --background --factory-startup --python runner.py -- job.json` over `ssh`, copies `out/` back, and deletes the remote folder. Render times are logged to `renders.json` with the worker's name, so you can compare machines.

## Testing without a second machine
A worker with `"transport": "local"` runs the same bundle steps through a separate folder on this Mac:
```json
{"name": "loopback", "transport": "local", "blender": "/opt/homebrew/bin/blender",
 "workdir": "/tmp/kiln-loopback", "enabled": true, "use_for": ["final"]}
```
