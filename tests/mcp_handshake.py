"""Startet den Server wie Claude Code (stdio) und ruft ein paar Tools auf."""
import asyncio, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    params = StdioServerParameters(command=sys.executable, args=["run_server.py"], env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            print(len(tools), "Tools:", ", ".join(t.name for t in tools))
            res = await s.call_tool("daslight_status", {})
            print(res.content[0].text[:600])
            res = await s.call_tool("list_projects", {})
            print(res.content[0].text[:400])
asyncio.run(main())
