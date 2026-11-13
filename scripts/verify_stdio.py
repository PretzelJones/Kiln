"""Smoke test: spawn the registered server over stdio and call tools."""
import json, sys
import os, argparse
_ap = argparse.ArgumentParser(add_help=False)
_ap.add_argument("--root")
_ns, _rest = _ap.parse_known_args()
sys.argv[1:] = _rest
KILN_ROOT = _ns.root or os.environ.get("KILN_ROOT")
if not KILN_ROOT:
    sys.exit("error: set KILN_ROOT or pass --root <project dir>")
import anyio
from mcp import Client
from mcp.client.stdio import StdioServerParameters

params = StdioServerParameters(
    command="/Users/mac/kiln/.venv/bin/kiln-mcp",
    env={"KILN_ROOT": KILN_ROOT},
)

async def main():
    async with Client(params) as c:
        tools = await c.list_tools()
        print("tools:", [t.name for t in tools.tools])
        for name, args in [
            ("project_init", {"name": "kiln_demo", "pixel_scale": 2, "default_palette": "pico8"}),
            ("asset_list", {}),
        ]:
            r = await c.call_tool(name, args)
            print(f"\n>>> {name}({json.dumps(args)})  is_error={r.is_error}")
            print(r.content[0].text)

anyio.run(main)
