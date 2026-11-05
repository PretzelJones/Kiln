# Remote render workers

A Kiln install can send final-quality renders (`model_preview(textured_engine="cycles")`) to another machine running Blender. For example, CT 113 (Linux, no GPU) can use the Mac's M4 GPU. Workers are listed in `workers.json` (project root, or `$KILN_WORKERS`). The first enabled worker whose `use_for` includes `"final"` gets the job. If it fails, Kiln renders locally and says so.

## How it works (ssh transport)
One SSH session per job, no shell:
1. The client pipes a tar of the job folder (runner, helpers, job.json, the .blend) into `ssh worker`.
2. On the worker, the client's key is **forced** to run `kiln-worker`, whatever command was requested. kiln-worker extracts the tar into a temp folder (only the expected files; anything else is refused), runs `blender --background --factory-startup --python runner.py -- job.json` with a timeout, streams back a tar of `out/`, and deletes the temp folder.
3. The client unpacks `out/` and logs render times to `renders.json` under the worker's name.

The key's `authorized_keys` line uses `restrict`, which turns off port, agent and X11 forwarding and PTYs. So that key can't open a shell, copy arbitrary files, or tunnel. kiln-worker logs each job to `~/.kiln-worker.log` on the worker.

## Setting up the Mac as a worker for CT 113
**On CT 113** (the client):
```bash
ssh-keygen -t ed25519 -f ~/.ssh/kiln_render -C kiln-ct113-render -N ""
cat ~/.ssh/kiln_render.pub      # send this public key to the Mac side
```
**On the Mac** (the worker):
1. Authorize that key for kiln-worker only:
   ```bash
   ~/kiln/.venv/bin/kiln-worker --authorize "ssh-ed25519 AAAA... kiln-ct113-render" /Applications/Blender.app/Contents/MacOS/Blender
   ```
2. Turn on Remote Login: System Settings → General → Sharing → Remote Login, with "Allow access for: Only these users" set to your account. This needs an admin password at the Mac.
3. Keep it reachable: a DHCP reservation for its IP (currently 192.168.2.137), and no sleeping on power while it's expected to render (System Settings → Battery → Options → "Prevent automatic sleeping on power adapter when the display is off").

**On CT 113**, add the worker to `$KILN_ROOT/workers.json`:
```json
{
  "workers": [
    {"name": "mac-m4", "transport": "ssh", "host": "mac@192.168.2.137",
     "identity_file": "~/.ssh/kiln_render", "enabled": true, "use_for": ["final"]}
  ]
}
```
Test it from CT 113: `ssh -i ~/.ssh/kiln_render mac@192.168.2.137 < /dev/null`. kiln-worker should reply `kiln-worker: ...` and exit, with no shell. Then run `model_preview(<asset>, textured_engine="cycles")`; the result reports `"worker": "mac-m4"`.

To revoke access: delete the line containing `kiln-ct113-render` from the Mac's `~/.ssh/authorized_keys`, or turn Remote Login off.

## Other transports (for testing)
- `"transport": "pipe", "command": ["/path/to/kiln-worker"]`: the same tar protocol through a local process, with no SSH.
- `"transport": "local", "workdir": "/tmp/kiln-loopback"`: copies the job to another folder and runs Blender locally.

## Windows workers
Not supported yet. The ssh transport expects kiln-worker installed on the worker, and that hasn't been tested on Windows.
