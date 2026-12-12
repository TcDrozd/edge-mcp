"""Tool builders. Each module exposes register(mcp, spec, ctx).

Every tool argument is a name from an allowlist in tools.yaml, offered to the
model as an enum. No tool takes a URL, host, path, command or free-form query.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import websockets

from fastmcp import FastMCP
from fastmcp.server.auth import require_scopes
from mcp.types import ToolAnnotations

from ..lan import LanClient
from ..registry import ToolSpec

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


@dataclass
class ToolContext:
    lan: LanClient
    enforce_scopes: bool
    gateway_timeout: float = 10.0
    # How OpenClaw gateway tools open a WebSocket; tests swap in a fake gateway.
    ws_connect: Callable = websockets.connect


def choice(names: list[str]) -> Any:
    """An enum type for a tool argument, built from an allowlist."""
    return Literal[tuple(names)]  # type: ignore[valid-type]


def add_tool(mcp: FastMCP, spec: ToolSpec, ctx: ToolContext, fn, description: str) -> None:
    mcp.tool(
        fn,
        name=spec.name,
        description=description,
        annotations=READ_ONLY,
        auth=require_scopes(spec.scope) if ctx.enforce_scopes else None,
    )
