"""Call one Kiln MCP tool over stdio (needs KILN_ROOT or --root <dir>): call.py <tool> '<json args>' | @args.json"""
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
    command=os.path.join(os.path.dirname(sys.executable), "kiln-mcp"),
    env={"KILN_ROOT": KILN_ROOT},
)

async def main(tool, raw):
    args = json.load(open(raw[1:])) if raw.startswith("@") else json.loads(raw)
    async with Client(params) as c:
        r = await c.call_tool(tool, args)
        for item in r.content:
            if item.type == "text":
                print(item.text)
            else:
                print(f"[{item.type} {item.mime_type}]")
        if r.is_error:
            sys.exit(1)

anyio.run(main, sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "{}")
