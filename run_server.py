"""Entry point for Claude Code / Claude Desktop: starts the Daslight MCP server (stdio)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from daslight_mcp.server import main  # noqa: E402

main()
