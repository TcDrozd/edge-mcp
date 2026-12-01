from __future__ import annotations

from datetime import UTC, datetime

from fastmcp import FastMCP

from .. import __version__
from ..registry import ToolSpec
from . import ToolContext, add_tool


def register(mcp: FastMCP, spec: ToolSpec, ctx: ToolContext) -> None:
    async def ping() -> dict:
        return {"ok": True, "server": "edge-mcp", "version": __version__, "time": datetime.now(UTC).isoformat(timespec="seconds")}

    add_tool(mcp, spec, ctx, ping, "Check that the homelab edge server is up and your sign-in works.")
