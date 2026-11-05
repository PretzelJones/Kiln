"""Call one Kiln MCP tool over stdio: call.py <tool> '<json args>' | @args.json"""
import json, sys
import anyio
from mcp import Client
from mcp.client.stdio import StdioServerParameters

import os
params = StdioServerParameters(
    command=os.path.join(os.path.dirname(sys.executable), "kiln-mcp"),
    env={"KILN_ROOT": os.environ.get("KILN_ROOT", "/Users/mac/kiln/kiln_project")},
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
