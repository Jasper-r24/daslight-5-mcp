"""Startpunkt für Claude Code / Claude Desktop: startet den Daslight-MCP-Server (stdio)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from daslight_mcp.server import main  # noqa: E402

main()
